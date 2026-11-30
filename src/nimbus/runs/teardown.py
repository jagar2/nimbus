"""Guaranteed cleanup, whatever the run does on its way out.

The gap this closes: ``finally`` appears **nowhere** in ``src/nimbus/``. A
60-step tilt series that raises at step 40 leaves ``start_live_scan`` with no
matching stop, possibly a stage mid-move, and a sink still open. On a shared
instrument with hour-long series that is safety-adjacent.

**Each cleanup action is attempted independently.** The obvious implementation
— a single ``finally`` doing everything in sequence — breaks the moment one
action raises: everything after it silently never runs. That matters more with
a second vendor, because a JEOL acquisition spans a COM connection and two REST
services, so "stop the scan" and "close the store" can fail independently. Each
action here is isolated, recorded, and reported, and the original exception is
never displaced by a failure during cleanup.
"""

from __future__ import annotations

import contextlib
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from .logging import RunLogger
from .sink import Sink, new_run_id


class RunContext:
    """Cleanup actions registered while a run proceeds, run in reverse order.

    Reverse order because these are nested resources: the live scan started
    after the sink opened, so it should stop before the sink closes.
    """

    def __init__(self, run_id: str, log: RunLogger):
        self.run_id = run_id
        self.log = log
        self.steps_completed = 0
        self._actions: list[tuple[str, Callable[[], Any]]] = []
        self._failure_actions: list[tuple[str, Callable[[], Any]]] = []
        self.teardown_errors: list[tuple[str, BaseException]] = []

    def on_teardown(self, name: str, action: Callable[[], Any]) -> None:
        """Register cleanup. Called at most once, even if teardown fails."""
        self._actions.append((name, action))

    def on_failure(self, name: str, action: Callable[[], Any]) -> None:
        """Register an action for the failure path only, run before teardown.

        For putting the instrument in a safe state when a run did not finish
        (H-5, 2026-11-30): blanking the beam is right after a fault, wrong after
        a run that ended as planned. Isolated like teardown: it never raises.
        """
        self._failure_actions.append((name, action))

    def _run_failure_actions(self) -> None:
        while self._failure_actions:
            name, action = self._failure_actions.pop()
            try:
                action()
            except BaseException as exc:  # noqa: BLE001 - reported, not raised
                self.teardown_errors.append((name, exc))
                self.log.teardown(name, ok=False, error=f"{type(exc).__name__}: {exc}")
                import warnings

                warnings.warn(f"the run failed and '{name}' failed too: "
                              f"{type(exc).__name__}: {exc}. Check the instrument at the "
                              "console.", RuntimeWarning, stacklevel=4)
            else:
                self.log.teardown(name, ok=True)

    def step_done(self) -> None:
        self.steps_completed += 1

    def _run_teardown(self) -> None:
        while self._actions:
            name, action = self._actions.pop()
            try:
                action()
            except BaseException as exc:  # noqa: BLE001 - reported, not raised
                # Never let a cleanup failure replace the original exception:
                # the first failure is the one that explains the run, and a
                # secondary error raised from a finally block hides it.
                self.teardown_errors.append((name, exc))
                self.log.teardown(name, ok=False, error=f"{type(exc).__name__}: {exc}")
            else:
                self.log.teardown(name, ok=True)


@contextmanager
def run_context(
    experiment: str,
    *,
    sink: Sink | None = None,
    snapshot: dict[str, Any] | None = None,
    run_id: str | None = None,
    blank_on_failure: Any = None,
    **fields: Any,
) -> Iterator[RunContext]:
    """Wrap a run: identity, logging, and cleanup that actually happens.

    Opens the sink if one was given and guarantees ``close()``; logs the start,
    each teardown action, and the failure if there is one. The exception
    propagates — callers decide what to do with it, and swallowing it here
    would turn a failed acquisition into a silently short one.

    ``BaseException`` is caught rather than ``Exception`` so that
    ``KeyboardInterrupt`` also tears down. Ctrl-C during a tilt series is a
    normal way for a run to end and must not leave the scan running.

    ``blank_on_failure``: the microscope, whose beam is blanked when the run
    raises (2026-11-30). Without it a failed run left the beam parked on the
    last point -- a particle, a scan position -- until someone came back. A
    run that finishes, or that the operator stops between steps, is not
    blanked. Ignored for a microscope without a blanker.
    """
    rid = run_id or new_run_id()
    log = RunLogger(rid)
    ctx = RunContext(rid, log)

    log.started(experiment, **fields)

    if sink is not None:
        sink.open(rid, snapshot or {})
        ctx.on_teardown("sink.close", sink.close)
    if blank_on_failure is not None:
        from .safe_state import register_blank_on_failure

        register_blank_on_failure(ctx, blank_on_failure)

    try:
        yield ctx
    except BaseException as exc:
        log.failed(exc, step_index=ctx.steps_completed)
        # The instrument first: blank before anything is written.
        ctx._run_failure_actions()
        # Tell the sink the run did not finish, before teardown closes it.
        # Teardown runs on both paths, so without this a crashed store is
        # marked complete and nothing will offer to resume it.
        if sink is not None and hasattr(sink, "mark_incomplete"):
            sink.mark_incomplete()
        ctx._run_teardown()
        raise
    else:
        ctx._run_teardown()
        log.finished(ctx.steps_completed)


@contextlib.contextmanager
def not_masking(failure: BaseException | None, what: str):
    """On the failure path, a cleanup step's own error warns instead of replacing it.

    Found by fault injection (H-5, 2026-11-30) in the LUT 4D-STEM scan: with the
    disk gone read-only at point 8, the error raised was the cube description's
    write in the ``finally``, not the pattern's. Any cleanup error would have hidden the
    fault that stopped the scan -- an EOS error at point 5 reported as a save
    failure. With no failure in flight the step raises as usual: a run that
    finished but could not be described must say so.
    """
    if failure is None:
        yield
        return
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - the scan's own failure is what is raised
        import warnings

        warnings.warn(f"the scan failed ({type(failure).__name__}: {failure}) and "
                      f"{what} then failed too: {type(exc).__name__}: {exc}. The scan's "
                      "failure is the one raised; the cube may lack its description.",
                      RuntimeWarning, stacklevel=3)
