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
from ...microscopes.capabilities import EDSMapper, STEMImager
from ...microscopes.types import EDSMap
from ...runs import Sink, run_context
from ...runs.storage import archived_run, warn_save_dir_deprecated
from ...workflows.eds_map_scan import eds_map_scan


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

    Returns
    -------
    EDSMap with ``cube`` shaped ``(rows, cols, channels)`` and a companion
    HAADF.
    """
    # Fail before the instrument is touched: a malformed join key found
    # after an hour-long acquisition is an hour wasted.
    validate_sample_id(sample_id)

    if save_dir is not None:
        warn_save_dir_deprecated("eds_map")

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

            if save_dir is not None:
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

    return eds_map
