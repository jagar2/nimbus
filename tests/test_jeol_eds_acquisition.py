"""The EDS acquisition sequence.

Rewritten 2026-08-19 after the original was found never to have worked: it
passed a status dict to ``get_acquisition_result``, which the API documents as
taking a UUID string, and **never started an acquisition** — nothing in
``PyJEM.eds.acquisition`` starts one. The start call is in
``PyJEM.femtus.acquisition``, which the eds docs mention only as "the
AcquisitionREST Start API".

These pin the sequence, because the failure mode is silence: a spectrum that is
metadata, or comes from the wrong place, archives exactly like a real one.
"""

from __future__ import annotations

import contextlib

import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402


class _FakeEDS:
    """PyJEM.eds.acquisition."""

    def __init__(self, results=None):
        self.calls: list[str] = []
        self.settings: dict | None = None
        self.result_id: str | None = None
        self._results = results if results is not None else {
            "Results": [
                {"Id": "clump-1", "DataType": "EDS_Line_WholeSpectrum"},
                {"Id": "clump-2", "DataType": "EDS_CountLine"},
            ],
            "Version": "2.0.0",
        }

    class _Acq:
        def __init__(self, outer):
            self._outer = outer

        def set_acquisition_settings(self, param):
            self._outer.calls.append("settings")
            self._outer.settings = param
            return param

        def get_acquisition_result(self, id):
            self._outer.calls.append("result")
            self._outer.result_id = id
            return self._outer._results

    @property
    def acquisition(self):
        return self._Acq(self)


class _FakeFemtus:
    """PyJEM.femtus — start/stop/status plus the clump accessor."""

    def __init__(self, running=(False,), counts=(1, 2, 3, 4), start_reply=None,
                 always_running=False):
        self.calls: list[str] = []
        self.started: dict | None = None
        self.stopped = False
        self._running = list(running)
        self._always_running = always_running
        self._counts = counts
        self.requested_clump: str | None = None
        #: Set by a test to capture instrument state at the moment of start.
        self.observer = None
        self.observed_at_start = None
        # Per instance, never patched onto the class: _Acq is shared, so a
        # class-level patch leaks into every later test in the file.
        self.start_reply = start_reply if start_reply is not None else {
            "AcquisitionID": "acq-uuid", "WorksheetID": "ws", "Version": "1.0.0"
        }

    class _Acq:
        def __init__(self, outer):
            self._outer = outer

        def start(self, param):
            self._outer.calls.append("start")
            self._outer.started = param
            if self._outer.observer is not None:
                self._outer.observed_at_start = self._outer.observer()
            return self._outer.start_reply

        def stop(self):
            self._outer.calls.append("stop")
            self._outer.stopped = True
            return {"Result": "OK"}

        def get_status(self):
            if self._outer._always_running:
                running = True
            else:
                running = self._outer._running.pop(0) if self._outer._running else False
            return {"Status": {"AcquisitionRunning": running, "AcquisitionID": "acq-uuid"}}

        def get_settings(self):
            return {"Settings": [{"Region": {"Left": 863, "Top": 676}}]}

    @property
    def acquisition(self):
        return self._Acq(self)

    def get_clump_num_array(self, clump_id):
        self.calls.append("clump")
        self.requested_clump = clump_id
        return self._counts


class _FakeDetector:
    """The scan detector, recording when the live survey ran."""

    def __init__(self):
        self.calls: list[str] = []
        self.live = False
        self.live_while_started = None

    def set_imaging_area(self, Width, Height):
        self.calls.append("imaging_area")
        return {"status": "OK"}

    def set_scanmode(self, mode):
        self.calls.append(f"scanmode({mode})")
        return {"status": "OK"}

    def livestart(self):
        self.calls.append("livestart")
        self.live = True

    def livestop(self):
        self.calls.append("livestop")
        self.live = False


def _control(eds, femtus, pixel_size=1e-9, shape=(512, 512), detector=None):
    control = JEOLControl.__new__(JEOLControl)
    control.model = "f200"
    control.offline = False
    control._current_scan_shape = lambda: shape
    control._pixel_size_m = lambda s: pixel_size
    control._EDS_POLL_INTERVAL_S = 0.0
    control._EDS_POLL_GRACE_S = 1.0
    control._SURVEY_SETTLE_S = 0.0

    control.detector = detector or _FakeDetector()
    control._haadf = lambda: (control.detector, "HAADF")

    # The blanker has its own tests; here it only has to be a context manager,
    # and the assertion is that the EDS path enters it at all.
    control.unblanked = False

    @contextlib.contextmanager
    def _unblanked():
        control.unblanked = True
        try:
            yield
        finally:
            control.unblanked = False

    control._beam_unblanked = _unblanked
    return control


