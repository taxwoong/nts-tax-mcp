# -*- coding: utf-8 -*-
"""
server_more.py — v5.15 추가 도구 (server_ext.py가 import 해서 같은 MCP 인스턴스에 등록)

  nts_interpretation_changes ...... 국세청 세법해석정비(정비로 삭제·유지된 해석) 조회
  nts_notice_search ............... 국세청 고시·훈령 (경비율·기준시가·이자율 고시 등) 목록·연혁·본문
  nts_special_case_search ......... 납세자보호위원회 심의사례 · 감사원 심사청구 결정 (전문은 붙임)
  nts_tax_summary_table ........... 국세청 세목별 요약정보 표 (고시이자율·세율·가산세)
  olta_reference .................. 지방세 운영예규(기본통칙) · olta 게시판(훈령·예규·고시, 시가표준액 등)
  ministry_interpretation_search .. 법제처 부처 1차 해석 (행안부 지방세 해석·관세청 등)

server_ext.py를 import 하지 않는다 — server_ext가 __main__으로 돌 때 다시 import 되면 도구가 두 번 등록된다.
파싱은 extra_sources.py.
"""
import logging
import re

import requests

import extra_sources as X
from law_go_kr import (LawGoKrAuthError, LawGoKrError, LawGoKrNotFound, LawGoKrUpstreamError, _get as _law_get,
                       mask_oc)
from olta_tax_ruling_search import OltaParseError
from server import _client, _olta_client, _tool_guard, mcp

logger = logging.getLogger("nts-tax-mcp")

_MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024


def _guarded(fn, *args, **kwargs):
    """_tool_guard + 응답에 status가 없으면 OK."""
    out = _tool_guard(fn, *args, **kwargs)
    if isinstance(out, dict) and "status" not in out:
        out["status"] = "OK" if out.get("items") or out.get("본문") or out.get("total_count") else "NOT_FOUND"
    return out


def _nts_attachment(file_id: str, max_chars: int, start_char: int) -> dict:
    res = _client.get_attachment_text(file_id)
    if res.get("status") != "OK" or not (res.get("text") or "").strip():
        return {"status": res.get("status") or "NOT_FOUND", "files": res.get("files"),
                "message": res.get("message") or "붙임에서 글자를 뽑지 못했습니다 (스캔본·비지원 형식일 수 있음)."}
    out = {"status": "OK", "files": res.get("files")}
    out.update(X.slice_text(res["text"], max_chars, start_char))
    return out


# ---------------------------------------------------------------------------
# 국세청
# ---------------------------------------------------------------------------
@mcp.tool()
def nts_interpretation_changes(keyword: str = "", doc_no: str = "", tax: str = "", status: str = "",
                               page: int = 1, view_count: int = 10) -> dict:
    """국세청 세법해석정비 — 정비로 효력이 정리(삭제)된 옛 해석과 그 대신 남긴 해석(유지사례) 조회.

    국세청은 서로 어긋나거나 법 개정으로 맞지 않게 된 예규를 정기적으로 정비해, 옛 해석을 삭제하고
    대표 해석(유지사례)만 남깁니다 (약 1,000건, 하루 한 번 갱신). **삭제된 해석은 국세청 검색에서
    사라져 '없는 문서'로 보이니, 인용하려던 예규가 안 나오면 doc_no로 여기서 먼저 확인하세요.**
    nts_ruling_search·nts_ruling_get_by_doc_no·verify_citations 결과에도 '해석정비' 표시가 자동으로 붙습니다.

    Args:
        keyword: 정비 요약·사유·사례번호에서 찾을 말 (공백은 AND). 예: "1세대1주택 겸용주택"
        doc_no: 이 문서번호가 삭제됐는지/유지사례인지 (예: "서면-2021-법령해석법인-1922", "재산세과-186")
        tax: 세목 (예: "양도", "법인")
        status: "완료"(정비 완료) | "예정"(정비 예정) — 생략하면 둘 다
        page / view_count: 쪽 (view_count 최대 50)
    """
    def run():
        from server import _maint_index
        import nts_maintenance
        idx = _maint_index()
        if not idx.available():
            return {"status": "UPSTREAM_ERROR", "오류": "세법해석정비 목록을 아직 받지 못했습니다",
                    "_guidance": "잠시 후 다시 시도하세요 — 자료가 없다는 뜻이 아닙니다."}
        res = idx.search(keyword=keyword, tax=tax, doc_no=doc_no, status=status, page=page, view_count=view_count)
        res["status"] = "OK" if res["items"] else "NOT_FOUND"
        res["출처"] = nts_maintenance.SOURCE
        if doc_no and not res["items"]:
            res["message"] = f"'{doc_no}'는 세법해석정비 목록(삭제·유지사례)에 없습니다 — 정비 대상이 아닙니다."
        return res
    return _guarded(run)


