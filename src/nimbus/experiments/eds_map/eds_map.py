"""EDS-map experiment: acquire a hyperspectral spectrum image + companion HAADF.

Thin orchestrator over the two acquisition mechanisms (parallel to
``experiments/point_eds``):

  - ``method="rastered"`` → the client-side ``eds_map_scan`` workflow
    (mechanism A); works on any ``STEMImager + EDSSpectrometer``.
  - ``method="native"``   → the server-driven ``acquire_eds_map`` capability
    (mechanism B); requires an ``EDSMapper`` microscope.

Both produce the same :class:`EDSMap`. This wrapper picks the mechanism,
optionally persists the result, and is the recommended entry point.
"""

from __future__ import annotations

from typing import Callable, Optional

from ...metadata.conventions import validate_sample_id
from ...metadata.sample import SampleSource
from ...metadata.snapshot import acquisition_metadata
from ...microscopes.capabilities import BandedEDSMapper, EDSMapper, STEMImager
from ...microscopes.types import EDSMap
from ...runs import Sink, run_context
from ...runs.storage import archived_run, warn_save_dir_deprecated
from ...workflows.drift import DRIFT_BAND_TARGET_S, band_bounds
from ...workflows.eds_map_scan import eds_map_scan

#: Said wherever a drift-corrected map is described, until a scope session has
#: run one. Band cycling (an ``AcquireSet`` per band with ``ClearSeries``
#: between) and the beam shift's effect on subsequent TIA beam positions are
#: both argued for rather than measured.
DRIFT_UNVALIDATED_NOTE = "first hardware validation pending"

DRIFT_NEEDS_BANDS_REASON = (
    "drift correction needs a microscope that can acquire one row band at a "
    "time (acquire_eds_map_band, method='native'); this one acquires the whole "
    "grid in a single call, and there is no moment in it to correct anything"
)


