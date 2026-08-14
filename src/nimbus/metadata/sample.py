"""Where sample-side facts come from.

The instrument cannot know what a specimen is made of or when it was prepared,
but NXem **requires** both: ``sampleID/atom_types`` and
``sampleID/preparation_date`` are required fields in the ratified application
definition, so a file without them does not validate. That makes this seam
load-bearing rather than decorative — it is the only route by which an archive
becomes valid.

The protocol lands now and Kadi implements it in Phase 5. Until then
``NullSampleSource`` returns explicit ``None``s, so the gap is visible in every
snapshot instead of being discovered when the validator runs.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

#: Fields NXem requires that only the ELN can supply. A snapshot missing these
#: cannot produce a validating file, so they are named rather than implied.
REQUIRED_SAMPLE_FIELDS: tuple[str, ...] = ("atom_types", "preparation_date")

#: ``preparation_date`` must be **timezone-aware ISO-8601** — e.g.
#: ``2026-08-08T09:00:00+00:00``. Found by validation, not by reading the
#: schema: a bare ``2026-08-08`` is accepted by everything until the validator
#: says "should be a timezone aware ISO8601 formatted str".
#:
#: This is a contract on whatever implements ``SampleSource``, including the
#: Kadi backend in Phase 5. A date without an offset is wrong by an unknown
#: amount once the machine that wrote it is gone, which is the same defect the
#: acquisition timestamp already avoids.
PREPARATION_DATE_FORMAT = "timezone-aware ISO-8601, e.g. 2026-08-08T09:00:00+00:00"


@runtime_checkable
class SampleSource(Protocol):
    """Look up sample-side metadata by ``sample_id``.

    Implementations must return every key in ``REQUIRED_SAMPLE_FIELDS``, using
    ``None`` for anything they cannot supply — the same explicit-null contract
    the instrument state uses, and for the same reason: a caller has to be able
    to tell "unknown" from "never asked".
    """

    def fetch(self, sample_id: str) -> dict[str, object]: ...


class NullSampleSource:
    """The default: knows nothing, and says so.

    Deliberately not a source that raises or returns ``{}``. Returning explicit
    ``None``s keeps the shape of a real reply, so the null list reports the two
    required fields as missing from the first run onwards rather than at Phase
    2B when the validator finally objects.
    """

    def fetch(self, sample_id: str) -> dict[str, object]:
        return {field: None for field in REQUIRED_SAMPLE_FIELDS}


class StaticSampleSource:
    """Sample facts supplied by hand, keyed by ``sample_id``.

    The bridge between now and Phase 5: Kadi is the intended source, but a run
    before Kadi exists still needs valid metadata. Lets an operator state
    composition and preparation date once rather than leaving an archive that
    cannot validate. Unknown ids get the same explicit nulls as
    ``NullSampleSource``.
    """

    def __init__(self, records: dict[str, dict[str, object]]):
        self._records = records

    def fetch(self, sample_id: str) -> dict[str, object]:
        record = self._records.get(sample_id, {})
        return {field: record.get(field) for field in REQUIRED_SAMPLE_FIELDS}