@mcp.tool()
def nts_notice_search(keyword: str = "", kind: str = "", notice_id: str = "", version_id: str = "",
                      include_attachment: bool = False, page: int = 1, view_count: int = 10,
                      max_chars: int = 20000, start_char: int = 0) -> dict:
    """국세청 고시·훈령 — 경비율 고시, 기준시가(오피스텔·상업용 건물) 고시, 이자율 고시, 사무처리규정 등.

    법제처 admin_rule_search에 없는 국세청 고시(약 200)·훈령(약 150)을 국세법령정보시스템에서 직접 봅니다.
    1) notice_id 없이 → 목록 (명칭·세목·최종발령일, 최신 발령순).
    2) notice_id → 발령 연혁과 최신 발령본 본문 (version_id로 과거 발령본). 본문이 붙임에만 있는 고시
       (예: 경비율 고시)는 자동으로 붙임(HWP) 글자를 읽어 옵니다 — include_attachment=True면 본문이 있어도 붙임까지.
    응답의 '최신_발령본인가'·발령일을 확인하고, 폐지 고시('…를 폐지합니다')인지도 본문에서 보세요.

    Args:
        keyword: 명칭에서 찾을 말 (예: "경비율", "기준시가", "이자율")
        kind: "고시" | "훈령" (생략하면 둘 다)
        notice_id: 목록의 notice_id
        version_id: 연혁의 version_id (생략하면 최신)
        max_chars / start_char: 긴 붙임은 나눠 읽기 (next_start_char)
    """
    def run():
        if not notice_id:
            return X.nts_notice_search(_client, keyword, kind, page, view_count)
        d = X.nts_notice_detail(_client, notice_id, version_id, kind)
        if d.get("status") != "OK":
            return d
        body = d.pop("본문")
        fid = d.get("file_id")
        if fid and (include_attachment or len(body) < 300):
            att = _nts_attachment(fid, max_chars, start_char)
            d["본문"] = body
            d["붙임"] = att
        else:
            d.update(X.slice_text(body, max_chars, start_char))
        d["출처"] = "국세법령정보시스템 고시·훈령 (taxlaw.nts.go.kr)"
        return d
    return _guarded(run)


