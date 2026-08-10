"""Run lifecycle: teardown that happens, errors that are classified, logs that exist.

The gap being closed is concrete: before this, ``finally`` appeared nowhere in
``src/nimbus/``, so a tilt series raising at step 40 of 60 left the live scan
running and the store open. These tests assert the failure path, because the
failure path is the entire point — the happy path was already fine.
"""

from __future__ import annotations

import logging

import numpy as np
import pytest

from nimbus.experiments.tomography import run_tilt_series
from nimbus.microscopes.mock import MockMicroscope
from nimbus.runs import (
    AcquisitionError,
    Disposition,
    MemorySink,
    Sink,
    StageLimiterError,
    TransportError,
    classify,
    is_retryable,
    new_run_id,
    run_context,
    with_retries,
)

SAMPLE = "fkf-test-20260808-01"


# --- run identity --------------------------------------------------------


def test_run_ids_are_unique():
    """The random suffix covers two runs started in the same second."""
    assert len({new_run_id() for _ in range(200)}) == 200


def test_run_ids_sort_chronologically_by_their_timestamp():
    """Lexical order matching time order is worth more than a short string:
    these end up in filenames and log lines."""
    import re

    stamps = [re.search(r"-(\d{8}T\d{6})-", new_run_id()).group(1) for _ in range(10)]
    assert stamps == sorted(stamps)


# --- teardown ------------------------------------------------------------


def test_teardown_runs_when_the_body_raises():
    done = []
    with pytest.raises(ValueError):
        with run_context("demo") as run:
            run.on_teardown("a", lambda: done.append("a"))
            raise ValueError("boom")
    assert done == ["a"]


def test_teardown_runs_on_keyboard_interrupt():
    """Ctrl-C during a tilt series is a normal ending, not an exceptional one.

    Caught via BaseException deliberately: an operator interrupting a run must
    not leave the scan running.
    """
    done = []
    with pytest.raises(KeyboardInterrupt):
        with run_context("demo") as run:
            run.on_teardown("stop_live_scan", lambda: done.append("stopped"))
            raise KeyboardInterrupt
    assert done == ["stopped"]


def test_teardown_actions_run_in_reverse_order():
    """Nested resources unwind inside-out."""
    order = []
    with run_context("demo") as run:
        run.on_teardown("outer", lambda: order.append("outer"))
        run.on_teardown("inner", lambda: order.append("inner"))
    assert order == ["inner", "outer"]


def test_one_failing_teardown_does_not_block_the_others():
    """The reason each action is isolated.

    A single finally doing everything in sequence stops at the first raise, so
    everything after it silently never runs. On a vendor whose acquisition
    spans two transports, that is a half-cleaned instrument.
    """
    done = []

    def explode():
        raise RuntimeError("cleanup failed")

    with run_context("demo") as run:
        run.on_teardown("first", lambda: done.append("first"))
        run.on_teardown("explodes", explode)
        run.on_teardown("last", lambda: done.append("last"))

    assert done == ["last", "first"], "both survivors ran despite the failure"


def test_a_failing_teardown_never_displaces_the_original_error():
    """The first failure is the one that explains the run."""

    def explode():
        raise RuntimeError("secondary")

    with pytest.raises(ValueError, match="primary"):
        with run_context("demo") as run:
            run.on_teardown("explodes", explode)
            raise ValueError("primary")


def test_teardown_failures_are_recorded_not_swallowed():
    def explode():
        raise RuntimeError("cleanup failed")

    with run_context("demo") as run:
        run.on_teardown("explodes", explode)
    assert [name for name, _ in run.teardown_errors] == ["explodes"]


def test_sink_is_opened_and_always_closed():
    sink = MemorySink()
    with pytest.raises(ValueError):
        with run_context("demo", sink=sink, snapshot={"k": "v"}):
            raise ValueError("boom")
    assert sink.closed is True
    assert sink.snapshot == {"k": "v"}
    assert sink.run_id is not None


# --- error taxonomy ------------------------------------------------------


@pytest.mark.parametrize(
    "exc, expected",
    [
        (StageLimiterError("tilt-x"), Disposition.NEEDS_HUMAN),
        (TimeoutError(), Disposition.RETRY),
        (ConnectionError(), Disposition.RETRY),
        (TransportError(), Disposition.RETRY),
        (AcquisitionError(), Disposition.RETRY),
        (KeyboardInterrupt(), Disposition.FATAL),
        (ValueError("unknown"), Disposition.FATAL),
    ],
)
def test_dispositions(exc, expected):
    assert classify(exc) is expected


def test_unknown_failures_default_to_fatal():
    """Guessing about an unrecognised failure on a shared instrument is worse
    than stopping."""

    class Novel(Exception):
        pass

    assert classify(Novel()) is Disposition.FATAL


def test_stage_limiter_is_not_retryable():
    """Retrying into a limit drives further into it."""
    assert not is_retryable(StageLimiterError("tilt-x"))


def test_retries_are_bounded_and_only_for_retryable_errors():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise AcquisitionError("transient")
        return "ok"

    assert with_retries(flaky, attempts=3) == "ok"
    assert len(calls) == 3


def test_a_fatal_error_is_not_retried():
    calls = []

    def fatal():
        calls.append(1)
        raise ValueError("nope")

    with pytest.raises(ValueError):
        with_retries(fatal, attempts=5)
    assert len(calls) == 1, "a fatal error must not be attempted again"


def test_retries_give_up_and_reraise():
    def always():
        raise AcquisitionError("still broken")

    with pytest.raises(AcquisitionError):
        with_retries(always, attempts=2)


# --- logging -------------------------------------------------------------


