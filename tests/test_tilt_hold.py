"""Holds inside a browser-run tracked tilt series."""

from __future__ import annotations

import json

import pytest

from nimbus.companion.control import (
    ALPHA_DEG_RANGE,
    MAX_TILTS,
    STALE_AFTER,
    TILT_HOLD_KINDS,
    tilt_hold_indices,
    validate_params,
)

from . import test_companion_relay as relay
from .test_companion_relay import (
    ARCHIVE_SAMPLE,
    PEN,
    SERIES,
    StubRelay,
    TiltScope,
    _cmd,
    _plane,
    _submit,
    _tilt_command,
    _View,
)

fast_pause = relay.fast_pause
instant_settle = relay.instant_settle


class HoldRelay(StubRelay):
    """StubRelay whose exhausted script ends a hold instead of hanging it."""

    def poll(self, wait: float = 0.0) -> list[dict]:
        if not self.batches and wait > 0.0:
            raise SystemExit("the hold ran out of scripted commands")
        return super().poll(wait)


class BlankingTiltScope(TiltScope):
    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.blanked = False

    def get_beam_blanked(self) -> bool:
        return self.blanked

    def set_beam_blanked(self, blanked):
        self._record("set_beam_blanked", on=blanked)
        self.blanked = bool(blanked)
        return self.blanked


def _hold(n: int, action: str, **params) -> dict:
    return _cmd(n, "tilt_hold", action=action, **params)


def _series_states(view) -> list[dict]:
    return [s for s in view.states if s["kind"] == "tilt_series"]


def _manifest(tmp_path, run_id: str) -> dict:
    from nimbus.runs.storage import MANIFEST_NAME

    found = list(tmp_path.rglob(f"{run_id}/{MANIFEST_NAME}"))
    assert len(found) == 1
    return json.loads(found[0].read_text())


def _haadf_count(scope) -> int:
    return len([kw for name, kw in scope.calls if name == "acquire_haadf"])


def _blanks(scope) -> list[bool]:
    return [kw["on"] for name, kw in scope.calls if name == "set_beam_blanked"]


class TestHoldParameters:
    def test_hold_angles_are_an_optional_list_of_degrees(self):
        assert validate_params("tilt_series", dict(SERIES)) is None
        assert validate_params(
            "tilt_series", dict(SERIES, hold_at_deg=[])) is None
        assert validate_params(
            "tilt_series", dict(SERIES, hold_at_deg=[0.0, 2])) is None

    @pytest.mark.parametrize("holds, fragment", [
        (0.0, "must be a list"),
        ([True], "finite numbers"),
        (["0"], "finite numbers"),
        ([float("nan")], "finite numbers"),
        ([ALPHA_DEG_RANGE[1] + 1.0], "must be between"),
        ([0.0] * (MAX_TILTS + 1), f"at most {MAX_TILTS}"),
    ])
    def test_bad_hold_angles_are_refused(self, holds, fragment):
        reason = validate_params("tilt_series", dict(SERIES, hold_at_deg=holds))
        assert reason is not None and fragment in reason

    def test_holds_resolve_to_the_nearest_ladder_angle_within_half_a_step(self):
        params = dict(SERIES, hold_at_deg=[0.4, 5.0, -2.9, 0.0])
        assert tilt_hold_indices(params) == [0, 1]
        assert tilt_hold_indices(dict(SERIES)) == []

    def test_a_hold_request_names_its_action(self):
        assert validate_params("tilt_hold", {"action": "hold"}) is None
        assert validate_params(
            "tilt_hold", {"action": "resume", "run_id": "run_1"}) is None
        assert validate_params("tilt_hold", {}) == "action is required"
        reason = validate_params("tilt_hold", {"action": "pause"})
        assert reason is not None and reason.startswith("action must be one of")
        reason = validate_params("tilt_hold", {"action": "hold", "run_id": " "})
        assert reason is not None and reason.startswith("run_id must be")


