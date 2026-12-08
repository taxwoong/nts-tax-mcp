# -*- coding: utf-8 -*-
"""
test_more_sources.py — v5.15 오프라인 테스트 (네트워크 없음)

  · 세법해석정비 색인(nts_maintenance): 문서번호 키·삭제/유지 표시·검색
  · 국세청 통합검색 기간 파라미터(bltnStrtDtm/bltnEndDtm + schDtBase)
  · extra_sources 파서: HWPX·HWPML 글자, 운영예규, olta 게시판 목록·글, 법제처 부처 해석, 요약표
  · 국세청 고시·훈령 목록에서 담당자 이름·전화가 빠지는지

실행:
    python tests/test_more_sources.py
"""
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import extra_sources as X  # noqa: E402
import nts_maintenance  # noqa: E402
import nts_tax_ruling_search as nts  # noqa: E402

# 2026-12-08 세법해석정비 실응답에서 줄인 것
MAINT_ROWS = [
    {"ntstItrpMntcId": "200000000000000149", "ntstTlawClNm": "조세특례",
     "ntstItrpMntcTtl": "개인사업자가 사업의 포괄양수도 방법으로 법인전환함으로써 종전 사업의 상시근로자를 승계한 경우",
     "ntstItrpMntcCntn": "", "ntstItrpMntcRsnClCd": "08", "ntstItrpMntcNdYn": "N",
     "mntnCase": "기획재정부 조세정책과-1837", "dltCase": "서면-2021-법령해석법인-1922, 서면-2020-법인-5555",
     "frsRgtDtm": "20261110093000"},
    {"ntstItrpMntcId": "200000000000000150", "ntstTlawClNm": "양도소득세",
     "ntstItrpMntcTtl": "겸용주택의 주택 부분 판정", "ntstItrpMntcCntn": "", "ntstItrpMntcRsnClCd": "01",
     "ntstItrpMntcNdYn": "Y", "mntnCase": "사전-2025-법규재산-0001", "dltCase": "부동산거래관리과-186",
     "frsRgtDtm": "20261201000000"},
]


def _index():
    idx = nts_maintenance.MaintenanceIndex(Path(tempfile.mkdtemp()) / "maint.json")
    rows = [nts_maintenance._row(x) for x in MAINT_ROWS]
    idx._set(rows, 0)
    return idx


def test_maintenance_deleted_note():
    idx = _index()
    note = idx.note("서면-2021-법령해석법인-1922")
    assert note and "삭제" in note["상태"], note
    assert note["대신_볼_해석(유지사례)"] == ["기획재정부 조세정책과-1837"], note
    assert "인용하지 마세요" in note["안내"]


def test_maintenance_kept_note_matches_without_agency_prefix():
    idx = _index()
    note = idx.note("조세정책과-1837")   # 기관명을 뺀 표기도 같은 문서
    assert note and "유지사례" in note["상태"], note
    assert "서면-2021-법령해석법인-1922" in note["정리된_옛_해석"]


def test_maintenance_unrelated_doc_has_no_note():
    assert _index().note("서면-2024-법인-9999") is None


def test_maintenance_search_filters():
    idx = _index()
    assert idx.search(keyword="겸용주택")["total_count"] == 1
    assert idx.search(status="예정")["items"][0]["구분"] == "정비 예정"
    assert idx.search(tax="양도")["total_count"] == 1
    assert idx.search(doc_no="부동산거래관리과-186")["total_count"] == 1


def test_search_params_send_server_side_dates():
    p = nts.build_search_params("양도", ["question"], date_base="FRS_RGT_DTM",
                                date_from="20261101", date_to="20261208")
    assert p["schDtBase"] == "FRS_RGT_DTM"
    assert p["bltnStrtDtm"] == "20261101000000"
    assert p["bltnEndDtm"] == "20261208999999"
    q = nts.build_search_params("양도", ["question"])
    assert "bltnStrtDtm" not in q and "bltnEndDtm" not in q


def test_search_date_base_alias_and_registered_sort():
    sent = {}

    class C(nts.NtsTaxLawClient):
        def _post_search(self, param_data):
            sent.update(param_data)
            return {"status": "SUCCESS", "data": {}}

        def _parse(self, raw, include_full_text=True):
            return {"question": {"name_kr": "질의", "total_count": 0, "items": []}}

    c = C()
    c._fill_enforcement = lambda r: None
    c.search("양도", collections=["question"], date_base="registered", date_from="2026-11-01",
             sort="registered_desc", use_cache=False)
    assert sent["schDtBase"] == "FRS_RGT_DTM" and sent["bltnStrtDtm"] == "20261101000000", sent
    assert sent["sortField"] == "FRS_RGT_DTM/DESC"
    try:
        c.search("양도", date_base="등록", use_cache=False)
    except ValueError:
        pass
    else:
        raise AssertionError("알 수 없는 date_base는 ValueError")


