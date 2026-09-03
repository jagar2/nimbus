"""The three targeting commands, through the attend() loop.

``calibrate_targeting`` measures the two matrices, ``move_view_by`` drives the
stage in screen directions and ``shift_view_by`` deflects the probe in the
same ones. The fake scope here has a real linear optics model — its picture
moves when the stage or the beam does — so the sign chain is exercised rather
than restated.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from nimbus.companion import CompanionView
from nimbus.companion.attend import attend
from nimbus.companion.control import (
    CALIBRATE_NOTHING_ASKED_REASON,
    TARGETING_NEEDS_BEAM_REASON,
    TARGETING_NEEDS_STAGE_REASON,
    ControlPlane,
    cal_summary,
    validate_params,
)
from nimbus.microscopes.types import EDSSpectrum, HAADFFrame, StagePosition
from nimbus.workflows.beam_shift import BeamShiftCalibration
from nimbus.workflows.targeting import (
    StageCalibration,
    TargetingCalibration,
    instrument_id,
    targeting_path,
)

from .test_companion_relay import StubRelay, _cmd, _free_address
from .test_targeting_calibration import BEAM_MATRIX, PIXEL_M, STAGE_MATRIX, PhysicalScope

SHAPE = (32, 32)
FOV_M = 3.2e-8


@pytest.fixture(autouse=True)
def targeting_dir(tmp_path, monkeypatch):
    """No test reads the developer's own ~/.nimbus/targeting, and the optics
    settle is zeroed because this fake has nothing to ring."""
    import importlib

    monkeypatch.setenv("NIMBUS_TARGETING_DIR", str(tmp_path / "targeting"))
    monkeypatch.delenv("NIMBUS_MICROSCOPE_HOST", raising=False)
    monkeypatch.setattr(
        importlib.import_module("nimbus.companion.attend"),
        "CALIBRATE_BEAM_SETTLE_S",
        0.0,
    )
    return tmp_path / "targeting"


class TargetingScope(PhysicalScope):
    """The physical fake, dressed as a client the console can drive."""

    MODEL_NAME = "targeting-fake"

    def __init__(self, scan_rotation: float = 0.0) -> None:
        super().__init__()
        self.scan_rotation = float(scan_rotation)
        self.calls: list[tuple[str, dict]] = []

    def get_scan_rotation(self) -> float:
        return self.scan_rotation

    def get_instrument_state(self) -> dict[str, object]:
        return {"field_of_view": FOV_M}

    def get_stem_magnification(self) -> float:
        return 160000.0

    def set_stem_magnification(self, mag: float) -> float:
        return float(mag)

    def set_beam_blanked(self, blanked: bool) -> bool:
        return bool(blanked)

    def acquire_eds(self, beam_position, dwell, dispersion_index=None,
                    spot_size=None) -> EDSSpectrum:
        return EDSSpectrum(
            counts=np.arange(8, dtype=np.float32),
            dispersion_ev=10.0,
            offset_ev=0.0,
        )

    def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0, speed=None):
        self.calls.append(("move_stage_by", {"dx": dx, "dy": dy}))
        return super().move_stage_by(dx=dx, dy=dy, dz=dz, da=da, db=db, speed=speed)

    def add_beam_shift(self, dx, dy):
        self.calls.append(("add_beam_shift", {"dx": dx, "dy": dy}))
        return super().add_beam_shift(dx, dy)


class NoRotationScope(TargetingScope):
    """A client whose server predates the scan-rotation route."""

    get_scan_rotation = None


def _states(monkeypatch) -> list[dict]:
    seen: list[dict] = []
    monkeypatch.setattr(
        CompanionView, "publish_state",
        lambda self, kind, **fields: seen.append({"kind": kind, **fields}),
    )
    return seen


def _caps(monkeypatch) -> list[dict]:
    seen: list[dict] = []
    monkeypatch.setattr(
        CompanionView, "publish_capabilities",
        lambda self, caps: seen.append(dict(caps)),
    )
    return seen


def _run(scope, batches, monkeypatch=None, **kw):
    args = {
        "address": _free_address(),
        "relay": StubRelay(batches),
        "shape": SHAPE,
        "max_seconds": 0.6,
        "poll_wait": 0.0,
        "publish_stage": False,
    }
    args.update(kw)
    attend(scope, **args)
    return args["relay"]


def _matrix_calibration(
    stage_matrix=None, beam_matrix=None, rotation: float = 0.0
) -> TargetingCalibration:
    """A calibration with matrices chosen rather than measured, in the
    ``measure_actual_displacement`` frame — a stage matrix of ``-I`` is a scope
    whose content follows the stage one for one."""
    stage = None
    if stage_matrix is not None:
        A = np.asarray(stage_matrix, dtype=float)
        stage = StageCalibration(
            matrix_m_per_m=A,
            inv_m_per_m=np.linalg.inv(A),
            x_step_m=1e-8,
            y_step_m=1e-8,
            x_response_m=(float(A[0][0]) * 1e-8, float(A[1][0]) * 1e-8),
            y_response_m=(float(A[0][1]) * 1e-8, float(A[1][1]) * 1e-8),
            origin=(0.0, 0.0),
        )
    beam = None
    if beam_matrix is not None:
        M = np.asarray(beam_matrix, dtype=float)
        beam = BeamShiftCalibration(
            matrix_m_per_unit=M,
            inv_unit_per_m=np.linalg.inv(M),
            x_step=1e-6,
            y_step=1e-6,
            x_response_m=(float(M[0][0]) * 1e-6, float(M[1][0]) * 1e-6),
            y_response_m=(float(M[0][1]) * 1e-6, float(M[1][1]) * 1e-6),
            origin=(0.0, 0.0),
        )
    return TargetingCalibration(
        beam=beam,
        stage=stage,
        scan_rotation_rad=float(rotation),
        measured_at=1756000000.0,
        instrument=instrument_id(TargetingScope()),
    )


def _persist(calibration: TargetingCalibration) -> None:
    calibration.save(targeting_path(calibration.instrument))


class TestValidation:
    def test_the_flags_must_be_bools(self):
        assert validate_params("calibrate_targeting", {"beam": True}) is None
        assert validate_params("calibrate_targeting", {}) is None
        assert "beam must be true or false" in validate_params(
            "calibrate_targeting", {"beam": "yes"}
        )

    def test_asking_for_neither_half_is_refused_at_intake(self):
        assert validate_params(
            "calibrate_targeting", {"beam": False, "stage": False}
        ) == CALIBRATE_NOTHING_ASKED_REASON

    def test_a_view_move_needs_both_axes(self):
        assert validate_params("move_view_by", {"dx_m": 1e-9, "dy_m": 0.0}) is None
        assert validate_params("move_view_by", {"dx_m": 1e-9}) == "dy_m is required"
        assert validate_params("shift_view_by", {"dy_m": 1e-9}) == "dx_m is required"

    def test_a_view_move_is_a_number_or_nothing(self):
        assert "dx_m must be a finite number" in validate_params(
            "shift_view_by", {"dx_m": "left", "dy_m": 0.0}
        )

    def test_the_new_kinds_are_queueable(self):
        plane = ControlPlane()
        plane.kernel_attached = True
        plane.claim(holder="Cedric", kind="web", reason="calibrating")
        for kind in ("move_view_by", "shift_view_by", "calibrate_targeting"):
            params = (
                {} if kind == "calibrate_targeting"
                else {"dx_m": 1e-9, "dy_m": 0.0}
            )
            status, body = plane.submit(
                kind, params, 7, latest_frame_id=7, latest_frame_age=1.0
            )
            assert status == 200, (kind, body)

    def test_calibrating_is_not_blocked_by_a_stale_view(self):
        """The exemption acquire_frame has: an operator reaches for this
        precisely when the picture on screen has aged out."""
        plane = ControlPlane()
        plane.kernel_attached = True
        plane.claim(holder="Cedric", kind="web", reason="calibrating")
        status, _body = plane.submit(
            "calibrate_targeting", {}, 7,
            latest_frame_id=9, latest_frame_age=900.0,
        )
        assert status == 200

    def test_a_view_move_is_not_exempt_from_staleness(self):
        plane = ControlPlane()
        plane.kernel_attached = True
        plane.claim(holder="Cedric", kind="web", reason="calibrating")
        status, body = plane.submit(
            "move_view_by", {"dx_m": 1e-9, "dy_m": 0.0}, 7,
            latest_frame_id=9, latest_frame_age=1.0,
        )
        assert status == 409
        assert "stale frame" in body["reason"]


class TestCalibrateCommand:
    def test_it_publishes_running_then_done_and_persists(
        self, monkeypatch, targeting_dir
    ):
        states = _states(monkeypatch)
        scope = TargetingScope()
        relay = _run(scope, [[_cmd(1, "calibrate_targeting", beam=True, stage=True)]])

        assert relay.results[0][1] == "done"
        runs = [s for s in states if s["kind"] == "calibration"]
        stages = [s.get("stage") for s in runs if s["status"] == "running"]
        assert stages == ["beam", "stage"]
        done = [s for s in runs if s["status"] == "done"][-1]
        assert "beam shift and stage" in done["reason"]
        assert done["beam"] is not None and done["stage_matrix"] is not None

        path = targeting_dir / f"{instrument_id(scope)}.json"
        assert path.exists()
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert np.allclose(
            saved["stage"]["matrix_m_per_m"], -STAGE_MATRIX, atol=0.05
        )
        assert np.allclose(
            saved["beam"]["matrix_m_per_unit"], -BEAM_MATRIX, rtol=0.05
        )

    def test_the_published_summaries_survive_the_companion_sanitiser(
        self, monkeypatch
    ):
        states = _states(monkeypatch)
        _run(TargetingScope(), [[_cmd(1, "calibrate_targeting")]])
        done = [
            s for s in states
            if s["kind"] == "calibration" and s["status"] == "done"
        ][-1]
        plane = ControlPlane()
        plane.set_calibration(done)
        assert plane.snapshot()["calibration"]["beam"] is not None
        assert plane.snapshot()["calibration"]["stage"] is not None
        assert cal_summary(done["beam"])["step"] > 0.0

    def test_both_capabilities_flip(self, monkeypatch):
        caps = _caps(monkeypatch)
        _run(TargetingScope(), [[_cmd(1, "calibrate_targeting")]])
        assert caps[0]["beam_calibrated"] is False
        assert caps[0]["stage_calibrated"] is False
        assert caps[-1]["beam_calibrated"] is True
        assert caps[-1]["stage_calibrated"] is True

    def test_one_half_leaves_the_other_uncalibrated(self, monkeypatch):
        caps = _caps(monkeypatch)
        _run(
            TargetingScope(),
            [[_cmd(1, "calibrate_targeting", beam=False, stage=True)]],
        )
        assert caps[-1]["stage_calibrated"] is True
        assert caps[-1]["beam_calibrated"] is False

    def test_a_second_half_keeps_the_first(self, monkeypatch, targeting_dir):
        scope = TargetingScope()
        _run(scope, [
            [_cmd(1, "calibrate_targeting", beam=True, stage=False)],
            [_cmd(2, "calibrate_targeting", beam=False, stage=True)],
        ])
        saved = json.loads(
            (targeting_dir / f"{instrument_id(scope)}.json").read_text("utf-8")
        )
        assert saved["beam"] is not None and saved["stage"] is not None

    def test_the_scan_rotation_it_was_measured_at_is_stored(
        self, monkeypatch, targeting_dir
    ):
        scope = TargetingScope(scan_rotation=-0.145)
        _run(scope, [[_cmd(1, "calibrate_targeting")]])
        saved = json.loads(
            (targeting_dir / f"{instrument_id(scope)}.json").read_text("utf-8")
        )
        assert saved["scan_rotation_rad"] == pytest.approx(-0.145)

    def test_an_unreadable_rotation_is_said_out_loud(self, monkeypatch):
        states = _states(monkeypatch)
        _run(NoRotationScope(), [[_cmd(1, "calibrate_targeting")]])
        done = [
            s for s in states
            if s["kind"] == "calibration" and s["status"] == "done"
        ][-1]
        assert "scan rotation could not be read" in done["reason"]

    def test_a_scope_whose_picture_never_moves_errors_and_says_so(
        self, monkeypatch
    ):
        class FrozenScope(TargetingScope):
            def content_m(self):
                return (0.0, 0.0)

        states = _states(monkeypatch)
        relay = _run(FrozenScope(), [[_cmd(1, "calibrate_targeting")]])
        assert relay.results[0][1] == "error"
        error = [
            s for s in states
            if s["kind"] == "calibration" and s["status"] == "error"
        ][-1]
        assert "nothing was measured" in error["reason"]

    def test_a_scope_with_no_field_of_view_is_refused(self):
        class BlindScope(TargetingScope):
            def get_instrument_state(self):
                return {"field_of_view": None}

        relay = _run(BlindScope(), [[_cmd(1, "calibrate_targeting")]])
        assert relay.results[0][1] == "rejected"
        assert "field of view" in relay.results[0][2]

    def test_the_busy_declaration_sizes_the_leash(self, monkeypatch):
        states = _states(monkeypatch)
        _run(TargetingScope(), [[_cmd(1, "calibrate_targeting")]])
        busy = [
            s for s in states
            if s["kind"] == "busy" and s.get("command") == "calibrate_targeting"
        ]
        assert busy and busy[0]["expected_s"] == 40.0


class TestMoveViewBy:
    def test_it_solves_the_stage_move_through_the_matrix(self, monkeypatch):
        """A of -2 and -4 in the measured frame means content follows the
        stage by +2 and +4, so (4, 8) nm of content is a (2, 2) nm move."""
        _persist(_matrix_calibration(stage_matrix=[[-2.0, 0.0], [0.0, -4.0]]))
        scope = TargetingScope()
        relay = _run(
            scope, [[_cmd(1, "move_view_by", dx_m=4e-9, dy_m=8e-9)]]
        )
        assert relay.results[0][1] == "done"
        moves = [kw for name, kw in scope.calls if name == "move_stage_by"]
        assert moves[0]["dx"] == pytest.approx(2e-9)
        assert moves[0]["dy"] == pytest.approx(2e-9)

    def test_the_content_really_goes_where_the_screen_asked(self, monkeypatch):
        """End to end against the optics model, with the matrix measured
        rather than written down."""
        scope = TargetingScope()
        _run(scope, [
            [_cmd(1, "calibrate_targeting", beam=False, stage=True)],
            [_cmd(2, "move_view_by", dx_m=5e-9, dy_m=-3e-9)],
        ])
        moved_x, moved_y = scope.content_m()
        assert moved_x == pytest.approx(5e-9, abs=0.3 * PIXEL_M)
        assert moved_y == pytest.approx(-3e-9, abs=0.3 * PIXEL_M)

    def test_it_is_refused_without_a_stage_calibration(self, monkeypatch):
        scope = TargetingScope()
        relay = _run(scope, [[_cmd(1, "move_view_by", dx_m=1e-9, dy_m=0.0)]])
        assert relay.results[0] == ("cmd_1", "rejected", TARGETING_NEEDS_STAGE_REASON)
        assert not [c for c in scope.calls if c[0] == "move_stage_by"]

    def test_a_beam_only_calibration_does_not_arm_the_pad(self, monkeypatch):
        _persist(_matrix_calibration(beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]]))
        relay = _run(
            TargetingScope(), [[_cmd(1, "move_view_by", dx_m=1e-9, dy_m=0.0)]]
        )
        assert relay.results[0][2] == TARGETING_NEEDS_STAGE_REASON

    def test_the_current_scan_rotation_turns_the_screen(self, monkeypatch):
        """Measured at 0 and driven at +90 degrees: a (+d, 0) request on the
        turned screen is the (0, -d) one unturned, so with A = -I the stage
        goes (0, -d)."""
        _persist(_matrix_calibration(stage_matrix=[[-1.0, 0.0], [0.0, -1.0]]))
        scope = TargetingScope(scan_rotation=math.pi / 2.0)
        _run(scope, [[_cmd(1, "move_view_by", dx_m=4e-9, dy_m=0.0)]])
        moves = [kw for name, kw in scope.calls if name == "move_stage_by"]
        assert moves[0]["dx"] == pytest.approx(0.0, abs=1e-20)
        assert moves[0]["dy"] == pytest.approx(-4e-9)

    def test_the_reference_rotation_is_what_it_is_measured_from(self, monkeypatch):
        """The same quarter turn, as a difference rather than an absolute."""
        _persist(
            _matrix_calibration(
                stage_matrix=[[-1.0, 0.0], [0.0, -1.0]], rotation=0.3
            )
        )
        scope = TargetingScope(scan_rotation=0.3 + math.pi / 2.0)
        _run(scope, [[_cmd(1, "move_view_by", dx_m=4e-9, dy_m=0.0)]])
        moves = [kw for name, kw in scope.calls if name == "move_stage_by"]
        assert moves[0]["dy"] == pytest.approx(-4e-9)

    def test_an_unreadable_rotation_drives_unrotated_and_says_so(self, monkeypatch):
        _persist(_matrix_calibration(stage_matrix=[[-1.0, 0.0], [0.0, -1.0]]))
        scope = NoRotationScope()
        relay = _run(scope, [[_cmd(1, "move_view_by", dx_m=4e-9, dy_m=0.0)]])
        assert relay.results[0][1] == "done"
        assert "scan rotation could not be read" in relay.results[0][2]
        moves = [kw for name, kw in scope.calls if name == "move_stage_by"]
        assert moves[0]["dx"] == pytest.approx(4e-9)


class TestShiftViewBy:
    def test_it_solves_the_deflection_through_the_beam_matrix(self, monkeypatch):
        """M of -1e-3 measured metres per unit means content follows the
        shift by +1e-3, so 2 nm of content is 2e-6 native units."""
        _persist(_matrix_calibration(beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]]))
        scope = TargetingScope()
        relay = _run(scope, [[_cmd(1, "shift_view_by", dx_m=2e-9, dy_m=0.0)]])
        assert relay.results[0][1] == "done"
        shifts = [kw for name, kw in scope.calls if name == "add_beam_shift"]
        assert shifts[0]["dx"] == pytest.approx(2e-6)
        assert shifts[0]["dy"] == pytest.approx(0.0, abs=1e-20)

    def test_the_content_really_goes_where_the_screen_asked(self, monkeypatch):
        scope = TargetingScope()
        _run(scope, [
            [_cmd(1, "calibrate_targeting", beam=True, stage=False)],
            [_cmd(2, "shift_view_by", dx_m=-4e-9, dy_m=6e-9)],
        ])
        moved_x, moved_y = scope.content_m()
        assert moved_x == pytest.approx(-4e-9, abs=0.3 * PIXEL_M)
        assert moved_y == pytest.approx(6e-9, abs=0.3 * PIXEL_M)

    def test_it_is_refused_without_a_beam_calibration(self, monkeypatch):
        _persist(_matrix_calibration(stage_matrix=[[-1.0, 0.0], [0.0, -1.0]]))
        scope = TargetingScope()
        relay = _run(scope, [[_cmd(1, "shift_view_by", dx_m=1e-9, dy_m=0.0)]])
        assert relay.results[0] == ("cmd_1", "rejected", TARGETING_NEEDS_BEAM_REASON)
        assert not [c for c in scope.calls if c[0] == "add_beam_shift"]

    def test_the_raw_beam_shift_is_untouched_by_all_this(self, monkeypatch):
        scope = TargetingScope()
        _run(scope, [[_cmd(1, "add_beam_shift", dx_m=3e-9, dy_m=0.0)]])
        shifts = [kw for name, kw in scope.calls if name == "add_beam_shift"]
        assert shifts[0]["dx"] == pytest.approx(3e-9)


class TestSessionCalibration:
    def test_a_persisted_pair_is_loaded_at_start(self, monkeypatch):
        _persist(
            _matrix_calibration(
                stage_matrix=[[-1.0, 0.0], [0.0, -1.0]],
                beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]],
            )
        )
        caps = _caps(monkeypatch)
        states = _states(monkeypatch)
        _run(TargetingScope(), [])
        assert caps[0]["beam_calibrated"] is True
        assert caps[0]["stage_calibrated"] is True
        opening = [s for s in states if s["kind"] == "calibration"][0]
        assert opening["beam"]["step"] == pytest.approx(1e-6)
        assert opening["stage_matrix"]["matrix"][0][0] == pytest.approx(-1.0)

    def test_an_uncalibrated_session_says_so_at_start(self, monkeypatch):
        caps = _caps(monkeypatch)
        states = _states(monkeypatch)
        _run(TargetingScope(), [])
        assert caps[0]["beam_calibrated"] is False
        assert caps[0]["stage_calibrated"] is False
        opening = [s for s in states if s["kind"] == "calibration"][0]
        assert opening["beam"] is None and opening["stage_matrix"] is None

    def test_an_unreadable_file_is_not_a_failed_session(self, monkeypatch, targeting_dir):
        targeting_dir.mkdir(parents=True, exist_ok=True)
        (targeting_dir / f"{instrument_id(TargetingScope())}.json").write_text(
            "{not json", encoding="utf-8"
        )
        caps = _caps(monkeypatch)
        _run(TargetingScope(), [])
        assert caps[0]["beam_calibrated"] is False

    def test_the_legacy_calibration_argument_still_arms_the_beam(self, monkeypatch):
        caps = _caps(monkeypatch)
        legacy = _matrix_calibration(
            beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]]
        ).beam
        scope = TargetingScope()
        relay = _run(
            scope,
            [[_cmd(1, "shift_view_by", dx_m=2e-9, dy_m=0.0)]],
            calibration=legacy,
        )
        assert caps[0]["beam_calibrated"] is True
        assert caps[0]["stage_calibrated"] is False
        assert relay.results[0][1] == "done"
        shifts = [kw for name, kw in scope.calls if name == "add_beam_shift"]
        assert shifts[0]["dx"] == pytest.approx(2e-6)

    def test_the_legacy_argument_beats_a_persisted_file(self, monkeypatch):
        _persist(
            _matrix_calibration(
                stage_matrix=[[-1.0, 0.0], [0.0, -1.0]],
                beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]],
            )
        )
        caps = _caps(monkeypatch)
        legacy = _matrix_calibration(
            beam_matrix=[[-2e-3, 0.0], [0.0, -2e-3]]
        ).beam
        _run(TargetingScope(), [], calibration=legacy)
        assert caps[0]["stage_calibrated"] is False


class TestExistingConsumers:
    def _capture(self, monkeypatch):
        import importlib

        module = importlib.import_module("nimbus.companion.attend")
        seen: list = []

        def _fake(microscope, view, params, **kw):
            seen.append(kw.get("calibration"))
            return "done", "captured"

        monkeypatch.setattr(module, "_roi_study_on_request", _fake)
        return seen

    def test_the_roi_study_is_handed_the_beam_matrix(self, monkeypatch):
        _persist(_matrix_calibration(beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]]))
        seen = self._capture(monkeypatch)
        _run(
            TargetingScope(),
            [[_cmd(1, "roi_study", x_px=[4.0], y_px=[4.0])]],
        )
        assert seen and isinstance(seen[0], BeamShiftCalibration)
        assert np.allclose(
            seen[0].matrix_m_per_unit, [[-1e-3, 0.0], [0.0, -1e-3]]
        )

    def test_the_study_gets_it_rotated_into_the_current_scan(self, monkeypatch):
        _persist(_matrix_calibration(beam_matrix=[[-1e-3, 0.0], [0.0, -1e-3]]))
        seen = self._capture(monkeypatch)
        _run(
            TargetingScope(scan_rotation=math.pi / 2.0),
            [[_cmd(1, "roi_study", x_px=[4.0], y_px=[4.0])]],
        )
        assert np.allclose(
            seen[0].matrix_m_per_unit, [[0.0, 1e-3], [-1e-3, 0.0]], atol=1e-18
        )

    def test_an_uncalibrated_session_hands_it_nothing(self, monkeypatch):
        seen = self._capture(monkeypatch)
        _run(TargetingScope(), [[_cmd(1, "roi_study", x_px=[4.0], y_px=[4.0])]])
        assert seen == [None]
