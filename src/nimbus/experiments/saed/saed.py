"""Selected-area electron diffraction: one pattern, in TEM mode.

**Not point ED, and the difference is structural.** ``run_point_ed`` works in
STEM: it rasters a HAADF survey, parks the beam at a chosen position inside it,
and records a pattern from that point. The survey is what makes the pattern
locatable, and the beam position is the experiment's variable. That is the path
4D-STEM extends.

SAED has neither. Illumination is parallel, nothing is scanned, and the region
is chosen by the selected-area aperture and the stage -- both by hand, before
nimbus is asked for anything. There is no survey to take, because in TEM mode
there is no raster to take it with, and ``beam_position_m`` has nothing to
address.

So this acquires the pattern and records the state around it. What defines
*where* the pattern came from is the aperture and the stage, and both are
recorded rather than controlled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from ...metadata.sample import SampleSource
from ...metadata.snapshot import acquisition_metadata
from ...microscopes.capabilities import Diffractor
from ...microscopes.types import DiffractionFrame
from ...runs import Sink, run_context
from ...runs.storage import archived_run


@dataclass(slots=True)
class SAEDResult:
    """One diffraction pattern and the record written for it."""

    diffraction: DiffractionFrame
    metadata: dict[str, Any]
    directory: Optional[str]
    archive: Optional[str]
    run_id: Optional[str]


def run_saed(
    microscope: Diffractor,
    *,
    sample_id: str,
    exposure: float,
    note: Optional[str] = None,
    sample_source: Optional[SampleSource] = None,
    binning: int = 1,
    aperture_um: Optional[float] = None,
    data_root: Optional[str] = None,
    sink: Optional[Sink] = None,
    run_id: Optional[str] = None,
) -> SAEDResult:
    """Acquire one selected-area diffraction pattern and archive it.

    The instrument must already be in a diffraction mode and the selected-area
    aperture already chosen. nimbus reads the function mode and **refuses**
    rather than switching it: a pattern acquired in an imaging mode is an image,
    and an archive that called it diffraction would not be detectably wrong
    afterwards.

    ``aperture_um`` is the selected-area aperture size in micrometres, supplied
    by the operator. The instrument reports which aperture *position* is
    selected but not what size it is -- an index, like the camera-length
    selector -- so a physical size can only come from a person. Given one, it is
    archived and marked as operator-supplied; omitted, the archive carries the
    index alone and says the size is unknown. It is never inferred from the
    index.
    """
    if not isinstance(microscope, Diffractor):
        raise TypeError(
            f"{type(microscope).__name__} exposes no diffraction camera, so it "
            "cannot acquire SAED. Capabilities are asked for at connection; if "
            "a camera is fitted and this still refuses, the server may predate "
            "the diffraction routes."
        )

    _refuse_outside_diffraction(microscope)

    parameters: dict[str, Any] = {
        "modality": "saed",
        "exposure_s": float(exposure),
        "binning": int(binning),
        # Recorded so a reader knows the region was chosen by hand, and that
        # nothing in this run addressed a position. Absent this, "no beam
        # position" reads as a missing field rather than as an inapplicable one.
        "region_selected_by": "selected-area aperture and stage, set by operator",
    }
    if aperture_um is not None:
        parameters["sa_aperture_um"] = float(aperture_um)
        parameters["sa_aperture_um_provenance"] = "operator"

    metadata = acquisition_metadata(
        microscope,
        sample_id=sample_id,
        note=note,
        sample_source=sample_source,
        parameters=parameters,
    )

    with archived_run(
        "saed",
        sample_id=sample_id,
        run_id=run_id,
        data_root=data_root,
        sink=sink,
    ) as run_files:
        run_files.snapshot = metadata

        with run_context(
            "saed",
            sink=run_files.sink,
            snapshot=metadata,
            run_id=run_files.run_id,
            sample_id=sample_id,
        ):
            pattern = microscope.acquire_ed(exposure=exposure, binning=binning)
            run_files.sink.append(
                0, {"metadata": metadata, "diffraction": pattern}
            )

            # A quick-look image, and **deliberately without a scale bar.**
            # `offer_preview` draws one from a real-space pixel size, and a
            # diffraction pattern's axis is reciprocal -- a bar reading "200 nm"
            # across a pattern would be confidently, plausibly wrong, which is
            # the failure mode this package spends most of its care avoiding.
            #
            # The preview still earns its place: "is the frame black?" is the
            # question it answers, and a black frame went unnoticed through
            # several on-scope attempts before previews existed.
            run_files.offer_preview(pattern.image)

    return SAEDResult(
        diffraction=pattern,
        metadata=metadata,
        directory=run_files.directory,
        archive=run_files.archive,
        run_id=run_files.run_id,
    )


def _refuse_outside_diffraction(microscope: Any) -> None:
    """Refuse unless the column is in a diffraction mode.

    The same guard ``set_camera_length_mm`` applies, and for the same reason:
    the mode decides what the camera is looking at, and nimbus does not change
    it. Skipped only when the instrument cannot report a mode at all, which is
    an honest unknown rather than a licence to proceed silently.
    """
    read = getattr(microscope, "get_instrument_state", None)
    if read is None:
        return
    try:
        state = read() or {}
    except Exception:
        return

    mode = state.get("function_mode")
    if mode is None:
        return
    if "DIFF" not in str(mode).upper():
        raise RuntimeError(
            f"the instrument reports function mode {mode!r}, which is not a "
            "diffraction mode. SAED needs the column in DIFF; nimbus reads the "
            "mode and does not change it, because a pattern acquired in an "
            "imaging mode is an image and the archive would call it "
            "diffraction. Switch the mode on the instrument and re-run."
        )
