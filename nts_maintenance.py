# -*- coding: utf-8 -*-
"""
nts_maintenance.py — 국세청 세법해석정비(변경·폐지된 예규) 색인 (v5.15, 2026-12-08)

국세법령정보시스템 > 세법해석례 > 세법해석정비(/qt/USEQTE001M.do)는 국세청·기재부가 '더는 유효하지 않다'고
정리한 해석(삭제사례)과 그 자리를 대신하는 해석(유지사례)을 짝으로 공개한다 — 1,003건(2026-12-08).
정비로 삭제된 예규는 국세청 문서번호 조회·검색에서 대부분 사라져(실측: 서면-2021-법령해석법인-1922 NOT_FOUND),
AI가 '없는 문서(인용 환각)'로 오판하거나, 아직 검색되는 옛 예규(부동산거래관리과-186)를 그대로 인용할 수 있다.
그래서 전체 목록(한 번 호출, 약 1.2MB·3초)을 하루 한 번 받아 data/에 두고, 검색·조회·인용 검증 결과에
'해석정비' 표시를 붙인다.

    python nts_maintenance.py refresh      # 지금 받기
    python nts_maintenance.py find 서면-2021-법령해석법인-1922
"""
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from olta_tax_ruling_search import normalize_doc_no

logger = logging.getLogger("nts_maintenance")

ROOT = Path(__file__).resolve().parent
PATH = Path(os.environ.get("NTS_MAINTENANCE_PATH") or ROOT / "data" / "nts_interpretation_maintenance.json")
ACTION_ID = "ASIQTF001MR01"
REFERER = "https://taxlaw.nts.go.kr/qt/USEQTE001M.do"
MAX_AGE_SEC = float(os.environ.get("NTS_MAINTENANCE_MAX_AGE_HOURS", "24")) * 3600
SOURCE = "국세법령정보시스템 세법해석정비(taxlaw.nts.go.kr/qt/USEQTE001M.do)"

# 정비사유 코드표 (공통코드 19363, 2026-12-08 실측) — 사유 본문(ntstItrpMntcCntn)이 비어 있을 때 쓴다
REASONS = {
    "01": "상충되는 2개의 해석사례 중 잘못된 해석사례를 정비하는 경우",
    "02": "당초 사실관계를 잘못 판단하거나 법령해석에 오류가 있는 경우",
    "03": "기존 해석사례를 새로운 해석사례로 변경하는 경우",
    "04": "대법원 판례나 심판례를 수용하여 기존 해석사례를 변경하는 경우",
    "05": "국세법령해석심의위원회의 심의를 거쳐 기존 해석사례를 변경하는 경우",
    "06": "국세청의 기존해석을 변경하는 경우",
    "07": "대법원 판례나 조세심판원 심판례를 수용하여 국세청 해석을 변경하는 경우",
    "08": "기획재정부의 종전 해석을 변경하는 경우",
    "09": "기획재정부에서 해석을 변경하는 대신 세법령을 개정한 경우",
    "10": "세법령 등 개정으로 기존의 해석사례를 그대로 둘 경우 오도된 정보를 줄 수 있는 경우",
    "11": "기획재정부의 종전 해석을 변경하는 경우",
}
_AGENCY_PREFIX = re.compile(r"^(기획재정부|재정경제부|국세청|행정안전부)\s*")


def _split_cases(text: Optional[str]) -> list:
    return [c.strip() for c in re.split(r"[,\n]", text or "") if c.strip()]


def doc_keys(doc_no: str) -> set:
    """문서번호 비교 키 — '서면-2026-상속증여-4482[상속증여세과-847]'처럼 괄호로 붙은 옛 번호와
    '기획재정부 조세정책과-1837'의 기관명 생략형('조세정책과-1837')까지 같은 문서로 본다."""
    keys = set()
    for part in re.split(r"[\[\]]", doc_no or ""):
        part = part.strip()
        if not part:
            continue
        for v in (part, _AGENCY_PREFIX.sub("", part)):
            k = normalize_doc_no(v)
            if len(k) >= 5 and any(ch.isdigit() for ch in k):
                keys.add(k)
    return keys


