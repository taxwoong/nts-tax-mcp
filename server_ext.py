# -*- coding: utf-8 -*-
"""
server_ext.py — nts-tax-mcp 확장 진입점
기존 server.py의 도구 9개(국세 NTS + 붙임 전문 + 집행기준 + 지방세 olta + 인용검증)를 그대로 물려받고,
법제처 law.go.kr Open API 도구 12개와 하급심 판결 보관소 검색 1개를 추가한다. 커넥터 하나로 통합 운영.

실행: PORT=8734 LAW_API_OC=<발급받은 기관코드> python server_ext.py
(run_server.bat이 이 파일을 실행한다. server.py는 수정하지 않는다.)
"""
import concurrent.futures
import difflib
import json
import logging
import logging.handlers
import os
import time
from pathlib import Path
from typing import Optional

import requests

from server import mcp  # 기존 FastMCP 인스턴스 + 도구 그대로 재사용
import server_more  # noqa: F401,E402 — v5.15 추가 도구(고시·훈령·납보위·감사원·운영예규·부처 해석) 등록
from law_go_kr import (LawGoKrClient, LawGoKrError, LawGoKrAuthError, LawGoKrNotFound,
                       LawGoKrUpstreamError, _today_kst, install_oc_log_mask, mask_oc)

logger = logging.getLogger("nts-tax-mcp.ext")
_law = LawGoKrClient()
# server.py가 import 시점에 logging.basicConfig를 했으므로 루트 핸들러가 있다 — 그 핸들러들에 기관코드(OC)
# 가림 필터를 단다 (트레이스백까지 가린다. law_go_kr._get도 예외 문자열을 가려서 올린다)
install_oc_log_mask()


# ── 로그 설정 ──────────────────────────────────────────────────────────────────
# 예전에는 run_server.bat이 stdout/stderr를 server.log에 이어 붙이기만 해서 파일이 끝없이 커지고
# (2026-11-23 30MB), 대부분 줄에 시각이 없었으며, nts/olta 모듈 로그는 자기 핸들러+루트 핸들러로
# 두 번씩 찍혔다. 이제 서버가 직접 logs/server.log에 쓰고 자정마다 돌려 30일치만 남긴다.
# bat의 리다이렉트(logs/console.log)는 로그 설정 전 경고·비정상 종료 트레이스백만 받는다 —
# 같은 파일을 bat이 열고 있으면 Windows에서 이름 바꾸기(회전)가 실패하므로 파일을 분리했다.
LOG_DIR = Path(os.environ.get("NTS_LOG_DIR") or Path(__file__).resolve().parent / "logs")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_BACKUP_DAYS = 30


