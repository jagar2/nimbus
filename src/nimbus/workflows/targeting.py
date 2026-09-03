"""Targeting calibration: how the stage and the beam shift move the picture.

Two 2x2 matrices, measured the same way and stored together:

    A : stage metres -> image metres     (d_image = A @ stage_delta)
    M : shift-units  -> image metres     (:mod:`nimbus.workflows.beam_shift`)

Both are measured through :func:`measure_actual_displacement`, so both live in
that function's frame, and that frame is *not* the direction the content
visibly travels: ``displacement_between`` reports the shift that would register
the target back onto the reference, which is the negative of the physical
content motion (verified — a blob moved +3 columns / +2 rows between two frames
reports ``(-3 px, -2 px)``; ``stage_alignment.py`` lines 135-152). So the
response columns of both matrices are negated content motion, and
:func:`content_move_to_stage` / :func:`content_move_to_beam_shift` carry the one
sign flip that turns "the content should move this way on screen" into a
command.

The image axes belong to the scan engine, so both matrices are only valid at
the scan rotation they were measured at. :func:`rotated_for` rotates them into
the current one as ``M_now = R(SCAN_ROTATION_SIGN * (theta_now - theta_ref)) @
M_ref``; the direction of that rotation is unverified on hardware, which is why
:data:`SCAN_ROTATION_SIGN` exists as the single place to flip it.
:class:`TargetingCalibration` records the reference rotation and persists the
pair per instrument, so a session does not start by re-measuring what was
measured yesterday.

Screen convention throughout: ``(x, y)`` metres of the displayed frame, ``+x``
to the right (columns), ``+y`` down (rows).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..microscopes.capabilities import STEMImager, Tiltable
from .beam_shift import BeamShiftCalibration
from .stage_alignment import measure_actual_displacement

SCAN_ROTATION_SIGN = +1.0

DEFAULT_TARGETING_DIR = Path.home() / ".nimbus" / "targeting"

TARGETING_DIR_ENV = "NIMBUS_TARGETING_DIR"

MICROSCOPE_HOST_ENV = "NIMBUS_MICROSCOPE_HOST"

_SLUG_BAD = re.compile(r"[^a-z0-9._-]+")

_SLUG_DOTS = re.compile(r"\.{2,}")

_SLUG_DASHES = re.compile(r"-{2,}")


@dataclass(slots=True)
class StageCalibration:
    """Linear map between stage metres and the image metres
    :func:`measure_actual_displacement` reports, ``d = A @ s``, with the
    stage-X and stage-Y responses as A's columns."""

    matrix_m_per_m: np.ndarray
    inv_m_per_m: np.ndarray
    x_step_m: float
    y_step_m: float
    x_response_m: tuple[float, float]
    y_response_m: tuple[float, float]
    origin: tuple[float, float]
    return_residual_m: tuple[float, float] = (0.0, 0.0)
    note: Optional[str] = None


def calibrate_stage(
    microscope,
    *,
    dwell: float,
    shape: tuple[int, int],
    x_step_m: float,
    y_step_m: float,
    offset: tuple[float, float] = (0.0, 0.0),
    settle_s: float = 0.0,
    upsample_factor: int = 100,
    return_tolerance_m: float = 0.0,
) -> StageCalibration:
    """Measure the 2x2 stage-metres -> image-metres matrix, stepping each axis
    and moving back; a stage that does not come home within
    ``return_tolerance_m`` is reported in ``return_residual_m`` and ``note``
    rather than raised, and a singular matrix is refused."""
    for cap, name in ((Tiltable, "Tiltable"), (STEMImager, "STEMImager")):
        if not isinstance(microscope, cap):
            raise TypeError(f"calibrate_stage requires a {name} microscope.")

    start = microscope.get_stage_position()
    ox, oy = float(start.x), float(start.y)
    if return_tolerance_m <= 0.0:
        return_tolerance_m = 0.1 * max(abs(float(x_step_m)), abs(float(y_step_m)))

    def _response(step_x: float, step_y: float) -> tuple[float, float]:
        reference = microscope.acquire_haadf(dwell, shape, offset)
        microscope.move_stage_by(dx=step_x, dy=step_y)
        if settle_s > 0:
            time.sleep(float(settle_s))
        dx_m, dy_m, _target = measure_actual_displacement(
            microscope,
            reference=reference,
            dwell=dwell,
            shape=shape,
            offset=offset,
            upsample_factor=upsample_factor,
        )
        microscope.move_stage_by(dx=-step_x, dy=-step_y)
        if settle_s > 0:
            time.sleep(float(settle_s))
        return float(dx_m), float(dy_m)

    x_resp = _response(float(x_step_m), 0.0)
    y_resp = _response(0.0, float(y_step_m))

    back = microscope.get_stage_position()
    residual = (float(back.x) - ox, float(back.y) - oy)
    note = None
    if max(abs(residual[0]), abs(residual[1])) > return_tolerance_m:
        note = (
            "the stage did not return to where the calibration started — "
            f"{residual[0] * 1e9:.0f} nm, {residual[1] * 1e9:.0f} nm off; "
            "the matrix is still usable but the field of view has moved"
        )

    A = np.array(
        [
            [x_resp[0] / float(x_step_m), y_resp[0] / float(y_step_m)],
            [x_resp[1] / float(x_step_m), y_resp[1] / float(y_step_m)],
        ],
        dtype=float,
    )
    det = float(np.linalg.det(A))
    if abs(det) < 1e-30:
        raise ValueError(
            "Stage calibration matrix is singular — the two axes produced "
            "no/identical image motion. Increase the step size (the field of "
            "view must move a clear, in-frame amount)."
        )

    return StageCalibration(
        matrix_m_per_m=A,
        inv_m_per_m=np.linalg.inv(A),
        x_step_m=float(x_step_m),
        y_step_m=float(y_step_m),
        x_response_m=x_resp,
        y_response_m=y_resp,
        origin=(ox, oy),
        return_residual_m=residual,
        note=note,
    )