class TestHoldStaleFrames:
    def _holding_plane(self):
        plane = _plane()
        plane.claim(**PEN)
        plane.set_capabilities({"eds_point": True, "tilt_series": True})
        plane.set_tilt_series({"kind": "tilt_series", "status": "holding"})
        return plane

    def _point(self, plane, **kw):
        args = {"kind": "point_eds", "params": {"x_px": 4.0, "y_px": 4.0},
                "frame_id": 7, "latest_frame_id": 7,
                "latest_frame_age": STALE_AFTER + 30.0}
        args.update(kw)
        return _submit(plane, **args)

    def test_an_eds_point_on_the_hold_frame_skips_the_age_check(self):
        plane = self._holding_plane()
        assert plane.tilt_holding is True
        assert self._point(plane)[0] == 200

    def test_the_frame_id_must_still_match(self):
        plane = self._holding_plane()
        status, body = self._point(plane, latest_frame_id=9)
        assert status == 409 and "stale frame" in body["reason"]

    def test_only_the_hold_kinds_are_exempted(self):
        plane = self._holding_plane()
        status, body = _submit(
            plane, latest_frame_age=STALE_AFTER + 30.0)
        assert status == 409 and "stale frame" in body["reason"]

    def test_the_guard_returns_when_the_series_runs_again(self):
        plane = self._holding_plane()
        plane.set_tilt_series({"kind": "tilt_series", "status": "running"})
        assert plane.tilt_holding is False
        status, body = self._point(plane)
        assert status == 409 and "stale frame" in body["reason"]

    def test_kernel_loss_clears_the_exemption(self):
        plane = self._holding_plane()
        plane.mark_kernel_lost()
        assert plane.tilt_holding is False

    def test_a_hold_request_is_never_stale(self):
        plane = _plane()
        plane.claim(**PEN)
        plane.set_capabilities({"tilt_series": True})
        status, _body = _submit(
            plane, kind="tilt_hold", params={"action": "hold"},
            frame_id=None, latest_frame_id=None, latest_frame_age=None,
        )
        assert status == 200

    def test_a_holding_publication_sets_the_flag(self):
        pytest.importorskip("fastapi", reason="companion extra not installed")
        from nimbus.companion.server import _Hub, _handle

        hub = _Hub()
        state = {"kind": "tilt_series", "status": "holding", "i": 1, "n": 3}
        _handle(hub, [b"state", json.dumps(state).encode()])
        assert hub.control.tilt_holding is True
        _handle(hub, [b"state", json.dumps(dict(state, status="done")).encode()])
        assert hub.control.tilt_holding is False


