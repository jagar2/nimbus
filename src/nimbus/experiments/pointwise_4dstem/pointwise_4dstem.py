"""Point-by-point 4D-STEM: one survey, then a parked beam and a pattern per point.

The capture that follows the nanobeam alignment: the quasi-parallel probe is
parked on a grid over the survey field and the bottom camera (TVCAM_B on the
F200) records one diffraction pattern at each point. The result is a datacube
``(scan_rows, scan_cols, det_rows, det_cols)`` in the run's store, written
pattern by pattern so a run that stops keeps everything it took.

What keeps it honest:

- **One survey, then ``park_beam`` per point** -- no raster per point.
- **Size checked before the scan.** The first pattern sets the frame shape;
  the full cube's size is computed from it and refused above ``max_bytes``
  before any other point is taken. Bin or crop instead.
- **Camera protection.** Every pattern is checked for saturated pixels (the
  transmitted beam lands on the camera); above ``max_saturated_fraction`` the
  scan stops, keeping what it has.
- **Drift.** Every ``drift_every`` points the field is surveyed again and
  correlated with the first survey (``processing.drift``); positions are
  corrected only from a confident measurement, and every measurement is
  recorded, used or not.
- **A live check.** A virtual bright-field and dark-field image are built as
  patterns arrive (inside / outside the transmitted disc found on the first
  pattern), stored with the cube, and returned.

Not done here: the dose per point (the probe current is not readable on the
F200) and the time per point on the real column (measure it on the first
run; it is recorded per point).

Safety: this fires the bottom camera at every point. Run it with a scientist
present, as for every diffraction acquisition (SAFETY.md).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ...metadata.sample import SampleSource
from ...metadata.snapshot import acquisition_metadata
from ...microscopes.capabilities import BeamParker, Diffractor, STEMImager
from ...microscopes.geometry import pixel_to_beam_position_m
from ...microscopes.types import HAADFFrame
from ...nxem.datacube import DatacubeWriter
from ...processing.drift import measure_drift
from ...processing.probe_metrics import measure_disc
from ...runs import Sink, run_context
from ...runs.storage import archived_run


class CameraProtectionStop(RuntimeError):
    """A pattern saturated the camera; the scan stopped, keeping what it had."""


@dataclass
class Pointwise4DResult:
    survey: HAADFFrame
    #: (scan_rows, scan_cols, det_rows, det_cols), as stored.
    cube_shape: tuple[int, ...]
    #: Which points hold a pattern.
    done: np.ndarray
    #: Planned positions plus drift correction, metres, (rows, cols, 2).
    positions_m: np.ndarray
    virtual_bf: np.ndarray
    virtual_df: np.ndarray
    #: One row per drift measurement: point index, d_row, d_col, confidence, used.
    drift_log: list[tuple[int, float, float, float, bool]] = field(default_factory=list)
    seconds_per_point: np.ndarray | None = None
    run_id: str | None = None


def scan_grid_m(scan_shape: tuple[int, int], step_m: float,
                centre_m: tuple[float, float] = (0.0, 0.0)) -> tuple[np.ndarray, np.ndarray]:
    """Beam positions along rows (x) and columns (y), centred on ``centre_m``."""
    rows, cols = (int(v) for v in scan_shape)
    xs = centre_m[0] + (np.arange(rows) - (rows - 1) / 2.0) * step_m
    ys = centre_m[1] + (np.arange(cols) - (cols - 1) / 2.0) * step_m
    return xs, ys


def scan_order(scan_shape: tuple[int, int], order: str = "serpentine") -> list[tuple[int, int]]:
    """Visiting order. Serpentine avoids a long flyback at the end of each row."""
    rows, cols = (int(v) for v in scan_shape)
    if order == "raster":
        return [(r, c) for r in range(rows) for c in range(cols)]
    if order == "serpentine":
        return [(r, c if r % 2 == 0 else cols - 1 - c) for r in range(rows) for c in range(cols)]
    raise ValueError(f"order must be 'serpentine' or 'raster', not {order!r}")


def _drift_m(drift, survey: HAADFFrame) -> tuple[float, float]:
    """A drift in displayed pixels -> beam metres, through the survey's rotation."""
    shape = survey.image.shape
    centre = (shape[0] // 2, shape[1] // 2)
    moved = (int(round(centre[0] + drift.d_row)), int(round(centre[1] + drift.d_col)))
    k = int(getattr(survey, "rot90_k", 0))
    a = pixel_to_beam_position_m(centre, shape, survey.pixel_size_m, k)
    b = pixel_to_beam_position_m(moved, shape, survey.pixel_size_m, k)
    # Sub-pixel part along the same axes.
    frac = (drift.d_row - round(drift.d_row), drift.d_col - round(drift.d_col))
    return (b[0] - a[0] + frac[0] * survey.pixel_size_m * (1 if k % 2 == 0 else 0),
            b[1] - a[1] + frac[1] * survey.pixel_size_m * (1 if k % 2 == 0 else 0))


def run_pointwise_4dstem(
    microscope: Any,
    *,
    sample_id: str,
    scan_shape: tuple[int, int],
    step_m: float,
    ed_exposure: float,
    survey_dwell: float,
    survey_shape: tuple[int, int] = (512, 512),
    centre_m: tuple[float, float] = (0.0, 0.0),
    ed_image_size: int | None = None,
    ed_binning: int | None = None,
    order: str = "serpentine",
    drift_every: int | None = None,
    drift_min_confidence: float = 0.5,
    max_saturated_fraction: float = 1e-4,
    max_bytes: float = 4e9,
    run_id: str | None = None,
    data_root: Any = None,
    sink: Sink | None = None,
    sample_source: SampleSource | None = None,
    elements: list[str] | str | None = None,
    note: str | None = None,
) -> Pointwise4DResult:
    for protocol, name in ((STEMImager, "STEMImager"), (BeamParker, "BeamParker"),
                           (Diffractor, "Diffractor")):
        if not isinstance(microscope, protocol):
            raise TypeError(f"point-by-point 4D-STEM needs a {name} microscope.")
    if drift_every is not None and drift_every < 1:
        raise ValueError("drift_every must be a positive number of points, or None")

    xs, ys = scan_grid_m(scan_shape, step_m, centre_m)
    points = scan_order(scan_shape, order)
    ed_kwargs: dict[str, Any] = {"exposure": ed_exposure}
    if ed_image_size is not None:
        ed_kwargs["image_size"] = ed_image_size
    if ed_binning is not None:
        ed_kwargs["binning"] = ed_binning

    with archived_run("pointwise_4dstem", sample_id=sample_id, run_id=run_id,
                      data_root=data_root, sink=sink) as run_files:
        with run_context("pointwise_4dstem", sink=run_files.sink, run_id=run_files.run_id,
                         sample_id=sample_id) as run:
            survey = microscope.acquire_haadf(dwell=survey_dwell, shape=survey_shape)
            run_files.offer_preview(survey.image, survey.pixel_size_m)

            # The grid must lie inside the surveyed field: park_beam addresses it.
            half_x = survey_shape[0] * survey.pixel_size_m / 2
            half_y = survey_shape[1] * survey.pixel_size_m / 2
            if np.max(np.abs(xs)) > half_x or np.max(np.abs(ys)) > half_y:
                raise ValueError(
                    f"the scan grid reaches {np.max(np.abs(xs)):.3g} x {np.max(np.abs(ys)):.3g} m "
                    f"from the centre; the survey field is ±{half_x:.3g} x ±{half_y:.3g} m"
                )

            # First pattern: sets the frame shape, the size check, and the
            # transmitted disc for the virtual detectors -- before the cube exists.
            r0, c0 = points[0]
            microscope.park_beam((float(xs[r0]), float(ys[c0])))
            t0 = time.monotonic()
            first = microscope.acquire_ed(**ed_kwargs)
            frame0 = np.asarray(first.image)
            cube_bytes = len(xs) * len(ys) * frame0.nbytes
            if cube_bytes > max_bytes:
                raise ValueError(
                    f"this scan would store {cube_bytes / 1e9:.2f} GB "
                    f"({len(xs)}x{len(ys)} patterns of {frame0.shape} {frame0.dtype}); "
                    f"the limit is {max_bytes / 1e9:.2f} GB. Bin or crop the camera, or scan "
                    "fewer points."
                )
            _check_saturation(frame0, max_saturated_fraction, 0)

            disc = measure_disc(frame0)
            yy, xx = np.mgrid[0:frame0.shape[0], 0:frame0.shape[1]]
            bf_mask = np.hypot(xx - disc.x, yy - disc.y) <= max(disc.diameter_px / 2, 1.0) * 1.2

            metadata = acquisition_metadata(
                microscope, sample_id=sample_id, note=note, sample_source=sample_source,
                elements=elements,
                parameters={
                    "scan_shape": list(scan_shape), "step_m": step_m,
                    "centre_m": list(centre_m), "order": order,
                    "ed_exposure_s": ed_exposure, "ed_image_size": ed_image_size,
                    "ed_binning": ed_binning, "survey_dwell_s": survey_dwell,
                    "survey_shape": list(survey_shape), "drift_every": drift_every,
                    "drift_min_confidence": drift_min_confidence,
                    "max_saturated_fraction": max_saturated_fraction,
                },
            )
            writer = DatacubeWriter.create(
                run_files.sink, 0, metadata, scan_axes_m=(xs, ys),
                frame_shape=frame0.shape, dtype=str(np.dtype(frame0.dtype)) if
                frame0.dtype.kind in "ui" else "float32", survey=survey,
            )

            n_rows, n_cols = len(xs), len(ys)
            positions = np.full((n_rows, n_cols, 2), np.nan)
            seconds = np.full((n_rows, n_cols), np.nan)
            vbf = np.zeros((n_rows, n_cols))
            vdf = np.zeros((n_rows, n_cols))
            drift_log: list[tuple[int, float, float, float, bool]] = []
            correction = (0.0, 0.0)

            def store(r: int, c: int, frame: np.ndarray, pos: tuple[float, float],
                      dt: float) -> None:
                writer.write(r, c, frame)
                positions[r, c] = pos
                seconds[r, c] = dt
                total = float(frame.sum())
                vbf[r, c] = float(frame[bf_mask].sum())
                vdf[r, c] = total - vbf[r, c]

            try:
                store(r0, c0, frame0, (float(xs[r0]), float(ys[c0])), time.monotonic() - t0)
                run.step_done()
                for index, (r, c) in enumerate(points[1:], start=1):
                    if drift_every and index % drift_every == 0:
                        again = microscope.acquire_haadf(dwell=survey_dwell, shape=survey_shape)
                        drift = measure_drift(survey.image, again.image)
                        used = drift.confidence >= drift_min_confidence
                        if used:
                            correction = _drift_m(drift, survey)
                        drift_log.append((index, drift.d_row, drift.d_col,
                                          drift.confidence, used))
                    target = (float(xs[r]) + correction[0], float(ys[c]) + correction[1])
                    t0 = time.monotonic()
                    microscope.park_beam(target)
                    frame = np.asarray(microscope.acquire_ed(**ed_kwargs).image)
                    _check_saturation(frame, max_saturated_fraction, index)
                    store(r, c, frame, target, time.monotonic() - t0)
                    run.step_done()
            finally:
                # Whatever was taken is described, including on a stop.
                writer.add_metadata(
                    positions_m=positions, seconds_per_point=seconds,
                    virtual_bright_field=vbf, virtual_dark_field=vdf,
                    drift_log=(np.array(drift_log, dtype=float) if drift_log
                               else np.zeros((0, 5))),
                    drift_log_columns="point_index, d_row_px, d_col_px, confidence, used",
                    bright_field_disc_px=[float(disc.x), float(disc.y), float(disc.diameter_px)],
                    positions_note="planned grid plus the drift correction in force",
                )

            return Pointwise4DResult(
                survey=survey, cube_shape=writer.shape, done=writer.done_mask(),
                positions_m=positions, virtual_bf=vbf, virtual_df=vdf,
                drift_log=drift_log, seconds_per_point=seconds, run_id=run_files.run_id,
            )


def _check_saturation(frame: np.ndarray, limit: float, index: int) -> None:
    if frame.dtype.kind not in "ui":
        return
    full = np.iinfo(frame.dtype).max
    fraction = float(np.mean(frame >= full))
    if fraction > limit:
        raise CameraProtectionStop(
            f"pattern {index}: {fraction:.2%} of the camera is saturated (limit "
            f"{limit:.2%}). Stopped to protect the camera; the points taken so far "
            "are kept. Shorten the exposure or reduce the beam current."
        )
