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
class ParticleSurvey:
    """Survey image + detected particles, before any per-particle acquisition.

    Mutable on purpose: the operator can edit ``particles_pixel`` between
    ``survey_for_particles`` and ``run_particle_loop`` — e.g. to subset
    the list, or to re-run particle detection at a different threshold
    and overwrite the field.
    """

    survey: HAADFFrame
    particles_pixel: list[tuple[int, int, int]]  # (y, x, radius)
    survey_dwell_s: float
    shape: tuple[int, int]
    offset: tuple[float, float]
    detection_params: dict


@dataclass(slots=True)
class ParticleLoopResult:
    survey: HAADFFrame
    particles_pixel: list[tuple[int, int, int]]  # (y, x, radius)
    acquisitions: list[ParticleAcquisition] = field(default_factory=list)


def survey_for_particles(
    microscope: STEMImager,
    *,
    survey_dwell: float = 3e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    log_min_sigma: float = 1.0,
    log_max_sigma: float = 50.0,
    log_num_sigma: int = 10,
    log_threshold: float = 0.2,
    log_overlap: float = 0.5,
) -> ParticleSurvey:
    """Acquire a survey HAADF and detect particles. Returns a
    ``ParticleSurvey`` for inspection. Does not move the beam or acquire
    anything per-particle — that's the job of ``run_particle_loop``.

    Use this when you want to review (and possibly subset / re-detect)
    the particle list before committing to a per-particle acquisition
    loop. The returned object is mutable: edit ``particles_pixel`` in
    place to subset.
    """
    survey = microscope.acquire_haadf(survey_dwell, shape, offset)
    finder = ParticleFinding(survey.image)
    blobs = finder.log_blob_detection(
        min_sigma=log_min_sigma,
        max_sigma=log_max_sigma,
        num_sigma=log_num_sigma,
        threshold=log_threshold,
        overlap=log_overlap,
    )
    return ParticleSurvey(
        survey=survey,
        particles_pixel=blobs,
        survey_dwell_s=survey_dwell,
        shape=shape,
        offset=offset,
        detection_params={
            "method": "log_blob_detection",
            "log_min_sigma": log_min_sigma,
            "log_max_sigma": log_max_sigma,
            "log_num_sigma": log_num_sigma,
            "log_threshold": log_threshold,
            "log_overlap": log_overlap,
        },
    )


def redetect_particles(
    survey: ParticleSurvey,
    *,
    log_min_sigma: float = 1.0,
    log_max_sigma: float = 50.0,
    log_num_sigma: int = 10,
    log_threshold: float = 0.2,
    log_overlap: float = 0.5,
) -> ParticleSurvey:
    """Re-run particle detection on an existing survey image at different
    parameters, without re-acquiring. Returns a new ``ParticleSurvey``
    with the same image but updated blob list and detection_params."""
    finder = ParticleFinding(survey.survey.image)
    blobs = finder.log_blob_detection(
        min_sigma=log_min_sigma,
        max_sigma=log_max_sigma,
        num_sigma=log_num_sigma,
        threshold=log_threshold,
        overlap=log_overlap,
    )
    return ParticleSurvey(
        survey=survey.survey,
        particles_pixel=blobs,
        survey_dwell_s=survey.survey_dwell_s,
        shape=survey.shape,
        offset=survey.offset,
        detection_params={
            "method": "log_blob_detection",
            "log_min_sigma": log_min_sigma,
            "log_max_sigma": log_max_sigma,
            "log_num_sigma": log_num_sigma,
            "log_threshold": log_threshold,
            "log_overlap": log_overlap,
        },
    )


