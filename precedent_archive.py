# -*- coding: utf-8 -*-
"""
precedent_archive.py — 하급심 판결 로컬 보관소 (SQLite + FTS5 전문검색)

모으는 곳 (모두 공개·허용 경로, 2026-11-26 조사 — DATA_SOURCES.md 참고):
  1단계  법제처 판례 API의 하급심(org=400202) — 출처별로 본문을 받는 길이 다르다
           · 대법원(법원 선별분)·근로복지공단 산재·지방세 → lawService XML의 <판례내용>
           · 국세법령정보시스템 → 법제처가 본문을 주지 않아 국세청 붙임(HWP) 전문(nts_ruling_get_full_text와 같은 길)
  2단계  각급 법원 홈페이지 '주요판결' 게시판의 판결문 PDF (court_boards.py)

수집은 서버와 별도 프로세스로 돈다(작업 스케줄러가 시간마다 깨우고, 이미 돌고 있으면 바로 끝난다).
중간에 끊겨도 상태(pending/ok/no_body/error)를 DB에 남기므로 다음 실행이 이어서 받는다.

사용법:
    python precedent_archive.py run                 # 모든 단계 (목록 → 법제처 본문 → 국세청 본문 → 법원 게시판)
    python precedent_archive.py run --phase law --limit 100
    python precedent_archive.py stats
    python precedent_archive.py search "주식매수청구권" [--court 서울고등법원]
"""
import argparse
import datetime as dt
import json
import logging
import logging.handlers
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("NTS_ARCHIVE_PATH") or ROOT / "data" / "archive" / "precedents.sqlite")
LAW_INTERVAL = float(os.environ.get("NTS_ARCHIVE_LAW_INTERVAL", "0.4"))  # 법제처 요청 사이 최소 간격(초)
MAX_TRIES = 3
LIST_PAGE = 100  # 법제처 목록 한 쪽 건수 (최대 100)

# 법제처 데이터출처명 → 보관소 출처 이름
LAW_SOURCES = {
    "대법원": "법원선별",
    "근로복지공단산재판례": "산재",
    "지방세법령정보시스템": "지방세",
    "국세법령정보시스템": "국세청",
}

logger = logging.getLogger("precedent_archive")

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS prec (
    id          TEXT PRIMARY KEY,      -- 'law:<판례일련번호>' / 'board:<host>:<게시물>:<첨부순번>'
    source      TEXT NOT NULL,         -- 법원선별 / 산재 / 지방세 / 국세청 / 법원게시판
    serial      TEXT,
    case_no     TEXT,                  -- 원천 표기 그대로
    case_no_norm TEXT,                 -- 공백·하이픈·법원명 뺀 번호 ('2016나2029584')
    court       TEXT,
    decided     TEXT,                  -- YYYYMMDD
    case_name   TEXT,
    case_type   TEXT,
    judgment_type TEXT,
    summary     TEXT,                  -- 판시사항·판결요지·요지
    body        TEXT,
    body_len    INTEGER DEFAULT 0,
    url         TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending / ok / no_body / error
    tries       INTEGER DEFAULT 0,
    error       TEXT,
    listed_at   TEXT,
    fetched_at  TEXT
);
CREATE INDEX IF NOT EXISTS prec_status ON prec(source, status);
CREATE INDEX IF NOT EXISTS prec_caseno ON prec(case_no_norm);
CREATE INDEX IF NOT EXISTS prec_decided ON prec(decided);
CREATE VIRTUAL TABLE IF NOT EXISTS prec_fts USING fts5(
    case_name, summary, body, content='prec', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS prec_ai AFTER INSERT ON prec BEGIN
    INSERT INTO prec_fts(rowid, case_name, summary, body) VALUES (new.rowid, new.case_name, new.summary, new.body);
END;
CREATE TRIGGER IF NOT EXISTS prec_ad AFTER DELETE ON prec BEGIN
    INSERT INTO prec_fts(prec_fts, rowid, case_name, summary, body) VALUES ('delete', old.rowid, old.case_name, old.summary, old.body);
END;
CREATE TRIGGER IF NOT EXISTS prec_au AFTER UPDATE OF case_name, summary, body ON prec BEGIN
    INSERT INTO prec_fts(prec_fts, rowid, case_name, summary, body) VALUES ('delete', old.rowid, old.case_name, old.summary, old.body);
    INSERT INTO prec_fts(rowid, case_name, summary, body) VALUES (new.rowid, new.case_name, new.summary, new.body);
END;
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def connect(path: Path = None, readonly: bool = False) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    if readonly:
        if not path.exists():
            raise FileNotFoundError(f"판결 보관소가 아직 없습니다: {path}")
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=60, check_same_thread=False)
        con.executescript(SCHEMA)
    con.row_factory = sqlite3.Row
    return con


