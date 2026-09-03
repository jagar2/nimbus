"""TFS Spectra server — runs on the microscope PC; talks COM, speaks ZMQ.

The routes are PORTED FROM ``themis_server.py`` and await on-scope
validation: ``probe_spec`` is the only body here that has been round-tripped
against the instrument. What the Talos survey (2026-08-24) did settle is
which of the Themis assumptions cannot hold, and those are the only places
this file diverges:

  - ``Stage.Holder = 1`` — a single-tilt holder, so B is absent. Every stage
    axis is read on its own and an unreadable one reports NaN rather than
    taking the whole position down with it; a move that asks for a delta on
    an axis this holder does not have is refused by name.
  - ``Acquisition.Cameras`` is EMPTY — this is a Velox-era Talos and BM-Ceta
    is reachable only from AutoScript. ``point_ed_without_window`` therefore
    raises a ``RuntimeError`` saying so, rather than searching a collection
    that is known to have nothing in it.
  - ``XrayServer().DispersionNames`` has 9 entries (0-8), so the Themis
    default of 14 addresses a dispersion this scope does not have.

Everything else is the Themis code. TIA is present and answers, and
``Acquisition.Detectors`` contains ``HAADF``, so the TIA window management
and the HAADF and EDS routes are ported whole; values that could not be
checked from a read-only survey are marked "unvalidated on the Talos" where
they appear.

Foot-gun warning: ``ESVision.Application`` exposes a ``.Microscope()`` server
with read/write properties ``StemMagnification``, ``HighTension``, etc. Those
writes change TIA's own opinion of the column for image-header purposes — they
do **not** drive the column. Use ``TEMScripting.Instrument`` (``self._scope``)
for all column control. This module never writes through ``self._tia.Microscope()``.

Run on the Spectra PC:

    python -m nimbus.servers.tfs.spectra_server --port 7001
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import pickle
import re
import signal
import sys
import tempfile
import time

import numpy as np

# COM imports are guarded so this module is at least *importable* on dev
# machines (where comtypes can't bind to anything). Construction of
# ``TIAControl`` still fails outside Windows + TIA, which is the right
# behaviour — only the microscope PC should be instantiating it.
#
# themis_server also imports ``comtypes.safearray.safearray_as_ndarray``, which
# it needs to read a camera image out of a SAFEARRAY. Nothing here does: this
# instrument has no TEMScripting camera, so there is no such read on this path.
try:
    from comtypes.client import CreateObject

    _HAS_COMTYPES = True
except ImportError:  # pragma: no cover — server is Windows-only
    CreateObject = None  # type: ignore[assignment]
    _HAS_COMTYPES = False

import zmq

from ..runlock import RunLock


# --- Instrument-state field set ------------------------------------------
#
# Duplicated from ``nimbus.metadata.fields.INSTRUMENT_STATE_FIELDS`` and it has
# to be: this server runs standalone on the microscope PC and deliberately
# imports nothing from the nimbus package, so it cannot share the constant.
#
# The duplication is made safe rather than tidy — a test asserts the two lists
# are identical, so they cannot drift apart silently. If you add a field in one
# place the test fails until you add it in the other.
_INSTRUMENT_STATE_FIELDS = (
    "defocus",
    "magnification",
    "camera_length",
    "semi_convergence_angle",
    "field_of_view",
    "probe",
    "probe_current",
    "emission_current",
    "rotation",
    "imaging_mode",
    "function_mode",
    "high_tension",
    "screen_current",
    "dwell_time",
    "detector_gain",
    "detector_offset",
    "eds_dead_time",
    "eds_input_count_rate",
    "eds_output_count_rate",
)


# --- Stage axis mask constants (TEMScripting StageAxes enum) -------------
AXIS_X = 1
AXIS_Y = 2
AXIS_XY = 3
AXIS_Z = 4
AXIS_A = 8
AXIS_B = 16

#: COM property names of the stage axes, in the order the wire tuple carries
#: them. Named rather than unrolled because each one has to be read on its own
#: — see ``_read_axis``.
STAGE_AXES = ("X", "Y", "Z", "A", "B")

# --- TIA enum constants --------------------------------------------------
# Names are documented in the auto-generated comtypes wrappers; integer
# values verified against `_A95A2BC4_..._0_1_0.py` in the FEI venv snapshot.
TIA_ACQUIRE_MODE_CONTINUOUS = 0
TIA_ACQUIRE_MODE_SINGLE = 1
TIA_SCAN_MODE_SPOT = 0
TIA_SCAN_MODE_LINE = 1
TIA_SCAN_MODE_FRAME = 2

# --- VARIANT_BOOL read-back values ---------------------------------------
# comtypes normally hands a Python bool back from a VARIANT_BOOL property,
# but raw/marshalled values also turn up: 0 is VARIANT_FALSE and -1 is
# VARIANT_TRUE (some paths give 1). Nothing else is a state.
VARIANT_FALSE_VALUES = (0,)
VARIANT_TRUE_VALUES = (-1, 1)


def _variant_bool(value, what: str) -> bool:
    """Normalise a COM VARIANT_BOOL read-back to a plain Python bool.

    Constraint: an unrecognised value must **raise**, never collapse to
    ``False``. ``None`` is what an absent/failed property read looks like,
    and for the beam blanker ``False`` means "beam is on the sample" — so a
    silent coercion would report a definite unblanked state we never read.
    Callers are on a dose-safety path; unknown is an error, not a value.
    """
    if value is True or value is False:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if value in VARIANT_FALSE_VALUES:
            return False
        if value in VARIANT_TRUE_VALUES:
            return True
    raise RuntimeError(f"{what} unknown (COM returned {value!r})")


# --- Camera.MainScreen ScreenPosition enum -------------------------------
SCREEN_MOVING = 1
SCREEN_UP = 2
SCREEN_DOWN = 3


EDS_BACKEND_TIA = "tia"
EDS_BACKEND_AUTOSCRIPT = "autoscript"
EDS_BACKENDS = (EDS_BACKEND_TIA, EDS_BACKEND_AUTOSCRIPT)

AUTOSCRIPT_HOST = "localhost"
AUTOSCRIPT_EDS_LIVE_TIME = "LiveTime"
AUTOSCRIPT_SCANNING_DETECTOR = "HAADF"

EDS_STREAM_PIXEL_MARKER = 0xFFFF

EDS_FRAMES_RANGE = (1, 64)

EDS_DRIFT_SYMBOL_MISSING = (
    "this AutoScript build does not expose Velox drift compensation: {name} is "
    "missing from {where}. Multi-frame and drift-compensated spectrum imaging "
    "need it; ask for one frame with no drift box, or take the map in Velox."
)


def check_region_rel(name, region):
    """A ``(left, top, width, height)`` fraction of a frame, as four floats."""
    values = tuple(float(v) for v in region)
    if len(values) != 4:
        raise ValueError(f"{name} must have four numbers, got {region!r}")
    left, top, width, height = values
    for label, value in zip(("left", "top", "width", "height"), values):
        if not math.isfinite(value):
            raise ValueError(f"{name}.{label} must be finite, got {value!r}")
    if width <= 0.0 or height <= 0.0:
        raise ValueError(
            f"{name} must have a positive area, got width {width!r} and height "
            f"{height!r}"
        )
    if left < 0.0 or top < 0.0 or left + width > 1.0 or top + height > 1.0:
        raise ValueError(
            f"{name} must lie inside the frame as fractions 0..1, got {values!r}"
        )
    return values


def tia_box_to_autoscript(region):
    """A box on the TIA frame, expressed on the AutoScript raster frame.

    ``acquire_eds_map`` turns an AutoScript cube into a TIA one with
    ``np.rot90(cube, -1)``, which for a source of shape ``(H, W)`` satisfies
    ``tia[i, j] == autoscript[H - 1 - j, i]``. Read as fractions that is
    ``x_autoscript = y_tia`` and ``y_autoscript = 1 - x_tia``, so a box drawn
    on the displayed HAADF turns a quarter turn the other way before it is
    handed to ``EdsSpectrumImageSettings.region``. Getting this wrong is not
    loud: the acquisition succeeds and maps a different part of the specimen.
    """
    left, top, width, height = check_region_rel("region", region)
    return (top, 1.0 - left - width, height, width)


def autoscript_box_to_tia(region):
    """The inverse of :func:`tia_box_to_autoscript`."""
    left, top, width, height = check_region_rel("region", region)
    return (1.0 - top - height, left, height, width)


def region_to_pixels(region, shape):
    """A fractional box as ``(left, top, width, height)`` pixels of ``shape``."""
    left, top, width, height = check_region_rel("region", region)
    rows, cols = int(shape[0]), int(shape[1])
    return (
        int(round(left * cols)),
        int(round(top * rows)),
        max(1, int(round(width * cols))),
        max(1, int(round(height * rows))),
    )


def region_grid(region, size):
    """The ``(rows, cols)`` a ``size``-square raster leaves inside ``region``."""
    _left, _top, width, height = check_region_rel("region", region)
    size = int(size)
    return (
        max(1, int(round(size * height))),
        max(1, int(round(size * width))),
    )


_TIA_DISPERSION_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*eV\s*/\s*ch\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*us"
)


def parse_tia_dispersion(name: str) -> tuple[float, float]:
    """A TIA dispersion label such as ``5 eV/ch, 6.0 us`` as ``(eV, seconds)``."""
    match = _TIA_DISPERSION_RE.fullmatch(str(name).strip())
    if match is None:
        raise ValueError(
            f"{name!r} is not a TIA dispersion name; the XrayServer spells them "
            f"as '<dispersion> eV/ch, <shaping time> us'."
        )
    return float(match.group(1)), float(match.group(2)) * 1e-6


def autoscript_eds_choice(
    tia_names, index, detector_dispersions, detector_shaping_times
) -> tuple[float, float]:
    """A TIA dispersion index as AutoScript's ``(dispersion eV, shaping time s)``."""
    names = [str(name) for name in tia_names]
    position = int(index)
    if not 0 <= position < len(names):
        raise IndexError(
            f"dispersion index {position} is out of range for the TIA dispersion "
            f"list {names!r}."
        )
    dispersion_ev, shaping_seconds = parse_tia_dispersion(names[position])
    dispersions = [float(value) for value in detector_dispersions]
    shaping_times = [float(value) for value in detector_shaping_times]
    if not shaping_times:
        raise ValueError("the AutoScript EDS detector reports no shaping times.")
    for candidate in dispersions:
        if candidate == dispersion_ev:
            nearest = min(shaping_times, key=lambda value: abs(value - shaping_seconds))
            return candidate, nearest
    raise ValueError(
        f"TIA dispersion {names[position]!r} asks for {dispersion_ev} eV/channel, "
        f"which the AutoScript detector does not offer; it has {dispersions!r}."
    )