def configure_logging(log_dir: Path = None, level: str = None) -> Path:
    """루트 로거를 '날짜별로 회전하는 UTF-8 파일 하나'로 정리한다. 로그 파일 경로를 돌려준다."""
    log_dir = Path(log_dir or LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "server.log"
    handler = logging.handlers.TimedRotatingFileHandler(
        path, when="midnight", backupCount=LOG_BACKUP_DAYS, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    root.addHandler(handler)
    root.setLevel(level or os.environ.get("LOG_LEVEL", "INFO"))
    # 국세·지방세 모듈은 단독 실행용으로 자기 StreamHandler를 달고 있다 — 서버에서는 떼고 루트로만 보낸다
    for name in ("nts_tax_ruling_search", "olta_tax_ruling_search"):
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            lg.removeHandler(h)
        lg.propagate = True
    # uvicorn 로거도 자기 핸들러 없이 루트로 (uvicorn.run(log_config=None)과 짝)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            lg.removeHandler(h)
        lg.propagate = True
    install_oc_log_mask()  # 새 핸들러에도 기관코드 가림 필터
    return path


# ── 없는 도구 이름 안내 ─────────────────────────────────────────────────────────
# 클라이언트 AI가 도구 이름을 짐작해서 부르는 일이 있다 (2026-11 로그: olta_ruling_get_full_text·
# olta_ruling_detail·olta_ruling_get, 다른 커넥터의 노무 도구 이름, 'list'). FastMCP 기본 오류는
# 'Unknown tool: X'뿐이라 다시 짐작하게 되므로, 맞는 도구를 짚어 준다.
def unknown_tool_message(name: str, known: list) -> str:
    low = (name or "").strip().lower()
    hints = []
    if low.startswith("olta_") and any(k in low for k in ("detail", "full", "text", "get", "body")):
        hints.append("지방세 문서 본문은 olta_get_detail(category, doc_id)로 봅니다 — olta에는 *_get_full_text 도구가 없습니다")
    elif low.lstrip("-/") in ("list", "tools", "list_tools", "help"):
        hints.append("도구 목록은 도구 호출이 아니라 MCP tools/list 요청으로 받습니다")
    elif low.startswith(("labor_", "moel_", "nlrc_", "comwel_", "calc_", "check_minimum", "social_insurance")):
        hints.append("이 서버는 국세·지방세·법제처 세법 도구만 있습니다 — 노동법·4대보험 도구는 다른 커넥터에 있습니다")
    prefix = low.split("_", 1)[0] + "_" if "_" in low else ""
    pool = [k for k in known if prefix and k.startswith(prefix)] or list(known)
    similar = difflib.get_close_matches(low, pool, n=3, cutoff=0.45)
    msg = f"Unknown tool: {name} — 이 서버에 없는 도구입니다."
    if hints:
        msg += " " + " / ".join(hints) + "."
    if similar:
        msg += " 비슷한 이름: " + ", ".join(similar) + "."
    msg += " 전체 도구: " + ", ".join(sorted(known))
    return msg


# ── 도구 호출 집계 ──────────────────────────────────────────────────────────────
# 호출마다 'TOOL name=… status=… ms=… chars=…' 한 줄을 남긴다 (usage_stats.py가 모아 센다). 예전 로그에는
# 'CallToolRequest'만 있어 어떤 도구가 불렸는지 알 수 없었다 (2026-11-24). 검색어·인자는 남기지 않는다 —
# 거래처명·사건 내용이 들어갈 수 있기 때문이다.
usage_logger = logging.getLogger("nts-tax-mcp.usage")


def result_status_and_size(out) -> tuple:
    """도구 결과(변환 전 dict든 변환 뒤 content 목록이든)에서 (status, 응답 글자 수). status 키가 없으면 OK."""
    try:
        if hasattr(out, "content") and not isinstance(out, (dict, list, tuple)):  # mcp 2.x CallToolResult
            content = out.content
        else:
            content = out[0] if isinstance(out, tuple) else out
        if isinstance(content, dict):
            return str(content.get("status") or "OK"), len(json.dumps(content, ensure_ascii=False, default=str))
        texts = [getattr(c, "text", "") or "" for c in (content or [])]
        size = sum(len(t) for t in texts)
        if texts and texts[0].lstrip().startswith("{"):
            j = json.loads(texts[0])
            if isinstance(j, dict):
                return str(j.get("status") or "OK"), size
        return "OK", size
    except Exception:  # noqa: BLE001 — 집계 때문에 응답이 깨지면 안 된다
        return "OK", 0


def install_unknown_tool_hint(server=None) -> None:
    """FastMCP 도구 관리자의 call_tool을 감싼다 — 없는 도구면 안내가 붙은 오류, 모든 호출은 집계 한 줄."""
    from mcp_compat import ToolError

    tm = (server or mcp)._tool_manager
    if getattr(tm.call_tool, "_with_hint", False):
        return
    original = tm.call_tool

    async def call_tool(name, arguments, context=None, convert_result=False):
        t0 = time.perf_counter()
        if tm.get_tool(name) is None:
            usage_logger.info("TOOL name=%s status=UNKNOWN_TOOL ms=0 chars=0", _safe_name(name))
            raise ToolError(unknown_tool_message(name, [t.name for t in tm.list_tools()]))
        try:
            out = await original(name, arguments, context=context, convert_result=convert_result)
        except Exception:
            usage_logger.info("TOOL name=%s status=EXCEPTION ms=%d chars=0", name, (time.perf_counter() - t0) * 1000)
            raise
        status, size = result_status_and_size(out)
        usage_logger.info("TOOL name=%s status=%s ms=%d chars=%d", name, status, (time.perf_counter() - t0) * 1000, size)
        return out

    call_tool._with_hint = True
    tm.call_tool = call_tool


def _safe_name(name) -> str:
    """없는 도구 이름은 클라이언트가 지어낸 문자열이다 — 로그 한 줄을 깨지 않게 공백·제어문자를 없애고 자른다."""
    return "".join(ch for ch in str(name or "")[:60] if ch.isprintable() and not ch.isspace()) or "-"

# status 계약 (server.py와 동일한 규칙):
#   OK          정상 — 결과 있음
#   NOT_FOUND   조회는 성공했으나 해당 자료가 원천에 없음 (부존재로 판단 가능)
#   AUTH_ERROR  law.go.kr 인증 실패 (OC 미설정·IP 미등록) — 부존재와 무관
#   UPSTREAM_ERROR  원천 접속 실패 — 부존재로 단정 금지
#   INVALID_INPUT   입력 형식 오류
_UPSTREAM_GUIDE = (
    "law.go.kr 접속에 실패했습니다. 자료가 '없다'는 뜻이 아니므로 부존재로 단정하지 말고 "
    "잠시 후 재시도하세요."
)
# 법령 조문 도구(law_article_as_of·law_article_diff)의 NOT_FOUND 안내 — 조문 부재는 신설 전·조번호 오류일 수 있다.
# 다른 도구(판례·해석례 등)의 NOT_FOUND 의미('자료 부존재로 판단 가능')는 그대로 둔다
_ARTICLE_NOT_FOUND_GUIDE = (
    "조문이 없다고 단정하지 말고 신설 전·조번호 오류 가능성을 확인 — law_history_search로 최근 개정"
    "(시행일자·공포번호)을 확인하고, 시행 예정 조문이면 as_of_date를 시행일 이후로 지정해 다시 조회")


def _safe(fn, *args, **kwargs):
    # 오류 문자열은 모두 mask_oc를 거친다 — requests 예외 문자열에 요청 URL(OC=…)이 들어 있다
    try:
        out = fn(*args, **kwargs)
    except LawGoKrAuthError as e:
        return {"status": "AUTH_ERROR", "오류": mask_oc(e),
                "_guidance": "인증 문제이므로 자료 부존재로 해석하지 말 것 — 서버 관리자 확인 필요"}
    except LawGoKrNotFound as e:
        return {"status": "NOT_FOUND", "오류": mask_oc(e),
                "_guidance": "조회는 정상 수행됐고 해당 자료가 원천에 없음 — 입력(법령명·번호·형식·기준일)을 확인"}
    except LawGoKrError as e:
        return {"status": "INVALID_INPUT", "오류": mask_oc(e)}
    except LawGoKrUpstreamError as e:
        # 통합본 조회 실패 뒤 대체 원문에도 조문이 없는 경우 등 — 원천 응답 이상이라 부존재로 단정할 수 없다
        logger.warning("law.go.kr 응답 이상: %s", mask_oc(e))
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(e), "_guidance": _UPSTREAM_GUIDE}
    except requests.exceptions.RequestException as e:
        logger.error("law.go.kr 접속 실패: %s", mask_oc(e))
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}"),
                "_guidance": _UPSTREAM_GUIDE}
    except Exception as e:  # noqa: BLE001
        logger.exception("law.go.kr 호출 실패")
        return {"status": "UPSTREAM_ERROR", "오류": mask_oc(f"{type(e).__name__}: {e}"),
                "_guidance": _UPSTREAM_GUIDE}
    # 성공 경로 — 응답 형태를 status 계약에 맞춘다
    if isinstance(out, list):
        if not out:
            return {"status": "NOT_FOUND", "결과": [],
                    "_guidance": "검색 결과 0건 (검색 자체는 정상) — 검색어를 바꿔 재시도"}
        return {"status": "OK", "결과": out}
    if isinstance(out, dict):
        if "status" not in out:
            # 일부 조회 함수는 실패를 {"오류": …}로 반환한다 — NOT_FOUND로 분류
            out["status"] = "NOT_FOUND" if "오류" in out else "OK"
        return out
    return out