def get_state(con, key, default=None):
    r = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_state(con, key, value):
    con.execute("INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
    con.commit()


def norm_case_no(case_no) -> str:
    from law_go_kr import normalize_case_no
    return normalize_case_no(case_no) or re.sub(r"[\s\-]", "", str(case_no or ""))


def _clean(text) -> str:
    text = re.sub(r"<br\s*/?>", "\n", str(text or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _ymd(s) -> str:
    d = re.sub(r"\D", "", str(s or ""))
    return d[:8] if len(d) >= 8 and not d.startswith("0000") else ""


# ── 실패가 이어질 때 멈추기 ──────────────────────────────────────────────────────
class Breaker:
    """연속 실패가 limit번이면 cool 초 쉬고, 그런 일이 rounds번 반복되면 그 단계를 접는다 (원천 장애·차단 대비)."""

    def __init__(self, name, limit=15, cool=600, rounds=3):
        self.name, self.limit, self.cool, self.rounds = name, limit, cool, rounds
        self.fails = 0
        self.tripped = 0

    def ok(self):
        self.fails = 0

    def fail(self) -> bool:
        """실패 1회 기록. 단계를 접어야 하면 False."""
        self.fails += 1
        if self.fails < self.limit:
            return True
        self.tripped += 1
        if self.tripped >= self.rounds:
            logger.error("%s: 연속 실패 %d회가 %d번 반복 — 이번 실행에서는 이 단계를 멈춥니다", self.name, self.limit, self.rounds)
            return False
        logger.warning("%s: 연속 실패 %d회 — %d초 쉰 뒤 다시 시도", self.name, self.limit, self.cool)
        time.sleep(self.cool)
        self.fails = 0
        return True


# ── 1단계-가: 법제처 목록 ────────────────────────────────────────────────────────
def _court_from_case_no(case_no) -> str:
    """국세청 표기 '대구지방법원-2025-가단-1882'의 법원명 (법제처 목록에서 법원명이 빈칸으로 온다)."""
    m = re.match(r"^([가-힣]+(?:법원|지원))-\d{4}-", str(case_no or ""))
    return m.group(1) if m else ""


def _law_row(it: dict, src_name: str) -> dict:
    return {
        "id": f"law:{it.get('판례일련번호', '')}",
        "source": LAW_SOURCES.get(src_name, src_name),
        "serial": it.get("판례일련번호", ""),
        "case_no": it.get("사건번호", ""),
        "court": it.get("법원명", "") or _court_from_case_no(it.get("사건번호", "")),
        "decided": _ymd(it.get("선고일자")),
        "case_name": it.get("사건명", ""),
        "case_type": it.get("사건종류명", ""),
        "judgment_type": it.get("판결유형", ""),
    }


def _upsert_listed(con, rows) -> int:
    new = 0
    for r in rows:
        if not r["serial"]:
            continue
        cur = con.execute(
            "INSERT OR IGNORE INTO prec(id, source, serial, case_no, case_no_norm, court, decided, case_name, case_type,"
            " judgment_type, status, listed_at) VALUES(?,?,?,?,?,?,?,?,?,?, 'pending', ?)",
            (r["id"], r["source"], r["serial"], r["case_no"], norm_case_no(r["case_no"]), r["court"], r["decided"],
             r["case_name"], r["case_type"], r["judgment_type"], now()))
        new += cur.rowcount
    con.commit()
    return new


def list_law(con, stop: threading.Event = None, max_pages: int = 0) -> dict:
    """하급심 목록을 출처별로 100건씩 쪽 넘겨 모은다. 처음엔 끝까지(쪽 번호를 저장해 이어 받기),
    다 받은 뒤에는 최신순으로 새 건이 없는 쪽이 나올 때까지만 (등록 지연분까지 잡으려고 2쪽 더 본다)."""
    import law_go_kr as L
    out = {}
    for src_name in LAW_SOURCES:
        done_key, page_key = f"list_done:{src_name}", f"list_page:{src_name}"
        full = get_state(con, done_key) != "1"
        page = int(get_state(con, page_key, "1")) if full else 1
        new_total, quiet_pages, pages = 0, 0, 0
        breaker = Breaker(f"목록 {src_name}")
        while not (stop and stop.is_set()):
            params = dict(target="prec", org="400202", datSrcNm=src_name, display=LIST_PAGE, page=page)
            if not full:
                params["sort"] = "ddes"
            try:
                xml = L._get("lawSearch.do", **params)
                breaker.ok()
            except Exception as e:  # noqa: BLE001
                logger.warning("목록 %s %d쪽 실패: %s", src_name, page, L.mask_oc(e))
                if not breaker.fail():
                    break
                continue
            items = L._parse_items(xml, "prec")
            total = re.search(r"<totalCnt>(\d+)</totalCnt>", xml)
            new = _upsert_listed(con, [_law_row(it, src_name) for it in items])
            new_total += new
            pages += 1
            if full:
                set_state(con, page_key, page + 1)
            if not items or (total and page * LIST_PAGE >= int(total.group(1))):
                if full:
                    set_state(con, done_key, "1")
                    logger.info("목록 %s 처음 수집 끝 (총 %s건)", src_name, total.group(1) if total else "?")
                break
            if not full:
                quiet_pages = quiet_pages + 1 if new == 0 else 0
                if quiet_pages >= 3:
                    break
            if max_pages and pages >= max_pages:
                break
            page += 1
            time.sleep(LAW_INTERVAL)
        out[src_name] = new_total
        logger.info("목록 %s: 새로 %d건 (%d쪽)", src_name, new_total, pages)
    return out


# ── 1단계-나: 법제처 본문 ────────────────────────────────────────────────────────
def _parse_law_detail(xml: str) -> dict:
    def tag(name):
        m = re.search(rf"<{name}>(.*?)</{name}>", xml, re.S)
        if not m:
            return ""
        return _clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=re.S))
    import html as _html
    d = {k: _html.unescape(tag(k)) for k in
         ("사건명", "사건번호", "선고일자", "법원명", "사건종류명", "판결유형", "판시사항", "판결요지", "참조조문", "참조판례", "판례내용")}
    return d


def fetch_law_bodies(con, stop: threading.Event = None, limit: int = 0) -> dict:
    import law_go_kr as L
    sources = [v for k, v in LAW_SOURCES.items() if k != "국세법령정보시스템"]
    q = ("SELECT id, serial, case_no FROM prec WHERE source IN (%s) AND (status='pending' OR (status='error' AND tries<?))"
         " ORDER BY decided DESC" % ",".join("?" * len(sources)))
    rows = con.execute(q, (*sources, MAX_TRIES)).fetchall()
    if limit:
        rows = rows[:limit]
    counts = {"ok": 0, "no_body": 0, "error": 0}
    breaker = Breaker("법제처 본문")
    for r in rows:
        if stop and stop.is_set():
            break
        try:
            xml = L._get("lawService.do", target="prec", ID=r["serial"])
            d = _parse_law_detail(xml)
            body = d.get("판례내용", "")
            summary = "\n\n".join(f"[{k}] {d[k]}" for k in ("판시사항", "판결요지", "참조조문", "참조판례") if d.get(k))
            status = "ok" if body else "no_body"
            con.execute(
                "UPDATE prec SET case_name=COALESCE(NULLIF(?,''), case_name), case_no=COALESCE(NULLIF(?,''), case_no),"
                " case_no_norm=COALESCE(NULLIF(?,''), case_no_norm), court=COALESCE(NULLIF(court,''), ?),"
                " decided=COALESCE(NULLIF(decided,''), ?), summary=?, body=?, body_len=?, status=?, tries=tries+1,"
                " error=NULL, fetched_at=?, url=? WHERE id=?",
                (d.get("사건명"), d.get("사건번호"), norm_case_no(d.get("사건번호")) if d.get("사건번호") else "",
                 d.get("법원명"), _ymd(d.get("선고일자")), summary, body, len(body), status, now(),
                 f"https://www.law.go.kr/precInfoP.do?precSeq={r['serial']}", r["id"]))
            con.commit()
            counts[status] += 1
            breaker.ok()
        except Exception as e:  # noqa: BLE001
            con.execute("UPDATE prec SET status='error', tries=tries+1, error=? WHERE id=?", (L.mask_oc(e)[:300], r["id"]))
            con.commit()
            counts["error"] += 1
            logger.warning("법제처 본문 %s 실패: %s", r["serial"], L.mask_oc(e))
            if not breaker.fail():
                break
        done = sum(counts.values())
        if done % 500 == 0:
            logger.info("법제처 본문 진행: %s / %d", counts, len(rows))
        time.sleep(LAW_INTERVAL)
    logger.info("법제처 본문 끝: %s (대상 %d)", counts, len(rows))
    return counts


# ── 1단계-다: 국세청 본문 (붙임 HWP 전문) ────────────────────────────────────────
def fetch_nts_bodies(con, stop: threading.Event = None, limit: int = 0) -> dict:
    from nts_tax_ruling_search import NtsTaxLawClient
    client = NtsTaxLawClient()
    rows = con.execute(
        "SELECT id, case_no FROM prec WHERE source='국세청' AND (status='pending' OR (status='error' AND tries<?))"
        " ORDER BY decided DESC", (MAX_TRIES,)).fetchall()
    if limit:
        rows = rows[:limit]
    counts = {"ok": 0, "no_body": 0, "error": 0}
    breaker = Breaker("국세청 본문")
    for r in rows:
        if stop and stop.is_set():
            break
        try:
            res = client.get_full_text(r["case_no"], 500000, 0)
            st = res.get("status")
            body = res.get("전문") or ""
            if st == "OK" and body:
                status = "ok"
            elif st == "NOT_FOUND":
                status = "no_body"
            else:
                raise RuntimeError(f"{st}: {res.get('오류') or res.get('message') or ''}"[:300])
            summary = res.get("요지") or ""
            con.execute(
                "UPDATE prec SET case_name=COALESCE(NULLIF(?,''), case_name), summary=?, body=?, body_len=?, status=?,"
                " tries=tries+1, error=NULL, fetched_at=?, url=? WHERE id=?",
                (res.get("제목") or "", summary, body, len(body), status, now(),
                 "https://taxlaw.nts.go.kr", r["id"]))
            con.commit()
            counts[status] += 1
            breaker.ok()
        except Exception as e:  # noqa: BLE001
            con.execute("UPDATE prec SET status='error', tries=tries+1, error=? WHERE id=?", (str(e)[:300], r["id"]))
            con.commit()
            counts["error"] += 1
            logger.warning("국세청 본문 %s 실패: %s", r["case_no"], e)
            if not breaker.fail():
                break
        done = sum(counts.values())
        if done % 200 == 0:
            logger.info("국세청 본문 진행: %s / %d", counts, len(rows))
    logger.info("국세청 본문 끝: %s (대상 %d)", counts, len(rows))
    return counts


# ── 검색 ──────────────────────────────────────────────────────────────────────
_FTS_SPECIAL = re.compile(r'["*^():]')


def _fts_query(q: str):
    """검색어를 FTS5 질의로. trigram이라 3글자 미만 낱말은 FTS로 못 찾는다 → (질의, LIKE로 볼 짧은 낱말)."""
    terms = [t for t in re.split(r"\s+", _FTS_SPECIAL.sub(" ", q or "").strip()) if t]
    long_terms = [t for t in terms if len(t) >= 3]
    short_terms = [t for t in terms if len(t) < 3]
    fts = " AND ".join(f'"{t}"' for t in long_terms)
    return fts, short_terms


SEARCH_DEADLINE = float(os.environ.get("NTS_ARCHIVE_SEARCH_DEADLINE", "15"))  # 초 — 넘으면 끊는다
COUNT_CAP = 1000  # 총건수는 여기까지만 센다 (흔한 낱말이면 '1000건 이상')
PROGRESS_OPS = 5000  # 기한 확인 주기(SQLite VM 명령 수)


def _with_deadline(con, seconds: float):
    """seconds가 지나면 진행 중인 쿼리를 끊는다(sqlite3.OperationalError: interrupted)."""
    end = time.time() + seconds
    con.set_progress_handler(lambda: 1 if time.time() > end else 0, PROGRESS_OPS)


def search(query: str = "", case_no: str = "", court: str = "", source: str = "", date_from: str = "",
           date_to: str = "", limit: int = 10, offset: int = 0, con=None, deadline: float = None) -> dict:
    """보관소 검색. case_no면 사건번호 정확 조회, 아니면 전문검색(관련도순). 결과는 목록과 본문 일부(snippet).
    deadline(초, 기본 SEARCH_DEADLINE)이 지나면 TimeoutError."""
    con = con or connect(readonly=True)
    _with_deadline(con, deadline or SEARCH_DEADLINE)
    try:
        return _search(con, query, case_no, court, source, date_from, date_to, limit, offset)
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e):
            raise TimeoutError(f"보관소 검색이 {deadline or SEARCH_DEADLINE:.0f}초를 넘어 중단됨") from None
        raise
    finally:
        con.set_progress_handler(None, 0)


