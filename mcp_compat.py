# -*- coding: utf-8 -*-
"""
mcp_compat.py — mcp 파이썬 SDK 1.x(FastMCP)와 2.x(MCPServer) 양쪽에서 같은 코드가 돌게 하는 얇은 층

mcp 2.0에서 바뀐 것 중 이 서버에 걸리는 것 (2026-11-29, mcp 2.3.0 기준 — 이주 안내:
https://py.sdk.modelcontextprotocol.io/v2/migration/):
  · mcp.server.fastmcp.FastMCP → mcp.server.mcpserver.MCPServer, 예외도 mcp.server.mcpserver.exceptions
  · host·port·streamable_http_path·stateless_http는 생성자·settings에서 빠지고 streamable_http_app()/run() 인자로 옮겨 감
  · streamable_http_app(host=…)의 기본값이 '127.0.0.1'이고, 그 값이면 DNS 리바인딩 방지가 켜져 Host 헤더가
    localhost가 아닌 요청(Tailscale Funnel 주소)을 거부한다 — 1.x 때처럼 '0.0.0.0'을 넘겨 끈다
    (Funnel이 앞단이고, 접근 통제는 auth_gate.py가 한다)
  · 동기 도구를 작업 스레드에서 돌린다(1.x는 이벤트 루프에서 돌려 느린 도구가 서버 전체를 막았다)
  · 도구 결과가 (content, structured) 튜플 대신 CallToolResult
"""
import os

try:
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
    MCP_MAJOR = 2
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError
    MCP_MAJOR = 1

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", 8000))
MCP_PATH = "/mcp"
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
APP_VERSION = "5.15.0"  # serverInfo.version (2.x는 비워 두면 빈 문자열을 보낸다 — 1.x는 SDK 버전을 보냈다)

__all__ = ["ToolError", "MCP_MAJOR", "HOST", "PORT", "MCP_PATH", "LOG_LEVEL", "APP_VERSION", "make_server", "http_app",
           "sdk_version"]


def make_server(name: str, instructions: str):
    if MCP_MAJOR >= 2:
        return _Server(name, instructions=instructions, version=APP_VERSION, log_level=LOG_LEVEL)
    return _Server(name, instructions=instructions, host=HOST, port=PORT, stateless_http=False,
                   log_level=LOG_LEVEL)


def http_app(server):
    """streamable-http ASGI 앱 (상태 유지 세션, /mcp)."""
    if MCP_MAJOR >= 2:
        # host를 '0.0.0.0'으로 넘겨 localhost 전용 Host 검사를 켜지 않는다 (위 설명)
        return server.streamable_http_app(streamable_http_path=MCP_PATH, stateless_http=False, host=HOST)
    return server.streamable_http_app()


def sdk_version() -> str:
    try:
        from importlib.metadata import version
        return version("mcp")
    except Exception:  # noqa: BLE001
        return f"{MCP_MAJOR}.x"