def _acquire(control, eds, femtus, beam_m=(0.0, 0.0), dwell=5.0, monkeypatch=None):
    """Call the real method with PyJEM replaced at import time."""
    import sys
    import types

    module = types.ModuleType("PyJEM")
    module.eds = eds
    module.femtus = femtus
    monkeypatch.setitem(sys.modules, "PyJEM", module)
    return control.acquire_eds(beam_m, dwell)


def test_the_acquisition_is_started_before_the_result_is_asked_for(monkeypatch):
    """The defect, as an order.

    The old code asked for a result without ever starting anything.
    """
    eds, femtus = _FakeEDS(), _FakeFemtus()
    counts, _dispersion, _offset = _acquire(
        _control(eds, femtus), eds, femtus, monkeypatch=monkeypatch
    )

    assert counts == (1, 2, 3, 4)
    assert femtus.calls.index("start") >= 0
    assert eds.calls == ["settings", "result"]
    assert femtus.started is not None, "no acquisition was started"


def test_the_result_is_fetched_by_the_acquisition_id(monkeypatch):
    """A UUID string, not the status dict the old code passed."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert eds.result_id == "acq-uuid"
    assert isinstance(eds.result_id, str)


def test_the_dwell_reaches_femtus_in_microseconds(monkeypatch):
    """--eds-dwell was dropped entirely by the old code, then sent in seconds.

    FEMTUS documents DwellTime in **microseconds**, so passing seconds asked
    for 5 microseconds when 5 seconds was meant - a spectrum of nothing that
    would still have archived as a measurement. A factor of a million is
    invisible in an archive and obvious in a test.
    """
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, dwell=12.5, monkeypatch=monkeypatch)

    assert femtus.started["Conditions"]["DwellTime"] == 12_500_000


def test_the_dwell_is_an_integer(monkeypatch):
    """The API types DwellTime as int; a float is a 400 waiting to happen."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, dwell=0.15, monkeypatch=monkeypatch)

    dwell = femtus.started["Conditions"]["DwellTime"]
    assert isinstance(dwell, int) and dwell == 150_000