def test_the_failure_is_logged_with_run_id_and_step():
    """What an overnight run leaves behind when it dies."""
    with pytest.raises(ValueError):
        with run_context("tilt_series", sample_id=SAMPLE) as run:
            run.step_done()
            run.step_done()
            raise ValueError("boom")

    events = dict(run.log.records)
    assert "run_started" in events
    failed = events["run_failed"]
    assert failed["run_id"] == run.run_id
    assert failed["step_index"] == 2, "must say which step it died on"
    assert failed["disposition"] == "fatal"
    assert "ValueError: boom" in failed["error"]


def test_each_teardown_action_is_logged_separately():
    """'tried and failed' is a different state from 'never tried'."""

    def explode():
        raise RuntimeError("nope")

    with run_context("demo") as run:
        run.on_teardown("ok_one", lambda: None)
        run.on_teardown("bad_one", explode)

    teardowns = [f for e, f in run.log.records if e == "teardown"]
    assert {t["action"]: t["ok"] for t in teardowns} == {
        "bad_one": False,
        "ok_one": True,
    }


def test_importing_nimbus_does_not_configure_logging():
    """A library must not seize the root logger."""
    logger = logging.getLogger("nimbus.runs")
    assert all(isinstance(h, logging.NullHandler) for h in logger.handlers)


# --- sinks ---------------------------------------------------------------


def test_memory_sink_satisfies_the_protocol_and_records_steps():
    sink = MemorySink()
    assert isinstance(sink, Sink)
    sink.open("run-1", {})
    sink.append(0, {"a": 1})
    sink.append(1, {"a": 2})
    sink.close()
    assert [i for i, _ in sink.steps] == [0, 1]


def test_append_after_close_is_an_error():
    sink = MemorySink()
    sink.open("run-1", {})
    sink.close()
    with pytest.raises(RuntimeError, match="after close"):
        sink.append(0, {})


# --- the tilt series, end to end -----------------------------------------


class _FailingMicroscope(MockMicroscope):
    """Raises partway through, like a real instrument having a bad night."""

    def __init__(self, fail_at_step: int, **kw):
        super().__init__(**kw)
        self.fail_at_step = fail_at_step
        self._acquires = 0

    def acquire_haadf(self, *a, **kw):
        self._acquires += 1
        if self._acquires > self.fail_at_step:
            raise AcquisitionError("detector dropped out")
        return super().acquire_haadf(*a, **kw)


def test_a_tilt_series_that_dies_leaves_the_scan_stopped_and_sink_closed():
    """The exact scenario this phase exists for.

    Before Phase 2A this left the live scan running and the store open, with
    no record of what happened.
    """
    mic = _FailingMicroscope(fail_at_step=2, rng=np.random.default_rng(0))
    sink = MemorySink()

    with pytest.raises(AcquisitionError):
        run_tilt_series(
            mic,
            sample_id=SAMPLE,
            tilt_steps_radians=np.deg2rad([0.0, 2.0, 4.0, 6.0]).tolist(),
            shape=(16, 16),
            use_live_scan=True,
            live_dwell=1e-7,
            settle_seconds=0,
            align=False,
            sink=sink,
        )

    names = [n for n, _ in mic.calls]
    assert names.count("stop_live_scan") >= names.count("start_live_scan"), (
        "never fewer stops than starts — the teardown stop is idempotent and "
        "fires whether or not the loop already stopped"
    )
    assert names[-1] == "stop_live_scan", "teardown must be the last thing to run"
    assert sink.closed is True
    assert len(sink.steps) == 2, "the two completed steps are kept, not discarded"


class _StageFailsMidScan(MockMicroscope):
    """Fails while the live scan is running, which is the dangerous window.

    The failure that matters is not one that happens between acquisitions — it
    is one that happens after start_live_scan and before the matching stop,
    because that is when a crash leaves the beam scanning unattended.
    """

    def __init__(self, fail_at_move: int, **kw):
        super().__init__(**kw)
        self.fail_at_move = fail_at_move
        self._moves = 0

    def move_stage_by(self, *a, **kw):
        self._moves += 1
        if self._moves > self.fail_at_move:
            raise StageLimiterError("tilt-x against hardware limiter")
        return super().move_stage_by(*a, **kw)


def test_a_failure_while_the_scan_is_running_still_stops_it():
    """The window the teardown actually exists to cover."""
    mic = _StageFailsMidScan(fail_at_move=1, rng=np.random.default_rng(0))

    with pytest.raises(StageLimiterError):
        run_tilt_series(
            mic,
            sample_id=SAMPLE,
            tilt_steps_radians=np.deg2rad([2.0, 4.0, 6.0]).tolist(),
            shape=(16, 16),
            use_live_scan=True,
            live_dwell=1e-7,
            settle_seconds=0,
            align=False,
        )

    names = [n for n, _ in mic.calls]
    # The scan was started and the failure happened before the loop's own stop.
    assert names[-1] == "stop_live_scan", (
        "the beam was left scanning after a mid-scan failure"
    )
    assert names.count("stop_live_scan") >= names.count("start_live_scan")


def test_a_successful_run_still_closes_and_reports():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    sink = MemorySink()
    run_tilt_series(
        mic,
        sample_id=SAMPLE,
        tilt_steps_radians=np.deg2rad([0.0, 2.0]).tolist(),
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=sink,
    )
    assert sink.closed is True
    assert len(sink.steps) == 2


def test_passing_no_sink_changes_nothing():
    """The seam must be invisible to existing callers."""
    mic = MockMicroscope(rng=np.random.default_rng(0))
    result = run_tilt_series(
        mic,
        sample_id=SAMPLE,
        tilt_steps_radians=np.deg2rad([0.0, 2.0]).tolist(),
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
    )
    assert len(result.acquisitions) == 2
