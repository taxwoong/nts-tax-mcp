"""
server.py (v3)
국세법령정보시스템(taxlaw.nts.go.kr) + 지방세법령정보시스템(olta.re.kr) 통합검색 MCP 서버

[국세] 사전답변 / 서면질의 / 질의회신 (국세청·기획재정부·법제처)
       조세심판원 심판결정례(국세) + 국세청 심사청구 결정례 + 법원 판례 + 법령
[지방세] 조세심판원 결정례(지방세) + 감사원 심사결정례 + 헌법재판소 결정례
         + 법원판례 + 법제처/행정안전부 유권해석 + 자치단체 질의회신

두 시스템은 서로 다른 사건번호 체계를 씁니다 (국세: 조심-YYYY-[지역청코드]-NNNN,
지방세: 조심YYYY지NNNN). 실제 겹치는 문서는 거의 없지만, 만일을 대비해
nts_and_olta_precedent_search 도구는 문서번호 정규화 기반으로 중복을 제거합니다.

로컬 실행:
    python server.py
    (기본: http://0.0.0.0:8000/mcp 로 streamable-http 서비스)

배포(Railway 등):
    환경변수 PORT 를 자동으로 읽어 바인딩합니다.
"""

import copy
import json
import logging
import os
import re
from typing import Optional

import requests

from mcp_compat import PORT, make_server  # mcp 1.x(FastMCP)·2.x(MCPServer) 양쪽 (mcp_compat.py)

from nts_tax_ruling_search import NtsTaxLawClient, NtsParseError, COLLECTIONS
from olta_tax_ruling_search import (
    OltaTaxLawClient, OltaParseError, ALL_CATEGORY_KEYS, normalize_doc_no,
    SORT_OPTIONS as OLTA_SORT_OPTIONS,
)
from law_go_kr import (LawGoKrClient, LawGoKrError, LawGoKrAuthError, LawGoKrNotFound,
                       LawGoKrUpstreamError, mask_oc, parse_tax_tribunal_no, normalize_case_no)

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("nts-tax-mcp")

SERVER_INSTRUCTIONS = (
        "대한민국 국세법령정보시스템(taxlaw.nts.go.kr) + 지방세법령정보시스템(olta.re.kr) "
        "통합검색 도구입니다. 국세(사전답변·질의회신·조세심판원·법원판례)는 nts_ruling_search, "
        "지방세(취득세·재산세 등 행안부 질의회신(유권해석)·조세심판원·감사원·헌재·자치단체 질의회신)는 olta_ruling_search를 "
        "사용하세요(기본 정확도순이라 옛 자료가 위에 올 수 있으니 최근 사례는 sort='date_desc').국세/지방세를 모두 아우르는 질문이면 nts_and_olta_precedent_search로 "
        "한 번에 검색하고 중복 없이 결과를 받을 수 있습니다. 답변 초안에 인용한 문서번호는 "
        "verify_citations로 실존 여부를 일괄 검증할 수 있고, 답변 초안 글 전체를 verify_citations(text=…)에 "
        "넣으면 법령 조문 인용(실존·삭제·숫자 대조, 숫자가 본문에 없으면 부칙 특례까지)과 글 속 문서번호를 함께 "
        "검증합니다 — 의견서·답변을 내기 전에 쓰세요. 기본통칙·집행기준은 "
        "nts_ruling_search(statute_types=['기본통칙','집행기준'])로 찾고, 집행기준 전문·조문별 목록은 "
        "nts_enforcement_standard로 보세요 — 법제처 admin_rule_search에는 없습니다.\n"
        "**국세청 세법해석정비**: 정비로 삭제된 예규는 국세청 검색에서 사라지거나 옛 결론 그대로 남아 있습니다 — "
        "검색·조회·verify_citations 결과에 '해석정비' 표시(삭제된 해석·유지사례)가 붙으면 삭제된 해석은 인용하지 "
        "말고 유지사례를 보세요(자세히는 nts_interpretation_changes). 최근 새로 등록된 예규·판례는 "
        "nts_ruling_search(date_base='registered', sort='registered_desc', date_from=…)로 찾습니다.\n"
        "**그 밖의 자료**: 국세청 고시(경비율·기준시가·이자율 고시)·훈령은 nts_notice_search, 고시이자율·세율·가산세 "
        "요약표는 nts_tax_summary_table, 납세자보호위원회 심의사례·감사원 심사청구 결정은 nts_special_case_search, "
        "지방세 운영예규(기본통칙)와 행정안전부 고시·시가표준액 자료는 olta_reference, 행정안전부(지방세)·관세청 등 "
        "부처가 직접 회신한 해석은 ministry_interpretation_search를 쓰세요.\n"
        "**조세심판원 결정은 국세법령정보시스템에 다 있지 않습니다** — 국세청 쪽에서 못 찾았다고 "
        "실존하지 않는다고 단정하지 마세요. 문서번호 조회·전문·인용 검증 도구는 조심·국심 번호를 "
        "국가법령정보센터(법제처) 조세심판원 재결례에서 자동으로 다시 찾습니다. 주제(키워드) 검색 — "
        "nts_ruling_search의 심판·판례 검색과 nts_and_olta_precedent_search — 은 국가법령정보센터 조세심판원 "
        "결정을 law_tax_tribunal 묶음으로 함께 돌려주니(국세청 결과와 겹치는 건 제외) 반드시 같이 검토하세요. "
        "이 묶음은 의결일 최신순이라, 사용자가 검토 시점을 밝히지 않았으면 최신 사례를 원하는지 검토 대상 거래의 "
        "과세기간·처분 시점 전후 사례가 필요한지 한 번 되물은 뒤 date_from/date_to로 다시 찾으세요(시점이 이미 "
        "정해졌으면 묻지 말 것). "
        "더 넓게(다음 쪽·본문 검색·의결일 범위) 찾을 때는 tax_tribunal_decision_search(법제처, 조세심판원 결정 "
        "약 14만 건, 국세·지방세, 전문 포함)를 쓰세요.\n"
        "**검색 결과의 본문은 전문이 아니라 검색어 주변 스니펫입니다** — 심판·심사는 "
        "'결정내용은 붙임과 같습니다.'만 나옵니다. 결정 이유·처분개요·청구주장·사실관계가 "
        "필요하면 검색으로 문서번호를 찾은 뒤 nts_ruling_get_full_text로 전문을 읽으세요. "
        "사실관계 비교나 쟁점 분석에는 요지만으로 결론을 내지 말고 반드시 전문을 확인해야 합니다.\n"
        "**법제처 법령 도구(law_*)**: 법령 문안과 수치(세율·한도·연령·기간)는 학습지식이 아니라 도구 "
        "응답을 근거로 쓰세요 — 기억과 다르면 도구 응답을 따르고 그 차이를 사용자에게 알리세요. 현행 "
        "조문은 law_article_as_of(as_of_date 생략 = 오늘)로 확인하고, 인용할 때는 적용시행본(시행일자·"
        "공포번호)과 기준일을 함께 밝히세요. 최근 개정과 경과 특례는 본문이 아니라 부칙에 있으니 "
        "law_addenda_search(article_no)로 확인하세요(예: 자녀세액공제 연령기준 — 소득세법 제59조의2는 "
        "'13세 이상'이지만 2026년 과세기간분은 2026.4.21 개정 부칙 특례로 '9세 이상'). law_article_as_of 응답에 "
        "부칙_확인이 붙어 있으면 본문과 다르게 적용되는 부칙(특례·경과조치)이 있다는 뜻이니 반드시 반영하세요. "
        "세율표·내용연수표·과태료 기준 같은 별표·별지서식은 law_article_as_of(article_no='별표 6', 목록은 '별표'+query)로 "
        "봅니다. 판례를 조문 기준으로 찾을 때는 court_case_search(ref_law='법인세법 제52조'). 응답에 "
        "시행예정_부분이 있으면 그 부분은 아직 시행 전이니 시행일과 함께 안내하고, 과거 기준일 응답의 "
        "공포본_참고·주의도 따르세요. 아직 국회 계류 중인 개정안(예: 2026년 세제개편안)은 공포 전이라 "
        "현행 법령 도구에 나오지 않는 것이 정상입니다. 법령 조문 도구(law_article_as_of·"
        "law_article_diff)의 NOT_FOUND는 조문이 없다고 단정하지 말고 신설 전·조번호 오류 가능성을 "
        "확인하세요(law_history_search로 최근 개정 확인).\n"
        "모든 도구 응답의 status 필드 해석: OK(정상) · NOT_FOUND(검색은 성공했고 결과 없음 — "
        "자료 부존재로 판단해도 됨, 단 법령 조문 도구는 위 안내를 따를 것) · UPSTREAM_ERROR/PARSE_ERROR(원천 사이트 접근·해석 실패 — "
        "자료가 없다고 절대 단정하지 말 것) · AUTH_ERROR(law.go.kr 인증 실패 — 부존재와 무관, "
        "서버 관리자 확인 필요) · INVALID_INPUT(입력 형식 오류)."
    )

