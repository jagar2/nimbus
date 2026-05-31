"""Pure-numpy coordinate helpers shared across acquisition code.

Kept dependency-free (only the standard library + the rotation convention) so
both workflows and experiments can import it without pulling in heavy optional
deps like scikit-image.
"""

from __future__ import annotations


def pixel_to_beam_position_m(
    pixel: tuple[int, int],
    shape: tuple[int, int],
    pixel_size_m: float,
    rot90_k: int = 0,
) -> tuple[float, float]:
    """Convert a ``(row, col)`` pixel in the *displayed* HAADF image to
    ``(beam_x_m, beam_y_m)`` in server coordinates, accounting for the
    ``rot90_k`` rotation applied to the raw image at acquire-time.

    Server convention (un-rotated frame): ``beam_x_m`` is the row direction,
    ``beam_y_m`` is the col direction; both measured from the image centre.
    """
    row, col = pixel
    rows_post, cols_post = shape
    k = rot90_k % 4

    if k == 0:
        row_orig, col_orig = row, col
        rows_orig, cols_orig = rows_post, cols_post
    elif k == 1:
        rows_orig, cols_orig = cols_post, rows_post
        row_orig = col
        col_orig = cols_orig - 1 - row
    elif k == 2:
        rows_orig, cols_orig = rows_post, cols_post
        row_orig = rows_orig - 1 - row
        col_orig = cols_orig - 1 - col
    else:  # k == 3
        rows_orig, cols_orig = cols_post, rows_post
        row_orig = rows_orig - 1 - col
        col_orig = row

    beam_x_m = (row_orig - rows_orig / 2.0) * pixel_size_m
    beam_y_m = (col_orig - cols_orig / 2.0) * pixel_size_m
    return float(beam_x_m), float(beam_y_m)
