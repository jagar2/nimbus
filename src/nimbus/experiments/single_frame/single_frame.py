"""One HAADF frame, archived. The smallest complete acquisition.

Every other experiment here sequences several acquisitions; this one does not,
and that makes it the thing to reach for when the question is "does the whole
path work" rather than "what is on this specimen". It is what a bring-up
session should run first, and what a regression should be reproduced with.

It is also the only experiment that **inserts the detector itself**. Elsewhere
that is deliberately left to the workflow, because sequencing modalities is a
workflow concern and burying a physical motion inside an acquire call is how it
stops being visible — a diffraction pattern taken through an inserted HAADF is
the failure that reasoning protects against. Here there is exactly one
modality and no sequence, so the ambiguity does not arise: a HAADF acquisition
needs the HAADF in the beam, and nothing follows it. The archive records
whether the insertion happened, so it is visible after the fact rather than
implicit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ...metadata.conventions import validate_sample_id
from ...metadata.sample import SampleSource
from ...metadata.snapshot import acquisition_metadata, add_fluence
from ...microscopes.capabilities import DetectorMechanics, STEMImager
from ...microscopes.types import HAADFFrame
from ...runs import Sink, run_context
from ...runs.storage import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    PREVIEW_STEM,
    STORE_NAME,
    run_directory,
)


@dataclass(slots=True)
class SingleFrameResult:
    haadf: HAADFFrame
    metadata: dict
    #: Quick-look image, or ``None`` if not requested or Pillow was missing.
    preview: Optional[Path] = None
    #: Directory holding the store, the archive and the manifest. ``None`` when
    #: the caller supplied its own sink and no run directory was created.
    directory: Optional[Path] = None
    archive: Optional[Path] = None
    run_id: str = ""


def _write_manifest(directory: Path, payload: dict[str, Any]) -> Path:
    """A small flat record beside the run, for enumeration without HDF5.

    Deliberately **not** authoritative — the ``.nxs`` holds the metadata, and
    anything here that contradicts it is wrong by definition. Its only job is
    to let a later catalog sweep list runs, and see which ones completed,
    without opening every archive.
    """
    path = directory / MANIFEST_NAME
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def run_single_frame(
    microscope: STEMImager,
    *,
    sample_id: str,
    sample_source: SampleSource | None = None,
    dwell: float = 7e-6,
    shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    insert_detector: bool = True,
    preview: str | None = "png",
    sink: Optional[Sink] = None,
    data_root: str | Path | None = None,
    run_id: Optional[str] = None,
) -> SingleFrameResult:
    """Acquire one HAADF frame and archive it as NXem.

    With no ``sink``, a run directory is created under the data root and both
    artifacts are written into it — a Zarr working store and a packaged
    ``.nxs``. Pass a ``sink`` to take over archiving entirely, in which case
    nothing is written to the data root and ``directory`` comes back ``None``.

    ``preview`` writes a stretched 8-bit image with a scale bar beside the
    archive, for looking at rather than analysing. Pass ``None`` to skip it.
    It is best-effort: if Pillow is absent the acquisition still succeeds and
    the preview is simply reported as not written.

    ``insert_detector`` is honoured only when the microscope actually declares
    ``DetectorMechanics``; on an instrument that cannot report or move its
    detector it is silently inapplicable rather than an error, because the
    acquisition may well still work.
    """
    # Before the instrument is touched: a malformed identifier found after an
    # acquisition is an acquisition wasted, and this one also has to be usable
    # as a directory name.
    validate_sample_id(sample_id)

    rows, cols = int(shape[0]), int(shape[1])
    if rows != cols:
        raise ValueError(
            "non-square shapes are not supported on JEOL and are refused here "
            "for every vendor, so a script written against one instrument does "
            "not fail only on the other. Asked for %dx%d." % (rows, cols)
        )

    # Detector first, so the frame is acquired through it rather than around it.
    inserted_here = False
    detector_known: bool | None = None
    if isinstance(microscope, DetectorMechanics):
        detector_known = bool(microscope.get_detector_inserted())
        if insert_detector and not detector_known:
            microscope.insert_detector()
            inserted_here = True
            detector_known = True

    parameters = {
        "dwell_s": dwell,
        "shape": [rows, cols],
        "offset": list(offset),
        # Recorded so the archive says whether this run moved the detector.
        # An insertion that leaves no trace is the thing the exclusion list
        # existed to prevent.
        "detector_inserted_by_run": inserted_here,
        "detector_inserted": detector_known,
    }

    metadata = acquisition_metadata(
        microscope,
        sample_id=sample_id,
        sample_source=sample_source,
        parameters=parameters,
    )

    owns_sink = sink is None
    directory: Optional[Path] = None
    archive: Optional[Path] = None
    preview_path: Optional[Path] = None
    resolved_run_id = run_id

    if owns_sink:
        from ...nxem.sink import ZarrSink
        from ...runs.sink import new_run_id

        resolved_run_id = run_id or new_run_id()
        directory = run_directory(
            sample_id, resolved_run_id, root=data_root, create=True
        )
        sink = ZarrSink(directory / STORE_NAME)

    with run_context(
        "single_frame",
        sink=sink,
        snapshot=metadata,
        run_id=resolved_run_id,
        sample_id=sample_id,
    ) as run:
        frame = microscope.acquire_haadf(dwell=dwell, shape=(rows, cols), offset=offset)

        # Dose needs an area, and the area only exists once the frame reports
        # its own pixel size. Filled in place before the payload is written, so
        # the archive carries it rather than a null the reader has to complete.
        add_fluence(metadata, frame.pixel_size_m)
        # The payload keys are the sink's contract; an unknown one is refused
        # rather than silently dropped, which is what once made real runs
        # archive metadata and no data at all.
        sink.append(0, {"metadata": metadata, "haadf": frame})
        resolved_run_id = run.run_id

    # Packaging happens after the context, so the store is closed and
    # consolidated before it is read. Both artifacts are kept: the store is the
    # resume record and the crash-safe copy, and re-packaging after a schema
    # fix needs it.
    if owns_sink and directory is not None:
        from ...nxem.package import package

        store = directory / STORE_NAME
        archive = directory / ARCHIVE_NAME
        package(store, archive)

        if preview:
            from ...nxem.preview import write_preview

            preview_path = write_preview(
                frame.image,
                directory / f"{PREVIEW_STEM}.{preview}",
                pixel_size_m=frame.pixel_size_m,
                fmt=preview,
            )

        _write_manifest(
            directory,
            {
                "run_id": resolved_run_id,
                "sample_id": sample_id,
                "experiment": "single_frame",
                "started_utc": metadata.get("timestamp_utc"),
                "vendor": metadata.get("vendor"),
                "instrument_model": metadata.get("instrument_model"),
                "files": {
                    "store": STORE_NAME,
                    "archive": ARCHIVE_NAME,
                    **(
                        {"preview": preview_path.name}
                        if preview_path is not None
                        else {}
                    ),
                },
                # Mirrors the store's own flag so an interrupted run is visible
                # from a directory listing, not only from inside Zarr attrs.
                "complete": bool(getattr(sink, "closed", False))
                and not bool(getattr(sink, "_failed", False)),
            },
        )

    return SingleFrameResult(
        haadf=frame,
        metadata=metadata,
        preview=preview_path,
        directory=directory,
        archive=archive,
        run_id=resolved_run_id,
    )