def _require_h5py():
    """The h5py module, or a RuntimeError naming it."""
    try:
        import h5py
    except ImportError as exc:
        raise RuntimeError(
            "h5py is not installed in this Python. The AutoScript EDS backend "
            "reads its results out of the Velox EMD (HDF5) file the vendor API "
            "writes, so h5py is required in the AutoScript environment."
        ) from exc
    return h5py


def _emd_json(dataset) -> dict:
    """One null-terminated JSON column of an EMD metadata or settings dataset."""
    raw = np.asarray(dataset)
    if raw.dtype == np.uint8:
        blob = raw[:, 0].tobytes() if raw.ndim == 2 else raw.tobytes()
    else:
        value = raw.ravel()[0]
        blob = value if isinstance(value, bytes) else str(value).encode("utf-8")
    return json.loads(blob.split(b"\x00", 1)[0].decode("utf-8"))


def _emd_only_group(handle, path: str):
    """The single child group under ``path``, or a ValueError naming what is there."""
    if path not in handle:
        raise ValueError(f"the EMD file has no {path} group.")
    group = handle[path]
    names = sorted(group.keys())
    if len(names) != 1:
        raise ValueError(
            f"{path} holds {len(names)} entries ({names!r}); the AutoScript EDS "
            f"reader expects exactly one."
        )
    return group[names[0]]


def _emd_eds_calibration(metadata: dict) -> tuple[float, float]:
    """``(dispersion eV/channel, offset eV)`` out of an EMD metadata block."""
    for detector in (metadata.get("Detectors") or {}).values():
        if detector.get("DetectorType") != "AnalyticalDetector":
            continue
        dispersion = detector.get("Dispersion")
        offset = detector.get("OffsetEnergy")
        if dispersion is None or offset is None:
            continue
        return float(dispersion), float(offset)
    raise ValueError(
        "the EMD metadata names no AnalyticalDetector carrying Dispersion and "
        "OffsetEnergy, so the energy calibration of the spectra is unknown."
    )


def _emd_scan_grid(metadata: dict):
    """``(rows, cols)`` the EMD says were scanned, or None when it does not say."""
    scan = metadata.get("Scan") or {}
    area = scan.get("ScanArea") or {}
    size = scan.get("ScanSize") or {}
    try:
        cols = int(
            round((float(area["right"]) - float(area["left"])) * float(size["width"]))
        )
        rows = int(
            round((float(area["bottom"]) - float(area["top"])) * float(size["height"]))
        )
    except (KeyError, TypeError, ValueError):
        return None
    if rows < 1 or cols < 1:
        return None
    return rows, cols


def read_spectrum_image_emd(path, rows: int, cols: int):
    """A ``(rows, cols, channels)`` cube, dispersion and offset from an EMD stream."""
    h5py = _require_h5py()
    rows, cols = int(rows), int(cols)
    with h5py.File(str(path), "r") as handle:
        stream = _emd_only_group(handle, "Data/SpectrumStream")
        channels = int(_emd_json(stream["AcquisitionSettings"])["bincount"])
        metadata = _emd_json(stream["Metadata"])
        dispersion_ev, offset_ev = _emd_eds_calibration(metadata)
        grid = _emd_scan_grid(metadata)
        events = np.asarray(stream["Data"]).ravel()
        summed = np.asarray(_emd_only_group(handle, "Data/Spectrum")["Data"]).ravel()

    if grid is not None and grid != (rows, cols):
        raise ValueError(
            f"{path} was scanned on a {grid[0]}x{grid[1]} (rows x cols) grid, not "
            f"the requested {rows}x{cols}."
        )
    # Velox stream semantics, verified on the 2026-08-24 files: 0xFFFF ENDS a
    # pixel (the events before it belong to that pixel), the raster repeats
    # once per frame, so pixel = markers-so-far mod rows*cols and all frames
    # accumulate into one cube. The per-channel match against Data/Spectrum
    # below is the proof the decode is right; never relax it to a total.
    pixels = rows * cols
    is_marker = events == EDS_STREAM_PIXEL_MARKER
    marker_count = int(is_marker.sum())
    if pixels <= 0 or marker_count == 0 or marker_count % pixels:
        raise ValueError(
            f"{path} carries {marker_count} pixel-advance markers, which is not a "
            f"whole number of {rows}x{cols} = {pixels}-pixel frames."
        )
    pixel_index = np.cumsum(is_marker)[~is_marker].astype(np.int64) % pixels
    channel_index = events[~is_marker].astype(np.int64)
    if channel_index.size and int(channel_index.max()) >= channels:
        raise ValueError(
            f"{path} carries an event on channel {int(channel_index.max())} but "
            f"declares only {channels} bins."
        )
    cube = np.zeros((pixels, channels), dtype=np.uint32)
    np.add.at(cube, (pixel_index, channel_index), 1)
    cube = cube.reshape(rows, cols, channels)

    if summed.size != channels:
        raise ValueError(
            f"{path} stores a {summed.size}-bin summed spectrum beside a "
            f"{channels}-bin event stream."
        )
    if not np.array_equal(
        cube.sum(axis=(0, 1), dtype=np.int64), summed.astype(np.int64)
    ):
        raise ValueError(
            f"the cube rebuilt from the event stream in {path} does not match the "
            f"summed spectrum stored beside it."
        )
    return cube, dispersion_ev, offset_ev


def read_spectrum_emd(path):
    """Counts, dispersion and offset of a single-spectrum EMD file."""
    h5py = _require_h5py()
    with h5py.File(str(path), "r") as handle:
        spectrum = _emd_only_group(handle, "Data/Spectrum")
        counts = np.asarray(spectrum["Data"]).ravel().astype(np.uint32)
        dispersion_ev, offset_ev = _emd_eds_calibration(_emd_json(spectrum["Metadata"]))
        events = None
        if "Data/SpectrumStream" in handle:
            raw = np.asarray(
                _emd_only_group(handle, "Data/SpectrumStream")["Data"]
            ).ravel()
            events = int((raw != EDS_STREAM_PIXEL_MARKER).sum())
    if events is not None and events != int(counts.sum()):
        raise ValueError(
            f"{path} stores {int(counts.sum())} counts in its spectrum but {events} "
            f"events in the stream beside it."
        )
    return counts, dispersion_ev, offset_ev


