"""Handing the beam to the MDP, and getting it back.

``set_mdp_enable(1)`` takes the scan away from TEM Center. The MDP raster and
the TEM raster cannot run at the same time, so a run that exits without
clearing it leaves the next TEM-side ``snapshot_rawdata()`` blocking forever on
an instrument that looks perfectly healthy — which is what happened on
2026-08-19, mid-session, at a call that had worked all day.

So the assertions here are almost all about **teardown**. Acquiring correctly is
worth less than releasing reliably: a failed acquisition costs a run, and a
stranded MDP costs somebody a trip to the microscope.
"""

from __future__ import annotations

import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402


class _Det:
    def __init__(self, owner, name):
        self.owner = owner
        self.name = name

    def set_syncmode(self, value):
        self.owner.calls.append(f"syncmode({value})")

    def set_scanmode(self, value):
        self.owner.calls.append(f"scanmode({value})")

    def livestop(self):
        self.owner.calls.append("livestop")


class _Ext:
    """Stands in for PyJEM.detectorext."""

    #: What the F200's MDP actually reports, measured 2026-08-20. Deliberately
    #: NOT the TEM's names: ``detector`` reports ['HAADF', 'Screen Camera',
    #: 'Scan External 1', 'Scan External 2'] while ``detectorext`` reports
    #: these. Asking the MDP for "HAADF" names something it has never heard of.
    ATTACHED = ["ADF1", "EXT1", "EXT2"]

    def __init__(self, fail_on=None, channels=None, attached=None):
        self.calls: list[str] = []
        self.mdp_enabled = None
        self._fail_on = fail_on or set()
        self._attached = list(self.ATTACHED if attached is None else attached)
        self._channels = channels if channels is not None else {"1": "ADF1"}

    def get_attached_detector(self):
        return list(self._attached)

    def assign_channel(self, name, channel):
        self.calls.append(f"assign({name},{channel})")
        return {"status": "OK"}

    def get_assignChannels(self):
        return dict(self._channels)

    def set_mdp_enable(self, value):
        self.calls.append(f"mdp_enable({value})")
        if "set_mdp_enable" in self._fail_on and value == 0:
            raise RuntimeError("MDP would not release")
        self.mdp_enabled = bool(value)

    def Detector(self, name):
        det = _Det(self, name)
        if "livestop" in self._fail_on:
            def _boom():
                self.calls.append("livestop")
                raise RuntimeError("live scan would not stop")
            det.livestop = _boom
        return det


def _control(ext):
    control = JEOLControl.__new__(JEOLControl)
    control.model = "f200"
    control.offline = False
    control._detectorext_mod = ext
    return control


def test_the_mdp_is_released_after_a_normal_session():
    ext = _Ext()
    with _control(ext)._mdp_session():
        assert ext.mdp_enabled is True, "MDP was not enabled inside the session"

    assert ext.mdp_enabled is False, "MDP was left holding the scan"


def test_the_mdp_is_released_when_the_body_raises():
    """The case that strands the microscope.

    Every failure so far in this path has been an exception mid-acquisition. If
    that path leaks the MDP, the instrument needs rescuing rather than
    re-running.
    """
    ext = _Ext()

    with pytest.raises(ValueError):
        with _control(ext)._mdp_session():
            raise ValueError("acquisition failed")

    assert ext.mdp_enabled is False, "a failed acquisition stranded the MDP"


def test_the_scan_mode_is_restored():
    ext = _Ext()
    with _control(ext)._mdp_session():
        pass

    assert ext.calls.index("scanmode(4)") < ext.calls.index("scanmode(0)")
    assert ext.calls[-1] == "mdp_enable(0)", "released the MDP before restoring mode"


def test_teardown_steps_are_independent():
    """A live scan that will not stop must not prevent the MDP being released.

    Chaining them would mean the most important step - giving the scan back -
    is the one most likely to be skipped, because it is last.
    """
    ext = _Ext(fail_on={"livestop"})

    with _control(ext)._mdp_session():
        pass

    assert ext.mdp_enabled is False, "a failed livestop stranded the MDP"


def test_a_teardown_failure_is_reported_not_swallowed(capsys):
    """A scan that would not stop matters even though it cannot be fixed here."""
    ext = _Ext(fail_on={"livestop"})

    with _control(ext)._mdp_session():
        pass

    err = capsys.readouterr().out
    assert "MDP teardown" in err and "livestop" in err


def test_the_sync_mode_is_never_external():
    """4-7 wait on a trigger nothing here sends, so the scan would hang."""
    ext = _Ext()
    with _control(ext)._mdp_session():
        pass

    syncs = [c for c in ext.calls if c.startswith("syncmode")]
    assert syncs == ["syncmode(0)"]


def test_lut_scan_mode_is_selected_inside_the_session():
    ext = _Ext()
    with _control(ext)._mdp_session():
        pass

    assert "scanmode(4)" in ext.calls, "did not enter free/LUT scanning"


def test_an_unassigned_channel_is_refused_before_enabling_the_mdp():
    """Refusing here costs nothing; discovering it after taking the scan means
    unwinding a state we only just took."""
    ext = _Ext(channels={})

    with pytest.raises(RuntimeError, match="channel"):
        with _control(ext)._mdp_session():
            pass

    assert ext.mdp_enabled is None, "took the scan before checking the channel"


def test_a_missing_detectorext_names_what_it_is_for():
    control = JEOLControl.__new__(JEOLControl)
    control._detectorext_mod = None

    with pytest.raises(RuntimeError, match="MDP scan controller"):
        with control._mdp_session():
            pass


# --- the recovery ---------------------------------------------------------


def test_release_mdp_gives_the_scan_back():
    """What an operator reaches for when something hangs."""
    ext = _Ext()
    ext.set_mdp_enable(1)

    assert _control(ext).release_mdp() is True
    assert ext.mdp_enabled is False


def test_release_mdp_reports_failure_rather_than_raising():
    """Called at server startup, where raising would stop the server coming up
    at all - and a server that will not start is worse than a stranded MDP,
    because it removes the way to fix it."""
    ext = _Ext(fail_on={"set_mdp_enable"})
    ext.mdp_enabled = True

    assert _control(ext).release_mdp() is False


# --- the two controllers have different detector namespaces ---------------


def test_the_mdp_detector_is_found_by_its_own_name():
    """``detectorext`` calls it ADF1; TEM Center calls it HAADF.

    This was hard-coded to the TEM's name until 2026-08-20, so the first real
    MDP session would have asked the controller for a detector it has never
    heard of.
    """
    ext = _Ext()
    with _control(ext)._mdp_session():
        pass

    assert "assign(ADF1,1)" in ext.calls


def test_a_controller_with_no_annular_detector_says_what_it_had():
    """Naming the list is the difference between a two-minute fix and another
    trip to the instrument."""
    ext = _Ext(attached=["EXT1", "EXT2"])

    with pytest.raises(RuntimeError) as excinfo:
        with _control(ext)._mdp_session():
            pass

    message = str(excinfo.value)
    assert "EXT1" in message, "did not report what the MDP actually has"
    assert "ADF1" in message, "did not report what was looked for"
    assert ext.mdp_enabled is None, "took the scan before checking the name"


def test_an_explicit_name_overrides_discovery():
    """An installation whose detector is called something else entirely."""
    ext = _Ext(attached=["WeirdName"], channels={"1": "WeirdName"})
    with _control(ext)._mdp_session(detector_name="WeirdName"):
        pass

    assert "assign(WeirdName,1)" in ext.calls