def _search(con, query, case_no, court, source, date_from, date_to, limit, offset) -> dict:
    where, args = [], []
    if court:
        where.append("p.court LIKE ?")
        args.append(f"%{court}%")
    if source:
        where.append("p.source = ?")
        args.append(source)
    if date_from:
        where.append("p.decided >= ?")
        args.append(re.sub(r"\D", "", date_from))
    if date_to:
        where.append("p.decided <= ?")
        args.append(re.sub(r"\D", "", date_to))
    limit = max(1, min(int(limit or 10), 50))
    cols = ("p.id, p.source, p.case_no, p.court, p.decided, p.case_name, p.body_len, p.status, p.url")
    if case_no:
        where.append("p.case_no_norm = ?")
        args.append(norm_case_no(case_no))
        sql = f"SELECT {cols}, substr(p.body, 1, 300) AS snippet FROM prec p WHERE {' AND '.join(where)} LIMIT ?"
        rows = con.execute(sql, (*args, limit)).fetchall()
        total = len(rows)
    else:
        fts, short_terms = _fts_query(query)
        if not fts and not short_terms:
            raise ValueError("검색어(query)나 사건번호(case_no)를 주세요")
        for t in short_terms:  # 두 글자 낱말 — 본문 LIKE (느리지만 정확)
            where.append("(p.case_name LIKE ? OR p.summary LIKE ? OR p.body LIKE ?)")
            args += [f"%{t}%"] * 3
        if fts:
            base = ("FROM prec_fts f JOIN prec p ON p.rowid = f.rowid WHERE prec_fts MATCH ?"
                    + (" AND " + " AND ".join(where) if where else ""))
            if where:  # 거르는 조건이 있으면 본표와 이어 센다 — 상한까지만
                total = con.execute(f"SELECT count(*) FROM (SELECT 1 {base} LIMIT {COUNT_CAP})", (fts, *args)).fetchone()[0]
            else:      # 색인만으로 센다
                total = con.execute(f"SELECT count(*) FROM (SELECT rowid FROM prec_fts WHERE prec_fts MATCH ? LIMIT {COUNT_CAP})",
                                    (fts,)).fetchone()[0]
            sql = (f"SELECT {cols}, snippet(prec_fts, 2, '[', ']', '…', 40) AS snippet {base}"
                   " ORDER BY bm25(prec_fts, 5.0, 2.0, 1.0) LIMIT ? OFFSET ?")
            rows = con.execute(sql, (fts, *args, limit, offset)).fetchall()
        else:
            base = "FROM prec p WHERE " + " AND ".join(where)
            total = con.execute(f"SELECT count(*) FROM (SELECT 1 {base} LIMIT {COUNT_CAP})", args).fetchone()[0]
            sql = f"SELECT {cols}, substr(p.body, 1, 200) AS snippet {base} ORDER BY p.decided DESC LIMIT ? OFFSET ?"
            rows = con.execute(sql, (*args, limit, offset)).fetchall()
    out = {"total": total, "results": [dict(r) for r in rows]}
    if total >= COUNT_CAP:
        out["total_note"] = f"{COUNT_CAP}건 이상 — 검색어를 더하거나 court·source·기간으로 좁히세요"
    return out