def stage_move_for_image_displacement(
    calib: StageCalibration, dx_m: float, dy_m: float
) -> tuple[float, float]:
    """Stage delta that *adds* ``(dx_m, dy_m)`` to what
    :func:`measure_actual_displacement` reports (``s = A^-1 @ d``) — the mirror
    of ``beam_shift_for_measured_displacement`` and the same sign argument."""
    s = calib.inv_m_per_m @ np.array([float(dx_m), float(dy_m)])
    return float(s[0]), float(s[1])


def content_move_to_stage(
    calib: StageCalibration, dx_screen_m: float, dy_screen_m: float
) -> tuple[float, float]:
    """Stage delta that moves the content by ``(dx, dy)`` screen metres.

    Screen metres are ``+x`` right and ``+y`` down. ``displacement_between``
    reports the negative of the physical content motion and ``A`` is measured
    in that frame, so a wanted content motion ``c`` is the measured
    displacement ``-c`` and the delta is ``s = -A^-1 @ c``.
    """
    return stage_move_for_image_displacement(
        calib, -float(dx_screen_m), -float(dy_screen_m)
    )


def content_move_to_beam_shift(
    calib: BeamShiftCalibration, dx_screen_m: float, dy_screen_m: float
) -> tuple[float, float]:
    """Beam-shift delta, in native shift units, that moves the content by
    ``(dx, dy)`` screen metres — ``s = -M^-1 @ c``, the same sign argument as
    :func:`content_move_to_stage`."""
    s = calib.inv_unit_per_m @ np.array(
        [-float(dx_screen_m), -float(dy_screen_m)]
    )
    return float(s[0]), float(s[1])


@dataclass(slots=True)
class TargetingCalibration:
    """Both matrices, the scan rotation they were measured at, and whose."""

    beam: Optional[BeamShiftCalibration] = None
    stage: Optional[StageCalibration] = None
    scan_rotation_rad: float = 0.0
    measured_at: float = 0.0
    instrument: str = "unknown"

    def to_json(self) -> dict[str, Any]:
        """The persisted form: plain lists and numbers, no numpy."""
        return {
            "version": 1,
            "instrument": str(self.instrument),
            "measured_at": float(self.measured_at),
            "scan_rotation_rad": float(self.scan_rotation_rad),
            "beam": _beam_to_json(self.beam),
            "stage": _stage_to_json(self.stage),
        }

    @classmethod
    def from_json(cls, data: Any) -> "TargetingCalibration":
        """Rebuild from :meth:`to_json`, raising ``ValueError`` on anything
        that is not one of ours."""
        if not isinstance(data, dict):
            raise ValueError("a targeting calibration must be a JSON object")
        try:
            return cls(
                beam=_beam_from_json(data.get("beam")),
                stage=_stage_from_json(data.get("stage")),
                scan_rotation_rad=float(data.get("scan_rotation_rad", 0.0)),
                measured_at=float(data.get("measured_at", 0.0)),
                instrument=str(data.get("instrument", "unknown")),
            )
        except (TypeError, KeyError, IndexError) as exc:
            raise ValueError(f"unreadable targeting calibration: {exc}") from exc

    def save(self, path: Optional[str | Path] = None) -> Path:
        """Write the pair to ``path``, default :func:`targeting_path`."""
        target = Path(path) if path is not None else targeting_path(self.instrument)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_json(), indent=2), encoding="utf-8"
        )
        return target

    @classmethod
    def load(cls, path: str | Path) -> "TargetingCalibration":
        """Read a pair written by :meth:`save`."""
        return cls.from_json(
            json.loads(Path(path).read_text(encoding="utf-8"))
        )


