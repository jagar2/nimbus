"""Camera binning goes through `set_detectorsetting`, and is verified.

Two wrong guesses preceded this, both worth recording:

`set_binningindex` does not exist — `AttributeError` on the F200, 2026-09-07.
Nor does `set_binningsize`. **The conclusion drawn from that was also wrong:**
an AttributeError on a guessed name means the guess was wrong, not that the
capability is absent. The camera can bin perfectly well.

The real API is `set_detectorsetting(body: dict)`, which takes `BinningSize` as
`{Width, Height}` binning *factors* — and also accepts `BinningIndex` as an int,
an index into a list this code cannot see. Factors are used because a factor is
a physical quantity and an index is not.
"""

from __future__ import annotations

import pytest

from nimbus.servers.jeol.server import JEOLControl


class _Camera:
    """A camera that applies what it is told, like the real one."""

    def __init__(self, binning=(1, 1), applies=True):
        self._binning = list(binning)
        self._applies = applies
        self.payloads = []

    def get_detectorsetting(self):
        return {"BinningSize": {"Width": self._binning[0],
                                "Height": self._binning[1]}}

    def set_detectorsetting(self, body):
        self.payloads.append(body)
        if self._applies:
            size = body.get("BinningSize") or {}
            self._binning = [size.get("Width"), size.get("Height")]
        # The reply is deliberately useless, as this vendor's setters are.
        return {"BinningSize": {"Width": 99, "Height": 99}}


def control():
    return JEOLControl.__new__(JEOLControl)


def test_binning_is_set_through_the_settings_payload():
    cam = _Camera((1, 1))
    control()._set_binning_or_refuse(cam, "TVCAM_B", 2)
    assert cam.payloads == [{"BinningSize": {"Width": 2, "Height": 2}}]


def test_it_is_set_square():
    """nimbus takes one number. The API allows Width and Height to differ;
    nothing needs that yet, and inventing the interface early would be guessing
    at a shape."""
    cam = _Camera((1, 1))
    control()._set_binning_or_refuse(cam, "TVCAM_B", 4)
    size = cam.payloads[0]["BinningSize"]
    assert size["Width"] == size["Height"] == 4


def test_no_call_is_made_when_it_is_already_right():
    """The failure that started this: binning=1 was requested, the camera was
    already at 1, and the acquisition died over a setting that needed no
    change."""
    cam = _Camera((1, 1))
    control()._set_binning_or_refuse(cam, "TVCAM_B", 1)
    assert cam.payloads == []


def test_the_setters_reply_is_not_believed():
    """`set_exposuretime_value(200000.0)` returns {'ExposureTimeValue': 12},
    an INDEX under the key the getter uses for microseconds. So replies from
    this vendor's setters are ignored and the camera is asked again."""
    cam = _Camera((1, 1))                      # its reply claims 99x99
    control()._set_binning_or_refuse(cam, "TVCAM_B", 2)
    assert cam.get_detectorsetting()["BinningSize"]["Width"] == 2


def test_a_setting_that_does_not_take_is_refused():
    """Archiving a frame as binning 2 while the camera did 1 would be wrong in
    a way nothing downstream could detect."""
    cam = _Camera((1, 1), applies=False)
    with pytest.raises(RuntimeError, match="did not take"):
        control()._set_binning_or_refuse(cam, "TVCAM_B", 2)


def test_the_refusal_names_both_values():
    cam = _Camera((1, 1), applies=False)
    with pytest.raises(RuntimeError) as excinfo:
        control()._set_binning_or_refuse(cam, "TVCAM_B", 4)
    message = str(excinfo.value)
    assert "4" in message and "1x1" in message


def test_a_camera_that_cannot_report_binning_is_refused_not_assumed():
    """Unknown is not permission: without a read-back there is no way to
    confirm the setting took."""
    class _Mute(_Camera):
        def get_detectorsetting(self):
            raise RuntimeError("no settings from this camera")

    with pytest.raises(RuntimeError, match="no way to confirm"):
        control()._set_binning_or_refuse(_Mute(), "TVCAM_B", 2)


def test_a_failing_setter_is_reported_with_its_error():
    class _Broken(_Camera):
        def set_detectorsetting(self, body):
            raise RuntimeError("camera busy")

    with pytest.raises(RuntimeError, match="camera busy"):
        control()._set_binning_or_refuse(_Broken(), "TVCAM_B", 2)