mcp = make_server("nts-tax-ruling", SERVER_INSTRUCTIONS)

# ---------------------------------------------------------------------------
# 오류 응답 계약: 원천 접근 실패와 '결과 0건'을 구분해서 반환한다.
# 실패를 0건처럼 보이게 두면 LLM이 "해당 자료 없음"으로 단정하는 사고가 난다.
# ---------------------------------------------------------------------------
_UPSTREAM_GUIDE = (
    "원천 사이트 접속에 실패했습니다. 검색 결과가 '없다'는 뜻이 아니므로 자료 부존재로 "
    "단정하지 마세요. 잠시 후 재시도하거나, 사용자에게 일시 장애 가능성을 알리세요."
)
_PARSE_GUIDE = (
    "응답은 받았으나 예상한 구조가 아닙니다(사이트 개편 가능성). 자료 부존재로 단정하지 "
    "마세요. 이 오류가 반복되면 서버 관리자에게 파서 업데이트가 필요함을 알려야 합니다."
)


def _tool_guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (NtsParseError, OltaParseError) as e:
        logger.error("파싱 실패: %s", e)
        return {"status": "PARSE_ERROR", "오류": str(e), "_guidance": _PARSE_GUIDE}
    except requests.exceptions.RequestException as e:
        logger.error("원천 접속 실패: %s", e)
        return {"status": "UPSTREAM_ERROR", "오류": f"{type(e).__name__}: {e}",
                "_guidance": _UPSTREAM_GUIDE}
    except ValueError as e:
        return {"status": "INVALID_INPUT", "오류": str(e)}
    except Exception as e:  # noqa: BLE001 — status 없는 응답이 나가지 않도록 최종 방어
        logger.exception("도구 호출 실패")
        return {"status": "UPSTREAM_ERROR", "오류": f"{type(e).__name__}: {e}",
                "_guidance": _UPSTREAM_GUIDE}

# ---------------------------------------------------------------------------
# 응답 총량 상한
#
# 검색 응답은 대화 컨텍스트로 그대로 들어간다. 기본값(view_count=5, 본문 off)이면
# 1만 자 안쪽이지만, view_count를 크게 올리면 컬렉션 수만큼 곱해져 수만 자가 된다.
# 원천이 주는 순서대로 다 넘기는 대신 상한을 두고, 넘치면 뒤에서부터 덜어낸다.
# ---------------------------------------------------------------------------
_RESPONSE_CHAR_CAP = int(os.environ.get("NTS_RESPONSE_CHAR_CAP", "30000"))


def _response_size(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, default=str))


def _cap_response(result, cap: int = _RESPONSE_CHAR_CAP):
    """컬렉션별 items를 한 건씩 덜어내 응답 총량을 cap 이하로 맞춘다."""
    if not isinstance(result, dict) or _response_size(result) <= cap:
        return result

    # 컬렉션은 최상위(nts_ruling_search)에도 있고 한 단계 안쪽에도 있다
    # (nts_and_olta_precedent_search의 olta_precedent 아래 카테고리별 묶음)
    def _collect(node, depth=0):
        found = []
        if not isinstance(node, dict) or depth > 2:
            return found
        for v in node.values():
            if not isinstance(v, dict):
                continue
            if isinstance(v.get("items"), list):
                found.append(v)
            else:
                found.extend(_collect(v, depth + 1))
        return found

    colls = _collect(result)
    if not colls:
        return result

    def _notice(n: int) -> str:
        return (f"응답이 상한({cap:,}자)을 넘어 뒤쪽 {n}건을 생략했습니다. "
                f"컬렉션별 총 건수(total_count)는 생략 전 기준 그대로입니다. "
                f"더 보려면 page를 올리거나, collections로 범위를 좁혀 다시 조회하세요.")

    # 안내 문구도 응답에 실리므로 그만큼 미리 빼둔다 — 안 그러면 상한을 넘겨 끝난다
    budget = cap - len(_notice(9999)) - len('"_잘림": ,')

    dropped = 0
    # 항목이 가장 많은 컬렉션부터 떼어낸다 — 한 컬렉션만 통째로 날아가지 않도록.
    # 컬렉션마다 최소 1건은 남긴다(무엇이 걸렸는지는 보여야 한다).
    while _response_size(result) > budget:
        target = max(colls, key=lambda c: len(c["items"]))
        if len(target["items"]) <= 1:
            break
        target["items"].pop()
        dropped += 1

    if dropped:
        result["_잘림"] = _notice(dropped)
    return result


# 클라이언트는 서버 프로세스 전역에서 재사용 (세션 쿠키·캐시 재사용을 위함)
# 사내망/프록시 환경에서 인증서 오류가 나면 환경변수 *_VERIFY_SSL=false 로 임시 우회 가능
_nts_verify_ssl = os.environ.get("NTS_VERIFY_SSL", "true").lower() != "false"
_olta_verify_ssl = os.environ.get("OLTA_VERIFY_SSL", "true").lower() != "false"
_cache_ttl = int(os.environ.get("NTS_CACHE_TTL", "300"))
_min_interval = float(os.environ.get("NTS_MIN_REQUEST_INTERVAL", "0.5"))

_client = NtsTaxLawClient(
    verify_ssl=_nts_verify_ssl,
    cache_ttl=_cache_ttl,
    min_request_interval=_min_interval,
)

_olta_client = OltaTaxLawClient(
    verify_ssl=_olta_verify_ssl,
    cache_ttl=_cache_ttl,
    min_request_interval=_min_interval,
)


# ---------------------------------------------------------------------------
# 세법해석정비 표시 (v5.15) — 정비로 삭제된 예규를 인용하지 않게 검색·조회·검증 결과에 붙인다
# ---------------------------------------------------------------------------
def _maint_index():
    import nts_maintenance
    idx = nts_maintenance.default_index()
    idx.ensure(lambda: NtsTaxLawClient(verify_ssl=_nts_verify_ssl, timeout=90), wait=True)
    return idx


def _maint_note(doc_no):
    if not doc_no:
        return None
    try:
        return _maint_index().note(str(doc_no))
    except Exception as e:  # noqa: BLE001 — 표시는 부가 기능이라 본 응답을 막지 않는다
        logger.warning("세법해석정비 표시 실패: %s", e)
        return None


def _annotate_maintenance(res):
    """국세청 검색 결과(컬렉션별 items)에 해석정비 표시를 붙인다. 붙인 건수를 돌려준다."""
    if not isinstance(res, dict):
        return 0
    n = 0
    for v in res.values():
        if isinstance(v, dict) and isinstance(v.get("items"), list):
            for it in v["items"]:
                if isinstance(it, dict):
                    note = _maint_note(it.get("doc_no"))
                    if note:
                        it["해석정비"] = note
                        n += 1
    if isinstance(res.get("items"), list):
        for it in res["items"]:
            if isinstance(it, dict):
                note = _maint_note(it.get("doc_no"))
                if note:
                    it["해석정비"] = note
                    n += 1
    return n