def plot_survey(
    survey: ParticleSurvey,
    *,
    ax=None,
    show_indices: bool = True,
    color: str = "cyan",
    circle_lw: float = 1.0,
):
    """Display the survey HAADF with detected particles circled and
    optionally numbered. ``ax`` is a matplotlib Axes; one is created if
    not provided. Returns the Axes."""
    import matplotlib.pyplot as plt

    if ax is None:
        _, ax = plt.subplots(figsize=(7, 7))
    ax.imshow(survey.survey.image, cmap="gray")
    for i, (y, x, r) in enumerate(survey.particles_pixel):
        ax.add_patch(plt.Circle((x, y), r, color=color, fill=False, lw=circle_lw))
        if show_indices:
            ax.text(
                x + r + 2,
                y,
                str(i),
                color=color,
                fontsize=8,
                va="center",
            )
    ax.set_title(
        f"Survey HAADF — {len(survey.particles_pixel)} particles "
        f"(threshold={survey.detection_params.get('log_threshold')})"
    )
    return ax


def _pixel_to_beam_position_m(
    pixel: tuple[int, int],
    shape: tuple[int, int],
    pixel_size_m: float,
    rot90_k: int = 0,
) -> tuple[float, float]:
    """Convert a (row, col) pixel coordinate in the displayed HAADF image
    to ``(beam_x_m, beam_y_m)`` in server coordinates, accounting for
    ``rot90_k`` rotation applied to the raw image at acquire-time.

    Server convention (un-rotated frame): beam_x_m is the row direction,
    beam_y_m is the col direction; both measured from the image centre.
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


def run_particle_loop(
    microscope: STEMImager,  # also EDSSpectrometer; Diffractor required only when run_ed=True
    *,
    survey: Optional[ParticleSurvey] = None,
    particle_indices: Optional[list[int]] = None,
    # Survey + detection params — used only when ``survey`` is None.
    survey_dwell: float = 3e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    log_min_sigma: float = 1.0,
    log_max_sigma: float = 50.0,
    log_threshold: float = 0.2,
    # Per-particle acquisition params.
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

    Two modes:

    - **One-shot** (default): pass the microscope and detection params;
      this function acquires a survey, runs detection, and loops over
      every detected particle.
    - **Two-step / reviewed**: pre-compute a ``ParticleSurvey`` with
      ``survey_for_particles``, inspect / subset / re-detect, then pass
      it back here via ``survey=...``. Optionally pass
      ``particle_indices=[i, j, k]`` to acquire only on selected blobs.

    Returns a ``ParticleLoopResult`` listing the survey, the particles
    actually visited, and one ``ParticleAcquisition`` per visited particle.

    If ``save_dir`` is provided, one quantem archive per particle is
    written as ``<save_dir>/<save_basename>_{i}.zip``.
    """
    if run_eds and not isinstance(microscope, EDSSpectrometer):
        raise TypeError("run_eds=True requires an EDSSpectrometer microscope.")
    if run_ed and not isinstance(microscope, Diffractor):
        raise TypeError("run_ed=True requires a Diffractor microscope.")

    if survey is None:
        survey = survey_for_particles(
            microscope,
            survey_dwell=survey_dwell,
            shape=shape,
            offset=offset,
            log_min_sigma=log_min_sigma,
            log_max_sigma=log_max_sigma,
            log_threshold=log_threshold,
        )
        print(f"Detected {len(survey.particles_pixel)} particles.")

    blobs = survey.particles_pixel
    if particle_indices is not None:
        blobs = [blobs[i] for i in particle_indices]
        print(
            f"Acquiring on {len(blobs)} selected particles "
            f"(out of {len(survey.particles_pixel)})."
        )
    # Per-particle shape / offset come from the survey for consistency.
    shape = survey.shape
    offset = survey.offset

    result = ParticleLoopResult(
        survey=survey.survey,
        particles_pixel=blobs,
    )

    if save_dir is not None:
        Path(save_dir).mkdir(parents=True, exist_ok=True)

    rot90_k = int(getattr(microscope, "HAADF_ROT90_K", 0))

    for i, (y, x, _r) in enumerate(tqdm(blobs, desc="particles")):
        beam_x_m, beam_y_m = _pixel_to_beam_position_m(
            (y, x), shape, survey.survey.pixel_size_m, rot90_k=rot90_k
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
