"""A human-lookable image beside the archive.

The ``.nxs`` is for machines and for years from now. This is for the next
thirty seconds: someone wants to see whether the frame is in focus, on the
feature, and not saturated, without opening HDF5 or starting Python.

A scale bar is the point. An electron micrograph without one is a picture, and
the pixel size is already known at the moment of writing — carrying it into the
preview costs nothing and means the quick-look file is still meaningful when it
is pasted into a slide or a message.

**PNG by default, not JPEG.** JPEG is lossy and its ringing artefacts around
high-contrast edges look exactly like real detail in a micrograph, which is a
bad property for the file people glance at when deciding whether an
acquisition worked. TIFF is offered for anyone who wants the frame in an
analysis tool, though the archive is the better source for that.

Pillow is optional. Where it is missing the preview is skipped with a note
rather than failing the run — an acquisition that succeeded must not be
reported as failed because a convenience file could not be drawn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: Bar lengths worth drawing, in metres. A scale bar reading "1 µm" is read at
#: a glance; one reading "1.37 µm" has to be worked out, so the bar is sized to
#: a round number and the *bar* changes length rather than the label.
_NICE_LENGTHS_M = tuple(
    mantissa * 10.0**exponent
    for exponent in range(-12, 0)
    for mantissa in (1.0, 2.0, 5.0)
)

_UNITS = ((1e-3, "mm"), (1e-6, "µm"), (1e-9, "nm"), (1e-12, "pm"))


def _format_length(metres: float) -> str:
    for scale, suffix in _UNITS:
        if metres >= scale:
            value = metres / scale
            # No decimals on a round number: "500 nm", not "500.0 nm".
            text = f"{value:g}"
            return f"{text} {suffix}"
    return f"{metres:.3g} m"


def choose_bar_length(pixel_size_m: float, width_px: int, fraction: float = 0.2):
    """A round bar length near ``fraction`` of the image width.

    Returns ``(length_m, length_px, label)``, or ``None`` when no sensible bar
    fits — which happens if the pixel size is absurd, and is better than
    drawing a bar that spans the whole frame or one pixel.
    """
    if not pixel_size_m or pixel_size_m <= 0 or width_px <= 0:
        return None

    target_m = pixel_size_m * width_px * fraction
    candidates = [
        length
        for length in _NICE_LENGTHS_M
        if 0.04 <= (length / pixel_size_m) / width_px <= 0.6
    ]
    if not candidates:
        return None

    best = min(candidates, key=lambda length: abs(length - target_m))
    return best, int(round(best / pixel_size_m)), _format_length(best)


def _to_8bit(image: Any, low: float = 1.0, high: float = 99.0) -> Any:
    """Percentile-stretched 8-bit view of the frame.

    Min/max scaling is the obvious choice and the wrong one: a single hot or
    dead pixel — and int16 detector frames have them, as this instrument's
    own -32768 and +32767 extremes showed — compresses everything else into a
    narrow band and produces a preview that looks blank. Clipping at the 1st
    and 99th percentiles shows the structure that is actually there.

    This is display only. The archive keeps the raw counts.
    """
    import numpy as np

    data = np.asarray(image, dtype=np.float64)
    lo, hi = np.percentile(data, [low, high])
    if hi <= lo:  # a flat frame; nothing to stretch
        lo, hi = float(data.min()), float(data.max())
    if hi <= lo:
        return np.zeros(data.shape, dtype=np.uint8)

    scaled = (np.clip(data, lo, hi) - lo) / (hi - lo)
    return (scaled * 255.0).astype(np.uint8)


def write_preview(
    image: Any,
    path: str | Path,
    *,
    pixel_size_m: float | None = None,
    fmt: str = "png",
) -> Path | None:
    """Write a stretched 8-bit preview with a scale bar. ``None`` if skipped.

    Returns the path written, or ``None`` when Pillow is unavailable — the
    caller should treat that as a missing convenience, not a failed run.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    import numpy as np

    grey = _to_8bit(image)
    canvas = Image.fromarray(grey).convert("RGB")
    draw = ImageDraw.Draw(canvas)

    height, width = grey.shape
    bar = choose_bar_length(pixel_size_m, width) if pixel_size_m else None

    if bar is not None:
        _length_m, length_px, label = bar
        margin = max(8, width // 40)
        thickness = max(3, height // 120)
        x1 = width - margin
        x0 = x1 - length_px
        y1 = height - margin
        y0 = y1 - thickness

        # Drawn on a dark plate rather than straight onto the image: a white
        # bar over a bright region of a micrograph is invisible, and the one
        # thing a scale bar must never be is unreadable.
        pad = max(4, thickness)
        draw.rectangle(
            [x0 - pad, y0 - pad - 14, x1 + pad, y1 + pad],
            fill=(0, 0, 0),
        )
        draw.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))
        draw.text((x0, y0 - pad - 13), label, fill=(255, 255, 255))

    target = Path(path)
    canvas.save(target, format=fmt.upper() if fmt.lower() != "tiff" else "TIFF")
    return target
