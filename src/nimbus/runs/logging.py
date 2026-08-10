"""Run-scoped logging, so a run that died overnight can explain itself.

Before this, ``src/nimbus/`` contained no ``import logging`` at all — the
package's entire observability was 16 ``print()`` calls, none of which say
which run they belong to. An unattended series that failed at 03:00 left
nothing to read.

Standard library ``logging`` only; no new dependency. What this adds over
using it directly is that every record carries the ``run_id`` and the step
index, so lines from a run can be picked out of a log that also contains
someone else's session.

Nothing here configures handlers or sets a level. A library that reaches into
the root logger takes a decision that belongs to whoever is running the
program; ``configure_console_logging`` exists for scripts and notebooks that
want a sensible default and must be called explicitly.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

_LOGGER_NAME = "nimbus.runs"


def get_logger(name: str = _LOGGER_NAME) -> logging.Logger:
    """A nimbus logger with a null handler, so importing changes nothing."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger


def configure_console_logging(level: int = logging.INFO) -> None:
    """Opt-in console output. For scripts and notebooks, never on import."""
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s")
    )
    logger = logging.getLogger(_LOGGER_NAME)
    logger.handlers = [handler]
    logger.setLevel(level)
    logger.propagate = False


class RunLogger:
    """Logs one run's progress, tagging every line with its identity.

    Deliberately not a ``LoggerAdapter`` subclass: the useful surface here is
    a handful of named events (``step``, ``retry``, ``failed``, ``teardown``)
    rather than free-form messages, because a consistent vocabulary is what
    makes these lines greppable a year later.
    """

    def __init__(self, run_id: str, logger: logging.Logger | None = None):
        self.run_id = run_id
        self._log = logger if logger is not None else get_logger()
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _emit(self, level: int, event: str, message: str, **fields: Any) -> None:
        payload = {"run_id": self.run_id, "event": event, **fields}
        self.records.append((event, payload))
        detail = " ".join(f"{k}={v!r}" for k, v in fields.items())
        self._log.log(
            level, "[%s] %s %s", self.run_id, message, detail, extra={"nimbus": payload}
        )

    # --- lifecycle ------------------------------------------------------

    def started(self, experiment: str, **fields: Any) -> None:
        self._emit(logging.INFO, "run_started", f"{experiment} started", **fields)

    def step(self, step_index: int, **fields: Any) -> None:
        self._emit(
            logging.INFO, "step", f"step {step_index}", step_index=step_index, **fields
        )

    def resumed(self, at_step: int, **fields: Any) -> None:
        """A run picked up from a previous, interrupted one.

        Its own event rather than a ``step`` with extra fields: a resumed run
        is a materially different thing from a fresh one, and someone grepping
        a year of logs for interrupted sessions should not have to know that
        it was recorded as step -1.
        """
        self._emit(
            logging.WARNING,
            "resumed",
            f"resumed at step {at_step}",
            at_step=at_step,
            **fields,
        )

    def retry(self, step_index: int, attempt: int, exc: BaseException) -> None:
        self._emit(
            logging.WARNING,
            "retry",
            f"step {step_index} retry {attempt}",
            step_index=step_index,
            attempt=attempt,
            error=f"{type(exc).__name__}: {exc}",
        )

    def failed(self, exc: BaseException, step_index: int | None = None) -> None:
        """The record that matters most: what killed the run, and where."""
        from .errors import classify

        self._emit(
            logging.ERROR,
            "run_failed",
            "run failed",
            step_index=step_index,
            disposition=classify(exc).value,
            error=f"{type(exc).__name__}: {exc}",
        )

    def teardown(self, action: str, ok: bool, error: str | None = None) -> None:
        """One line per cleanup action, whether or not it worked.

        Each is recorded separately because teardown steps are attempted
        independently — a vendor whose acquisition spans two transports can
        half-clean, and "we tried to stop the scan and could not" is a
        materially different state from "we never tried".
        """
        self._emit(
            logging.INFO if ok else logging.ERROR,
            "teardown",
            f"teardown {action}: {'ok' if ok else 'FAILED'}",
            action=action,
            ok=ok,
            error=error,
        )

    def finished(self, steps: int) -> None:
        self._emit(logging.INFO, "run_finished", "run finished", steps=steps)


@contextmanager
def run_logging(run_id: str, experiment: str, **fields: Any) -> Iterator[RunLogger]:
    """Log a run's start, and its failure if it has one.

    Does not swallow: the exception propagates after being recorded. Logging a
    failure and hiding it would be worse than not logging at all.
    """
    log = RunLogger(run_id)
    log.started(experiment, **fields)
    try:
        yield log
    except BaseException as exc:
        log.failed(exc)
        raise