@mcp.tool()
def nts_special_case_search(source: str, keyword: str = "", case_no: str = "", tax: str = "",
                            date_from: str = "", date_to: str = "", file_id: str = "",
                            page: int = 1, view_count: int = 10, max_chars: int = 20000,
                            start_char: int = 0) -> dict:
    """납세자보호위원회 심의사례 · 감사원 심사청구 결정 (국세법령정보시스템 수록분).

    source="납보위": 세무조사 대상 선정·조사 범위 확대·중복조사 등 납세자보호위원회 심의사례(약 170건).
    source="감사원": 감사원 심사청구 결정(약 3,100건) — 사건번호(예: 2024심사49)·결정일·세목·요지.
    nts_ruling_search에는 잘 안 걸리는 자료입니다. 목록에는 요지(감사원)까지 오고, 결정 이유 전문은
    붙임이라 결과의 file_id를 file_id에 넣어 다시 부르면 전문(HWP·PDF 글자)을 줍니다.

    Args:
        source: "납보위" | "감사원"
        keyword: 제목·요지·세목에서 찾을 말 (공백은 AND)
        case_no: 감사원 사건번호 (예: "2024심사49")
        tax: 세목 (예: "양도", "법인")
        date_from / date_to: YYYYMMDD (감사원은 결정일, 납보위는 등록일)
        file_id: 목록 항목의 file_id → 전문
        max_chars / start_char: 긴 전문 나눠 읽기
    """
    def run():
        if source not in X.SPECIAL_SOURCES:
            raise ValueError(f"source는 {list(X.SPECIAL_SOURCES)} 중 하나")
        if file_id:
            if not re.fullmatch(r"\d{6,24}", file_id):
                raise ValueError("file_id는 목록 결과의 숫자 file_id를 그대로 넣으세요")
            out = _nts_attachment(file_id, max_chars, start_char)
            out["출처"] = f"국세법령정보시스템 {source} 자료 붙임"
            return out
        res = X.nts_special_search(_client, source, keyword, case_no, tax, date_from, date_to, page, view_count)
        res["출처"] = ("국세법령정보시스템 납세자보호위원회 심의사례" if source == "납보위"
                     else "국세법령정보시스템 감사원 심사청구 결정")
        return res
    return _guarded(run)


@mcp.tool()
def nts_tax_summary_table(code: str = "", keyword: str = "") -> dict:
    """국세청 세목별 요약정보 표 — 고시이자율(당좌대출·금전무상대출·환급가산금·정기금 등)·세목별 세율·가산세.

    code 없이 부르면 표 목록(코드·이름)을, keyword로 목록을 좁힙니다 (예: "이자율", "가산세", "양도").
    code(예: "0107" 부당행위계산부인 당좌대출 이자율)를 주면 그 표를 '칸 | 칸' 줄로 줍니다.
    **이 요약표는 국세청이 손으로 고치는 안내 자료라 최근 개정이 늦게 반영될 수 있습니다** — 표의 근거
    조문(예: 국세기본법 시행규칙 제19조의3)을 law_article_as_of로 확인해 현재 수치를 대조하세요.
    """
    def run():
        fetch = lambda u: _nts_static_get(u)  # noqa: E731
        codes = X.nts_summary_codes(fetch)
        if not code:
            items = [{"code": k, "이름": v} for k, v in codes.items()
                     if all(t in v for t in re.split(r"\s+", keyword.strip()) if t)]
            return {"status": "OK" if items else "NOT_FOUND", "items": items}
        if code not in codes:
            raise ValueError(f"code {code}는 목록에 없습니다 — code 없이 불러 목록을 보세요")
        text = X.parse_summary_page(fetch(f"{X.NTS_BASE}/html/U_{code}.html"))
        return {"status": "OK" if text else "NOT_FOUND", "code": code, "이름": codes[code], "본문": text,
                "출처": f"국세법령정보시스템 세목별 요약정보 ({X.NTS_BASE}/bg/USEBGG001M.do)",
                "주의": "안내용 요약표 — 근거 조문의 현행 수치를 law_article_as_of로 대조하세요."}
    return _guarded(run)


def _nts_static_get(url: str) -> str:
    """국세청 정적 화면 GET (NTS 세션·스로틀 재사용)."""
    _client._throttle()
    r = _client.session.get(url, timeout=_client.timeout, verify=_client.verify_ssl)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


# ---------------------------------------------------------------------------
# 지방세 (olta.re.kr)
# ---------------------------------------------------------------------------
_RULE_CACHE = X._TTLCache(24 * 3600)


def _operating_rules(law: str) -> list:
    code = X.RULE_LAWS[law]

    def load():
        html = _olta_client._request("GET", X.RULE_URL, params={"menuNo": "8010100", "upperMenuId": "8010000",
                                                                 "LawType": code})
        rows = X.parse_operating_rules(html, law)
        if not rows:
            raise OltaParseError(f"{law} 운영예규를 화면에서 찾지 못했습니다 (화면 개편 가능성)")
        return rows
    return _RULE_CACHE.get(code, load)


