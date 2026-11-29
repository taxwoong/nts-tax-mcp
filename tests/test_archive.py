# -*- coding: utf-8 -*-
"""
test_archive.py — v5.12 오프라인 테스트: 하급심 판결 보관소(precedent_archive.py·court_boards.py)와
court_case_archive_search 도구.

네트워크에 접속하지 않는다 (법제처 _get·게시판 _get을 가짜로 바꿔 끼우고, 임시 DB를 쓴다).

실행:
    python tests/test_archive.py
    python -m pytest tests/test_archive.py -q
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import court_boards  # noqa: E402
import law_go_kr  # noqa: E402
import precedent_archive as A  # noqa: E402
import server_ext  # noqa: E402


class _TempDB:
    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.old = A.DB_PATH
        A.DB_PATH = Path(self.dir.name) / "precedents.sqlite"
        self.con = A.connect()
        court_boards.ensure_schema(self.con)
        return self.con

    def __exit__(self, *exc):
        self.con.close()
        A.DB_PATH = self.old
        try:
            self.dir.cleanup()
        except OSError:  # Windows — WAL 파일이 늦게 풀리는 경우
            pass


def _seed(con):
    A._upsert_listed(con, [
        {"id": "law:1", "source": "법원선별", "serial": "1", "case_no": "2017나2027639", "court": "서울고등법원",
         "decided": "20190502", "case_name": "손해배상(기)", "case_type": "민사", "judgment_type": "판결"},
        {"id": "law:2", "source": "국세청", "serial": "2", "case_no": "서울고등법원-2016-나-2029584", "court": "서울고등법원",
         "decided": "20161027", "case_name": "부당이득금", "case_type": "", "judgment_type": ""},
    ])
    con.execute("UPDATE prec SET body=?, body_len=?, status='ok' WHERE id='law:1'",
                ("주주제안 거부와 주식매수청구권 행사가격의 공정한 가액 산정", 30))
    con.execute("UPDATE prec SET body=?, body_len=?, status='ok', summary=? WHERE id='law:2'",
                ("주식매수청구권 행사로 받은 지연손해금을 기타소득으로 과세한 처분", 30, "기타소득 과세 요지"))
    con.commit()


def test_search_fts_short_terms_case_no_and_filters():
    with _TempDB() as con:
        _seed(con)
        r = A.search("주식매수청구권", con=con)
        assert r["total"] == 2 and {x["id"] for x in r["results"]} == {"law:1", "law:2"}
        assert "[" in r["results"][0]["snippet"]  # 검색어 강조
        assert A.search("주식매수청구권 공정한", con=con)["total"] == 1  # AND
        assert A.search("과세", con=con)["total"] == 1  # 두 글자 — LIKE로
        assert A.search("주식매수청구권", court="서울고등", source="국세청", con=con)["results"][0]["id"] == "law:2"
        # 사건번호: 국세청 표기와 붙여 쓴 표기를 같은 번호로
        assert A.search(case_no="2016나2029584", con=con)["results"][0]["id"] == "law:2"
        assert A.search(case_no="서울고법 2017나2027639", con=con)["results"][0]["id"] == "law:1"
        assert A.search("주식매수청구권", date_from="20190101", con=con)["total"] == 1
        try:
            A.search("", con=con)
        except ValueError:
            pass
        else:
            raise AssertionError


def test_get_document_pages_and_stats():
    with _TempDB() as con:
        _seed(con)
        d = A.get_document("law:1", max_chars=5, con=con)
        assert d["body"] == "주주제안 " and d["body_len"] == len("주주제안 거부와 주식매수청구권 행사가격의 공정한 가액 산정")
        assert "start_char=5" in d["잘림"]
        st = A.stats(con)
        assert st["총건수"] == 2 and st["본문처리됨"] == 2 and st["출처별"]["국세청"]["ok"] == 1


def test_list_law_resumes_and_marks_done():
    pages = {1: [("11", "2020가합1"), ("12", "2020가합2")], 2: [("13", "2020가합3")]}

    def fake_get(endpoint, **p):
        rows = pages.get(p.get("page"), []) if p.get("datSrcNm") == "대법원" else []
        body = "".join(f"<prec id=\"1\"><판례일련번호>{s}</판례일련번호><사건번호>{n}</사건번호><법원명>서울중앙지방법원</법원명>"
                       f"<선고일자>2020.01.01</선고일자><사건명>x</사건명></prec>" for s, n in rows)
        total = 3 if p.get("datSrcNm") == "대법원" else 0
        return f"<PrecSearch><totalCnt>{total}</totalCnt>{body}</PrecSearch>"

    old, old_iv, old_page = law_go_kr._get, A.LAW_INTERVAL, A.LIST_PAGE
    law_go_kr._get, A.LAW_INTERVAL, A.LIST_PAGE = fake_get, 0, 2
    try:
        with _TempDB() as con:
            out = A.list_law(con)
            assert out["대법원"] == 3 and A.get_state(con, "list_done:대법원") == "1"
            assert con.execute("select count(*) from prec").fetchone()[0] == 3
            assert A.list_law(con)["대법원"] == 0  # 두 번째는 최신순 점검만 — 새 건 없음
    finally:
        law_go_kr._get, A.LAW_INTERVAL, A.LIST_PAGE = old, old_iv, old_page


def test_fetch_law_bodies_parses_detail():
    detail = ("<PrecService><사건명><![CDATA[손해배상]]></사건명><사건번호>2020가합1</사건번호><법원명>서울중앙지법</법원명>"
              "<판결요지><![CDATA[요지 문장]]></판결요지><판례내용><![CDATA[【주문】<br/>원고 청구 기각]]></판례내용></PrecService>")
    old, old_iv = law_go_kr._get, A.LAW_INTERVAL
    law_go_kr._get, A.LAW_INTERVAL = (lambda endpoint, **p: detail), 0
    try:
        with _TempDB() as con:
            A._upsert_listed(con, [{"id": "law:11", "source": "법원선별", "serial": "11", "case_no": "2020가합1",
                                    "court": "서울중앙지방법원", "decided": "20200101", "case_name": "x",
                                    "case_type": "", "judgment_type": ""}])
            assert A.fetch_law_bodies(con)["ok"] == 1
            r = con.execute("select * from prec where id='law:11'").fetchone()
            assert r["status"] == "ok" and "원고 청구 기각" in r["body"] and "\n" in r["body"]
            assert r["court"] == "서울중앙지방법원"  # 목록의 정식 이름을 줄임말로 덮지 않는다
            assert "[판결요지] 요지 문장" in r["summary"]
    finally:
        law_go_kr._get, A.LAW_INTERVAL = old, old_iv


def test_court_from_nts_case_no():
    assert A._court_from_case_no("대구지방법원-2025-가단-1882") == "대구지방법원"
    assert A._court_from_case_no("2025가단1882") == ""


LIST_HTML = """<tr><td class="mhid">23851</td><td class="tit">
<a href="#" onclick="fn_view('28840','000210');return false;"> [민사] 분묘 이장 사건 </a></td>
<td>서울중앙지방법원</td><td class="attach mhid"><img src="/portal/common/images/attfile.gif"></td><td class="mhid">323</td></tr>"""

DETAIL_HTML = """<div>제목 [형사]음주운전 사례[울산지방법원 2025고단2012 도로교통법위반]</div><div>작성자 울산지방법원</div>
<div>작성일 2026-11-25 조회수 420</div><div>첨부파일 &nbsp;[1] <a href="javascript:download('1795595686341_173446.pdf','판결.pdf')">판결.pdf</a>
음주운전 전력이 있음에도 다시 운전한 피고인에게 징역 2년</div><div>이전글 다음글</div>"""


def test_board_parsers():
    rows = court_boards.parse_list(LIST_HTML)
    assert rows == [{"no": 23851, "seqnum": "28840", "cbub": "000210", "title": "[민사] 분묘 이장 사건",
                     "court": "서울중앙지방법원", "has_file": True}]
    d = court_boards.parse_detail(DETAIL_HTML)
    assert d["court"] == "울산지방법원" and d["posted"] == "20261125"
    assert d["files"] == [{"id": "1795595686341_173446.pdf", "name": "판결.pdf"}]
    assert "징역 2년" in d["post_text"] and "판결.pdf" not in d["post_text"]
    assert court_boards._case_no_from(d["title"]) == "2025고단2012"
    assert court_boards._decided_from("특허법원 2005. 10. 21. 선고 2005허5259 판결") == "20051021"


def _tool(**kw):
    return asyncio.run(server_ext.court_case_archive_search(**kw))


def test_archive_tool_and_case_search_fallback():
    with _TempDB() as con:
        _seed(con)
        con.execute("INSERT INTO prec(id, source, serial, case_no, case_no_norm, court, case_name, body, body_len, status)"
                    " VALUES('board:9', '법원게시판', '9', '2025가단112742', '2025가단112742', '서울중앙지방법원',"
                    " '[민사] 민원인 괴롭힘 손해배상', '피고는 원고들에게 각 50,000,000원을 지급하라', 30, 'ok')")
        con.commit()
        r = _tool(query="주식매수청구권")
        assert r["status"] == "OK" and r["total"] == 2 and r["보관소"]["본문있는_판결"] == 3
        assert _tool(doc_id="board:9")["body"].startswith("피고는")
        assert _tool(doc_id="board:404")["status"] == "NOT_FOUND"
        assert _tool(source="엉뚱")["status"] == "INVALID_INPUT"
        assert _tool()["status"] == "INVALID_INPUT"
        assert _tool(query="없는낱말이다")["status"] == "NOT_FOUND"

        # 법제처에 없는 사건번호 → 보관소(게시판)에서 찾는다
        def fake_get(endpoint, **p):
            return "<PrecSearch><totalCnt>0</totalCnt></PrecSearch>"
        old = law_go_kr._get
        law_go_kr._get = fake_get
        try:
            r = server_ext.court_case_search(case_no="2025가단112742")
            assert r["status"] == "OK" and r["보관소_결과"][0]["id"] == "board:9"
            r = server_ext.court_case_search(case_no="2013가합63177")
            assert r["status"] == "NOT_FOUND" and "보관소_결과" not in r
        finally:
            law_go_kr._get = old


def test_search_deadline_interrupts_slow_query():
    with _TempDB() as con:
        _seed(con)
        old_ops, A.PROGRESS_OPS = A.PROGRESS_OPS, 1
        try:
            A.search("주식매수청구권", con=con, deadline=-1)  # 이미 지난 기한 — 첫 단계에서 끊긴다
        except TimeoutError as e:
            assert "중단" in str(e)
        else:
            raise AssertionError("기한이 지났는데 검색이 끝났다")
        finally:
            A.PROGRESS_OPS = old_ops
        assert A.search("주식매수청구권", con=con)["total"] == 2  # 기한 처리기가 남아 다음 검색을 막지 않는다


def test_stats_uses_saved_summary():
    with _TempDB() as con:
        _seed(con)
        A.set_state(con, "stats_json", '{"총건수": 99, "본문처리됨": 98, "출처별": {}, "마지막_수집": "x"}')
        assert A.stats(con)["총건수"] == 99
        assert A.full_stats(con)["총건수"] == 2


def test_archive_tool_without_db():
    old = A.DB_PATH
    A.DB_PATH = Path(tempfile.gettempdir()) / "no-such-archive" / "x.sqlite"
    try:
        r = _tool(query="주식매수청구권")
        assert r["status"] == "UPSTREAM_ERROR" and "아님" in r["_guidance"]
        assert server_ext._archive_lookup("2025가단112742") == []
    finally:
        A.DB_PATH = old


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
