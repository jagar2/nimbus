"""The archived cube's spatial axes are the survey extent over the grid.

Found 2026-09-03 when the REVIEW overlay read an 8x8 map as spanning 12 nm of
a 750 nm field: the writer had copied the survey's own pixel pitch onto the
cube, so the map claimed one survey pixel per map pixel.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from nimbus.nxem.build import _spectrum_2d


def _map(*, survey_px=2e-9, survey_shape=(16, 16), grid=(4, 4), region_px=None):
    haadf = SimpleNamespace(
        image=np.zeros(survey_shape, dtype=np.float32), pixel_size_m=survey_px
    )
    return SimpleNamespace(
        cube=np.zeros((*grid, 8), dtype=np.uint32),
        dispersion_ev=5.0,
        offset_ev=0.0,
        haadf=haadf,
        region_px=region_px,
    )


def _step(group, name):
    axis = np.asarray(group.children[name].value)
    return float(axis[1] - axis[0])


def test_a_full_field_map_spans_the_whole_survey():
    group = _spectrum_2d(_map())
    assert _step(group, "axis_j") == pytest.approx(2e-9 * 16 / 4)
    assert _step(group, "axis_i") == pytest.approx(2e-9 * 16 / 4)


def test_a_boxed_map_spans_only_its_box():
    group = _spectrum_2d(_map(region_px=(2, 4, 8, 12)))
    assert _step(group, "axis_i") == pytest.approx(2e-9 * 8 / 4)
    assert _step(group, "axis_j") == pytest.approx(2e-9 * 12 / 4)


def test_a_non_square_survey_gives_each_axis_its_own_pitch():
    group = _spectrum_2d(_map(survey_shape=(16, 32), grid=(4, 8)))
    assert _step(group, "axis_j") == pytest.approx(2e-9 * 16 / 4)
    assert _step(group, "axis_i") == pytest.approx(2e-9 * 32 / 8)


def test_a_cube_without_a_survey_keeps_unit_pitch():
    bare = SimpleNamespace(
        cube=np.zeros((4, 4, 8), dtype=np.uint32), dispersion_ev=5.0, offset_ev=0.0
    )
    group = _spectrum_2d(bare)
    assert _step(group, "axis_j") == pytest.approx(1.0)
