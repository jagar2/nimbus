"""Run lifecycle: identity, sinks, logging, error classification, teardown."""

from .errors import (
    AcquisitionError,
    Disposition,
    StageLimiterError,
    TransportError,
    classify,
    is_retryable,
    with_retries,
)
from .logging import RunLogger, configure_console_logging, get_logger, run_logging
from .sink import MemorySink, QuantemSink, Sink, new_run_id
from .teardown import RunContext, run_context

__all__ = [
    "AcquisitionError",
    "Disposition",
    "MemorySink",
    "QuantemSink",
    "RunContext",
    "RunLogger",
    "Sink",
    "StageLimiterError",
    "TransportError",
    "classify",
    "configure_console_logging",
    "get_logger",
    "is_retryable",
    "new_run_id",
    "run_context",
    "run_logging",
    "with_retries",
]