def _row(x: dict) -> dict:
    code = (x.get("ntstItrpMntcRsnClCd") or "").strip()
    return {
        "id": x.get("ntstItrpMntcId"),
        "세목": x.get("ntstTlawClNm"),
        "요약": (x.get("ntstItrpMntcTtl") or "").strip(),
        "정비사유": (x.get("ntstItrpMntcCntn") or "").strip() or REASONS.get(code) or None,
        "구분": "정비 예정" if x.get("ntstItrpMntcNdYn") == "Y" else "정비 완료",
        "유지사례": _split_cases(x.get("mntnCase")),
        "삭제사례": _split_cases(x.get("dltCase")),
        "등록일": (x.get("frsRgtDtm") or "")[:8],
    }


class MaintenanceIndex:
    def __init__(self, path: Path = PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._loaded_mtime = None
        self.rows: list = []
        self.fetched_at = 0.0
        self._deleted: dict = {}
        self._kept: dict = {}
        self._refreshing = False

    # ── 저장·불러오기 ──
    def _load(self):
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if mtime == self._loaded_mtime:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning("세법해석정비 색인을 읽지 못함: %s", e)
            return
        self._set(data.get("rows") or [], float(data.get("fetched_at") or 0))
        self._loaded_mtime = mtime

    def _set(self, rows: list, fetched_at: float):
        deleted, kept = {}, {}
        for r in rows:
            for c in r.get("삭제사례") or []:
                for k in doc_keys(c):
                    deleted.setdefault(k, []).append(r)
            for c in r.get("유지사례") or []:
                for k in doc_keys(c):
                    kept.setdefault(k, []).append(r)
        self.rows, self.fetched_at, self._deleted, self._kept = rows, fetched_at, deleted, kept

    def refresh(self, client) -> int:
        raw = client.action(ACTION_ID, {
            "ntstTlawClCd": "", "ntstItrpMntcNdYn": "", "ntstItrpMntcRsnClCd": "", "ntstItrpMntcCntn": "",
            "ntstItrpMntcClCd": "01", "bltnStrtDt": "", "bltnEndDt": "", "cntsPrtsNo": "",
            "stttInfpClCdList": ["01", "06"], "recordCountPerPage": 5000, "pageIndex": 1,
        }, referer=REFERER, timeout=90)
        src = raw.get("itlMntcDVOList") or []
        total = int(raw.get("recordCount") or 0)
        if not src or (total and len(src) < total * 0.9):
            raise ValueError(f"세법해석정비 목록이 비었거나 덜 왔습니다 ({len(src)}/{total}) — 기존 색인을 유지합니다")
        rows = sorted((_row(x) for x in src), key=lambda r: (r["등록일"], r["id"] or ""), reverse=True)
        now = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_at": now, "source": SOURCE, "rows": rows}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.path)
        with self._lock:
            self._set(rows, now)
            self._loaded_mtime = self.path.stat().st_mtime
        logger.info("세법해석정비 색인 갱신: %d건", len(rows))
        return len(rows)

    def ensure(self, client_factory=None, wait: bool = False):
        """색인을 쓸 수 있게 한다. 파일이 없으면(첫 실행) wait=True일 때만 그 자리에서 받는다.
        하루가 지났으면 뒤에서 갱신한다(응답은 기다리지 않음)."""
        with self._lock:
            self._load()
        stale = time.time() - self.fetched_at > MAX_AGE_SEC
        if not stale or client_factory is None:
            return
        if not self.rows and wait:
            try:
                self.refresh(client_factory())
            except Exception as e:  # noqa: BLE001
                logger.warning("세법해석정비 색인 받기 실패: %s", e)
            return
        if self._refreshing:
            return
        self._refreshing = True

        def _bg():
            try:
                self.refresh(client_factory())
            except Exception as e:  # noqa: BLE001
                logger.warning("세법해석정비 색인 갱신 실패(기존 색인 유지): %s", e)
            finally:
                self._refreshing = False
        threading.Thread(target=_bg, name="nts-maintenance-refresh", daemon=True).start()

    def available(self) -> bool:
        return bool(self.rows)

    # ── 조회 ──
    def lookup(self, doc_no: str) -> dict:
        """{'삭제': [행…], '유지': [행…]} — 이 문서번호가 정비로 삭제된 해석인지, 정비의 유지사례인지."""
        keys = doc_keys(doc_no)
        out = {"삭제": [], "유지": []}
        for k in keys:
            for r in self._deleted.get(k, []):
                if r not in out["삭제"]:
                    out["삭제"].append(r)
            for r in self._kept.get(k, []):
                if r not in out["유지"]:
                    out["유지"].append(r)
        return out

    def note(self, doc_no: str) -> Optional[dict]:
        """검색·조회 결과 항목에 붙일 짧은 표시 (해당 없으면 None)."""
        hit = self.lookup(doc_no)
        if hit["삭제"]:
            r = hit["삭제"][0]
            return {"상태": f"정비로 삭제된 해석 ({r['구분']}, {r['등록일']})",
                    "대신_볼_해석(유지사례)": r["유지사례"], "정비사유": r["정비사유"],
                    "안내": "이 해석을 근거로 인용하지 마세요 — 국세청 세법해석정비로 효력이 정리됐습니다. "
                            "유지사례를 확인하세요."}
        if hit["유지"]:
            r = hit["유지"][0]
            return {"상태": f"정비의 유지사례 — 이 해석으로 옛 해석이 정리됨 ({r['등록일']})",
                    "정리된_옛_해석": r["삭제사례"][:10] + (["…"] if len(r["삭제사례"]) > 10 else [])}
        return None

    def search(self, keyword: str = "", tax: str = "", doc_no: str = "", status: str = "",
               page: int = 1, view_count: int = 10) -> dict:
        rows = self.rows
        if doc_no:
            hit = self.lookup(doc_no)
            rows = hit["삭제"] + [r for r in hit["유지"] if r not in hit["삭제"]]
        if tax:
            rows = [r for r in rows if tax.replace("세", "") in (r.get("세목") or "").replace("세", "")]
        if status:
            want = "정비 예정" if "예정" in status else "정비 완료"
            rows = [r for r in rows if r["구분"] == want]
        if keyword:
            terms = [t for t in re.split(r"\s+", keyword.strip()) if t]

            def hay(r):
                return " ".join([r.get("요약") or "", r.get("정비사유") or "", r.get("세목") or "",
                                 " ".join(r["유지사례"]), " ".join(r["삭제사례"])])
            rows = [r for r in rows if all(t in hay(r) for t in terms)]
        page, view_count = max(int(page or 1), 1), min(max(int(view_count or 10), 1), 50)
        start = (page - 1) * view_count
        return {"total_count": len(rows), "page": page, "items": rows[start:start + view_count]}


_INDEX = MaintenanceIndex()


def default_index() -> MaintenanceIndex:
    return _INDEX


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    idx = default_index()
    if args[:1] == ["refresh"]:
        from nts_tax_ruling_search import NtsTaxLawClient
        print(idx.refresh(NtsTaxLawClient(timeout=90)), "건")
        return 0
    if args[:1] == ["find"] and len(args) > 1:
        idx.ensure()
        print(json.dumps(idx.lookup(" ".join(args[1:])), ensure_ascii=False, indent=2))
        return 0
    print("사용법: python nts_maintenance.py refresh | find <문서번호>")
    return 2


if __name__ == "__main__":
    sys.exit(main())
