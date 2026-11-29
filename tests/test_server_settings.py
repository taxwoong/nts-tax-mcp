# -*- coding: utf-8 -*-
"""
test_server_settings.py — v5.14.1 오프라인 테스트: 재시작 없이 바꾸는 서버 설정(server_settings.py)과
조문 조회의 부칙 특례 자동 확인 스위치.

실행:
    python tests/test_server_settings.py
    python -m pytest tests/test_server_settings.py -q
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server_ext  # noqa: E402
import server_settings as SS  # noqa: E402

ADDENDA = {"언급된_부칙_최신순": [{"공포일자": "20260421", "공포번호": "21548", "해당항": [
    "제2조 ② 제59조의2제1항의 개정규정에도 불구하고 2026년 과세기간분: 9세 이상"]}]}


class _TempSettings:
    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.old = SS.PATH
        SS.PATH = Path(self.dir.name) / "server_settings.json"
        SS._cache.update({"mtime": None, "data": {}})
        return SS.PATH

    def __exit__(self, *exc):
        SS.PATH = self.old
        SS._cache.update({"mtime": None, "data": {}})
        self.dir.cleanup()


def test_defaults_set_and_reload_without_restart():
    with _TempSettings() as path:
        assert SS.get("addenda_check") is True and not path.exists()
        SS.set_value("addenda_check", "off")
        assert SS.get("addenda_check") is False
        time.sleep(0.02)  # mtime 갱신
        path.write_text('{"addenda_check": "on"}', encoding="utf-8")  # 손으로 고쳐도 읽는다
        os.utime(path, (time.time() + 5, time.time() + 5))
        assert SS.get("addenda_check") is True
        path.write_text("{깨진 json", encoding="utf-8")
        os.utime(path, (time.time() + 10, time.time() + 10))
        assert SS.get("addenda_check") is True  # 깨진 파일은 기본값
        for bad in (("nope", "on"), ("addenda_check", "가끔")):
            try:
                SS.set_value(*bad)
            except (KeyError, ValueError):
                pass
            else:
                raise AssertionError(bad)


def test_cli_status_and_toggle():
    with _TempSettings():
        assert SS.main(["addenda_check", "off"]) == 0 and SS.get("addenda_check") is False
        assert SS.main(["status"]) == 0
        assert SS.main(["addenda_check"]) == 2


def test_article_tool_follows_switch_and_call_override():
    old = (server_ext._law.law_article_as_of, server_ext._law.law_addenda)
    server_ext._law.law_article_as_of = lambda *a, **k: {"원문": "제59조의2 ① 13세 이상", "status": "OK"}
    calls = []
    server_ext._law.law_addenda = lambda **kw: calls.append(kw) or ADDENDA
    try:
        with _TempSettings():
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
            assert r["부칙_확인"]["항목"][0]["공포번호"] == "21548" and len(calls) == 1  # 기본: 켜짐
            SS.set_value("addenda_check", "off")
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
            assert "꺼져 있음" in r["부칙_확인"]["상태"] and len(calls) == 1  # 꺼짐: 요청 안 함, 안내만
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129", addenda_check=True)
            assert r["부칙_확인"]["항목"] and len(calls) == 2  # 호출에서 켜면 설정보다 우선
            SS.set_value("addenda_check", "on")
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129", addenda_check=False)
            assert "부칙_확인" not in r and len(calls) == 2  # 호출에서 끄면 안내도 없이 건너뜀
    finally:
        server_ext._law.law_article_as_of, server_ext._law.law_addenda = old


def test_budget_setting_parse():
    with _TempSettings():
        assert SS.get("addenda_budget_sec") == 3.0
        SS.set_value("addenda_budget_sec", "5")
        assert SS.get("addenda_budget_sec") == 5.0
        for bad in ("느리게", "100", "-1"):
            try:
                SS.set_value("addenda_budget_sec", bad)
            except ValueError:
                pass
            else:
                raise AssertionError(bad)


def test_slow_addenda_skipped_within_budget_but_explicit_waits():
    old = (server_ext._law.law_article_as_of, server_ext._law.law_addenda)
    server_ext._law.law_article_as_of = lambda *a, **k: {"원문": "제59조의2 ① 13세 이상", "status": "OK"}

    def slow_addenda(**kw):
        time.sleep(0.6)
        return ADDENDA
    server_ext._law.law_addenda = slow_addenda
    try:
        with _TempSettings():
            SS.set_value("addenda_budget_sec", "0.1")
            t0 = time.time()
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
            assert time.time() - t0 < 0.5, "한도를 넘겨 기다렸다"
            assert "0.1초 안에 끝나지 않아" in r["부칙_확인"]["상태"] and r["원문"]
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129", addenda_check=True)
            assert r["부칙_확인"]["항목"][0]["공포번호"] == "21548"  # 명시적으로 켜면 끝까지 기다린다
            SS.set_value("addenda_budget_sec", "3")
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
            assert r["부칙_확인"]["항목"]  # 한도 안이면 붙는다
    finally:
        server_ext._law.law_article_as_of, server_ext._law.law_addenda = old


def test_addenda_runs_in_parallel_with_article():
    old = (server_ext._law.law_article_as_of, server_ext._law.law_addenda)

    def slow_article(*a, **k):
        time.sleep(0.4)
        return {"원문": "제59조의2 ① 13세 이상", "status": "OK"}

    def slow_addenda(**kw):
        time.sleep(0.4)
        return ADDENDA
    server_ext._law.law_article_as_of, server_ext._law.law_addenda = slow_article, slow_addenda
    try:
        with _TempSettings():
            t0 = time.time()
            r = server_ext.law_article_as_of("소득세법", "제59조의2", "20261129")
            took = time.time() - t0
            assert r["부칙_확인"]["항목"] and took < 0.75, f"동시에 돌지 않았다 ({took:.2f}초)"
    finally:
        server_ext._law.law_article_as_of, server_ext._law.law_addenda = old


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