def _with_article_guide(out):
    """법령 조문 도구의 NOT_FOUND에만 조문 전용 안내를 단다."""
    if isinstance(out, dict) and out.get("status") == "NOT_FOUND":
        out["_guidance"] = _ARTICLE_NOT_FOUND_GUIDE
    return out


@mcp.tool()
def court_case_search(keyword: str = "", court: str = "", date_from: str = "",
                      date_to: str = "", display: int = 10, page: int = 1, case_no: str = "",
                      ref_law: str = "") -> dict:
    """법제처(law.go.kr) 판례 검색 — 대법원·하급심 판례를 키워드나 사건번호로 찾는다.

    국세청 시스템(nts_ruling_search)의 법원판례와 별개로, 법제처가 제공하는 법원 판례 DB를 검색한다.
    세무 판례의 상고심 확정 여부 확인에도 사용. **이 DB에 하급심 판결은 일부만 선별돼 실린다** —
    여기 없다고 그 판결이 없는 것은 아니다.

    Args:
        keyword: 검색어 (예: "청산금 양도시기"). '2017나2027639'처럼 사건번호만 넣으면 사건번호로 정확히 찾는다
        court: "대법원" / "하위법원"(하급심 전부) / 개별 법원명("서울고등법원", "서울중앙지방법원" 등) / 빈값 = 전체
        date_from: 선고일 시작 YYYYMMDD (선택)
        date_to: 선고일 종료 YYYYMMDD (선택)
        display: 결과 수 (기본 10)
        page: 페이지 번호
        case_no: 사건번호로 정확히 찾기 (예: "2013가합63177"). 없으면 그 번호를 본문에 언급한 판결
            (대개 상급심 — 원심 판단이 요약돼 있음)을 '이_번호를_언급한_판결'로 함께 준다
        ref_law: 참조법령으로 찾기 (v5.13) — "법인세법 제52조"처럼 주면 그 조문을 참조조문으로 든 판례
            (키워드 검색보다 정확). 법제처 API가 참조법령 검색과 키워드를 함께 받지 않아 keyword는 쓰지 않는다
    """
    if not (keyword or "").strip() and not (case_no or "").strip() and not (ref_law or "").strip():
        return {"status": "INVALID_INPUT", "오류": "keyword·case_no·ref_law 중 하나는 주세요"}
    out = _safe(_law.search_cases, keyword, court, date_from, date_to, display, page, case_no, ref_law)
    if isinstance(out, dict) and out.get("status") == "NOT_FOUND" and out.get("사건번호_정확조회"):
        # 법제처에 없는 사건번호 — 로컬 보관소(법원 주요판결 게시판 판결문 포함)도 본다
        hits = _archive_lookup(out["사건번호_정확조회"])
        if hits:
            out["status"] = "OK"
            out["보관소_결과"] = hits
            out["_guidance"] = ("법제처 판례 DB에는 없지만 하급심 판결 보관소(각급 법원 주요판결 게시판 등)에 있습니다 — "
                                "court_case_archive_search(doc_id=…)로 전문을 읽으세요.")
    if isinstance(out, dict) and out.get("status") == "NOT_FOUND" and "_guidance" not in out:
        out["_guidance"] = ("법제처 판례 DB에는 하급심 판결이 일부만 실리므로, 0건이 그런 판결이 없다는 뜻은 아닙니다. "
                            "검색어를 바꾸거나 court·기간 조건을 풀어 보고, 세무 사건이면 nts_ruling_search도 확인하세요. "
                            "하급심 전문검색은 court_case_archive_search(로컬 보관소)로도 할 수 있습니다.")
    return out


# ── 하급심 판결 보관소 (precedent_archive.py가 모은 로컬 DB) ──────────────────────────
_ARCHIVE_SOURCES = ("법원선별", "국세청", "산재", "지방세", "법원게시판")


def _archive_lookup(case_no: str) -> list:
    """사건번호로 보관소를 본다. 보관소가 없거나 열 수 없으면 [] (본 응답을 깨지 않는다)."""
    try:
        import precedent_archive
        return precedent_archive.search(case_no=case_no, limit=5)["results"]
    except Exception as e:  # noqa: BLE001
        logger.info("보관소 사건번호 조회 건너뜀: %s", e)
        return []