@mcp.tool()
def nts_ruling_search(
    keyword: str,
    collections: Optional[list] = None,
    page: int = 1,
    view_count: int = 5,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    sort: str = "relevance",
    tax_type_filter: Optional[str] = None,
    include_full_text: bool = False,
    statute_types: Optional[list] = None,
    date_base: str = "decision",
) -> dict:
    """
    국세법령정보시스템 통합검색.

    사전답변·서면질의·질의회신(국세청/기획재정부/법제처), 조세심판원 심판청구,
    국세청 심사청구, 법원 판례, 법령·기본통칙·집행기준을 키워드로 검색합니다.
    **기본통칙·집행기준은 이 도구로 찾습니다** (법제처 admin_rule_search에는 없음).

    Args:
        keyword: 검색어 (예: "조정대상지역", "부당행위계산 부인")
        collections: 검색할 범위. 생략시 전체 검색.
            선택 가능 값: "form"(별표서식), "statute"(법령 조문·기본통칙·집행기준·국세청 훈령·고시·조세조약이
            섞여 옴 — 검색어가 든 조각이지 조문 전체가 아니니 정확한 문안은 law_article_as_of로 확인),
            "ruling"(사전답변·서면질의·질의회신), "precedent"(심판·심사·판례),
            "old_ruling"(구 법령해석자료·연도별 집행기준 책자 목록), "intl"(국제조세 해설), "hometax"(홈택스 상담사례)
        statute_types: statute 안에서 이 종류만 받기 — "법령", "기본통칙", "집행기준", "훈령", "고시",
            "조세조약" 중 하나 이상 (예: ["기본통칙", "집행기준"]). 섞여 오면 view_count 몇 건 안에
            조문이 먼저 차서 통칙·집행기준이 밀려나므로, 통칙·집행기준을 찾을 때는 이 값을 주세요.
            주면 collections를 생략해도 statute만 검색합니다. 집행기준 본문은 국세청 검색 응답에 없어
            서버가 받아 둔 집행기준 책자에서 채웁니다(source_book에 판 날짜, 1,000자 상한 — 전문은
            nts_enforcement_standard).
        page: 페이지 번호 (1부터 시작). "더 보여줘" 같은 후속 요청시 2, 3...으로 증가
        view_count: 컬렉션별로 가져올 결과 개수 (기본 5). 넓게 훑어야 할 때만 늘리세요 —
            컬렉션 7개에 곱해지므로 20으로 올리면 최대 140건이 한 번에 돌아옵니다
        date_from: 검색 시작일 YYYYMMDD (선택) — 국세청 서버가 기간으로 걸러 total_count도 기간 기준
        date_to: 검색 종료일 YYYYMMDD (선택)
        date_base: 기간 기준 — "decision"(생산·결정일, 기본) | "registered"(국세청 시스템 등록일).
            **'최근 새로 올라온 예규·판례'는 date_base="registered" + date_from(예: 한 달 전) +
            sort="registered_desc"** 로 찾습니다 — 예전 해석이라도 최근 등록된 것까지 걸립니다.
            검색어는 비울 수 없으니 넓게 보려면 세목명(예: "양도소득세")이나 "세"를 쓰세요.
        sort: "relevance"(정확도순, 기본) | "date_desc"(최신순) | "date_asc"(오래된순) |
            "registered_desc"(등록일 최신순)
        tax_type_filter: 특정 세목만 보고 싶을 때 (예: "양도소득세", "부가가치세").
            결과의 세목명에 이 문자열이 포함된 것만 남깁니다.
        include_full_text: True로 주면 content/detail_content를 함께 반환합니다(기본 False).
            **이건 전문이 아니라 검색어 주변 500~900자 스니펫입니다** — 심판·심사의
            content는 "결정내용은 붙임과 같습니다." 상수라 아무 정보가 없습니다.
            켜면 응답이 두 배가 되지만 얻는 건 발췌뿐이므로 거의 켤 일이 없습니다.
            전문이 필요하면 nts_ruling_get_full_text를 쓰세요.

    Returns:
        컬렉션별 총 건수와 결과 목록(제목, 문서번호, 출처기관, 날짜, 세목, 요지, 붙임 파일 ID).
        검색 결과가 전혀 없으면 "_guidance" 키에 안내 메시지가 포함됩니다.
        심판·판례(precedent)를 검색하면 "law_tax_tribunal"에 국가법령정보센터(법제처) 조세심판원
        결정을 함께 줍니다 — 국세청 시스템에 없는 심판례가 있으므로 꼭 같이 보세요. 이번 국세청
        결과에 나온 결정은 빼고 의결일 최신순으로, view_count만큼(최대 20) 줍니다.

    권장 흐름: 이 도구로 요지를 훑어 후보를 좁힌 뒤,
    필요한 문서만 nts_ruling_get_full_text(문서번호)로 전문을 읽습니다.
    """
    collection_codes = None
    if collections:
        # 무효 이름을 조용히 버리면 전부 무효일 때 빈 리스트가 넘어가 collection=""로
        # 검색되거나(nts), 필터가 통째로 해제된다(olta) — 명시적 오류로 되돌린다
        unknown = [c for c in collections if c not in COLLECTIONS]
        if unknown:
            return {"status": "INVALID_INPUT",
                    "오류": f"지원하지 않는 collections 값: {unknown} "
                            f"(가능: {list(COLLECTIONS.keys())})"}
        collection_codes = [COLLECTIONS[c] for c in collections]

    res = _tool_guard(
        _client.search,
        keyword=keyword,
        collections=collection_codes,
        page=page,
        view_count=view_count,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        tax_type_filter=tax_type_filter,
        include_full_text=include_full_text,
        statute_types=statute_types,
        date_base=date_base,
    )
    # 클라이언트 캐시는 같은 dict를 돌려준다 — 여기서 키를 덧붙이거나 _cap_response가 항목을 덜어내면
    # 캐시까지 바뀌므로 복사본에 작업한다
    res = copy.deepcopy(res)
    if _annotate_maintenance(res) and isinstance(res, dict):
        res["해석정비_안내"] = ("'해석정비'가 붙은 항목은 국세청 세법해석정비 목록에 있는 해석입니다 — '정비로 삭제된 "
                            "해석'은 인용하지 말고 유지사례를 보세요 (nts_interpretation_changes로 자세히).")
    # 심판·판례를 찾는 검색이면 국가법령정보센터 조세심판원 결정도 같이 찾아 붙인다 — 국세청에는
    # 조세심판원 결정이 다 있지 않다 (2026-11-23 실측: 주제 검색 표본 30건 중 4건이 국세청에 없음)
    searched_precedent = (collections and "precedent" in collections) or (not collections and not statute_types)
    if searched_precedent and isinstance(res, dict) and res.get("status") != "INVALID_INPUT":
        nts_items = (res.get("precedent") or {}).get("items") or []
        # 법제처 조세심판원 묶음의 기간은 의결일 기준이다 — 등록일 기준 검색이면 기간을 넘기지 않는다
        tt_from, tt_to = (date_from, date_to) if date_base in ("decision", "DCM_RGT_DTM") else (None, None)
        res["law_tax_tribunal"] = _tt_topic_section(
            keyword, view_count, page, tt_from, tt_to, tax_type_filter,
            exclude=_tt_keys(it.get("doc_no") for it in nts_items))
    return _cap_response(res)


@mcp.tool()
def nts_ruling_get_by_doc_no(doc_no: str) -> dict:
    """
    사건번호/문서번호로 특정 문서를 바로 조회합니다.

    이미 사건번호를 알고 있을 때(예: 검색 결과에서 봤거나, 다른 자료에서 인용된 경우)
    다시 키워드 검색을 거치지 않고 바로 본문을 확인할 때 사용합니다.

    Args:
        doc_no: 사건번호/문서번호. 예:
            "조심-2023-서-9465" (조세심판원 심판결정례)
            "서면-2019-법규재산-4276" (국세청 서면질의)
            "기획재정부 재산세제과-73" (기획재정부 유권해석)

    Returns:
        found: 일치하는 문서를 찾았는지 여부
        items: 일치하는 문서 목록 (요지 + 검색 스니펫)
        message: 못 찾은 경우 안내 메시지

    주의: 여기서 나오는 content/detail_content는 전문이 아니라 검색 스니펫입니다
    (심판·심사의 content는 "결정내용은 붙임과 같습니다." 상수).
    결정 이유·처분개요·청구주장·사실관계가 필요하면
    nts_ruling_get_full_text를 사용하세요.

    조세심판원 결정(조심·국심)이 국세법령정보시스템에 없으면 국가법령정보센터(법제처) 조세심판원
    재결례에서 자동으로 다시 찾습니다 — 응답의 '출처'를 확인하세요.
    """
    res = copy.deepcopy(_with_tt_lookup(doc_no, _tool_guard(_client.get_by_doc_no, doc_no)))
    return _with_maintenance(doc_no, res)


def _with_maintenance(doc_no: str, res):
    """문서번호 조회·전문 응답에 해석정비 표시. 정비로 삭제돼 국세청에서 사라진 해석이면 '없는 문서'로
    읽히지 않게 상태를 바꾼다 (실측: 서면-2021-법령해석법인-1922는 조회 NOT_FOUND, 정비 목록에는 있음)."""
    if not isinstance(res, dict):
        return res
    _annotate_maintenance(res)
    note = _maint_note(doc_no)
    if not note:
        return res
    res["해석정비"] = note
    if res.get("status") == "NOT_FOUND" and "삭제" in note.get("상태", ""):
        import nts_maintenance
        res["status"] = "OK"
        res["found"] = False
        res["message"] = ("국세청 검색에서는 빠졌지만 실존했던 해석입니다 — 국세청 세법해석정비로 삭제됐습니다. "
                          "인용하지 말고 '해석정비'의 유지사례를 보세요.")
        res["출처"] = nts_maintenance.SOURCE
    return res