class AutoScriptEds:
    """EDS acquisition through AutoScript, for a column whose TIA path counts zero."""

    def __init__(self, host: str = AUTOSCRIPT_HOST) -> None:
        self.host = host
        self._client = None

    def _connect(self):
        if self._client is None:
            try:
                from autoscript_tem_microscope_client import TemMicroscopeClient
            except ImportError as exc:
                raise RuntimeError(
                    "autoscript_tem_microscope_client is not installed in this "
                    "Python, so the AutoScript EDS backend cannot be used. Run "
                    "the server under C:\\FEI\\Python\\EDM\\envs\\AutoScript."
                ) from exc
            client = TemMicroscopeClient()
            client.connect(self.host)
            self._client = client
        return self._client

    def _detector(self, client):
        names = list(client.detectors.eds_detectors)
        if not names:
            raise RuntimeError("AutoScript reports no EDS detector on this column.")
        return names[0], client.detectors.get_eds_detector(names[0])

    @staticmethod
    def _scanning_detector(client) -> str:
        names = [str(name) for name in client.detectors.scanning_detectors]
        if AUTOSCRIPT_SCANNING_DETECTOR in names:
            return AUTOSCRIPT_SCANNING_DETECTOR
        if not names:
            raise RuntimeError(
                "AutoScript reports no scanning detector, and a spectrum image "
                "must name one."
            )
        return names[0]

    def scan_rotation(self) -> float:
        """The STEM scan rotation in radians, read from AutoScript's optics."""
        return float(self._connect().optics.scan_rotation)

    def acquire_point(self, eds_dwell, dispersion_number, tia_dispersion_names):
        """A point spectrum as ``(counts, dispersion eV/channel)``."""
        client = self._connect()
        name, detector = self._detector(client)
        dispersion_ev, shaping_time = autoscript_eds_choice(
            tia_dispersion_names,
            dispersion_number,
            detector.dispersions,
            detector.shaping_times,
        )
        from autoscript_tem_microscope_client.structures import EdsAcquisitionSettings

        settings = EdsAcquisitionSettings()
        settings.eds_detector = name
        settings.dispersion = dispersion_ev
        settings.shaping_time = shaping_time
        settings.exposure_time = float(eds_dwell)
        settings.exposure_time_type = AUTOSCRIPT_EDS_LIVE_TIME
        spectrum = client.analysis.eds.acquire_spectrum(settings)
        return np.asarray(spectrum.data).ravel(), float(dispersion_ev)

    def _vendor_modules(self):
        """The AutoScript ``structures`` and ``enumerations`` modules."""
        from autoscript_tem_microscope_client import enumerations, structures

        return structures, enumerations

    @staticmethod
    def _vendor_symbol(modules, name):
        """One vendor class or enum, or a RuntimeError that names what is absent."""
        for module in modules:
            value = getattr(module, name, None)
            if value is not None:
                return value
        raise RuntimeError(
            EDS_DRIFT_SYMBOL_MISSING.format(
                name=name,
                where="autoscript_tem_microscope_client.structures and "
                ".enumerations",
            )
        )

    def _relative_region(self, modules, region):
        """A vendor ``Region`` over ``region``, already in the AutoScript frame."""
        region_cls = self._vendor_symbol(modules, "Region")
        rectangle_cls = self._vendor_symbol(modules, "Rectangle")
        coordinates = self._vendor_symbol(modules, "RegionCoordinateSystem")
        return region_cls(coordinates.RELATIVE, rectangle_cls(*region))

    def acquire_map(
        self,
        rows,
        cols,
        eds_dwell,
        dispersion_number,
        tia_dispersion_names,
        workdir,
        region_rel=None,
        drift_region_rel=None,
        frames=1,
    ):
        """A spectrum image as ``(cube, dispersion, offset)``, in AutoScript's frame.

        ``region_rel`` and ``drift_region_rel`` are ``(left, top, width,
        height)`` fractions of the **TIA** frame — the one the companion draws
        its boxes on — and are turned a quarter turn into the AutoScript raster
        frame here, at the boundary that owns the vendor's coordinates.

        ``rows``/``cols`` stay the full-field square raster: ``settings.size``
        is that number whether or not a box is given, so a box keeps the
        full-field pixel pitch and simply crops. The cube then comes back
        covering the box only.
        """
        rows, cols = int(rows), int(cols)
        frames = int(frames)
        low, high = EDS_FRAMES_RANGE
        if not (low <= frames <= high):
            raise ValueError(
                f"frames must be between {low} and {high}, got {frames!r}"
            )
        if rows != cols:
            raise NotImplementedError(
                f"AutoScript cannot acquire a {rows}x{cols} spectrum image over "
                f"the whole scan field: EdsSpectrumImageSettings.size is a square "
                f"raster in pixels and a Region only carves a rectangle out of "
                f"it, so an exact {rows}x{cols} grid is reachable only over "
                f"{cols}/{max(rows, cols)} by {rows}/{max(rows, cols)} of the "
                f"field, which would not register with the full-field companion "
                f"HAADF. Ask for a square grid, or use the TIA backend."
            )
        client = self._connect()
        name, detector = self._detector(client)
        dispersion_ev, shaping_time = autoscript_eds_choice(
            tia_dispersion_names,
            dispersion_number,
            detector.dispersions,
            detector.shaping_times,
        )
        modules = self._vendor_modules()
        settings = modules[0].EdsSpectrumImageSettings()
        settings.eds_detector = name
        settings.dispersion = dispersion_ev
        settings.shaping_time = shaping_time
        settings.dwell_time = float(eds_dwell)
        # ``size`` is typed int32 in the vendor docs and the presets are only a
        # convenience, so a bare 32 is legal on paper, UNVERIFIED on the scope
        # (7_run_si_smoke.bat settles it). How many frames the public call
        # rasters is not documented either; the reader sums whatever comes
        # back, so a multi-frame run costs dose and time, not correctness.
        settings.size = rows
        settings.scanning_detectors = [self._scanning_detector(client)]
        settings.save_eds_event_stream = True
        grid_rows, grid_cols = rows, cols
        if region_rel is not None:
            box = tia_box_to_autoscript(region_rel)
            settings.region = self._relative_region(modules, box)
            grid_rows, grid_cols = region_grid(box, rows)
        if frames == 1 and drift_region_rel is None:
            acquired = client.analysis.eds.acquire_spectrum_image(settings)
        else:
            acquired = self._acquire_internal(
                client, modules, settings, frames, drift_region_rel
            )
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(str(workdir), f"nimbus-eds-si-{stamp}-{os.getpid()}.emd")
        acquired.save(path)
        result = read_spectrum_image_emd(path, grid_rows, grid_cols)
        with contextlib.suppress(OSError):
            os.remove(path)
        return result

    def _acquire_internal(self, client, modules, settings, frames, drift_region_rel):
        """Velox's multi-frame path, through the undocumented internal method."""
        internal_cls = self._vendor_symbol(
            modules, "EdsSpectrumImageSettingsInternal"
        )
        method = getattr(
            client.analysis.eds, "acquire_spectrum_image_internal", None
        )
        if method is None:
            raise RuntimeError(
                EDS_DRIFT_SYMBOL_MISSING.format(
                    name="acquire_spectrum_image_internal",
                    where="microscope.analysis.eds",
                )
            )
        internal = internal_cls()
        internal.number_of_frames = int(frames)
        if drift_region_rel is not None:
            compensation_cls = self._vendor_symbol(modules, "DriftCompensation")
            compensation = compensation_cls()
            compensation.measurement_area = self._relative_region(
                modules, tia_box_to_autoscript(drift_region_rel)
            )
            internal.drift_compensation = compensation
        return method(settings, internal)


