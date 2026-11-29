# -*- coding: utf-8 -*-
"""
test_law_extras.py — v5.13 오프라인 테스트: 부칙 특례 자동 표시, 별표·별지서식, 조문 인용 검증,
판례 참조법령 검색 (법제처 공식 OPEN LAW MCP와 비교해 보완한 기능).

law.go.kr에는 접속하지 않는다 (가짜 클라이언트·가짜 _get).

실행:
    python tests/test_law_extras.py
    python -m pytest tests/test_law_extras.py -q
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import law_extras as X  # noqa: E402
import law_go_kr as L  # noqa: E402
import server  # noqa: E402
import server_ext  # noqa: E402

# 2026-11-29 실측(소득세법 제59조의2 부칙 조회)을 줄인 것
ADDENDA = {"언급된_부칙_최신순": [
    {"공포일자": "20260421", "공포번호": "21548", "해당항": [
        "제2조(자녀세액공제의 연령기준에 관한 적용례 등) ② 제59조의2제1항의 개정규정에도 불구하고 2026년부터 "
        "2029년까지의 과세기간분의 연령기준은 다음과 같다. 1. 2026년 1월 1일부터 2026년 12월 31일까지의 과세기간분: 9세 이상"]},
    {"공포일자": "20241231", "공포번호": "20615", "해당항": ["제7조(자녀세액공제에 관한 적용례) 제59조의2제1항제1호부터 "
                                                     "제3호까지의 개정규정은 이 법 시행일이 속하는 과세기간분부터 적용한다."]},
    {"공포일자": "20221231", "공포번호": "19196", "해당항": ["제16조(자녀세액공제에 관한 경과조치) 이 법 시행 전에 개시한 과세기간의 "
                                                     "연령기준은 제59조의2제1항의 개정규정에도 불구하고 종전의 규정에 따른다."]},
    {"공포일자": "20171219", "공포번호": "15225", "해당항": ["제1조(시행일) 이 법은 2018년 1월 1일부터 시행한다."]},
]}


def test_pick_addenda_notes_keeps_special_and_transitional_only():
    notes = X.pick_addenda_notes(ADDENDA, "20261129")
    assert [n["공포번호"] for n in notes] == ["21548", "19196"]
    assert notes[0]["종류"] == "특례" and notes[0]["기준연도_언급"] and "9세 이상" in notes[0]["부칙"]
    assert notes[1]["종류"] == "경과조치"
    assert X.pick_addenda_notes({"언급된_부칙_최신순": []}, "20261129") == []
    # 오래된 기준일이면 최근 4년 범위가 달라진다 — 2017 시행일 부칙은 어떤 경우에도 고르지 않는다
    assert all(n["공포번호"] != "15225" for n in X.pick_addenda_notes(ADDENDA, "20190101"))


XML = """<법령><별표단위 별표키="1"><별표번호>0006</별표번호><별표가지번호>00</별표가지번호><별표구분>별표</별표구분>
<별표제목><![CDATA[업종별 자산의 기준내용연수]]></별표제목><별표시행일자>20260701</별표시행일자>
<별표서식PDF파일링크>/LSW/flDownload.do?flSeq=1</별표서식PDF파일링크>
<별표내용><![CDATA[■ [별표 6]]]><![CDATA[제조업 기계장치 8년]]></별표내용></별표단위>
<별표단위><별표번호>0001</별표번호><별표가지번호>02</별표가지번호><별표구분>별표</별표구분>
<별표제목><![CDATA[주택임차자금의 대출기관]]></별표제목><별표내용><![CDATA[은행]]></별표내용></별표단위>
<별표단위><별표번호>0001</별표번호><별표가지번호>00</별표가지번호><별표구분>서식</별표구분>
<별표제목><![CDATA[법인세 과세표준 및 세액신고서]]></별표제목><별표내용><![CDATA[신고서]]></별표내용></별표단위></법령>"""
SINGLE = """<법령><별표단위><별표번호>0000</별표번호><별표가지번호>00</별표가지번호><별표구분>별표</별표구분>
<별표제목><![CDATA[과태료의 부과기준]]></별표제목><별표내용><![CDATA[과태료 표]]></별표내용></별표단위></법령>"""


class _FakeLaw:
    def __init__(self, xml=XML):
        self.xml = xml

    def law_history(self, law_name, law_id=""):
        return [{"법령명": law_name, "법령ID": "1", "MST": "9", "시행일자": "20260701", "공포일자": "20260701",
                 "공포번호": "37", "제개정구분": "일부개정"}]

    def _version_xml(self, mst, ef_yd):
        return self.xml, ""


def test_parse_attachments_labels():
    items = X.parse_attachments(XML)
    assert [x["번호"] for x in items] == ["별표 6", "별표 1의2", "별지 제1호서식"]
    assert items[0]["내용"] == "■ [별표 6]\n제조업 기계장치 8년" and items[0]["PDF"].endswith("flSeq=1")
    assert X.parse_attachments(SINGLE)[0]["번호"] == "별표"


def test_law_attachments_number_list_query_and_single():
    c = _FakeLaw()
    r = X.law_attachments(c, "법인세법 시행규칙", "20261129", "별표 6")
    assert r["status"] == "OK" and r["제목"] == "업종별 자산의 기준내용연수" and "8년" in r["내용"]
    assert X.law_attachments(c, "법인세법 시행규칙", "20261129", "별표1의2")["제목"] == "주택임차자금의 대출기관"
    assert X.law_attachments(c, "법인세법 시행규칙", "20261129", "별지 제1호서식")["제목"].startswith("법인세 과세표준")
    lst = X.law_attachments(c, "법인세법 시행규칙", "20261129", "별표", query="내용연수")
    assert lst["총건수"] == 1 and lst["목록"][0]["번호"] == "별표 6" and "발췌" in lst["목록"][0]
    try:
        X.law_attachments(c, "법인세법 시행규칙", "20261129", "별표 99")
    except L.LawGoKrNotFound as e:
        assert "별표 99 없음" in str(e)
    else:
        raise AssertionError
    one = X.law_attachments(_FakeLaw(SINGLE), "부가가치세법 시행령", "20261129", "별표 1")
    assert one["제목"] == "과태료의 부과기준" and "번호 없는" in one["안내"]
    assert X.law_attachments(_FakeLaw(SINGLE), "부가가치세법 시행령", "20261129", "별표")["제목"] == "과태료의 부과기준"


def test_extract_statute_citations():
    t = ("소득세법 제59조의2에 따라 9세 이상. 또 상속세 및 증여세법 제18조의2 및 같은 법 시행령 제15조 제3항을 본다. "
         "상증법 제52조, 「조세특례제한법」 제30조의6 제1항 제2호, 동법 제100조. 제1조는 법령명 없음")
    cits = X.extract_statute_citations(t)
    got = [(c["law_cands"][0], c["art"], c["branch"], c["hang"], c["ho"]) for c in cits]
    assert got == [("소득세법", "59", "2", None, None), ("상속세 및 증여세법", "18", "2", None, None),
                   ("상속세 및 증여세법 시행령", "15", None, "3", None), ("상속세 및 증여세법", "52", None, None, None),
                   ("조세특례제한법", "30", "6", "1", "2"), ("조세특례제한법", "100", None, None, None)]


def test_num_in_percent_and_fraction():
    assert X._num_in("10%", X._norm_num("100분의 10의 세율"))
    assert X._num_in("0.5%", X._norm_num("1000분의 5"))
    assert X._num_in("600억원", X._norm_num("600억 원"))
    assert not X._num_in("8세", X._norm_num("13세 이상"))


class _FakeVerifyClient:
    ARTS = {("소득세법", "59의2"): "제59조의2(자녀세액공제) ① 13세 이상 자녀 1명인 경우: 연 25만원",
            ("법인세법", "55의2"): "제55조의2 삭제 <2018.12.24>"}

    def search_laws(self, name, display=20):
        return [{"법령명": n} for n in ("소득세법", "법인세법", "상속세 및 증여세법") if n == name]

    def law_article_as_of(self, law, as_of, art_no):
        if (law, art_no) not in self.ARTS:
            raise L.LawGoKrNotFound(f"조문 없음: {art_no}")
        return {"원문": self.ARTS[(law, art_no)], "조문제목": "자녀세액공제", "적용시행본": {"시행일자": "20260701"}}

    def law_addenda(self, **kw):
        return ADDENDA if kw.get("article_no") == "59의2" else {"언급된_부칙_최신순": []}


def test_verify_statute_citations_body_addenda_missing_deleted():
    t = ("소득세법 제59조의2에 따라 9세 이상 자녀 1명이면 연 25만원, 3명이면 100만원. "
         "법인세법 제55조의3을 본다. 법인세법 제55조의2도. 없는법 제3조.")
    r = X.verify_statute_citations(_FakeVerifyClient(), t, "20261129")
    by = {e["인용"]: e for e in r["결과"]}
    e = by["소득세법 제59조의2"]
    assert e["판정"] == "확인" and e["숫자_대조"]["본문엔_없고_부칙에_있음"] == ["9세"]
    assert e["숫자_대조"]["원문에_있음"] == ["1명", "25만원"] and "100만원" in e["숫자_대조"]["못_찾음"]
    assert e["부칙_확인"][0]["공포번호"] == "21548"
    assert by["법인세법 제55조의3"]["판정"] == "조문 없음"
    assert by["법인세법 제55조의2"]["판정"] == "삭제된 조문"
    assert by["없는법 제3조"]["판정"] == "법령 없음"
    assert r["요약"] == {"확인": 1, "조문 없음": 1, "삭제된 조문": 1, "법령 없음": 1}


def test_doc_nos_in_text_skips_articles_and_dates():
    t = "조심 2020중2305와 서면-2019-법규재산-4276, 대법원 2019다236385, 서울고등법원 2017나2027639. 제59조의2, 2026년 1월."
    assert server._doc_nos_in_text(t) == ["조심 2020중2305", "서면-2019-법규재산-4276",
                                          "대법원 2019다236385", "서울고등법원 2017나2027639"]


def test_verify_citations_text_mode_and_validation():
    old_tt, old_v, old_one = server._tt, X.verify_statute_citations, server._verify_one_citation
    X.verify_statute_citations = lambda client, text, as_of="": {"요약": {"확인": 1}, "결과": [{"인용": "소득세법 제59조의2"}]}
    server._verify_one_citation = lambda raw, local: {"입력": raw, "판정": "확인"}
    try:
        r = server.verify_citations(text="소득세법 제59조의2. 조심 2020중2305 참고")
        assert r["조문_인용"]["요약"] == {"확인": 1} and r["결과"][0]["입력"] == "조심 2020중2305"
        r = server.verify_citations(text="소득세법 제59조의2만")
        assert r["status"] == "OK" and "결과" not in r and r["조문_인용"]["결과"]
        assert server.verify_citations()["status"] == "INVALID_INPUT"
        assert server.verify_citations(doc_nos=["조심 2020중2305"])["결과"][0]["판정"] == "확인"
    finally:
        server._tt, X.verify_statute_citations, server._verify_one_citation = old_tt, old_v, old_one


def test_search_cases_ref_law_uses_jo_without_query():
    calls = []

    def fake_get(endpoint, **p):
        calls.append(p)
        return "<PrecSearch><totalCnt>175</totalCnt></PrecSearch>"
    old = L._get
    L._get = fake_get
    try:
        r = L.LawGoKrClient().search_cases("부당행위", ref_law="법인세법 제52조", court="대법원")
        assert calls[-1].get("JO") == "법인세법 제52조" and "query" not in calls[-1] and calls[-1]["org"] == "400201"
        assert r["total"] == 175 and "keyword는 쓰지 않았습니다" in r["안내"]
        assert server_ext.court_case_search(ref_law="법인세법 제52조")["검색방식"].startswith("참조법령")
        r = L.LawGoKrClient().search_cases("", ref_law="상속세 및 증여세법 제18조의2")
        assert calls[-1].get("query") == "상속세 및 증여세법 제18조의2" and calls[-1].get("search") == 2 and "JO" not in calls[-1]
        assert "가지조문" in r["검색방식"]
    finally:
        L._get = old


def test_article_tool_attaches_addenda_and_routes_attachments():
    old = (server_ext._law.law_article_as_of, server_ext._law.law_addenda,
           server_ext._law.law_history, server_ext._law._version_xml)
    server_ext._law.law_article_as_of = lambda *a, **k: {"원문": "제59조의2 ① 13세 이상", "status": "OK"}
    server_ext._law.law_addenda = lambda **kw: ADDENDA
    server_ext._law.law_history = _FakeLaw().law_history
    server_ext._law._version_xml = _FakeLaw()._version_xml
    try:
        r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
        assert r["부칙_확인"]["항목"][0]["공포번호"] == "21548" and "어느 규정" in r["부칙_확인"]["안내"]
        assert "부칙_확인" not in server_ext.law_article_as_of("소득세법", "제59조의2", "20261129", addenda_check=False)

        def boom(**kw):
            raise RuntimeError("x")
        server_ext._law.law_addenda = boom
        r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
        assert "확인 실패" in r["부칙_확인"]["상태"] and r["원문"]
        r = server_ext.law_article_as_of("법인세법 시행규칙", "별표 6", "20261129")
        assert r["status"] == "OK" and r["제목"] == "업종별 자산의 기준내용연수"
        r = server_ext.law_article_as_of("법인세법 시행규칙", "별표 99", "20261129")
        assert r["status"] == "NOT_FOUND"
    finally:
        (server_ext._law.law_article_as_of, server_ext._law.law_addenda,
         server_ext._law.law_history, server_ext._law._version_xml) = old


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