@mcp.tool()
def nts_ruling_get_full_text(doc_no: str, max_chars: int = 30000,
                             start_char: int = 0) -> dict:
    """
    문서번호로 결정문·판결문 '전문'을 가져옵니다 (붙임 HWP 본문).

    검색 도구(nts_ruling_search)가 주는 본문은 검색어 주변 500~900자 스니펫이고,
    심판·심사는 아예 "결정내용은 붙임과 같습니다."만 나옵니다. 실제 결정 이유는
    붙임 파일에 있으며, 이 도구가 그 붙임을 받아 텍스트로 변환해 돌려줍니다.

    이런 걸 읽을 수 있습니다:
        심판·심사 → 주문 / 처분개요 / 청구주장 / 처분청 의견 / 심리 및 판단(쟁점·관련법령·판단)
        판례       → 사건·당사자 / 청구취지 / 이유 / 판단
        사전답변·질의회신 → 1. 사실관계 / 2. 질의내용 / 3. 회신

    사실관계나 판단 논리가 중요한 질문(유사 사례 비교, 쟁점 분석)에는 반드시 이
    도구로 전문을 확인하세요. 검색 결과의 요지만으로 결론을 단정하면 안 됩니다.

    Args:
        doc_no: 사건번호/문서번호. 예: "조심-2026-서-1112", "사전-2026-법규법인-0502"
            판결은 "서울고등법원-2022-누-45199" 외에 "2022누45199", "서울고법 2022누45199"도
            받는다 (같은 번호가 여러 법원에 있으면 후보 목록을 돌려준다)
        max_chars: 본문 최대 길이 (기본 30000). 전문은 보통 2천~2만 자입니다
        start_char: 본문 시작 오프셋 — 잘린 뒷부분을 이어 읽을 때
            응답의 "잘림" 안내가 다음 start_char 값을 알려줍니다

    Returns:
        문서번호·제목·종류·일자·세목·요지 + 전문(본문 텍스트) + 전문자수.
        붙임이 없는 문서는 status=NOT_FOUND와 함께 요지만 반환합니다.
        세액 비교표 같은 표(2행·2열 이상)는 Markdown 표로 복원되어 열 제목과 숫자가
        짝지어 나옵니다. 붙임이 글자 없는 빈 파일이면 검색 결과 본문을 대신 주고
        '비고'로 알립니다.
        조세심판원 결정(조심·국심)이 국세법령정보시스템에 없거나 붙임이 없으면 국가법령정보센터
        (법제처) 조세심판원 재결례의 전문(주문·이유·관련법령)을 대신 돌려줍니다 — '출처' 필드 참고.
    """
    res = _tool_guard(_client.get_full_text, doc_no, max_chars, start_char)
    res = _with_tt_full_text(doc_no, res, max_chars, start_char)
    return _with_maintenance(doc_no, copy.copy(res) if isinstance(res, dict) else res)


_ENFORCEMENT_CAVEAT = (
    "국세청 세목별 집행기준 책자(PDF)에서 뽑은 글자입니다 — 표·계산식은 줄 구조가 무너져 붙어 나올 수 있으니 "
    "수치는 책자 원문으로 확인하세요. 집행기준은 법령이 아니라 국세청의 집행 지침이고, 책자 발간(판 날짜) 뒤의 "
    "법령 개정은 반영돼 있지 않을 수 있으니 현행 조문(law_article_as_of)과 맞춰 보세요."
)


def _enforcement_standard(law_name: str, number: str, max_items: int) -> dict:
    import nts_enforcement as ne

    law = ne.normalize_law(law_name)
    if not law:
        return {"status": "INVALID_INPUT", "오류": f"집행기준이 있는 법을 알아보지 못했습니다: {law_name!r}",
                "가능": list(ne.LAWS)}
    store = ne.default_store()
    if not store.available():
        return {"status": "UPSTREAM_ERROR",
                "오류": "서버의 집행기준 보관소가 비어 있습니다 (책자를 아직 받지 못했거나 받기에 실패).",
                "_guidance": "자료가 없다는 뜻이 아닙니다. 서버 관리자가 'python nts_enforcement.py refresh'로 "
                             "책자를 받아야 합니다. 그동안은 nts_ruling_search(statute_types=['집행기준'])로 "
                             "번호·제목만 확인할 수 있습니다."}
    no = ne.normalize_no(number)
    if re.fullmatch(ne.NO_RE, no):
        it = store.find(law, no)
        if not it:
            near = [x["no"] for x in store.browse(law, no.split("-")[0])]
            return {"status": "NOT_FOUND",
                    "_guidance": f"{law}에 집행기준 {no}가 없습니다. 같은 조문(제{no.split('-')[0]}조)의 집행기준: "
                                 f"{near[:40] or '없음'} — 번호가 바뀌었을 수 있으니 nts_ruling_search"
                                 f"(statute_types=['집행기준'])로 제목을 검색해 보세요."}
        return {"status": "OK", "법령": it["law"], "번호": it["no"], "제목": it["title"], "절": it["heading"],
                "본문": it["text"], "출처": f"{it['book']} {it['edition']}판 (PDF {it['page']}쪽)",
                "안내": _ENFORCEMENT_CAVEAT}

    items = store.browse(law, no)
    if not items:
        return {"status": "NOT_FOUND",
                "_guidance": f"{law}에 '{no}'로 시작하는 집행기준이 없습니다. number를 비우면 조문별 건수를 봅니다."}
    books = sorted({f"{x['book']} {x['edition']}판" for x in items})
    if not no:
        per_article = {}
        for x in items:
            art = x["no"].split("-")[0]
            per_article[art] = per_article.get(art, 0) + 1
        return {"status": "OK", "법령": law, "총건수": len(items), "조문별_건수": per_article, "출처": books,
                "안내": "number에 법 조문 번호('89')나 '89-154'를 주면 그 조문의 집행기준 목록, "
                        "'89-154-1'처럼 전체 번호를 주면 전문을 줍니다."}
    out = {"status": "OK", "법령": law, "조문": no, "건수": len(items),
           "항목": [{"번호": x["no"], "제목": x["title"],
                    "요약": x["text"][:150] + ("…" if len(x["text"]) > 150 else "")} for x in items[:max_items]],
           "출처": books, "안내": "전문은 number에 전체 번호를 주어 다시 조회하세요. " + _ENFORCEMENT_CAVEAT}
    if len(items) > max_items:
        out["잘림"] = f"{len(items)}건 중 {max_items}건만 표시 — number를 더 좁히거나 max_items를 늘리세요."
    return out


@mcp.tool()
def nts_enforcement_standard(law_name: str, number: str = "", max_items: int = 30) -> dict:
    """
    국세청 세목별 집행기준 본문 — 번호로 한 건 전문, 또는 조문 단위 목록.

    국세청 검색(nts_ruling_search)은 집행기준의 번호·제목만 주고 본문은 주지 않습니다. 이 도구는 국세청
    전자도서관의 세목별 집행기준 책자(PDF 최신판 — 14개 법, 약 3,500건)를 서버가 받아 항목별로 쪼개 둔 것에서
    찾습니다. 책자는 2년에 한 번꼴로 새 판이 나오고, 서버가 30일마다 새 판을 확인합니다.
    인용할 때는 응답의 '출처'(책자 판 날짜)를 함께 밝히세요.

    Args:
        law_name: 법령명 또는 세목 (예: "소득세법", "양도소득세", "법인세법", "상증법", "조특법",
            "부가가치세", "국세기본법", "국조법", "종부세", "주류면허법")
        number: 집행기준 번호 (법 조문-시행령 조문-일련번호).
            "89-154-1" → 그 항목 전문 / "89" 또는 "89-154" → 그 조문의 집행기준 목록(제목+앞부분)
            / 생략 → 그 법의 조문별 건수
        max_items: 목록 최대 건수 (기본 30)
    """
    return _tool_guard(_enforcement_standard, law_name, number, max_items)


def start_enforcement_refresh():
    """집행기준 책자 최신판을 주기적으로 확인하는 백그라운드 스레드를 켠다.
    NTS_ENFORCEMENT_REFRESH_DAYS(기본 30일)마다 목록을 보고 판이 바뀐 책만 받는다. 0이면 끈다."""
    import nts_enforcement
    days = float(os.environ.get("NTS_ENFORCEMENT_REFRESH_DAYS", "30"))
    return nts_enforcement.start_background_refresh(
        lambda: NtsTaxLawClient(verify_ssl=_nts_verify_ssl, timeout=180), days)


