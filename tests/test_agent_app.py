from __future__ import annotations

import asyncio
import copy
import json

import pytest

pytest.importorskip("mcp")
pytest.importorskip("jsonschema")

import httpx
import httpx2
from mcp.types import CallToolResult, ListToolsResult, Tool

from nimbus.agent_app.__main__ import main
from nimbus.agent_app.bridge import (
    BridgeError, ModelReply, OpenAICompatible, filtered_result, run, validate_endpoint,
)


STATE = {
    "instrument": "mock", "simulation": True, "hardware_enabled": False,
    "imaging_mode": "STEM", "beam_blanked": True,
    "capabilities": {"haadf": True, "beam_blank": True},
    "frames_remaining": 20, "scan_seconds_remaining": 5,
}


def proposal(name: str, arguments: object = None, call_id: str = "call-1") -> dict:
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(
                {} if arguments is None else arguments,
            )}}


def reply(*calls: dict, content: str | None = None) -> ModelReply:
    return ModelReply.model_validate({
        "role": "assistant", "content": content, "tool_calls": list(calls),
    })


class FakeProvider:
    def __init__(self, *replies: ModelReply):
        self.replies = iter(replies)
        self.requests: list[tuple[list[dict], list[dict]]] = []

    async def complete(self, messages, tools):
        self.requests.append((copy.deepcopy(messages), copy.deepcopy(tools)))
        return next(self.replies)


class FakeSession:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.state = dict(STATE)
        self.failed = False
        self.raise_transport = False

    async def list_tools(self):
        properties = {
            "get_state": {},
            "list_approved_workflows": {},
            "acquire_single_frame": {"parameters": {"type": "object"}},
            "request_workflow": {"workflow": {"type": "string"},
                                 "parameters": {"type": "object"}},
            "get_action_status": {"action_id": {"type": "string"}},
            "approve": {},
        }
        return ListToolsResult(tools=[
            Tool(name=name, description=name, input_schema={
                "type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False,
            }) for name, fields in properties.items()
        ])

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.raise_transport:
            raise RuntimeError("connection lost")
        if name == "get_state":
            value = self.state
        elif name == "list_approved_workflows":
            value = {"result": [{"id": "single_frame", "frames": 1, "simulation": True,
                                 "effects": ["private text"]}]}
        else:
            value = {"action_id": "action-1", "status": "pending", "simulation": True,
                     "workflow": "single_frame", "frames": 1,
                     "artifacts": ["file:///private/run/acquisition.nxs"],
                     "parameters": {"sample_id": "private-sample"}, "principal": "private-user",
                     "error": "private diagnostic"}
        return CallToolResult(content=[], structured_content=value, is_error=self.failed)


def test_read_only_default_and_filtered_context():
    session = FakeSession()
    session.state["secret"] = "private-state"
    provider = FakeProvider(reply(proposal("get_state")), reply(content="Beam is blanked."))
    assert asyncio.run(run(session, provider, "Read state")) == "Beam is blanked."
    assert {t["function"]["name"] for t in provider.requests[0][1]} == {
        "get_state", "list_approved_workflows",
    }
    assert "private-state" not in json.dumps(provider.requests)
    assert len(session.calls) == 2


@pytest.mark.parametrize("name", ["acquire_single_frame", "approve", "vendor_call"])
def test_unadvertised_calls_never_execute(name):
    session = FakeSession()
    with pytest.raises(BridgeError, match="unadvertised"):
        asyncio.run(run(session, FakeProvider(reply(proposal(name))), "Do it"))
    assert session.calls == [("get_state", {})]


@pytest.mark.parametrize("arguments", [[], {"unexpected": True}])
def test_invalid_arguments_reject_entire_batch(arguments):
    session = FakeSession()
    provider = FakeProvider(reply(proposal("get_state"), proposal(
        "get_state", arguments, "call-2",
    )))
    with pytest.raises(BridgeError, match="arguments"):
        asyncio.run(run(session, provider, "Read"))
    assert len(session.calls) == 1


def test_duplicate_call_ids_reject_batch():
    session = FakeSession()
    provider = FakeProvider(reply(proposal("get_state"), proposal("get_state")))
    with pytest.raises(BridgeError, match="duplicate"):
        asyncio.run(run(session, provider, "Read"))
    assert len(session.calls) == 1


def test_simulator_acquisition_is_pending_and_filters_private_fields():
    session = FakeSession()
    provider = FakeProvider(
        reply(proposal("acquire_single_frame", {"parameters": {}})),
        reply(proposal("get_action_status", {"action_id": "action-1"}, "call-2")),
        reply(content="Pending independent approval."),
    )
    assert asyncio.run(run(session, provider, "Preview", allow_acquisition=True)).startswith("Pending")
    transcript = json.dumps(provider.requests)
    for private in ("private/image", "private-sample", "private-user", "private diagnostic"):
        assert private not in transcript
    assert [name for name, _ in session.calls] == [
        "get_state", "acquire_single_frame", "get_action_status",
    ]