class TIAControl:
    """Thin Pythonic wrapper around the four FEI/TFS COM objects used by
    the Spectra acquisition stack: TEMScripting.Instrument + ESVision.Application
    (XrayServer / AcquisitionManager / ScanningServer / CCDServer).

    Methods correspond 1:1 to ZMQ message ``type`` values dispatched by
    ``spectra_server.main``. They return raw tuples / primitives suitable for
    pickling onto the wire; the client (``TFSMicroscopeBase``) parses them
    into typed dataclasses.
    """

    def __init__(self, eds_backend: str = EDS_BACKEND_TIA) -> None:
        if not _HAS_COMTYPES:
            raise RuntimeError(
                "comtypes is unavailable — TIAControl can only run on the "
                "microscope PC."
            )
        backend = str(eds_backend).lower()
        if backend not in EDS_BACKENDS:
            raise ValueError(
                f"unknown EDS backend {eds_backend!r}; choose one of "
                f"{list(EDS_BACKENDS)!r}."
            )
        self.eds_backend = backend
        self._eds_workdir = tempfile.gettempdir()
        self._autoscript_eds = (
            AutoScriptEds() if backend == EDS_BACKEND_AUTOSCRIPT else None
        )
        self._scope = CreateObject("TEMScripting.Instrument")
        self._tia = CreateObject("ESVision.Application")
        self._acq = self._scope.Acquisition
        self._ill = self._scope.Illumination
        self._proj = self._scope.Projection
        self._stage = self._scope.Stage
        self._cam = self._scope.Camera
        self._acq_manager = self._tia.AcquisitionManager()
        self._xray = self._tia.XrayServer()
        self._ccd = self._tia.CCDServer()
        self._scan = self._tia.ScanningServer()

        self._acq.RemoveAllAcqDevices()

    # ----- internal helpers ----------------------------------------------

    def _detector_by_name(self, name: str):
        detectors = self._acq.Detectors
        for i in range(detectors.Count):
            d = detectors.Item(i)
            if d.Info.Name == name:
                return d
        names = [detectors.Item(i).Info.Name for i in range(detectors.Count)]
        raise KeyError(f"Detector {name!r} not found. Available: {names!r}")

    def _ensure_window(self, sizeX: int, sizeY: int, window_name: str) -> None:
        win_names = self._tia.DisplayWindowNames()
        for i in range(win_names.count):
            if win_names[i] == window_name:
                self._w2d = self._tia.FindDisplayWindow(window_name)
                self._d1 = self._w2d.FindDisplay("Image 1 Display")
                self._tia.ActivateDisplayWindow(window_name)
                if self._d1 is not None:
                    self._disp = self._d1.Image
                else:
                    self._d1 = self._w2d.addDisplay("Image 1 Display", 0, 0, 3, 1)
                    self._disp = self._d1.AddImage(
                        "Image 1", sizeX, sizeY, self._tia.Calibration2D(0, 0, 1, 1, 0, 0)
                    )
                return
        self._w2d = self._tia.AddDisplayWindow()
        self._w2d.name = window_name
        self._d1 = self._w2d.addDisplay("Image 1 Display", 0, 0, 3, 1)
        self._disp = self._d1.AddImage(
            "Image 1", sizeX, sizeY, self._tia.Calibration2D(0, 0, 1, 1, 0, 0)
        )
        self._tia.ActivateDisplayWindow(window_name)

    def _ensure_edx_window(self, window_name: str) -> None:
        win_names = self._tia.DisplayWindowNames()
        for i in range(win_names.count):
            if win_names[i] == window_name:
                self._w_edx = self._tia.FindDisplayWindow(window_name)
                self._d_edx = self._w_edx.FindDisplay("EDX Display")
                self._tia.ActivateDisplayWindow(window_name)
                if self._d_edx is not None:
                    self._pr1 = self._d_edx.FindObject("EDX Spectrum")
                else:
                    self._d_edx = self._w_edx.addDisplay("EDX Display", 2, 2, 3, 1)
                    self._pr1 = self._d_edx.AddSpectrum(
                        "EDX Spectrum", 4000, self._tia.Calibration1D(0, 1, 0)
                    )
                return
        self._w_edx = self._tia.AddDisplayWindow()
        self._w_edx.name = window_name
        self._d_edx = self._w_edx.addDisplay("EDX Display", 2, 2, 3, 1)
        self._pr1 = self._d_edx.AddSpectrum(
            "EDX Spectrum", 4000, self._tia.Calibration1D(0, 1, 0)
        )
        self._tia.ActivateDisplayWindow(window_name)

    # ----- column / stage state ------------------------------------------

    @staticmethod
    def _read_axis(position, axis: str) -> float:
        """One stage axis, or NaN when this holder does not have it.

        ``Stage.Holder`` reads 1 on the Talos — a single-tilt holder — so B is
        absent and the COM read either raises or answers with nothing usable.
        NaN rather than 0.0 because zero claims a beta tilt of zero degrees
        that nothing measured, while NaN says "no such axis" and surfaces
        immediately if anything does arithmetic with it. Same convention as
        ``AutoScriptTransport._get_stage_pos``, which found ``b is None`` on
        this instrument.
        """
        try:
            value = getattr(position, axis)
        except Exception:  # noqa: BLE001 — an absent axis is a COM error here
            return float("nan")
        if value is None:
            return float("nan")
        return float(value)

    def get_stage_pos(self):
        p = self._stage.Position
        return tuple(self._read_axis(p, axis) for axis in STAGE_AXES)

    def move_stage_delta(
        self, dX=0.0, dY=0.0, dZ=0.0, dA=0.0, dB=0.0, axis=AXIS_XY, speed=None
    ):
        """Move stage by deltas. If ``speed`` is given, use
        ``Stage.GotoWithSpeed`` (m/s for linear, rad/s for tilt). ``speed``
        is per the TFS COM API: typical safe range is ~1e-6 to ~1e-4 m/s
        for linear axes; lower values reduce backlash.

        Unlike the Themis, an axis is only incremented once it has been read
        back: a single-tilt holder has no B, and adding to a property that
        does not answer would fail the whole move. An axis that cannot be read
        is skipped when its delta is zero and named in an error when it is
        not — a requested motion is never silently dropped.
        """
        p = self._stage.Position
        deltas = (dX, dY, dZ, dA, dB)
        for name, delta in zip(STAGE_AXES, deltas):
            delta = float(delta)
            current = self._read_axis(p, name)
            if current != current:  # NaN: the axis did not read
                if delta:
                    raise RuntimeError(
                        f"stage axis {name} does not read on this holder "
                        f"(Stage.Holder={self._stage.Holder}); cannot move it "
                        f"by {delta}"
                    )
                continue
            if delta:
                setattr(p, name, current + delta)
        if speed is None:
            self._stage.GoTo(p, axis)
        else:
            self._stage.GotoWithSpeed(p, axis, float(speed))
        return self.get_stage_pos()

    def change_defocus(self, df: float) -> float:
        self._proj.Defocus = float(self._proj.Defocus) + float(df)
        return float(self._proj.Defocus)

    def set_defocus(self, df: float) -> float:
        """Absolute defocus setter — used by the client-side autofocus loop."""
        self._proj.Defocus = float(df)
        return float(self._proj.Defocus)

    def get_defocus(self) -> float:
        """Current defocus, metres."""
        return float(self._proj.Defocus)

    def get_instrument_state(self) -> dict:
        """Every scalar in one COM sweep, read as close together as possible.

        Per-field isolation is deliberate. These are COM property reads whose
        availability varies with instrument configuration, mode and installed
        options: camera length is meaningless outside diffraction/STEM mode,
        EDS counters only exist while the detector is live. A single try block
        would mean one unsupported property nulls the whole snapshot, which is
        exactly the failure the null list is meant to prevent.

        Each field therefore fails independently and records **why** in
        ``_unavailable``, so a caller can distinguish "this instrument does not
        have it" from "nobody looked" from "the property name is wrong". On
        this scope that isolation is doing real work rather than guarding a
        hypothetical: the fields that need a TIA display window or a
        TEMScripting camera have neither here, and they land in
        ``_unavailable`` instead of taking the snapshot down.

        UNVALIDATED on the Talos: every property below except Defocus has yet
        to be read from this instrument. Expect some to move.
        """
        state = {name: None for name in _INSTRUMENT_STATE_FIELDS}
        unavailable = {}

        def read(field, getter):
            try:
                state[field] = getter()
            except Exception as exc:  # COMError and friends
                unavailable[field] = "%s: %s" % (type(exc).__name__, exc)

        read("defocus", lambda: float(self._proj.Defocus))
        read("magnification", lambda: float(self._proj.Magnification))
        read("camera_length", lambda: float(self._proj.CameraLength))
        read("semi_convergence_angle", lambda: float(self._ill.ConvergenceAngle))
        # StemFullScanFieldOfView is a Vector, not a scalar — float() on the
        # raw pointer is what the 2026-08-24 live run recorded as
        # "could not convert string to float: <POINTER(Vector)>". The scan is
        # square, so X alone is the field of view.
        read("field_of_view", lambda: float(self._ill.StemFullScanFieldOfView.X))
        read("probe", lambda: int(self._ill.SpotsizeIndex))
        # TFS exposes a real beam current at the specimen, so probe_current
        # here means what the schema says it means. The JEOL side does not:
        # its only current reading is gun emission, which is a different
        # quantity by orders of magnitude and is recorded as emission_current.
        # Live 2026-08-24: Illumination.BeamCurrent does not exist on this
        # Talos (AttributeError) — the read stays so the miss is recorded,
        # and dose needs another source here.
        read("probe_current", lambda: float(self._ill.BeamCurrent))
        read("high_tension", lambda: float(self._scope.Gun.HTValue))
        read("screen_current", lambda: float(self._cam.ScreenCurrent))

        read("rotation", self.get_scan_rotation)

        # Imaging mode. NXem has no term for this, so it is written into our
        # own collection — but it is what makes magnification and camera_length
        # interpretable, since camera_length still reads outside STEM where it
        # means nothing.
        #
        # Reading InstrumentMode is safe. Only the *setter* is on the DO NOT
        # TOUCH list (switching mode mid-acquisition), and nothing here writes.
        # TEMScripting InstrumentMode: 0 = TEM, 1 = STEM.
        read(
            "imaging_mode",
            lambda: ("TEM", "STEM")[int(self._scope.InstrumentModeControl.InstrumentMode)],
        )
        # TFS names the projection sub-mode differently from JEOL's function
        # mode, but it answers the same question: imaging or diffraction.
        # ProjectionSubMode: 1 = LM, 2 = Mi, 3 = SA, 4 = Mh, 5 = LAD, 6 = D.
        read("function_mode", lambda: str(self._proj.SubModeString))
        # ScanningServer.DwellTime read 2.5e-07 on this scope's TIA
        # (2026-08-24 check), so it is a real accessor, not a guess.
        read("dwell_time", lambda: float(self._scan.DwellTime))
        # Detector gain/offset are TIA detector settings whose accessor is
        # still unconfirmed. EDS counters live on the XrayServer and are only
        # meaningful while an acquisition is running. Explicit nulls, not
        # guesses.
        for field in (
            "detector_gain",
            "detector_offset",
            "eds_dead_time",
            "eds_input_count_rate",
            "eds_output_count_rate",
        ):
            unavailable[field] = "not yet mapped to a TIA accessor"

        state["_unavailable"] = unavailable
        return state

    def set_stem_magnification(self, mag: float) -> float:
        self._ill.StemMagnification = float(mag)
        return float(self._proj.Magnification)

    def get_stem_magnification(self) -> float:
        """Read the STEM magnification (TEM scripting:
        ``Instrument.Illumination.StemMagnification``, a double).

        Note this is the *illumination* STEM mag, the same property
        ``set_stem_magnification`` writes — not ``Projection.Magnification``
        (the TEM-mode imaging mag), which reads meaninglessly in STEM.

        The ``float()`` cast is load-bearing: the reply is pickled to a client
        running numpy 2.x while this server runs numpy<2, so only plain Python
        scalars may go on the wire.
        """
        return float(self._ill.StemMagnification)

    # ----- beam blanker ---------------------------------------------------

    def _force_blank(self) -> str:
        """Best-effort re-blank after a failed or ambiguous blanker operation.

        Never raises: the caller is already reporting an error and needs the
        outcome of this attempt in that message, not to be pre-empted by a
        second COM failure. Returns a phrase naming the *final* state, which
        is either confirmed blanked or explicitly unknown — never assumed.
        """
        try:
            if self.set_beam_blanked(True) is True:
                return "beam re-blanked, final state CONFIRMED BLANKED"
            return (
                "re-blank attempted but final state is UNKNOWN "
                "(read-back did not confirm blanked)"
            )
        except Exception as exc:  # noqa: BLE001 — best effort, must not mask
            return (
                f"re-blank attempted but final state is UNKNOWN "
                f"(COM error during re-blank: {exc!r})"
            )

    def blank_beam(self, on: bool) -> bool:
        """Blank (``on=True``) or unblank the beam.

        TEM scripting: ``Instrument.Illumination.BeamBlanked`` (bool,
        get/set) — the same property the acquisition routines toggle around
        every exposure. Not ``BlankerShutter``, which overrides the shutter
        interlocks.

        Fail-closed contract, because this is a dose guard:
          * ``on`` must be a real bool — a stray ``None`` coerced to ``False``
            would silently unblank;
          * the write is always verified by a read-back;
          * if the read-back raises, is unrecognised, or disagrees with the
            request, the beam is force-blanked and an error is raised naming
            whether the final state is confirmed blanked or unknown.

        Returns the confirmed read-back state as a plain Python bool (never a
        COM VARIANT_BOOL or numpy bool_ — the wire is pickle and the client
        runs a different numpy major version).
        """
        if not isinstance(on, bool):
            raise TypeError(f"blank_beam 'on' must be a bool, got {on!r}")
        try:
            actual = self.set_beam_blanked(on)
        except Exception as exc:  # noqa: BLE001 — COM error or unknown state
            # We do not know where the beam is. This is worst on an unblank
            # (the sample may be under an unverified beam), so blank first and
            # report second.
            outcome = self._force_blank()
            raise RuntimeError(
                f"blank_beam({on}) failed: {exc}; {outcome}"
            ) from exc
        if actual != on:
            outcome = self._force_blank()
            raise RuntimeError(
                f"blank_beam requested {on} but instrument reads {actual}; {outcome}"
            )
        return actual

    def get_beam_blank(self) -> bool:
        """The ``get_beam_blank`` wire route; delegates to
        :meth:`get_beam_blanked`, which raises rather than guessing if the
        property does not read as a recognised VARIANT_BOOL.
        """
        return self.get_beam_blanked()

    def rotation_center(self, new_center=None) -> dict[str, float]:
        rc = self._ill.RotationCenter
        if new_center is not None:
            rc.X = float(new_center[0])
            rc.Y = float(new_center[1])
        return {"X": rc.X, "Y": rc.Y}

    def beam_shift(self, new_shift=None) -> dict[str, float]:
        """Read (and optionally set) the STEM beam shift (``Illumination.Shift``).

        In STEM the image is the probe raster, so a static probe deflection via
        ``Illumination.Shift`` translates the whole field of view on the sample —
        a backlash-free fine corrector, unlike the stage. ``Shift`` is a COM
        Vector returned by value, so we read it, mutate ``.X``/``.Y``, and assign
        the whole Vector back (the documented TEM-scripting pattern for settable
        Vector properties). Units are native TIA shift units — the image-metres
        mapping is calibrated separately, not assumed here.
        """
        s = self._ill.Shift
        if new_shift is not None:
            s.X = float(new_shift[0])
            s.Y = float(new_shift[1])
            self._ill.Shift = s
        return {"X": s.X, "Y": s.Y}

    # ----- screen --------------------------------------------------------

    def screen_up(self) -> None:
        self._cam.MainScreen = SCREEN_UP

    def screen_down(self) -> None:
        self._cam.MainScreen = SCREEN_DOWN

    def get_screen_position(self) -> str:
        pos = self._cam.MainScreen
        return {SCREEN_UP: "up", SCREEN_DOWN: "down", SCREEN_MOVING: "moving"}.get(
            pos, "unknown"
        )

    # ----- HAADF ---------------------------------------------------------

    # --- beam blanker -----------------------------------------------------
    # The single COM reader/writer for the blanker: the acquisition
    # bracketing (_beam_unblanked), the blank_beam route, and _force_blank
    # all funnel through these two methods, so the fail-closed VARIANT_BOOL
    # read-back ("unknown is an error", see _variant_bool) holds on every
    # path. A structural test enforces that no other line assigns
    # Illumination.BeamBlanked.

    def get_beam_blanked(self) -> bool:
        return _variant_bool(self._ill.BeamBlanked, "beam blank state")

    def set_beam_blanked(self, blanked) -> bool:
        self._ill.BeamBlanked = bool(blanked)
        return _variant_bool(self._ill.BeamBlanked, "beam blank state")

    @contextlib.contextmanager
    def _beam_unblanked(self):
        """Unblank for the acquisition, then restore what was found.

        An acquisition should not change instrument state it was not asked to
        change: a session that had the beam unblanked must not get it blanked
        by taking a picture. Restoration runs on the failure path too — that
        is when leaving the beam on matters most, because nobody is watching a
        run that already failed.
        """
        was_blanked = self.get_beam_blanked()
        if was_blanked:
            self.set_beam_blanked(False)
        try:
            yield was_blanked
        finally:
            if was_blanked:
                self.set_beam_blanked(True)

    def acquire_haadf(self, dwell, shape, offset=(0, 0)):
        self._acq.AddAcqDevice(self._detector_by_name("HAADF"))
        sizeX, sizeY = int(shape[0]), int(shape[1])
        if self._acq_manager.IsAcquiring:
            self._acq_manager.Stop()
        self._ensure_window(sizeX, sizeY, "HAADF")
        if not self._acq_manager.DoesSetupExist("HAADF"):
            self._acq_manager.AddSetup("HAADF")
        self._acq_manager.SelectSetup("HAADF")
        scrange = self._scan.GetTotalScanRange
        length = np.maximum(sizeX, sizeY)
        startX = scrange.StartX / length * sizeX
        endX = scrange.EndX / length * sizeX
        startY = scrange.StartY / length * sizeY
        endY = scrange.EndY / length * sizeY
        resolution = (endX - startX) / sizeX
        self._scan.SetFrameScan(
            self._tia.Range2D(startX, startY, endX, endY), resolution
        )
        self._scan.DwellTime = float(dwell)
        calX = self._scan.ScanResolution
        calY = self._scan.ScanResolution
        self._scan.AcquireMode = TIA_ACQUIRE_MODE_SINGLE
        self._scan.ScanMode = TIA_SCAN_MODE_FRAME
        # "Analog3" is the Themis signal name, unvalidated on the Talos.
        self._acq_manager.LinkSignal("Analog3", self._d1.Image)
        with self._beam_unblanked():
            self._acq_manager.Start()
            while self._acq_manager.IsAcquiring:
                pass
        image_data = np.array(self._disp.Data.Array)
        unit_name = self._d1.SpatialUnit.unitString
        self._acq_manager.unlinkAllSignals()
        self._acq.RemoveAllAcqDevices()
        return image_data, calX, calY, unit_name

    def acquire_haadf_move_beam(self, dwell, shape, offset=(0, 0), beam_posX=0, beam_posY=0):
        """Acquire a HAADF survey, then park the beam at ``(beam_posX, beam_posY)``.

        Note: the beam-park happens *after* acquisition (the survey is taken
        with the normal scan), so this is "acquire survey then position beam
        for a follow-up", not "acquire HAADF with beam parked."
        """
        image_data, calX, calY, unit_name = self.acquire_haadf(dwell, shape, offset)

        scrange = self._scan.GetTotalScanRange
        if (
            beam_posX < scrange.StartX
            or beam_posX > scrange.EndX
            or beam_posY < scrange.StartY
            or beam_posY > scrange.EndY
        ):
            print(
                f"[WARN] Beam position ({beam_posX}, {beam_posY}) outside scan "
                f"range X:[{scrange.StartX},{scrange.EndX}] "
                f"Y:[{scrange.StartY},{scrange.EndY}]; not parking."
            )
            return image_data, calX, calY, unit_name

        marker = self._d1.FindObject("wtipBeamMarker")
        if marker is None:
            self._d1.AddBeamPositionMarker(
                "wtipBeamMarker", self._tia.Position2D(beam_posX, beam_posY)
            )
        else:
            marker.Position = self._tia.Position2D(beam_posX, beam_posY)
        self._scan.BeamPosition = self._tia.Position2D(beam_posX, beam_posY)
        return image_data, calX, calY, unit_name

    def acquire_haadf_live_scan(self, dwell, shape, offset=(0, 0)):
        self._acq.AddAcqDevice(self._detector_by_name("HAADF"))
        sizeX, sizeY = int(shape[0]), int(shape[1])
        if self._acq_manager.IsAcquiring:
            self._acq_manager.Stop()
        self._ensure_window(sizeX, sizeY, "HAADF Live Scan")
        if not self._acq_manager.DoesSetupExist("HAADF Live Scan"):
            self._acq_manager.AddSetup("HAADF Live Scan")
        self._acq_manager.SelectSetup("HAADF Live Scan")
        scrange = self._scan.GetTotalScanRange
        length = np.maximum(sizeX, sizeY)
        startX = scrange.StartX / length * sizeX
        endX = scrange.EndX / length * sizeX
        startY = scrange.StartY / length * sizeY
        endY = scrange.EndY / length * sizeY
        resolution = (endX - startX) / sizeX
        self._scan.SetFrameScan(
            self._tia.Range2D(startX, startY, endX, endY), resolution
        )
        self._scan.DwellTime = float(dwell)
        self._scan.AcquireMode = TIA_ACQUIRE_MODE_CONTINUOUS
        self._scan.ScanMode = TIA_SCAN_MODE_FRAME
        # "Analog3" is the Themis signal name, unvalidated on the Talos.
        self._acq_manager.LinkSignal("Analog3", self._d1.Image)
        # A start/stop pair cannot use the context manager: the beam stays
        # unblanked between two separate calls. The state found at start is
        # remembered so stop restores it, rather than blanking unconditionally
        # and changing what the operator had set.
        self._blank_state_before_live = self.get_beam_blanked()
        if self._blank_state_before_live:
            self.set_beam_blanked(False)
        self._acq_manager.Start()

    def stop_haadf_live_scan(self) -> None:
        if self._acq_manager.IsAcquiring:
            self._acq_manager.Stop()
        # Defaults to True if stop is called without a matching start: a live
        # scan that nobody started is not a reason to leave the beam on.
        if getattr(self, "_blank_state_before_live", True):
            self.set_beam_blanked(True)
        self._acq_manager.unlinkAllSignals()
        self._acq.RemoveAllAcqDevices()

    def get_scan_rotation(self) -> float:
        """Scan rotation in radians: AutoScript when that backend is on, else TIA.

        This TIA build answered "Unknown name" for ScanRotation on the
        2026-08-24 live run and Rotation is the other name the wrappers use;
        whichever answers first wins, both missing is a finding. AutoScript's
        optics.scan_rotation is the read that is known to work on this scope.
        """
        if self._autoscript_eds is not None:
            return self._autoscript_eds.scan_rotation()
        try:
            return float(self._scan.ScanRotation)
        except Exception:
            return float(self._scan.Rotation)

    def _tia_dispersion_names(self) -> list:
        """The TIA XrayServer dispersion labels as a plain list of strings."""
        names = self._xray.DispersionNames
        return [str(names[i]) for i in range(names.count)]

    def _park_beam(self, beam_posX, beam_posY) -> bool:
        """Park the TIA beam, declining a target outside the total scan range."""
        scrange = self._scan.GetTotalScanRange
        if (
            beam_posX < scrange.StartX
            or beam_posX > scrange.EndX
            or beam_posY < scrange.StartY
            or beam_posY > scrange.EndY
        ):
            print(
                f"[WARN] Beam position ({beam_posX}, {beam_posY}) outside scan "
                f"range X:[{scrange.StartX},{scrange.EndX}] "
                f"Y:[{scrange.StartY},{scrange.EndY}]; not parking."
            )
            return False
        self._scan.BeamPosition = self._tia.Position2D(beam_posX, beam_posY)
        return True

    def _beam_position_grid(self, rows: int, cols: int, region=None):
        """The ``(rows, cols, 2)`` TIA-coordinate grid an EDS map is registered to.

        ``region`` is a ``(left, top, width, height)`` fraction of the TIA
        frame; the grid then spans that share of the total scan range instead
        of the whole of it, because a cropped cube's positions are the box's.
        """
        left, top, width, height = (
            (0.0, 0.0, 1.0, 1.0) if region is None
            else check_region_rel("region", region)
        )
        scrange = self._scan.GetTotalScanRange
        span_x = float(scrange.EndX) - float(scrange.StartX)
        span_y = float(scrange.StartY) - float(scrange.EndY)
        xs = np.linspace(
            scrange.StartX + span_x * left,
            scrange.StartX + span_x * (left + width),
            cols,
        )
        ys = np.linspace(
            scrange.EndY + span_y * top,
            scrange.EndY + span_y * (top + height),
            rows,
        )
        grid = np.zeros((rows, cols, 2), dtype=float)
        for r in range(rows):
            for c in range(cols):
                grid[r, c] = (float(xs[c]), float(ys[r]))
        return grid

    def _autoscript_point_edx(
        self, beamposition, eds_dwell, dispersion_number, spotnumber
    ):
        """A point spectrum from AutoScript, with the beam parked by TIA first."""
        if not self._park_beam(float(beamposition[0]), float(beamposition[1])):
            raise ValueError(
                f"beam position {tuple(beamposition)!r} is outside the total "
                f"scan range, so the beam was not parked; a spectrum acquired "
                f"here would carry a position it was not taken at."
            )
        prev_spotnumber = self._ill.SpotsizeIndex
        self._ill.SpotsizeIndex = int(spotnumber)
        try:
            with self._beam_unblanked():
                return self._autoscript_eds.acquire_point(
                    eds_dwell, dispersion_number, self._tia_dispersion_names()
                )
        finally:
            self._ill.SpotsizeIndex = prev_spotnumber

    def _autoscript_eds_map(
        self,
        rows,
        cols,
        eds_dwell,
        dispersion_number,
        spotnumber,
        region_rel=None,
        drift_region_rel=None,
        frames=1,
    ):
        """An AutoScript spectrum image; its row 0 is the top, as the HAADF's is."""
        # Returned in the AutoScript raster frame (row 0 = first scan line);
        # acquire_eds_map rotates it into TIA's frame, see the note there.
        prev_spotnumber = self._ill.SpotsizeIndex
        self._ill.SpotsizeIndex = int(spotnumber)
        try:
            with self._beam_unblanked():
                return self._autoscript_eds.acquire_map(
                    rows,
                    cols,
                    eds_dwell,
                    dispersion_number,
                    self._tia_dispersion_names(),
                    self._eds_workdir,
                    region_rel,
                    drift_region_rel,
                    frames,
                )
        finally:
            self._ill.SpotsizeIndex = prev_spotnumber

    # ----- EDS -----------------------------------------------------------

    # The Themis defaults were dispersion 14 and spot 3. Index 14 addresses a
    # dispersion this scope does not have — ``probe_spec`` read 9 entries here,
    # so 0-8 is the whole range — and the client sends the index explicitly on
    # every call, so these defaults only ever fire for a direct caller. They
    # are set to the Talos values so that caller gets a working acquisition
    # rather than an out-of-range COM error.
    def acquire_point_edx(
        self, beamposition, eds_dwell=0.1, dispersion_number=0, spotnumber=5
    ):
        if self.eds_backend == EDS_BACKEND_AUTOSCRIPT:
            return self._autoscript_point_edx(
                beamposition, eds_dwell, dispersion_number, spotnumber
            )
        self._acq_manager.Reset()
        if self._acq_manager.IsAcquiring:
            self._acq_manager.Stop()
        prev_spotnumber = self._ill.SpotsizeIndex
        self._ill.SpotsizeIndex = int(spotnumber)
        self._ensure_edx_window("EDX Window")
        if not self._acq_manager.DoesSetupExist("EDX Window"):
            self._acq_manager.AddSetup("EDX Window")
        self._acq_manager.SelectSetup("EDX Window")
        self._xray.AcquireMode = TIA_ACQUIRE_MODE_SINGLE
        self._xray.DwellTime = float(eds_dwell)
        self._xray.Dispersion = self._xray.DispersionNames[int(dispersion_number)]
        self._acq_manager.LinkSignal("EDX", self._pr1)
        self._acq_manager.Stop()
        if not self._acq_manager.CanStart:
            print("[WARN] EDX cannot start")
        self._acq_manager.Reset()
        pos = self._tia.PositionCollection()
        pos.AddPosition(beamposition[0], beamposition[1])
        with self._beam_unblanked():
            self._acq_manager.AcquireSet(pos, eds_dwell)
            while self._acq_manager.IsAcquiring:
                pass
        edx = np.array(self._pr1.Data.Array)
        dispersion = self._pr1.Calibration.Delta
        self._ill.SpotsizeIndex = prev_spotnumber
        # Release the EDX signal and clear the accumulated spectrum series so
        # TIA frees the temporary series file
        # (C:\ProgramData\FEI\TIA\Temporary Files\EDXSeries*.ser). Without this,
        # repeated point acquisitions into the same reused display — e.g. the
        # software-rastered EDS map looping over many pixels — keep writing the
        # same .SER and TIA eventually fails with "Can't write .SER file".
        try:
            self._pr1.ClearSeries()
        except Exception:
            pass
        self._acq_manager.unlinkAllSignals()
        return edx, dispersion

    def acquire_eds_map(
        self,
        scan_shape,
        eds_dwell=0.1,
        haadf_dwell=3e-5,
        haadf_shape=(512, 512),
        offset=(0, 0),
        dispersion_number=0,
        spotnumber=5,
        region_rel=None,
        drift_region_rel=None,
        frames=1,
    ):
        """Native spectrum image: one ``AcquireSet`` over a full grid of beam
        positions, plus a companion HAADF survey acquired over the same field.

        Returns ``(cube, dispersion, haadf_image, calX, unit, beam_positions,
        region_px)`` where ``cube`` is ``(rows, cols, channels)`` and
        ``beam_positions`` is ``(rows, cols, 2)`` in TIA scan coordinates —
        both registered to the companion HAADF. ``region_px`` is the box the
        map was actually cropped to, in companion-HAADF pixels, or ``None``
        when the map covers the whole field.

        The grid spans ``GetTotalScanRange`` (same range math as
        ``acquire_haadf``); each position's spectrum is read back from the
        linked EDX spectrum object after the set completes.

        ``region_rel``, ``drift_region_rel`` and ``frames`` are Velox's
        spectrum-imaging model and reach only the AutoScript backend: TIA's
        ``AcquireSet`` takes a position collection and has no region, no frame
        count and no drift compensation, so it refuses them rather than
        mapping the whole field while the operator watches a box.
        """
        rows, cols = int(scan_shape[0]), int(scan_shape[1])
        frames = 1 if frames is None else int(frames)
        if self.eds_backend != EDS_BACKEND_AUTOSCRIPT and (
            region_rel is not None or drift_region_rel is not None or frames != 1
        ):
            raise NotImplementedError(
                f"the {EDS_BACKEND_TIA!r} EDS backend cannot honour a map "
                f"region, a drift region or a frame count: TIA's AcquireSet "
                f"maps the positions it is handed, one pass, and has no "
                f"region, no number of frames and no drift compensation. Run "
                f"the server with --eds-backend {EDS_BACKEND_AUTOSCRIPT}, or "
                f"ask for one frame over the full field."
            )
        region_rel = (
            None if region_rel is None
            else check_region_rel("region_rel", region_rel)
        )
        drift_region_rel = (
            None if drift_region_rel is None
            else check_region_rel("drift_region_rel", drift_region_rel)
        )

        # Companion HAADF first (same field of view, normal frame raster).
        haadf_image, calX, _calY, unit_name = self.acquire_haadf(
            haadf_dwell, haadf_shape, offset
        )

        if self.eds_backend == EDS_BACKEND_AUTOSCRIPT:
            cube, dispersion, _offset_ev = self._autoscript_eds_map(
                rows, cols, eds_dwell, dispersion_number, spotnumber,
                region_rel, drift_region_rel, frames,
            )
            # MEASURED 2026-09-03 (run-20260903T171019-e2ab2f, TiO2 particles):
            # the AutoScript raster is a quarter turn off TIA's Data.Array
            # frame. The cube's total-count image correlates r=+0.95 with the
            # companion HAADF after this rotation and below 0.2 in the other
            # seven orientations. Square grids only, so the shape survives.
            cube = np.ascontiguousarray(np.rot90(cube, -1, axes=(0, 1)))
            grid_rows, grid_cols = int(cube.shape[0]), int(cube.shape[1])
            return (
                cube,
                dispersion,
                haadf_image,
                calX,
                unit_name,
                self._beam_position_grid(grid_rows, grid_cols, region_rel),
                (
                    None if region_rel is None
                    else region_to_pixels(
                        region_rel, np.asarray(haadf_image).shape[:2]
                    )
                ),
            )

        # Configure the X-ray (EDS) acquisition exactly as point EDS does.
        self._acq_manager.Reset()
        if self._acq_manager.IsAcquiring:
            self._acq_manager.Stop()
        prev_spotnumber = self._ill.SpotsizeIndex
        self._ill.SpotsizeIndex = int(spotnumber)
        self._ensure_edx_window("EDX Window")
        if not self._acq_manager.DoesSetupExist("EDX Window"):
            self._acq_manager.AddSetup("EDX Window")
        self._acq_manager.SelectSetup("EDX Window")
        self._xray.AcquireMode = TIA_ACQUIRE_MODE_SINGLE
        self._xray.DwellTime = float(eds_dwell)
        self._xray.Dispersion = self._xray.DispersionNames[int(dispersion_number)]
        self._acq_manager.LinkSignal("EDX", self._pr1)
        self._acq_manager.Stop()
        if not self._acq_manager.CanStart:
            print("[WARN] EDX map cannot start")
        self._acq_manager.Reset()

        # Build the full-grid PositionCollection across the scan range. Mirror
        # acquire_haadf's range normalisation so the grid lines up with the
        # companion HAADF field of view.
        scrange = self._scan.GetTotalScanRange
        xs = np.linspace(scrange.StartX, scrange.EndX, cols)
        # Rows run high-Y -> low-Y so cube row 0 is the top of the displayed
        # (rotated) companion HAADF, matching the software-rastered map.
        # Without this the native cube comes out vertically flipped (np.flipud)
        # relative to the HAADF and the rastered map. Both `cube` and
        # `beam_positions` are built from this order, so they stay registered.
        ys = np.linspace(scrange.EndY, scrange.StartY, rows)
        pos = self._tia.PositionCollection()
        beam_positions = np.zeros((rows, cols, 2), dtype=float)
        for r in range(rows):
            for c in range(cols):
                bx, by = float(xs[c]), float(ys[r])
                pos.AddPosition(bx, by)
                beam_positions[r, c] = (bx, by)

        # One acquisition over the whole grid.
        with self._beam_unblanked():
            self._acq_manager.AcquireSet(pos, eds_dwell)
            while self._acq_manager.IsAcquiring:
                pass

        # Read back per-position spectra into a cube. ``AcquireSet`` stores one
        # spectrum per position as a SERIES on the linked spectrum object — it
        # does NOT expose them through ``Data.Array``, which only ever returns
        # the *current* series frame. Walk the series via the ``NumberInSeries``
        # property (confirmed on the Themis: ``SeriesCount`` == n_positions, the
        # ``NumberInSeries`` setter selects a frame, and ``MoveSeries`` is not
        # available on that TIA build). Positions were added row-major
        # (index = r*cols + c), so frame i maps straight to (r, c).
        dispersion = self._pr1.Calibration.Delta
        n_positions = rows * cols
        try:
            series_count = int(self._pr1.SeriesCount)
        except Exception:
            series_count = 0

        if series_count >= n_positions:
            channels = np.asarray(self._pr1.Data.Array).shape[0]
            flat = np.zeros((n_positions, channels), dtype=float)
            for i in range(n_positions):
                self._pr1.NumberInSeries = i
                flat[i] = np.asarray(self._pr1.Data.Array)
            cube = flat.reshape(rows, cols, channels)
        else:
            # No usable series (older/!= TIA build): tile the single spectrum so
            # the shape is still correct, but warn — the map is NOT spatially
            # resolved in this case.
            print(
                f"[WARN] EDX SeriesCount={series_count} < {n_positions} "
                f"positions; returning a tiled single spectrum (the EDS map "
                f"will be spatially flat). Validate the series read-back."
            )
            raw = np.asarray(self._pr1.Data.Array)
            channels = raw.shape[0]
            cube = np.zeros((rows, cols, channels), dtype=float)
            cube[:] = raw

        self._ill.SpotsizeIndex = prev_spotnumber
        self._acq_manager.unlinkAllSignals()
        return (
            cube, dispersion, haadf_image, calX, unit_name, beam_positions, None
        )

    # ----- drift compensation (option (b) scope experiment) ---------------

    def set_drift_rate(self, x, y):
        """``ScanningServer.SetDriftRate`` — units and effect UNVALIDATED.

        TIA lists the members and documents no semantics: whether the rate
        applies to spot-mode ``AcquireSet`` positions (which is what an EDS map
        is made of), and in what units, is exactly what the next scope session
        is meant to settle. Ported whole from the Themis — the Talos survey
        found the same ``ScanningServer`` — and unvalidated on both.
        """
        self._scan.SetDriftRate(float(x), float(y))
        return self.get_drift_rate()

    def get_drift_rate(self):
        try:
            return (float(self._scan.DriftRateX), float(self._scan.DriftRateY))
        except Exception:
            return None

    # ----- ED (electron diffraction) -------------------------------------

    def acquire_point_ed_without_window(
        self,
        ExposureTime=0.1,
        ImageSize=2,
        binning=2,
        spotnumber=9,
        camera_name="BM-Ceta",
    ):
        """Refused on this instrument — there is no camera on this COM surface.

        ``probe_spec`` read ``Acquisition.Cameras`` as EMPTY here. This is a
        Velox-era Talos: BM-Ceta is real hardware, but it is presented by
        AutoScript and not by TEMScripting, so no camera name can resolve on
        this path. The Themis body would have raised a ``KeyError`` naming an
        empty candidate list, which reads like a mis-typed camera name rather
        than the structural fact it is.
        """
        raise RuntimeError(
            f"TEMScripting exposes no cameras on this instrument, so the ZMQ "
            f"route cannot acquire diffraction with camera {camera_name!r}: "
            f"Acquisition.Cameras is empty on this Velox-era Talos and BM-Ceta "
            f"is reachable only through AutoScript. Use the AutoScript "
            f"transport for camera work; the COM path here covers the scanning "
            f"detectors (HAADF) and the TIA EDS stack only."
        )

    # ----- probe ---------------------------------------------------------

    def probe_spec(self) -> dict:
        """One-time COM survey for client-side InstrumentSpec.

        Ported from ``themis_server.py`` (the working precedent), with one
        difference: every field is gathered independently, so a COM surface
        that only partly matches the Themis still returns everything it can
        and reports the failures in band. On first contact with the Talos
        each miss is a finding, and one broken accessor must not cost the
        rest of the survey.
        """
        spec: dict = {}
        failures: dict[str, str] = {}

        def gather(field, read):
            try:
                spec[field] = read()
            except Exception as exc:  # noqa: BLE001 — a miss is a finding
                failures[field] = f"{type(exc).__name__}: {exc}"

        gather(
            "product_family",
            lambda: int(self._scope.Configuration.ProductFamily),
        )
        gather(
            "condenser_lens_system",
            lambda: int(self._scope.Configuration.CondenserLensSystem),
        )
        gather("stage_holder", lambda: int(self._stage.Holder))
        gather(
            "detector_names",
            lambda: [
                self._acq.Detectors.Item(i).Info.Name
                for i in range(self._acq.Detectors.Count)
            ],
        )
        gather(
            "camera_names",
            lambda: [
                self._acq.Cameras.Item(i).Info.Name
                for i in range(self._acq.Cameras.Count)
            ],
        )
        gather(
            "eds_dispersions",
            lambda: [
                self._xray.DispersionNames[i]
                for i in range(self._xray.DispersionNames.count)
            ],
        )

        if failures:
            spec["_unavailable"] = failures
        return spec