def _olta_attachment(atch_file_id: str, file_sn: str, max_chars: int, start_char: int) -> dict:
    url = f"{X.FILE_URL}?atchFileId={atch_file_id}&fileSn={file_sn}"
    _olta_client._throttle()
    r = _olta_client.session.get(X.FILE_URL, params={"atchFileId": atch_file_id, "fileSn": file_sn},
                                 timeout=max(_olta_client.timeout, 60), verify=_olta_client.verify_ssl, stream=True)
    r.raise_for_status()
    content = r.raw.read(_MAX_ATTACHMENT_BYTES + 1, decode_content=True)
    if len(content) > _MAX_ATTACHMENT_BYTES:
        return {"status": "OK", "다운로드": url, "message": "붙임이 20MB를 넘어 글자를 읽지 않았습니다 — 링크로 받으세요."}
    from hwp_text import HwpExtractError
    try:
        kind, text = X.attachment_text(content)
    except HwpExtractError as e:
        return {"status": "OK", "다운로드": url, "message": f"글자를 뽑을 수 없는 형식입니다 ({e}) — 링크로 받으세요."}
    if not text.strip():
        return {"status": "OK", "형식": kind, "다운로드": url,
                "message": f"{kind} 붙임은 글자를 뽑지 않습니다 (표·압축 파일 등) — 링크로 받으세요."}
    out = {"status": "OK", "형식": kind, "다운로드": url}
    out.update(X.slice_text(text, max_chars, start_char))
    return out