def test_acquisition_cannot_be_repeated_even_with_new_call_id():
    session = FakeSession()
    provider = FakeProvider(
        reply(proposal("acquire_single_frame", {"parameters": {}})),
        reply(proposal("acquire_single_frame", {"parameters": {}}, "call-2")),
    )
    with pytest.raises(BridgeError, match="one acquisition"):
        asyncio.run(run(session, provider, "Preview", allow_acquisition=True))
    assert len(session.calls) == 2


def test_parallel_acquisition_requests_reject_before_any_execute():
    session = FakeSession()
    provider = FakeProvider(reply(
        proposal("acquire_single_frame", {"parameters": {}}),
        proposal("request_workflow", {"parameters": {}, "workflow": "single_frame"}, "call-2"),
    ))
    with pytest.raises(BridgeError, match="one acquisition"):
        asyncio.run(run(session, provider, "Preview", allow_acquisition=True))
    assert len(session.calls) == 1


def test_cannot_poll_other_actions():
    session = FakeSession()
    with pytest.raises(BridgeError, match="requested in this run"):
        asyncio.run(run(session, FakeProvider(reply(proposal(
            "get_action_status", {"action_id": "other"},
        ))), "Read", allow_acquisition=True))
    assert len(session.calls) == 1


def test_workflow_list_is_filtered():
    session = FakeSession()
    provider = FakeProvider(reply(proposal("list_approved_workflows")), reply(content="One workflow."))
    asyncio.run(run(session, provider, "List"))
    assert "private text" not in json.dumps(provider.requests)
    assert "single_frame" in json.dumps(provider.requests)


def test_hardware_refused_before_model_request():
    session = FakeSession()
    session.state["hardware_enabled"] = True
    provider = FakeProvider()
    with pytest.raises(BridgeError, match="hardware"):
        asyncio.run(run(session, provider, "Read"))
    assert not provider.requests


def test_error_is_not_forwarded_or_retried():
    session = FakeSession()
    session.failed = True
    provider = FakeProvider()
    with pytest.raises(BridgeError, match="state check"):
        asyncio.run(run(session, provider, "Read"))
    assert not provider.requests
    assert len(session.calls) == 1


def test_round_limit_stops_without_replaying():
    session = FakeSession()
    provider = FakeProvider(reply(proposal("get_state")))
    with pytest.raises(BridgeError, match="round limit"):
        asyncio.run(run(session, provider, "Read", max_rounds=1))
    assert len(session.calls) == 2


def test_call_budget_and_replayed_id():
    session = FakeSession()
    provider = FakeProvider(reply(proposal("get_state")), reply(proposal("get_state")))
    with pytest.raises(BridgeError, match="duplicate"):
        asyncio.run(run(session, provider, "Read"))
    assert len(session.calls) == 2
    session = FakeSession()
    provider = FakeProvider(*(reply(*(
        proposal("get_state", call_id=f"{batch}-{i}") for i in range(8)
    )) for batch in range(3)))
    with pytest.raises(BridgeError, match="budget"):
        asyncio.run(run(session, provider, "Read"))
    assert len(session.calls) == 17  # preflight plus 16 allowed calls


@pytest.mark.parametrize("url", [
    "http://remote.example/v1", "https://user:secret@remote.example/v1",
    "https://remote.example/v1?key=secret", "file:///tmp/model",
    "https://remote.example:invalid/v1", "https://remote.example/v1#fragment",
])
def test_invalid_model_endpoints(url):
    with pytest.raises(BridgeError):
        validate_endpoint(url)


@pytest.mark.parametrize("url", [
    "http://localhost:8765/mcp", "https://127.0.0.1:8765/mcp",
    "http://remote.example:8765/mcp", "http://127.0.0.1:8765/other",
])
def test_mcp_stays_exact_loopback(url):
    with pytest.raises(BridgeError):
        validate_endpoint(url, mcp=True)


def test_provider_uses_standard_tools_and_separate_credentials():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop", "message": {"role": "assistant", "content": "Ready"},
        }]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = OpenAICompatible(client, "https://model.example/v1", "chosen-model", "model-key")
            return await provider.complete([{"role": "user", "content": "Read"}], [])

    assert asyncio.run(exercise()).content == "Ready"
    assert len(requests) == 1
    assert str(requests[0].url) == "https://model.example/v1/chat/completions"
    assert requests[0].headers["Authorization"] == "Bearer model-key"
    assert json.loads(requests[0].content)["model"] == "chosen-model"
    assert b"model-key" not in requests[0].content