# --- ZMQ server loop -----------------------------------------------------


#: Instructions that only read state. Everything else drives the instrument —
#: acquisitions included, since they move the beam and occupy a detector — and
#: so requires ownership.
_READ_ONLY = frozenset(
    {
        "ping",
        "get_stage_pos",
        "get_screen_position",
        "get_defocus",
        "get_instrument_state",
        "get_beam_blank",
        "get_stem_magnification",
        "get_drift_rate",
        "get_scan_rotation",
        "probe_spec",
        "lock_status",
    }
)


def _dispatch(microscope: TIAControl, msg: dict, lock=None) -> dict:
    instruction = msg.get("type")
    client_id = msg.get("client_id")

    if lock is not None:
        if instruction == "acquire_lock":
            return {
                "reply_message": "ok",
                "reply_data": lock.acquire(client_id, msg.get("info")),
            }
        if instruction == "release_lock":
            return {"reply_message": "ok", "reply_data": lock.release(client_id)}
        if instruction == "lock_status":
            return {"reply_message": "ok", "reply_data": lock.status()}
        if instruction not in _READ_ONLY:
            lock.require(client_id)

    if instruction == "ping":
        return {"reply_message": "pinged", "reply_data": None}
    elif instruction == "get_stage_pos":
        return {"reply_message": "ok", "reply_data": microscope.get_stage_pos()}
    elif instruction == "HAADF":
        data = microscope.acquire_haadf(msg["dwell"], msg["shape"], msg["offset"])
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "HAADF_beampos":
        data = microscope.acquire_haadf_move_beam(
            msg["dwell"], msg["shape"], msg["offset"], msg["x"], msg["y"]
        )
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "acquire_haadf_live_scan":
        microscope.acquire_haadf_live_scan(msg["dwell"], msg["shape"], msg["offset"])
        return {"reply_message": "ok", "reply_data": None}
    elif instruction == "stop_haadf_live_scan":
        microscope.stop_haadf_live_scan()
        return {"reply_message": "ok", "reply_data": None}
    elif instruction == "point_edx":
        data = microscope.acquire_point_edx(
            msg["beamposition"],
            msg["eds_dwell"],
            msg["dispersion_number"],
            msg["spotnumber"],
        )
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "eds_map":
        data = microscope.acquire_eds_map(
            msg["scan_shape"],
            msg["eds_dwell"],
            msg["haadf_dwell"],
            msg["haadf_shape"],
            msg["offset"],
            msg["dispersion_number"],
            msg["spotnumber"],
            msg.get("region_rel"),
            msg.get("drift_region_rel"),
            msg.get("frames", 1),
        )
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "set_drift_rate":
        data = microscope.set_drift_rate(msg["x"], msg["y"])
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "get_drift_rate":
        return {"reply_message": "ok", "reply_data": microscope.get_drift_rate()}
    elif instruction == "get_scan_rotation":
        return {"reply_message": "ok", "reply_data": microscope.get_scan_rotation()}
    elif instruction == "point_ed_without_window":
        data = microscope.acquire_point_ed_without_window(
            msg["ExposureTime"],
            msg["ImageSize"],
            msg["binning"],
            msg["spotnumber"],
            camera_name=msg.get("camera_name", "BM-Ceta"),
        )
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "move_stage_delta":
        # Infer axis bitmask from non-zero deltas.
        mask = 0
        if msg["dX"] or msg["dY"]:
            mask |= AXIS_XY
        if msg["dZ"]:
            mask |= AXIS_Z
        if msg["dA"]:
            mask |= AXIS_A
        if msg["dB"]:
            mask |= AXIS_B
        data = microscope.move_stage_delta(
            msg["dX"],
            msg["dY"],
            msg["dZ"],
            msg["dA"],
            msg["dB"],
            mask or AXIS_XY,
            speed=msg.get("speed"),
        )
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "change_defocus":
        df = microscope.change_defocus(msg["df"])
        return {"reply_message": "ok", "reply_data": df}
    elif instruction == "set_defocus":
        df = microscope.set_defocus(msg["df"])
        return {"reply_message": "ok", "reply_data": df}
    elif instruction == "get_defocus":
        return {"reply_message": "ok", "reply_data": microscope.get_defocus()}
    elif instruction == "get_instrument_state":
        data = microscope.get_instrument_state()
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "set_stem_magnification":
        mag = microscope.set_stem_magnification(msg["magIndex"])
        return {"reply_message": "ok", "reply_data": mag}
    elif instruction == "get_stem_magnification":
        mag = microscope.get_stem_magnification()
        return {"reply_message": "ok", "reply_data": mag}
    elif instruction == "blank_beam":
        blanked = microscope.blank_beam(msg["on"])
        return {"reply_message": "ok", "reply_data": blanked}
    elif instruction == "get_beam_blank":
        return {"reply_message": "ok", "reply_data": microscope.get_beam_blank()}
    elif instruction == "RotationCenter":
        new_center = msg.get("new_center")
        data = microscope.rotation_center(new_center)
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "BeamShift":
        new_shift = msg.get("new_shift")
        data = microscope.beam_shift(new_shift)
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "screen_up":
        microscope.screen_up()
        return {"reply_message": "ok", "reply_data": None}
    elif instruction == "screen_down":
        microscope.screen_down()
        return {"reply_message": "ok", "reply_data": None}
    elif instruction == "get_screen_position":
        data = microscope.get_screen_position()
        return {"reply_message": "ok", "reply_data": data}
    elif instruction == "probe_spec":
        return {"reply_message": "ok", "reply_data": microscope.probe_spec()}
    else:
        return {
            "reply_message": f"Unknown instruction: {instruction}",
            "reply_data": None,
        }


