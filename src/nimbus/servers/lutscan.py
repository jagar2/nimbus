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


def _check_normalised(positions) -> None:
    """Refuse a position outside the field rather than clipping it.

    A clipped position is a beam somewhere other than where the caller asked,
    with nothing in the result saying so — and for a spectrum, that is an
    archive that names the wrong place.
    """
    for x, y in positions:
        if not (-1.0 <= x <= 1.0) or not (-1.0 <= y <= 1.0):
            raise ValueError(
                f"beam position ({x}, {y}) is outside the normalised scan "
                "field [-1, 1]. Refusing rather than clipping: a clipped "
                "position acquires from somewhere the caller did not ask for "
                "and nothing in the result would say so."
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


def lut_scan_settings(table: list[list[float]], *, pixel_resolution: int = 0):
    """The ``set_LUTscansetting`` payload for ``table``.

    ``Shape: 0`` is free-form scanning, which is what a lookup table is; 2 is
    Line and 3 is Square. ``Position`` gives the corners of the field the table
    is expressed in, and is always the full normalised field here — the table
    itself carries where the beam goes, so narrowing this would apply a second,
    invisible transform on top of it.
    """
    return {
        "LUTScanSetting": {
            "LookUpTable": table,
            "Shape": 0,  # 0 = Free, 2 = Line, 3 = Square
            "Position": [[-1.0, -1.0], [1.0, 1.0]],
            "PixelResolution": pixel_resolution,
            "IgnorePixelCount": 1,
            "BlankingCount": 1,
            "BlankingCount2": 0,
        }
    }