def targeting_dir() -> Path:
    """Where calibrations are kept: ``NIMBUS_TARGETING_DIR`` or the default."""
    override = os.environ.get(TARGETING_DIR_ENV)
    if override:
        return Path(override)
    return DEFAULT_TARGETING_DIR


def targeting_path(instrument: str) -> Path:
    """The file one instrument's calibration lives in."""
    return targeting_dir() / f"{_slug(instrument)}.json"


def instrument_id(microscope: Any) -> str:
    """A filesystem-safe id for the microscope a calibration belongs to:
    ``MODEL_NAME`` plus a serial if the client exposes one, else the host from
    ``NIMBUS_MICROSCOPE_HOST``."""
    model = str(getattr(microscope, "MODEL_NAME", "") or "").strip()
    parts = [model or "unknown"]
    serial = None
    for name in ("serial_number", "SERIAL_NUMBER", "serial"):
        value = getattr(microscope, name, None)
        if value is not None and str(value).strip():
            serial = str(value).strip()
            break
    if serial is not None:
        parts.append(serial)
    else:
        host = os.environ.get(MICROSCOPE_HOST_ENV)
        if host and host.strip():
            parts.append(host.strip())
    return _slug("-".join(parts))


def rotated_for(
    calibration: TargetingCalibration, scan_rotation_now: float
) -> TargetingCalibration:
    """The same calibration expressed at the current scan rotation.

    The image axes are the scan engine's, so turning the scan by ``dtheta``
    turns every measured response with it: ``M_now = R(dtheta) @ M_ref``, with
    ``R`` the standard 2x2 rotation acting on ``(screen x, screen y)`` and
    ``dtheta = SCAN_ROTATION_SIGN * (theta_now - theta_ref)``. That direction
    is unverified on hardware: if a scope session finds the correction doubling
    the error rather than cancelling it, flip :data:`SCAN_ROTATION_SIGN` and
    nothing else.
    """
    dtheta = SCAN_ROTATION_SIGN * (
        float(scan_rotation_now) - float(calibration.scan_rotation_rad)
    )
    if dtheta == 0.0:
        return calibration
    R = _rotation(dtheta)
    return TargetingCalibration(
        beam=_rotate_beam(calibration.beam, R),
        stage=_rotate_stage(calibration.stage, R),
        scan_rotation_rad=float(scan_rotation_now),
        measured_at=float(calibration.measured_at),
        instrument=str(calibration.instrument),
    )


def summary(
    part: Any, scan_rotation_rad: float, measured_at: float = 0.0
) -> Optional[dict[str, Any]]:
    """The wire summary of one measured part, or ``None``: the step both axes
    were driven by, the image metres each produced, and the matrix whose
    columns are those two responses per unit."""
    if part is None:
        return None
    matrix = getattr(part, "matrix_m_per_unit", None)
    step = getattr(part, "x_step", None)
    if matrix is None:
        matrix = getattr(part, "matrix_m_per_m", None)
        step = getattr(part, "x_step_m", None)
    if matrix is None or step is None:
        return None
    rows = np.asarray(matrix, dtype=float).reshape(2, 2)
    return {
        "at": float(measured_at),
        "step": float(step),
        "x_response_m": [float(v) for v in part.x_response_m],
        "y_response_m": [float(v) for v in part.y_response_m],
        "matrix": [[float(v) for v in row] for row in rows],
        "scan_rotation_rad": float(scan_rotation_rad),
    }


def _rotation(theta: float) -> np.ndarray:
    c, s = float(np.cos(theta)), float(np.sin(theta))
    return np.array([[c, -s], [s, c]], dtype=float)


