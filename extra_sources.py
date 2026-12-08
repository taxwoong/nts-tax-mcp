# -*- coding: utf-8 -*-
"""
extra_sources.py — v5.15 추가 수집원 (2026-12-08 실측)

  국세청(taxlaw.nts.go.kr action.do · /html/ 정적 표)
    · 고시·훈령 목록/연혁/본문 ........ ASISTF001MR01 · ASISTA011PR03 · ASISTA011PR02
    · 납세자보호위원회 심의사례 ...... ASIPRC019MR02 {ntstDcmClCd:"14"} (174건, 본문은 붙임 HWP)
    · 감사원 심사청구 결정 ........... ASIPDM001MR01 {lnkClCd:"02"} (3,129건, 본문은 붙임 PDF)
    · 세목별 요약정보(고시이자율 등) .. /html/U_<코드>.html (USEBGG001M.do 화면이 불러 쓰는 정적 HTML)
  지방세(olta.re.kr — robots 허용 경로만)
    · 지방세 운영예규(기본통칙) ....... /ordinance/basicGeneralPrincipleView.do?LawType=…
    · 게시판(훈령·예규·고시, 시가표준액, 입법예고, 별표서식, 참고자료) /cop/bbs/selectBoardList.do
  법제처(law.go.kr DRF) — 부처 1차 해석 target={기관}CgmExpc (행안부 지방세·관세청 등)

개인정보: 국세청 응답에는 담당자 이름·전화(ntstJrsdDnoCnoCntn, fnm 등)가 섞여 온다 — 여기서 만드는 결과에는
넣지 않는다 (부서명만 남긴다).

이 모듈은 파싱·조회만 한다. MCP 도구 등록은 server_more.py.
"""
import html as _html
import io
import logging
import re
import threading
import time
import zipfile
from typing import Optional

from bs4 import BeautifulSoup

logger = logging.getLogger("nts-tax-mcp")

NTS_BASE = "https://taxlaw.nts.go.kr"
OLTA_BASE = "https://olta.re.kr"


# ---------------------------------------------------------------------------
# 공통: 글자 정리 · 붙임 글자 추출 (HWP·HWPX·PDF)
# ---------------------------------------------------------------------------
def clean_html_text(s: Optional[str]) -> str:
    """국세청 본문 필드의 <br>·&nbsp;·태그를 글자로."""
    if not s:
        return ""
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</p\s*>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = _html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+\n", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


_HWPX_TOKEN = re.compile(r"<hp:t\b[^>]*?(?:/>|>(.*?)</hp:t>)|</hp:p>|<hp:lineBreak\s*/>|<hp:tab\b[^>]*/>", re.S)


def hwpx_section_text(xml: bytes) -> str:
    """HWPX 본문(Contents/sectionN.xml) → 글자. 문단(</hp:p>)마다 줄을 나눈다 — 표 칸도 문단이라 한 줄씩 나온다."""
    s = xml.decode("utf-8", "replace")
    out = []
    for m in _HWPX_TOKEN.finditer(s):
        tok = m.group(0)
        if tok == "</hp:p>" or tok.startswith("<hp:lineBreak"):
            out.append("\n")
        elif tok.startswith("<hp:tab"):
            out.append("\t")
        elif m.group(1):
            out.append(_html.unescape(re.sub(r"<[^>]+>", "", m.group(1))))
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_HWPML_TOKEN = re.compile(r"<CHAR\b[^>]*?(?:/>|>(.*?)</CHAR>)|</P>|<LINEBREAK\s*/>|<TAB\b[^>]*/>", re.S)


def hwpml_text(xml: bytes) -> str:
    """HWPML(한글 XML 문서, 법제처·olta 첨부에 '.hwp' 이름으로 온다) → 글자. 본문(<BODY>)의 <CHAR>만 모은다."""
    s = xml.decode("utf-8", "replace")
    i = s.find("<BODY")
    s = s[i:] if i >= 0 else s
    out = []
    for m in _HWPML_TOKEN.finditer(s):
        tok = m.group(0)
        if tok == "</P>" or tok.startswith("<LINEBREAK"):
            out.append("\n")
        elif tok.startswith("<TAB"):
            out.append("\t")
        elif m.group(1):
            out.append(_html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).replace("\xa0", " "))
    text = re.sub(r"[ \t]+\n", "\n", "".join(out))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_ZIP_DOC_EXT = (".hwp", ".hwpx", ".pdf")