def main(port: int = 7001, eds_backend: str = EDS_BACKEND_TIA) -> None:
    microscope = TIAControl(eds_backend=eds_backend)
    print(f"[INFO] EDS backend: {microscope.eds_backend}")
    lock = RunLock()
    ctx = zmq.Context()
    socket = ctx.socket(zmq.REP)
    socket.setsockopt(zmq.LINGER, 0)
    address = f"tcp://*:{port}"
    try:
        socket.bind(address)
    except zmq.ZMQError as exc:
        if getattr(exc, "errno", None) in (zmq.EADDRINUSE, 98, 10048):
            print(
                f"[ERROR] Port {port} is still in use. "
                f"Close the conflicting process and try again."
            )
            socket.close(0)
            ctx.term()
            sys.exit(1)
        raise
    print(f"[INFO] Spectra server online at {address}")

    def shutdown(_signum, _frame):
        print("\n[INFO] Shutting down Spectra server.")
        socket.close(0)
        ctx.term()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    while True:
        message = pickle.loads(socket.recv())
        instruction = message.get("type")
        print(f"[INFO] {instruction}")
        try:
            reply = _dispatch(microscope, message, lock)
        except Exception as exc:  # noqa: BLE001 — wrap any COM error into reply
            reply = {"reply_message": f"error: {exc!r}", "reply_data": None}
            print(f"[ERROR] {instruction}: {exc!r}")
        socket.send(pickle.dumps(reply))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="TFS Spectra microscope server (ZMQ + COM)."
    )
    parser.add_argument("--port", type=int, default=7001, help="ZMQ REP port")
    parser.add_argument(
        "--eds-backend",
        choices=EDS_BACKENDS,
        default=EDS_BACKEND_TIA,
        help=(
            "Where EDS counts come from: 'tia' uses the TIA XrayServer, "
            "'autoscript' uses AutoScript on this PC (port 7521) and reads the EMD "
            "file it writes."
        ),
    )
    args = parser.parse_args()
    main(args.port, args.eds_backend)