@mcp.tool()
async def court_case_archive_search(query: str = "", case_no: str = "", court: str = "", source: str = "",
                                    date_from: str = "", date_to: str = "", limit: int = 10, offset: int = 0,
                                    doc_id: str = "", max_chars: int = 30000, start_char: int = 0) -> dict:
    """하급심 판결 보관소(로컬) 전문검색·전문 읽기 — 법제처 하급심 약 10만 건 + 각급 법원 '주요판결' 게시판 판결문.

    법제처·국세청 사이트를 실시간으로 부르지 않고 서버에 모아 둔 하급심 판결에서 **본문 전체를** 검색한다
    (관련도순). 출처(source): "법원선별"(법제처에 실린 법원 선별 하급심 — 민사·행정·형사), "국세청"(세금 소송),
    "산재"(근로복지공단 산재 소송), "지방세", "법원게시판"(각급 법원 홈페이지 주요판결 — 스캔본은 글자 인식).
    법원이 골라 공개한 판결만 있으므로, 여기 없다고 그 판결이 없는 것은 아니다(사건별 원문은 판결서 사본제공 신청).
    수집이 진행 중이면 응답의 '보관소'에 현재 건수가 나온다.

    쓰는 법:
        query="주식매수청구권 공정한 가액"        → 본문·사건명·요지에서 관련도순 (3글자 이상 낱말은 빠르고, 2글자는 느림)
        case_no="2025가단112742"                  → 사건번호 정확 조회
        doc_id="board:28841"                      → 그 판결 전문 (검색 결과의 id)

    Args:
        query: 검색어 (공백으로 나눈 낱말은 AND)
        case_no: 사건번호
        court: 법원명 일부 (예: "서울고등", "수원지방")
        source: 출처 하나로 좁히기 — 법원선별·국세청·산재·지방세·법원게시판
        date_from, date_to: 선고일(게시판은 선고일을 못 찾으면 게시일) YYYYMMDD
        limit, offset: 결과 수(최대 50)와 건너뛸 수
        doc_id: 전문을 읽을 문서 id — 주면 검색 대신 전문을 돌려준다
        max_chars, start_char: 전문 길이 상한과 이어 읽기 위치
    """
    # DB 조회는 스레드에서 — 동기 도구는 이벤트 루프를 막아, 느린 조회 하나가 서버 전체를 멈춘다 (2026-11-29 실제로 멈춤)
    import anyio
    return await anyio.to_thread.run_sync(lambda: _archive_tool_sync(
        query, case_no, court, source, date_from, date_to, limit, offset, doc_id, max_chars, start_char))


def _archive_tool_sync(query, case_no, court, source, date_from, date_to, limit, offset, doc_id, max_chars, start_char):
    import precedent_archive
    try:
        if doc_id:
            out = precedent_archive.get_document(doc_id, max_chars, start_char)
            out["status"] = "OK"
            return out
        if source and source not in _ARCHIVE_SOURCES:
            return {"status": "INVALID_INPUT", "오류": f"source는 {', '.join(_ARCHIVE_SOURCES)} 중 하나"}
        if not (query or "").strip() and not (case_no or "").strip():
            return {"status": "INVALID_INPUT", "오류": "query나 case_no 중 하나는 주세요 (전문은 doc_id)"}
        out = precedent_archive.search(query, case_no, court, source, date_from, date_to, limit, offset)
    except FileNotFoundError:
        return {"status": "UPSTREAM_ERROR", "오류": "판결 보관소가 아직 만들어지지 않았습니다",
                "_guidance": "보관소 미구축 — 자료가 없다는 뜻이 아님. court_case_search·nts_ruling_search로 찾으세요."}
    except KeyError:
        return {"status": "NOT_FOUND", "오류": f"보관소에 doc_id '{doc_id}' 없음 — 검색 결과의 id를 그대로 넣으세요"}
    except TimeoutError as e:
        return {"status": "UPSTREAM_ERROR", "오류": str(e),
                "_guidance": "보관소 검색 시간 초과 — 자료가 없다는 뜻이 아님. 낱말을 더하거나 court·source·기간으로 좁혀 다시 검색하세요."}
    except ValueError as e:
        return {"status": "INVALID_INPUT", "오류": str(e)}
    except Exception as e:  # noqa: BLE001 — sqlite 잠금·손상 등
        logger.warning("보관소 검색 실패: %s", e)
        return {"status": "UPSTREAM_ERROR", "오류": f"{type(e).__name__}: {e}",
                "_guidance": "보관소 조회 실패 — 자료가 없다는 뜻이 아님"}
    try:
        st = precedent_archive.stats()
        out["보관소"] = {"본문있는_판결": st["본문처리됨"], "목록": st["총건수"], "마지막_수집": st["마지막_수집"]}
    except Exception:  # noqa: BLE001
        pass
    out["status"] = "OK" if out["results"] else "NOT_FOUND"
    if not out["results"]:
        out["_guidance"] = ("보관소에 없습니다 — 법원이 골라 공개한 하급심만 있으므로 판결이 없다는 뜻은 아닙니다. "
                            "court_case_search(법제처 실시간)·nts_ruling_search(세무)도 확인하고, 원문은 판결서 사본제공 신청으로.")
    return out


@mcp.tool()
def court_case_detail(case_serial: str, max_chars: int = 8000, start_char: int = 0) -> dict:
    """법제처 판례 본문 조회 — court_case_search 결과의 '판례일련번호'로
    판시사항·판결요지·참조조문·판례내용 전문을 가져온다.

    판례내용이 max_chars보다 길면 응답의 "잘림" 안내대로 start_char를 넘겨 이어 읽는다.
    검색 결과에 '본문조회' 안내가 붙은 판례(국세청 제공분)는 이 도구로 열리지 않으니
    안내대로 nts_ruling_get_full_text를 쓴다.

    Args:
        case_serial: 판례일련번호 (court_case_search 결과)
        max_chars: 판례내용 최대 길이 (기본 8000)
        start_char: 판례내용 시작 오프셋 — 잘린 뒷부분을 이어 읽을 때
    """
    return _safe(_law.get_case, case_serial, max_chars, start_char)


