"""``acquire_ed_at``: a pattern with the beam held at an MDP LUT position.

What matters is the order: the camera frame is read inside the MDP session,
after the point table has run and before ``livestop`` -- closing the session
hands the scan back to TEM Center.
"""

from __future__ import annotations

import contextlib

import numpy as np
import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl, _dispatch  # noqa: E402


class _Ext:
    def __init__(self, log, moves=False):
        self.log = log
        self.table = None
        self.moves = moves
        self.reads = 0

    def set_LUTscansetting(self, body):
        self.table = body["LUTScanSetting"]["LookUpTable"]
        self.log.append(f"lut({len(self.table)})")
        return {"status": "OK"}

    def get_LUTscansetting(self):
        self.reads += 1
        x, y = self.table[0]
        if self.moves and self.reads > 1:
            x += 0.1
        return {"LUTScanSetting": {"Position": [[x, y], [x, y]]}}


class _Det:
    def __init__(self, log):
        self.log = log

    def set_exposuretime_value(self, value):
        self.log.append("dwell")
        return {"status": "OK"}

    def set_scanmode(self, value):
        self.log.append(f"scanmode({value})")
        return {"status": "OK"}

    def livestart(self):
        self.log.append("livestart")

    def livestop(self):
        self.log.append("livestop")

    def get_selectdata(self, start, end):
        self.log.append("selectdata")
        return np.full(end - start + 1, 93, dtype="<i2").tobytes()


def _control(moves=False, camera_fails=False):
    control = JEOLControl.__new__(JEOLControl)
    control.model = "f200"
    control.offline = False
    log: list[str] = []
    control.log = log
    ext = _Ext(log, moves=moves)
    control._detectorext = lambda: ext
    control.ext = ext

    @contextlib.contextmanager
    def _session(channel=1, detector_name=None):
        log.append("mdp_on")
        try:
            yield _Det(log)
        finally:
            log.append("mdp_off")

    @contextlib.contextmanager
    def _unblanked():
        yield

    def _frame(det, name, exposure_s, image_size=None, binning=None):
        log.append("camera")
        if camera_fails:
            raise RuntimeError("camera timed out")
        return np.zeros((4, 4), np.uint16), {}, exposure_s * 1e6, {}

    control._mdp_session = _session
    control._beam_unblanked = _unblanked
    control._reassert_unblanked = lambda when: None
    control._ed_camera = lambda name=None: (object(), "TVCAM_B")
    control._read_camera_frame = _frame
    control._wait_for_mdp_scan = lambda det, n, dwell: log.append("wait")
    control._decode_mdp_samples = lambda raw, n, det: np.frombuffer(raw, "<i2").astype(float)
    control._require_ok = lambda reply, what: reply
    control._diffraction_reply = lambda name, image, s, us, out: {
        "image": image, "camera_name": name, "exposure_s": us / 1e6}
    return control


def test_the_frame_is_read_inside_the_session_after_the_table_and_before_livestop():
    control = _control()
    control.acquire_ed_at(0.25, -0.5, 0.1, samples=4)
    log = control.log
    assert log.index("mdp_on") < log.index("livestart") < log.index("wait")
    assert log.index("selectdata") < log.index("camera") < log.index("livestop")
    assert log.index("livestop") < log.index("mdp_off")


def test_the_table_is_the_one_point_repeated():
    control = _control()
    control.acquire_ed_at(0.25, -0.5, 0.1, samples=4)
    assert control.ext.table == [[0.25, -0.5]] * 4


def test_the_reply_says_where_the_beam_was_asked_and_what_the_controller_read():
    reply = _control().acquire_ed_at(0.25, -0.5, 0.1, samples=4)
    beam = reply["beam"]
    assert beam["requested"] == [0.25, -0.5]
    assert beam["signal"] == pytest.approx(93.0)
    assert beam["lut_position_before"] == beam["lut_position_after"] == [[0.25, -0.5]] * 2
    assert reply["camera_name"] == "TVCAM_B"


def test_a_position_that_changed_during_the_exposure_shows_in_the_reply():
    beam = _control(moves=True).acquire_ed_at(0.25, -0.5, 0.1)["beam"]
    assert beam["lut_position_before"] != beam["lut_position_after"]


def test_a_failed_exposure_still_stops_the_scan_and_releases_the_mdp():
    control = _control(camera_fails=True)
    with pytest.raises(RuntimeError, match="camera timed out"):
        control.acquire_ed_at(0.0, 0.0, 0.1)
    assert control.log[-2:] == ["livestop", "mdp_off"]


def test_a_position_outside_the_controller_range_is_refused_before_the_mdp():
    control = _control()
    with pytest.raises(ValueError, match="outside the controller's range"):
        control.acquire_ed_at(5.0, 0.0, 0.1)
    assert "mdp_on" not in control.log


def test_the_route_is_dispatched():
    class _Scope:
        def acquire_ed_at(self, *args, **kwargs):
            self.got = (args, kwargs)
            return {"beam": {}}

    scope = _Scope()
    reply = _dispatch(scope, {"type": "acquire_ed_at", "x": 0.1, "y": 0.2,
                              "exposure_s": 0.05, "samples": 3})
    assert reply["reply_message"] == "ok"
    assert scope.got[0] == (0.1, 0.2, 0.05) and scope.got[1]["samples"] == 3
