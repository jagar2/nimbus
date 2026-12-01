from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("mcp")

import httpx
import httpx2
from starlette.testclient import TestClient

from nimbus.agent.bridge import MAX_REQUEST_BYTES, create_bridge, main as bridge_main
from nimbus.agent_app.__main__ import main
from nimbus.agent_app.bridge import BridgeError, OpenAICompatible, validate_endpoint

AUTHORITY = "host.openshell.internal:8766"


@pytest.mark.parametrize("url", [
    "http://host.openshell.internal:8766/mcp",
    "https://host.openshell.internal/mcp",
    "https://host.openshell.internal:8766/vendor",
    "https://user@host.openshell.internal:8766/mcp",
    "https://host.openshell.internal:8766/mcp?target=http://instrument",
])
def test_sandbox_mcp_requires_explicit_tls_route(url):
    with pytest.raises(BridgeError):
        validate_endpoint(url, mcp=True, sandbox=True)


def test_loopback_default_is_not_relaxed():
    url = f"https://{AUTHORITY}/mcp"
    with pytest.raises(BridgeError):
        validate_endpoint(url, mcp=True)
    assert validate_endpoint(url, mcp=True, sandbox=True) is True


@pytest.mark.parametrize("url", [
    "http://instrument:7002/v1",
    "http://host.openshell.internal/v1",
    "http://host.openshell.internal.evil:8000/v1",
])
def test_host_inference_is_not_a_generic_http_exception(url):
    with pytest.raises(BridgeError):
        validate_endpoint(url, host_model=True)


def test_host_model_calls_only_configured_endpoint():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop", "message": {"role": "assistant", "content": "Ready"},
        }]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = OpenAICompatible(
                client, "http://host.openshell.internal:8000/v1", "site-model", "",
                host_model=True,
            )
            await provider.complete([], [])

    asyncio.run(exercise())
    assert str(requests[0].url) == "http://host.openshell.internal:8000/v1/chat/completions"
    assert "authorization" not in requests[0].headers


def test_bridge_preserves_auth_and_protocol_without_forwarding_authority():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(401, headers={"www-authenticate": 'Bearer resource="local"'})

    with TestClient(create_bridge(
        AUTHORITY, transport=httpx.MockTransport(handler),
    ), base_url=f"https://{AUTHORITY}") as client:
        result = client.post("/mcp", content=b'{"jsonrpc":"2.0"}', headers={
            "Authorization": "Bearer test-agent-token",
            "MCP-Protocol-Version": "2025-11-25",
            "X-Forwarded-Host": "instrument",
            "Cookie": "operator-secret",
        })
    assert result.status_code == 401
    assert result.headers["www-authenticate"] == 'Bearer resource="local"'
    assert len(requests) == 1
    assert str(requests[0].url) == "http://127.0.0.1:8765/mcp"
    assert requests[0].headers["host"] == "127.0.0.1:8765"
    assert requests[0].headers["authorization"] == "Bearer test-agent-token"
    assert requests[0].headers["mcp-protocol-version"] == "2025-11-25"
    assert "cookie" not in requests[0].headers
    assert "x-forwarded-host" not in requests[0].headers


@pytest.mark.parametrize(("path", "headers", "status"), [
    ("/mcp", {"Host": "instrument:7002"}, 421),
    ("/mcp", {"Origin": "https://browser.example"}, 403),
    ("/mcp?target=http://instrument", {}, 403),
    ("/vendor", {}, 404),
    ("/mcp/", {}, 404),
])
def test_bridge_refuses_unapproved_routes_before_upstream(path, headers, status):
    def handler(request):
        pytest.fail("refused request reached upstream")

    with TestClient(create_bridge(
        AUTHORITY, transport=httpx.MockTransport(handler),
    ), base_url=f"https://{AUTHORITY}") as client:
        assert client.post(path, headers=headers).status_code == status
        assert client.put("/mcp").status_code == 405
        assert client.head("/mcp").status_code == 405
        assert client.post("/mcp", content=b"x" * (MAX_REQUEST_BYTES + 1)).status_code == 413


@pytest.mark.parametrize("failure", ["redirect", "timeout", "size"])
def test_bridge_never_retries_or_follows_upstream_redirects(failure):
    calls = []

    def handler(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private diagnostic", request=request)
        if failure == "size":
            return httpx.Response(200, content=b"x" * (4 * 1024 * 1024 + 1))
        return httpx.Response(302, headers={"location": "http://instrument"})

    with TestClient(create_bridge(
        AUTHORITY, transport=httpx.MockTransport(handler),
    ), base_url=f"https://{AUTHORITY}") as client:
        result = client.post("/mcp")
    assert result.status_code == 502
    assert "private" not in result.text
    assert len(calls) == 1


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "8.8.8.8", "169.254.1.1", "224.0.0.1"])
def test_bridge_cannot_bind_wildcard_public_or_link_local(address):
    with pytest.raises(SystemExit) as error:
        bridge_main([
            "--bind", address, "--authority", AUTHORITY,
            "--cert", "/unused/cert", "--key", "/unused/key",
        ])
    assert error.value.code == 2


def test_invalid_ca_fails_before_prompt_or_network(monkeypatch, capsys):
    monkeypatch.setenv("NIMBUS_MCP_TOKEN", "test-token")
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("prompt read before validation"))
    assert main([
        "--model-url", "http://127.0.0.1:8000/v1", "--model", "m",
        "--mcp-ca-bundle", "/does-not-exist/nimbus-ca.pem",
    ]) == 1
    assert "CA bundle" in capsys.readouterr().err