@mcp.tool()
def olta_reference(kind: str, keyword: str = "", law: str = "", article: str = "", rule_no: str = "",
                   article_id: str = "", attachment_no: int = 0, page: int = 1, view_count: int = 10,
                   max_chars: int = 20000, start_char: int = 0) -> dict:
    """지방세 실무 기준자료 (지방세법령정보시스템 olta.re.kr).

    kind="운영예규": 행정안전부 지방세 운영예규(기본통칙 — 지방세기본법·징수법·지방세법·특례제한법 약 670개).
        law(예: "지방세법")·article(예: "제6조")·rule_no(예: "6-1")·keyword(공백 AND)로 찾습니다.
        조문별 실무 해석 기준이라 취득세 과세대상·감면 추징 판단에 먼저 보세요.
    kind="훈령예규고시"|"시가표준액"|"입법예고"|"별표서식"|"참고자료": olta 게시판.
        - 훈령예규고시: 감면조례 총량비율·생애최초 감면 운영기준·오피스텔 표준가격기준액 고시 등
        - 시가표준액: 연도별 건축물·기타물건 시가표준액 조정기준·업무요령
        - 입법예고: 지방세 시행령·시행규칙 개정안 / 별표서식: 시행규칙 별지서식 / 참고자료: 연구원 자료
        keyword로 제목·내용 검색, article_id로 글 본문과 첨부 목록, attachment_no(1부터)로 그 첨부의 글자
        (HWP·HWPX·PDF; 압축·엑셀은 다운로드 링크만)를 봅니다.

    Args:
        kind: 위 6가지 중 하나
        keyword / law / article / rule_no: 운영예규 검색 조건
        article_id: 게시판 글 번호 (목록의 article_id)
        attachment_no: 글의 몇 번째 첨부를 읽을지 (1부터)
        page / view_count: 목록 쪽 (게시판은 한 쪽 10건 고정)
        max_chars / start_char: 긴 본문 나눠 읽기
    """
    def run():
        if kind == "운영예규":
            laws = [law] if law else list(X.RULE_LAWS)
            for name in laws:
                if name not in X.RULE_LAWS:
                    raise ValueError(f"law는 {list(X.RULE_LAWS)} 중 하나")
            rows = [r for name in laws for r in _operating_rules(name)]
            hits = X.search_operating_rules(rows, keyword, article, rule_no)
            items, pg, vc = X._page(hits, page, view_count)
            full = bool(rule_no) or len(hits) <= 3
            if not full:   # 목록에선 본문을 줄여 싣는다 — rule_no로 다시 부르면 전체
                items = [{**r, "본문": r["본문"][:300] + ("…" if len(r["본문"]) > 300 else "")} for r in items]
            return {"status": "OK" if items else "NOT_FOUND", "total_count": len(hits), "page": pg, "items": items,
                    "출처": "지방세법령정보시스템 운영예규 (olta.re.kr/ordinance/basicGeneralPrincipleView.do)",
                    **({} if full else {"안내": "본문은 300자까지 — rule_no로 다시 부르면 전체"})}
        if kind not in X.BOARDS:
            raise ValueError(f"kind는 '운영예규' 또는 {list(X.BOARDS)} 중 하나")
        bbs_id, menu, upper = X.BOARDS[kind]
        if article_id:
            if not re.fullmatch(r"\d{1,12}", article_id):
                raise ValueError("article_id는 목록의 숫자 article_id")
            html = _olta_client._request("GET", X.BOARD_ARTICLE_URL, params={
                "nttId": article_id, "bbsId": bbs_id, "menuNo": menu, "upperMenuId": upper})
            a = X.parse_board_article(html)
            if a is None:
                raise OltaParseError("게시글 화면 구조가 예상과 다릅니다")
            for i, f in enumerate(a["첨부"], 1):
                f["attachment_no"] = i
                f["다운로드"] = f"{X.FILE_URL}?atchFileId={f.pop('atch_file_id')}&fileSn={f.pop('file_sn')}"
            if attachment_no:
                if not 1 <= attachment_no <= len(a["첨부"]):
                    raise ValueError(f"attachment_no는 1~{len(a['첨부'])}")
                link = a["첨부"][attachment_no - 1]["다운로드"]
                m = re.search(r"atchFileId=([^&]+)&fileSn=(\d+)", link)
                att = _olta_attachment(m.group(1), m.group(2), max_chars, start_char)
                return {"status": att.pop("status"), "제목": a["제목"], "작성일": a["작성일"],
                        "첨부": a["첨부"][attachment_no - 1]["이름"], **att}
            body = a.pop("본문")
            a.update(X.slice_text(body, max_chars, start_char))
            a["status"] = "OK"
            a["출처"] = f"지방세법령정보시스템 {kind} 게시판"
            return a
        html = _olta_client._request("GET", X.BOARD_LIST_URL, params={
            "bbsId": bbs_id, "menuNo": menu, "upperMenuId": upper, "pageIndex": max(int(page or 1), 1),
            "searchCnd": "allu", "searchWrd": keyword or ""})
        res = X.parse_board_list(html)
        if res is None:
            raise OltaParseError("게시판 목록 화면 구조가 예상과 다릅니다")
        res.update({"status": "OK" if res["items"] else "NOT_FOUND", "page": max(int(page or 1), 1),
                    "출처": f"지방세법령정보시스템 {kind} 게시판"})
        return res
    return _guarded(run)


# ---------------------------------------------------------------------------
# 법제처 부처 1차 해석
# ---------------------------------------------------------------------------
def _law_guard(fn):
    try:
        return fn()
    except LawGoKrAuthError as e:
        return {"status": "AUTH_ERROR", "오류": mask_oc(e),
                "_guidance": "인증 문제이므로 자료 부존재로 해석하지 말 것 — 서버 관리자 확인 필요"}
    except LawGoKrNotFound as e:
        return {"status": "NOT_FOUND", "오류": mask_oc(e)}
    except (LawGoKrError, ValueError) as e:
        return {"status": "INVALID_INPUT", "오류": mask_oc(e)}
    except (LawGoKrUpstreamError, requests.exceptions.RequestException) as e:
        logger.error("law.go.kr 접속 실패: %s", mask_oc(e))
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}"),
                "_guidance": "law.go.kr 접속 실패 — 자료가 없다는 뜻이 아니니 잠시 후 다시 시도하세요."}
    except Exception as e:  # noqa: BLE001
        logger.exception("부처 해석 조회 실패")
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}")}


