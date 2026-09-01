from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ...metadata.conventions import validate_sample_id
from ...metadata.sample import SampleSource
from ...metadata.snapshot import acquisition_metadata
from ...microscopes.capabilities import EDSSpectrometer, STEMImager
from ...microscopes.geometry import pixel_to_beam_position_m
from ...microscopes.types import EDSSpectrum, HAADFFrame
from ...runs import Sink, run_context
from ...runs.storage import archived_run


@dataclass(slots=True)
class PointSpectrum:
    point_index: int
    pixel_position: tuple[int, int]
    beam_position_m: tuple[float, float]
    eds: EDSSpectrum


@dataclass(slots=True)
class PointStudyResult:
    survey: HAADFFrame
    points: list[PointSpectrum] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    aborted: bool = False


def run_point_study(
    microscope: STEMImager,
    *,
    sample_id: str,
    points_pixel: list[tuple[int, int]],
    note: str | None = None,
    sample_source: SampleSource | None = None,
    survey: Optional[HAADFFrame] = None,
    haadf_dwell: float = 3e-5,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    eds_dwell: float = 50.0,
    dispersion_index: int = 13,
    spot_size: int = 3,
    data_root: Optional[str] = None,
    save_basename: str = "point_study",
    sink: Optional[Sink] = None,
    run_id: Optional[str] = None,
    elements: Optional[list[str]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_point: Optional[Callable[[int, int, tuple[int, int]], None]] = None,
) -> PointStudyResult:
    """One survey, one spectrum per point, one archived run.

    ``points_pixel`` are (y, x) pixel coordinates on the survey frame; each
    spectrum is archived with its point index, pixel and beam position so the
    study reads back as "these spectra, at these places on this image". Pass
    ``survey=`` to study points picked on an already-acquired frame (the
    companion does this — no second exposure); omit it to acquire one here.
    ``on_point(i, total, (y, x))`` fires as the beam reaches each point —
    the companion's audibility hook, same idea as the map's ``on_progress``.
    """
    validate_sample_id(sample_id)

    points = [(int(y), int(x)) for y, x in points_pixel]
    if not points:
        raise ValueError(
            "a point study needs at least one point — an empty list would "
            "archive a run with a survey and no spectra."
        )
    if not isinstance(microscope, EDSSpectrometer):
        raise TypeError("a point study requires an EDSSpectrometer microscope.")
    if hasattr(microscope, "acquire_eds_with_survey"):
        raise ValueError(
            "this instrument positions EDS through an external scan "
            "controller, which addresses the field as a fraction in "
            "[-1, 1] rather than in metres, and a point study has no "
            "beam_fraction path. Metres cannot be converted here: the "
            "controller's pixel calibration is a separate, unmeasured "
            "quantity, and silently reusing the survey's metres would "
            "put every spectrum near the field centre."
        )

    total = len(points)
    acquire_survey = survey is None

    with archived_run(
        "point_study",
        sample_id=sample_id,
        run_id=run_id,
        data_root=data_root,
        sink=sink,
    ) as run_files:
        sink = run_files.sink

        with run_context(
            "point_study",
            sink=sink,
            run_id=run_files.run_id,
            sample_id=sample_id,
            points=total,
        ) as run:
            if survey is None:
                survey = microscope.acquire_haadf(haadf_dwell, shape, offset)
            run_files.offer_preview(survey.image, survey.pixel_size_m)

            survey_shape = tuple(int(n) for n in survey.image.shape[:2])
            pixel_size_m = float(survey.pixel_size_m)
            rot90_k = int(getattr(survey, "rot90_k", 0) or 0)

            survey_metadata = acquisition_metadata(
                microscope,
                sample_id=sample_id,
                note=note,
                sample_source=sample_source,
                elements=elements,
                parameters={
                    "haadf_dwell_s": haadf_dwell if acquire_survey else None,
                    "points": total,
                    "eds_dwell_s": eds_dwell,
                    "dispersion_index": dispersion_index,
                    "spot_size": spot_size,
                },
            )

            if sink is not None:
                sink.append(
                    0,
                    {
                        "haadf": survey,
                        "metadata": survey_metadata,
                        "_filename": f"{save_basename}_survey",
                    },
                )
            run.step_done()

            result = PointStudyResult(survey=survey, metadata=survey_metadata)

            for i, (y, x) in enumerate(points):
                if should_stop is not None and should_stop():
                    result.aborted = True
                    run_files.mark_incomplete()
                    break
                beam_x_m, beam_y_m = pixel_to_beam_position_m(
                    (y, x), survey_shape, pixel_size_m, rot90_k=rot90_k
                )
                run.log.step(i, pixel=(y, x))

                eds = microscope.acquire_eds(
                    beam_position=(beam_x_m, beam_y_m),
                    dwell=eds_dwell,
                    dispersion_index=dispersion_index,
                    spot_size=spot_size,
                )

                point_metadata = acquisition_metadata(
                    microscope,
                    sample_id=sample_id,
                    note=note,
                    sample_source=sample_source,
                    elements=elements,
                    parameters={
                        "point_index": i,
                        "pixel_position": (y, x),
                        "beam_position_m": (beam_x_m, beam_y_m),
                        "eds_dwell_s": eds_dwell,
                        "dispersion_index": dispersion_index,
                        "spot_size": spot_size,
                    },
                )

                point: dict[str, Any] = {
                    "point_index": i,
                    "x_px": float(x),
                    "y_px": float(y),
                    "beam_x_m": beam_x_m,
                    "beam_y_m": beam_y_m,
                }

                if sink is not None:
                    sink.append(
                        i + 1,
                        {
                            "eds": eds,
                            "point": point,
                            "metadata": point_metadata,
                            "_filename": f"{save_basename}_{i:04d}",
                        },
                    )

                result.points.append(
                    PointSpectrum(
                        point_index=i,
                        pixel_position=(y, x),
                        beam_position_m=(beam_x_m, beam_y_m),
                        eds=eds,
                    )
                )
                run.step_done()

                if on_point is not None:
                    on_point(i + 1, total, (y, x))

    return result