_ZIP_MEMBER_MAX = 30 * 1024 * 1024


def _zip_name(info) -> str:
    # 한글 파일명이 UTF-8 표시 없이 CP949로 들어 있는 압축이 많다 (zipfile은 cp437로 읽는다)
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def _zip_documents_text(z, depth: int) -> str:
    """압축 안의 HWP·HWPX·PDF 글자를 '[파일명]' 머리와 함께 잇는다 (압축 속 압축은 한 단계까지)."""
    from hwp_text import HwpExtractError
    parts = []
    for info in z.infolist():
        name = _zip_name(info)
        low = name.lower()
        if info.is_dir() or info.file_size > _ZIP_MEMBER_MAX:
            continue
        if low.endswith(_ZIP_DOC_EXT) or (low.endswith(".zip") and depth < 1):
            try:
                _, txt = attachment_text(z.read(info), depth + 1)
            except (HwpExtractError, zipfile.BadZipFile, RuntimeError) as e:
                parts.append(f"[{name}] (글자 추출 실패: {e})")
                continue
            if txt.strip():
                parts.append(f"[{name}]\n{txt}")
    return "\n\n".join(parts).strip()


def attachment_text(content: bytes, depth: int = 0) -> tuple:
    """붙임 바이트 → (형식, 글자). 못 읽는 형식(xlsx 등)은 (형식, ""). 압축(zip)은 안의 HWP·HWPX·PDF를 읽는다.
    HWP 형식 오류는 hwp_text.HwpExtractError로 올라간다."""
    if content[:5] == b"%PDF-":
        from nts_tax_ruling_search import _pdf_text
        return "pdf", _pdf_text(content)
    if content[:4] == b"PK\x03\x04":
        try:
            z = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile:
            return "zip", ""
        names = z.namelist()
        secs = [n for n in names if re.fullmatch(r"Contents/section\d+\.xml", n)]
        if secs:
            secs.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
            return "hwpx", "\n".join(hwpx_section_text(z.read(n)) for n in secs).strip()
        if any(n.startswith("xl/") for n in names):
            return "xlsx", ""
        return "zip", _zip_documents_text(z, depth)
    head = content[:600].lstrip(b"\xef\xbb\xbf")
    if head.startswith(b"<?xml") and b"<HWPML" in head:
        return "hwpml", hwpml_text(content)
    from hwp_text import extract_text
    return "hwp", extract_text(content)


def slice_text(text: str, max_chars: int, start_char: int) -> dict:
    max_chars = min(max(int(max_chars or 20000), 1000), 60000)
    start_char = max(int(start_char or 0), 0)
    part = text[start_char:start_char + max_chars]
    out = {"total_chars": len(text), "start_char": start_char, "본문": part}
    nxt = start_char + len(part)
    if nxt < len(text):
        out["next_start_char"] = nxt
        out["잘림"] = f"본문이 길어 {start_char:,}~{nxt:,}자만 실었습니다 — start_char={nxt}로 이어 읽으세요."
    return out


class _TTLCache:
    """작은 메모리 캐시 (목록 전체를 하루 단위로 들고 있는 용도)."""

    def __init__(self, ttl: float):
        self.ttl = ttl
        self._d = {}
        self._lock = threading.Lock()

    def get(self, key, loader):
        now = time.time()
        with self._lock:
            hit = self._d.get(key)
            if hit and hit[0] > now:
                return hit[1]
        val = loader()
        with self._lock:
            self._d[key] = (now + self.ttl, val)
        return val


_DAY = _TTLCache(24 * 3600)


def _terms(keyword: str) -> list:
    return [t for t in re.split(r"\s+", (keyword or "").strip()) if t]