@pytest.mark.parametrize("status", [302, 401, 429, 500])
def test_provider_http_errors_are_sanitized_and_never_retried(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, text="private credential", headers={"Location": "https://other"})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OpenAICompatible(client, "https://model.example/v1", "m", "key").complete([], [])

    with pytest.raises(BridgeError, match=f"HTTP {status}") as error:
        asyncio.run(exercise())
    assert "private credential" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize("response", [
    {"choices": []},
    {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "part"}}]},
    {"choices": [{"finish_reason": "stop", "message": {"role": "user", "content": "wrong"}}]},
])
def test_invalid_provider_output(response):
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=response),
        )) as client:
            return await OpenAICompatible(client, "http://127.0.0.1:8000/v1", "m", "").complete([], [])
    with pytest.raises(BridgeError):
        asyncio.run(exercise())


def test_response_size_limit():
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"x" * 131073),
        )) as client:
            return await OpenAICompatible(client, "http://127.0.0.1:8000/v1", "m", "").complete([], [])
    with pytest.raises(BridgeError, match="128 KiB"):
        asyncio.run(exercise())


def test_cli_remote_consent_before_reading_prompt(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("must not read prompt"))
    assert main(["--model-url", "https://model.example/v1", "--model", "m"]) == 1
    assert "--allow-remote-model" in capsys.readouterr().err


def test_cli_help_has_no_secret_arguments(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    output = capsys.readouterr().out
    assert "--api-key" not in output and "--token" not in output
    assert "Read-only" in output


def test_cli_rejects_prompt_credentials(monkeypatch, capsys):
    monkeypatch.setenv("NIMBUS_MCP_TOKEN", "secret-token")
    monkeypatch.delenv("NIMBUS_MODEL_API_KEY", raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "please use secret-token")
    assert main(["--model-url", "http://127.0.0.1:8000/v1", "--model", "m"]) == 1
    assert "secret-token" not in capsys.readouterr().err


def test_provider_normalizes_null_tool_calls():
    assert ModelReply.model_validate({
        "role": "assistant", "content": "Ready", "tool_calls": None,
    }).tool_calls == []


@pytest.mark.parametrize("arguments", ['{"x": NaN}', '{"x": 1, "x": 2}'])
def test_nonstandard_or_ambiguous_json_is_refused(arguments):
    session = FakeSession()
    call = proposal("get_state")
    call["function"]["arguments"] = arguments
    with pytest.raises(BridgeError, match="arguments"):
        asyncio.run(run(session, FakeProvider(reply(call)), "Read"))
    assert len(session.calls) == 1


def test_provider_transport_failure_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private transport detail", request=request)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OpenAICompatible(client, "https://model.example/v1", "m", "key").complete([], [])
    with pytest.raises(BridgeError, match="not retried") as error:
        asyncio.run(exercise())
    assert "private" not in str(error.value)
    assert len(calls) == 1


def test_tool_failure_after_request_is_not_retried():
    class FailureSession(FakeSession):
        async def call_tool(self, name, arguments):
            result = await super().call_tool(name, arguments)
            if name == "acquire_single_frame":
                result.is_error = True
            return result

    session = FailureSession()
    provider = FakeProvider(reply(proposal("acquire_single_frame", {"parameters": {}})))
    with pytest.raises(BridgeError, match="not retried"):
        asyncio.run(run(session, provider, "Preview", allow_acquisition=True))
    assert [name for name, _ in session.calls] == ["get_state", "acquire_single_frame"]


def test_optional_dependency_failure_and_help(monkeypatch, capsys):
    import builtins

    original = builtins.__import__

    def without_mcp(name, *args, **kwargs):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("missing")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_mcp)
    assert main(["--model-url", "http://127.0.0.1:8000/v1", "--model", "m"]) == 2
    assert "nimbus[agent-app]" in capsys.readouterr().err
    with pytest.raises(SystemExit) as error:
        main(["--help"])
    assert error.value.code == 0


