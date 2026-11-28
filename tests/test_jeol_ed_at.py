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

    def _frame(det, name, exposure_s, image_size=None, binning=None, calls=None):
        log.append("camera")
        if calls is not None:
            calls.append(["camera.snapshot", 0.0])
        if camera_fails:
            raise RuntimeError("camera timed out")
        return np.zeros((4, 4), np.uint16), {}, exposure_s * 1e6, {}

    control._mdp_session = _session
    control._beam_unblanked = _unblanked
    control._reassert_unblanked = lambda when: None
    control._ed_camera = lambda name=None: (object(), "TVCAM_B")
    control._read_camera_frame = _frame
    control.waits = []

    def _wait(det, n, dwell, settle_s=None, calls=None):
        log.append("wait")
        control.waits.append(settle_s)
        return {"ExposureTimeValue": control.dwell_readback(dwell)}, 0.0

    control.dwell_readback = lambda dwell: dwell
    control._wait_for_mdp_scan = _wait
    control._decode_mdp_samples = lambda raw, n, det: np.frombuffer(raw, "<i2").astype(float)
    control._require_ok = lambda reply, what: reply
    control._diffraction_reply = lambda name, image, s, us, out, calls=None: {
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


# --- one MDP session across the points of a scan (2026-11-22) ------------------------


def test_a_held_session_is_opened_once_for_many_points():
    control = _control()
    control.mdp_hold_begin(lease_s=30)
    for x in (0.1, 0.2, 0.3):
        reply = control.acquire_ed_at(x, 0.0, 0.05, samples=2)
        assert reply["beam"]["held_session"] is True
    assert control.log.count("mdp_on") == 1 and "mdp_off" not in control.log
    assert control.log.count("camera") == 3 and control.log.count("livestop") == 3
    assert control.mdp_hold_end()["points"] == 3
    assert control.log[-1] == "mdp_off"


def test_each_point_still_loads_its_own_lut_and_stops_its_scan():
    control = _control()
    control.mdp_hold_begin()
    control.acquire_ed_at(0.25, -0.5, 0.05, samples=4)
    assert control.ext.table == [[0.25, -0.5]] * 4
    log = control.log
    assert log.index("selectdata") < log.index("camera") < log.index("livestop")


def test_a_reply_says_how_long_each_phase_took():
    control = _control()
    one_off = control.acquire_ed_at(0.0, 0.0, 0.05)["beam"]
    assert one_off["held_session"] is False
    assert {"session_open_s", "lut_s", "scan_s", "camera_s", "livestop_s",
            "session_close_s"} <= set(one_off["timings_s"])
    control.mdp_hold_begin()
    held = control.acquire_ed_at(0.0, 0.0, 0.05)["beam"]
    assert "session_open_s" not in held["timings_s"] and "camera_s" in held["timings_s"]


def test_a_reply_times_every_call_of_the_point_in_order():
    """Per-call timing (2026-11-27): each PyJEM call on its own, a repeated call
    kept twice, and the server's whole time for the point."""
    control = _control()
    control.mdp_hold_begin()
    beam = control.acquire_ed_at(0.0, 0.0, 0.05)["beam"]
    names = [n for n, _ in beam["calls_s"]]
    for name in ("camera.open_handle", "blanker.read", "mdp.set_lut", "mdp.livestart",
                 "mdp.get_selectdata", "camera.snapshot", "mdp.livestop", "mdp.decode"):
        assert name in names, name
    assert names.count("mdp.get_lut_position") == 2
    assert names.index("mdp.set_lut") < names.index("mdp.livestart") \
        < names.index("mdp.get_selectdata") < names.index("camera.snapshot") \
        < names.index("mdp.livestop")
    assert all(t >= 0 for _, t in beam["calls_s"])
    assert beam["handler_s"] >= sum(t for _, t in beam["calls_s"]) - 1e-6


def test_a_failing_call_is_still_timed():
    calls = []
    from nimbus.servers.jeol.server import _timed
    with pytest.raises(RuntimeError):
        with _timed(calls, "camera.snapshot"):
            raise RuntimeError("camera timed out")
    assert calls and calls[0][0] == "camera.snapshot"


def test_an_expired_lease_releases_the_mdp():
    import time

    control = _control()
    control.mdp_hold_begin(lease_s=5)
    assert control.expire_mdp_hold(now=time.monotonic()) is None        # still leased
    assert control.expire_mdp_hold(now=time.monotonic() + 6)["reason"] == "lease expired"
    assert control.log[-1] == "mdp_off" and control._mdp_hold is None


def test_every_point_renews_the_lease():
    import time

    control = _control()
    control.mdp_hold_begin(lease_s=5)
    first = control._mdp_hold["deadline"]
    time.sleep(0.01)
    control.acquire_ed_at(0.0, 0.0, 0.05)
    assert control._mdp_hold["deadline"] > first


def test_a_failed_exposure_inside_a_hold_stops_the_scan_but_keeps_the_hold():
    control = _control(camera_fails=True)
    control.mdp_hold_begin()
    with pytest.raises(RuntimeError, match="camera timed out"):
        control.acquire_ed_at(0.0, 0.0, 0.05)
    assert control.log[-1] == "livestop" and control._mdp_hold is not None
    control.mdp_hold_end()
    assert control.log[-1] == "mdp_off"


def test_any_other_instruction_ends_the_hold_before_it_runs():
    control = _control()
    control.mdp_hold_begin()
    control.acquire_haadf = lambda *a, **k: control.log.append("tem_raster") or None
    _dispatch(control, {"type": "acquire_haadf", "dwell_us": 1.0, "shape": (8, 8)})
    assert control.log.index("mdp_off") < control.log.index("tem_raster")
    assert control._mdp_hold is None


def test_reads_and_the_held_pattern_keep_the_hold():
    control = _control()
    control.mdp_hold_begin()
    _dispatch(control, {"type": "ping"})
    _dispatch(control, {"type": "acquire_ed_at", "x": 0.1, "y": 0.1, "exposure_s": 0.05})
    assert control._mdp_hold is not None and "mdp_off" not in control.log


def test_the_hold_routes_are_dispatched():
    control = _control()
    reply = _dispatch(control, {"type": "mdp_hold_begin", "lease_s": 12})
    assert reply["reply_data"]["lease_s"] == 12
    assert _dispatch(control, {"type": "mdp_hold_end"})["reply_data"]["released"] is True
    assert _dispatch(control, {"type": "mdp_hold_end"})["reply_data"] == {"held": False}


def test_a_hold_that_cannot_open_leaves_nothing_held():
    control = _control()

    @contextlib.contextmanager
    def broken(channel=1, detector_name=None):
        raise RuntimeError("no detector on the MDP channel")
        yield

    control._mdp_session = broken
    with pytest.raises(RuntimeError, match="no detector"):
        control.mdp_hold_begin()
    assert getattr(control, "_mdp_hold", None) is None


# --- the held point's options (2026-11-26: ~2.2 s per held point) -------------------


def test_without_options_a_held_point_keeps_the_default_settle_and_sets_everything():
    control = _control()
    control.mdp_hold_begin()
    for x in (0.1, 0.2):
        control.acquire_ed_at(x, 0.0, 0.05)
    assert control.waits == [None, None]                 # the server's 0.5 s
    assert control.log.count("dwell") == 2 and control.log.count("scanmode(4)") == 2


def test_the_point_settle_reaches_the_scan_wait_of_held_points_only():
    control = _control()
    control.acquire_ed_at(0.0, 0.0, 0.05)                # one-off: untouched
    control.mdp_hold_begin(point_settle_s=0.1)
    beam = control.acquire_ed_at(0.1, 0.0, 0.05)["beam"]
    assert control.waits == [None, 0.1] and beam["point_settle_s"] == 0.1


def test_setup_once_sets_dwell_and_scan_mode_on_the_first_point_only():
    control = _control()
    control.mdp_hold_begin(setup_once=True)
    setups = [control.acquire_ed_at(x, 0.0, 0.05)["beam"]["point_setup"] for x in (0.1, 0.2, 0.3)]
    assert setups == ["set", "reused", "reused"]
    assert control.log.count("dwell") == 1 and control.log.count("scanmode(4)") == 1
    assert control.log.count("lut(8)") == 3             # every point loads its own LUT


def test_a_dwell_that_reads_back_wrong_puts_the_per_point_setters_back():
    control = _control()
    control.mdp_hold_begin(setup_once=True)
    control.acquire_ed_at(0.1, 0.0, 0.05)
    control.dwell_readback = lambda dwell: dwell * 2     # changed, or another unit
    control.acquire_ed_at(0.2, 0.0, 0.05)                # reused, then found wrong
    setups = [control.acquire_ed_at(x, 0.0, 0.05)["beam"]["point_setup"] for x in (0.3, 0.4)]
    assert setups == ["set", "set"]
    assert control.log.count("dwell") == 3


def test_a_new_dwell_inside_a_hold_is_set():
    control = _control()
    control.mdp_hold_begin(setup_once=True)
    control.acquire_ed_at(0.1, 0.0, 0.05, dwell_us=30.0)
    assert control.acquire_ed_at(0.2, 0.0, 0.05, dwell_us=60.0)["beam"]["point_setup"] == "set"


def test_the_hold_reply_echoes_what_was_applied():
    control = _control()
    reply = control.mdp_hold_begin(point_settle_s=0.05, setup_once=True)
    assert reply["point_settle_s"] == 0.05 and reply["setup_once"] is True
    control.mdp_hold_end()
    assert control.mdp_hold_begin()["point_settle_s"] == JEOLControl._MDP_SCAN_SETTLE_S


@pytest.mark.parametrize("settle", [-0.1, 5.0])
def test_a_settle_outside_the_range_is_refused_before_the_mdp(settle):
    control = _control()
    with pytest.raises(ValueError, match="point_settle_s"):
        control.mdp_hold_begin(point_settle_s=settle)
    assert "mdp_on" not in control.log and control._mdp_hold is None


def test_the_hold_options_are_dispatched():
    control = _control()
    reply = _dispatch(control, {"type": "mdp_hold_begin", "lease_s": 12,
                                "point_settle_s": 0.1, "setup_once": True})
    assert reply["reply_data"]["point_settle_s"] == 0.1
    assert reply["reply_data"]["setup_once"] is True


def test_the_settle_shortens_only_the_fixed_part_of_the_wait(monkeypatch):
    import time

    control = JEOLControl.__new__(JEOLControl)
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)

    class _D:
        def get_detectorsetting(self):
            return {"ScanFrameTime": {"FrameTime50Hz": 0.0}}

    control._wait_for_mdp_scan(_D(), 8, 30.0)
    control._wait_for_mdp_scan(_D(), 8, 30.0, settle_s=0.1)
    control._wait_for_mdp_scan(_D(), 262144, 30.0, settle_s=0.1)   # a full survey's pass
    assert slept[0] == pytest.approx(8 * 30e-6 * 1.25 + 0.5)
    assert slept[1] == pytest.approx(8 * 30e-6 * 1.25 + 0.1)
    assert slept[2] == pytest.approx(262144 * 30e-6 * 1.25 + 0.1)