def test_hwpx_text_paragraphs_and_tables():
    xml = ('<hs:sec xmlns:hp="x" xmlns:hs="y"><hp:p><hp:run><hp:t>제1조(목적)</hp:t></hp:run></hp:p>'
           '<hp:p><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList><hp:p><hp:run><hp:t>칸1</hp:t></hp:run></hp:p>'
           '</hp:subList></hp:tc></hp:tr></hp:tbl><hp:t>뒤 &amp; 글</hp:t></hp:run></hp:p></hs:sec>').encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", xml)
    kind, text = X.attachment_text(buf.getvalue())
    assert kind == "hwpx", kind
    assert text.splitlines()[0] == "제1조(목적)", text
    assert "칸1" in text and "뒤 & 글" in text, text


def test_zip_reads_documents_inside_with_cp949_names():
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("Contents/section0.xml", '<hp:p><hp:t>고시 본문</hp:t></hp:p>'.encode())
    class Cp949Info(zipfile.ZipInfo):
        # 한국 압축 프로그램처럼 이름을 UTF-8 표시 없이 CP949 바이트로 쓴다
        def _encodeFilenameFlags(self):
            return self.filename.encode("cp949"), self.flag_bits

    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr(Cp949Info("고시.hwpx"), inner.getvalue())
        z.writestr("표.xlsx", b"PK\x03\x04not-really")
    kind, text = X.attachment_text(outer.getvalue())
    assert kind == "zip"
    assert text.startswith("[고시.hwpx]") and "고시 본문" in text, text


def test_hwpml_text_reads_body_chars_only():
    doc = ('<?xml version="1.0" encoding="utf-8"?><HWPML Version="2.1"><HEAD><DOCSUMMARY><TITLE>머리 제목</TITLE>'
           '</DOCSUMMARY></HEAD><BODY><SECTION><P><TEXT><CHAR>제1조(목적)</CHAR></TEXT></P>'
           '<P><TEXT><CHAR>무주택자&#160;확인</CHAR><LINEBREAK/><CHAR>둘째 줄</CHAR></TEXT></P></SECTION></BODY></HWPML>')
    kind, text = X.attachment_text(doc.encode("utf-8"))
    assert kind == "hwpml"
    assert "머리 제목" not in text
    assert text.splitlines() == ["제1조(목적)", "무주택자 확인", "둘째 줄"], text


RULE_HTML = (
    '<div><a id="0"> </a><dp class="bgp_big_title">지방세특례제한법</dp><a id="1"/>'
    '<dp class="bgp_jang_title">제1장 총칙</dp><a id="2"/><dp class="bgp_jo_title">제4조</dp>'
    '<dp class="bgp_gray_area"><dp style="float:left">제4조(조례에 따른 지방세 감면) </dp><dp>① 조문</dp></dp>'
    '<a id="3"/><dp class="bgp_white_area"><dp style="display:block">4-1【공익】</dp><dp>\n 공익이라 함은<br/>둘째</dp></dp>'
    '<a id="4"/><dp class="bgp_jo_title">제4조의2</dp>'
    '<dp class="bgp_white_area"><dp style="display:block">4의2-1【천재·지변】</dp><dp>감면 범위</dp></dp></div>')


def test_operating_rules_parse_and_search():
    rows = X.parse_operating_rules(RULE_HTML, "지방세특례제한법")
    assert [r["번호"] for r in rows] == ["4-1", "4의2-1"], rows
    first = rows[0]
    assert first["조"] == "제4조" and first["조문제목"].startswith("제4조(조례에 따른")
    assert first["제목"] == "공익" and first["본문"] == "공익이라 함은\n둘째", first
    assert [r["번호"] for r in X.search_operating_rules(rows, article="제4조")] == ["4-1"]
    assert [r["번호"] for r in X.search_operating_rules(rows, article="4의2")] == ["4의2-1"]
    assert [r["번호"] for r in X.search_operating_rules(rows, rule_no="4의2-1")] == ["4의2-1"]
    assert [r["번호"] for r in X.search_operating_rules(rows, keyword="감면 범위")] == ["4의2-1"]


