"""The catalog backend seam.

Only one real implementation is planned, and the protocol is still worth
having. It is what makes ``catalog/`` testable with no instance and no network,
and it is the thirty lines that buy optionality if a funder ever mandates an
external deposit — at which point that is a new backend rather than a redesign.

It also serves a requirement stated up front: the host must be swappable. A
public instance now, the institute instance later, migration a matter of host
and token. **Nothing may key off a backend's numeric id**, which is why
``CatalogRecord.identifier`` is derived from the sample and run instead.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..record import CatalogRecord


@runtime_checkable
class CatalogBackend(Protocol):
    """Somewhere records can be written and read back.

    ``upsert`` rather than ``create`` on purpose: repackaging a run after a
    schema fix must update the existing record, not leave two records claiming
    to describe the same acquisition.
    """

    def upsert(self, record: CatalogRecord) -> str:
        """Create or update, returning the identifier that was written."""
        ...

    def get(self, identifier: str) -> CatalogRecord | None:
        """Fetch by identifier, or ``None``. Never by numeric id."""
        ...

    def link(self, source: str, target: str, relation: str) -> None:
        """Record a typed relation between two records."""
        ...

    def attach(self, identifier: str, path: str, *, external: bool = False) -> None:
        """Attach a payload, or a reference to one held elsewhere.

        ``external=True`` means the bytes live outside the catalog and the
        record carries a URI, size and checksum instead. The catalog cannot
        verify objects it did not write, so integrity checking is ours.
        """
        ...
