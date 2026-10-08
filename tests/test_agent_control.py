from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

import numpy as np
import pytest

from nimbus.agent.control import AgentError, FrameParameters, Principal, SimulatorCoordinator

SAMPLE = "fkf-au-20261008-01"
SCIENTIST = Principal("scientist", frozenset({"read", "acquire", "workflow"}))
OBSERVER = Principal("observer", frozenset({"read"}))
SECOND = Principal("second", frozenset({"read", "acquire", "workflow"}))


@pytest.fixture
def coordinator(tmp_path):
    with SimulatorCoordinator(tmp_path / "session", (SCIENTIST, OBSERVER, SECOND)) as control:
        yield control


def request(control, principal=SCIENTIST, **kwargs):
    return control.request(principal, FrameParameters(SAMPLE, **kwargs))["action_id"]


@pytest.mark.parametrize("size", [True, 63, 512, 128.0, "128"])
def test_size_is_strict_and_bounded(size):
    with pytest.raises(ValueError):
        FrameParameters(SAMPLE, size=size)


@pytest.mark.parametrize("dwell", [True, "1e-6", float("nan"), float("inf"), 0, -1, 1e-4])
def test_dwell_is_finite_strict_and_bounded(dwell):
    with pytest.raises(ValueError):
        FrameParameters(SAMPLE, dwell_s=dwell)


def test_invalid_sample_is_rejected():
    with pytest.raises(ValueError):
        FrameParameters("../../sample")


def test_request_is_immutable():
    parameters = FrameParameters(SAMPLE)
    with pytest.raises(FrozenInstanceError):
        parameters.size = 256


def test_hardware_injection_is_not_an_option(tmp_path):
    with pytest.raises(TypeError):
        SimulatorCoordinator(tmp_path / "session", (SCIENTIST,), microscope=object())


def test_state_is_explicitly_simulated_and_read_only(coordinator):
    state = coordinator.get_state(OBSERVER)
    assert state["hardware_enabled"] is False
    assert state["simulation"] is True
    assert state["beam_blanked"] is True
    assert state["observed_at_ns"] > 0
    assert not any(name == "acquire_haadf" for name, _ in coordinator._scope.calls)


def test_permissions_are_server_side(coordinator):
    with pytest.raises(AgentError, match="forbidden"):
        request(coordinator, OBSERVER)
    forged = Principal(OBSERVER.name, SCIENTIST.permissions)
    with pytest.raises(AgentError, match="unauthorized"):
        request(coordinator, forged)
    with pytest.raises(AgentError, match="forbidden"):
        coordinator.request(OBSERVER, FrameParameters(SAMPLE), as_workflow=True)


def test_request_does_not_execute_without_operator(coordinator):
    action_id = request(coordinator)
    assert coordinator.get_action(SCIENTIST, action_id)["status"] == "pending"
    assert not any(name == "acquire_haadf" for name, _ in coordinator._scope.calls)
    assert not list(coordinator.directory.glob("*.npy"))


def test_approval_consumed_once_and_artifact_bounded(coordinator):
    action_id = request(coordinator, size=64)
    result = coordinator.approve(action_id)
    assert result["status"] == "completed"
    assert result["parameters"] == {"sample_id": SAMPLE, "size": 64, "dwell_s": 1e-6}
    assert len(result["artifacts"]) == 1
    image = np.load(coordinator.directory / f"{action_id}-0.npy", allow_pickle=False)
    assert image.shape == (64, 64)
    assert coordinator.get_state(SCIENTIST)["beam_blanked"] is True
    with pytest.raises(AgentError, match="not_pending"):
        coordinator.approve(action_id)
    assert sum(name == "acquire_haadf" for name, _ in coordinator._scope.calls) == 1
    assert not list(coordinator.directory.glob("*.partial"))


def test_agent_cannot_read_or_cancel_another_agents_action(coordinator):
    action_id = request(coordinator)
    for operation in (coordinator.get_action, coordinator.cancel):
        with pytest.raises(AgentError, match="not_found"):
            operation(SECOND, action_id)


def test_cancellation_and_ownership_change_prevent_execution(coordinator):
    cancelled = request(coordinator)
    coordinator.cancel(SCIENTIST, cancelled)
    with pytest.raises(AgentError, match="not_pending"):
        coordinator.approve(cancelled)
    stale = request(coordinator)
    coordinator.invalidate()
    with pytest.raises(AgentError, match="not_pending"):
        coordinator.approve(stale)
    assert coordinator.get_action(SCIENTIST, stale)["error"] == "ownership_changed"


def test_expired_approval_never_executes(tmp_path):
    now = [0.0]
    with SimulatorCoordinator(tmp_path / "session", (SCIENTIST,), clock=lambda: now[0]) as control:
        action_id = request(control)
        now[0] = control.APPROVAL_TTL_S
        with pytest.raises(AgentError, match="not_pending"):
            control.approve(action_id)
        assert control.get_action(SCIENTIST, action_id)["status"] == "expired"


