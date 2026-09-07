"""The ED camera has no binning setter, and asking for one must say so.

Measured on the F200, 2026-09-07:

    AttributeError: 'Detector' object has no attribute 'set_binningindex'

`set_binningindex` is not in PyJEM's documented `detectorext` methods either.
It was written from a reasonable guess and had never executed — the brief had
listed it as untested since the ED work landed.

Binning is still READABLE, from `BinningSize` in the detector settings, so the
honest behaviour is to compare rather than to fail outright.
"""

from __future__ import annotations

import pytest

from nimbus.servers.jeol.server import JEOLControl


class _Detector:
    """A camera without a binning setter, which is what the F200 has."""

    def __init__(self, binning=(1, 1), with_setter=False):
        self._binning = binning
        self.set_calls = []
        if with_setter:
            self.set_binningindex = self.set_calls.append

    def get_detectorsetting(self):
        # The real shape: BinningSize is a dict, not a pair. Getting this wrong
        # is what made the first version of this fix report every camera as
        # unreadable.
        return {"BinningSize": {"Width": self._binning[0],
                                "Height": self._binning[1]}}


def control():
    return JEOLControl.__new__(JEOLControl)


def test_a_camera_with_a_setter_still_uses_it():
    """The path is not removed — another camera may well have one."""
    det = _Detector(with_setter=True)
    control()._set_binning_or_refuse(det, "TVCAM_B", 2)
    assert det.set_calls == [2]


def test_asking_for_what_the_camera_already_does_proceeds():
    """Refusing here would block every acquisition that passes the default,
    which is what happened on the instrument: `binning=1` was requested, the
    camera was already at 1, and the run died anyway."""
    control()._set_binning_or_refuse(_Detector((1, 1)), "TVCAM_B", 1)


def test_asking_for_something_else_is_refused():
    """Ignoring the request would archive a frame claiming the requested
    binning while the camera did something else."""
    with pytest.raises(RuntimeError, match="no set_binningindex"):
        control()._set_binning_or_refuse(_Detector((1, 1)), "TVCAM_B", 2)


def test_the_refusal_names_the_actual_binning():
    """So the caller can ask for the right thing rather than guess."""
    with pytest.raises(RuntimeError) as excinfo:
        control()._set_binning_or_refuse(_Detector((4, 4)), "TVCAM_B", 2)
    assert "4" in str(excinfo.value)


def test_the_refusal_says_where_to_change_it():
    with pytest.raises(RuntimeError, match="vendor software"):
        control()._set_binning_or_refuse(_Detector((1, 1)), "TVCAM_B", 2)


def test_an_unreadable_binning_still_refuses_rather_than_proceeding():
    """Unknown is not permission. Without knowing what the camera is doing,
    proceeding would archive an unverified claim."""
    class _Opaque(_Detector):
        def get_detectorsetting(self):
            raise RuntimeError("no settings from this camera")

    with pytest.raises(RuntimeError, match="unreadable"):
        control()._set_binning_or_refuse(_Opaque(), "TVCAM_B", 2)