def _rotate_beam(
    part: Optional[BeamShiftCalibration], R: np.ndarray
) -> Optional[BeamShiftCalibration]:
    if part is None:
        return None
    M = R @ np.asarray(part.matrix_m_per_unit, dtype=float)
    return BeamShiftCalibration(
        matrix_m_per_unit=M,
        inv_unit_per_m=np.linalg.inv(M),
        x_step=float(part.x_step),
        y_step=float(part.y_step),
        x_response_m=_rotate_pair(part.x_response_m, R),
        y_response_m=_rotate_pair(part.y_response_m, R),
        origin=tuple(float(v) for v in part.origin),
    )


def _rotate_stage(
    part: Optional[StageCalibration], R: np.ndarray
) -> Optional[StageCalibration]:
    if part is None:
        return None
    A = R @ np.asarray(part.matrix_m_per_m, dtype=float)
    return StageCalibration(
        matrix_m_per_m=A,
        inv_m_per_m=np.linalg.inv(A),
        x_step_m=float(part.x_step_m),
        y_step_m=float(part.y_step_m),
        x_response_m=_rotate_pair(part.x_response_m, R),
        y_response_m=_rotate_pair(part.y_response_m, R),
        origin=tuple(float(v) for v in part.origin),
        return_residual_m=tuple(float(v) for v in part.return_residual_m),
        note=part.note,
    )


def _rotate_pair(
    pair: tuple[float, float], R: np.ndarray
) -> tuple[float, float]:
    turned = R @ np.array([float(pair[0]), float(pair[1])])
    return float(turned[0]), float(turned[1])


def _beam_to_json(part: Optional[BeamShiftCalibration]) -> Optional[dict[str, Any]]:
    if part is None:
        return None
    return {
        "matrix_m_per_unit": _matrix_list(part.matrix_m_per_unit),
        "x_step": float(part.x_step),
        "y_step": float(part.y_step),
        "x_response_m": [float(v) for v in part.x_response_m],
        "y_response_m": [float(v) for v in part.y_response_m],
        "origin": [float(v) for v in part.origin],
    }


def _stage_to_json(part: Optional[StageCalibration]) -> Optional[dict[str, Any]]:
    if part is None:
        return None
    return {
        "matrix_m_per_m": _matrix_list(part.matrix_m_per_m),
        "x_step_m": float(part.x_step_m),
        "y_step_m": float(part.y_step_m),
        "x_response_m": [float(v) for v in part.x_response_m],
        "y_response_m": [float(v) for v in part.y_response_m],
        "origin": [float(v) for v in part.origin],
        "return_residual_m": [float(v) for v in part.return_residual_m],
        "note": part.note,
    }


def _beam_from_json(data: Any) -> Optional[BeamShiftCalibration]:
    if data is None:
        return None
    M = np.asarray(data["matrix_m_per_unit"], dtype=float).reshape(2, 2)
    return BeamShiftCalibration(
        matrix_m_per_unit=M,
        inv_unit_per_m=np.linalg.inv(M),
        x_step=float(data["x_step"]),
        y_step=float(data["y_step"]),
        x_response_m=_pair(data["x_response_m"]),
        y_response_m=_pair(data["y_response_m"]),
        origin=_pair(data["origin"]),
    )


def _stage_from_json(data: Any) -> Optional[StageCalibration]:
    if data is None:
        return None
    A = np.asarray(data["matrix_m_per_m"], dtype=float).reshape(2, 2)
    residual = data.get("return_residual_m") or [0.0, 0.0]
    return StageCalibration(
        matrix_m_per_m=A,
        inv_m_per_m=np.linalg.inv(A),
        x_step_m=float(data["x_step_m"]),
        y_step_m=float(data["y_step_m"]),
        x_response_m=_pair(data["x_response_m"]),
        y_response_m=_pair(data["y_response_m"]),
        origin=_pair(data["origin"]),
        return_residual_m=_pair(residual),
        note=data.get("note"),
    )


def _matrix_list(matrix: Any) -> list[list[float]]:
    rows = np.asarray(matrix, dtype=float).reshape(2, 2)
    return [[float(v) for v in row] for row in rows]


def _pair(value: Any) -> tuple[float, float]:
    return float(value[0]), float(value[1])


def _slug(text: str) -> str:
    """Lower-case, path-safe, and never a run of dots that could climb a tree."""
    cleaned = _SLUG_BAD.sub("-", str(text).strip().lower())
    cleaned = _SLUG_DASHES.sub("-", _SLUG_DOTS.sub("-", cleaned)).strip("-.")
    return cleaned or "unknown"
