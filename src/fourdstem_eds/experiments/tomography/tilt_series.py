"""HAADF tilt-series acquisition for tomography.

Ported from ``action/tomography_v1.ipynb`` with the manual ``input()``
checkpoint replaced by automated cross-correlation alignment via the
``stage_alignment`` workflow.

Flow per tilt step:
  1. Start live scan so the operator can watch the column.
  2. Tilt alpha by ``delta_alpha``, optionally with explicit ``speed``.
  3. Optionally wait ``settle_seconds`` for stage relaxation.
  4. Stop live scan.
  5. Acquire a HAADF frame.
  6. If ``align_to_reference``: cross-correlate against the previous tilt's
     frame, issue corrective XY moves until residual < ``alignment_tolerance_m``.
  7. Save (HAADF only — EDS / ED are not part of standard tilt series).

⚠ Safety: the loop tilts the alpha axis cumulatively. If you give a
``tilt_steps`` list whose cumulative sum exceeds your holder's safe tilt
range, this will collide with the pole pieces. Validate ``np.cumsum(tilt_steps)``
before running and pick conservative ``speed`` values.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from tqdm.auto import tqdm

from ...microscopes.capabilities import LiveScannable, STEMImager, Tiltable
from ...microscopes.types import HAADFFrame, StagePosition
from ...workflows.stage_alignment import AlignmentResult, align_to_reference


@dataclass(slots=True)
class TiltAcquisition:
    tilt_index: int
    alpha_radians: float
    stage_position: StagePosition
    haadf: HAADFFrame
    alignment: Optional[AlignmentResult]


@dataclass(slots=True)
class TiltSeriesResult:
    tilt_steps_radians: tuple[float, ...]
    cumulative_alpha_radians: tuple[float, ...]
    acquisitions: list[TiltAcquisition] = field(default_factory=list)


def run_tilt_series(
    microscope: STEMImager,  # also Tiltable; also LiveScannable if use_live_scan=True
    *,
    tilt_steps_radians: Sequence[float],
    haadf_dwell: float = 3e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    use_live_scan: bool = True,
    live_dwell: float = 1.25e-7,
    settle_seconds: float = 0.0,
    tilt_speed: Optional[float] = None,
    align: bool = True,
    alignment_tolerance_m: float = 1e-8,
    alignment_max_corrections: int = 3,
    save_dir: Optional[str] = None,
    save_basename: str = "tilt",
) -> TiltSeriesResult:
    """Walk a tilt schedule with optional live-scan + automated alignment.

    Parameters
    ----------
    tilt_steps_radians
        Deltas to apply to alpha at each step. Typically the first is 0
        (no tilt — capture reference) and subsequent steps are e.g.
        ``np.deg2rad(5)`` for a 5-degree-per-step series.
    use_live_scan
        Engages ``start_live_scan`` before each move so the operator sees
        what's happening, ``stop_live_scan`` before the still acquisition.
        Requires a ``LiveScannable`` microscope.
    align
        If True, run cross-correlation alignment after each tilt step
        against the *previous step's* HAADF. The first step has nothing
        to align against and is skipped.
    """
    if not isinstance(microscope, Tiltable):
        raise TypeError("run_tilt_series requires a Tiltable microscope.")
    if use_live_scan and not isinstance(microscope, LiveScannable):
        raise TypeError("use_live_scan=True requires a LiveScannable microscope.")

    cumulative = tuple(float(x) for x in np.cumsum(tilt_steps_radians))
    result = TiltSeriesResult(
        tilt_steps_radians=tuple(float(s) for s in tilt_steps_radians),
        cumulative_alpha_radians=cumulative,
    )

    if save_dir is not None:
        Path(save_dir).mkdir(parents=True, exist_ok=True)

    prev_frame: Optional[HAADFFrame] = None

    for i, delta_alpha in enumerate(tqdm(tilt_steps_radians, desc="tilt steps")):
        if use_live_scan:
            microscope.start_live_scan(live_dwell, shape, offset)  # type: ignore[union-attr]

        if delta_alpha != 0.0:
            microscope.move_stage_by(da=float(delta_alpha), speed=tilt_speed)

        if settle_seconds > 0:
            time.sleep(settle_seconds)

        if use_live_scan:
            microscope.stop_live_scan()  # type: ignore[union-attr]

        frame = microscope.acquire_haadf(haadf_dwell, shape, offset)

        alignment: Optional[AlignmentResult] = None
        if align and prev_frame is not None:
            alignment = align_to_reference(
                microscope,
                reference=prev_frame,
                dwell=haadf_dwell,
                shape=shape,
                offset=offset,
                tolerance_m=alignment_tolerance_m,
                max_corrections=alignment_max_corrections,
                speed=tilt_speed,
            )
            frame = alignment.final_frame

        position = microscope.get_stage_position()
        acq = TiltAcquisition(
            tilt_index=i,
            alpha_radians=float(position.alpha),
            stage_position=position,
            haadf=frame,
            alignment=alignment,
        )
        result.acquisitions.append(acq)
        prev_frame = frame

        if save_dir is not None:
            from ...datasave.save import save_quantem

            save_quantem(
                str(Path(save_dir) / f"{save_basename}_{i:03d}_alpha{np.rad2deg(position.alpha):+06.2f}deg.zip"),
                haadf_image=frame.image,
                pixel_to_m=frame.pixel_size_m,
                metadata={
                    "tilt_index": i,
                    "alpha_radians": float(position.alpha),
                    "alpha_degrees": float(np.rad2deg(position.alpha)),
                    "stage_x_m": float(position.x),
                    "stage_y_m": float(position.y),
                    "stage_z_m": float(position.z),
                    "stage_beta_radians": float(position.beta),
                    "haadf_dwell_s": haadf_dwell,
                    "alignment_corrective_moves": (
                        alignment.corrective_moves if alignment is not None else None
                    ),
                    "alignment_residual_m": (
                        list(alignment.residual_shift_m) if alignment is not None else None
                    ),
                },
                mode="o",
            )

    return result
