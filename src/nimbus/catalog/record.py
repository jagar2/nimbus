"""A catalog record, built by walking the NXem tree.

**Walked, not hand-listed.** A hand-written field list is a second source of
truth that drifts: a field that silently stopped being emitted by the writer
would keep its entry in the list and nobody would notice. Kadi will not catch
it either — it accepts any ``extras`` structure handed to it without complaint,
which is the cost of choosing a catalog that is not schema-aware. So the record
is derived from the tree that was actually written.

**No ``kadi_apy`` import here, and no HTTP.** This is pure data. The backend
seam is what makes the module testable with no instance and no network, and it
is the thirty lines that buy optionality if a funder ever mandates an external
deposit.

**``term_iri`` is load-bearing, not decoration.** With no schema-aware catalog
in the stack, those bindings to NXem concept paths are the only thing making
these records interpretable outside the system that wrote them — a different
ELN, or none at all. A record whose extras are bare strings is a record only
this lab can read, and a deposit nobody else can use is not a FAIR deposit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from ..metadata.conventions import (
    CATALOG_IDENTIFIER_MAX_LEN,
    RUN_SUFFIX_BUDGET,
    validate_sample_id,
)
from ..nxem.tree import Field, Group

#: Base for NXem concept paths. Records point at the ratified definition, which
#: moved to ``classes/applications/`` in NeXus v2025.11 — anything referencing
#: the older contributed location is stale.
NXEM_BASE = "https://fairmat-nfdi.github.io/nexus_definitions/classes/applications/NXem.html"


def term_iri_for(path: str) -> str | None:
    """The NXem concept IRI for a tree path, or ``None`` if it has none.

    ``None`` for paths under an ``NXcollection``: those are deliberately ours,
    NeXus has no term for them, and inventing an IRI that resolves to nothing
    would be worse than admitting there is not one.
    """
    if "/nimbus" in path or "nimbus_discontinuity" in path:
        return None
    concept = path.strip("/").replace("/", "-")
    return f"{NXEM_BASE}#{concept}"


@dataclass(slots=True)
class CatalogRecord:
    """One catalog entry. Catalog-neutral: no backend appears in this type.

    ``identifier`` derives deterministically from the sample and run so a
    repackaged run **updates rather than duplicates**. Nothing here keys off a
    backend's numeric id — that is what makes the host swappable, and it was an
    explicit requirement rather than a nicety.
    """

    identifier: str
    title: str
    record_type: str
    #: Nested, typed extras. Each leaf carries value, unit and term_iri.
    extras: dict[str, Any] = field(default_factory=dict)
    #: Typed links to other records: material -> preparation -> experiment.
    links: list[tuple[str, str]] = field(default_factory=list)
    #: Payloads too large to upload, referenced with URI, size and checksum.
    external: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    #: The sample the run was made of, in nimbus's own words. A catalogue
    #: that files records by sample may use it; one that does not ignores
    #: it. ``None`` for a record that is of no one sample.
    sample_id: str | None = None
    #: The experiment that made the run (``single_frame``, ``eds_map`` ...),
    #: as the run's manifest names it. ``record_type`` is what the record is;
    #: this is how it was acquired, which a catalogue with finer types than
    #: ``experiment`` may want. ``None`` when the caller did not say.
    experiment: str | None = None


def make_identifier(sample_id: str, run_id: str | None = None) -> str:
    """A deterministic, backend-legal, collision-free identifier.

    Deterministic so repackaging updates in place rather than duplicating.

    **Hashed rather than truncated when it will not fit.** A run id looks like
    ``run-20260810T142550-9f2c1a``, and simply cutting it to the available
    budget drops the seconds *and* the random suffix — so two runs started in
    the same minute would collapse onto one identifier and the second would
    silently overwrite the first. A short digest of the full run id keeps the
    determinism and the uniqueness, at the cost of a suffix nobody can read by
    eye. That trade is worth it: the readable part is the sample id, which is
    the join key and is never mangled.
    """
    validate_sample_id(sample_id)
    if not run_id:
        return sample_id

    cleaned = "".join(
        c for c in run_id.lower().replace("_", "-") if c.isalnum() or c == "-"
    )
    budget = min(RUN_SUFFIX_BUDGET, CATALOG_IDENTIFIER_MAX_LEN - len(sample_id) - 1)
    if budget <= 0:
        return sample_id

    if len(cleaned) > budget:
        import hashlib

        digest = hashlib.sha256(run_id.encode()).hexdigest()[: max(6, budget - 2)]
        cleaned = f"r{digest}"[:budget]

    # A dangling hyphen is legal but sloppy, and two ids differing only by one
    # would look identical at a glance.
    return f"{sample_id}-{cleaned.strip('-')}"


def _walk_leaves(group: Group, prefix: str = "") -> Iterator[tuple[str, Field]]:
    for name, node in group.children.items():
        path = f"{prefix}/{name}" if prefix else f"/{name}"
        if isinstance(node, Group):
            yield from _walk_leaves(node, path)
        elif isinstance(node, Field):
            yield path, node


def _is_bulk(value: Any) -> bool:
    """Arrays belong in the file, not in a searchable metadata record.

    Size is derived from the shape when the object does not report one.
    ``getattr(value, "size", 0)`` defaulted to ZERO, which reads as "tiny" —
    so an array-like without a ``.size`` was declared small and materialised
    into the record. numpy and Zarr both have the attribute, so nothing hit it;
    it fails safe now rather than relying on that.
    """
    shape = getattr(value, "shape", None)
    if shape is None:
        return False
    size = getattr(value, "size", None)
    if size is None:
        size = 1
        for axis in shape:
            size *= int(axis)
    return size > 16


def _plain(value: Any) -> Any:
    """A small array as plain JSON-able data.

    **The two ways into this function disagreed.** A stage position arrives from
    ``build_nxem_tree`` as a Python list, and from ``read_store`` as an array —
    numpy before packaging became lazy, a Zarr handle after. So the same run
    produced a different catalog record depending on whether it was deposited
    from the tree or from the store, and after the streaming change the store
    path would have deposited ``<Array file://... shape=(3,)>`` as the value of
    the stage position.

    Only reached for values ``_is_bulk`` has already rejected, so this
    materialises at most sixteen elements.
    """
    if hasattr(value, "shape"):
        import numpy as np

        return np.asarray(value).tolist()
    return value


def extras_from_tree(tree: Group) -> dict[str, Any]:
    """Every scalar leaf in the tree, typed and with its concept IRI.

    Arrays are skipped: a catalog record is for finding things, and a HAADF
    frame is not a search term. The record points at the file that holds them.
    """
    extras: dict[str, Any] = {}
    for path, leaf in _walk_leaves(tree):
        if _is_bulk(leaf.value):
            continue
        entry: dict[str, Any] = {"value": _plain(leaf.value)}
        if leaf.units:
            entry["unit"] = leaf.units
        iri = term_iri_for(path)
        if iri:
            entry["term_iri"] = iri
        extras[path.strip("/").replace("/", ".")] = entry
    return extras


def record_from_tree(
    tree: Group,
    *,
    sample_id: str,
    run_id: str | None = None,
    parent_id: str | None = None,
    record_type: str = "experiment",
    title: str | None = None,
    experiment: str | None = None,
) -> CatalogRecord:
    """Build a catalog record from a written NXem tree.

    The tree is the source of truth. If the writer stops emitting a field, it
    disappears from the record too — which is the point, because the
    alternative is a record that keeps claiming something the file no longer
    contains.

    The sample's ID and the experiment are carried on the record as given,
    so a backend that files by sample, or types by technique, need not parse
    them back out of the identifier or the extras.
    """
    validate_sample_id(sample_id)
    extras = extras_from_tree(tree)

    links: list[tuple[str, str]] = []
    if parent_id and parent_id != "None":
        # The provenance chain the brief specifies: material -> preparation ->
        # experiment -> evaluation. Only the parent edge is known here; the
        # rest are added by whoever creates those records.
        links.append(("parent", parent_id))

    tags = ["nimbus", "electron-microscopy"]

    # An interrupted run is deposited rather than withheld, so the catalog has
    # to say so somewhere findable. `entry.nimbus.complete` is already in the
    # extras, but extras are per-record detail: nobody browsing a Kadi
    # collection sees them, and "show me the runs that did not finish" is a
    # search, not an inspection. A tag is the thing Kadi filters on.
    #
    # Only tagged when the tree actually says false. A tree that does not
    # record completeness is not evidence the run finished, and tagging it
    # either way would be a claim rather than a report.
    completeness = extras.get("entry.nimbus.complete")
    if isinstance(completeness, dict) and not completeness.get("value", 1):
        tags.append("incomplete")

    return CatalogRecord(
        identifier=make_identifier(sample_id, run_id),
        title=title or f"{sample_id} acquisition",
        record_type=record_type,
        extras=extras,
        links=links,
        tags=tags,
        sample_id=sample_id,
        experiment=experiment,
    )
