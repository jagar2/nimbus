"""Image first, then park — and server errors that reach the operator.

Two defects found on the F200 on 2026-08-19, on the first run of
``verify-targeting``. Together they meant ``run_point_eds`` had never worked on
JEOL and the failure said nothing useful.

1. ``acquire_haadf`` parked the beam **before** acquiring: ``set_scanmode(1)``
   (Spot), then ``snapshot_rawdata()`` asked for a frame a stationary beam
   cannot produce. The TFS server states the opposite contract in its own
   ``acquire_haadf`` — "the beam-park happens *after* acquisition ... not
   'acquire HAADF with beam parked'" — and two servers must mean the same thing
   by the same argument.

2. The client read only ``reply_data`` and discarded ``reply_message``, so the
   server's exception text was thrown away and the operator saw
   ``TypeError: cannot unpack non-iterable NoneType`` instead.
"""

from __future__ import annotations

import numpy as np
import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402


class _Detector:
    """Records the order of calls, and refuses to raster in Spot mode.

    The refusal is the instrument's real behaviour, and it is what makes the
    ordering testable rather than merely asserted: a fake that returns bytes
    whatever the mode would pass with the defect still present.
    """

    def __init__(self, shape=(64, 64), refuse=None):
        self.calls: list[str] = []
        self.mode = 0
        self.shape = shape
        self.spot: tuple[int, int] | None = None
        self._refuse = refuse or {}

    def _maybe_refuse(self, name):
        if name in self._refuse:
            return {"status": self._refuse[name]}
        return {"status": "OK"}

    def set_exposuretime_value(self, value):
        self.calls.append("exposure")
        return self._maybe_refuse("set_exposuretime_value")

    def set_imaging_area(self, Width, Height):
        self.calls.append("imaging_area")
        return self._maybe_refuse("set_imaging_area")

    def set_scanmode(self, mode):
        self.calls.append(f"scanmode({mode})")
        self.mode = mode
        return self._maybe_refuse("set_scanmode")

    def set_spotposition(self, X, Y):
        self.calls.append(f"spotposition({X},{Y})")
        self.spot = (X, Y)
        return self._maybe_refuse("set_spotposition")

    def snapshot_rawdata(self):
        self.calls.append("snapshot")
        if self.mode != 0:
            # What the instrument does: no raster, so no frame.
            return {"status": "no raster in Spot mode"}
        rows, cols = self.shape
        return np.zeros(rows * cols, dtype="<i2").tobytes()

    def get_detectorsetting(self):
        return {"ImagingArea": {"Width": self.shape[1], "Height": self.shape[0]}}


def _control(detector, pixel_size=1e-9):
    control = JEOLControl.__new__(JEOLControl)
    control.model = "f200"
    control.offline = False
    control._haadf = lambda: (detector, "HAADF")
    control._pixel_size_m = lambda shape: pixel_size
    control._beam_unblanked = _null_context
    return control


class _null_context:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_the_frame_is_acquired_before_the_beam_is_parked():
    """The defect, stated as an order.

    The fake refuses to raster in Spot mode exactly as the instrument does, so
    parking first fails here the same way it failed on the F200.
    """
    detector = _Detector()
    image, _size = _control(detector).acquire_haadf(
        dwell_us=7.0, shape=(64, 64), beam_m=(1e-8, 2e-8)
    )

    assert image.shape == (64, 64)
    snapshot = detector.calls.index("snapshot")
    parked = detector.calls.index("scanmode(1)")
    assert snapshot < parked, f"parked before acquiring: {detector.calls}"


def test_the_beam_ends_up_parked_where_it_was_asked():
    """Parking after the image must still actually happen.

    Acquiring and then forgetting to park would leave the following EDS to come
    from wherever the beam was, which is the failure the ordering fix could
    easily introduce.
    """
    detector = _Detector()
    _control(detector).acquire_haadf(
        dwell_us=7.0, shape=(64, 64), beam_m=(0.0, 0.0)
    )

    assert detector.mode == 1, "beam was left scanning"
    assert detector.spot == (32, 32), f"parked at {detector.spot}"


def test_an_unparked_request_never_leaves_scan_mode():
    detector = _Detector()
    _control(detector).acquire_haadf(dwell_us=7.0, shape=(64, 64))

    assert detector.mode == 0
    assert detector.spot is None
    assert not any("spotposition" in call for call in detector.calls)


def test_a_refused_park_is_raised_rather_than_ignored():
    """A silently unparked beam is the worst case there is.

    The spectrum that follows comes from wherever the beam happened to be, the
    archive records the position that was *requested*, and nothing anywhere
    says they differ.
    """
    detector = _Detector(refuse={"set_spotposition": "FAILED"})

    with pytest.raises(RuntimeError, match="set_spotposition"):
        _control(detector).acquire_haadf(
            dwell_us=7.0, shape=(64, 64), beam_m=(1e-8, 2e-8)
        )


def test_an_unparkable_request_is_refused_before_acquiring():
    """No pixel size means no conversion, so refuse in a second rather than
    after a full frame."""
    detector = _Detector()
    control = _control(detector, pixel_size=None)

    with pytest.raises(RuntimeError, match="pixel size"):
        control.acquire_haadf(dwell_us=7.0, shape=(64, 64), beam_m=(1e-8, 2e-8))

    assert "snapshot" not in detector.calls, "acquired before refusing"


# --- the error that reached the operator ---------------------------------


class _ErrorTransport:
    def __init__(self, message="error: RuntimeError: detector returned a status"):
        self.message = message

    def send(self, message):
        return {"reply_message": self.message, "reply_data": None}


def test_a_server_error_is_raised_with_its_message():
    """Not ``None``, and not a TypeError three layers away.

    The server catches every exception and answers with the text; reading only
    reply_data threw that away and left the operator with "cannot unpack
    non-iterable NoneType" from whichever line destructured it next.
    """
    from nimbus.microscopes.jeol import F200Microscope

    microscope = F200Microscope.__new__(F200Microscope)
    microscope._transport = _ErrorTransport()

    with pytest.raises(RuntimeError) as excinfo:
        microscope._call("acquire_haadf")

    text = str(excinfo.value)
    assert "acquire_haadf" in text, "must name the instruction that failed"
    assert "detector returned a status" in text, "must carry the server's reason"


def test_a_normal_reply_still_returns_its_data():
    from nimbus.microscopes.jeol import F200Microscope

    class _Ok:
        def send(self, message):
            return {"reply_message": "ok", "reply_data": [1, 2, 3]}

    microscope = F200Microscope.__new__(F200Microscope)
    microscope._transport = _Ok()
    assert microscope._call("anything") == [1, 2, 3]


def test_a_reply_with_no_message_is_not_treated_as_an_error():
    """InProcessTransport and older replies must keep working."""
    from nimbus.microscopes.jeol import F200Microscope

    class _Bare:
        def send(self, message):
            return {"reply_data": 7}

    microscope = F200Microscope.__new__(F200Microscope)
    microscope._transport = _Bare()
    assert microscope._call("anything") == 7
