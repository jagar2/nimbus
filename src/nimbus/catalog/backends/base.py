"""The catalog backend seam.

Only one real implementation is planned, and the protocol is still worth
having. It is what makes ``catalog/`` testable with no instance and no network,
and it is the thirty lines that buy optionality if a funder ever mandates an
external deposit — at which point that is a new backend rather than a redesign.

It also serves a requirement stated up front: the host must be swappable. A
public instance now, the institute instance later, migration a matter of host
and token. **Nothing may key off a backend's numeric id**, which is why
``CatalogRecord.identifier`` is derived from the sample and run instead.


Porting nimbus to a different electronic lab notebook
-----------------------------------------------------

Implement the five methods below and add the class to ``BACKENDS`` in
``tests/test_catalog_contract.py``. **That suite is the definition of a correct
backend** — the Protocol says which methods exist and cannot say what they must
do, and the things easiest to get wrong on a real system are exactly the ones a
signature does not express:

* ``upsert`` is **idempotent on identifier**. A REST API's natural verb is POST,
  and POSTing twice makes two records both claiming to describe one acquisition.
* **Nothing may key off a native id.** ``get(1)`` must not resolve. Numeric ids
  do not survive a migration between hosts; ours do, which is the whole reason
  the identifier is derived rather than assigned.
* ``relations`` exists so ``link`` can be verified. Without it ``link`` is
  write-only through this protocol and a backend could implement it as ``pass``
  while the provenance chain silently did not exist.

Two things are inherited whatever the backend, and neither is negotiable per
site:

* **The identifier policy** in ``metadata/conventions.py``
  (``_CATALOG_IDENTIFIER_RE``, ``CATALOG_IDENTIFIER_MAX_LEN``). Deliberately
  conservative — roughly the intersection of what ELNs accept — because a
  sample id names directories and is written into every archive, and ids
  already minted cannot be retrofitted. Loosening it to suit one system is how
  a later migration becomes impossible.
* **``term_iri`` bindings** on the extras. With no schema-aware catalog in the
  stack, those bindings to NXem concept paths are the only thing that makes a
  deposited record interpretable outside the system that wrote it. A backend
  that flattens extras to plain strings destroys the reason for depositing.

``catalog/record.py`` builds records and imports no backend; a test enforces
that. So porting touches this package only — no experiment, workflow or
instrument code refers to a catalog at all.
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

    def relations(self, identifier: str) -> list[tuple[str, str]]:
        """Edges out of *identifier*, as ``(relation, target)`` pairs.

        **A read path for ``link``, and the reason it exists.** Without one,
        ``link`` is write-only through this protocol: a backend could implement
        it as ``pass`` and satisfy every other method, while the provenance
        chain the catalog is partly there to record silently did not exist.
        Nothing could detect that from the outside.

        Found by writing the contract suite against the one implementation
        there was — which is what a contract is for.
        """
        ...

    def attach(self, identifier: str, path: str, *, external: bool = False) -> None:
        """Attach a payload, or a reference to one held elsewhere.

        ``external=True`` means the bytes live outside the catalog and the
        record carries a URI, size and checksum instead. The catalog cannot
        verify objects it did not write, so integrity checking is ours.
        """
        ...