def _page(rows: list, page: int, view_count: int, cap: int = 50) -> tuple:
    page = max(int(page or 1), 1)
    view_count = min(max(int(view_count or 10), 1), cap)
    start = (page - 1) * view_count
    return rows[start:start + view_count], page, view_count


# ---------------------------------------------------------------------------
# 국세청 고시·훈령
# ---------------------------------------------------------------------------
NOTICE_KINDS = {"고시": "01", "훈령": "03"}


def _notice_row(x: dict, kind: str) -> dict:
    return {"notice_id": x.get("ntarBscId"), "종류": kind, "명칭": (x.get("ntarNm") or "").strip(),
            "세목": x.get("ntstSjtClNm"), "최종발령일": x.get("ntarPmgDt"),
            "소관부서": x.get("ntstJrsdDnoNm")}   # 담당자 이름·전화(ntstJrsdDnoCnoCntn)는 싣지 않는다


def nts_notice_all(client, kind: str) -> list:
    """고시(207)·훈령(147) 목록 전체 — 하루 캐시."""
    code = NOTICE_KINDS[kind]

    def load():
        v = client.action("ASISTF001MR01", {"ntarClCd": code, "searchKeyword": "", "ntstSjtClCd": "All",
                                              "recordCountPerPage": 1000, "pageIndex": 1})
        rows = v.get("notcFeldDVOList")
        if rows is None:
            from nts_tax_ruling_search import NtsParseError
            raise NtsParseError("고시·훈령 목록(notcFeldDVOList)이 응답에 없습니다")
        return [_notice_row(x, kind) for x in rows]
    return _DAY.get(("notice", code), load)


def nts_notice_search(client, keyword: str = "", kind: str = "", page: int = 1, view_count: int = 10) -> dict:
    kinds = [kind] if kind else list(NOTICE_KINDS)
    for k in kinds:
        if k not in NOTICE_KINDS:
            raise ValueError(f"kind는 {list(NOTICE_KINDS)} 중 하나 (생략하면 둘 다)")
    rows = [r for k in kinds for r in nts_notice_all(client, k)]
    terms = _terms(keyword)
    if terms:
        rows = [r for r in rows if all(t in f"{r['명칭']} {r['세목'] or ''}" for t in terms)]
    rows.sort(key=lambda r: r.get("최종발령일") or "", reverse=True)
    items, page, view_count = _page(rows, page, view_count)
    return {"total_count": len(rows), "page": page, "items": items}


def nts_notice_detail(client, notice_id: str, version_id: str = "", kind: str = "") -> dict:
    """연혁(발령본 목록)과 고른 발령본의 본문(조문별). 본문이 비거나 짧으면 붙임 fleId를 돌려준다."""
    kinds = [kind] if kind else list(NOTICE_KINDS)
    hist, used = [], None
    for k in kinds:
        v = client.action("ASISTA011PR03", {"ntarBscId": notice_id, "ntarClCd": NOTICE_KINDS[k]})
        hist = v.get("ntarHsryInqrCtlDVOList") or []
        if hist:
            used = k
            break
    if not hist:
        return {"status": "NOT_FOUND", "message": f"notice_id={notice_id}의 발령 연혁이 없습니다 — nts_notice_search로 "
                                                  "notice_id를 다시 확인하세요."}
    hist.sort(key=lambda h: (h.get("ntarPmgDt") or "", h.get("ntarBrkdId") or ""), reverse=True)
    versions = [{"version_id": h.get("ntarBrkdId"), "발령번호": h.get("ntarPmgNo"), "발령일": h.get("ntarPmgDt"),
                 "시행일": h.get("ntarEnfrDt")} for h in hist]
    ver = version_id or versions[0]["version_id"]
    if ver not in {v["version_id"] for v in versions}:
        raise ValueError(f"version_id {ver}는 이 고시·훈령의 연혁에 없습니다")
    b = client.action("ASISTA011PR02", {"ntarBscId": notice_id, "ntarBrkdId": ver})
    rows = b.get("mndtAmstRuleDetailDVOList") or []
    parts, name, fle = [], None, b.get("fleId") or ""
    for r in sorted(rows, key=lambda r: r.get("ntarTextSn") or 0):
        name = name or (r.get("ntarNm") or "").strip()
        fle = fle or r.get("fleId") or ""
        head = clean_html_text(r.get("ntarTextNm"))
        body = clean_html_text(r.get("ntarTextCntn"))
        parts.append(f"{head}\n{body}".strip() if head else body)
    chosen = next(v for v in versions if v["version_id"] == ver)
    return {"status": "OK", "notice_id": notice_id, "종류": used, "명칭": name, "발령본": chosen,
            "최신_발령본인가": ver == versions[0]["version_id"], "연혁": versions,
            "본문": "\n\n".join(p for p in parts if p).strip(), "file_id": fle or None}