@mcp.tool()
def tax_tribunal_decision_search(keyword: str = "", doc_no: str = "", serial: str = "",
                                 search_body: bool = False, date_from: str = "", date_to: str = "",
                                 display: int = 20, page: int = 1,
                                 max_chars: int = 30000, start_char: int = 0) -> dict:
    """조세심판원 결정(심판례) 검색·전문 — 국가법령정보센터(법제처) 조세심판원 재결례 약 14만 건.

    국세법령정보시스템(nts_ruling_search)에는 조세심판원 결정이 다 실려 있지 않습니다. 국세청 쪽에서
    못 찾은 심판례는 여기서 찾으세요. 국세·지방세(조심YYYY지…)와 옛 국세심판원(국심) 결정이 함께 있고,
    전문(주문·청구취지·이유(처분개요·청구주장·판단)·관련법령)을 바로 줍니다. 최근 의결 순으로 나옵니다.

    쓰는 법 (셋 중 하나):
        keyword="업무무관 가지급금"            → 사건명에서 검색 (search_body=True면 본문 전체에서)
        doc_no="조심 2020중2305"               → 그 결정의 전문 ('조심-2023-서-9465'·'국심2007서3619'도 됨)
        serial="182286"                        → 검색 결과의 '일련번호'로 전문

    Args:
        keyword: 검색어. 사건명은 쟁점 요약('…처분의 당부')이라 짧은 핵심어가 잘 걸립니다
        doc_no: 청구번호
        serial: 검색 결과의 일련번호
        search_body: True면 본문 전체 검색 (더 많이 걸리지만 덜 정확)
        date_from, date_to: 의결일자 범위 YYYYMMDD (선택)
        display: 검색 결과 수 (기본 20, 최대 100)
        page: 페이지 번호
        max_chars, start_char: 전문이 길면 응답의 '잘림' 안내대로 start_char를 넘겨 이어 읽기
    """
    if serial:
        return _safe(_law.get_tax_tribunal, serial, max_chars, start_char)
    if doc_no:
        return _safe(_law.get_tax_tribunal_by_no, doc_no, max_chars, start_char)
    if not (keyword or "").strip():
        return {"status": "INVALID_INPUT", "오류": "keyword·doc_no·serial 중 하나는 주세요"}
    return _safe(_law.search_tax_tribunal, keyword, search_body, date_from, date_to, display, page)


@mcp.tool()
def law_interpretation_search(keyword: str, display: int = 10,
                              serial: str = "") -> object:
    """법제처 법령해석례 검색/조회.

    serial 없이 호출하면 키워드 검색(안건명·회신기관·회신일자 목록),
    serial(해석례일련번호)을 주면 질의요지·회답·이유 전문을 반환한다.
    """
    if serial:
        return _safe(_law.get_interpretation, serial)
    return _safe(_law.search_interpretations, keyword, display)


@mcp.tool()
def law_history_search(law_name: str, law_id: str = "", current_only: bool = False) -> object:
    """법령 연혁 조회 — 제정부터 현재까지 모든 시행본 목록(시행일자·공포번호·MST).

    세법은 개정이 잦아 예규·판례가 인용한 '당시 조문'을 봐야 할 때가 많다.
    이 도구로 시행본 목록을 확인하고, 특정 시점 조문은 law_article_as_of를 쓴다.
    목록의 공포번호를 law_addenda_search(promul_no=…)에 넣으면 그 개정의
    부칙(시행일·적용례·경과조치) 전문을 볼 수 있다.

    Args:
        law_name: 법령명 (예: "부가가치세법")
        law_id: 법령ID로 본법만 필터 (예: 부가가치세법=001571). 생략하면 이름이 정확히 같은 법령으로 좁힌다(시행령·시행규칙 제외).
                이름이 같은 법령이 둘 이상이면 지정.
        current_only: True면 현행 법령 검색만 (법령ID·MST 확인용)
    """
    if current_only:
        return _safe(_law.search_laws, law_name)
    return _safe(_law.law_history, law_name, law_id)


