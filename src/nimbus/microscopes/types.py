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
    """Single HAADF acquisition."""

    image: np.ndarray
    pixel_size_m: float
    unit: str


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