def run_eds_map(
    microscope: STEMImager,  # also EDSSpectrometer (rastered) or EDSMapper (native)
    *,
    sample_id: str,
    note: str | None = None,
    sample_source: SampleSource | None = None,
    method: str = "rastered",
    scan_shape: tuple[int, int] = (32, 32),
    eds_dwell: float = 1.0,
    haadf_dwell: float = 3e-5,
    haadf_shape: tuple[int, int] = (512, 512),
    offset: tuple[float, float] = (0.0, 0.0),
    dispersion_index: Optional[int] = None,
    spot_size: Optional[int] = None,
    save_dir: Optional[str] = None,
    data_root: Optional[str] = None,
    save_basename: str = "eds_map",
    sink: Optional[Sink] = None,
    run_id: Optional[str] = None,
    elements: Optional[list[str]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    drift_correct: bool = False,
    band_rows: Optional[int] = None,
    band_target_s: float = DRIFT_BAND_TARGET_S,
    on_band: Optional[Callable[[int, int, int], Optional[dict]]] = None,
    drift_summary: Optional[dict] = None,
) -> EDSMap:
    """Acquire an EDS map and optionally save it.

    Parameters
    ----------
    method
        ``"rastered"`` (mechanism A, client-side loop) or ``"native"``
        (mechanism B, one server-side ``AcquireSet``).
    scan_shape
        ``(rows, cols)`` of the spectrum image.
    eds_dwell, haadf_dwell, haadf_shape, offset, dispersion_index, spot_size
        Acquisition parameters forwarded to the chosen mechanism.
    save_dir
        If given, the map is written as a quantem Zarr archive at
        ``<save_dir>/<save_basename>.zip``.
    drift_correct
        Acquire the grid as a sequence of row bands (mechanism B only) and
        call ``on_band`` between them, so the caller can measure and correct
        the field's drift part-way through a map. Off by default, and untested
        on hardware — see :data:`DRIFT_UNVALIDATED_NOTE`.
    band_rows, band_target_s
        Band height, explicitly or as the duration one band should take.
    on_band
        ``on_band(index, row_start, row_end)`` after each band **except the
        last** — there is nothing after the final band to correct for. Whatever
        it returns is recorded in the run metadata; raising aborts the map with
        the bands so far still archived.
    drift_summary
        A dict the caller keeps filling in while the map runs — whatever it
        holds when the last band ends is recorded beside the per-band records.
        This is where the corrections' running total belongs: the beam shift a
        drift-corrected map ends at is not the one it started at, and nothing
        else in the archive would say so.

    Returns
    -------
    EDSMap with ``cube`` shaped ``(rows, cols, channels)`` and a companion
    HAADF.
    """
    # Fail before the instrument is touched: a malformed join key found
    # after an hour-long acquisition is an hour wasted.
    validate_sample_id(sample_id)

    if drift_correct:
        if method != "native":
            raise ValueError(DRIFT_NEEDS_BANDS_REASON)
        if not isinstance(microscope, BandedEDSMapper):
            raise TypeError(DRIFT_NEEDS_BANDS_REASON)

    if save_dir is not None:
        warn_save_dir_deprecated("eds_map")

    bands: list[dict] = []
    failure: Optional[BaseException] = None

    with archived_run(
        "eds_map",
        sample_id=sample_id,
        run_id=run_id,
        data_root=data_root,
        sink=sink,
    ) as run_files:
        sink = run_files.sink

        with run_context(
            "eds_map",
            sink=sink,
            run_id=run_files.run_id,
            sample_id=sample_id,
        ) as run:
            if method == "rastered":
                eds_map = eds_map_scan(
                    microscope,
                    scan_shape=scan_shape,
                    eds_dwell=eds_dwell,
                    haadf_dwell=haadf_dwell,
                    haadf_shape=haadf_shape,
                    offset=offset,
                    dispersion_index=dispersion_index,
                    spot_size=spot_size,
                    on_progress=on_progress,
                )
            elif method == "native":
                if not isinstance(microscope, EDSMapper):
                    raise TypeError(
                        "method='native' requires an EDSMapper microscope "
                        "(acquire_eds_map)."
                    )
                # Forward EDS settings only when set; let the microscope apply its own
                # defaults otherwise (the protocol declares them with ``...`` stubs).
                eds_kwargs: dict = {}
                if dispersion_index is not None:
                    eds_kwargs["dispersion_index"] = dispersion_index
                if spot_size is not None:
                    eds_kwargs["spot_size"] = spot_size
                if drift_correct:
                    eds_map, failure = _banded_map(
                        microscope,
                        scan_shape=scan_shape,
                        eds_dwell=eds_dwell,
                        haadf_dwell=haadf_dwell,
                        haadf_shape=haadf_shape,
                        offset=offset,
                        band_rows=band_rows,
                        band_target_s=band_target_s,
                        on_band=on_band,
                        on_progress=on_progress,
                        bands=bands,
                        **eds_kwargs,
                    )
                else:
                    eds_map = microscope.acquire_eds_map(
                        scan_shape=scan_shape,
                        eds_dwell=eds_dwell,
                        haadf_dwell=haadf_dwell,
                        haadf_shape=haadf_shape,
                        offset=offset,
                        **eds_kwargs,
                    )
            else:
                raise ValueError(
                    f"method must be 'rastered' or 'native', got {method!r}"
                )

            run_files.offer_map_preview(
                eds_map.haadf.image if eds_map.haadf is not None else None,
                eds_map.cube,
                eds_map.haadf.pixel_size_m if eds_map.haadf is not None else None,
            )

            map_metadata = acquisition_metadata(
                microscope,
                sample_id=sample_id,
                note=note,
                sample_source=sample_source,
                elements=elements,
                parameters={
                    "method": method,
                    "scan_shape": eds_map.scan_shape,
                    "eds_dwell_s": eds_dwell,
                    "haadf_dwell_s": haadf_dwell,
                    "dispersion_index": dispersion_index,
                    "spot_size": spot_size,
                    "drift_correct": bool(drift_correct),
                    **(
                        {}
                        if not drift_correct
                        else {
                            # The reconstruction needs these: a corrected map's
                            # rows were taken at beam shifts that differ band by
                            # band, and nothing else in the archive says so.
                            "drift_bands": bands,
                            "drift_summary": dict(drift_summary or {}),
                            "drift_bands_planned": len(bands),
                            "drift_bands_acquired": sum(
                                1 for band in bands if band.get("acquired")
                            ),
                            "drift_validation": DRIFT_UNVALIDATED_NOTE,
                        }
                    ),
                },
            )

            if sink is not None:
                # One append, not one per scan position: the native mechanism is a
                # single server-side call that cannot be observed part-way, and the
                # rastered one is a whole cube by the time it returns. Phase 4's
                # streaming limitation starts here.
                sink.append(
                    0,
                    {
                        # The map carries its own survey frame and calibration, so
                        # the cube and its scale cannot be paired up wrongly here.
                        "eds_map": eds_map,
                        # Sent explicitly as well: build_nxem_tree writes the cube
                        # from ``eds_cube`` and the image from ``haadf``, and takes
                        # only calibration from the map's frame. Without this the
                        # survey image is used to scale the cube and then dropped,
                        # so the archive has a spectrum image and no picture of
                        # where it came from.
                        "haadf": eds_map.haadf,
                        "metadata": map_metadata,
                        "_filename": save_basename,
                    },
                )

            if save_dir is not None and eds_map.haadf is not None:
                from pathlib import Path

                from ...datasave.save import save_quantem

                Path(save_dir).mkdir(parents=True, exist_ok=True)
                save_quantem(
                    str(Path(save_dir) / f"{save_basename}.zip"),
                    haadf_image=eds_map.haadf.image,
                    pixel_to_m=eds_map.haadf.pixel_size_m,
                    eds_cube=eds_map.cube,
                    eds_cube_pixel_to_m=eds_map.haadf.pixel_size_m,
                    eds_cube_dispersion_ev=eds_map.dispersion_ev,
                    metadata=map_metadata,
                    mode="o",
                )

            run.step_done()

            if failure is not None:
                # Raised here rather than where the band failed so the bands
                # that did complete are in the archive first: a map that stops
                # half way is still half a map, and re-raising immediately
                # would have thrown it away. The run is marked incomplete on
                # the way out, which is what says the rest is missing.
                raise failure

    return eds_map


def _band_mismatch(band, start: int, end: int, cols: int, cube) -> Optional[str]:
    """Why this band cannot go into the cube, or ``None``.

    Everything the stitch would otherwise discover as a broadcast error: the
    band's own idea of which rows it holds, the shape of both of its arrays,
    and — once the first band has fixed them — the channel count and dtype the
    rest of the map is being built from.
    """
    import numpy as np

    height = end - start
    if (int(band.row_start), int(band.row_end)) != (start, end):
        return (
            f"came back labelled rows {int(band.row_start)}-"
            f"{int(band.row_end)}"
        )
    shape = tuple(int(n) for n in np.shape(band.cube))
    if len(shape) != 3 or shape[:2] != (height, cols):
        return f"is shaped {shape}, not ({height}, {cols}, channels)"
    positions = tuple(int(n) for n in np.shape(band.beam_positions_m))
    if positions != (height, cols, 2):
        return (
            f"carries beam positions shaped {positions}, not "
            f"({height}, {cols}, 2)"
        )
    if cube is not None:
        if shape[2] != int(cube.shape[2]):
            return (
                f"has {shape[2]} channels where the map's first band had "
                f"{int(cube.shape[2])}"
            )
        if np.asarray(band.cube).dtype != cube.dtype:
            return (
                f"is {np.asarray(band.cube).dtype} where the map's first band "
                f"was {cube.dtype}"
            )
    return None


def _banded_map(
    microscope,
    *,
    scan_shape: tuple[int, int],
    eds_dwell: float,
    haadf_dwell: float,
    haadf_shape: tuple[int, int],
    offset: tuple[float, float],
    band_rows: Optional[int],
    band_target_s: float,
    on_band: Optional[Callable[[int, int, int], Optional[dict]]],
    on_progress: Optional[Callable[[int, int], None]],
    bands: list[dict],
    **eds_kwargs,
) -> tuple[EDSMap, Optional[BaseException]]:
    """Acquire the grid band by band, stopping between bands for ``on_band``.

    Returns the map and the exception that stopped it, if one did — the rows
    of the bands that completed are kept and the rest stay zero, so an
    interrupted map archives what it acquired instead of nothing.
    """
    import numpy as np

    rows, cols = int(scan_shape[0]), int(scan_shape[1])
    plan = band_bounds(
        rows, cols, eds_dwell, band_rows=band_rows, target_s=band_target_s
    )
    bands.extend(
        {"index": i, "row_start": start, "row_end": end, "acquired": False}
        for i, (start, end) in enumerate(plan)
    )
    cube = None
    beam_positions = np.zeros((rows, cols, 2), dtype=float)
    haadf = None
    dispersion_ev, offset_ev = 0.0, 0.0
    failure: Optional[BaseException] = None

    for i, (start, end) in enumerate(plan):
        try:
            band = microscope.acquire_eds_map_band(
                scan_shape=scan_shape,
                eds_dwell=eds_dwell,
                haadf_dwell=haadf_dwell,
                haadf_shape=haadf_shape,
                row_start=start,
                row_end=end,
                offset=offset,
                with_haadf=haadf is None,
                **eds_kwargs,
            )
        except Exception as exc:  # noqa: BLE001 — re-raised after archiving
            failure = exc
            bands[i]["error"] = f"{type(exc).__name__}: {exc}"
            break
        # Checked here rather than at the assignment below: a band of the wrong
        # width or channel count raises inside the stitch, outside this loop's
        # deferred-failure path, and the bands already acquired go with it.
        wrong = _band_mismatch(band, start, end, cols, cube)
        if wrong is not None:
            failure = ValueError(
                f"band {i + 1} of {len(plan)} (rows {start}-{end}) {wrong} — "
                "the bands of one map cannot be stitched into one cube"
            )
            bands[i]["error"] = str(failure)
            break
        if cube is None:
            cube = np.zeros(
                (rows, cols, band.cube.shape[2]), dtype=band.cube.dtype
            )
            dispersion_ev = float(band.dispersion_ev)
            offset_ev = float(band.offset_ev)
        cube[start:end] = band.cube
        beam_positions[start:end] = band.beam_positions_m
        if haadf is None:
            haadf = band.haadf
        bands[i]["acquired"] = True
        if on_progress is not None:
            on_progress(end * cols, rows * cols)
        if i + 1 == len(plan) or on_band is None:
            continue
        try:
            record = on_band(i, start, end)
        except Exception as exc:  # noqa: BLE001 — re-raised after archiving
            failure = exc
            bands[i]["correction"] = {"status": "failed", "reason": str(exc)}
            break
        if record is not None:
            bands[i]["correction"] = record

    if cube is None:
        # Not one band came back, so there is no channel axis to size a cube
        # from — an empty map is the honest shape rather than a guessed one.
        cube = np.zeros((rows, cols, 0), dtype=float)

    return (
        EDSMap(
            cube=cube,
            dispersion_ev=dispersion_ev,
            offset_ev=offset_ev,
            haadf=haadf,
            beam_positions_m=beam_positions,
            scan_shape=(rows, cols),
        ),
        failure,
    )