@mcp.tool()
def ministry_interpretation_search(org: str, keyword: str = "", serial: str = "", body_search: bool = False,
                                   date_from: str = "", date_to: str = "", sort: str = "date_desc",
                                   page: int = 1, display: int = 10, max_chars: int = 20000) -> dict:
    """중앙부처 1차 법령해석 (국가법령정보센터 공식 API) — 행정안전부 지방세 해석, 관세청 해석 등.

    법제처 법령해석례(law_interpretation_search)와 달리 각 부처가 직접 회신한 질의회신입니다.
    지방세(취득세·재산세 감면 등)는 org="행정안전부"(약 3,300건), 관세는 org="관세청"(약 500건).
    그 밖에 국토교통부·고용노동부·보건복지부·해양수산부 등. 재정경제부·국세청 해석은 목록만 오고
    본문은 국세법령정보시스템에 있으니 안건번호로 nts_ruling_get_full_text를 쓰세요.

    Args:
        org: 기관명 — "행정안전부"(약칭 "행안부"·"지방세"), "관세청", "국토교통부", "고용노동부", "보건복지부",
             "해양수산부", "과학기술정보통신부", "기후에너지환경부", "조달청", "산업통상부", "농림축산식품부",
             "재정경제부"(목록만), "국세청"(목록만)
        keyword: 검색어 (기본은 안건명 검색, body_search=True면 본문까지)
        serial: 목록의 serial → 질의요지·회답·이유·관련법령 전문
        date_from / date_to: 해석일자 범위 YYYYMMDD
        sort: "date_desc"(해석일 최신순, 기본) | "date_asc" | "relevance"(이름순)
        page / display: 쪽 (display 최대 100)
    """
    def run():
        name, code = X.resolve_ministry(org)
        target = f"{code}CgmExpc"
        if serial:
            if code in X.LINK_ONLY:
                raise ValueError(f"{name} 해석은 본문이 국세법령정보시스템에 있습니다 — 안건번호로 nts_ruling_get_full_text")
            if not re.fullmatch(r"\d{1,12}", serial):
                raise ValueError("serial은 목록의 숫자 serial")
            d = X.parse_ministry_detail(_law_get("lawService.do", target=target, ID=serial))
            if not d:
                raise LawGoKrNotFound(f"{name} 해석 본문 없음 (serial {serial})")
            text_keys = ("질의요지", "회답", "이유")
            for k in text_keys:
                if k in d and len(d[k]) > max_chars:
                    d[k] = d[k][:max_chars] + "…(잘림)"
            return {"status": "OK", **d, "출처": f"국가법령정보센터 {name} 법령해석 (law.go.kr, target={target})"}
        if not keyword.strip():
            raise ValueError("keyword를 주세요 (목록 검색)")
        f, t = re.sub(r"\D", "", date_from or ""), re.sub(r"\D", "", date_to or "")
        params = {"target": target, "query": keyword, "display": min(max(int(display or 10), 1), 100),
                  "page": max(int(page or 1), 1), "search": 2 if body_search else 1,
                  "sort": {"date_desc": "ddes", "date_asc": "dasc", "relevance": "lasc"}.get(sort, "ddes")}
        if f or t:
            params["explYd"] = f"{f or '19000101'}~{t or '29991231'}"
        res = X.parse_ministry_list(_law_get("lawSearch.do", **params))
        res.update({"status": "OK" if res["items"] else "NOT_FOUND", "기관": name,
                    "출처": f"국가법령정보센터 {name} 법령해석 (law.go.kr)"})
        if code in X.LINK_ONLY:
            res["안내"] = "본문은 국세법령정보시스템에 있습니다 — 안건번호로 nts_ruling_get_full_text"
        return res
    return _law_guard(run)
