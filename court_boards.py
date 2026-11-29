# -*- coding: utf-8 -*-
"""
court_boards.py — 각급 법원 '주요판결' 게시판의 판결문 수집 (하급심 보관소 2단계)

원천: 대법원 '전국법원 주요판결' 모음 게시판 (www.scourt.go.kr/portal/dcboard/…?gubun=44)
  — 각 법원 홈페이지 '우리법원 주요판결'에 올라온 글이 같은 글번호(seqnum)로 모인다 (2026-11-27 23,852건, 2005~).
  첨부(판결문 PDF·HWP)는 file.scourt.go.kr/dcboard/<파일ID> 로 받는다.

허용 근거 (2026-11-26~27 확인 — DATA_SOURCES.md):
  · 법원 저작권보호정책: 법원이 저작재산권 전부를 가진 자료는 출처를 밝히면 자유 이용 (저작권법 제24조의2),
    판결문 자체는 저작권법 제7조 보호 대상 아님
  · robots.txt: www.scourt.go.kr은 /portal/을 막지 않고, file.scourt.go.kr은 /dcboard/만 허용
    (게시판 다운로드 버튼이 쓰는 /AttachDownload 경로는 허용 목록에 없어 쓰지 않는다)
  · 요청 사이 간격 BOARD_INTERVAL(기본 1초), 연속 실패 시 쉬기·중단

판결문 PDF 중 일부(서울중앙·부산 등)는 글자 없는 스캔 이미지라 'needs_ocr'로 두고 파일을 보관한다
(ocr_pending이 Windows 기본 OCR(한국어)로 나중에 글자를 뽑는다 — pypdfium2·winrt 패키지가 있을 때만).
"""
import io
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import requests

import precedent_archive as A

logger = logging.getLogger("court_boards")

BASE = "https://www.scourt.go.kr/portal/dcboard"
FILE_BASE = "https://file.scourt.go.kr/dcboard"
BOARD_INTERVAL = float(os.environ.get("NTS_ARCHIVE_BOARD_INTERVAL", "1.0"))
def files_dir() -> Path:
    """첨부 원본 폴더 — NTS_ARCHIVE_FILES가 있으면 그곳(DB는 SSD, 큰 첨부는 하드디스크에 둘 수 있게)."""
    return Path(os.environ.get("NTS_ARCHIVE_FILES") or A.DB_PATH.parent / "files")


FILES_DIR = files_dir()
HEADERS = {"User-Agent": "nts-tax-mcp/1.0 (precedent archive; +https://github.com/taxwoong/nts-tax-mcp)"}
MIN_TEXT = 300  # 이보다 글자가 적으면 스캔 이미지로 본다

_session = requests.Session()
_session.headers.update(HEADERS)
_last = [0.0]


def _get(url: str, **kw) -> requests.Response:
    wait = BOARD_INTERVAL - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    try:
        r = _session.get(url, timeout=60, **kw)
    finally:
        _last[0] = time.time()
    r.raise_for_status()
    return r


def _html(r: requests.Response) -> str:
    return r.content.decode("euc-kr", "replace")


