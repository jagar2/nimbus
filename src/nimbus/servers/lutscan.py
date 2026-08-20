"""Beam positions for the MDP lookup-table scan.

The MDP scan controller addresses the beam by **lookup table**: a list of
``[x, y]`` positions in normalised ``[-1, 1]`` coordinates, applied with
``detectorext.set_LUTscansetting`` and then rastered in scan mode 4.
``get_selectdata(start, end)`` returns one detector value per table entry, in
table order.

That makes this the canonical beam coordinate space on JEOL, and a much better
one than anything this package used before: no pixel canvas of unknown size, no
vendor spot-position convention to reverse-engineer, and image position and
beam position identical by construction.

**Ships with the server bundle.** It lives under ``servers/`` rather than with
the other on-scope code because the server imports nothing from the rest of
nimbus — it runs from copied files on a machine where nimbus is not installed.

**The order is the hazard.** The table is a flat sequence and the returned data
is a flat sequence, so an image can only be rebuilt by undoing exactly the order
that was sent. The vendor's own example is **serpentine** — each row reverses —
and reconstructing it as if it were row-major mirrors every other line. This
module owns both directions so they cannot disagree, which is the whole reason
it is separate from the code that talks to the instrument.
"""

from __future__ import annotations


def normalised_axis(index: int, count: int) -> float:
    """Position of ``index`` of ``count`` along a normalised axis.

    ``-1 + 2 * index / count``, matching the vendor example exactly: for 16
    steps it runs -1, -0.875 … 0.875, so the grid spans ``[-1, 1)`` and does
    **not** include +1. That is a left-edge convention rather than
    pixel-centre; it is copied rather than improved on, because the instrument
    is the thing that defines it and a half-pixel disagreement is precisely the
    kind of error that survives every test and shifts every acquisition.
    """
    if count <= 0:
        raise ValueError("count must be positive")
    return -1.0 + 2.0 * index / count


def raster_lut(rows: int, cols: int) -> list[list[float]]:
    """A serpentine raster over the full field, as ``[x, y]`` pairs.

    Serpentine because the vendor's example is: the first row runs left to
    right, the next right to left. A raster that flies back to the start of
    every line wastes the flyback and, more importantly, would not match what
    the instrument expects.

    ``x`` varies fastest, and each entry is ``[x, y]`` — x first — again from
    the example.
    """
    if rows <= 0 or cols <= 0:
        raise ValueError(f"rows and cols must be positive, got {rows}x{cols}")
    if rows * cols > LUT_MAX_POINTS:
        raise ValueError(
            f"{rows}x{cols} is {rows * cols} points, above the controller's "
            f"LookUpTablePointMaximum of {LUT_MAX_POINTS}. Refusing here rather "
            "than letting the controller truncate the table, which would raster "
            "part of the field and return an image of it as if it were whole."
        )

    table: list[list[float]] = []
    for row in range(rows):
        y = normalised_axis(row, rows)
        columns = range(cols) if row % 2 == 0 else range(cols - 1, -1, -1)
        for col in columns:
            table.append([normalised_axis(col, cols), y])
    return table


def point_lut(x: float, y: float, samples: int = 1) -> list[list[float]]:
    """One position, repeated ``samples`` times.

    Repetition is how dwell is extended at a single point: the table is the
    only thing that says where the beam goes and for how many steps.
    """
    if samples <= 0:
        raise ValueError("samples must be positive")
    _check_normalised([(x, y)])
    return [[float(x), float(y)] for _ in range(samples)]


def positions_lut(positions) -> list[list[float]]:
    """An explicit list of ``(x, y)`` positions, in the order given.

    The targeting check visits a handful of chosen points rather than a raster,
    and needs the returned values to line up with the positions it asked for —
    which is exactly the order this preserves.
    """
    positions = [(float(x), float(y)) for x, y in positions]
    if not positions:
        raise ValueError("no positions given")
    _check_normalised(positions)
    return [[x, y] for x, y in positions]