@pytest.mark.parametrize("failure", [None, "model", "auth", "connect"])
@pytest.mark.parametrize("sandbox", [False, True])
def test_cli_connects_provider_and_mcp_without_sharing_credentials(monkeypatch, capsys, failure, sandbox):
    from contextlib import asynccontextmanager

    import mcp
    import mcp.client.streamable_http
    import nimbus.agent_app.bridge as bridge

    session = FakeSession()
    provider = FakeProvider(reply(content="Simulator is ready."))
    configured = {}

    def make_provider(client, url, model, key, *, host_model=False):
        configured["provider"] = (url, model, key)
        assert host_model is False
        assert "Authorization" not in client.headers
        return provider

    @asynccontextmanager
    async def connection(url, *, http_client):
        configured["mcp"] = (url, http_client.headers["Authorization"])
        # The MCP SDK v2 client raises httpx2 errors (H-3).
        if failure == "auth":
            request = httpx2.Request("POST", url)
            error = httpx2.HTTPStatusError(
                "private-token", request=request, response=httpx2.Response(401, request=request),
            )
            raise ExceptionGroup("private-group", [error])
        if failure == "connect":
            raise ExceptionGroup("private-group", [httpx2.ConnectError("private-token")])
        yield (None, None)
        if failure == "model":
            raise ExceptionGroup("private-group", [BridgeError("model HTTP 400; request not retried")])

    class SessionContext:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            from types import SimpleNamespace

            configured["initialized"] = True
            return SimpleNamespace(instructions="Generated session description.")

        async def list_tools(self):
            return await session.list_tools()

        async def call_tool(self, name, arguments):
            return await session.call_tool(name, arguments)

    monkeypatch.setattr(bridge, "OpenAICompatible", make_provider)
    monkeypatch.setattr(mcp.client.streamable_http, "streamable_http_client", connection)
    monkeypatch.setattr(mcp, "ClientSession", SessionContext)
    token = "openshell:resolve:env:NIMBUS_MCP_TOKEN" if sandbox else "agent-token"
    key = "openshell:resolve:env:NIMBUS_MODEL_API_KEY" if sandbox else "provider-key"
    monkeypatch.setenv("NIMBUS_MCP_TOKEN", token)
    monkeypatch.setenv("NIMBUS_MODEL_API_KEY", key)
    monkeypatch.setattr("builtins.input", lambda _: "Read state")
    arguments = [
        "--model-url", "https://model.example/v1", "--model", "swappable-model",
        "--allow-remote-model",
    ]
    url = "https://host.openshell.internal:8766/mcp" if sandbox else "http://127.0.0.1:8765/mcp"
    if sandbox:
        arguments.extend(["--sandbox-mcp-url", url])
    result = main(arguments)
    if failure:
        assert result == 1
        error = capsys.readouterr().err
        assert "private" not in error and "agent-token" not in error
        if failure == "model":
            assert "model HTTP 400" in error and "model/tool conversation" in error
        elif failure == "auth":
            assert "HTTP 401" in error and "local agent token" in error
        else:
            assert "Connection failed" in error
        return
    assert result == 0
    assert configured == {
        "provider": ("https://model.example/v1", "swappable-model", key),
        "mcp": (url, f"Bearer {token}"),
        "initialized": True,
    }
    # The server's generated description reaches the model as a system message.
    assert provider.requests[0][0][1] == {
        "role": "system", "content": "Nimbus session description, generated by the "
        "local Nimbus server from what it enforces:\nGenerated session description."}
    output = capsys.readouterr().out
    assert "Simulator is ready." in output
    assert "agent-token" not in json.dumps(provider.requests)
    assert "provider-key" not in json.dumps(provider.requests)
    assert token not in json.dumps(provider.requests)
    assert key not in json.dumps(provider.requests)


def test_without_a_session_description_no_message_is_added():
    provider = FakeProvider(reply(content="Ready."))
    asyncio.run(run(FakeSession(), provider, "Read state"))
    assert [m["role"] for m in provider.requests[0][0]] == ["system", "user", "user"]


def test_an_overlong_session_description_is_refused_not_cut():
    provider = FakeProvider(reply(content="Ready."))
    with pytest.raises(BridgeError, match="session description"):
        asyncio.run(run(FakeSession(), provider, "Read state", instructions="x" * 8001))
    assert provider.requests == []


def test_an_experiment_description_keeps_only_the_registry_fields():
    value = {"simulation": True, "id": "eds_map", "available": True,
             "tools": ["request_eds_map"], "doc": "A map.",
             "parameters": [{"name": "rows", "minimum": 4, "maximum": 64}],
             "instrument_limits": [{"parameter": "dwell_per_pixel_s", "maximum": 0.09}],
             "principal": "private-user", "path": "/private/run"}
    filtered = filtered_result("describe_experiment", value)
    assert "principal" not in filtered and "path" not in filtered
    assert filtered["instrument_limits"][0]["maximum"] == 0.09
    with pytest.raises(BridgeError):
        filtered_result("describe_experiment", {**value, "simulation": False})
    with pytest.raises(BridgeError):
        filtered_result("describe_experiment", {**value, "doc": "x" * 601})


def test_the_workflow_list_carries_how_to_request_and_why_withheld():
    value = {"result": [
        {"id": "single_frame", "frames": 1, "simulation": True,
         "tools": ["acquire_single_frame"], "effects": ["private text"]},
        {"id": "point_ed", "available": False, "simulation": True, "reason": "diffraction"},
    ]}
    assert filtered_result("list_approved_workflows", value) == {"workflows": [
        {"id": "single_frame", "frames": 1, "simulation": True, "tools": ["acquire_single_frame"]},
        {"id": "point_ed", "available": False, "simulation": True, "reason": "diffraction"},
    ]}