def test_approval_deadline_is_rechecked_on_execution_thread(tmp_path, monkeypatch):
    now = [0.0]
    with SimulatorCoordinator(tmp_path / "session", (SCIENTIST,), clock=lambda: now[0]) as control:
        action_id = request(control)
        original = control._executor.submit

        def delayed(function, *args, **kwargs):
            if function == control._execute:
                now[0] = control.APPROVAL_TTL_S
            return original(function, *args, **kwargs)

        monkeypatch.setattr(control._executor, "submit", delayed)
        with pytest.raises(AgentError, match="stale_approval"):
            control.approve(action_id)
        assert control.get_action(SCIENTIST, action_id)["status"] == "failed"
        assert not any(name == "acquire_haadf" for name, _ in control._scope.calls)


@pytest.mark.parametrize("capability", [False, None])
def test_unknown_or_missing_capability_fails_closed(coordinator, capability):
    action_id = request(coordinator)
    coordinator._capabilities["haadf"] = capability
    with pytest.raises(AgentError, match="capability_unavailable"):
        coordinator.approve(action_id)
    assert coordinator.get_action(SCIENTIST, action_id)["status"] == "failed"
    assert not list(coordinator.directory.glob("*.npy"))


def test_prepared_state_checked_at_execution_not_only_submission(coordinator):
    action_id = request(coordinator)
    coordinator._executor.submit(coordinator._scope.set_beam_blanked, False).result()
    with pytest.raises(AgentError, match="not_prepared"):
        coordinator.approve(action_id)


def test_workflow_is_fixed_and_whole_workflow_is_reserved(coordinator):
    with pytest.raises(AgentError, match="unknown_workflow"):
        coordinator.request(SCIENTIST, FrameParameters(SAMPLE), workflow="arbitrary", as_workflow=True)
    action = coordinator.request(
        SCIENTIST, FrameParameters(SAMPLE), workflow="preview_pair", as_workflow=True,
    )
    coordinator._frames_used = coordinator.MAX_FRAMES - 1
    with pytest.raises(AgentError, match="exposure_limit"):
        coordinator.approve(action["action_id"])
    assert not any(name == "acquire_haadf" for name, _ in coordinator._scope.calls)


def test_scan_time_limit_is_cumulative_across_agents(coordinator):
    coordinator._scan_seconds_used = coordinator.MAX_SCAN_SECONDS - 0.1
    first = request(coordinator, size=256, dwell_s=1e-6)
    coordinator.approve(first)
    second = request(coordinator, SECOND, size=256, dwell_s=1e-6)
    with pytest.raises(AgentError, match="exposure_limit"):
        coordinator.approve(second)
    assert coordinator._frames_used == 1
    assert coordinator._scan_seconds_used == pytest.approx(4.9 + 256**2 * 1e-6)


def test_frame_count_limit_is_cumulative(coordinator):
    coordinator._frames_used = coordinator.MAX_FRAMES - 1
    coordinator.approve(request(coordinator))
    with pytest.raises(AgentError, match="exposure_limit"):
        coordinator.approve(request(coordinator, SECOND))
    assert coordinator._frames_used == coordinator.MAX_FRAMES


def test_actual_twentieth_frame_allowed_and_twenty_first_refused(coordinator):
    for index in range(20):
        principal = SCIENTIST if index % 2 == 0 else SECOND
        coordinator.approve(request(coordinator, principal, size=64))
    assert len(list(coordinator.directory.glob("*.npy"))) == 20
    with pytest.raises(AgentError, match="exposure_limit"):
        coordinator.approve(request(coordinator, SECOND, size=64))
    assert coordinator.get_state(SCIENTIST)["frames_remaining"] == 0
    assert len(list(coordinator.directory.glob("*.npy"))) == 20


def test_actual_scan_time_never_crosses_five_seconds(coordinator):
    # Seven 256-square scans at 10 us consume 4.58752 s; the eighth
    # would cross 5 s, even though the 20-frame limit has not been reached.
    for _ in range(7):
        coordinator.approve(request(coordinator, size=256, dwell_s=1e-5))
    assert coordinator._scan_seconds_used == pytest.approx(4.58752)
    with pytest.raises(AgentError, match="exposure_limit"):
        coordinator.approve(request(coordinator, SECOND, size=256, dwell_s=1e-5))
    assert coordinator._scan_seconds_used <= 5.0
    assert len(list(coordinator.directory.glob("*.npy"))) == 7


