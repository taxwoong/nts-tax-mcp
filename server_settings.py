# -*- coding: utf-8 -*-
"""
server_settings.py — 재시작 없이 바꾸는 서버 설정 (v5.14.1, 2026-11-29)

설정 파일(기본 data/server_settings.json, 커밋 안 함)을 서버가 호출 때마다 '바뀌었는지(mtime)'만 보고 다시 읽는다.
파일이 없으면 기본값 — 환경변수(NTS_ADDENDA_CHECK=on/off)가 있으면 그것이 기본값이다.

    python server_settings.py status                 # 현재 값
    python server_settings.py addenda_check off      # 조문 조회의 부칙 특례 자동 확인 끄기 (바로 적용)
    python server_settings.py addenda_check on
    python server_settings.py addenda_budget_sec 5   # 부칙 확인을 기다리는 한도(초, 기본 3)

설정:
    addenda_check  law_article_as_of가 조문마다 부칙 특례·경과조치를 자동으로 확인할지 (기본 on).
                   조회 1번에 법제처 요청이 하나 더 나가 약 1초 느려진다 — 조문 조회가 하루 수백 번이라 끌 수 있게 했다.
                   꺼 두어도 호출에서 addenda_check=true를 주면 확인하고, 응답에 '꺼져 있음'을 적어 AI가 직접 확인하게 한다.
    addenda_budget_sec  켜져 있을 때 부칙 확인을 기다리는 한도(초, 기본 3). 조문 조회와 동시에 시작해, 조문이 준비된 뒤
                   이 시간 안에 안 끝나면 그 응답에서는 빼고(안내만 붙임) 확인은 뒤에서 마저 해 결과를 저장한다 — 같은
                   조회를 다시 하면 바로 붙는다. 호출에서 addenda_check=true를 주면 한도 없이(최대 20초) 기다린다.
"""
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATH = Path(os.environ.get("NTS_SETTINGS_PATH") or ROOT / "data" / "server_settings.json")

_TRUE = {"1", "on", "true", "yes", "y", "켜기", "켬"}
_FALSE = {"0", "off", "false", "no", "n", "끄기", "끔"}


def _env_bool(name: str, default: bool) -> bool:
    v = str(os.environ.get(name, "")).strip().lower()
    return True if v in _TRUE else False if v in _FALSE else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


DEFAULTS = {
    "addenda_check": _env_bool("NTS_ADDENDA_CHECK", True),
    # 부칙 확인을 기다리는 한도(초) — 조문 조회와 동시에 시작해, 조문이 준비된 뒤 이 시간 안에 안 끝나면 이번 응답에서는 뺀다
    "addenda_budget_sec": _env_float("NTS_ADDENDA_BUDGET_SEC", 3.0),
}
_lock = threading.Lock()
_cache = {"mtime": None, "data": {}}


def _load() -> dict:
    try:
        mtime = PATH.stat().st_mtime
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] != mtime:
            try:
                data = json.loads(PATH.read_text(encoding="utf-8"))
                _cache["data"] = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                _cache["data"] = {}   # 깨진 파일은 기본값으로 (서버를 멈추지 않는다)
            _cache["mtime"] = mtime
        return _cache["data"]


def get(key: str):
    data = _load()
    if key in data:
        v = data[key]
        if isinstance(DEFAULTS.get(key), bool) and not isinstance(v, bool):
            s = str(v).strip().lower()
            return True if s in _TRUE else False if s in _FALSE else DEFAULTS[key]
        if isinstance(DEFAULTS.get(key), float):
            try:
                return max(0.0, float(v))
            except (TypeError, ValueError):
                return DEFAULTS[key]
        return v
    return DEFAULTS.get(key)


def set_value(key: str, value) -> dict:
    if key not in DEFAULTS:
        raise KeyError(f"모르는 설정: {key} (있는 설정: {', '.join(DEFAULTS)})")
    if isinstance(DEFAULTS[key], bool):
        s = str(value).strip().lower()
        if s not in _TRUE | _FALSE:
            raise ValueError(f"{key}는 on/off로 주세요")
        value = s in _TRUE
    elif isinstance(DEFAULTS[key], float):
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key}는 숫자(초)로 주세요") from None
        if not 0 <= value <= 60:
            raise ValueError(f"{key}는 0~60초")
    data = dict(_load())
    data[key] = value
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, PATH)
    return data


def status() -> dict:
    return {k: get(k) for k in DEFAULTS} | {"_파일": str(PATH), "_파일_있음": PATH.exists()}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    if len(args) != 2:
        print("사용법: python server_settings.py [status | <설정> on|off]")
        return 2
    try:
        set_value(args[0], args[1])
    except (KeyError, ValueError) as e:
        print(f"오류: {e}")
        return 2
    print(json.dumps(status(), ensure_ascii=False, indent=2))
    print("바로 적용됩니다 (서버 재시작 필요 없음).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
