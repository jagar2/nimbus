"""LUT beam positions, and getting an image back out of them.

The MDP scan controller addresses the beam by lookup table in normalised
[-1, 1] coordinates. The table is a flat sequence and ``get_selectdata``
returns a flat sequence, so an image can only be rebuilt by undoing exactly the
order that was sent.

That ordering is the hazard, and it is the third time this project has met it:
the HAADF width-first reshape, the unpadded event names, and now this. The
difference is that here both directions live in one module and the round trip
is a test rather than an on-scope surprise.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.servers.lutscan import (
    LUT_LIMIT,
    LUT_MAX_POINTS,
    bounding_box,
    lut_scan_settings,
    normalised_axis,
    point_lut,
    positions_lut,
    raster_lut,
    reconstruct,
)


# --- the axis convention --------------------------------------------------


def test_the_axis_matches_the_vendor_example():
    """16 steps run -1 … 0.875, not -1 … 1.

    Copied from the instrument's own example rather than improved on. The grid
    spans [-1, 1) — a left-edge convention, not pixel-centre — and a half-step
    disagreement here shifts every acquisition while passing every test that
    does not check the actual numbers.
    """
    got = [normalised_axis(i, 16) for i in range(16)]

    assert got[0] == -1.0
    assert got[1] == -0.875
    assert got[-1] == 0.875
    assert 1.0 not in got


def test_a_zero_count_axis_is_refused():
    with pytest.raises(ValueError):
        normalised_axis(0, 0)


# --- the raster -----------------------------------------------------------


def test_the_raster_is_serpentine_like_the_vendor_example():
    """Row 0 left to right, row 1 right to left.

    The vendor's example table does this, and reconstructing it as row-major
    would mirror every other line — an image that looks almost right, which is
    the worst kind.
    """
    table = raster_lut(4, 16)

    first_row = [x for x, _y in table[:16]]
    second_row = [x for x, _y in table[16:32]]

    assert first_row[0] == -1.0 and first_row[-1] == 0.875
    assert second_row[0] == 0.875 and second_row[-1] == -1.0
    assert second_row == first_row[::-1]


def test_x_varies_fastest_and_comes_first_in_each_entry():
    table = raster_lut(3, 4)

    assert table[0] == [-1.0, -1.0]
    assert table[1][1] == table[0][1], "y changed within a row"
    assert table[1][0] != table[0][0], "x did not change along a row"


def test_the_table_covers_every_position_once():
    table = raster_lut(5, 7)

    assert len(table) == 35
    assert len({(x, y) for x, y in table}) == 35


@pytest.mark.parametrize("shape", [(1, 1), (2, 3), (8, 8), (3, 16)])
def test_a_raster_reconstructs_to_the_position_grid(shape):
    """The round trip that makes the ordering safe.

    Feeding the table's own index back through `reconstruct` must land each
    index at the pixel it came from. If the serpentine is dropped on either
    side, alternate rows come back reversed.
    """
    rows, cols = shape
    table = raster_lut(rows, cols)
    image = reconstruct(np.arange(len(table)), rows, cols)

    for row in range(rows):
        for col in range(cols):
            index = int(image[row, col])
            x, y = table[index]
            assert x == normalised_axis(col, cols), f"col wrong at {row},{col}"
            assert y == normalised_axis(row, rows), f"row wrong at {row},{col}"


def test_reconstruct_undoes_the_serpentine_specifically():
    """Stated as data, so the failure names the reversal rather than a shape."""
    image = reconstruct([0, 1, 2, 3, 4, 5, 6, 7], 2, 4)

    assert list(image[0]) == [0, 1, 2, 3]
    assert list(image[1]) == [7, 6, 5, 4], "second row was not reversed"


def test_a_non_square_raster_is_allowed():
    """Unlike the TEM HAADF path, which refuses non-square because a
    width-first reshape was never verified. Here the order is ours."""
    assert len(raster_lut(3, 5)) == 15


@pytest.mark.parametrize("bad", [(0, 4), (4, 0), (-1, 4)])
def test_a_degenerate_raster_is_refused(bad):
    with pytest.raises(ValueError):
        raster_lut(*bad)


# --- length mismatch ------------------------------------------------------


def test_a_short_read_is_refused_rather_than_padded():
    """A short read reshaped to the right shape is a picture of the wrong thing.

    The MDP has no documented "scan finished" signal, so a premature read is
    the expected failure, not an exotic one.
    """
    with pytest.raises(ValueError, match="expected"):
        reconstruct([1, 2, 3], 2, 4)


def test_a_long_read_is_refused_too():
    with pytest.raises(ValueError, match="expected"):
        reconstruct(list(range(20)), 2, 4)


# --- single points --------------------------------------------------------


def test_a_point_repeats_one_position():
    table = point_lut(0.25, -0.5, samples=4)

    assert len(table) == 4
    assert all(entry == [0.25, -0.5] for entry in table)


def test_explicit_positions_keep_their_order():
    """The targeting check needs returned values to line up with what it asked
    for, and the table order is the only thing that guarantees that."""
    wanted = [(0.5, -0.5), (-0.25, 0.75), (0.0, 0.0)]
    assert positions_lut(wanted) == [[0.5, -0.5], [-0.25, 0.75], [0.0, 0.0]]


def test_no_positions_is_refused():
    with pytest.raises(ValueError):
        positions_lut([])


@pytest.mark.parametrize("bad", [(4.5, 0.0), (0.0, -5.0), (-4.01, 0.0)])
def test_a_position_the_controller_cannot_reach_is_refused_not_clipped(bad):
    """Clipping would acquire from somewhere the caller did not ask for, with
    nothing in the result saying so — and for a spectrum that is an archive
    naming the wrong place."""
    with pytest.raises(ValueError, match="outside"):
        positions_lut([bad])

    with pytest.raises(ValueError, match="outside"):
        point_lut(*bad)


@pytest.mark.parametrize("over_scan", [(1.5, 0.0), (0.0, -2.0), (-3.9, 3.9)])
def test_over_scan_beyond_the_field_is_allowed(over_scan):
    """The limit is the hardware's, not the field's.

    ``LookUpTableMaximum`` reads 4.0 on the F200 while [-1, 1] spans the scan
    field. Validating at ±1 — as this did until 2026-08-20 — would refuse
    positions the controller accepts.
    """
    assert positions_lut([over_scan]) == [list(over_scan)]


def test_the_limit_is_the_instruments_reported_one():
    assert LUT_LIMIT == 4.0


def test_a_table_above_the_point_maximum_is_refused():
    """The controller would truncate it, rastering part of the field and
    returning an image of it as if it were whole."""
    with pytest.raises(ValueError, match="PointMaximum"):
        raster_lut(2048, 2048)

    assert 1024 * 1024 <= LUT_MAX_POINTS, "a 1024 raster must still fit"


# --- the payload ----------------------------------------------------------


def test_the_settings_payload_declares_free_shape():
    """Shape 0 is free-form, which is what a lookup table is. 2 is Line and 3
    is Square, and either would ignore the table."""
    settings = lut_scan_settings(raster_lut(2, 2))["LUTScanSetting"]

    assert settings["Shape"] == 0
    assert len(settings["LookUpTable"]) == 4


def test_position_is_the_bounding_box_of_the_table():
    """Not the scan field.

    Read off the instrument: a parked beam reported
    Position [[0.6855469, 0.3203125], [0.6855469, 0.3203125]] — the same point
    twice — while this code sent the full field for every table. The vendor's
    raster example spans the field, which is why the two looked alike and the
    difference only showed on a point.
    """
    settings = lut_scan_settings(point_lut(0.5, -0.25))["LUTScanSetting"]
    assert settings["Position"] == [[0.5, -0.25], [0.5, -0.25]]


def test_a_raster_still_spans_the_field():
    """The correction must not break the case that already worked."""
    settings = lut_scan_settings(raster_lut(16, 16))["LUTScanSetting"]
    (left, top), (right, bottom) = settings["Position"]

    assert (left, top) == (-1.0, -1.0)
    assert right == 0.875 and bottom == 0.875   # the axis stops short of +1


def test_the_bounding_box_of_a_scattered_table():
    assert bounding_box([[0.1, -0.4], [-0.9, 0.3], [0.5, 0.0]]) == [
        [-0.9, -0.4], [0.5, 0.3]
    ]