def get_document(doc_id: str, max_chars: int = 30000, start_char: int = 0, con=None) -> dict:
    con = con or connect(readonly=True)
    r = con.execute("SELECT * FROM prec WHERE id = ?", (doc_id,)).fetchone()
    if not r:
        raise KeyError(doc_id)
    d = dict(r)
    body = d.pop("body") or ""
    for k in ("rowid", "tries", "error", "listed_at", "case_no_norm"):
        d.pop(k, None)
    end = min(start_char + max_chars, len(body))
    d["body"] = body[start_char:end]
    d["body_len"] = len(body)
    if end < len(body) or start_char:
        d["잘림"] = f"본문 {len(body)}자 중 {start_char}~{end}자 — 이어 읽으려면 start_char={end}"
    return d


def full_stats(con=None) -> dict:
    """출처·상태별 건수 — 인덱스(prec_status)만 읽는다. 예전에는 sum(body_len)·max(fetched_at) 때문에 4.7GB 표를
    통째로 훑어 하드디스크에서 몇 분씩 걸렸고, 검색 도구가 이걸 매번 불러 서버가 멈췄다 (2026-11-29)."""
    con = con or connect(readonly=True)
    by, total, done = {}, 0, 0
    for r in con.execute("SELECT source, status, count(*) n FROM prec INDEXED BY prec_status GROUP BY source, status"):
        by.setdefault(r["source"], {})[r["status"]] = r["n"]
        total += r["n"]
        done += r["n"] if r["status"] in ("ok", "no_body") else 0
    return {"총건수": total, "본문처리됨": done, "출처별": by, "마지막_수집": get_state(con, "last_run_end"),
            "파일": str(DB_PATH), "파일크기_MB": round(DB_PATH.stat().st_size / 1e6, 1) if DB_PATH.exists() else 0}