class TestTiltHold:
    @pytest.fixture(autouse=True)
    def _archive_stack(self):
        pytest.importorskip("zarr", reason="the working store needs zarr>=3")
        pytest.importorskip("h5py")

    def test_a_planned_hold_parks_blanked_and_resumes(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([
            [], [],
            [_cmd(2, "acquire_frame"), _cmd(3, "move_stage_by", dx_m=1e-7)],
            [_hold(4, "hold")],
            [_hold(5, "resume")],
        ])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[0.0]), sample_id=ARCHIVE_SAMPLE)

        states = _series_states(view)
        run_id = states[0]["run_id"]
        assert states[0]["holds"] == [0.0]
        assert states[0]["hold_pending"] is False
        holding = [s for s in states if s["status"] == "holding"]
        assert holding
        assert all(s["i"] == 2 and s["n"] == 3 for s in holding)
        assert all(round(s["alpha_deg"], 6) == 0.0 for s in holding)
        assert all(s["allowed"] == list(TILT_HOLD_KINDS) for s in holding)
        assert all(s["hold_pending"] is False for s in holding)
        assert all(s["run_id"] == run_id for s in holding)
        assert states[-1]["status"] == "done" and states[-1]["i"] == 3

        assert link.results[0][:2] == ("cmd_2", "done")
        assert link.results[1:4] == [
            ("cmd_3", "rejected", fast_pause.TILT_HOLDING_REASON),
            ("cmd_4", "rejected", fast_pause.TILT_ALREADY_HOLDING_REASON),
            ("cmd_5", "done", "resuming after tilt 2/3"),
        ]
        assert link.results[-1][:2] == ("cmd_1", "done")
        assert not any(name == "move_stage_by" and kw.get("dx") == 1e-7
                       for name, kw in scope.calls)
        assert _haadf_count(scope) == 4
        assert _blanks(scope) == [True, True, False, True]
        assert _manifest(tmp_path, run_id)["complete"] is True

    def test_an_on_demand_hold_waits_for_the_next_tilt(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([
            [_hold(2, "hold")],
            [_hold(3, "resume")],
        ])
        _tilt_command(fast_pause, scope, view, link, tmp_path, dict(SERIES),
                      sample_id=ARCHIVE_SAMPLE)

        assert link.results[:2] == [
            ("cmd_2", "done", "will hold after tilt 1/3"),
            ("cmd_3", "done", "resuming after tilt 1/3"),
        ]
        states = _series_states(view)
        assert any(s["status"] == "running" and s["hold_pending"] is True
                   for s in states)
        holding = [s for s in states if s["status"] == "holding"]
        assert holding and all(s["i"] == 1 for s in holding)
        assert states[-1]["status"] == "done"
        assert _haadf_count(scope) == 3

    def test_an_abort_during_a_hold_ends_the_series(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([
            [], [],
            [_cmd(2, "abort_workflow"), _cmd(3, "acquire_frame")],
        ])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[0.0]), sample_id=ARCHIVE_SAMPLE)

        states = _series_states(view)
        run_id = states[0]["run_id"]
        assert link.results[:2] == [
            ("cmd_2", "done", "tilt series aborted at tilt 2/3"),
            ("cmd_3", "rejected", fast_pause.WORKFLOW_RUNNING_REASON),
        ]
        assert states[-1]["status"] == "aborted" and states[-1]["i"] == 2
        assert _haadf_count(scope) == 2
        assert _manifest(tmp_path, run_id)["complete"] is False

    def test_a_hold_on_the_last_angle_still_completes(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([[], [], [], [_hold(2, "resume")]])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[2.0]), sample_id=ARCHIVE_SAMPLE)

        states = _series_states(view)
        holding = [s for s in states if s["status"] == "holding"]
        assert holding and all(s["i"] == 3 for s in holding)
        assert states[-1]["status"] == "done" and states[-1]["i"] == 3
        assert link.results[0] == ("cmd_2", "done", "resuming after tilt 3/3")

    def test_an_abort_on_the_last_hold_keeps_the_finished_series(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([[], [], [], [_cmd(2, "abort_workflow")]])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[2.0]), sample_id=ARCHIVE_SAMPLE)

        states = _series_states(view)
        assert states[-1]["status"] == "done"
        assert _manifest(tmp_path, states[0]["run_id"])["complete"] is True

    def test_resume_without_a_hold_is_refused(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([[_hold(2, "resume")]])
        _tilt_command(fast_pause, scope, view, link, tmp_path, dict(SERIES),
                      sample_id=ARCHIVE_SAMPLE)

        assert link.results[0] == (
            "cmd_2", "rejected", fast_pause.TILT_NOT_HOLDING_REASON)
        assert _series_states(view)[-1]["status"] == "done"

    def test_a_request_for_another_run_is_refused(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([
            [], [],
            [_hold(2, "resume", run_id="run_other")],
            [_hold(3, "resume")],
        ])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[0.0]), sample_id=ARCHIVE_SAMPLE)

        cmd_id, status, reason = link.results[0]
        assert (cmd_id, status) == ("cmd_2", "rejected")
        assert "run_other" in reason and "this series is run" in reason
        assert link.results[1] == ("cmd_3", "done", "resuming after tilt 2/3")

    def test_the_hold_is_republished_as_a_heartbeat(
        self, fast_pause, instant_settle, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(fast_pause, "TEACH_REVIEW_HEARTBEAT_S", 0.0)
        scope, view = BlankingTiltScope(delay=0.0), _View()
        link = HoldRelay([[], [], [], [], [_hold(2, "resume")]])
        _tilt_command(fast_pause, scope, view, link, tmp_path,
                      dict(SERIES, hold_at_deg=[0.0]), sample_id=ARCHIVE_SAMPLE)

        holding = [s for s in _series_states(view) if s["status"] == "holding"]
        assert len(holding) >= 3

    def test_a_hold_request_outside_a_series_is_refused(
        self, fast_pause, tmp_path
    ):
        scope, link = TiltScope(delay=0.0), StubRelay()
        fast_pause._run_one(
            scope, _View(), link, _hold(1, "resume"),
            dwell=1e-6, shape=(32, 32), offset=(0.0, 0.0),
            caps=fast_pause.probe_capabilities(scope),
            state=fast_pause._LoopState(), data_root=tmp_path,
        )
        assert link.results[0] == (
            "cmd_1", "rejected", fast_pause.NO_WORKFLOW_REASON)


class FrameKeepingTiltScope(BlankingTiltScope):
    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.haadf_frames: list = []

    def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0), park_beam_at=None):
        frame = super().acquire_haadf(dwell, shape, offset, park_beam_at)
        self.haadf_frames.append(frame)
        return frame