@mcp.tool()
def olta_ruling_search(
    keyword: str,
    categories: Optional[list] = None,
    view_count: int = 5,
    tax_type_filter: Optional[str] = None,
    sort: str = "relevance",
) -> dict:
    """
    지방세법령정보시스템(olta.re.kr) 판례·해석 검색 (카테고리별로 동시에 찾아 한 번에 돌려줌).

    취득세·재산세·자동차세·지방소득세·등록면허세 등 지방세 관련 조세심판원 결정례,
    감사원 심사결정례, 헌법재판소 결정례, 법원판례, 법제처/행정안전부 유권해석,
    자치단체 질의회신을 키워드로 검색합니다. 결과의 doc_id로 olta_get_detail에서 본문을 읽습니다.

    국세(양도소득세·법인세·부가가치세 등)는 이 도구가 아니라 nts_ruling_search를 사용하세요.

    Args:
        keyword: 검색어 (예: "취득세 주택", "재산세 과세기준일")
        categories: 검색할 범위. 생략시 전체 검색.
            선택 가능 값: "court"(법원판례), "moi_ruling"(행정안전부 유권해석 — **행안부 질의회신,
            최신까지 계속 수록**, 지방세 해석의 주력), "mole_ruling"(법제처해석), "tax_tribunal"(조세심판원 결정례),
            "audit"(감사원 결정례), "constitutional"(헌법재판소 결정례),
            "local_gov_ruling"(시·도 세제과 등 자치단체 질의회신 — olta 수록이 2021.1에서 멈춤, 옛 사례용)
        view_count: 카테고리별 최대 결과 개수 (기본 5, 최대 10). 한 카테고리를 더 깊게(다음 쪽·
            기간·최신순) 보려면 olta_collection_search를 쓰세요.
        tax_type_filter: 세목명에 이 문자열이 포함된 것만 남김 (예: "취득세", "재산세")
        sort: "relevance"(정확도순, 기본) | "date_desc"(최신순). 정확도순은 오래된 자료가 위에 올 수 있으니
            최근 질의회신·결정을 찾을 때는 "date_desc"를 쓰세요(예: categories=["moi_ruling"], sort="date_desc").
            자치단체 질의회신(local_gov_ruling)은 사이트가 최신순만 지원해 항상 최신순입니다.

    Returns:
        카테고리별 총 건수와 결과 목록(제목, 사건번호, 날짜, 세목, 처리결과, 요지).
        검색 결과가 전혀 없으면 "_guidance" 키에 안내 메시지가 포함됩니다.
    """
    category_codes = None
    if categories:
        unknown = [c for c in categories if c not in ALL_CATEGORY_KEYS]
        if unknown:
            return {"status": "INVALID_INPUT",
                    "오류": f"지원하지 않는 categories 값: {unknown} "
                            f"(가능: {ALL_CATEGORY_KEYS})"}
        category_codes = list(categories)
    if sort not in OLTA_SORT_OPTIONS:
        return {"status": "INVALID_INPUT",
                "오류": f"sort는 {list(OLTA_SORT_OPTIONS)} 중 하나여야 합니다"}

    return _tool_guard(
        _olta_client.search,
        keyword=keyword,
        categories=category_codes,
        view_count=view_count,
        tax_type_filter=tax_type_filter,
        sort=sort,
    )


@mcp.tool()
def nts_and_olta_precedent_search(
    keyword: str,
    view_count: int = 5,
    tax_type_filter: Optional[str] = None,
) -> dict:
    """
    국세(nts) + 지방세(olta) 조세심판원 관련 결정례를 한 번에 검색하고,
    문서번호 기준으로 중복을 제거해 하나로 합쳐서 반환합니다.

    국세와 지방세 조세심판원은 사건번호 체계 자체가 달라서(국세: 조심-YYYY-지역청코드-NNNN,
    지방세: 조심YYYY지NNNN) 실제로 겹치는 경우는 거의 없지만, 두 시스템을 동시에 확인하고
    싶을 때 이 도구 하나로 편리하게 조회할 수 있습니다. 세목이 국세인지 지방세인지
    애매하거나, 세목을 특정하지 않고 폭넓게 찾고 싶을 때 사용하세요.

    Args:
        keyword: 검색어
        view_count: 각 소스에서 가져올 결과 개수 (기본 5). 국세 1개 + 지방세 4개
            카테고리에 각각 곱해집니다. 국세측 본문 스니펫은 항상 생략되며,
            전문이 필요하면 nts_ruling_get_full_text로 따로 조회하세요
        tax_type_filter: 세목 필터 (예: "양도소득세" 또는 "취득세")

    Returns:
        nts_precedent: 국세법령정보시스템의 심판·심사·판례 결과
        olta_precedent: 지방세법령정보시스템의 조세심판원·감사원·헌재·법원 결과
            (nts_precedent와 문서번호가 겹치는 항목은 제외됨)
        law_tax_tribunal: 국가법령정보센터(법제처) 조세심판원 결정 — 국세청·지방세 시스템에 없는
            심판례가 여기 있을 수 있습니다. 위 두 결과와 겹치는 결정은 빼고 의결일 최신순으로 줍니다
        duplicates_removed: 국세 결과와 겹쳐 제외된 지방세 항목 수
            (view_count로 자르기 전 기준 — 겹친 건수 전부를 셉니다)
    """
    def _impl():
        nts_result = _client.search(
            keyword=keyword,
            collections=["precedent"],
            view_count=view_count,
            tax_type_filter=tax_type_filter,
            include_full_text=False,
        )
        nts_result = copy.deepcopy(nts_result)  # 캐시된 dict를 바꾸지 않게 (아래 olta_result도)
        nts_items = nts_result.get("precedent", {}).get("items", [])
        nts_doc_nos = {normalize_doc_no(it.get("doc_no", "")) for it in nts_items if it.get("doc_no")}

        olta_result = _olta_client.search(
            keyword=keyword,
            categories=["tax_tribunal", "audit", "constitutional", "court"],
            view_count=view_count,
            tax_type_filter=tax_type_filter,
            exclude_doc_nos=nts_doc_nos,
        )
        # 제외 건수는 olta 클라이언트가 세어 돌려준다 — 예전에는 이 숫자 하나 때문에
        # 같은 검색을 한 번 더 돌렸다(대개 캐시에 맞았지만 TTL이 만료됐거나 빈 결과가
        # 캐시되지 않은 경우엔 실제로 두 번 요청했다)
        olta_result = copy.deepcopy(olta_result)
        duplicates_removed = olta_result.pop("excluded_count", 0)

        olta_items = [it for v in olta_result.values() if isinstance(v, dict)
                      for it in (v.get("items") or [])]
        tt = _tt_topic_section(keyword, view_count, 1, None, None, tax_type_filter,
                               exclude=_tt_keys(it.get("doc_no") for it in nts_items + olta_items))

        nts_status = nts_result.get("status", "OK")
        olta_status = olta_result.get("status", "OK")
        return {
            "status": "OK" if "OK" in (nts_status, olta_status, tt.get("status", "OK")) else "NOT_FOUND",
            "nts_precedent": nts_result.get("precedent"),
            "olta_precedent": {k: v for k, v in olta_result.items()},
            "law_tax_tribunal": tt,
            "duplicates_removed": duplicates_removed,
        }

    return _cap_response(_tool_guard(_impl))


@mcp.tool()
def olta_collection_search(
    keyword: str,
    category: str,
    page: int = 1,
    view_count: int = 10,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    sort: str = "relevance",
) -> dict:
    """
    지방세법령정보시스템 특정 카테고리의 전체 목록 검색 (페이지네이션·기간·정렬 지원).

    olta_ruling_search는 카테고리마다 첫 쪽 몇 건만 주지만, 이 도구는 지정한 한 카테고리를
    페이지 단위(10건씩)로 깊게 탐색할 수 있고 기간 필터와 최신순 정렬도 서버측에서 지원합니다.
    특정 카테고리에서 많은 결과를 봐야 하거나 "더 보여줘", "2023년 것만", "최근 결정" 같은 요청에 사용하세요.

    Args:
        keyword: 검색어. 비우면 그 카테고리 전체 — sort="date_desc"와 함께 쓰면 최근 등록분 목록
        category: "tax_tribunal"(조세심판원), "audit"(감사원), "constitutional"(헌재),
            "court"(법원판례), "mole_ruling"(법제처해석), "moi_ruling"(행안부 유권해석),
            "local_gov_ruling"(자치단체 질의회신 — 2021.1까지만 수록) 중 하나. 최근 지방세 질의회신은 moi_ruling
        page: 페이지 번호 (1부터, 페이지당 10건)
        view_count: 반환할 결과 개수 (최대 10)
        date_from / date_to: 검색 기간 YYYYMMDD (서버측 필터)
        sort: "relevance"(정확도순, 기본) | "date_desc"(최신순). 자치단체 질의회신은 항상 최신순

    Returns:
        해당 카테고리의 총 건수, 페이지 번호, 결과 목록
    """
    return _tool_guard(
        _olta_client.search_collection,
        keyword=keyword,
        category=category,
        page=page,
        view_count=view_count,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
    )