BOARD_LIST = (
    '<p class="count">검색총건수 <span>34</span>건</p><table class="basic_table"><tbody>'
    '<tr><td>34</td><td class="tt"><a href="/cop/bbs/selectBoardArticle.do?nttId=73486&amp;menuNo=1">\n'
    '  위택스 이용에 관한 규정\n </a></td><td>2025-03-25</td><td><div class="files"><a href="#">f</a></div></td></tr>'
    '</tbody></table>')
BOARD_EMPTY = '<p class="count">검색총건수 <span>0</span>건</p><table class="basic_table"><tbody></tbody></table>'
BOARD_ARTICLE = (
    '<p class="view_tt">\n 「감면조례 총량비율」 고시 개정\n</p><dl class="view_hd"><dt>작성일</dt><dd>2024-08-14</dd></dl>'
    '<dl class="view_hd"><dt>조회수</dt><dd>690</dd></dl>'
    '<div class="files"><a href="javascript:fn_egov_downFile(\'FILE_000000000053233\',\'0\')">총량비율.hwpx</a></div>'
    '<div class="view_cont"><p>행정안전부 고시</p><p>제2024-46호<br>다음과 같이</p></div>')


def test_board_list_article_and_empty():
    res = X.parse_board_list(BOARD_LIST)
    assert res["total_count"] == 34
    assert res["items"] == [{"article_id": "73486", "제목": "위택스 이용에 관한 규정", "작성일": "2025-03-25"}]
    empty = X.parse_board_list(BOARD_EMPTY)
    assert empty == {"total_count": 0, "items": []}, "0건은 None(구조 이상)이 아니라 빈 목록"
    assert X.parse_board_list("<html>점검 중</html>") is None
    a = X.parse_board_article(BOARD_ARTICLE)
    assert a["제목"] == "「감면조례 총량비율」 고시 개정" and a["작성일"] == "2024-08-14"
    assert a["첨부"] == [{"이름": "총량비율.hwpx", "atch_file_id": "FILE_000000000053233", "file_sn": "0"}]
    assert a["본문"].splitlines() == ["행정안전부 고시", "제2024-46호", "다음과 같이"], a["본문"]


MINISTRY_LIST = (
    '<?xml version="1.0" encoding="UTF-8"?><CgmExpc><target>moisCgmExpc</target><totalCnt>608</totalCnt>'
    '<cgmExpc id="1"><법령해석일련번호>3049219</법령해석일련번호><안건명><![CDATA[임대주택 포괄양수 감면]]></안건명>'
    '<안건번호><![CDATA[]]></안건번호><해석기관명>행정안전부</해석기관명><해석일자>2026.10.01</해석일자>'
    '<법령해석상세링크>/DRF/lawService.do?OC=secret&amp;target=moisCgmExpc&amp;ID=3049219</법령해석상세링크></cgmExpc>'
    '</CgmExpc>')
MINISTRY_DETAIL = (
    '<?xml version="1.0" encoding="UTF-8"?><CgmExpcService><법령해석일련번호>24764</법령해석일련번호>'
    '<안건명><![CDATA[과세가격 결정방법]]></안건명><해석기관명>관세청</해석기관명><해석일자>20170614</해석일자>'
    '<질의요지><![CDATA[<질의요지>\n과세가격 결정\n<상세내용>\n스크랩]]></질의요지><회답><![CDATA[최종 정산가격]]></회답>'
    '<이유><![CDATA[]]></이유><관세법령정보포털원문링크><![CDATA[https://unipass.customs.go.kr/x]]></관세법령정보포털원문링크>'
    '</CgmExpcService>')


def test_ministry_list_and_detail():
    res = X.parse_ministry_list(MINISTRY_LIST)
    assert res["total_count"] == 608
    assert res["items"] == [{"serial": "3049219", "안건명": "임대주택 포괄양수 감면", "안건번호": "",
                             "해석기관": "행정안전부", "해석일자": "2026.10.01"}]
    assert "secret" not in json.dumps(res, ensure_ascii=False), "OC가 든 상세링크는 싣지 않는다"
    d = X.parse_ministry_detail(MINISTRY_DETAIL)
    # 본문 CDATA 안의 '<질의요지>' 글자 때문에 필드가 엉키면 안 된다
    assert d["안건명"] == "과세가격 결정방법" and d["회답"] == "최종 정산가격", d
    assert d["질의요지"].endswith("스크랩") and "이유" not in d
    assert d["원문링크"] == "https://unipass.customs.go.kr/x"
    assert X.parse_ministry_detail("<html>오류</html>") is None
    assert X.resolve_ministry("행안부") == ("행정안전부", "mois")
    try:
        X.resolve_ministry("법무부")
    except ValueError:
        pass
    else:
        raise AssertionError("목록에 없는 기관은 ValueError")