class TestHoldFrame:
    @pytest.fixture(autouse=True)
    def _archive_stack(self):
        pytest.importorskip("zarr", reason="the working store needs zarr>=3")
        pytest.importorskip("h5py")

    def _series(self, module, scope, view, link, tmp_path, state, params):
        module._run_one(
            scope, view, link, _cmd(1, "tilt_series", **params),
            dwell=1e-6, shape=(32, 32), offset=(0.0, 0.0),
            caps=module.probe_capabilities(scope), state=state,
            data_root=tmp_path, sample_id=ARCHIVE_SAMPLE,
        )

    def test_eds_during_a_hold_aims_through_the_tilt_frame(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = FrameKeepingTiltScope(delay=0.0), _View()
        state = fast_pause._LoopState()
        link = HoldRelay([
            [], [],
            [_cmd(2, "point_eds", x_px=4.0, y_px=4.0)],
            [_hold(3, "resume")],
        ])
        self._series(fast_pause, scope, view, link, tmp_path, state,
                     dict(SERIES, hold_at_deg=[0.0]))

        assert link.results[0][:2] == ("cmd_2", "done")
        assert link.results[1] == ("cmd_3", "done", "resuming after tilt 2/3")
        assert any(name == "acquire_eds" for name, _kw in scope.calls)
        assert state.frame is scope.haadf_frames[1]

    def test_a_series_without_holds_leaves_the_kernel_frame_alone(
        self, fast_pause, instant_settle, tmp_path
    ):
        scope, view = FrameKeepingTiltScope(delay=0.0), _View()
        state = fast_pause._LoopState()
        self._series(fast_pause, scope, view, HoldRelay(), tmp_path, state,
                     dict(SERIES))

        assert state.frame is None

    def test_the_series_hands_each_saved_frame_out(
        self, instant_settle, tmp_path
    ):
        from nimbus.experiments.tomography import run_tracked_tilt_series

        scope = FrameKeepingTiltScope(delay=0.0)
        seen: list = []
        order: list[str] = []
        result = run_tracked_tilt_series(
            scope, sample_id=ARCHIVE_SAMPLE, tilt_steps_rad=[0.0, 0.01],
            dwell=1e-6, shape=(32, 32), use_live_scan=False, autofocus=False,
            data_root=str(tmp_path),
            on_frame=lambda i, frame: (seen.append((i, frame)),
                                       order.append("frame")),
            on_tilt=lambda _c, _a: order.append("tilt"),
        )

        assert [i for i, _f in seen] == [0, 1]
        assert [f for _i, f in seen] == [a.haadf for a in result.acquisitions]
        assert order == ["frame", "tilt", "frame", "tilt"]