@mcp.tool()
def olta_get_detail(category: str, doc_id: str, max_chars: int = 20000, start_char: int = 0) -> dict:
    """
    지방세법령정보시스템 문서의 본문 전문을 조회합니다.

    olta_ruling_search / olta_collection_search 결과의 doc_id를 넣으면
    결정요지·참조조문·처분개요·판단(유권해석은 질의요지·회신) 등 본문 전체를 가져옵니다.
    법원판례는 대법원 판결에 1·2심 판결과 전심(심판) 결정까지 함께 실려 길 수 있습니다.

    Args:
        category: "tax_tribunal"(조세심판원), "constitutional"(헌재), "court"(법원판례),
            "audit"(감사원), "mole_ruling"(법제처해석), "moi_ruling"(행안부 유권해석),
            "local_gov_ruling"(자치단체 질의회신) — 검색 결과가 나온 카테고리 그대로
        doc_id: 검색 결과 항목의 doc_id 값 (법원판례는 '20002929_60099411'처럼 번호 2개)
        max_chars: 돌려줄 최대 글자 수 (기본 20000). 잘리면 next_start_char로 이어 읽으세요
        start_char: 이어 읽기 시작 위치

    Returns:
        found: 성공 여부, url: 원문 페이지 주소, content: 본문 텍스트, total_chars, next_start_char
    """
    def _impl():
        res = _olta_client.get_detail(category=category, doc_id=doc_id)
        content = res.get("content")
        if content:
            res = dict(res)
            start = max(int(start_char or 0), 0)
            limit = max(int(max_chars or 20000), 1000)
            res["total_chars"] = len(content)
            res["content"] = content[start:start + limit]
            if start + limit < len(content):
                res["next_start_char"] = start + limit
        return res
    return _tool_guard(_impl)


# ---------------------------------------------------------------------------
# 인용 검증 — 문서번호 실존 확인 (인용 환각 방지)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 조세심판원 결정 보충 조회 — 국가법령정보센터(법제처) 조세심판원 재결례
#
# 국세법령정보시스템에는 조세심판원 결정이 다 실려 있지 않다 (2026-11-23: 조심 2020중2305가 국세청
# 문서번호 조회·검색 모두 0건이라 클라이언트가 '실존 미확인'으로 근거에서 뺐는데, 법제처에는 전문이 있었다).
# 국세청 쪽에서 못 찾은 조심·국심 번호는 법제처에서 한 번 더 찾는다. 머리말(조심·국심)이 있는 번호만
# 대상으로 한다 — '2022누45199' 같은 판결 번호도 형식이 비슷하기 때문.
# ---------------------------------------------------------------------------
_tt = LawGoKrClient()
TT_SOURCE = "국가법령정보센터(law.go.kr) 조세심판원 재결례"
_TT_TOPIC_NOTE = ("국세법령정보시스템에 없는 조세심판원 결정이 여기 있을 수 있습니다 (2026-11 표본 실측 약 13%). "
                  "이번 응답의 다른 결과에 이미 나온 결정만 뺐습니다(국세청의 다른 쪽에는 있을 수 있음). "
                  "의결일 최신순이고, 전문은 nts_ruling_get_full_text(doc_no), 더 찾으려면 "
                  "tax_tribunal_decision_search(keyword, page·search_body·date_from/date_to).")
_TT_TOPIC_MAX = 20
# 기간을 안 준 주제 검색에는 '검토 시점'을 사용자에게 되묻게 한다 — 세법은 개정이 잦아 최신 결정이 검토 대상
# 거래(과세기간·처분 시점)에 맞지 않을 수 있는데, 기본 정렬은 의결일 최신순이다 (2026-11-23 사용자 제안)
_TT_ASK_PERIOD = ("검토 시점을 아직 모르면 사용자에게 한 번 물어보세요 — 최신 사례를 원하는지, 아니면 검토 대상 "
                  "거래의 과세기간·처분 시점 전후 사례가 필요한지. 세법 개정 전후로 결론이 달라질 수 있습니다. "
                  "시점을 들으면 date_from/date_to(YYYYMMDD, 의결일 기준)로 다시 검색하세요. 이미 대화에서 시점이 "
                  "정해졌으면 묻지 말고 그 시점으로 검색하세요.")


def _tt_key(doc_no):
    """조세심판원 청구번호의 비교 열쇠 (연도, 지역기호, 번호) — 표기('조심-2023-서-9465'/'조심 2023서9465')와
    앞자리 0을 무시한다. 조세심판원 번호가 아니면 None."""
    p = parse_tax_tribunal_no(doc_no)
    return (p[1], p[2], int(p[3])) if p else None


def _tt_keys(doc_nos) -> set:
    return {k for k in (_tt_key(d) for d in doc_nos if d) if k}


def _tt_topic_section(keyword, count, page=1, date_from=None, date_to=None, tax_type_filter=None,
                      exclude=frozenset()) -> dict:
    """주제(키워드) 검색에 붙이는 '국가법령정보센터 조세심판원 결정' 묶음. 사건명에서 먼저 찾고 0건이면
    본문에서 찾는다. 이미 다른 원천 결과에 있는 결정(exclude)은 뺀다. 실패해도 검색 전체를 깨지 않고
    이 묶음에 status를 단다 — 실패를 '없음'으로 읽지 않게."""
    count = max(1, min(int(count or 5), _TT_TOPIC_MAX))
    want = min(count + len(exclude), 100)
    dates = (date_from or "", date_to or "")
    try:
        r = _tt.search_tax_tribunal(keyword, False, *dates, want, page)
        scope = "사건명·청구번호"
        if not r["decisions"]:
            r = _tt.search_tax_tribunal(keyword, True, *dates, want, page)
            scope = "본문 (사건명 0건이라 넓힘)"
    except LawGoKrAuthError:
        return {"status": "SKIPPED", "_guidance": (
            "법제처 기관코드(LAW_API_OC) 미설정·인증 실패로 국가법령정보센터 조세심판원 결정은 확인하지 못했습니다 — "
            "국세청 결과만으로 심판례가 없다고 단정하지 마세요.")}
    except (LawGoKrError, LawGoKrUpstreamError, requests.exceptions.RequestException) as e:
        logger.warning("조세심판원 재결례 주제 검색 실패: %s", mask_oc(e))
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}"), "_guidance": (
            "국가법령정보센터 조세심판원 결정 검색에 실패했습니다 — 국세청 결과만으로 심판례가 없다고 단정하지 마세요.")}
    items, dup = [], 0
    for row in r["decisions"]:
        if _tt_key(row["청구번호"]) in exclude:
            dup += 1
            continue
        if len(items) < count:
            items.append({"doc_no": row["청구번호"], "title": row["사건명"], "date": row["의결일자"],
                          "serial": row["일련번호"]})
    sec = {"name_kr": "조세심판원 결정 — 국가법령정보센터(법제처)", "total_count": r["total"],
           "검색범위": scope, "정렬": "의결일 최신순", "items": items}
    if dup:
        sec["다른_결과와_겹쳐_제외"] = dup
    if tax_type_filter:
        sec["주의"] = f"세목 필터('{tax_type_filter}')는 이 묶음에 적용되지 않습니다 — 목록에 세목이 없어서입니다."
    if not items:
        sec["status"] = "NOT_FOUND"
    sec["안내"] = _TT_TOPIC_NOTE
    if not (date_from or date_to):
        sec["검토시점_확인"] = _TT_ASK_PERIOD
    return sec


PREC_SOURCE = "국가법령정보센터(law.go.kr) 판례"


def _prec_find(case_no: str):
    """(일치 판결 목록, 오류문구, 그 번호를 언급한 판결 목록). 오류면 일치 목록은 None."""
    try:
        r = _tt.search_cases("", case_no=case_no)
        return r.get("cases") or [], "", r.get("이_번호를_언급한_판결") or []
    except LawGoKrAuthError as e:
        return None, f"법제처 인증 실패: {mask_oc(e)}", []
    except (LawGoKrError, LawGoKrUpstreamError, requests.exceptions.RequestException) as e:
        logger.warning("법제처 판례 사건번호 조회 실패: %s", mask_oc(e))
        return None, mask_oc(f"{type(e).__name__}: {e}"), []


def _is_tt_no(doc_no) -> bool:
    p = parse_tax_tribunal_no(doc_no)
    return bool(p and p[0])


def _tt_find(doc_no):
    """(행 목록, 오류문구). 오류면 행 목록은 None — 부존재와 구분한다."""
    try:
        return _tt.find_tax_tribunal(doc_no), ""
    except LawGoKrAuthError as e:
        return None, f"법제처 인증 실패: {mask_oc(e)}"
    except (LawGoKrError, LawGoKrUpstreamError, requests.exceptions.RequestException) as e:
        logger.warning("조세심판원 재결례 조회 실패: %s", mask_oc(e))
        return None, mask_oc(f"{type(e).__name__}: {e}")


_NTS_MISS = ("NOT_FOUND", "UPSTREAM_ERROR", "PARSE_ERROR")
# 국세청에서 못 찾았어도 법제처 확인이 실패했으면 NOT_FOUND('부존재 판단 가능')로 내보내면 안 된다
_TT_NOT_ABSENT = {"status": "UPSTREAM_ERROR"}


def _nts_missed(res) -> bool:
    return isinstance(res, dict) and (res.get("status") in _NTS_MISS or res.get("found") is False)