# ---------------------------------------------------------------------------
# 국세청 납세자보호위원회 심의사례 · 감사원 심사청구 결정
# ---------------------------------------------------------------------------
SPECIAL_SOURCES = ("납보위", "감사원")


def nts_special_all(client, source: str) -> list:
    if source == "납보위":
        def load():
            v = client.action("ASIPRC019MR02", {"ntstDcmClCd": "14", "recordCountPerPage": 1000, "pageIndex": 1})
            rows = v.get("dcmBscDVOList")
            if rows is None:
                from nts_tax_ruling_search import NtsParseError
                raise NtsParseError("납보위 심의사례 목록(dcmBscDVOList)이 응답에 없습니다")
            # fnm(담당자 이름)은 싣지 않는다
            return [{"case_id": x.get("ntstDcmId"), "제목": (x.get("ntstDcmTtl") or "").strip(),
                     "세목": x.get("ntstTLawClNm"), "등록일": (x.get("frsRgtDtm") or "")[:8],
                     "file_id": x.get("fleId") or None} for x in rows]
        return _DAY.get(("special", "납보위"), load)
    if source == "감사원":
        def load():
            v = client.action("ASIPDM001MR01", {"lnkClCd": "02", "ntstDcmDscmCntn": "", "ntstDcmTtl": "",
                                                "bltnStrtDt": "", "bltnEndDt": "", "recordCountPerPage": 10000,
                                                "pageIndex": 1}, timeout=90)
            rows = v.get("badiRvwDVOList")
            if rows is None:
                from nts_tax_ruling_search import NtsParseError
                raise NtsParseError("감사원 심사결정 목록(badiRvwDVOList)이 응답에 없습니다")
            return [{"case_no": (x.get("ntstDcmDscmCntn") or "").strip(), "결정일": x.get("rgtDt"),
                     "세목": x.get("ntstTlawNm"), "제목": (x.get("ntstDcmTtl") or "").strip(),
                     "요지": clean_html_text(x.get("ntstDcmGistCntn")), "file_id": x.get("fleId") or None}
                    for x in rows]
        return _DAY.get(("special", "감사원"), load)
    raise ValueError(f"source는 {list(SPECIAL_SOURCES)} 중 하나")


def nts_special_search(client, source: str, keyword: str = "", case_no: str = "", tax: str = "",
                       date_from: str = "", date_to: str = "", page: int = 1, view_count: int = 10) -> dict:
    rows = nts_special_all(client, source)
    if case_no:
        want = re.sub(r"\s", "", case_no)
        rows = [r for r in rows if want in re.sub(r"\s", "", r.get("case_no") or r.get("case_id") or "")]
    if tax:
        rows = [r for r in rows if tax.replace("세", "") in (r.get("세목") or "").replace("세", "")]
    dkey = "결정일" if source == "감사원" else "등록일"
    f, t = re.sub(r"\D", "", date_from or ""), re.sub(r"\D", "", date_to or "")
    if f:
        rows = [r for r in rows if (r.get(dkey) or "") >= f]
    if t:
        rows = [r for r in rows if (r.get(dkey) or "")[:8] <= t]
    terms = _terms(keyword)
    if terms:
        rows = [r for r in rows if all(x in f"{r.get('제목', '')} {r.get('요지', '')} {r.get('세목') or ''}"
                                       for x in terms)]
    rows = sorted(rows, key=lambda r: r.get(dkey) or "", reverse=True)
    items, page, view_count = _page(rows, page, view_count)
    return {"total_count": len(rows), "page": page, "items": items}


