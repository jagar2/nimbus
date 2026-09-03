"""Stage/beam targeting calibration: signs, rotation, persistence, id.

The sign tests are the load-bearing ones. Every matrix here is measured
through ``displacement_between``, which reports the *negative* of the physical
content motion, so the fake scope in this file moves real content in real
frames and the correlation is actually run over them — a mocked displacement
would only prove the algebra agrees with itself.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from nimbus.microscopes.types import HAADFFrame, StagePosition
from nimbus.workflows.beam_shift import calibrate_beam_shift
from nimbus.workflows.stage_alignment import displacement_between
from nimbus.workflows.targeting import (
    SCAN_ROTATION_SIGN,
    StageCalibration,
    TargetingCalibration,
    calibrate_stage,
    content_move_to_beam_shift,
    content_move_to_stage,
    instrument_id,
    rotated_for,
    stage_move_for_image_displacement,
    summary,
    targeting_path,
)

PIXEL_M = 1e-9
SHAPE = (64, 64)

STAGE_MATRIX = np.array([[0.8, 0.2], [-0.3, 1.1]], dtype=float)
BEAM_MATRIX = np.array([[1.5e-3, 4.0e-4], [-2.0e-4, 1.2e-3]], dtype=float)

FEATURES = ((0.30, 0.25), (0.70, 0.55), (0.45, 0.80))


class PhysicalScope:
    """A scope whose picture really moves: ``content_shift = STAGE_MATRIX @
    stage_delta + BEAM_MATRIX @ beam_delta``, in screen metres, ``+x`` right
    and ``+y`` down — the physical direction the features travel."""

    MODEL_NAME = "fake"

    def __init__(self) -> None:
        self.position = StagePosition(0.0, 0.0, 0.0, 0.0, 0.0)
        self.beam = {"X": 0.0, "Y": 0.0}
        self.frames = 0

    def content_m(self) -> tuple[float, float]:
        stage = STAGE_MATRIX @ np.array(
            [float(self.position.x), float(self.position.y)]
        )
        beam = BEAM_MATRIX @ np.array([self.beam["X"], self.beam["Y"]])
        return float(stage[0] + beam[0]), float(stage[1] + beam[1])

    def acquire_haadf(self, dwell, shape=SHAPE, offset=(0.0, 0.0), park_beam_at=None):
        self.frames += 1
        rows, cols = (int(n) for n in shape)
        dx_m, dy_m = self.content_m()
        grid_r, grid_c = np.ogrid[:rows, :cols]
        image = np.zeros((rows, cols), dtype=np.float64)
        for frac_r, frac_c in FEATURES:
            row = frac_r * rows + dy_m / PIXEL_M
            col = frac_c * cols + dx_m / PIXEL_M
            d_row = (grid_r - row + rows / 2.0) % rows - rows / 2.0
            d_col = (grid_c - col + cols / 2.0) % cols - cols / 2.0
            image += np.exp(-((d_row ** 2 + d_col ** 2) / 8.0))
        return HAADFFrame(
            image=image.astype(np.float32), pixel_size_m=PIXEL_M, unit="m"
        )

    def get_stage_position(self) -> StagePosition:
        return self.position

    def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0, speed=None):
        p = self.position
        self.position = StagePosition(
            p.x + dx, p.y + dy, p.z + dz, p.alpha + da, p.beta + db
        )
        return self.position

    def get_beam_shift(self) -> dict[str, float]:
        return dict(self.beam)

    def set_beam_shift(self, x, y) -> dict[str, float]:
        self.beam = {"X": float(x), "Y": float(y)}
        return dict(self.beam)

    def add_beam_shift(self, dx, dy) -> dict[str, float]:
        self.beam["X"] += float(dx)
        self.beam["Y"] += float(dy)
        return dict(self.beam)

    def get_scan_rotation(self) -> float:
        return 0.0


class DriftingScope(PhysicalScope):
    """A stage that leaves a fixed residual behind every move."""

    def __init__(self, hysteresis_m: float) -> None:
        super().__init__()
        self.hysteresis_m = float(hysteresis_m)

    def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0, speed=None):
        return super().move_stage_by(
            dx=dx + self.hysteresis_m, dy=dy, dz=dz, da=da, db=db, speed=speed
        )


def _stage_calibration(scope=None) -> StageCalibration:
    return calibrate_stage(
        scope or PhysicalScope(),
        dwell=1e-6,
        shape=SHAPE,
        x_step_m=8e-9,
        y_step_m=8e-9,
        upsample_factor=50,
    )


def _beam_calibration(scope=None):
    return calibrate_beam_shift(
        scope or PhysicalScope(),
        dwell=1e-6,
        shape=SHAPE,
        x_step=6e-6,
        y_step=6e-6,
        upsample_factor=50,
    )


class TestTheMeasuredFrame:
    def test_displacement_between_negates_the_content_motion(self):
        """The convention every matrix here is expressed in, pinned against
        the function itself rather than restated from its docstring."""
        scope = PhysicalScope()
        reference = scope.acquire_haadf(1e-6)
        scope.beam = {"X": 4e-6, "Y": 0.0}
        moved_x, moved_y = scope.content_m()
        dx_m, dy_m = displacement_between(
            reference, scope.acquire_haadf(1e-6), upsample_factor=50
        )
        assert dx_m == pytest.approx(-moved_x, abs=0.2 * PIXEL_M)
        assert dy_m == pytest.approx(-moved_y, abs=0.2 * PIXEL_M)

    def test_the_stage_matrix_is_the_negated_physical_response(self):
        calibration = _stage_calibration()
        assert np.allclose(
            calibration.matrix_m_per_m, -STAGE_MATRIX, atol=0.05
        )


class TestCalibrateStage:
    def test_it_returns_the_stage_to_where_it_started(self):
        scope = PhysicalScope()
        _stage_calibration(scope)
        assert scope.position.x == pytest.approx(0.0, abs=1e-15)
        assert scope.position.y == pytest.approx(0.0, abs=1e-15)

    def test_a_stage_that_does_not_come_home_is_reported_not_raised(self):
        scope = DriftingScope(hysteresis_m=4e-9)
        calibration = _stage_calibration(scope)
        assert calibration.note is not None
        assert "did not return" in calibration.note
        assert calibration.return_residual_m[0] > 0.0

    def test_a_stage_that_does_not_move_the_picture_is_refused(self):
        class DeafScope(PhysicalScope):
            def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0,
                              speed=None):
                return self.position

        with pytest.raises(ValueError, match="singular"):
            _stage_calibration(DeafScope())

    def test_it_refuses_a_microscope_that_cannot_move_or_image(self):
        class Blind:
            def get_stage_position(self):
                return StagePosition(0.0, 0.0, 0.0, 0.0, 0.0)

        with pytest.raises(TypeError):
            _stage_calibration(Blind())


class TestSolvers:
    def test_stage_move_adds_to_the_measured_displacement(self):
        calibration = _stage_calibration()
        want = (3e-9, -2e-9)
        moved = calibration.matrix_m_per_m @ np.array(
            stage_move_for_image_displacement(calibration, *want)
        )
        assert moved == pytest.approx(np.array(want))

    def test_content_move_to_stage_moves_the_content_that_way(self):
        """The whole sign chain, physically: ask for content to go
        down-right, drive what comes back, correlate the two real frames."""
        scope = PhysicalScope()
        calibration = _stage_calibration(scope)
        reference = scope.acquire_haadf(1e-6)
        want = (5e-9, 3e-9)
        dx, dy = content_move_to_stage(calibration, *want)
        scope.move_stage_by(dx=dx, dy=dy)
        moved_x, moved_y = scope.content_m()
        assert moved_x == pytest.approx(want[0], abs=0.2 * PIXEL_M)
        assert moved_y == pytest.approx(want[1], abs=0.2 * PIXEL_M)
        measured = displacement_between(
            reference, scope.acquire_haadf(1e-6), upsample_factor=50
        )
        assert measured[0] == pytest.approx(-want[0], abs=0.2 * PIXEL_M)
        assert measured[1] == pytest.approx(-want[1], abs=0.2 * PIXEL_M)

    def test_content_move_to_beam_shift_moves_the_content_that_way(self):
        scope = PhysicalScope()
        calibration = _beam_calibration(scope)
        want = (-4e-9, 6e-9)
        dx, dy = content_move_to_beam_shift(calibration, *want)
        scope.add_beam_shift(dx, dy)
        moved_x, moved_y = scope.content_m()
        assert moved_x == pytest.approx(want[0], abs=0.2 * PIXEL_M)
        assert moved_y == pytest.approx(want[1], abs=0.2 * PIXEL_M)

    def test_the_two_solvers_are_exact_negatives_of_each_other(self):
        calibration = _stage_calibration()
        forward = stage_move_for_image_displacement(calibration, 7e-9, -1e-9)
        content = content_move_to_stage(calibration, 7e-9, -1e-9)
        assert content == pytest.approx((-forward[0], -forward[1]))


class TestRotation:
    def _at(self, rotation: float) -> TargetingCalibration:
        return TargetingCalibration(
            beam=_beam_calibration(),
            stage=_stage_calibration(),
            scan_rotation_rad=rotation,
            measured_at=1.0,
            instrument="fake",
        )

    def test_a_quarter_turn_sends_the_x_response_onto_y(self):
        matrix = np.array([[1.0, 0.0], [0.0, 1.0]])
        calibration = TargetingCalibration(
            stage=StageCalibration(
                matrix_m_per_m=matrix,
                inv_m_per_m=np.linalg.inv(matrix),
                x_step_m=1.0,
                y_step_m=1.0,
                x_response_m=(1.0, 0.0),
                y_response_m=(0.0, 1.0),
                origin=(0.0, 0.0),
            ),
            scan_rotation_rad=0.0,
        )
        turned = rotated_for(calibration, SCAN_ROTATION_SIGN * math.pi / 2.0)
        assert turned.stage.x_response_m == pytest.approx((0.0, 1.0), abs=1e-12)
        assert np.allclose(
            turned.stage.matrix_m_per_m, [[0.0, -1.0], [1.0, 0.0]], atol=1e-12
        )

    def test_no_change_in_rotation_changes_nothing(self):
        calibration = self._at(0.3)
        assert rotated_for(calibration, 0.3) is calibration

    def test_the_reference_rotation_is_what_is_subtracted(self):
        """Measured at 0.3 and used at 0.3 + pi/2 is the quarter turn that
        measuring at 0 and using at pi/2 is."""
        base = self._at(0.0)
        offset = self._at(0.3)
        turn = SCAN_ROTATION_SIGN * math.pi / 2.0
        assert np.allclose(
            rotated_for(base, turn).stage.matrix_m_per_m,
            rotated_for(offset, 0.3 + turn).stage.matrix_m_per_m,
        )

    def test_both_halves_and_the_responses_turn_together(self):
        calibration = self._at(0.0)
        turned = rotated_for(calibration, 0.4)
        for part, before in (
            (turned.beam, calibration.beam),
            (turned.stage, calibration.stage),
        ):
            assert not np.allclose(
                _matrix_of(part), _matrix_of(before), atol=1e-18
            )
            assert part.x_response_m != before.x_response_m
        assert turned.scan_rotation_rad == pytest.approx(0.4)
        assert turned.measured_at == calibration.measured_at

    def test_the_inverse_stays_the_inverse(self):
        turned = rotated_for(self._at(0.0), 0.7)
        assert np.allclose(
            turned.stage.matrix_m_per_m @ turned.stage.inv_m_per_m, np.eye(2)
        )
        assert np.allclose(
            turned.beam.matrix_m_per_unit @ turned.beam.inv_unit_per_m, np.eye(2)
        )

    def test_rotating_a_solved_move_is_the_same_as_rotating_the_screen(self):
        """A direction expressed at the new rotation solves to the same
        physical move the un-rotated one did at the old."""
        calibration = self._at(0.0)
        theta = SCAN_ROTATION_SIGN * 0.6
        R = np.array(
            [
                [math.cos(theta), -math.sin(theta)],
                [math.sin(theta), math.cos(theta)],
            ]
        )
        want = np.array([5e-9, -2e-9])
        turned = rotated_for(calibration, 0.6)
        assert content_move_to_stage(
            turned.stage, *(R @ want)
        ) == pytest.approx(content_move_to_stage(calibration.stage, *want))


def _matrix_of(part):
    matrix = getattr(part, "matrix_m_per_m", None)
    return matrix if matrix is not None else part.matrix_m_per_unit


class TestPersistence:
    def _pair(self) -> TargetingCalibration:
        return TargetingCalibration(
            beam=_beam_calibration(),
            stage=_stage_calibration(),
            scan_rotation_rad=-0.145,
            measured_at=1756000000.0,
            instrument="talos-9963353",
        )

    def test_a_round_trip_preserves_every_number(self, tmp_path):
        original = self._pair()
        path = original.save(tmp_path / "talos.json")
        back = TargetingCalibration.load(path)
        assert back.instrument == original.instrument
        assert back.scan_rotation_rad == pytest.approx(original.scan_rotation_rad)
        assert back.measured_at == pytest.approx(original.measured_at)
        assert np.allclose(
            back.stage.matrix_m_per_m, original.stage.matrix_m_per_m
        )
        assert np.allclose(
            back.beam.matrix_m_per_unit, original.beam.matrix_m_per_unit
        )
        assert back.stage.x_response_m == pytest.approx(
            original.stage.x_response_m
        )
        assert back.beam.origin == pytest.approx(original.beam.origin)

    def test_a_missing_half_round_trips_as_missing(self, tmp_path):
        original = TargetingCalibration(
            beam=_beam_calibration(), stage=None, instrument="one-half"
        )
        back = TargetingCalibration.load(original.save(tmp_path / "half.json"))
        assert back.stage is None
        assert back.beam is not None

    def test_the_file_is_plain_json(self, tmp_path):
        path = self._pair().save(tmp_path / "talos.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == 1
        assert len(data["stage"]["matrix_m_per_m"]) == 2

    def test_rubbish_is_refused_rather_than_half_loaded(self):
        with pytest.raises(ValueError):
            TargetingCalibration.from_json("not an object")
        with pytest.raises(ValueError):
            TargetingCalibration.from_json({"stage": {"x_step_m": 1.0}})

    def test_the_default_path_follows_the_env_override(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIMBUS_TARGETING_DIR", str(tmp_path))
        assert targeting_path("talos-9963353") == tmp_path / "talos-9963353.json"
        saved = self._pair().save()
        assert saved == tmp_path / "talos-9963353.json"
        assert saved.exists()

    def test_the_default_path_is_under_the_home_directory(self, monkeypatch):
        monkeypatch.delenv("NIMBUS_TARGETING_DIR", raising=False)
        path = targeting_path("mock")
        assert path.name == "mock.json"
        assert path.parent.name == "targeting"


class TestInstrumentId:
    def test_model_and_host_when_there_is_no_serial(self, monkeypatch):
        monkeypatch.setenv("NIMBUS_MICROSCOPE_HOST", "192.168.10.1")
        assert instrument_id(PhysicalScope()) == "fake-192.168.10.1"

    def test_a_serial_beats_the_host(self, monkeypatch):
        monkeypatch.setenv("NIMBUS_MICROSCOPE_HOST", "192.168.10.1")
        scope = PhysicalScope()
        scope.serial_number = "9963353"
        assert instrument_id(scope) == "fake-9963353"

    def test_the_model_alone_when_nothing_else_is_known(self, monkeypatch):
        monkeypatch.delenv("NIMBUS_MICROSCOPE_HOST", raising=False)
        assert instrument_id(PhysicalScope()) == "fake"

    def test_an_unknown_client_still_gets_a_usable_name(self, monkeypatch):
        monkeypatch.delenv("NIMBUS_MICROSCOPE_HOST", raising=False)
        assert instrument_id(object()) == "unknown"

    def test_the_id_is_safe_to_put_in_a_filename(self, monkeypatch):
        monkeypatch.setenv("NIMBUS_MICROSCOPE_HOST", "../../etc/passwd")
        scope = PhysicalScope()
        scope.MODEL_NAME = "Talos F200i G1.1"
        name = instrument_id(scope)
        assert "/" not in name and "\\" not in name
        assert not name.startswith(".")
        assert name == "talos-f200i-g1.1-etc-passwd"


class TestSummary:
    def test_it_carries_the_wire_fields(self):
        calibration = _stage_calibration()
        wire = summary(calibration, -0.145, 1756000000.0)
        assert set(wire) == {
            "at", "step", "x_response_m", "y_response_m", "matrix",
            "scan_rotation_rad",
        }
        assert wire["at"] == 1756000000.0
        assert wire["step"] == pytest.approx(8e-9)
        assert wire["scan_rotation_rad"] == pytest.approx(-0.145)
        assert wire["x_response_m"] == pytest.approx(
            list(calibration.x_response_m)
        )
        assert wire["matrix"][0][0] == pytest.approx(
            calibration.matrix_m_per_m[0][0]
        )

    def test_the_columns_are_the_x_and_y_responses(self):
        calibration = _stage_calibration()
        wire = summary(calibration, 0.0)
        column_x = [row[0] * calibration.x_step_m for row in wire["matrix"]]
        assert column_x == pytest.approx(list(calibration.x_response_m))

    def test_the_beam_half_reads_its_own_field_names(self):
        wire = summary(_beam_calibration(), 0.0)
        assert wire["step"] == pytest.approx(6e-6)

    def test_nothing_measured_is_no_summary(self):
        assert summary(None, 0.0) is None