def test_summary_page_table_rows():
    html = ('<h4>당좌대출 이자율</h4><p>* 근거 : 법인세법 시행규칙 제43조</p><p>테이블을 가로로 스크롤 해주세요.</p>'
            '<table><tr><th>고시번호</th><th>이자율</th></tr><tr><td>시행규칙 제43조</td><td>연4.6%</td></tr></table>')
    text = X.parse_summary_page(html)
    assert "고시번호 | 이자율" in text and "시행규칙 제43조 | 연4.6%" in text, text
    assert "스크롤" not in text


def test_notice_list_drops_staff_contacts():
    class C:
        def action(self, action_id, param_data, referer=None, timeout=None):
            return {"notcFeldDVOList": [{"ntarBscId": "1", "ntarNm": " 2025년 귀속 경비율 고시 ", "ntstSjtClNm": "소득",
                                         "ntarPmgDt": "20260330", "ntstJrsdDnoNm": "소득세과",
                                         "ntstJrsdDnoCnoCntn": "홍길동$044-000-0000"}]}
    X._DAY._d.clear()
    rows = X.nts_notice_all(C(), "고시")
    X._DAY._d.clear()
    dumped = json.dumps(rows, ensure_ascii=False)
    assert "홍길동" not in dumped and "044-000" not in dumped, dumped
    assert rows[0]["명칭"] == "2025년 귀속 경비율 고시" and rows[0]["소관부서"] == "소득세과"


def test_special_cases_drop_staff_name_and_filter():
    class C:
        def action(self, action_id, param_data, referer=None, timeout=None):
            assert action_id == "ASIPRC019MR02"
            return {"dcmBscDVOList": [
                {"ntstDcmId": "2", "ntstDcmTtl": "중복조사 해당 여부", "ntstTLawClNm": "부가", "frsRgtDtm": "20260709",
                 "fleId": "300", "fnm": "김담당"},
                {"ntstDcmId": "3", "ntstDcmTtl": "조사대상 선정", "ntstTLawClNm": "법인", "frsRgtDtm": "20260930",
                 "fleId": "301", "fnm": "이담당"}]}
    X._DAY._d.clear()
    res = X.nts_special_search(C(), "납보위", keyword="중복조사")
    all_rows = X.nts_special_search(C(), "납보위")
    X._DAY._d.clear()
    assert res["total_count"] == 1 and res["items"][0]["case_id"] == "2"
    assert [r["case_id"] for r in all_rows["items"]] == ["3", "2"], "등록일 최신순"
    assert "담당" not in json.dumps(all_rows, ensure_ascii=False)


def test_slice_text_paging():
    out = X.slice_text("가" * 2500, 1000, 0)
    assert out["total_chars"] == 2500 and len(out["본문"]) == 1000 and out["next_start_char"] == 1000
    last = X.slice_text("가" * 2500, 1000, 2000)
    assert "next_start_char" not in last and len(last["본문"]) == 500


def test_olta_search_sort_passthrough():
    """olta_ruling_search의 sort가 목록 요청까지 가고, 정렬별로 캐시가 따로 잡혀야 한다."""
    from olta_tax_ruling_search import OltaTaxLawClient
    c = OltaTaxLawClient()
    seen = []

    def fake(category, keyword, **kw):
        seen.append(kw.get("sort"))
        return {"name_kr": category, "total_count": 1,
                "items": [{"doc_no": kw.get("sort"), "date": "20260101"}]}

    c._fetch_category = fake
    a = c.search("취득세", categories=["moi_ruling"], sort="relevance")
    b = c.search("취득세", categories=["moi_ruling"], sort="date_desc")
    assert seen == ["relevance", "date_desc"]
    assert a["moi_ruling"]["items"][0]["doc_no"] == "relevance"
    assert b["moi_ruling"]["items"][0]["doc_no"] == "date_desc"
    try:
        c.search("취득세", sort="newest")
        raise AssertionError("잘못된 sort가 통과함")
    except ValueError:
        pass


def _run_all():
    fns = [(name, fn) for name, fn in sorted(globals().items())
           if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in fns:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_all())
