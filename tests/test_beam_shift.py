"""Beam-shift calibration + correction (synthetic; the mock doesn't couple
image content to beam shift, so we use a shift-injecting fixture)."""
from __future__ import annotations

import numpy as np
import pytest
from scipy.ndimage import shift as ndshift

from nimbus.microscopes.types import HAADFFrame
from nimbus.workflows.beam_shift import (
    beam_shift_for_measured_displacement,
    calibrate_beam_shift,
    null_residual,
)

PX = 1e-9
M_TRUE = np.array([[30e-9, -8e-9], [6e-9, 25e-9]])  # metres physical content move per unit


class _ShiftFixture:
    def __init__(self):
        self.scene = np.random.default_rng(3).standard_normal((256, 256))
        self.sx = 0.0
        self.sy = 0.0

    def get_beam_shift(self):
        return {"X": self.sx, "Y": self.sy}

    def set_beam_shift(self, x, y):
        self.sx = float(x)
        self.sy = float(y)
        return self.get_beam_shift()

    def add_beam_shift(self, dx, dy):
        return self.set_beam_shift(self.sx + dx, self.sy + dy)

    def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0)):
        d = M_TRUE @ np.array([self.sx, self.sy])
        return HAADFFrame(
            image=ndshift(self.scene, shift=(d[1] / PX, d[0] / PX), order=1, mode="nearest"),
            pixel_size_m=PX,
            unit="m",
        )


def _measure_sim(s):
    """What measure_actual_displacement reports at shift s (negative of content)."""
    d = -(M_TRUE @ np.array(s))
    return float(d[0]), float(d[1])


def test_calibration_recovers_matrix_and_restores_origin():
    m = _ShiftFixture()
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1.0, y_step=1.0)
    # measure frame is the negative of physical content move
    assert np.allclose(cal.matrix_m_per_unit, -M_TRUE, atol=1e-9)
    assert m.get_beam_shift() == {"X": 0.0, "Y": 0.0}


def test_singular_calibration_raises():
    m = _ShiftFixture()
    with pytest.raises(ValueError, match="singular"):
        # zero step -> no motion -> singular
        calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1.0, y_step=1e-18)


def test_null_residual_cancels_measured_residual():
    m = _ShiftFixture()
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1.0, y_step=1.0)
    r = _measure_sim((0.3, -0.2))  # a pretend drift, measured
    null_residual(m, cal, r[0], r[1])
    after = _measure_sim((m.sx, m.sy))
    assert np.allclose(np.array(after) + np.array(r), 0.0, atol=1e-12)


def test_shift_for_measured_displacement_roundtrip():
    m = _ShiftFixture()
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1.0, y_step=1.0)
    want = (40e-9, -15e-9)
    s = beam_shift_for_measured_displacement(cal, *want)
    assert np.allclose(_measure_sim(s), want, atol=1e-12)