def _with_tt_lookup(doc_no: str, res):
    if not (_is_tt_no(doc_no) and _nts_missed(res)):
        return res
    rows, err = _tt_find(doc_no)
    if rows:
        return {
            "status": "OK", "found": True, "출처": TT_SOURCE, "items": rows,
            "안내": ("국세법령정보시스템에는 없고 국가법령정보센터에 있는 조세심판원 결정입니다. 전문은 "
                   "nts_ruling_get_full_text(doc_no) 또는 tax_tribunal_decision_search(serial=일련번호)로 읽으세요."),
            "국세법령정보시스템": res.get("status") or "NOT_FOUND",
        }
    res = dict(res)
    if err:
        res["국가법령정보센터_확인"] = f"조회 실패 — {err}"
        res["_guidance"] = "국가법령정보센터 확인에 실패했으므로 부존재로 단정하지 마세요."
        res.update(_TT_NOT_ABSENT)
    else:
        res["국가법령정보센터_확인"] = "없음 (조세심판원 재결례에도 같은 청구번호 없음)"
    return res


def _with_tt_full_text(doc_no: str, res, max_chars: int, start_char: int):
    if not (_is_tt_no(doc_no) and isinstance(res, dict) and res.get("status") in _NTS_MISS):
        return res
    try:
        out = _tt.get_tax_tribunal_by_no(doc_no, max_chars, start_char)
    except LawGoKrNotFound:
        res = dict(res)
        res["국가법령정보센터_확인"] = "없음 (조세심판원 재결례에도 같은 청구번호 없음)"
        return res
    except (LawGoKrError, LawGoKrUpstreamError, requests.exceptions.RequestException) as e:
        logger.warning("조세심판원 재결례 전문 조회 실패: %s", mask_oc(e))
        res = dict(res)
        res["국가법령정보센터_확인"] = mask_oc(f"조회 실패 — {type(e).__name__}: {e}")
        res["_guidance"] = "국가법령정보센터 확인에 실패했으므로 부존재로 단정하지 마세요."
        res.update(_TT_NOT_ABSENT)
        return res
    return {"status": "OK", **out,
            "비고": (f"국세법령정보시스템 결과가 {res.get('status')}여서 국가법령정보센터 조세심판원 재결례 "
                   f"전문으로 대신했습니다.")}


# 지방세 계열임이 표기상 분명한 문서번호 — 이 경우 지방세 시스템을 먼저 확인한다.
# 조심YYYY지NNNN / 감심YYYY-NNN(감심 제YYYY-N호 표기 포함) / 헌재 사건번호
# (96헌바14처럼 2자리 연도 표기도 있어 \d{2,4}로 받는다)
_LOCAL_TAX_DOC_RE = re.compile(r"^(조심\d{4}지|감심제?\d{2,4}|\d{2,4}헌[가-힣])")

_VERIFY_MAX = 10  # 호출당 검증 상한 (문서번호 1건당 원천 검색 1~2회가 나가므로 제한)

# 글 속 문서번호 — 국세청·조세심판원 표기와 판결 사건번호 (조문 '제59조의2'·날짜 '2026년'은 걸리지 않게 사건부호를 한정)
_DOC_IN_TEXT = [
    re.compile(r"(?:조심|국심)\s*-?\s*\d{4}\s*-?\s*[가-힣]{1,2}\s*-?\s*\d{1,5}"),
    re.compile(r"(?:서면|사전|기준|법규|질의|재산|소득|법인|부가)[가-힣]*\s*-\s*\d{4}\s*-\s*[가-힣]+\s*-\s*\d+"),
    re.compile(r"(?:대법원|[가-힣]{2,6}(?:고등|지방|행정)법원|[가-힣]{2,4}(?:고법|지법))?\s*(?<!\d)(?:19|20)?\d{2}"
               r"(?:가합|가단|가소|구합|구단|고합|고단|고정|재다|재두|카합|나|다|두|누|구|노|도|허|후|므|스|마|그|머)\d{1,7}(?!\d)"),
]


def _doc_nos_in_text(text: str) -> list:
    out = []
    for rx in _DOC_IN_TEXT:
        out += [m.group(0).strip() for m in rx.finditer(text)]
    return list(dict.fromkeys(out))[:_VERIFY_MAX]


def _collect_nts_candidates(doc_no: str) -> list:
    """문서번호를 검색어로 국세 시스템을 조회해 (doc_no, 메타) 후보 목록을 반환."""
    res = _client.search(
        keyword=doc_no,
        collections=["question", "precedent"],
        view_count=30,
        include_full_text=False,
    )
    out = []
    for coll_data in res.values():
        if not isinstance(coll_data, dict):
            continue
        for it in coll_data.get("items", []):
            if it.get("doc_no"):
                out.append((it["doc_no"], {
                    "제목": it.get("title"),
                    "문서번호": it.get("doc_no"),
                    "문서유형": it.get("doc_type"),
                    "출처기관": it.get("source_org"),
                    "날짜": it.get("date"),
                    "세목": it.get("tax_type"),
                }))
    return out


def _collect_olta_candidates(doc_no: str) -> list:
    res = _olta_client.search(keyword=doc_no, view_count=20)
    out = []
    for key, data in res.items():
        if not isinstance(data, dict):
            continue
        for it in data.get("items", []):
            if it.get("doc_no"):
                out.append((it["doc_no"], {
                    "제목": it.get("title"),
                    "문서번호": it.get("doc_no"),
                    "카테고리": data.get("name_kr"),
                    "날짜": it.get("date"),
                    "세목": it.get("tax_type"),
                }))
    return out


def _partial_match_ok(norm: str, cand: str) -> bool:
    """축약 표기 부분일치 허용 여부. 인용 검증 도구이므로 오탐(없는 인용을 '확인')이
    미탐보다 훨씬 위험하다.

    실무의 문서번호 축약은 앞쪽 기관명을 생략하는 형태이므로("기획재정부 재산세제과-73"
    → "재산세제과-73") 후보의 **접미 일치**만 허용한다. 이 한 가지 규칙으로 두 오탐이
    동시에 막힌다:
      ① "조심2023"·"서면2019"처럼 연도까지만 있는 접두부 입력 — 문서를 특정하지 못하고
         그 해 아무 사건에나 걸린다 (접미가 아니므로 거부).
      ② "재산세제과73"이 "…재산세제과732"에 걸리는 숫자 경계 문제 (접미가 아니므로 거부).
    일련번호가 없는 입력도 배제하기 위해 숫자 1개 이상·6자 이상을 요구한다."""
    if len(norm) < 6 or not any(ch.isdigit() for ch in norm):
        return False
    return cand != norm and cand.endswith(norm)


def _match_citation(norm: str, candidates: list):
    """정규화 일치 우선, 다음으로 축약 표기 포함 일치 (오매치 방지 조건부).
    반환: (일치항목 메타 or None, 일치방식)"""
    for cand_no, meta in candidates:
        if normalize_doc_no(cand_no) == norm:
            return meta, "정확"
    for cand_no, meta in candidates:
        if _partial_match_ok(norm, normalize_doc_no(cand_no)):
            return meta, "부분 (입력이 축약 표기 — 전체 문서번호는 '문서번호' 필드 참고)"
    return None, ""


def _verify_one_citation(raw: str, search_local_tax: bool) -> dict:
    entry = {"입력": raw}
    norm = normalize_doc_no(raw)
    if not norm:
        entry.update({"판정": "미확인", "비고": "빈 문서번호"})
        return entry

    candidates = []
    local_first = bool(_LOCAL_TAX_DOC_RE.match(norm))
    tt_err = ""
    try:
        if not local_first:
            nts_cands = _collect_nts_candidates(raw)
            matched, how = _match_citation(norm, nts_cands)
            if matched:
                entry.update({"판정": "확인", "출처": "국세법령정보시스템",
                              "일치방식": how, "문서": matched})
                return entry
            candidates += [c for c, _ in nts_cands]
        if _is_tt_no(raw):  # 국세청에 없는 조세심판원 결정 — 법제처 재결례 (국세·지방세 모두 수록)
            rows, tt_err = _tt_find(raw)
            if rows:
                entry.update({"판정": "확인", "출처": TT_SOURCE, "일치방식": "정확",
                              "문서": rows[0]})
                return entry
        case_no = normalize_case_no(raw)
        if case_no:  # 법원 사건번호('2019다236385') — 법제처 판례 DB에서 사건번호로 정확 조회
            found, prec_err, citing = _prec_find(case_no)
            if found:
                entry.update({"판정": "확인", "출처": PREC_SOURCE, "일치방식": "정확", "문서": found[0]})
                return entry
            tt_err = tt_err or prec_err
            if citing:
                entry["이_번호를_언급한_판결"] = citing[:3]
        if search_local_tax or local_first:
            olta_cands = _collect_olta_candidates(raw)
            matched, how = _match_citation(norm, olta_cands)
            if matched:
                entry.update({"판정": "확인", "출처": "지방세법령정보시스템",
                              "일치방식": how, "문서": matched})
                return entry
            candidates += [c for c, _ in olta_cands]
        if local_first:  # 지방세 표기였지만 못 찾음 — 국세 쪽도 마저 확인
            nts_cands = _collect_nts_candidates(raw)
            matched, how = _match_citation(norm, nts_cands)
            if matched:
                entry.update({"판정": "확인", "출처": "국세법령정보시스템",
                              "일치방식": how, "문서": matched})
                return entry
            candidates += [c for c, _ in nts_cands]
    except (NtsParseError, OltaParseError, requests.exceptions.RequestException) as e:
        entry.update({"판정": "판단불가", "오류": f"{type(e).__name__}: {e}",
                      "비고": "원천 접근 실패 — 존재하지 않는다는 뜻이 아님"})
        return entry

    if tt_err:  # 다른 원천엔 없었지만 법제처 확인이 실패 — 없다고 단정할 수 없다
        entry.update({"판정": "판단불가", "오류": tt_err,
                      "비고": "국가법령정보센터 확인 실패 — 존재하지 않는다는 뜻이 아님"})
        return entry
    entry["판정"] = "미확인"
    if normalize_case_no(raw):
        entry["비고"] = ("법제처 판례 DB에는 하급심 판결이 일부만 실립니다 — 미확인이 판결이 없다는 뜻은 아닙니다. "
                       "'이_번호를_언급한_판결'(대개 상급심)이나 대법원 판결서 열람으로 확인하세요.")
    if candidates:
        seen, similar = set(), []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                similar.append(c)
        entry["유사문서_후보"] = similar[:5]
    return entry