# ---------------------------------------------------------------------------
# 국세청 세목별 요약정보 (고시이자율·세율·가산세 표)
# ---------------------------------------------------------------------------
def nts_summary_codes(fetch_text) -> dict:
    """USEBGG001M.do 화면 스크립트의 상세구분 목록 → {코드: 이름}. fetch_text(url) -> str."""
    def load():
        t = fetch_text(f"{NTS_BASE}/bg/USEBGG001M.do")
        groups = dict(re.findall(r'<option value="(\d{2}00)"[^>]*>([^<]+)</option>', t))
        out = {}
        for code, name in re.findall(r"val\('(\d{4})'\)\.text\('([^']+)'\)", t):
            g = groups.get(code[:2] + "00", "")
            out.setdefault(code, f"{g} > {name}" if g else name)
        if not out:
            from nts_tax_ruling_search import NtsParseError
            raise NtsParseError("세목별 요약정보 목록을 화면에서 찾지 못했습니다 (화면 개편 가능성)")
        return out
    return _DAY.get(("summary-codes",), load)


def table_text(soup_node) -> str:
    """표를 '칸 | 칸' 줄로, 나머지는 문단 줄로."""
    for t in soup_node.find_all("table"):
        lines = []
        for tr in t.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if any(cells):
                lines.append(" | ".join(cells))
        t.replace_with("\n" + "\n".join(lines) + "\n")
    text = soup_node.get_text("\n", strip=False)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"테이블을 가로로 스크롤 해주세요\.?\n?", "", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def parse_summary_page(html: str) -> str:
    return table_text(BeautifulSoup(html, "html.parser"))


# ---------------------------------------------------------------------------
# OLTA 지방세 운영예규 (기본통칙)
# ---------------------------------------------------------------------------
RULE_LAWS = {"지방세기본법": "BGP_LTB", "지방세징수법": "BGP_LTB_2", "지방세법": "BGP_LT",
             "지방세특례제한법": "BGP_LTAECA"}
RULE_URL = f"{OLTA_BASE}/ordinance/basicGeneralPrincipleView.do"
_RULE_NO = re.compile(r"^\s*(\d+(?:의\d+)?-\d+(?:의\d+)?)\s*【(.*?)】")


def parse_operating_rules(html: str, law_name: str) -> list:
    """운영예규 화면 → [{법, 조, 조문제목, 번호, 제목, 본문}]. 조문(회색 칸)과 예규(흰 칸)가 문서 순서로 번갈아 온다."""
    html = re.sub(r'<a id="\d+"\s*/>', "", html)   # 닫히지 않은 <a/>가 뒤 칸을 감싸 버리지 않게
    soup = BeautifulSoup(html, "html.parser")
    rows, jo, jo_title = [], "", ""
    for el in soup.find_all("dp", class_=["bgp_jo_title", "bgp_gray_area", "bgp_white_area"]):
        cls = el.get("class") or []
        if "bgp_jo_title" in cls:
            jo, jo_title = el.get_text(" ", strip=True), ""
        elif "bgp_gray_area" in cls:
            kids = el.find_all("dp", recursive=False)
            if kids:
                jo_title = kids[0].get_text(" ", strip=True)
        else:
            kids = el.find_all("dp", recursive=False)
            if not kids:
                continue
            head = kids[0].get_text(" ", strip=True)
            m = _RULE_NO.match(head)
            body = "\n".join(_dp_text(k) for k in kids[1:]).strip()
            rows.append({"법": law_name, "조": jo, "조문제목": jo_title,
                         "번호": m.group(1) if m else "", "제목": m.group(2) if m else head, "본문": body})
    return rows


