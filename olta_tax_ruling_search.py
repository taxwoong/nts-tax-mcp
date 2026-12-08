"""
olta_tax_ruling_search.py
지방세법령정보시스템(olta.re.kr) 판례·해석 검색 클라이언트

취득세·재산세·자동차세·지방소득세·등록면허세 등 지방세 관련:
- 조세심판원 결정례(지방세), 감사원 심사결정례, 헌법재판소 결정례
- 법원판례, 법제처 유권해석, 행정안전부 유권해석, 자치단체 질의회신
를 카테고리별로 동시에 찾아 한 번에 돌려줍니다.

v5.15 (2026-12-08): 통합검색 화면(/search/PU_0003_search.jsp)을 쓰지 않는다 — olta.re.kr robots.txt가
`Disallow: /search/`로 막고 있다. 대신 사이트의 '판례와 해석' 목록 화면(/explainInfo/*List.do)과
세목별검색(/itemInfo/taxItemInfoList.do)을 쓴다. 두 경로는 robots.txt에 걸리지 않고, 같은 검색 엔진을
같은 조건(query·collection·기간·정렬)으로 부른다. 덕분에 카테고리마다 10건씩 받고(예전 통합검색은 미리보기
3~5건), 예전에 못 가져오던 자치단체 질의회신(세목별검색의 '범위 80000')도 찾는다.

브라우저 없이 requests + BeautifulSoup으로 동작합니다 (서버가 HTML을 반환하는 구조).
"""

import concurrent.futures
import json
import logging
import re
import ssl
import threading
import time
from typing import Optional

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

logger = logging.getLogger("olta_tax_ruling_search")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

# ── 만료 인증서 대비 ─────────────────────────────────────────────────────────────
# 2026-11-23 olta.re.kr 인증서가 만료돼(notAfter 2026-11-22 23:59:59 GMT) 지방세 도구와 verify_citations가
# 전부 SSLError로 실패했다. 공공기관 사이트는 갱신이 하루이틀 늦는 일이 있어, '만료' 오류일 때만 유효기간 검사를
# 빼고 한 번 더 시도한다. 호스트명·발급 체인 검증은 그대로다(실측: wrong.host·self-signed는 계속 거부).
# 읽기 전용 공개 자료 조회이고 자격증명을 보내지 않는다. 국세청 클라이언트도 같은 세션을 쓴다.
_X509_V_FLAG_NO_CHECK_TIME = 0x200000
_expired_warned_at = {}


class _NoTimeCheckAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.verify_flags |= _X509_V_FLAG_NO_CHECK_TIME
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


