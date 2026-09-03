"""The AutoScript EDS backend of ``servers/tfs/spectra_server.py``.

The Talos F200i returns all-zero X-ray counts through TIA's XrayServer while
the same DualX detector answers through AutoScript, so the server can be told
to take its EDS from AutoScript and read the Velox EMD file the vendor API
writes. Everything here runs off synthetic EMD files and fakes: no COM, no
AutoScript, no instrument.
"""

from __future__ import annotations

import inspect
import json
import types
from pathlib import Path

import numpy as np
import pytest

from nimbus.servers.tfs import spectra_server
from nimbus.servers.tfs.spectra_server import (
    AutoScriptEds,
    TIAControl,
    autoscript_eds_choice,
    parse_tia_dispersion,
    read_spectrum_emd,
    read_spectrum_image_emd,
)

#: The nine combined dispersion/shaping-time entries TIA offers on this scope.
TIA_NAMES = [
    "5 eV/ch, 6.0 us",
    "5 eV/ch, 2.9 us",
    "5 eV/ch, 1.3 us",
    "10 eV/ch, 6.0 us",
    "10 eV/ch, 2.9 us",
    "10 eV/ch, 1.3 us",
    "20 eV/ch, 6.0 us",
    "20 eV/ch, 2.9 us",
    "20 eV/ch, 1.3 us",
]

#: What ``detectors.get_eds_detector("DualX")`` reports on this column.
DETECTOR_DISPERSIONS = [5.0, 10.0, 20.0]
DETECTOR_SHAPING_TIMES = [1.2574e-06, 2.9082e-06, 5.9738e-06]

METADATA_ROWS = 60000
MARKER = 0xFFFF


# --- the dispersion helpers ----------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("5 eV/ch, 6.0 us", (5.0, 6.0e-06)),
        ("10 eV/ch, 2.9 us", (10.0, 2.9e-06)),
        ("20 eV/ch, 1.3 us", (20.0, 1.3e-06)),
        ("  20 eV/ch, 1.3 us  ", (20.0, 1.3e-06)),
    ],
)
def test_a_tia_dispersion_name_parses_to_ev_and_seconds(name, expected):
    dispersion, shaping = parse_tia_dispersion(name)
    assert dispersion == pytest.approx(expected[0])
    assert shaping == pytest.approx(expected[1])


@pytest.mark.parametrize(
    "name",
    ["", "5 eV/ch", "6.0 us", "5 keV/ch, 6.0 us", "5 eV/ch, 6.0 ms", "dispersion 3"],
)
def test_anything_that_is_not_a_tia_dispersion_name_is_refused(name):
    with pytest.raises(ValueError, match="TIA dispersion name"):
        parse_tia_dispersion(name)


def test_every_tia_index_maps_onto_an_autoscript_dispersion_and_shaping_time():
    """TIA enumerates the pairs, AutoScript the two lists separately."""
    chosen = [
        autoscript_eds_choice(
            TIA_NAMES, index, DETECTOR_DISPERSIONS, DETECTOR_SHAPING_TIMES
        )
        for index in range(len(TIA_NAMES))
    ]
    assert chosen == [
        (5.0, 5.9738e-06),
        (5.0, 2.9082e-06),
        (5.0, 1.2574e-06),
        (10.0, 5.9738e-06),
        (10.0, 2.9082e-06),
        (10.0, 1.2574e-06),
        (20.0, 5.9738e-06),
        (20.0, 2.9082e-06),
        (20.0, 1.2574e-06),
    ]


def test_the_shaping_time_is_the_nearest_the_detector_actually_has():
    """TIA rounds its labels (6.0 us) where the detector reports 5.9738e-06."""
    _, shaping = autoscript_eds_choice(
        TIA_NAMES, 0, DETECTOR_DISPERSIONS, DETECTOR_SHAPING_TIMES
    )
    assert shaping in DETECTOR_SHAPING_TIMES


@pytest.mark.parametrize("index", [-1, 9, 14])
def test_an_out_of_range_index_names_the_list_it_was_out_of(index):
    """14 is the Themis default; on this scope it addresses nothing."""
    with pytest.raises(IndexError) as excinfo:
        autoscript_eds_choice(
            TIA_NAMES, index, DETECTOR_DISPERSIONS, DETECTOR_SHAPING_TIMES
        )
    assert "5 eV/ch, 6.0 us" in str(excinfo.value)


def test_a_dispersion_the_detector_does_not_offer_is_refused_not_approximated():
    with pytest.raises(ValueError) as excinfo:
        autoscript_eds_choice(TIA_NAMES, 3, [5.0, 20.0], DETECTOR_SHAPING_TIMES)
    assert "10.0" in str(excinfo.value)


# --- synthetic EMD files --------------------------------------------------