@mcp.tool()
def verify_citations(doc_nos: Optional[list] = None, search_local_tax: bool = True,
                     text: str = "", as_of_date: str = "") -> dict:
    """인용된 국세·지방세 문서번호(사건번호)들이 실제 존재하는지 일괄 검증합니다.

    답변·의견서 초안에 인용한 예규·심판례·판례 번호가 실재하는지 확인하는
    인용 환각 방지 도구입니다. 각 번호를 원천 시스템(국세법령정보시스템,
    지방세법령정보시스템)에서 검색해 정규화 비교(띄어쓰기·하이픈 차이 흡수)로
    실존 여부를 판정합니다. 조세심판원 결정(조심·국심)은 국세법령정보시스템에 없는 것이
    있어 국가법령정보센터(법제처) 조세심판원 재결례도 확인합니다. 법원 사건번호('2019다236385',
    '2017나2027639')는 법제처 판례 DB에서 사건번호로 정확히 찾습니다 — 하급심은 일부만 실려 있어
    미확인이어도 판결이 없다는 뜻은 아닙니다.

    Args:
        doc_nos: 검증할 문서번호 목록 (호출당 최대 10건). 예:
            ["조심-2023-서-9465", "서면-2019-법규재산-4276", "조심2026지0284"]
        search_local_tax: False면 지방세 시스템 검색을 생략 (국세 문서만 검증할 때
            왕복 절약). 지방세 표기(조심YYYY지…, 감심…, 헌재 사건번호)는 이 값과
            무관하게 지방세 시스템을 확인합니다.
        text: (v5.13) 답변·의견서 글을 그대로 — 그 안의 **법령 조문 인용**('소득세법 제59조의2',
            '상증법 제18조의2', '같은 법 시행령 제88조 제1항')을 찾아 실존·삭제 여부와 인용문의 숫자
            (세·원·%·년)를 원문과 대조하고, 숫자가 본문에 없으면 부칙 특례에서도 찾습니다('조문_인용').
            글 속 문서번호(조심·서면·사전·판결 사건번호)도 함께 뽑아 위 문서번호 검증을 합니다.
        as_of_date: 조문 대조 기준일 YYYYMMDD (생략하면 오늘) — 예규·처분 당시 법으로 대조할 때

    Returns:
        요약: {확인, 미확인, 판단불가} 건수 (+ 정비삭제가 있으면 그 건수)
        결과: 문서번호별 판정 —
            "확인"(실존, 문서 메타 포함) / "미확인"(원천에서 못 찾음, 유사문서_후보 포함 가능)
            / "정비삭제"(실존했지만 국세청 세법해석정비로 삭제된 해석 — 인용 금지, '해석정비'의 유지사례 참고)
            / "판단불가"(원천 접근 실패 — 부존재로 단정 금지)
        미확인이라도 표기 변형·미색인 자료(감사원 국세 결정례, 아주 오래된 예규 등)일 수
        있으니 유사문서_후보와 키워드 재검색으로 확인하세요.
        조문_인용 (text를 줬을 때): 인용별 판정 '확인'/'조문 없음'/'삭제된 조문'/'법령 없음'/'판단불가',
            숫자_대조(원문에_있음·본문엔_없고_부칙에_있음·못_찾음), 부칙_확인(특례·경과조치)
    """
    statute = None
    if text and str(text).strip():
        import law_extras
        try:
            statute = law_extras.verify_statute_citations(_tt, str(text), as_of_date or "")
        except Exception as e:  # noqa: BLE001
            logger.warning("조문 인용 검증 실패: %s", mask_oc(e))
            statute = {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}")}
        found = _doc_nos_in_text(str(text))
        doc_nos = list(dict.fromkeys(list(doc_nos or []) + found))
        if not doc_nos:
            return {"status": "OK", "조문_인용": statute}
    if not isinstance(doc_nos, list) or not doc_nos:
        return {"status": "INVALID_INPUT",
                "오류": "doc_nos(문서번호 목록, 1~10건)나 text(검증할 글) 중 하나는 주세요"}

    head = doc_nos[:_VERIFY_MAX]
    targets = [d.strip() for d in head if isinstance(d, str) and d.strip()]
    invalid = [d for d in head if not isinstance(d, str) or not d.strip()]
    if not targets:
        return {"status": "INVALID_INPUT",
                "오류": ("검증할 문서번호가 없습니다 — doc_nos의 모든 원소가 빈 문자열이거나 "
                        "문자열이 아닙니다"),
                "무시된_입력": [repr(d)[:40] for d in invalid]}
    skipped = len(doc_nos) - len(head)

    results = []
    consecutive_failures = 0
    for doc_no in targets:
        if consecutive_failures >= 2:
            # 원천 장애가 이어지면 남은 건은 호출 없이 판단불가 처리 (원천 부하 방지)
            results.append({"입력": doc_no, "판정": "판단불가",
                            "비고": "앞선 검증이 연속 실패해 원천 장애로 보고 중단함"})
            continue
        entry = _verify_one_citation(doc_no, search_local_tax)
        note = _maint_note(doc_no)
        if note:
            entry["해석정비"] = note
            if "삭제" in note.get("상태", "") and entry.get("판정") in ("미확인", "확인"):
                import nts_maintenance
                # 실존했지만 효력이 정리된 해석 — '확인'(그대로 인용 가능)으로도 '미확인'(환각)으로도 두지 않는다
                entry["판정"] = "정비삭제"
                entry.setdefault("출처", nts_maintenance.SOURCE)
                entry["비고"] = "실존했던 해석이지만 국세청 세법해석정비로 삭제됨 — 인용하지 말고 유지사례를 확인"
        if entry.get("판정") == "판단불가":
            consecutive_failures += 1
        else:
            consecutive_failures = 0
        results.append(entry)

    counts = {"확인": 0, "미확인": 0, "판단불가": 0}
    for r in results:
        counts[r["판정"]] = counts.get(r["판정"], 0) + 1

    out = {
        "status": ("UPSTREAM_ERROR"
                   if results and counts["판단불가"] == len(results) else "OK"),
        "요약": counts,
        "결과": results,
    }
    if invalid:
        out["무시된_입력"] = [repr(d)[:40] for d in invalid]
    if skipped > 0:
        out["안내"] = f"호출당 최대 {_VERIFY_MAX}건 — 뒤의 {skipped}건은 검증되지 않음 (나눠서 재호출)"
    if statute is not None:
        out["조문_인용"] = statute
    if counts.get("정비삭제"):
        out["정비_안내"] = ("'정비삭제'는 실존했지만 국세청 세법해석정비로 삭제된 해석입니다 — 의견서·답변에서 "
                          "빼거나, '해석정비'의 유지사례로 바꿔 인용하세요.")
    if counts["미확인"]:
        out["_guidance"] = (
            "'미확인'은 '존재하지 않음'과 동의어가 아닙니다 — 표기 변형이나 원천 미색인"
            "(감사원 국세 심사결정, 오래된 자료 등)일 수 있습니다. 유사문서_후보를 확인하거나 "
            "핵심 키워드로 재검색해 보세요. '판단불가'는 원천 장애이므로 부존재 판단에 쓰지 마세요."
        )
    return out


if __name__ == "__main__":
    import uvicorn
    from mcp_compat import HOST, http_app
    start_enforcement_refresh()
    uvicorn.run(http_app(mcp), host=HOST, port=PORT)