class ExpiredCertFallbackAdapter(HTTPAdapter):
    """평소엔 보통 검증. 'certificate has expired'로 실패할 때만 유효기간 검사를 뺀 연결로 다시 보낸다."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._relaxed = _NoTimeCheckAdapter()

    def send(self, request, **kwargs):
        try:
            return super().send(request, **kwargs)
        except requests.exceptions.SSLError as e:
            if kwargs.get("verify") is False or "certificate has expired" not in str(e):
                raise
            host = requests.utils.urlparse(request.url).hostname
            now = time.time()
            if now - _expired_warned_at.get(host, 0) > 3600:  # 시간당 한 번만 남긴다
                _expired_warned_at[host] = now
                logging.getLogger("olta_tax_ruling_search").warning(
                    "%s 인증서가 만료됨 — 유효기간 검사만 빼고 접속합니다(호스트명·체인 검증은 유지)", host)
            return self._relaxed.send(request, **kwargs)

    def close(self):
        super().close()
        self._relaxed.close()


def new_session() -> requests.Session:
    s = requests.Session()
    s.mount("https://", ExpiredCertFallbackAdapter())
    return s


BASE_URL = "https://olta.re.kr"
EXPLAIN_URL = f"{BASE_URL}/explainInfo/"
LOCAL_GOV_URL = f"{BASE_URL}/itemInfo/taxItemInfoList.do"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# 화면상 문서구분 코드 (JS의 alarmTypeText 함수에서 확인)
CATEGORY_NAMES = {
    "10000": "법원판례",
    "20000": "행정안전부 유권해석",
    "30000": "법제처 유권해석",
    "40000": "조세심판원 결정례",
    "60000": "감사원 심사결정례",
    "70000": "헌법재판소 결정례",
    "80000": "자치단체 질의회신",
}

# 카테고리 → (목록 화면, 서버 collection 코드, 표시 이름). 목록 화면의 검색 폼(form#search)이
# 자기 자신에게 POST하는 구조라, 화면마다 collection만 다르고 나머지 조건은 같다 (2026-12-08 실측).
# 법원판례 화면은 menuNo가 없으면 500을 돌려준다(나머지 화면은 menuNo를 붙이면 오히려 목록이 안 나온다, 실측).
# 법원판례 collection 'sentencing_supreme'은 대법원만이 아니라 고등·지방법원 판결도 포함한다(실측).
LIST_PAGES = {
    "court": ("decisionList.do?menuNo=90010100&upperMenuId=90010000", "sentencing_supreme", "법원판례"),
    "moi_ruling": ("authoInterpretationList.do", "authoritative", "행정안전부 유권해석"),
    "mole_ruling": ("lawInterpretationList.do", "legal", "법제처해석"),
    "tax_tribunal": ("judgeDecisionList.do", "screen", "조세심판원 결정례"),
    "audit": ("dlbDcnList.do", "evaluation", "감사원 결정례"),
    "constitutional": ("constitutionDcnList.do", "ordinance", "헌법재판소 결정례"),
}
LOCAL_GOV_KEY = "local_gov_ruling"
LOCAL_GOV_NAME = "자치단체 질의회신"
ALL_CATEGORY_KEYS = list(LIST_PAGES) + [LOCAL_GOV_KEY]
CATEGORY_KEY_BY_KR = {v[2]: k for k, v in LIST_PAGES.items()} | {LOCAL_GOV_NAME: LOCAL_GOV_KEY}
# 예전 이름 호환 — 카테고리 → collection 코드
COLLECTION_CODES = {k: v[1] for k, v in LIST_PAGES.items()}

# 카테고리별 상세(본문) 페이지 URL 패턴 (각 목록 화면의 팝업 함수 실측, 2026-12-08)
DETAIL_URL_PATTERNS = {
    "tax_tribunal": "/explainInfo/judgeDecisionDetail.do?num={doc_id}",
    "constitutional": "/explainInfo/constitutionDcnDetail.do?num={doc_id}",
    "moi_ruling": "/explainInfo/authoInterpretationDetail.do?num={doc_id}",
    "mole_ruling": "/explainInfo/lawInterpretationDetail.do?num={doc_id}",
    "audit": "/explainInfo/dlbDcnDetail.do?num={doc_id}",
    LOCAL_GOV_KEY: "/explainInfo/authoInterpretationLocalDetail.do?num={doc_id}",
    # 법원판례는 번호 2개 — doc_id를 '관계번호_문서번호'로 준다 (decisionDtlpopUp(no, num))
    "court": "/explainInfo/detailView/decisionDtlView.do?num={num}&relationshipNum={rel}&srchWrd=",
}

SORT_OPTIONS = {
    "relevance": "RANK",
    "date_desc": "DATE",
}

DEFAULT_CACHE_TTL = 300
DEFAULT_MIN_INTERVAL = 0.2   # 요청 시작 간격(초) — 카테고리 7곳을 동시에 부르되 한꺼번에 몰리지 않게
PAGE_SIZE = 10               # 목록 화면 한 쪽 건수 (서버 고정)
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="olta")

# 0건 판별용 카나리 키워드 — 이 검색은 항상 결과가 있어야 정상.
# 파싱이 비었을 때 "진짜 0건"인지 "사이트 개편으로 파서가 깨진 것"인지 응답만으로는 구분할 수 없어
# 카나리 검색으로 파서 생존을 확인한다.
CANARY_KEYWORD = "취득세"

_META_PATTERN = re.compile(r"^(?P<case_no>.*?)\s*\((?P<date>\d{4}[.\-]?\d{2}[.\-]?\d{2}|\d{8})\.?\)\s*$")
_NO_RESULT = "검색 결과가 없습니다"


class OltaParseError(Exception):
    """응답은 받았으나 검색결과 구조를 해석하지 못함 — 사이트 개편 가능성.
    '검색 결과 0건'과 반드시 구분해야 한다."""


def _fmt_dot(d: Optional[str], default: str) -> str:
    """YYYYMMDD → YYYY.MM.DD (목록 화면 검색 폼 형식)."""
    d = re.sub(r"\D", "", d or "")
    return f"{d[:4]}.{d[4:6]}.{d[6:8]}" if len(d) == 8 else default


class OltaTaxLawClient:
    """지방세법령정보시스템 판례·해석 검색 클라이언트 (세션 재사용 + 캐싱 + 재접속)"""

    def __init__(
        self,
        verify_ssl: bool = True,
        timeout: int = 20,
        cache_ttl: int = DEFAULT_CACHE_TTL,
        min_request_interval: float = DEFAULT_MIN_INTERVAL,
    ):
        self.session = self._new_session()
        self.verify_ssl = verify_ssl
        self.timeout = timeout

        self._cache_ttl = cache_ttl
        self._cache: dict = {}

        self._min_request_interval = min_request_interval
        self._last_request_ts = 0.0
        self._throttle_lock = threading.Lock()
        self._canary = None  # (검사시각, 정상여부)

    @staticmethod
    def _new_session() -> requests.Session:
        s = new_session()
        s.headers.update({"User-Agent": USER_AGENT})
        return s

    # ── 요청 ────────────────────────────────────────────────────────────────
    def _throttle(self):
        with self._throttle_lock:
            wait = self._min_request_interval - (time.time() - self._last_request_ts)
            if wait > 0:
                time.sleep(wait)
            self._last_request_ts = time.time()

    def _request(self, method: str, url: str, **kwargs) -> str:
        """한 번 실패하면 새 세션으로 한 번 더 시도한다 (세션 만료·일시 오류 대비)."""
        for attempt in (1, 2):
            self._throttle()
            try:
                resp = self.session.request(method, url, verify=self.verify_ssl, timeout=self.timeout, **kwargs)
                resp.raise_for_status()
                resp.encoding = "utf-8"
                return resp.text
            except requests.exceptions.RequestException as e:
                if attempt == 2:
                    raise
                logger.warning("요청 실패, 새 세션으로 다시 시도합니다: %s", e)
                self.session = self._new_session()

    def _fetch_page(self, category: str, keyword: str, page: int = 1, date_from: Optional[str] = None,
                    date_to: Optional[str] = None, sort: str = "relevance") -> str:
        start = max(page - 1, 0) * PAGE_SIZE
        if category == LOCAL_GOV_KEY:
            # 세목별검색 — taxNo를 비우면 전 세목, lawItem=80000이 '자치단체 질의회신' 범위.
            # 정렬은 일자순만 있다(0=최신순).
            return self._request("GET", LOCAL_GOV_URL, params={
                "menuNo": "10010000", "upperMenuId": "10000000", "pageIndex": max(page, 1),
                "pageUnit": PAGE_SIZE, "taxNo": "", "lawItem": "80000", "srchWrd": keyword or "",
                "sdate": re.sub(r"\D", "", date_from or ""), "edate": re.sub(r"\D", "", date_to or ""),
                "taxItemInfoAlign": "0",
            })
        page_name, collection, _ = LIST_PAGES[category]
        url = EXPLAIN_URL + page_name
        return self._request("POST", url, headers={"Referer": url}, data={
            "searchType": "1",
            "detailSearchIsOnOff": "on",
            "query": keyword or "",
            "startCount": str(start),
            "sort": SORT_OPTIONS[sort],
            "collection": collection,
            "startDate": _fmt_dot(date_from, "1970.01.01"),
            "endDate": _fmt_dot(date_to, time.strftime("%Y.%m.%d")),
            "searchField": "ALL",
            "reQuery": "",
            "taxTitleStr": "",
            "range": "ALL",
        })

    def _fetch_category(self, category: str, keyword: str, **kw) -> dict:
        html = self._fetch_page(category, keyword, **kw)
        parsed = self._parse_list(html, category)
        if parsed is None:
            raise OltaParseError(f"{CATEGORY_KEY_NAME(category)} 목록 화면을 해석하지 못함 — 사이트 구조 변경 가능성")
        return parsed

    def _canary_ok(self, trust_cached_success: bool = True) -> bool:
        """파서 생존 확인 — 항상 결과가 있어야 하는 키워드로 파싱이 되는지 검사.
        정상 판정은 10분, 실패 판정은 60초 캐시 (일시 장애가 오래 눌러붙지 않게)."""
        now = time.time()
        if self._canary:
            ts, ok = self._canary
            if not ok and now - ts < 60:
                return False
            if ok and trust_cached_success and now - ts < 600:
                return True
        try:
            ok = bool(self._fetch_category("tax_tribunal", CANARY_KEYWORD)["items"])
        except Exception as e:  # noqa: BLE001 — 카나리 실패는 '판정 불가'로만 쓰인다
            logger.warning("카나리 검사 실패: %s", e)
            ok = False
        self._canary = (now, ok)
        return ok

    def _cache_key(self, **kwargs) -> str:
        return json.dumps(kwargs, sort_keys=True, ensure_ascii=False)

    # ── 검색 ────────────────────────────────────────────────────────────────
    def _search_uncached(self, keyword: str, categories: Optional[list] = None, sort: str = "relevance") -> dict:
        """카테고리마다 목록 화면 첫 쪽(10건)을 동시에 받는다. 일부 카테고리만 실패하면 그 카테고리에
        status=UPSTREAM_ERROR/PARSE_ERROR를 적고 나머지는 돌려준다. 전부 실패하면 예외."""
        cats = [c for c in (categories or ALL_CATEGORY_KEYS) if c in ALL_CATEGORY_KEYS]
        futures = {c: _POOL.submit(self._fetch_category, c, keyword, sort=sort) for c in cats}
        result, errors = {}, []
        for c, f in futures.items():
            try:
                result[c] = f.result()
            except (OltaParseError, requests.exceptions.RequestException) as e:
                errors.append(e)
                result[c] = {"name_kr": CATEGORY_KEY_NAME(c), "total_count": 0, "items": [],
                             "status": "PARSE_ERROR" if isinstance(e, OltaParseError) else "UPSTREAM_ERROR",
                             "오류": str(e)[:200]}
        if errors and len(errors) == len(cats):
            raise errors[0]
        return result

    def search(
        self,
        keyword: str,
        categories: Optional[list] = None,
        view_count: int = 5,
        tax_type_filter: Optional[str] = None,
        exclude_doc_nos: Optional[set] = None,
        use_cache: bool = True,
        sort: str = "relevance",
    ) -> dict:
        """
        키워드로 지방세법령정보시스템의 판례·해석을 카테고리별로 검색합니다.

        Args:
            keyword: 검색어 (공백은 AND, 사이트 연산자 &·|·! 사용 가능)
            categories: ALL_CATEGORY_KEYS 중 원하는 것만 선택 (기본값: 전체)
                "court"(법원판례), "moi_ruling"(행안부 유권해석), "mole_ruling"(법제처 유권해석),
                "tax_tribunal"(조세심판원 결정례), "audit"(감사원 심사결정례),
                "constitutional"(헌법재판소 결정례), "local_gov_ruling"(자치단체 질의회신)
            view_count: 카테고리별 최대 결과 개수 (최대 10 — 목록 첫 쪽. 더 보려면 search_collection)
            tax_type_filter: 세목명에 이 문자열이 포함된 것만 남김 (예: "취득세")
            exclude_doc_nos: 이미 다른 소스(예: 국세법령정보시스템)에서 확인된 문서번호 집합.
                정규화 후 일치하는 항목은 결과에서 제외합니다 (중복 방지).
            use_cache: 캐시 사용 여부
            sort: "relevance"(정확도순, 기본) | "date_desc"(최신순). 자치단체 질의회신은 항상 최신순
        """
        if sort not in SORT_OPTIONS:
            raise ValueError(f"sort는 {list(SORT_OPTIONS.keys())} 중 하나여야 합니다")
        cats = list(categories) if categories else list(ALL_CATEGORY_KEYS)
        cache_key = None
        cached_hit = False
        if use_cache:
            cache_key = self._cache_key(keyword=keyword, categories=sorted(cats), sort=sort)
            cached = self._cache.get(cache_key)
            if cached and (time.time() - cached[0]) < self._cache_ttl:
                logger.info("캐시된 결과 반환: %s", keyword)
                result, cached_hit = cached[1], True
            else:
                result = self._search_uncached(keyword, cats, sort)
        else:
            result = self._search_uncached(keyword, cats, sort)

        # 전부 0건이면 '0건'인지 '파서 파손'인지 카나리로 판별. 빈 결과는 카나리 통과 전에는 캐시하지 않는다
        # — 파서가 깨진 동안 저장된 빈 결과가 회복 후에도 TTL 동안 '정상 0건'으로 서빙되는 것을 막기 위함
        if not any(v.get("items") for v in result.values() if isinstance(v, dict)):
            if not self._canary_ok(trust_cached_success=False):
                if cache_key:
                    self._cache.pop(cache_key, None)
                raise OltaParseError(
                    "지방세법령정보시스템 검색결과를 해석하지 못함 — 카나리 검색"
                    f"('{CANARY_KEYWORD}')도 파싱 실패. 사이트 구조 변경 가능성이 높음"
                )
        has_error = any(isinstance(v, dict) and v.get("status") in ("PARSE_ERROR", "UPSTREAM_ERROR")
                        for v in result.values())
        if cache_key and not cached_hit and not has_error:
            self._cache[cache_key] = (time.time(), result)

        result = {k: v for k, v in result.items() if k in cats}
        # 세목 필터 / view_count 제한 / 중복 제외는 매번 새로 적용 (캐시된 원본은 건드리지 않음)
        result = {k: dict(v, items=list(v["items"])) for k, v in result.items()}

        if tax_type_filter:
            for v in result.values():
                v["items"] = [it for it in v["items"] if it.get("tax_type") and tax_type_filter in it["tax_type"]]

        excluded_count = None
        if exclude_doc_nos:
            normalized_exclude = {normalize_doc_no(d) for d in exclude_doc_nos}
            excluded_count = 0
            for v in result.values():
                kept = [
                    it for it in v["items"]
                    if normalize_doc_no(it.get("doc_no", "")) not in normalized_exclude
                ]
                excluded_count += len(v["items"]) - len(kept)
                v["items"] = kept

        for v in result.values():
            v["items"] = v["items"][:view_count]

        total = sum(v.get("total_count", 0) for v in result.values() if isinstance(v, dict))
        if total == 0 and not has_error:
            result["status"] = "NOT_FOUND"
            result["_guidance"] = (
                f"'{keyword}'에 대한 검색 결과가 없습니다 (검색 자체는 정상 수행됨). "
                "검색어를 더 짧게 바꾸거나 동의어로 다시 시도해 보세요."
            )
        else:
            result["status"] = "OK"
        if has_error:
            result["_guidance"] = ("일부 카테고리 조회에 실패했습니다(해당 카테고리의 status 참고) — "
                                   "그 카테고리에 자료가 없다는 뜻이 아닙니다.")

        # 제외 건수는 호출자가 세려고 같은 검색을 한 번 더 돌리지 않도록 여기서 돌려준다.
        # (exclude_doc_nos를 준 호출에만 붙으므로 일반 검색 응답은 그대로다)
        if excluded_count is not None:
            result["excluded_count"] = excluded_count

        return result

    def search_collection(
        self,
        keyword: str,
        category: str,
        page: int = 1,
        view_count: int = 10,
        date_from: Optional[str] = None,   # YYYYMMDD
        date_to: Optional[str] = None,     # YYYYMMDD
        sort: str = "relevance",           # relevance | date_desc
    ) -> dict:
        """
        특정 카테고리의 목록을 페이지네이션·기간·정렬과 함께 검색합니다.

        Args:
            keyword: 검색어 (비우면 그 카테고리 전체 — sort='date_desc'와 함께 쓰면 최근 등록분)
            category: ALL_CATEGORY_KEYS 중 하나
            page: 페이지 번호 (1부터, 페이지당 10건 서버 고정)
            view_count: 반환할 결과 개수
            date_from / date_to: 검색 기간 YYYYMMDD (서버측 필터)
            sort: "relevance"(정확도순) | "date_desc"(최신순). 자치단체 질의회신은 항상 최신순
        """
        if category not in ALL_CATEGORY_KEYS:
            raise ValueError(f"category는 {ALL_CATEGORY_KEYS} 중 하나여야 합니다")
        if sort not in SORT_OPTIONS:
            raise ValueError(f"sort는 {list(SORT_OPTIONS.keys())} 중 하나여야 합니다")

        data = self._fetch_category(category, keyword, page=page, date_from=date_from, date_to=date_to, sort=sort)
        if not data["items"] and data["total_count"] == 0 and keyword and not self._canary_ok(trust_cached_success=False):
            raise OltaParseError(
                "지방세법령정보시스템 카테고리 검색결과를 해석하지 못함 — 카나리 검색"
                f"('{CANARY_KEYWORD}')도 파싱 실패. 사이트 구조 변경 가능성이 높음"
            )
        data["items"] = data["items"][:view_count]
        data["page"] = page
        if category == LOCAL_GOV_KEY and sort == "relevance":
            data["정렬"] = "자치단체 질의회신은 일자 최신순만 지원합니다"
        data["status"] = "OK" if (data["items"] or data["total_count"] > 0) else "NOT_FOUND"
        return data

    # ── 본문 ────────────────────────────────────────────────────────────────
    def get_detail(self, category: str, doc_id: str) -> dict:
        """
        문서 본문 전문을 조회합니다. 모든 카테고리 지원.

        Args:
            category: ALL_CATEGORY_KEYS 중 하나
            doc_id: 검색 결과의 doc_id 필드 값 (법원판례는 '관계번호_문서번호' 형태)
        """
        pattern = DETAIL_URL_PATTERNS.get(category)
        doc_id = str(doc_id or "").strip()
        if pattern is None:
            return {"status": "INVALID_INPUT", "found": False,
                    "message": f"category는 {list(DETAIL_URL_PATTERNS)} 중 하나여야 합니다"}
        if category == "court":
            nums = re.findall(r"\d+", doc_id)
            if len(nums) != 2:
                return {"status": "INVALID_INPUT", "found": False,
                        "message": ("법원판례 doc_id는 검색 결과의 값 그대로('관계번호_문서번호', 예: 20002929_60099411) "
                                    "주세요 — 번호 2개가 모두 있어야 본문이 열립니다.")}
            url = BASE_URL + pattern.format(rel=nums[0], num=nums[1])
        else:
            if not doc_id.isdigit():
                return {"status": "INVALID_INPUT", "found": False, "message": "doc_id는 숫자입니다 (검색 결과의 doc_id)"}
            url = BASE_URL + pattern.format(doc_id=doc_id)

        text = self._detail_text(self._request("GET", url))
        if len(text) < 100:
            return {
                "status": "NOT_FOUND",
                "found": False,
                "message": ("본문을 추출하지 못했습니다 — doc_id가 유효하지 않거나(재검색으로 "
                            "최신 doc_id 확인 권장), 드물게 상세 페이지 구조가 바뀐 경우입니다."),
                "url": url,
            }
        return {"status": "OK", "found": True, "url": url, "content": text}

    @staticmethod
    def _detail_text(html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for t in soup(["script", "style", "noscript"]):
            t.decompose()
        root = soup.find("div", class_="cont") or soup.find("div", id="content") or soup.body or soup
        lines = [ln.strip() for ln in root.get_text("\n", strip=True).split("\n")]
        # 상단 도구 막대(다운로드·글자크기·프린트 안내·닫기)를 덜어낸다
        if "닫기" in lines[:15]:
            lines = lines[lines.index("닫기") + 1:]
        # 법원판례 상세는 앞에 목차·빈 심급 틀('심- ()', '판결요지', '주문 /', '이유' 반복)이 붙는다 —
        # 첫 실제 심급 제목('3심-대법원 …', '1심-서울행정법원 …')부터 남긴다
        for i, ln in enumerate(lines):
            if re.match(r"^\d심-\S", ln):
                lines = lines[i:]
                break
        return "\n".join(ln for ln in lines if ln)

    # ── 파싱 ────────────────────────────────────────────────────────────────
    @staticmethod
    def _parse_list(html: str, category: str) -> Optional[dict]:
        """목록 화면 한 쪽을 {name_kr, total_count, items}로. 화면 구조를 못 찾으면 None."""
        soup = BeautifulSoup(html, "html.parser")
        count = soup.select_one("p.count span")
        ul = soup.select_one("ul.search_out")
        if count is None or ul is None:
            return None
        try:
            total = int(re.sub(r"\D", "", count.get_text()) or 0)
        except ValueError:
            return None
        clean = OltaTaxLawClient._clean_local_item if category == LOCAL_GOV_KEY else OltaTaxLawClient._clean_item
        items = []
        for li in ul.find_all("li", recursive=False):
            if _NO_RESULT in li.get_text():
                continue
            it = clean(li)
            if it:
                items.append(it)
        # 세목별검색의 '검색총건수'는 고른 범위의 합계 — 범위를 80000 하나로 주므로 질의회신 건수와 같다(실측)
        return {"name_kr": CATEGORY_KEY_NAME(category), "total_count": total, "items": items}

    @staticmethod
    def _parse(html: str) -> dict:
        """(예전 통합검색 화면 파서 — 회귀 테스트 픽스처용으로 남겨 둔다. 서비스 경로에서는 쓰지 않는다.)"""
        soup = BeautifulSoup(html, "html.parser")
        result = {}
        for title_tag in soup.select("p.se_title"):
            header_text = title_tag.get_text(strip=True)
            m = re.match(r"^(.*?)\(총([\d,]+)건\)$", header_text)
            if not m:
                continue
            name_kr, count_str = m.group(1), m.group(2)
            key = CATEGORY_KEY_BY_KR.get(name_kr)
            if key is None:
                logger.warning("알 수 없는 카테고리 헤더: %s", name_kr)
                continue
            ul = title_tag.find_next("ul", class_="search_out")
            items = [it for it in (OltaTaxLawClient._clean_item(li) for li in (ul.find_all("li", recursive=False) if ul else [])) if it]
            result[key] = {"name_kr": name_kr, "total_count": int(count_str.replace(",", "")), "items": items}
        return result

    @staticmethod
    def _split_meta(text: str):
        m = _META_PATTERN.match(text)
        if m:
            return m.group("case_no").strip() or None, re.sub(r"[.\-]", "", m.group("date"))
        return (text or None), None

    @staticmethod
    def _clean_item(li) -> Optional[dict]:
        # 메타 정보 컨테이너: 법원판례는 <div class="top">인 화면도 있고, 나머지는 첫 번째 <p>
        meta = li.find("div", class_="top") or li.find("p")
        tt_p = li.find("p", class_="tt")
        txt_p = li.find("p", class_="txt")
        if meta is None or tt_p is None:
            return None

        part_span = meta.find("span", class_="part")
        label_span = meta.find("span", class_="label")
        court_span = meta.find("span", class_="part_r01")  # 법원판례에서 법원 급(대법원/하급심)
        tax_type = part_span.get_text(strip=True) if part_span else None
        result_label = label_span.get_text(strip=True) if label_span else None
        court_level = court_span.get_text(strip=True) if court_span else None

        # part/label/court span을 제외한 나머지 텍스트에서 "사건번호(날짜)" 패턴 추출
        excluded = {id(part_span), id(label_span), id(court_span)}
        middle_parts = []
        for child in meta.children:
            if id(child) in excluded:
                continue
            text = child.get_text(strip=True) if hasattr(child, "get_text") else str(child).strip()
            if text:
                middle_parts.append(text)
        doc_no, date = OltaTaxLawClient._split_meta(" ".join(middle_parts).strip())

        title_link = tt_p.find("a")
        title = title_link.get_text(strip=True) if title_link else tt_p.get_text(strip=True)
        onclick = (title_link.get("onclick") or title_link.get("href") or "") if title_link else ""
        # 팝업 함수 인자: 대부분 문서번호 1개, 법원판례는 decisionDtlpopUp(관계번호, 문서번호, null)
        nums = re.findall(r"\d{6,}", onclick)
        doc_id = None
        if "decisionDtlpopUp" in onclick and len(nums) >= 2:
            doc_id = f"{nums[0]}_{nums[1]}"
        elif nums:
            doc_id = nums[-1]

        summary = None
        if txt_p:
            summary_link = txt_p.find("a")
            summary = summary_link.get_text(strip=True) if summary_link else txt_p.get_text(strip=True)

        item = {
            "title": title,
            "doc_no": doc_no,
            "date": date,
            "tax_type": tax_type,
            "result": result_label,
            "summary": summary or None,
            "doc_id": doc_id,
        }
        if "decisionDtlpopUp" in onclick and doc_no:
            # v5.15 목록 화면에는 법원 급 표시(part_r01)가 없고 사건번호가 '대법원2025두35102'처럼 붙어 온다 —
            # 예전 통합검색 표기('대법원 2025두35102')로 띄우고, 법원 급은 법원명으로 채운다
            m = re.match(r"^(\D+?)\s*(\d{4}\S*)$", doc_no)
            if m:
                item["doc_no"] = f"{m.group(1)} {m.group(2)}"
                court_level = court_level or ("대법원" if m.group(1).startswith("대법원") else "하급심")
        if court_level:
            item["court_level"] = court_level
        return item

    @staticmethod
    def _clean_local_item(li) -> Optional[dict]:
        """세목별검색 목록의 한 줄: <p><span class=part>자치</span><span class=part>취득세</span>
        세제과-271 (2014.01.07)</p> + 제목·요지 링크 javascript:openPop('80000','60046656','', '60046656')."""
        ps = li.find_all("p", recursive=False)
        if not ps:
            return None
        meta, tt_p, txt_p = ps[0], li.find("p", class_="tt"), li.find("p", class_="txt")
        if tt_p is None:
            return None
        parts = [s.get_text(strip=True) for s in meta.find_all("span", class_="part")]
        label = meta.find("span", class_="label")
        for s in meta.find_all("span"):
            s.extract()
        doc_no, date = OltaTaxLawClient._split_meta(re.sub(r"\s+", " ", meta.get_text(" ", strip=True)))
        a = tt_p.find("a")
        href = (a.get("href") or a.get("onclick") or "") if a else ""
        m = re.search(r"openPop\(\s*'?(\d+)'?\s*,\s*'?(\d+)'?", href)
        summary = txt_p.get_text(strip=True) if txt_p else None
        return {
            "title": (a or tt_p).get_text(strip=True),
            "doc_no": doc_no,
            "date": date,
            "tax_type": (parts[-1] if len(parts) > 1 else "") or None,  # 전 세목 검색이면 세목 칸이 비어 온다
            "result": label.get_text(strip=True) if label else None,
            "summary": summary or None,
            "doc_id": m.group(2) if m else None,
        }


def CATEGORY_KEY_NAME(category: str) -> str:
    """카테고리 키 → 화면 표시 이름."""
    if category == LOCAL_GOV_KEY:
        return LOCAL_GOV_NAME
    return LIST_PAGES.get(category, (None, None, category))[2]


def normalize_doc_no(doc_no: str) -> str:
    """문서번호 비교용 정규화 — 공백/하이픈 등 구분자를 제거해 표기 차이를 흡수합니다.
    예: '조심-2023-서-9465' -> '조심2023서9465' """
    if not doc_no:
        return ""
    return re.sub(r"[\s\-–—,()]", "", doc_no)


if __name__ == "__main__":
    logging.getLogger().setLevel(logging.DEBUG)
    client = OltaTaxLawClient()

    print("=== 지방세법령정보시스템 검색: '생애최초' ===")
    result = client.search("생애최초", view_count=3)
    for key, data in result.items():
        if not isinstance(data, dict):
            print(key, data)
            continue
        print(f"\n--- {data['name_kr']} (총 {data['total_count']}건) ---")
        for item in data["items"]:
            print(f"- [{item['tax_type']}] {item['title']} ({item['doc_no']}, {item['date']}) {item['result']} id={item['doc_id']}")