def test_the_beam_position_becomes_a_point_region(monkeypatch):
    """Width and height of one, Shape "Point" — the live instrument's own shape."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, beam_m=(0.0, 0.0), monkeypatch=monkeypatch)

    region = femtus.started["Region"]
    assert region["Shape"] == "Point"
    assert region["Width"] == 1 and region["Height"] == 1
    assert (region["Top"], region["Left"]) == (256, 256)


def test_both_the_spectrometer_and_the_survey_detector_are_requested(monkeypatch):
    """"Image" is FEMTUS's survey, and it refuses a point without one.

    Scan/Start returned HTTP 400 with {'Except': 'Survey live image is not
    available.'} while only "EDS" was asked for — with and without a HAADF live
    raster on our side, so the survey it wants is its own. The detector list is
    copied from the instrument's own last-used configuration, captured live:
    ["EDS", "Image"] with a Point region.
    """
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert femtus.started["Detectors"] == ["EDS", "Image"]


def test_sweep_not_endless(monkeypatch):
    """The vendor's own stop() says an Endless acquisition never completes
    until stopped — which for an unattended run means never."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert femtus.started["Conditions"]["CollectionMode"]["Mode"] == "Sweep"


def test_spectrum_output_not_datacube(monkeypatch):
    """The live instrument was found set to DataCube, which for one point
    returns a cube."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert eds.settings["EDSOutput"] == "Spectrum"
    assert eds.settings["EnableCubeExport"] is False


def test_it_waits_for_the_acquisition_to_finish(monkeypatch):
    """Reading the result mid-acquisition would return a partial spectrum."""
    eds = _FakeEDS()
    femtus = _FakeFemtus(running=(True, True, False))
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert eds.calls == ["settings", "result"]


def test_an_acquisition_that_never_finishes_is_stopped_and_raised(monkeypatch):
    """Leaving it running would occupy the spectrometer and keep irradiating."""
    eds = _FakeEDS()
    femtus = _FakeFemtus(always_running=True)

    with pytest.raises(RuntimeError, match="still running"):
        _acquire(_control(eds, femtus), eds, femtus, dwell=0.0, monkeypatch=monkeypatch)

    assert femtus.stopped, "left the spectrometer running"


def test_a_start_without_an_acquisition_id_is_refused(monkeypatch):
    eds = _FakeEDS()
    femtus = _FakeFemtus(start_reply={"Version": "1.0.0"})

    with pytest.raises(RuntimeError, match="AcquisitionID"):
        _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)


def test_the_spectrum_entry_is_chosen_not_the_first_result(monkeypatch):
    """A result carries several DataTypes; CountLine is not the spectrum."""
    eds = _FakeEDS(results={
        "Results": [
            {"Id": "count-line", "DataType": "EDS_CountLine"},
            {"Id": "the-spectrum", "DataType": "EDS_Line_WholeSpectrum"},
        ]
    })
    femtus = _FakeFemtus()
    _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    assert femtus.requested_clump == "the-spectrum"


def test_a_result_with_no_spectrum_names_what_it_did_contain(monkeypatch):
    """Silence here would archive metadata as if it were a measurement."""
    eds = _FakeEDS(results={"Results": [{"Id": "x", "DataType": "EDS_CountLine"}]})
    femtus = _FakeFemtus()

    with pytest.raises(RuntimeError, match="EDS_CountLine"):
        _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)


def test_the_energy_axis_is_still_reported_absent(monkeypatch):
    """Clump metadata carries CalibrationCoefficients, but its unit is
    unconfirmed. Reading it as eV would fabricate the axis this omits."""
    eds, femtus = _FakeEDS(), _FakeFemtus()

    import sys
    import types

    module = types.ModuleType("PyJEM")
    module.eds, module.femtus = eds, femtus
    monkeypatch.setitem(sys.modules, "PyJEM", module)

    counts, dispersion, offset = _control(eds, femtus).acquire_eds((0.0, 0.0), 5.0)
    assert counts is not None
    assert dispersion is None and offset is None


# --- the live survey FEMTUS requires ------------------------------------


def test_no_raster_of_our_own_is_started(monkeypatch):
    """FEMTUS drives its own scan for the survey.

    Running a HAADF live view alongside is two things competing for the scan
    generator, and it demonstrably did not satisfy FEMTUS anyway.
    """
    eds, femtus = _FakeEDS(), _FakeFemtus()
    detector = _FakeDetector()
    _acquire(_control(eds, femtus, detector=detector), eds, femtus,
             monkeypatch=monkeypatch)

    assert "livestart" not in detector.calls


def test_the_beam_is_unblanked_for_the_acquisition(monkeypatch):
    """A blanked beam gives an empty spectrum that archives like a real one."""
    eds, femtus = _FakeEDS(), _FakeFemtus()
    control = _control(eds, femtus)
    femtus.observer = lambda: control.unblanked

    _acquire(control, eds, femtus, monkeypatch=monkeypatch)

    assert femtus.observed_at_start is True, "acquired through a blanked beam"
    assert control.unblanked is False, "left the beam unblanked"


def test_the_beam_is_reblanked_when_the_acquisition_fails(monkeypatch):
    """An exception must not leave the beam on the specimen unattended."""
    eds = _FakeEDS()
    femtus = _FakeFemtus(start_reply={"Version": "1.0.0"})   # no AcquisitionID
    control = _control(eds, femtus)

    with pytest.raises(RuntimeError, match="AcquisitionID"):
        _acquire(control, eds, femtus, monkeypatch=monkeypatch)

    assert control.unblanked is False, "left the beam unblanked after a failure"


def test_a_refused_start_reports_what_was_sent(monkeypatch):
    """FEMTUS answers a bad request with a 400 and a one-line Except that does
    not say what it objected to.

    Each round trip to find out costs a walk to the instrument, and three have
    been spent that way already. The payload belongs in the error.
    """
    class _Refusing(_FakeFemtus):
        class _Acq(_FakeFemtus._Acq):
            def start(self, param):
                raise ConnectionError(
                    "Http status= 400 content={'Except': 'Survey live image "
                    "is not available.'}"
                )

        @property
        def acquisition(self):
            return self._Acq(self)

    eds, femtus = _FakeEDS(), _Refusing()

    with pytest.raises(RuntimeError) as excinfo:
        _acquire(_control(eds, femtus), eds, femtus, monkeypatch=monkeypatch)

    text = str(excinfo.value)
    assert "Survey live image" in text, "lost the instrument's own reason"
    assert "'Detectors': ['EDS', 'Image']" in text, "did not report the payload"
    assert "Shape" in text, "did not report the region"