def _dp_text(node) -> str:
    for br in node.find_all("br"):
        br.replace_with("\n")
    text = node.get_text("", strip=False).replace("\xa0", " ")
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def _article_key(s: str) -> str:
    """'제4조의2'·'4의2'·'4조' → '4의2'."""
    m = re.search(r"(\d+)\s*조?\s*(?:의\s*(\d+))?", s or "")
    if not m:
        return ""
    return m.group(1) + (f"의{m.group(2)}" if m.group(2) else "")


def search_operating_rules(rows: list, keyword: str = "", article: str = "", rule_no: str = "") -> list:
    if rule_no:
        want = re.sub(r"\s", "", rule_no)
        return [r for r in rows if r["번호"] == want]
    if article:
        key = _article_key(article)
        rows = [r for r in rows if _article_key(r["조"]) == key]
    terms = _terms(keyword)
    if terms:
        rows = [r for r in rows if all(t in f"{r['제목']} {r['본문']} {r['조문제목']}" for t in terms)]
    return rows


# ---------------------------------------------------------------------------
# OLTA 게시판 (훈령·예규·고시 / 시가표준액 / 입법예고 / 별표서식 / 참고자료)
# ---------------------------------------------------------------------------
BOARDS = {
    "훈령예규고시": ("BBSMSTR_000000000171", "8010200", "8010000"),
    "시가표준액": ("BBSMSTR_000000000214", "12090100", "12090000"),
    "입법예고": ("BBSMSTR_000000000242", "8010400", "8010000"),
    "별표서식": ("BBSMSTR_000000000241", "8010300", "8010000"),
    "참고자료": ("BBSMSTR_000000000261", "12100000", "12000000"),
}
BOARD_LIST_URL = f"{OLTA_BASE}/cop/bbs/selectBoardList.do"
BOARD_ARTICLE_URL = f"{OLTA_BASE}/cop/bbs/selectBoardArticle.do"
FILE_URL = f"{OLTA_BASE}/cmm/fms/FileDown.do"


def parse_board_list(html: str) -> Optional[dict]:
    """게시판 목록 → {total_count, items:[{article_id, 제목, 작성일, 첨부}]}. 구조가 다르면 None."""
    soup = BeautifulSoup(html, "html.parser")
    cnt = soup.select_one("p.count span")
    table = soup.select_one("table.basic_table")
    if cnt is None or table is None:
        return None
    items = []
    for tr in table.select("tbody tr"):
        a = tr.select_one("td.tt a[href*='nttId=']")
        if not a:
            continue
        m = re.search(r"nttId=(\d+)", a["href"])
        tds = tr.find_all("td")
        date = next((td.get_text(strip=True) for td in tds if re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                                                           td.get_text(strip=True))), "")
        # 첨부 여부는 싣지 않는다 — 게시판마다 아이콘 표시가 달라 목록만으로는 틀리게 나온다(시가표준액 게시판)
        items.append({"article_id": m.group(1), "제목": re.sub(r"\s+", " ", a.get_text(" ", strip=True)),
                      "작성일": date})
    return {"total_count": int(re.sub(r"\D", "", cnt.get_text()) or 0), "items": items}


