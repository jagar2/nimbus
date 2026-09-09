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

#: Everything else a source may supply. Optional, and passed through when
#: present -- ``description`` is NXsample's own free-text field and is where
#: supplier and lot belong for a commercial specimen.
OPTIONAL_SAMPLE_FIELDS: tuple[str, ...] = (
    "description",
    "name",
    "chemical_formula",
    "physical_form",
)


class _Unknown:
    """The sentinel meaning "I looked, and there is no such value".

    **Distinct from ``None``, which means "I have nothing to say".** The
    difference decides a fallback: the sample identifier's date field is
    *defined* as the preparation date, so a source that says nothing lets the
    identifier answer. A source that says UNKNOWN has answered, and the
    identifier must not override it.

    The case that forced this: a **commercially obtained specimen has no
    preparation date**. Nobody prepared it; it was bought. The identifier still
    carries a date because the format requires one, and reading that date into
    ``sample/preparation_date`` puts a claim in the archive that no one can
    support -- present, plausible and wrong, on the sample side rather than the
    instrument side.

    What identifies a commercial specimen is its supplier and lot, which go in
    ``description``. What does not identify it is a date somebody typed to
    satisfy a required field.
    """

    _singleton = None

    def __new__(cls):
        if cls._singleton is None:
            cls._singleton = super().__new__(cls)
        return cls._singleton

    def __repr__(self):
        return "UNKNOWN"

    def __bool__(self):
        return False


#: Sentinel: this value was looked for and genuinely does not exist.
UNKNOWN = _Unknown()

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
        fetched: dict[str, object] = {
            field: record.get(field) for field in REQUIRED_SAMPLE_FIELDS
        }
        # Optional fields are passed through only when present, so an absent
        # one stays absent rather than becoming an explicit null in every
        # archive from a lab that does not record it.
        for field in OPTIONAL_SAMPLE_FIELDS:
            if field in record:
                fetched[field] = record[field]
        return fetched