@mcp.tool()
def law_article_as_of(law_name: str, article_no: str, as_of_date: str = "",
                      law_id: str = "", max_chars: int = 6000, query: str = "",
                      addenda_check: Optional[bool] = None) -> dict:
    """법령 조문 원문 — 현행(기준일 생략 시 오늘) 또는 과거·미래 특정 시점

    현행 조문 확인(as_of_date 생략 = 오늘, 한국 시간)과 예규 회신일·판결 선고일 당시의 조문
    확인(as_of_date 지정)에 모두 쓴다. 미래 날짜를 주면 그날 시행될 문안(공포된 개정 반영)이다.
    선택 규칙: 연혁 시행본 중 시행일자가 기준일 이하인 마지막 시행본(적용시행본)을 고르고, 그
    시행일 기준 통합본(법제처가 그 시행일 기준으로 만든 문안)에서 조문을 잘라 반환한다.
    - 적용시행본.시행일자는 '그 시행본'의 시행일이지 이 조문의 개별 시행일이 아니다.
      이 조문 문안이 언제부터 시행됐는지는 law_article_diff의 현행_문안_시작으로 확인.
    - 시행예정_부분: 조문 일부(항·호)가 기준일 현재 아직 시행 전이면 그 시행일·대상
      (사업장 규모 등 조건별 시행이면 '조건' 포함). 인용할 때 그 시행일을 함께 밝힌다.
    - 공포본_참고: 과거 기준일 조회에서 법제처 과거 통합본이 뒤에 공포된 개정을 소급해
      실은 흔적(기준일 뒤 날짜의 개정 주석)이 있거나, 통합본에는 없는데 기준일 당시 공포돼
      있던 조문(시행 전)이면 기준일 이전 마지막 공포본의 같은 조문을 함께 준다 — '주의'를 따를 것.
    - 원문의 〈개정 2024.12.31, 2025.12.23〉 같은 주석은 그 항의 개정 이력이다.
    개정규정의 적용례("시행 이후 양도분부터 적용" 등)는 law_addenda_search(article_no)로 본다.
    - **부칙_확인**(v5.13): 본문 문구와 다르게 적용되는 부칙(특례·경과조치)이 있으면 자동으로 붙인다 —
      예: 소득세법 제59조의2 본문은 '13세 이상'이지만 2026.4.21 개정 부칙 제2조로 2026년 과세기간분은 '9세 이상'.
      있으면 답변 전에 그 과세기간·거래일에 어느 규정이 적용되는지 반드시 확인한다.
    - **별표·별지서식**(v5.13): article_no에 "별표 6"·"별표6의2"·"별지 제1호서식"을 주면 그 별표 내용(표)과 PDF 링크,
      "별표"만 주면 목록(query로 제목·내용 낱말 거르기 — 예: query="내용연수"). 세율표·내용연수표·과태료 기준 등.

    NOT_FOUND는 조문이 없다고 단정하지 말고 신설 전·조번호 오류 가능성을 확인한다(_guidance 참고).

    Args:
        law_name: 법령명 (예: "소득세법 시행령") — 약칭 불가, 이름이 정확히 같은 법령이 없으면 INVALID_INPUT
        article_no: 조번호 — "162" 또는 가지조문 "104의3" 형식 ("제104조의3"도 됨, 항·호는 빼고).
            별표·서식은 "별표 6"·"별표"(목록)·"별지 제1호서식"
        as_of_date: 기준일 YYYYMMDD — 생략하면 오늘(현행). 예규 회신일 "20080715"처럼 과거 시점도 가능
        law_id: 법령ID 필터 — 생략하면 이름이 정확히 같은 법령으로 좁힌다(시행령·시행규칙 제외)
        max_chars: 원문 최대 길이 (기본 6000). 응답에 "잘림" 항목이 있으면
            거기 안내된 길이 이상으로 지정해 다시 호출하면 전문을 받는다.
        query: 별표 목록을 거를 낱말 (article_no="별표"일 때)
        addenda_check: 부칙 특례 확인 여부 — 생략하면 서버 설정(server_settings.py, 기본 켜짐)을 따르고, 확인이 한도
            (기본 3초) 안에 안 끝나면 그 응답에서는 생략한다(안내 표시). True면 서버 설정이 꺼져 있어도 확인하고 끝까지
            기다린다(최대 20초). False면 건너뛴다 (조문을 여러 개 빠르게 훑을 때)
    """
    import law_extras
    as_of = as_of_date or _today_kst()
    if law_extras.is_attachment_ref(article_no):
        return _with_article_guide(_safe(law_extras.law_attachments, _law, law_name, as_of, article_no, query,
                                         law_id, max(max_chars, 12000)))
    import server_settings
    explicit = addenda_check is True
    if addenda_check is None:
        addenda_check = bool(server_settings.get("addenda_check"))
        if not addenda_check:
            out = _with_article_guide(_safe(_law.law_article_as_of, law_name, as_of, article_no, law_id, max_chars))
            if isinstance(out, dict) and out.get("원문"):
                out["부칙_확인"] = {"상태": "서버 설정에서 자동 확인이 꺼져 있음 — 특례가 없다는 뜻이 아님. 과세기간·거래일 기준 "
                                          "적용 규정이 중요하면 addenda_check=true로 다시 조회하거나 law_addenda_search(article_no)"}
            return out
    if not addenda_check:
        return _with_article_guide(_safe(_law.law_article_as_of, law_name, as_of, article_no, law_id, max_chars))
    # 부칙 확인을 조문 조회와 동시에 시작한다 — 걸리는 시간이 '합'이 아니라 '둘 중 긴 쪽'이 되게 (v5.14.2)
    future = _ADDENDA_POOL.submit(law_extras.addenda_notes, _law, law_name, article_no, as_of, law_id)
    out = _with_article_guide(_safe(_law.law_article_as_of, law_name, as_of, article_no, law_id, max_chars))
    if not (isinstance(out, dict) and out.get("원문")):
        return out  # 조문이 없으면 부칙은 기다리지 않는다 (확인은 뒤에서 마저 해 저장된다)
    budget = 20.0 if explicit else float(server_settings.get("addenda_budget_sec"))
    try:
        notes = future.result(timeout=budget)
    except concurrent.futures.TimeoutError:
        logger.info("부칙 특례 확인이 %.1f초 안에 안 끝나 이번 응답에서 생략: %s %s", budget, law_name, article_no)
        out["부칙_확인"] = {"상태": (f"부칙 확인이 {budget:g}초 안에 끝나지 않아 이번 응답에서는 생략 — 특례가 없다는 뜻이 아님. "
                                    "확인은 뒤에서 마저 하므로 잠시 뒤 같은 조회를 다시 하면 바로 붙고, 기다려 받으려면 "
                                    "addenda_check=true")}
    except Exception as e:  # noqa: BLE001 — 부칙 확인 실패가 조문 응답을 깨지 않게
        logger.info("부칙 특례 확인 건너뜀: %s", mask_oc(e))
        out["부칙_확인"] = {"상태": "확인 실패 — 특례가 없다는 뜻이 아님. law_addenda_search(article_no)로 직접 확인"}
    else:
        if notes:
            out["부칙_확인"] = {"안내": law_extras.ADDENDA_GUIDE, "항목": notes}
    return out


# 부칙 확인을 조문 조회와 동시에 돌리는 작업자 — 한도를 넘긴 확인도 끝까지 돌아 법제처 응답을 캐시에 남긴다
_ADDENDA_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="addenda")