#: What the controller will accept, read off the F200's own get_LUTscansetting
#: on 2026-08-20 as ``LookUpTableMaximum: 4.0`` / ``LookUpTableMinimum: -4.0``.
#:
#: **Wider than the field.** ``[-1, 1]`` spans the scan field — that is what the
#: vendor's raster example covers — and the controller allows four times that,
#: presumably for over-scan and alignment. Validating at ±1 would have refused
#: positions the hardware accepts, so the limit is the hardware's and ``[-1, 1]``
#: stays the convention for "a fraction of the image".
LUT_LIMIT = 4.0

#: ``LookUpTablePointMaximum`` from the same reading. A 1024x1024 raster is
#: 1048576 points and fits; 2048x2048 is 4194304 and does not.
LUT_MAX_POINTS = 2097151


def _check_normalised(positions) -> None:
    """Refuse a position the controller cannot reach, rather than clipping it.

    A clipped position is a beam somewhere other than where the caller asked,
    with nothing in the result saying so — and for a spectrum, that is an
    archive that names the wrong place.
    """
    for x, y in positions:
        if not (-LUT_LIMIT <= x <= LUT_LIMIT) or not (-LUT_LIMIT <= y <= LUT_LIMIT):
            raise ValueError(
                f"beam position ({x}, {y}) is outside the controller's range "
                f"[-{LUT_LIMIT}, {LUT_LIMIT}]. Refusing rather than clipping: a "
                "clipped position acquires from somewhere the caller did not "
                "ask for and nothing in the result would say so. Note [-1, 1] "
                "spans the scan field; beyond that is over-scan."
            )


def reconstruct(values, rows: int, cols: int):
    """Flat detector values in table order -> a 2-D image.

    Inverts `raster_lut`, including the serpentine reversal. Kept in the same
    module as the table it undoes, because two functions that must agree about
    an ordering and live apart are two functions that will eventually disagree.

    Refuses on a length mismatch rather than padding or truncating. A short read
    reshaped into a plausible image is a picture of the wrong thing.
    """
    import numpy as np

    flat = np.asarray(values).ravel()
    expected = rows * cols
    if flat.size != expected:
        raise ValueError(
            f"got {flat.size} values for a {rows}x{cols} scan, expected "
            f"{expected}. Refusing to reshape: a short read padded out to the "
            "right shape is an image of something that was never acquired."
        )

    image = np.empty((rows, cols), dtype=flat.dtype)
    for row in range(rows):
        line = flat[row * cols : (row + 1) * cols]
        image[row] = line if row % 2 == 0 else line[::-1]
    return image


def bounding_box(table: list[list[float]]) -> list[list[float]]:
    """The corners the table actually spans.

    ``Position`` is the table's **bounding box**, not the scan field. Read off
    the instrument on 2026-08-20: a parked beam reported
    ``Position: [[0.6855469, 0.3203125], [0.6855469, 0.3203125]]`` — the same
    point twice — while this code was sending the full field for every table.
    The vendor's raster example spans the field, which is why the two looked
    alike and the difference only showed on a point.
    """
    xs = [x for x, _y in table]
    ys = [y for _x, y in table]
    return [[min(xs), min(ys)], [max(xs), max(ys)]]


def lut_scan_settings(table: list[list[float]], *, pixel_resolution: int = 0):
    """The ``set_LUTscansetting`` payload for ``table``.

    ``Shape: 0`` is free-form scanning, which is what a lookup table is; 2 is
    Line and 3 is Square.
    """
    if len(table) > LUT_MAX_POINTS:
        raise ValueError(
            f"{len(table)} points, above the controller's "
            f"LookUpTablePointMaximum of {LUT_MAX_POINTS}"
        )
    return {
        "LUTScanSetting": {
            "LookUpTable": table,
            "Shape": 0,  # 0 = Free, 2 = Line, 3 = Square
            "Position": bounding_box(table),
            "PixelResolution": pixel_resolution,
            "IgnorePixelCount": 1,
            "BlankingCount": 1,
            "BlankingCount2": 0,
        }
    }