def _text(html: str) -> str:
    t = re.sub(r"<(script|style).*?</\1>", " ", html, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>|</p>|</div>|</tr>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    import html as _h
    t = _h.unescape(t).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def ensure_schema(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(prec)")}
    if "files" not in cols:
        con.execute("ALTER TABLE prec ADD COLUMN files TEXT")  # 첨부 목록 JSON [{id, name, path, chars, kind}]
        con.commit()


# ── 목록 ──────────────────────────────────────────────────────────────────────
_ROW = re.compile(r"<td class=\"mhid\">(\d+)</td>\s*<td class=\"tit\">\s*<a[^>]*fn_view\('(\d+)','(\d+)'\)[^>]*>(.*?)</a>"
                  r"\s*</td>\s*<td>(.*?)</td>(.*?)</tr>", re.S)


def parse_list(html: str) -> list:
    rows = []
    for no, seq, cbub, title, writer, rest in _ROW.findall(html):
        rows.append({"no": int(no), "seqnum": seq, "cbub": cbub, "title": _text(title), "court": _text(writer),
                     "has_file": "attfile" in rest})
    return rows


def _case_no_from(text: str) -> str:
    """제목·첨부 이름에서 사건번호 ('2025고단2012', '2005허5259'). 여러 개면 첫 번째."""
    m = re.search(r"(?<!\d)((?:19|20)\d{2})\s*([가-힣]{1,3})\s*(\d{1,7})(?!\d)", text or "")
    return f"{m.group(1)}{m.group(2)}{m.group(3)}" if m else ""


def list_boards(con, stop=None, max_pages=0) -> int:
    """처음엔 끝 쪽까지(쪽 번호 저장해 이어 받기), 다 받은 뒤엔 1쪽부터 새 글이 없는 쪽이 2번 나올 때까지."""
    full = A.get_state(con, "board_list_done") != "1"
    page = int(A.get_state(con, "board_list_page", "1")) if full else 1
    new_total, quiet, pages = 0, 0, 0
    breaker = A.Breaker("게시판 목록", limit=8, cool=900)
    while not (stop and stop.is_set()):
        try:
            rows = parse_list(_html(_get(f"{BASE}/DcNewsListAction.work", params={"gubun": 44, "pageIndex": page})))
            breaker.ok()
        except Exception as e:  # noqa: BLE001
            logger.warning("게시판 목록 %d쪽 실패: %s", page, e)
            if not breaker.fail():
                break
            continue
        new = 0
        for r in rows:
            cur = con.execute(
                "INSERT OR IGNORE INTO prec(id, source, serial, case_no, case_no_norm, court, case_name, status, listed_at, url)"
                " VALUES(?, '법원게시판', ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (f"board:{r['seqnum']}", r["seqnum"], _case_no_from(r["title"]),
                 A.norm_case_no(_case_no_from(r["title"])) if _case_no_from(r["title"]) else "",
                 r["court"], r["title"], A.now(),
                 f"{BASE}/DcNewsViewAction.work?seqnum={r['seqnum']}&gubun=44&cbub_code={r['cbub']}"))
            new += cur.rowcount
        con.commit()
        new_total += new
        pages += 1
        if full:
            A.set_state(con, "board_list_page", page + 1)
        if not rows:
            if full:
                A.set_state(con, "board_list_done", "1")
                logger.info("게시판 목록 처음 수집 끝 (%d쪽)", page - 1)
            break
        if not full:
            quiet = quiet + 1 if new == 0 else 0
            if quiet >= 2:
                break
        if max_pages and pages >= max_pages:
            break
        page += 1
    logger.info("게시판 목록: 새로 %d건 (%d쪽)", new_total, pages)
    return new_total


# ── 본문·첨부 ─────────────────────────────────────────────────────────────────
def parse_detail(html: str) -> dict:
    t = _text(html)
    title = re.search(r"제목\s*(.*?)\s*작성자", t, re.S)
    writer = re.search(r"작성자\s*(.*?)\s*작성일", t, re.S)
    date = re.search(r"작성일\s*(\d{4})[-.]\s*(\d{1,2})[-.]\s*(\d{1,2})", t)
    body = re.search(r"첨부파일(.*?)(?:이전글|다음글|목록\s)", t, re.S)
    files = [{"id": fid, "name": _text(name)} for fid, name in re.findall(r"download\('([^']+)','([^']+)'\)", html)]
    body_text = body.group(1) if body else ""
    for f in files:  # 본문 앞의 첨부 이름 줄 지우기
        body_text = body_text.replace(f["name"], " ")
    body_text = re.sub(r"\[\d+\]", " ", body_text).strip()
    return {"title": title.group(1).strip() if title else "", "court": writer.group(1).strip() if writer else "",
            "posted": f"{date.group(1)}{int(date.group(2)):02d}{int(date.group(3)):02d}" if date else "",
            "post_text": body_text, "files": files}


def _decided_from(text: str) -> str:
    m = re.search(r"((?:19|20)\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*선고", text or "")
    return f"{m.group(1)}{int(m.group(2)):02d}{int(m.group(3)):02d}" if m else ""


def extract_file_text(data: bytes, name: str) -> str:
    low = name.lower()
    if low.endswith(".pdf"):
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
            return "\n".join((p.extract_text() or "") for p in reader.pages).strip()
        except Exception as e:  # noqa: BLE001
            logger.warning("PDF 글자 뽑기 실패 %s: %s", name, e)
            return ""
    if low.endswith(".hwp"):
        import hwp_text
        try:
            return hwp_text.extract_text(data)
        except Exception as e:  # noqa: BLE001
            logger.warning("HWP 글자 뽑기 실패 %s: %s", name, e)
            return ""
    return ""


def fetch_details(con, stop=None, limit=0) -> dict:
    rows = con.execute(
        "SELECT id, serial, url, case_name FROM prec WHERE source='법원게시판' AND (status='pending' OR (status='error' AND tries<?))"
        " ORDER BY CAST(serial AS INTEGER) DESC", (A.MAX_TRIES,)).fetchall()
    if limit:
        rows = rows[:limit]
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    counts = {"ok": 0, "needs_ocr": 0, "no_body": 0, "error": 0}
    breaker = A.Breaker("게시판 본문", limit=8, cool=900)
    for r in rows:
        if stop and stop.is_set():
            break
        try:
            d = parse_detail(_html(_get(r["url"])))
            texts, files = [], []
            for f in d["files"]:
                ext = os.path.splitext(f["id"])[1].lower()
                if ext not in (".pdf", ".hwp"):
                    files.append({**f, "kind": "skip"})
                    continue
                data = _get(f"{FILE_BASE}/{f['id']}").content
                path = FILES_DIR / f["id"]
                path.write_bytes(data)
                text = extract_file_text(data, f["id"])
                files.append({**f, "path": f"files/{f['id']}", "chars": len(text),
                              "kind": "text" if len(text) >= MIN_TEXT else "image"})
                if len(text) >= MIN_TEXT:
                    texts.append(text)
            body = "\n\n".join(texts)
            if body:
                status = "ok"
            elif any(f.get("kind") == "image" for f in files):
                status = "needs_ocr"
            else:
                status = "no_body"
            title = d["title"] or r["case_name"]
            case_no = _case_no_from(title) or next((_case_no_from(f["name"]) for f in files if _case_no_from(f["name"])), "")
            decided = _decided_from(title) or _decided_from(d["post_text"]) or _decided_from(body[:3000]) or d["posted"]
            con.execute(
                "UPDATE prec SET case_name=?, court=COALESCE(NULLIF(?,''), court), case_no=?, case_no_norm=?, decided=?,"
                " summary=?, body=?, body_len=?, files=?, status=?, tries=tries+1, error=NULL, fetched_at=? WHERE id=?",
                (title, d["court"], case_no, A.norm_case_no(case_no) if case_no else "", decided, d["post_text"][:20000],
                 body, len(body), json.dumps(files, ensure_ascii=False), status, A.now(), r["id"]))
            con.commit()
            counts[status] += 1
            breaker.ok()
        except Exception as e:  # noqa: BLE001
            con.execute("UPDATE prec SET status='error', tries=tries+1, error=? WHERE id=?", (str(e)[:300], r["id"]))
            con.commit()
            counts["error"] += 1
            logger.warning("게시판 본문 %s 실패: %s", r["serial"], e)
            if not breaker.fail():
                break
        if sum(counts.values()) % 200 == 0:
            logger.info("게시판 본문 진행: %s / %d", counts, len(rows))
    logger.info("게시판 본문 끝: %s (대상 %d)", counts, len(rows))
    return counts


# ── 스캔 PDF 글자 인식 (Windows 기본 OCR, 한국어) ──────────────────────────────────
def ocr_available() -> bool:
    import importlib.util
    try:
        return all(importlib.util.find_spec(m) is not None for m in ("pypdfium2", "winrt.windows.media.ocr"))
    except (ImportError, ValueError):
        return False


def _ocr_pdf(path: Path) -> str:
    import asyncio
    import pypdfium2 as pdfium
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    engine = OcrEngine.try_create_from_language(Language("ko"))
    if engine is None:
        raise RuntimeError("Windows OCR 한국어 엔진 없음")

    async def page_text(png: bytes) -> str:
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(png)
        await writer.store_async()
        await writer.flush_async()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        return "\n".join(line.text for line in result.lines)

    pdf = pdfium.PdfDocument(str(path))
    out = []
    try:
        for i in range(len(pdf)):
            img = pdf[i].render(scale=2.0).to_pil()  # 약 144dpi — 판결문 활자에 충분
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            out.append(asyncio.run(page_text(buf.getvalue())))
    finally:
        pdf.close()
    return "\n\n".join(out).strip()


def ocr_pending(con, stop=None, limit=0) -> dict:
    if not ocr_available():
        logger.info("OCR 패키지(pypdfium2·winrt) 없음 — 스캔 PDF는 needs_ocr로 둡니다")
        return {}
    rows = con.execute("SELECT id, files FROM prec WHERE source='법원게시판' AND status='needs_ocr'"
                       " ORDER BY CAST(serial AS INTEGER) DESC").fetchall()
    if limit:
        rows = rows[:limit]
    counts = {"ok": 0, "failed": 0}
    for r in rows:
        if stop and stop.is_set():
            break
        files = json.loads(r["files"] or "[]")
        texts = []
        try:
            for f in files:
                if f.get("kind") == "image" and f.get("path"):
                    t = _ocr_pdf(FILES_DIR / Path(f["path"]).name)
                    f["chars"], f["kind"] = len(t), "ocr"
                    texts.append(t)
            body = "\n\n".join(x for x in texts if x)
            if not body:
                raise RuntimeError("OCR 결과 비어 있음")
            con.execute("UPDATE prec SET body=?, body_len=?, files=?, status='ok', fetched_at=? WHERE id=?",
                        (body, len(body), json.dumps(files, ensure_ascii=False), A.now(), r["id"]))
            con.commit()
            counts["ok"] += 1
        except Exception as e:  # noqa: BLE001
            con.execute("UPDATE prec SET status='ocr_failed', error=? WHERE id=?", (str(e)[:300], r["id"]))
            con.commit()
            counts["failed"] += 1
            logger.warning("OCR 실패 %s: %s", r["id"], e)
        if sum(counts.values()) % 100 == 0:
            logger.info("OCR 진행: %s / %d", counts, len(rows))
    logger.info("OCR 끝: %s (대상 %d)", counts, len(rows))
    return counts


def collect(con, stop: threading.Event = None, limit: int = 0):
    ensure_schema(con)
    list_boards(con, stop)
    fetch_details(con, stop, limit)
    ocr_pending(con, stop, limit)