def test_invalid_placeholder_never_reaches_prompt(monkeypatch, capsys):
    monkeypatch.setenv("NIMBUS_MCP_TOKEN", "openshell:resolve:env:OTHER_TOKEN")
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("invalid credential accepted"))
    assert main([
        "--model-url", "http://127.0.0.1:8000/v1", "--model", "m",
        "--sandbox-mcp-url", f"https://{AUTHORITY}/mcp",
    ]) == 1
    assert "OTHER_TOKEN" not in capsys.readouterr().err


def test_real_tls_bridge_preserves_simulator_approval_boundary(tmp_path):
    import secrets
    import shutil
    import socket
    import ssl
    import subprocess
    import threading
    import time
    from contextlib import contextmanager

    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from nimbus.agent.control import SimulatorCoordinator
    from nimbus.agent.mcp import Credential, create_server

    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is required for the real TLS bridge test")
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run([
        openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "1",
        "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
    ], check=True, capture_output=True)

    @contextmanager
    def listener():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            yield sock

    @contextmanager
    def serving(app, sock, *, tls=False):
        config = uvicorn.Config(
            app, log_level="error", access_log=False, proxy_headers=False,
            ssl_certfile=str(cert) if tls else None, ssl_keyfile=str(key) if tls else None,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive(), "test server failed to start"
                assert time.monotonic() < deadline, "test server startup timed out"
                time.sleep(0.01)
            yield
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "test server did not stop"

    credential = Credential(
        name="sandbox", token=secrets.token_urlsafe(32), permissions=["read", "acquire"],
    )
    with SimulatorCoordinator(tmp_path / "session", (credential.principal(),)) as coordinator:
        with listener() as upstream, listener() as downstream:
            upstream_port = upstream.getsockname()[1]
            authority = f"localhost:{downstream.getsockname()[1]}"
            server = create_server(coordinator, (credential,), port=upstream_port)
            bridge = create_bridge(authority, upstream_port=upstream_port)
            with serving(server.streamable_http_app(), upstream), serving(bridge, downstream, tls=True):
                async def exercise():
                    # The custom CA is required; no TLS-disable shortcut is used.
                    async with httpx.AsyncClient(trust_env=False) as untrusted:
                        with pytest.raises(httpx.ConnectError):
                            await untrusted.get(f"https://{authority}/mcp")
                    async with httpx2.AsyncClient(
                        verify=ssl.create_default_context(cafile=str(cert)), trust_env=False,
                        headers={"Authorization": f"Bearer {credential.token}"},
                    ) as client:
                        async with streamable_http_client(
                            f"https://{authority}/mcp", http_client=client,
                        ) as (read, write):
                            async with ClientSession(read, write) as session:
                                await session.initialize()
                                state = await session.call_tool("get_state")
                                assert state.structured_content["hardware_enabled"] is False
                                action = await session.call_tool("acquire_single_frame", {
                                    "parameters": {"sample_id": "fkf-au-20261008-01", "size": 64},
                                })
                                action_id = action.structured_content["action_id"]
                                assert action.structured_content["status"] == "pending"
                                assert not list(coordinator.directory.rglob("acquisition.nxs"))
                                tools = await session.list_tools()
                                assert "approve" not in {t.name for t in tools.tools}
                                coordinator.approve(action_id)
                                status = await session.call_tool("get_action_status", {"action_id": action_id})
                                assert status.structured_content["status"] == "completed"

                asyncio.run(exercise())


def test_deployment_policy_and_profiles_are_narrow():
    from pathlib import Path

    yaml = pytest.importorskip("yaml")
    directory = Path(__file__).resolve().parents[1] / "deployment" / "openshell"
    policy = yaml.safe_load((directory / "policy.yaml").read_text())
    assert policy["network_policies"] == {}
    assert policy["landlock"]["compatibility"] == "hard_requirement"
    assert policy["process"] == {"run_as_user": "1000", "run_as_group": "1000"}
    assert policy["filesystem_policy"]["include_workdir"] is False
    assert policy["filesystem_policy"]["read_write"] == ["/scratch", "/tmp"]
    profiles = {
        "mcp-profile.yaml": ("host.openshell.internal", 8766, "/mcp", {"POST", "GET", "DELETE"}),
        "local-model-profile.yaml": ("host.openshell.internal", 8000, "/v1/chat/completions", {"POST"}),
        "gwdg-profile.yaml": ("chat-ai.academiccloud.de", 443, "/v1/chat/completions", {"POST"}),
    }
    for name, (host, port, path, methods) in profiles.items():
        profile = yaml.safe_load((directory / name).read_text())
        assert profile["binaries"] == ["/usr/local/bin/python3.12"]
        assert len(profile["endpoints"]) == 1
        endpoint = profile["endpoints"][0]
        assert (endpoint["host"], endpoint["port"], endpoint["path"]) == (host, port, path)
        assert endpoint["enforcement"] == "enforce"
        assert endpoint["protocol"] == "rest"
        assert {rule["allow"]["method"] for rule in endpoint["rules"]} == methods
        assert all(rule["allow"]["path"] == path for rule in endpoint["rules"])
