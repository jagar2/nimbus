"""Particle-loop experiment: find particles in a survey HAADF, then
revisit each one for HAADF + EDS (+ optional ED).

Ported from ``action/haadf_eds_ed.ipynb``. Combines:
  - HAADF survey
  - ParticleFinding (LoG blob detection)
  - per-particle: park beam, acquire HAADF + EDS (+ optional ED)
  - saving (one quantem archive per particle)

⚠ Safety: ED defaults to off in this loop. Enable only with a scientist
present (per the testing-log constraint).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
from tqdm.auto import tqdm

from ...microscopes.capabilities import (
    Diffractor,
    EDSSpectrometer,
    STEMImager,
)
from ...microscopes.types import (
    DiffractionFrame,
    EDSSpectrum,
    HAADFFrame,
)
from ...processing.particle_finding import ParticleFinding


@dataclass(slots=True)
class ParticleAcquisition:
    """Per-particle data + metadata from one loop iteration."""

    particle_index: int
    beam_position_m: tuple[float, float]
    pixel_position: tuple[int, int]
    haadf: HAADFFrame
    eds: Optional[EDSSpectrum]
    ed: Optional[DiffractionFrame]


@dataclass(slots=True)
class ParticleLoopResult:
    survey: HAADFFrame
    particles_pixel: list[tuple[int, int, int]]  # (y, x, radius)
    acquisitions: list[ParticleAcquisition] = field(default_factory=list)


def _pixel_to_beam_position_m(
    pixel: tuple[int, int],
    shape: tuple[int, int],
    pixel_size_m: float,
) -> tuple[float, float]:
    """Image origin is the centre of the frame. Convert (row, col) pixel
    coords to (x_m, y_m) relative to centre."""
    rows, cols = shape
    row, col = pixel
    x_m = (col - cols / 2.0) * pixel_size_m
    y_m = (row - rows / 2.0) * pixel_size_m
    return float(x_m), float(y_m)


def run_particle_loop(
    microscope: STEMImager,  # also EDSSpectrometer; Diffractor required only when run_ed=True
    *,
    survey_dwell: float = 3e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    log_min_sigma: float = 1.0,
    log_max_sigma: float = 50.0,
    log_threshold: float = 0.2,
    per_particle_haadf_dwell: float = 3e-5,
    run_eds: bool = True,
    eds_dwell: float = 5.0,
    dispersion_index: int = 13,
    spot_size: int = 3,
    run_ed: bool = False,
    ed_exposure: float = 0.5,
    ed_image_size: int = 2,
    ed_binning: int = 2,
    save_dir: Optional[str] = None,
    save_basename: str = "particle",
) -> ParticleLoopResult:
    """Survey HAADF → particle finding → per-particle multi-modal acquisition.

    Returns a ``ParticleLoopResult`` listing the survey, detected particles,
    and one ``ParticleAcquisition`` per particle.

    If ``save_dir`` is provided, one quantem archive per particle is written
    as ``<save_dir>/<save_basename>_{i}.zip``.
    """
    if run_eds and not isinstance(microscope, EDSSpectrometer):
        raise TypeError("run_eds=True requires an EDSSpectrometer microscope.")
    if run_ed and not isinstance(microscope, Diffractor):
        raise TypeError("run_ed=True requires a Diffractor microscope.")

    survey = microscope.acquire_haadf(survey_dwell, shape, offset)
    finder = ParticleFinding(survey.image)
    blobs = finder.log_blob_detection(
        min_sigma=log_min_sigma,
        max_sigma=log_max_sigma,
        threshold=log_threshold,
    )
    print(f"Detected {len(blobs)} particles.")

    result = ParticleLoopResult(
        survey=survey,
        particles_pixel=blobs,
    )

    if save_dir is not None:
        Path(save_dir).mkdir(parents=True, exist_ok=True)

    for i, (y, x, _r) in enumerate(tqdm(blobs, desc="particles")):
        beam_x_m, beam_y_m = _pixel_to_beam_position_m(
            (y, x), shape, survey.pixel_size_m
        )

        # HAADF re-acquire with beam parked at the particle.
        haadf = microscope.acquire_haadf(
            dwell=per_particle_haadf_dwell,
            shape=shape,
            offset=offset,
            park_beam_at=(beam_x_m, beam_y_m),
        )

        eds: Optional[EDSSpectrum] = None
        if run_eds:
            eds = microscope.acquire_eds(  # type: ignore[union-attr]
                beam_position=(beam_x_m, beam_y_m),
                dwell=eds_dwell,
                dispersion_index=dispersion_index,
                spot_size=spot_size,
            )

        ed: Optional[DiffractionFrame] = None
        if run_ed:
            ed = microscope.acquire_ed(  # type: ignore[union-attr]
                exposure=ed_exposure,
                image_size=ed_image_size,
                binning=ed_binning,
                spot_size=spot_size,
            )

        acq = ParticleAcquisition(
            particle_index=i,
            beam_position_m=(beam_x_m, beam_y_m),
            pixel_position=(y, x),
            haadf=haadf,
            eds=eds,
            ed=ed,
        )
        result.acquisitions.append(acq)

        if save_dir is not None:
            from ...datasave.save import save_quantem

            save_quantem(
                str(Path(save_dir) / f"{save_basename}_{i:04d}.zip"),
                haadf_image=haadf.image,
                pixel_to_m=haadf.pixel_size_m,
                eds_spectrum=eds.counts if eds is not None else None,
                dispersion_ev=eds.dispersion_ev if eds is not None else None,
                ed_image=ed.image if ed is not None else None,
                pixel_to_inv_nm=ed.pixel_to_inv_nm if ed is not None else None,
                metadata={
                    "particle_index": i,
                    "beam_position_m": (beam_x_m, beam_y_m),
                    "pixel_position": (int(y), int(x)),
                    "survey_dwell_s": survey_dwell,
                    "haadf_dwell_s": per_particle_haadf_dwell,
                    "eds_dwell_s": eds_dwell if run_eds else None,
                    "dispersion_index": dispersion_index if run_eds else None,
                    "ed_exposure_s": ed_exposure if run_ed else None,
                    "spot_size": spot_size,
                },
                mode="o",
            )

    return result