def test_failure_blanks_and_does_not_refund_budget(coordinator, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("simulated acquisition failure")

    monkeypatch.setattr(coordinator._scope, "acquire_haadf", fail)
    action_id = request(coordinator)
    with pytest.raises(RuntimeError, match="simulated acquisition failure"):
        coordinator.approve(action_id)
    assert coordinator.get_action(SCIENTIST, action_id)["status"] == "failed"
    assert coordinator.get_state(SCIENTIST)["beam_blanked"] is True
    assert coordinator._frames_used == 1


def test_artifact_failure_is_not_success_and_partial_file_is_removed(coordinator, monkeypatch):
    def fail(stream, array, **kwargs):
        stream.write(b"unfinished")
        raise OSError("artifact disk unavailable")

    monkeypatch.setattr("nimbus.agent.control.np.save", fail)
    action_id = request(coordinator)
    with pytest.raises(OSError, match="artifact disk unavailable"):
        coordinator.approve(action_id)
    result = coordinator.get_action(SCIENTIST, action_id)
    assert result["status"] == "failed"
    assert result["artifacts"] == []
    assert not list(coordinator.directory.glob("*.npy"))
    assert not list(coordinator.directory.glob("*.partial"))
    assert coordinator.get_state(SCIENTIST)["beam_blanked"] is True
    assert coordinator._frames_used == 1


def test_unconfirmed_cleanup_disables_further_actions(coordinator, monkeypatch):
    original = coordinator._scope.get_beam_blanked
    readings = iter([True, False])
    monkeypatch.setattr(coordinator._scope, "get_beam_blanked", lambda: next(readings))
    with pytest.raises(AgentError, match="blanking_unconfirmed"):
        coordinator.approve(request(coordinator))
    monkeypatch.setattr(coordinator._scope, "get_beam_blanked", original)
    with pytest.raises(AgentError, match="faulted"):
        request(coordinator)


def test_queue_and_session_memory_are_bounded(coordinator):
    coordinator.MAX_PENDING = 1
    first = request(coordinator)
    with pytest.raises(AgentError, match="queue_full"):
        request(coordinator, SECOND)
    coordinator.cancel(SCIENTIST, first)
    coordinator.MAX_ACTIONS = 1
    with pytest.raises(AgentError, match="session_limit"):
        request(coordinator)


def test_multiple_agents_share_one_client_thread_and_no_workflow_interleaving(coordinator, monkeypatch):
    original = coordinator._scope.acquire_haadf
    calls = []

    def observe(**kwargs):
        calls.append((threading.get_ident(), kwargs["dwell"]))
        return original(**kwargs)

    monkeypatch.setattr(coordinator._scope, "acquire_haadf", observe)
    a = coordinator.request(SCIENTIST, FrameParameters(SAMPLE, dwell_s=1e-6),
                            workflow="preview_pair", as_workflow=True)
    b = coordinator.request(SECOND, FrameParameters(SAMPLE, dwell_s=2e-6),
                            workflow="preview_pair", as_workflow=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(coordinator.approve, [a["action_id"], b["action_id"]]))
    assert all(result["status"] == "completed" for result in results)
    assert len({thread_id for thread_id, _ in calls}) == 1
    dwells = [dwell for _, dwell in calls]
    assert dwells in ([1e-6, 1e-6, 2e-6, 2e-6], [2e-6, 2e-6, 1e-6, 1e-6])


def test_audit_is_durable_and_attributes_request_and_approval(coordinator):
    action_id = request(coordinator)
    coordinator.approve(action_id)
    events = [json.loads(line) for line in (coordinator.directory / "audit.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == [
        "started", "requested", "approved", "execution_started", "completed",
    ]
    assert events[1]["actor"] == SCIENTIST.name
    assert events[2]["actor"] == "operator"
    assert events[1]["parameters"] == events[2]["parameters"]
    assert events[2]["action_id"] == action_id


def test_audit_failure_prevents_execution_and_latches_fault(coordinator, monkeypatch):
    def fail(fd):
        raise OSError("audit disk unavailable")

    action_id = request(coordinator)
    with monkeypatch.context() as patch:
        patch.setattr("nimbus.agent.control.os.fsync", fail)
        with pytest.raises(OSError, match="audit disk unavailable"):
            coordinator.approve(action_id)
    assert not any(name == "acquire_haadf" for name, _ in coordinator._scope.calls)
    with pytest.raises(AgentError, match="faulted"):
        request(coordinator)


def test_shutdown_blanks_even_when_audit_is_unavailable(coordinator, monkeypatch):
    coordinator._executor.submit(coordinator._scope.set_beam_blanked, False).result()

    def fail(fd):
        raise OSError("audit disk unavailable")

    monkeypatch.setattr("nimbus.agent.control.os.fsync", fail)
    with pytest.raises(OSError, match="audit disk unavailable"):
        coordinator.close()
    assert coordinator._scope.get_beam_blanked() is True
    assert coordinator._closed


def test_existing_session_cannot_be_overwritten(tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    with pytest.raises(FileExistsError):
        SimulatorCoordinator(directory, (SCIENTIST,))


def test_close_invalidates_pending_and_is_idempotent(coordinator):
    request(coordinator)
    coordinator.close()
    coordinator.close()
    with pytest.raises(AgentError, match="closed"):
        coordinator.get_state(SCIENTIST)