def _metadata_column(rows, cols, scan_size, dispersion, offset):
    payload = {
        "Detectors": {
            "Detector-0": {
                "DetectorName": "HAADF",
                "DetectorType": "ScanningDetector",
                "Gain": "28.7",
            },
            "Detector-1": {
                "DetectorName": "DualX1",
                "DetectorType": "AnalyticalDetector",
                "Dispersion": str(dispersion),
                "OffsetEnergy": str(offset),
                "PulseProcessTime": "5.9738240195240392e-06",
            },
        },
        "Scan": {
            "ScanSize": {"width": str(scan_size), "height": str(scan_size)},
            "ScanArea": {
                "left": "0",
                "top": "0",
                "right": str(cols / scan_size),
                "bottom": str(rows / scan_size),
            },
        },
        "BinaryResult": {"Detector": "DualX"},
    }
    raw = json.dumps(payload).encode("utf-8")
    column = np.zeros(METADATA_ROWS, dtype=np.uint8)
    column[: len(raw)] = np.frombuffer(raw, dtype=np.uint8)
    return column


def _events_at(frame, pixel, channels):
    if (pixel + frame) % 3:
        return []
    return [(pixel * 7 + frame * 13) % channels]


def _write_spectrum_image_emd(
    path,
    rows=6,
    cols=6,
    frames=4,
    channels=64,
    scan_size=512,
    dispersion=10.0,
    offset=-479.85,
    stream_values=None,
    summed=None,
):
    h5py = pytest.importorskip("h5py")
    pixels = rows * cols
    if stream_values is None:
        stream_values = []
        for frame in range(frames):
            for pixel in range(pixels):
                stream_values.extend(_events_at(frame, pixel, channels))
                stream_values.append(MARKER)
    stream = np.asarray(stream_values, dtype=np.uint16)
    if summed is None:
        summed = np.bincount(
            stream[stream != MARKER].astype(np.int64), minlength=channels
        ).astype(np.uint32)
    metadata = np.repeat(
        _metadata_column(rows, cols, scan_size, dispersion, offset)[:, None],
        max(frames, 1),
        axis=1,
    )
    with h5py.File(path, "w") as handle:
        group = handle.create_group("Data/SpectrumStream/e8fbe2054ff946afbb")
        group.create_dataset("Data", data=stream.reshape(-1, 1))
        group.create_dataset(
            "AcquisitionSettings",
            data=[
                json.dumps(
                    {
                        "encoding": "uint16",
                        "bincount": str(channels),
                        "StreamEncoding": "uint16",
                        "RasterScanDefinition": {
                            "Width": str(scan_size),
                            "Height": str(scan_size),
                        },
                    }
                )
            ],
        )
        group.create_dataset("Metadata", data=metadata)
        group.create_dataset(
            "FrameLocationTable",
            data=np.zeros((max(frames, 1), 1), dtype=np.uint64),
        )
        spectrum = handle.create_group("Data/Spectrum/a8d579527f0143ae94")
        spectrum.create_dataset(
            "Data", data=np.asarray(summed, dtype=np.uint32).reshape(-1, 1)
        )
        spectrum.create_dataset(
            "Metadata",
            data=_metadata_column(rows, cols, scan_size, dispersion, offset)[:, None],
        )
    return path


