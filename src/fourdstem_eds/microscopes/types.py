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
