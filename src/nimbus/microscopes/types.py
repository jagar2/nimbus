from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np


@dataclass(slots=True)
class StagePosition:
    """Five-axis TFS stage position. Linear axes in metres, tilts in radians."""

    x: float
    y: float
    z: float
    alpha: float
    beta: float


@dataclass(slots=True)
class HAADFFrame:
    """Single HAADF acquisition.

    ``rot90_k`` records the number of CCW 90-degree rotations **already applied
    to** ``image`` at acquire time, so the frame is self-describing. Without it
    a frame cannot state its own orientation, and any pixel -> beam conversion
    has to interrogate the instrument instead — which silently returns wrong
    coordinates for a frame that was saved, passed around, or acquired by a
    differently-configured client. Pass it to
    ``geometry.pixel_to_beam_position_m``.
    """

    image: np.ndarray
    pixel_size_m: float
    unit: str
    rot90_k: int = 0


@dataclass(slots=True)
class EDSSpectrum:
    """Single EDS spectrum."""

    counts: np.ndarray
    dispersion_ev: float
    offset_ev: float


@dataclass(slots=True)
class EDSMap:
    """Hyperspectral EDS map: one spectrum per scan position, plus a companion
    HAADF survey acquired over the same field of view for spatial reference.

    ``cube`` is the spectrum image shaped ``(rows, cols, channels)``;
    ``beam_positions_m`` holds the ``(beam_x_m, beam_y_m)`` actually used at
    each grid point so the map stays registered to ``haadf``.
    """

    cube: np.ndarray  # (rows, cols, channels)
    dispersion_ev: float
    offset_ev: float
    haadf: HAADFFrame
    beam_positions_m: np.ndarray  # (rows, cols, 2)
    scan_shape: tuple[int, int]  # (rows, cols)

    #: Where the map sits in its own survey: ``(left, top, width, height)`` in
    #: pixels of ``haadf.image`` **as returned**, rotation already applied.
    #:
    #: This is what lets a map be drawn as a box on its survey. Without it a
    #: spectrum image records what was collected but not where, which no
    #: amount of later processing can recover — the survey and the cube are
    #: both intact and the relationship between them is simply gone.
    #:
    #: ``None`` where the mechanism does not report one: the software-rastered
    #: path knows its positions in metres instead (``beam_positions_m``), and
    #: on JEOL the reverse is true.
    region_px: tuple[int, int, int, int] | None = None


@dataclass(slots=True)
class DiffractionFrame:
    """Single electron-diffraction pattern."""

    image: np.ndarray
    pixel_to_inv_nm: float
    unit: str


class ScreenPosition(str, Enum):
    UP = "up"
    DOWN = "down"
    MOVING = "moving"
    UNKNOWN = "unknown"