def stats(con=None) -> dict:
    """수집기가 실행 끝에 저장해 둔 요약(즉시). 없으면 인덱스로 센다."""
    con = con or connect(readonly=True)
    saved = get_state(con, "stats_json")
    if saved:
        try:
            return json.loads(saved)
        except ValueError:
            pass
    return full_stats(con)


# ── 실행 ──────────────────────────────────────────────────────────────────────
def _setup_logging():
    """서버 로그(logs/server.log)와 따로 logs/archive.log에 쓴다 — 서버가 연 파일을 다른 프로세스가 잡고 있으면
    Windows에서 서버 로그 회전이 실패하므로 같은 파일을 절대 열지 않는다. 형식·OC 가림은 서버와 같다."""
    log_dir = ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    h = logging.handlers.TimedRotatingFileHandler(log_dir / "archive.log", when="midnight", backupCount=30, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)
    for name in ("nts_tax_ruling_search", "olta_tax_ruling_search"):  # 자기 콘솔 핸들러 떼기 (pythonw엔 콘솔이 없다)
        lg = logging.getLogger(name)
        for hh in list(lg.handlers):
            lg.removeHandler(hh)
        lg.propagate = True
    from law_go_kr import install_oc_log_mask
    install_oc_log_mask()


def _single_instance(name: str = "collect"):
    """같은 이름의 수집 프로세스가 돌고 있으면 None. 잠금은 프로세스가 죽으면 OS가 풀어 준다.
    1단계(list·law·nts)와 2단계(courts)는 이름이 달라 동시에 돈다 — SQLite WAL이라 쓰기는 차례로 처리된다."""
    lock_path = DB_PATH.parent / f"{name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _load_local_env():
    """작업 스케줄러로 실행될 때는 run_server.bat을 거치지 않으므로 local_env.bat의 set 줄을 읽어 온다."""
    p = ROOT / "local_env.bat"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = re.match(r"\s*set\s+([A-Z_][A-Z0-9_]*)=(.*)$", line, re.I)
        if m and not os.environ.get(m.group(1)):
            os.environ[m.group(1)] = m.group(2).strip()