@mcp.tool()
def law_article_diff(law_name: str, article_no: str, date_from: str,
                     date_to: str = "", law_id: str = "", max_chars: int = 8000,
                     find_change: bool = True) -> dict:
    """조문 개정 diff(신구조문 대비) — 두 시점 사이에 조문이 어떻게 바뀌었는지 비교.

    date_from(A)과 date_to(B, 생략하면 오늘=현행) 각각의 시행본에서 같은 조문을
    가져와 문안을 줄 단위로 대비한다. "이 예규가 나온 뒤에 조문이 바뀌었나?",
    "지금 문구는 언제부터 시행됐나?" 같은 질문에 사용.

    변경이 있으면:
    - diff: unified diff 형식 (-줄 = A에만, +줄 = B에만. 〈개정 …〉 주석 포함)
    - 현행_문안_시작: B 문안이 처음 시행된 시행본 (A~B 사이 시행본을 이진탐색으로 특정).
      그 시행일자가 곧 이 조문 현행 문안의 시행일이다. 특정근거가 '불확실'이면 법제처 과거
      통합본이 뒤 개정을 소급해 실은 경우라 '뒤_개정_후보'(개정문_언급=True 우선)를 확인할 것
    - 개정_부칙: 그 개정 부칙의 시행일 요약 + 이 조문이 언급된 적용례·경과조치 발췌
      ("시행 후 양도분부터 적용" 등 — 언제 거래분부터 새 조문이 적용되는지)
    표 괘선·전각 기호만 다르면 변경여부 False + 서식차이 True. 비교기준.A/B.시행예정_부분은
    각 기준일 현재 아직 시행 전인 부분([시행일] 표시)이다.

    주의: A~B 사이 개정이 여러 번이면 마지막 변경만 특정된다. 응답의 안내에 따라
    date_to를 좁혀 재호출하면 그 이전 변경도 찾을 수 있다. find_change=True는
    시행본 원문을 여러 번 내려받으므로 수 초 걸릴 수 있다 (10분 캐시로 재호출은 빠름).

    Args:
        law_name: 법령명 (예: "소득세법", "법인세법 시행령")
        article_no: 조번호 — "104" 또는 가지조문 "104의3" 형식
        date_from: 비교 기준 A (YYYYMMDD, 예: 예규 회신일)
        date_to: 비교 기준 B (YYYYMMDD, 생략 시 오늘 = 현행)
        law_id: 법령ID 필터 — 생략하면 이름이 정확히 같은 법령으로 좁힌다(시행령·시행규칙 제외)
        max_chars: diff 최대 길이 (기본 8000)
        find_change: False면 변경 시점 특정·부칙 연결을 생략 (빠른 비교만)
    """
    return _with_article_guide(_safe(_law.law_article_diff, law_name, article_no, date_from,
                                     date_to, law_id, max_chars, find_change))


@mcp.tool()
def law_addenda_search(law_name: str = "", mst: str = "", law_id: str = "",
                       as_of_date: str = "", promul_no: str = "",
                       article_no: str = "", recent: int = 10,
                       max_chars: int = 8000) -> dict:
    """법령 부칙(附則) 조회 — 개정규정이 '언제 시행되고 어떤 분부터 적용되는지' 확인.

    개정 세법의 시행일, 적용례("이 법 시행 이후 양도하는 분부터 적용"), 경과조치는
    본문 조문이 아니라 부칙에 있다. 이 도구가 그 부칙을 가져온다. 세 가지 사용법:

    1) 목록: law_name만 주면 부칙 목록을 최신순으로 반환
       — 각 부칙의 공포일자·공포번호·시행일 요약. 조문별 시행일이 다르면 그 내역도 포함
    2) 특정 개정의 부칙 전문: promul_no(공포번호) 지정
       — law_history_search 결과의 공포번호를 넣으면 그 개정의 시행일·적용례·경과조치 전문
    3) 특정 조문의 적용시기: article_no 지정 (예: "96", "104의3")
       — 전체 부칙에서 그 조문이 언급된 적용례·경과조치 항만 최신순으로 발췌

    기준일을 생략하면 오늘(현행) 시행본 기준이다. 부칙은 그 시행본의 시행일 기준 통합본에서
    읽는다 — 그날까지 시행된 개정의 부칙만 들어 있다(부칙범위 참고). 기준일 현재 공포됐지만 아직
    시행 전인 개정은 '시행전_개정'(목록)·'시행전_개정_부칙_언급'(article_no)으로 따로 나온다 —
    시행일과 함께 안내할 것. law_name은 이름이 정확히 같은 현행 법령만 쓴다(약칭·일부 이름이면
    INVALID_INPUT과 검색된 법령 후보).

    Args:
        law_name: 법령명 (예: "소득세법", "법인세법 시행령", "상법") — 권장. 현행·기준일 시행본을 자동 선택
        mst: 법령일련번호 직접 지정 — 그 MST의 연혁 행 중 기준일(as_of_date, 없으면 오늘) 이하
             마지막 시행본의 통합본을 쓴다. 보통은 law_name(+as_of_date)이 더 정확하다
        law_id: 법령ID 필터 (같은 이름의 본법/시행령 혼입 방지)
        as_of_date: YYYYMMDD — 이 날짜 당시 시행본의 부칙을 조회 (생략 시 오늘 시행본 = 현행)
        promul_no: 공포번호 (예: "21221") — 그 개정 부칙의 전문 반환
        article_no: 조번호 (예: "96", "57의2") — 그 조문이 언급된 부칙 항만 발췌
        recent: 목록 모드에서 반환할 부칙 수 (기본 10, 최신순)
        max_chars: 본문 최대 길이 (기본 8000). 응답에 "잘림"이 있으면 늘려서 재조회
    """
    return _safe(_law.law_addenda, mst, law_name, law_id, as_of_date,
                 promul_no, article_no, recent, max_chars)