def _expected_cube(rows, cols, frames, channels):
    cube = np.zeros((rows, cols, channels), dtype=np.uint32)
    for frame in range(frames):
        for pixel in range(rows * cols):
            for channel in _events_at(frame, pixel, channels):
                cube[pixel // cols, pixel % cols, channel] += 1
    return cube


def test_the_cube_is_rebuilt_from_every_frame_of_the_event_stream(tmp_path):
    """0xFFFF ends a pixel and the raster repeats, so frames accumulate."""
    path = _write_spectrum_image_emd(tmp_path / "si.emd", rows=6, cols=6, frames=4)
    cube, dispersion, offset = read_spectrum_image_emd(path, 6, 6)
    assert cube.shape == (6, 6, 64)
    assert np.array_equal(cube, _expected_cube(6, 6, 4, 64))
    assert dispersion == pytest.approx(10.0)
    assert offset == pytest.approx(-479.85)


def test_the_rebuilt_cube_sums_to_the_summed_spectrum_stored_beside_it(tmp_path):
    path = _write_spectrum_image_emd(tmp_path / "si.emd", rows=5, cols=5, frames=3)
    cube, _, _ = read_spectrum_image_emd(path, 5, 5)
    h5py = pytest.importorskip("h5py")
    with h5py.File(path, "r") as handle:
        summed = np.asarray(
            handle["Data/Spectrum/a8d579527f0143ae94/Data"]
        ).ravel()
    assert np.array_equal(cube.sum(axis=(0, 1), dtype=np.int64), summed)


def test_a_single_frame_stream_reads_the_same_way(tmp_path):
    path = _write_spectrum_image_emd(tmp_path / "si.emd", rows=4, cols=4, frames=1)
    cube, _, _ = read_spectrum_image_emd(path, 4, 4)
    assert np.array_equal(cube, _expected_cube(4, 4, 1, 64))


def test_a_non_square_grid_reads_with_row_zero_first(tmp_path):
    """Row 0 of the stream is the top of the scanned area, as the STEM image is."""
    path = _write_spectrum_image_emd(tmp_path / "si.emd", rows=5, cols=3, frames=2)
    cube, _, _ = read_spectrum_image_emd(path, 5, 3)
    assert cube.shape == (5, 3, 64)
    assert np.array_equal(cube, _expected_cube(5, 3, 2, 64))


def test_a_transposed_shape_is_refused_by_the_scan_area_in_the_metadata(tmp_path):
    path = _write_spectrum_image_emd(tmp_path / "si.emd", rows=5, cols=3, frames=2)
    with pytest.raises(ValueError, match="5x3"):
        read_spectrum_image_emd(path, 3, 5)


def test_a_stream_that_is_not_a_whole_number_of_frames_is_refused(tmp_path):
    values = [MARKER] * 17
    path = _write_spectrum_image_emd(
        tmp_path / "si.emd",
        rows=4,
        cols=4,
        frames=1,
        stream_values=values,
    )
    with pytest.raises(ValueError, match="pixel-advance markers"):
        read_spectrum_image_emd(path, 4, 4)


def test_a_cube_that_disagrees_with_the_summed_spectrum_is_refused(tmp_path):
    channels = 64
    summed = np.zeros(channels, dtype=np.uint32)
    summed[3] = 99
    path = _write_spectrum_image_emd(
        tmp_path / "si.emd", rows=4, cols=4, frames=2, summed=summed
    )
    with pytest.raises(ValueError, match="does not match"):
        read_spectrum_image_emd(path, 4, 4)


def test_an_event_beyond_the_declared_bin_count_is_refused(tmp_path):
    values = [70, MARKER] + [MARKER] * 15
    path = _write_spectrum_image_emd(
        tmp_path / "si.emd",
        rows=4,
        cols=4,
        frames=1,
        channels=64,
        stream_values=values,
        summed=np.zeros(64, dtype=np.uint32),
    )
    with pytest.raises(ValueError, match="declares only 64 bins"):
        read_spectrum_image_emd(path, 4, 4)


def _write_spectrum_emd(path, channels=64, dispersion=5.0, offset=-479.85):
    h5py = pytest.importorskip("h5py")
    counts = np.zeros(channels, dtype=np.uint32)
    for channel in (3, 11, 11, 40):
        counts[channel] += 1
    stream = np.asarray([3, 11, 11, 40], dtype=np.uint16)
    with h5py.File(path, "w") as handle:
        spectrum = handle.create_group("Data/Spectrum/ccad94becac8411e87")
        spectrum.create_dataset("Data", data=counts.reshape(-1, 1))
        spectrum.create_dataset(
            "Metadata",
            data=_metadata_column(1, 1, 512, dispersion, offset)[:, None],
        )
        group = handle.create_group("Data/SpectrumStream/bc6aa35f994648b3af")
        group.create_dataset("Data", data=stream.reshape(-1, 1))
        group.create_dataset(
            "AcquisitionSettings",
            data=[json.dumps({"encoding": "uint16", "bincount": str(channels)})],
        )
        group.create_dataset(
            "Metadata",
            data=_metadata_column(1, 1, 512, dispersion, offset)[:, None],
        )
    return path, counts


def test_a_point_spectrum_emd_reads_counts_and_its_energy_calibration(tmp_path):
    """A point stream carries no 0xFFFF markers at all — one pixel, no advance."""
    path, counts = _write_spectrum_emd(tmp_path / "point.emd")
    read, dispersion, offset = read_spectrum_emd(path)
    assert np.array_equal(read, counts)
    assert read.ndim == 1
    assert dispersion == pytest.approx(5.0)
    assert offset == pytest.approx(-479.85)


def test_a_point_spectrum_that_disagrees_with_its_event_stream_is_refused(tmp_path):
    h5py = pytest.importorskip("h5py")
    path, _ = _write_spectrum_emd(tmp_path / "point.emd")
    with h5py.File(path, "r+") as handle:
        handle["Data/Spectrum/ccad94becac8411e87/Data"][3, 0] = 7
    with pytest.raises(ValueError, match="events in the stream"):
        read_spectrum_emd(path)


def test_an_emd_without_the_groups_the_reader_needs_says_so(tmp_path):
    h5py = pytest.importorskip("h5py")
    path = tmp_path / "empty.emd"
    with h5py.File(path, "w") as handle:
        handle.create_group("Data/Image/abc")
    with pytest.raises(ValueError, match="no Data/SpectrumStream"):
        read_spectrum_image_emd(path, 2, 2)


# --- the AutoScript backend on TIAControl ---------------------------------


class _DispersionNames:
    """``XrayServer.DispersionNames`` — indexable, with a lower-case ``count``."""

    def __init__(self, names):
        self._names = list(names)

    def __getitem__(self, index):
        return self._names[index]

    @property
    def count(self):
        return len(self._names)


class _Range:
    StartX = -1.0
    EndX = 1.0
    StartY = -1.0
    EndY = 1.0


class _Scan:
    def __init__(self):
        self.GetTotalScanRange = _Range()
        self.BeamPosition = None


class _Tia:
    @staticmethod
    def Position2D(x, y):
        return (x, y)


class _Illumination:
    def __init__(self, spot=3, blanked=True):
        self.SpotsizeIndex = spot
        self.BeamBlanked = blanked


class _XrayServer:
    def __init__(self, names):
        self.DispersionNames = _DispersionNames(names)


class _FakeEds:
    """Stands in for ``AutoScriptEds``, recording the state it was called in."""

    def __init__(self, illumination, cube, counts):
        self.illumination = illumination
        self.cube = cube
        self.counts = counts
        self.map_calls = []
        self.point_calls = []
        self.spot_during = []
        self.blanked_during = []

    def _observe(self):
        self.spot_during.append(self.illumination.SpotsizeIndex)
        self.blanked_during.append(self.illumination.BeamBlanked)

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
        self._observe()
        self.map_calls.append(
            (rows, cols, eds_dwell, dispersion_number, list(tia_dispersion_names),
             workdir, region_rel, drift_region_rel, frames)
        )
        cube = self.cube
        if region_rel is not None:
            box = spectra_server.tia_box_to_autoscript(region_rel)
            grid = spectra_server.region_grid(box, rows)
            cube = cube[: grid[0], : grid[1]]
        return cube, 10.0, -479.85

    def acquire_point(self, eds_dwell, dispersion_number, tia_dispersion_names):
        self._observe()
        self.point_calls.append(
            (eds_dwell, dispersion_number, list(tia_dispersion_names))
        )
        return self.counts, 10.0


class _AcqManager:
    """A TIA acquisition manager that fails loudly if the TIA path is entered."""

    IsAcquiring = False

    def Reset(self):
        raise RuntimeError("the TIA EDS path ran")


class _Scope:
    acquire_eds_map = TIAControl.acquire_eds_map
    acquire_point_edx = TIAControl.acquire_point_edx
    _autoscript_eds_map = TIAControl._autoscript_eds_map
    _autoscript_point_edx = TIAControl._autoscript_point_edx
    _beam_position_grid = TIAControl._beam_position_grid
    _tia_dispersion_names = TIAControl._tia_dispersion_names
    _park_beam = TIAControl._park_beam
    _beam_unblanked = TIAControl._beam_unblanked
    get_beam_blanked = TIAControl.get_beam_blanked
    set_beam_blanked = TIAControl.set_beam_blanked

    def __init__(self, backend, cube=None, counts=None):
        self.eds_backend = backend
        self._eds_workdir = "C:\\Temp\\nimbus"
        self._ill = _Illumination()
        self._scan = _Scan()
        self._tia = _Tia()
        self._xray = _XrayServer(TIA_NAMES)
        self._acq_manager = _AcqManager()
        if cube is None:
            cube = np.arange(3 * 3 * 8, dtype=np.uint32).reshape(3, 3, 8)
        if counts is None:
            counts = np.arange(8, dtype=np.uint32)
        self._autoscript_eds = _FakeEds(self._ill, cube, counts)
        self.haadf_calls = []

    def acquire_haadf(self, dwell, shape, offset):
        self.haadf_calls.append((dwell, tuple(shape), tuple(offset)))
        return np.zeros(shape), 1e-9, 1e-9, "m"


def test_the_autoscript_map_returns_the_same_seven_tuple_the_tia_path_does():
    scope = _Scope("autoscript")
    result = scope.acquire_eds_map(
        (3, 3),
        eds_dwell=2e-5,
        haadf_dwell=3e-5,
        haadf_shape=(64, 64),
        dispersion_number=4,
        spotnumber=5,
    )
    cube, dispersion, haadf, cal_x, unit, beam_positions, region_px = result
    assert cube.shape == (3, 3, 8)
    assert region_px is None
    assert dispersion == pytest.approx(10.0)
    assert haadf.shape == (64, 64)
    assert cal_x == pytest.approx(1e-9)
    assert unit == "m"
    assert beam_positions.shape == (3, 3, 2)


def test_the_companion_haadf_is_still_taken_through_tia():
    scope = _Scope("autoscript")
    scope.acquire_eds_map((3, 3), haadf_dwell=3e-5, haadf_shape=(64, 64))
    assert scope.haadf_calls == [(3e-5, (64, 64), (0, 0))]


def test_the_autoscript_cube_is_rotated_into_the_tia_frame():
    """Measured 2026-09-03 on TiO2 particles: the AutoScript raster sits a
    quarter turn off TIA's Data.Array frame (r=+0.95 after rot90(cube, -1),
    below 0.2 in every other orientation), so the cube the client receives
    must be that rotation of what AutoScript returned."""
    scope = _Scope("autoscript")
    marked = np.zeros((3, 3, 8), dtype=np.uint32)
    marked[0, 2, :] = 7
    scope._autoscript_eds.cube = marked
    cube = scope.acquire_eds_map((3, 3))[0]
    assert np.array_equal(cube, np.rot90(marked, -1, axes=(0, 1)))
    assert cube[2, 2, 0] == 7 and cube[0, 2, 0] == 0


def test_the_map_beam_positions_run_high_y_first_so_row_zero_is_the_top():
    """The AutoScript stream's row 0 is the top too, so the two register."""
    scope = _Scope("autoscript")
    _, _, _, _, _, beam_positions, _ = scope.acquire_eds_map((3, 3))
    assert beam_positions[0, 0] == pytest.approx((-1.0, 1.0))
    assert beam_positions[-1, -1] == pytest.approx((1.0, -1.0))
    assert beam_positions[0, 0][1] > beam_positions[-1, 0][1]


def test_the_map_hands_autoscript_the_tia_dispersion_list_and_a_workdir():
    scope = _Scope("autoscript")
    scope.acquire_eds_map((3, 3), eds_dwell=2e-5, dispersion_number=4)
    (call,) = scope._autoscript_eds.map_calls
    rows, cols, eds_dwell, dispersion_number, names, workdir, region, drift, frames = (
        call
    )
    assert (rows, cols) == (3, 3)
    assert eds_dwell == pytest.approx(2e-5)
    assert dispersion_number == 4
    assert names == TIA_NAMES
    assert workdir == scope._eds_workdir
    assert (region, drift, frames) == (None, None, 1)


def test_the_map_brackets_the_spot_size_and_unblanks_for_the_acquisition():
    scope = _Scope("autoscript")
    scope.acquire_eds_map((3, 3), spotnumber=7)
    assert scope._autoscript_eds.spot_during == [7]
    assert scope._autoscript_eds.blanked_during == [False]
    assert scope._ill.SpotsizeIndex == 3
    assert scope._ill.BeamBlanked is True


def test_the_point_route_returns_counts_and_dispersion_like_the_tia_path():
    scope = _Scope("autoscript")
    counts, dispersion = scope.acquire_point_edx(
        (0.1, -0.2), eds_dwell=0.5, dispersion_number=3, spotnumber=5
    )
    assert counts.ndim == 1
    assert counts.shape == (8,)
    assert dispersion == pytest.approx(10.0)
    assert scope._autoscript_eds.point_calls == [(0.5, 3, TIA_NAMES)]


def test_the_point_route_parks_the_beam_with_tia_before_acquiring():
    scope = _Scope("autoscript")
    scope.acquire_point_edx((0.1, -0.2))
    assert scope._scan.BeamPosition == (0.1, -0.2)


def test_a_point_target_outside_the_scan_range_is_refused_not_acquired(capsys):
    """A spectrum taken somewhere else and labelled with this position is corrupt."""
    scope = _Scope("autoscript")
    with pytest.raises(ValueError, match="outside the total"):
        scope.acquire_point_edx((5.0, 0.0))
    assert scope._scan.BeamPosition is None
    assert "outside scan range" in capsys.readouterr().out
    assert scope._autoscript_eds.point_calls == []


def test_the_point_route_brackets_the_spot_size_and_unblanks():
    scope = _Scope("autoscript")
    scope.acquire_point_edx((0.0, 0.0), spotnumber=9)
    assert scope._autoscript_eds.spot_during == [9]
    assert scope._autoscript_eds.blanked_during == [False]
    assert scope._ill.SpotsizeIndex == 3
    assert scope._ill.BeamBlanked is True


def test_the_tia_backend_never_reaches_autoscript():
    scope = _Scope("tia")
    with pytest.raises(RuntimeError, match="the TIA EDS path ran"):
        scope.acquire_point_edx((0.0, 0.0))
    assert scope._autoscript_eds.point_calls == []


def test_the_tia_backend_still_takes_the_tia_map():
    scope = _Scope("tia")
    with pytest.raises(RuntimeError, match="the TIA EDS path ran"):
        scope.acquire_eds_map((3, 3))
    assert scope._autoscript_eds.map_calls == []


# --- the AutoScript client wrapper ---------------------------------------


def test_a_non_square_map_is_refused_before_anything_is_acquired(tmp_path):
    """``size`` is a square raster and a Region only carves a rectangle out of it."""
    eds = AutoScriptEds()
    with pytest.raises(NotImplementedError) as excinfo:
        eds.acquire_map(50, 40, 1e-5, 0, TIA_NAMES, tmp_path)
    message = str(excinfo.value)
    assert "50x40" in message
    assert "square" in message
    assert eds._client is None


def test_the_autoscript_client_defaults_to_the_local_autoscript_port():
    assert AutoScriptEds().host == "localhost"
    assert spectra_server.AUTOSCRIPT_HOST == "localhost"


def test_the_exposure_type_is_live_time():
    """Dead time excluded, so two exposures are comparable."""
    assert spectra_server.AUTOSCRIPT_EDS_LIVE_TIME == "LiveTime"


# --- backend selection ----------------------------------------------------


def test_the_backend_names_are_the_two_the_cli_offers():
    assert spectra_server.EDS_BACKENDS == ("tia", "autoscript")


def test_the_server_defaults_to_the_tia_backend():
    default = inspect.signature(spectra_server.main).parameters["eds_backend"].default
    assert default == "tia"


def test_the_constructor_takes_the_backend_and_defaults_to_tia():
    parameter = inspect.signature(TIAControl.__init__).parameters["eds_backend"]
    assert parameter.default == "tia"


def test_the_cli_exposes_the_backend_as_eds_backend():
    source = Path(spectra_server.__file__).read_text(encoding="utf-8")
    assert '"--eds-backend"' in source
    assert "choices=EDS_BACKENDS" in source
    assert "main(args.port, args.eds_backend)" in source


def test_the_server_prints_which_backend_is_active():
    source = inspect.getsource(spectra_server.main)
    assert "EDS backend" in source


def test_the_server_module_imports_nothing_from_nimbus_but_the_run_lock():
    """It is copied standalone onto the microscope PC and run there."""
    source = Path(spectra_server.__file__).read_text(encoding="utf-8")
    imports = [
        line.strip()
        for line in source.splitlines()
        if line.startswith(("import ", "from ")) or line.strip().startswith("from ..")
    ]
    assert [line for line in imports if "nimbus" in line] == []
    assert "from ..runlock import RunLock" in source


class _FakeRectangle:
    def __init__(self, left, top, width, height):
        self.left, self.top = left, top
        self.width, self.height = width, height

    def as_tuple(self):
        return (self.left, self.top, self.width, self.height)


class _FakeRegion:
    def __init__(self, coordinate_system, rectangle):
        self.coordinate_system = coordinate_system
        self.rectangle = rectangle


class _FakeCoordinateSystem:
    RELATIVE = "relative"


class _FakeSpectrumImageSettings:
    def __init__(self):
        self.region = None


class _FakeInternalSettings:
    def __init__(self):
        self.number_of_frames = None
        self.drift_compensation = None


class _FakeDriftCompensation:
    def __init__(self):
        self.measurement_area = None


class _FakeStructures:
    """Stands in for ``autoscript_tem_microscope_client.structures``."""

    EdsSpectrumImageSettings = _FakeSpectrumImageSettings
    EdsSpectrumImageSettingsInternal = _FakeInternalSettings
    DriftCompensation = _FakeDriftCompensation
    Region = _FakeRegion
    Rectangle = _FakeRectangle


class _FakeEnumerations:
    RegionCoordinateSystem = _FakeCoordinateSystem


class _FakeAcquired:
    def __init__(self, calls):
        self._calls = calls

    def save(self, path):
        self._calls.append(("save", str(path)))


class _FakeVendorEds:
    def __init__(self, calls, internal=True):
        self._calls = calls
        if internal:
            self.acquire_spectrum_image_internal = self._internal

    def acquire_spectrum_image(self, settings):
        self._calls.append(("public", settings))
        return _FakeAcquired(self._calls)

    def _internal(self, settings, internal):
        self._calls.append(("internal", settings, internal))
        return _FakeAcquired(self._calls)


class _FakeDetector:
    name = "DualX"
    dispersions = DETECTOR_DISPERSIONS
    shaping_times = DETECTOR_SHAPING_TIMES


class _FakeVendorClient:
    """The three corners of ``TemMicroscopeClient`` a spectrum image touches."""

    eds_detectors = ["DualX"]
    scanning_detectors = ["HAADF"]

    def __init__(self, calls, internal=True):
        self.analysis = types.SimpleNamespace(
            eds=_FakeVendorEds(calls, internal)
        )
        self.detectors = self

    def get_eds_detector(self, name):
        return _FakeDetector()


def _vendor_eds(monkeypatch, cube, internal=True):
    """An ``AutoScriptEds`` wired to fakes, and the log of what it called."""
    calls: list = []
    client = _FakeVendorClient(calls, internal)
    monkeypatch.setattr(AutoScriptEds, "_connect", lambda self: client)
    monkeypatch.setattr(
        AutoScriptEds,
        "_vendor_modules",
        lambda self: (_FakeStructures, _FakeEnumerations),
    )
    monkeypatch.setattr(
        spectra_server,
        "read_spectrum_image_emd",
        lambda path, rows, cols: (cube, 10.0, -479.85),
    )
    return AutoScriptEds(), calls


@pytest.mark.parametrize(
    "box",
    [
        (0.0, 0.0, 1.0, 1.0),
        (0.1, 0.25, 0.3, 0.5),
        (0.5, 0.0, 0.5, 0.25),
        (0.0, 0.75, 0.125, 0.25),
    ],
)
def test_a_box_round_trips_through_the_cube_rotation_both_ways(box):
    """A box that came back different from the trip would have been mapped
    somewhere else on the specimen, and the acquisition would not say so."""
    there = spectra_server.tia_box_to_autoscript(box)
    assert spectra_server.autoscript_box_to_tia(there) == pytest.approx(box)
    left, top, width, height = box
    assert there == pytest.approx((top, 1.0 - left - width, height, width))


def test_the_box_transform_is_the_rotation_the_cube_gets():
    """Pinned against numpy, not against the algebra: a box marked on a
    TIA-frame array and the same array rotated into AutoScript's raster frame
    must land where ``tia_box_to_autoscript`` says it does."""
    size = 40
    box = (0.1, 0.25, 0.3, 0.5)
    left, top, width, height = box
    marked = np.zeros((size, size), dtype=int)
    marked[
        round(top * size):round((top + height) * size),
        round(left * size):round((left + width) * size),
    ] = 1
    autoscript = np.rot90(marked, 1)
    rows = np.flatnonzero(autoscript.any(axis=1))
    cols = np.flatnonzero(autoscript.any(axis=0))
    a_left, a_top, a_width, a_height = spectra_server.tia_box_to_autoscript(box)
    assert (round(a_left * size), round(a_top * size)) == (
        int(cols[0]),
        int(rows[0]),
    )
    assert (round(a_width * size), round(a_height * size)) == (
        int(cols[-1] - cols[0] + 1),
        int(rows[-1] - rows[0] + 1),
    )


@pytest.mark.parametrize(
    "box", [(-0.1, 0.0, 0.5, 0.5), (0.0, 0.0, 0.0, 0.5), (0.8, 0.0, 0.5, 0.5)]
)
def test_a_box_outside_the_frame_is_refused_not_clamped(box):
    with pytest.raises(ValueError):
        spectra_server.check_region_rel("region_rel", box)


def test_one_frame_and_no_drift_box_take_the_public_call(monkeypatch, tmp_path):
    cube = np.zeros((3, 3, 8), dtype=np.uint32)
    eds, calls = _vendor_eds(monkeypatch, cube)
    eds.acquire_map(3, 3, 1e-5, 0, TIA_NAMES, tmp_path)
    assert [call[0] for call in calls] == ["public", "save"]


@pytest.mark.parametrize(
    ("frames", "drift"),
    [(3, None), (1, (0.0, 0.0, 0.2, 0.2)), (4, (0.0, 0.0, 0.2, 0.2))],
)
def test_frames_or_a_drift_box_take_the_internal_call(
    monkeypatch, tmp_path, frames, drift
):
    cube = np.zeros((3, 3, 8), dtype=np.uint32)
    eds, calls = _vendor_eds(monkeypatch, cube)
    eds.acquire_map(
        3, 3, 1e-5, 0, TIA_NAMES, tmp_path,
        drift_region_rel=drift, frames=frames,
    )
    assert calls[0][0] == "internal"
    internal = calls[0][2]
    assert internal.number_of_frames == frames
    if drift is None:
        assert internal.drift_compensation is None
    else:
        area = internal.drift_compensation.measurement_area
        assert area.coordinate_system == _FakeCoordinateSystem.RELATIVE
        assert area.rectangle.as_tuple() == pytest.approx(
            spectra_server.tia_box_to_autoscript(drift)
        )


def test_the_map_region_reaches_the_settings_as_a_relative_rectangle(
    monkeypatch, tmp_path
):
    """And ``size`` stays the full field, so the box crops rather than resizes
    — a boxed map keeps the full field's pixel pitch."""
    box = (0.25, 0.25, 0.5, 0.5)
    cube = np.zeros((16, 16, 8), dtype=np.uint32)
    eds, calls = _vendor_eds(monkeypatch, cube)
    eds.acquire_map(32, 32, 1e-5, 0, TIA_NAMES, tmp_path, region_rel=box)
    settings = calls[0][1]
    assert settings.size == 32
    assert settings.region.coordinate_system == _FakeCoordinateSystem.RELATIVE
    assert settings.region.rectangle.as_tuple() == pytest.approx(
        spectra_server.tia_box_to_autoscript(box)
    )


def test_the_emd_is_read_with_the_autoscript_frame_grid(monkeypatch, tmp_path):
    """The reader's own scan-grid check is what confirms the crop, so it has to
    be handed the shape AutoScript rastered, not the one TIA will see."""
    asked: list = []
    cube = np.zeros((20, 12, 8), dtype=np.uint32)
    eds, _calls = _vendor_eds(monkeypatch, cube)

    def _read(path, rows, cols):
        asked.append((rows, cols))
        return cube, 10.0, 0.0

    monkeypatch.setattr(spectra_server, "read_spectrum_image_emd", _read)
    eds.acquire_map(
        40, 40, 1e-5, 0, TIA_NAMES, tmp_path, region_rel=(0.1, 0.25, 0.3, 0.5)
    )
    assert asked == [(12, 20)]


@pytest.mark.parametrize("frames", [0, 65, 100])
def test_a_frame_count_outside_the_range_is_refused(tmp_path, frames):
    eds = AutoScriptEds()
    with pytest.raises(ValueError, match="frames must be between 1 and 64"):
        eds.acquire_map(32, 32, 1e-5, 0, TIA_NAMES, tmp_path, frames=frames)
    assert eds._client is None


def test_a_build_without_the_internal_settings_names_the_missing_symbol(
    monkeypatch, tmp_path
):
    class _Bare:
        EdsSpectrumImageSettings = _FakeSpectrumImageSettings

    cube = np.zeros((3, 3, 8), dtype=np.uint32)
    eds, _calls = _vendor_eds(monkeypatch, cube)
    monkeypatch.setattr(
        AutoScriptEds, "_vendor_modules", lambda self: (_Bare, _FakeEnumerations)
    )
    with pytest.raises(RuntimeError) as excinfo:
        eds.acquire_map(3, 3, 1e-5, 0, TIA_NAMES, tmp_path, frames=2)
    message = str(excinfo.value)
    assert "EdsSpectrumImageSettingsInternal" in message
    assert "Velox drift compensation" in message


def test_a_build_without_the_internal_method_names_it_too(monkeypatch, tmp_path):
    cube = np.zeros((3, 3, 8), dtype=np.uint32)
    eds, _calls = _vendor_eds(monkeypatch, cube, internal=False)
    with pytest.raises(RuntimeError) as excinfo:
        eds.acquire_map(3, 3, 1e-5, 0, TIA_NAMES, tmp_path, frames=2)
    message = str(excinfo.value)
    assert "acquire_spectrum_image_internal" in message
    assert "Velox drift compensation" in message


def test_a_boxed_map_comes_back_cropped_with_its_own_beam_grid():
    """The cube covers the box and so do the positions it is registered to: a
    full-field grid beside a cropped cube would put every spectrum somewhere
    it was not taken."""
    scope = _Scope("autoscript")
    scope._autoscript_eds.cube = np.zeros((12, 20, 8), dtype=np.uint32)
    box = (0.1, 0.25, 0.3, 0.5)
    result = scope.acquire_eds_map((40, 40), region_rel=box)
    cube, _dispersion, _haadf, _cal, _unit, beam_positions, region_px = result
    assert cube.shape == (20, 12, 8)
    assert beam_positions.shape == (20, 12, 2)
    assert beam_positions[0, 0] == pytest.approx((-0.8, 0.5))
    assert beam_positions[-1, -1] == pytest.approx((-0.2, -0.5))
    assert region_px == (51, 128, 154, 256)


def test_a_full_field_map_reports_no_region():
    scope = _Scope("autoscript")
    assert scope.acquire_eds_map((3, 3))[6] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"region_rel": (0.0, 0.0, 0.5, 0.5)},
        {"drift_region_rel": (0.0, 0.0, 0.5, 0.5)},
        {"frames": 4},
    ],
)
def test_the_tia_backend_refuses_the_velox_model_by_name(kwargs):
    """Refused, not ignored: TIA would map the whole field once while the
    operator watched the box they had drawn."""
    scope = _Scope("tia")
    with pytest.raises(NotImplementedError) as excinfo:
        scope.acquire_eds_map((3, 3), **kwargs)
    assert "'tia'" in str(excinfo.value)
    assert scope.haadf_calls == []


def test_the_eds_map_route_forwards_the_velox_model():
    source = inspect.getsource(spectra_server._dispatch)
    for key in (
        'msg.get("region_rel")',
        'msg.get("drift_region_rel")',
        'msg.get("frames", 1)',
    ):
        assert key in source