def _apply_env_paths():
    """local_env.bat에서 읽은 NTS_ARCHIVE_PATH를 반영한다 (모듈을 읽을 때는 아직 환경변수가 없을 수 있다)."""
    global DB_PATH
    if os.environ.get("NTS_ARCHIVE_PATH"):
        DB_PATH = Path(os.environ["NTS_ARCHIVE_PATH"])
    try:
        import court_boards
        court_boards.FILES_DIR = court_boards.files_dir()
    except ImportError:
        pass


def run(phases, limit=0):
    lock = _single_instance("collect" if phases != {"courts"} else "courts")
    if lock is None:
        logger.info("다른 수집이 돌고 있어 이번 실행은 건너뜁니다")
        return
    con = connect()
    logger.info("수집 시작: %s (limit=%s)", phases, limit or "-")
    try:
        if "list" in phases:
            list_law(con)
        threads = []
        stop = threading.Event()

        def guarded(name, fn):
            def _run():
                try:
                    fn()
                except Exception:  # noqa: BLE001 — pythonw엔 콘솔이 없어 스레드 예외가 사라지므로 로그로
                    logger.exception("%s 단계 예외", name)
            return threading.Thread(target=_run, name=name)

        def _courts():
            import court_boards
            court_boards.collect(connect(), stop, limit)

        # 법제처·국세청·법원 홈페이지는 서로 다른 사이트라 동시에 받는다 (각자 간격 유지). 연결은 스레드마다 따로.
        if "law" in phases:
            threads.append(guarded("law", lambda: fetch_law_bodies(connect(), stop, limit)))
        if "nts" in phases:
            threads.append(guarded("nts", lambda: fetch_nts_bodies(connect(), stop, limit)))
        if "courts" in phases:
            threads.append(guarded("courts", _courts))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        set_state(con, "last_run_end", now())
        st = full_stats(con)
        set_state(con, "stats_json", json.dumps(st, ensure_ascii=False))
        logger.info("수집 끝: %s", json.dumps(st, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        logger.exception("수집 중 예외")
    finally:
        lock.close()


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="하급심 판결 로컬 보관소")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--phase", default="all", help="list,law,nts,courts 중 쉼표로 (기본 all)")
    r.add_argument("--limit", type=int, default=0)
    sub.add_parser("stats")
    s = sub.add_parser("search")
    s.add_argument("query", nargs="?", default="")
    s.add_argument("--case-no", default="")
    s.add_argument("--court", default="")
    s.add_argument("--limit", type=int, default=10)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    _load_local_env()
    _apply_env_paths()
    if a.cmd == "run":
        _setup_logging()
        phases = {"list", "law", "nts", "courts"} if a.phase == "all" else set(a.phase.split(","))
        run(phases, a.limit)
    elif a.cmd == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(search(a.query, a.case_no, a.court, limit=a.limit), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