@mcp.tool()
def law_revision_reason(law_name: str, promul_no: str = "", year: str = "",
                        law_id: str = "", include_amendment_text: bool = False,
                        max_chars: int = 6000) -> dict:
    """법령 제정·개정이유 원문 — 국가법령정보센터 '제정·개정이유'와 같은 자료.

    "이 조문은 왜 신설됐나", "2011년 개정 취지는?" 같은 입법취지 질문에 사용한다.
    각 개정의 ◇개정이유 / ◇주요내용을 법제처 원문 그대로 반환한다(제정부터 수록).

    사용법:
    1) law_name만 주면 개정 목록(공포일자·공포번호·제개정구분)을 최신순으로 반환
    2) promul_no 또는 year를 지정하면 그 개정들의 개정이유 전문
       예: promul_no="제정,10410" / year="2011,2019,2020,2022" (한 번에 최대 10건)

    타법개정(다른 법 개정에 딸린 개정)은 개정이유가 그 다른 법의 것이므로 응답의
    '주의'와 개정문(이 법이 실제로 어떻게 고쳐졌는지)을 함께 보라.

    Args:
        law_name: 법령명 (예: "국제조세조정에 관한 법률", "소득세법 시행령")
        promul_no: 공포번호, 쉼표로 여러 개 — "제정"이라고 쓰면 제정 법령
        year: 공포연도(YYYY), 쉼표로 여러 개 — 그해 공포된 개정 전부
        law_id: 법령ID (생략 시 법령명 정확 일치로 자동 결정)
        include_amendment_text: True면 개정문(어느 조문을 어떻게 고쳤는지)도 함께
        max_chars: 개정 1건당 본문 최대 길이 (기본 6000)
    """
    return _safe(_law.law_revision_reason, law_name, law_id, promul_no, year,
                 include_amendment_text, max_chars)


@mcp.tool()
def admin_rule_search(keyword: str, serial: str = "", display: int = 10,
                      article: str = "", max_chars: int = 10000,
                      start_char: int = 0) -> object:
    """행정규칙(훈령·예규·고시) 검색/조회 — 조사사무처리규정·국세청 고시·외국환거래규정.

    **기본통칙·집행기준은 여기 없다** (법제처 행정규칙 DB에 실리지 않음 — '기본통칙'·'통칙' 검색 0건).
    기본통칙·집행기준은 nts_ruling_search(statute_types=["기본통칙", "집행기준"])로 찾는다.

    serial 없이 호출하면 키워드 검색(규칙명·종류·소관부처·발령일자 목록),
    serial(일련번호)을 주면 본문을 반환한다.
    예: "조사사무처리규정", "외국환거래규정"

    외국환거래규정(30만 자) 같은 대형 고시는 전문이 max_chars에 잘리므로
    article에 조번호를 지정해 해당 조문만 받는 것을 권장한다
    (예: 해외직접투자 신고 = article="9-5"). 응답의 "잘림" 안내를 따르면 된다.

    Args:
        keyword: 검색어 (serial 없이 호출 시)
        serial: 행정규칙 일련번호 — 지정하면 본문 조회
        display: 검색 결과 수 (기본 10)
        article: 조번호 — "9-5"(제9-5조), "23", "23의2" 형식. 해당 조문만 반환
        max_chars: 본문 최대 길이 (기본 10000)
        start_char: 본문 시작 오프셋 — 조번호를 모를 때 이어 읽기용
    """
    if serial:
        return _safe(_law.get_admin_rule, serial, max_chars, article, start_char)
    return _safe(_law.search_admin_rules, keyword, display)


@mcp.tool()
def treaty_search(keyword: str, serial: str = "", display: int = 10) -> object:
    """조약 검색/조회 — 조세조약 원문·발효일 확인용.

    serial 없이 호출하면 키워드 검색(조약명·서명일·발효일 목록),
    serial(조약일련번호)을 주면 조약 본문을 반환한다.
    예: "홍콩 소득에 대한 조세", "대한민국과 미합중국 간의 조세"
    """
    if serial:
        return _safe(_law.get_treaty, serial)
    return _safe(_law.search_treaties, keyword, display)


@mcp.tool()
def ordinance_search(keyword: str, region: str = "", serial: str = "", display: int = 20,
                     max_chars: int = 10000, start_char: int = 0) -> object:
    """자치법규(조례·규칙) 검색/조회 — 지방세 탄력세율·감면조례 확인용.

    serial 없이 호출하면 키워드 검색, region으로 지자체 필터(예: "서울", "용산구").
    serial(검색 결과의 '일련번호')을 주면 그 조례의 조문·부칙 본문을 반환한다 — 본문은 응답의
    자치법규명·지자체·시행일자로 의도한 조례가 맞는지 확인하고 인용하세요.
    본문이 max_chars보다 길면 응답의 "잘림" 안내대로 start_char를 넘겨 이어 읽는다.
    예: keyword="시세 감면", region="서울" / keyword="도시계획세"
    """
    if serial:
        return _safe(_law.get_ordinance, serial, max_chars, start_char)
    return _safe(_law.search_ordinances, keyword, region, display)


if __name__ == "__main__":
    import uvicorn

    from auth_gate import TokenGate, describe
    from server import start_enforcement_refresh

    from mcp_compat import HOST, LOG_LEVEL, MCP_PATH, PORT, http_app, sdk_version

    log_path = configure_logging()
    install_unknown_tool_hint()
    logger.info("nts-tax-mcp 확장판 기동 — 기존 9개 + 법제처 12개 + 보관소 1개 + 추가 수집원 6개 도구 (mcp %s, 로그: %s)",
                sdk_version(), log_path)
    start_enforcement_refresh()

    # mcp.run() 대신 앱을 직접 만들어 접근 토큰 게이트를 한 겹 두른다 (mcp 1.x·2.x 공통 — mcp_compat.http_app)
    app = TokenGate(http_app(mcp), mcp_path=MCP_PATH)
    logger.info("접근 제어: %s", describe(app))
    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        log_level=LOG_LEVEL.lower(),
        log_config=None,  # uvicorn이 자기 콘솔 핸들러를 달지 않게 — configure_logging의 파일 하나로 모은다
    )