def parse_board_article(html: str) -> Optional[dict]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.select_one("p.view_tt")
    if title is None:
        return None
    meta = {}
    for dl in soup.select("dl.view_hd"):
        dt, dd = dl.find("dt"), dl.find("dd")
        if dt and dd and dt.get_text(strip=True) in ("작성일",):
            meta[dt.get_text(strip=True)] = dd.get_text(strip=True)
    files = []
    for a in soup.select("div.files a[href*='fn_egov_downFile']"):
        m = re.search(r"fn_egov_downFile\('([^']+)'\s*,\s*'(\d+)'\)", a["href"])
        if m:
            files.append({"이름": re.sub(r"\s+", " ", a.get_text(" ", strip=True)),
                          "atch_file_id": m.group(1), "file_sn": m.group(2)})
    body = soup.select_one("div.view_cont")
    text = ""
    if body:
        for br in body.find_all("br"):
            br.replace_with("\n")
        for p in body.find_all("p"):
            p.append("\n")
        text = re.sub(r"[ \t\xa0]+", " ", body.get_text(""))
        text = re.sub(r" *\n *", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return {"제목": re.sub(r"\s+", " ", title.get_text(" ", strip=True)), "작성일": meta.get("작성일", ""),
            "본문": text, "첨부": files}


# ---------------------------------------------------------------------------
# 법제처 부처 1차 해석 (target={기관}CgmExpc)
# ---------------------------------------------------------------------------
# 2026-12-08 실측 건수(검색어 '세'): 행정안전부 3,322 · 관세청 503 · 국토교통부 116 · 고용노동부 100 ·
# 과학기술정보통신부 46 · 해양수산부 45 · 기후에너지환경부 37 · 보건복지부 28 · 조달청 11 · 산업통상부 9 ·
# 농림축산식품부 6 / 재정경제부 2,330 · 국세청 84,892 (이 둘은 본문 없이 국세법령정보시스템 링크만 준다)
MINISTRIES = {
    "행정안전부": "mois", "관세청": "kcs", "국토교통부": "molit", "고용노동부": "moel",
    "보건복지부": "mohw", "해양수산부": "mof", "과학기술정보통신부": "msit", "기후에너지환경부": "me",
    "조달청": "pps", "산업통상부": "motie", "농림축산식품부": "mafra", "재정경제부": "moef", "국세청": "nts",
}
MINISTRY_ALIASES = {"행안부": "행정안전부", "지방세": "행정안전부", "관세": "관세청", "국토부": "국토교통부",
                    "고용부": "고용노동부", "노동부": "고용노동부", "복지부": "보건복지부", "해수부": "해양수산부",
                    "과기정통부": "과학기술정보통신부", "환경부": "기후에너지환경부", "산업부": "산업통상부",
                    "농식품부": "농림축산식품부", "기재부": "재정경제부", "기획재정부": "재정경제부"}
LINK_ONLY = {"moef", "nts"}
_TAG = re.compile(r"<([^/>?!\s]+)>(.*?)</\1>", re.S)


def _cdata(s: str) -> str:
    s = re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", (s or "").strip(), flags=re.S)
    return _html.unescape(s).strip()


def resolve_ministry(org: str) -> tuple:
    name = MINISTRY_ALIASES.get(org, org)
    if name not in MINISTRIES:
        raise ValueError(f"org는 {list(MINISTRIES)} 중 하나 (약칭 {list(MINISTRY_ALIASES)}도 됨)")
    return name, MINISTRIES[name]


def parse_ministry_list(xml: str) -> dict:
    total = re.search(r"<totalCnt>(\d+)</totalCnt>", xml)
    items = []
    for block in re.findall(r"<cgmExpc\b[^>]*>(.*?)</cgmExpc>", xml, re.S):
        d = {k: _cdata(v) for k, v in _TAG.findall(block)}
        items.append({"serial": d.get("법령해석일련번호", ""), "안건명": d.get("안건명", ""),
                      "안건번호": d.get("안건번호", ""), "해석기관": d.get("해석기관명", ""),
                      "해석일자": d.get("해석일자", "")})
    return {"total_count": int(total.group(1)) if total else 0, "items": items}


def parse_ministry_detail(xml: str) -> Optional[dict]:
    if "<CgmExpcService" not in xml:
        return None

    def field(tag):
        # 태그마다 따로 찾는다 — 본문 CDATA 안에 '<질의요지>' 같은 글자가 들어 있어 일반 태그 정규식이 엉킨다
        m = re.search(rf"<{tag}>(.*?)</{tag}>", xml, re.S)
        return _cdata(m.group(1)) if m else ""
    out = {k: field(k) for k in ("법령해석일련번호", "안건명", "안건번호", "업무분야", "해석기관명", "해석일자",
                                 "질의요지", "회답", "이유", "관련법령")}
    link = field("관세법령정보포털원문링크")
    if link:
        out["원문링크"] = link
    return {k: v for k, v in out.items() if v}
