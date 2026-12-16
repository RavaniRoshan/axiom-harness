"""R3 MCP awareness: catalog discovery degrades gracefully; mcp_call routes.

Fakes only — no live MCP server. Discovery must never sink a run, and
unknown server/tool must return an error string, not raise.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serve  # noqa: E402


class _FakeClient:
    VERSION = "2025-06-18"

    def __init__(self, url, tools=None, fail=False):
        self.url = url
        self._tools = tools or []
        self._fail = fail
        self.calls = []
        self.initialized = False

    async def initialize(self):
        self.initialized = True
        return {"protocolVersion": "2025-06-18"}

    async def rpc(self, method, params=None, notify=False):
        if self._fail:
            raise RuntimeError("server down")
        return {}

    async def list_tools(self):
        if self._fail:
            raise RuntimeError("server down")
        return self._tools

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": "ok"}]}


class _Session:
    def __init__(self, servers):
        self.mcp_servers = servers
        self.logs = []

    async def log(self, text):
        self.logs.append(text)


def _patch_clients(factory):
    orig = serve.taskbridge.MCPClient
    serve.taskbridge.MCPClient = _Factory(factory, orig)
    return orig


class _Factory:
    """Callable stand-in keeping MCPClient.VERSION reachable."""

    def __init__(self, make, orig):
        self._make = make
        self.VERSION = orig.VERSION

    def __call__(self, session, url, **kw):
        return self._make(session, url, **kw)


def test_catalog_builds_and_routes():
    fake = _FakeClient(
        "http://mcp/x",
        tools=[{
            "name": "get_model",
            "description": "Fetch a model element",
            "inputSchema": {
                "properties": {"element_id": {"type": "string"}},
                "required": ["element_id"],
            },
        }],
    )
    orig = _patch_clients(lambda session, url, **kw: fake)
    try:
        session = _Session([{"name": "cad", "url": "http://mcp/x"}])
        clients, catalog = asyncio.run(serve._mcp_catalog(session))
        assert "cad" in clients
        assert "get_model" in catalog
        assert fake.initialized  # proper handshake, not raw rpc (A4)
        assert "element_id" in catalog  # schema param names surfaced (A4)
        out = asyncio.run(
            serve._mcp_call(
                session,
                clients,
                {
                    "name": "mcp_call",
                    "arguments": json.dumps(
                        {"server": "cad", "tool": "get_model",
                         "arguments": {"id": 1}}
                    ),
                },
            )
        )
        assert "ok" in out
        assert fake.calls == [("get_model", {"id": 1})]
    finally:
        serve.taskbridge.MCPClient = orig


def test_catalog_absent_server_degrades():
    orig = _patch_clients(
        lambda session, url, **kw: _FakeClient(url, fail=True)
    )
    try:
        session = _Session([{"name": "cad", "url": "http://mcp/x"}])
        clients, catalog = asyncio.run(serve._mcp_catalog(session))
        assert clients == {} and catalog == ""
        assert any("unavailable" in line for line in session.logs)
    finally:
        serve.taskbridge.MCPClient = orig


def test_mcp_call_unknown_server_errors_cleanly():
    session = _Session([])
    out = asyncio.run(
        serve._mcp_call(
            session,
            {},
            {
                "name": "mcp_call",
                "arguments": json.dumps({"server": "nope", "tool": "x"}),
            },
        )
    )
    assert out.startswith("error:")
