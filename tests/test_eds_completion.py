"""An EDS acquisition is not finished because one status reading says so.

Measured on the F200, 2026-09-09. Three point spectra in one five-point run
came back with about ten counts where the good ones had over a thousand, and
the server's own warning said why:

    [WARN] EDS finished in 2.8s of the 30.0s asked for.

Consistently 2.8-3.0 s — well inside FEMTUS's documented 14.4 s of fixed setup,
so the acquisition had not finished at all. `AcquisitionRunning` goes
transiently false while the acquisition is still being set up, and the wait
loop believed the first reading it saw.

Not drift, and not the beam position: the operator checked both. A spectrum
100x short is not an off-feature spectrum, it is an acquisition that barely
ran.
"""

from __future__ import annotations

import pytest

from nimbus.servers.jeol.server import JEOLControl


class _Femtus:
    """Returns a scripted sequence of AcquisitionRunning values."""

    def __init__(self, running_sequence):
        self._sequence = list(running_sequence)
        self.polls = 0

        outer = self

        class _Acquisition:
            def get_status(self):
                outer.polls += 1
                if outer._sequence:
                    value = outer._sequence.pop(0)
                else:
                    value = False
                return {"Status": {"AcquisitionRunning": value,
                                   "SweepCount": 1}}

        self.acquisition = _Acquisition()


def control():
    c = JEOLControl.__new__(JEOLControl)
    return c


def wait(femtus, **kwargs):
    kwargs.setdefault("dwell_s", 1.0)
    kwargs.setdefault("mode", "Sweep")
    return control()._wait_for_eds(femtus, None, **kwargs)


def test_one_idle_reading_is_not_completion():
    """The defect. A transient false during setup ended the acquisition and
    returned whatever had been collected in three seconds."""
    femtus = _Femtus([True, False, True, True, False, False, False])
    wait(femtus, sweeps=1)
    assert femtus.polls > 2, "it stopped at the first idle reading"


def test_a_run_of_idle_readings_is_completion():
    """Debounced, not disabled: an acquisition that really has stopped must
    still be noticed promptly."""
    femtus = _Femtus([True, False, False, False])
    assert wait(femtus, sweeps=1) == "completed"


def test_a_transient_resets_the_count():
    """Two idle readings either side of a running one are not three in a row,
    and must not add up to one."""
    femtus = _Femtus([True, False, False, True, False, False, False])
    assert wait(femtus, sweeps=1) == "completed"
    assert femtus.polls >= 7


# --- the Time-mode floor --------------------------------------------------


def test_time_mode_does_not_believe_an_early_finish(monkeypatch):
    """In Time mode the instrument was asked for N seconds and keeps that time
    itself, so a completion far inside N is a status artefact rather than an
    answer. 2.8s of a 30s request is not an acquisition."""
    import time

    femtus = _Femtus([False] * 400)
    started = time.monotonic()
    wait(femtus, sweeps=2, mode="Time", dwell_s=2.0)
    # sweeps=2 -> a 1.2s floor; it must not have returned immediately.
    assert time.monotonic() - started >= 1.0


def test_sweep_mode_has_no_floor():
    """`sweeps` is a count there, not seconds, so there is no duration to
    compare against and the debounce is the only protection."""
    femtus = _Femtus([False, False, False])
    assert wait(femtus, sweeps=10, mode="Sweep") == "completed"


def test_the_debounce_threshold_is_more_than_one():
    """A guard on the constant itself: setting it to 1 restores the defect
    without touching any logic."""
    assert JEOLControl._EDS_QUIET_POLLS > 1
