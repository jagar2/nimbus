"""H-3: the MCP Python SDK v2 and its silent changes, each pinned (2026-12-01)."""

from __future__ import annotations

import asyncio
import inspect
import secrets

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver import Context
from starlette.testclient import TestClient

from nimbus import __version__
from nimbus.agent.control import SimulatorCoordinator
from nimbus.agent.mcp import SERVER_NAME, Credential, create_server

from .test_agent_mcp import parameters, rpc, tool


def _credentials():
    return (
        Credential(name="scientist", token=secrets.token_urlsafe(32),
                   permissions=["read", "acquire", "workflow"]),
        Credential(name="observer", token=secrets.token_urlsafe(32), permissions=["read"]),
    )


@pytest.fixture
def server(tmp_path):
    credentials = _credentials()
    with SimulatorCoordinator(tmp_path / "s", tuple(c.principal() for c in credentials)) as control:
        yield create_server(control, credentials), credentials


def test_the_sdk_is_v2():
    from importlib.metadata import version

    assert int(version("mcp").split(".")[0]) == 2


def test_the_handshake_names_the_server_and_its_version(server):
    """v2 changed the default name and leaves the version empty unless set;
    decision records name the coordinator, so both are set."""
    mcp_server, credentials = server
    with TestClient(mcp_server.streamable_http_app(), base_url="http://127.0.0.1:8765") as client:
        reply = rpc(client, credentials[0].token, "initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"}})
    assert reply.status_code == 200, reply.text
    info = reply.json()["result"]["serverInfo"]
    assert info["name"] == SERVER_NAME == "Nimbus simulator"
    assert info["version"] == __version__ != ""


def test_every_tool_is_async_and_never_takes_the_request_context(server):
    """v2 runs a sync handler on a worker thread (no running loop there), and
    the Context is the way to elicit from the model's client: approval must
    stay outside the model's tool surface."""
    mcp_server, _ = server
    tools = mcp_server._tool_manager.list_tools()
    assert tools
    for info in tools:
        assert inspect.iscoroutinefunction(info.fn), f"{info.name} is not async"
        for param in inspect.signature(info.fn).parameters.values():
            annotation = param.annotation
            assert not (inspect.isclass(annotation) and issubclass(annotation, Context)), (
                f"{info.name} takes the request Context")
        assert info.context_kwarg is None, f"{info.name} takes the request Context"


def test_the_app_keeps_its_loopback_settings(server):
    mcp_server, _ = server
    with pytest.raises(TypeError, match="fixed at create_server"):
        mcp_server.streamable_http_app(stateless_http=False)


def test_a_foreign_host_header_is_refused(server):
    """DNS rebinding protection moved to the app in v2; it must still be on."""
    mcp_server, credentials = server
    with TestClient(mcp_server.streamable_http_app(), base_url="http://evil.example:8765") as client:
        reply = rpc(client, credentials[0].token, "tools/list")
    assert reply.status_code in (400, 403, 421)


def test_a_refusal_still_tells_the_model_why(server):
    """v2 hides the text of an unexpected exception; a coordinator refusal is
    not one, so its code and reason reach the model."""
    mcp_server, credentials = server
    with TestClient(mcp_server.streamable_http_app(), base_url="http://127.0.0.1:8765") as client:
        refused = tool(client, credentials[1], "acquire_single_frame", parameters())
        missing = tool(client, credentials[0], "get_action_status", {"action_id": "nope"})
    assert refused["isError"] is True
    assert "forbidden" in refused["content"][0]["text"]
    assert missing["isError"] is True and "not_found" in missing["content"][0]["text"]


def test_a_crash_is_not_shown_to_the_model(tmp_path, monkeypatch):
    credentials = _credentials()
    with SimulatorCoordinator(tmp_path / "s", tuple(c.principal() for c in credentials)) as control:
        def broken(*_args, **_kwargs):
            raise RuntimeError("private path /secret/x")

        monkeypatch.setattr(control, "get_state", broken)
        app = create_server(control, credentials).streamable_http_app()
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            result = tool(client, credentials[0], "get_state")
    assert result["isError"] is True
    assert "/secret" not in result["content"][0]["text"]


def test_tools_called_in_process_refuse_extra_keys(server):
    from mcp.server.mcpserver.exceptions import ToolError

    mcp_server, _ = server
    with pytest.raises(ToolError, match="invalid_parameters"):
        asyncio.run(mcp_server.call_tool("get_state", {"surprise": 1}))
    with pytest.raises(ToolError, match="unknown_tool"):
        asyncio.run(mcp_server.call_tool("format_disk", {}))
