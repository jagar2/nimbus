"""A NeXus tree as plain data, with no idea how it will be stored.

This is the load-bearing piece of the NXem work, and it exists for one reason:
without it, a writer fed by a snapshot dict and a writer fed by any future event
stream are the same writer written twice. With it, a new source is an adapter
onto this IR and touches nothing else.

**No I/O here, and no ``h5py`` or ``zarr`` import.** That is not fastidiousness
— it is what lets the same tree be written to a validated ``.nxs`` *and* to a
Zarr working store without the two drifting apart. Anything that imports a
storage library belongs in a serializer, not here.

The vocabulary is NeXus's: groups carry an ``NX_class``, fields carry values,
units and attributes. Nothing in this module knows what NXem specifically
requires — that is ``build.py``'s job — so this stays reusable for any NeXus
application definition.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator


def _np_uint(value: int) -> Any:
    """An unsigned integer with a dtype the validator accepts."""
    import numpy as np

    return np.uint32(value)


@dataclass(slots=True)
class Field:
    """A dataset: a value, optionally with units and attributes.

    ``units`` is separate from ``attrs`` despite being an attribute on disk,
    because NeXus treats it specially and a missing unit is the single most
    common defect in an EM archive. Making it a named parameter means writing
    a quantity without one is a visible decision rather than an omission.
    """

    value: Any
    units: str | None = None
    attrs: dict[str, Any] = field(default_factory=dict)

    def all_attrs(self) -> dict[str, Any]:
        out = dict(self.attrs)
        if self.units is not None:
            out["units"] = self.units
        return out


@dataclass(slots=True)
class Group:
    """A named container with an ``NX_class`` and children."""

    nx_class: str
    children: dict[str, "Group | Field"] = field(default_factory=dict)
    attrs: dict[str, Any] = field(default_factory=dict)

    # --- construction ---------------------------------------------------

    def group(self, name: str, nx_class: str, **attrs: Any) -> "Group":
        """Add (or fetch) a child group. Idempotent so builders can be written
        as a sequence of assertions about what must exist."""
        existing = self.children.get(name)
        if isinstance(existing, Group):
            existing.attrs.update(attrs)
            return existing
        child = Group(nx_class=nx_class, attrs=dict(attrs))
        self.children[name] = child
        return child

    def field(
        self,
        name: str,
        value: Any,
        *,
        units: str | None = None,
        **attrs: Any,
    ) -> "Group":
        """Add a field. Returns self, so calls chain.

        **``None`` is skipped, deliberately.** A field the instrument could not
        supply must be absent from the file rather than written as a null: the
        validator reports a missing required field clearly, whereas a null in a
        numeric field is a value that looks real. What we know we do not know
        is recorded separately, in the snapshot's null list and in an
        ``NXcollection``.
        """
        if value is None:
            return self
        self.children[name] = Field(value=value, units=units, attrs=dict(attrs))
        return self

    # --- inspection -----------------------------------------------------

    def walk(self, prefix: str = "") -> Iterator[tuple[str, "Group | Field"]]:
        """Depth-first walk yielding ``(path, node)``.

        Phase 5 builds its catalog record by walking this rather than carrying
        a hand-written field list, so a field that silently stops being emitted
        cannot go unnoticed.
        """
        for name, node in self.children.items():
            path = f"{prefix}/{name}" if prefix else f"/{name}"
            yield path, node
            if isinstance(node, Group):
                yield from node.walk(path)

    def get(self, path: str) -> "Group | Field | None":
        """Fetch by ``/``-separated path, or ``None``."""
        node: Group | Field | None = self
        for part in path.strip("/").split("/"):
            if not isinstance(node, Group):
                return None
            node = node.children.get(part)
            if node is None:
                return None
        return node

    def paths(self) -> list[str]:
        return [path for path, _ in self.walk()]


def nxdata(
    signal_name: str,
    signal: Any,
    axes: dict[str, Any],
    *,
    signal_units: str | None = None,
    axis_units: str | dict[str, str] | None = None,
    long_names: dict[str, str] | None = None,
) -> Group:
    """An ``NXdata`` group wired up the way the validator expects.

    Written as a helper because getting this right is fiddly and getting it
    wrong is silent: the Phase 0 spike found that a hand-built NXdata draws
    complaints for a missing ``@AXISNAME_indices`` and for ``@long_name`` on
    every signal and axis. Those are attributes, not fields, so they are easy
    to omit and invisible until something validates.
    """
    group = Group(nx_class="NXdata")
    group.attrs["signal"] = signal_name
    group.attrs["axes"] = list(axes)
    names = long_names or {}

    group.field(
        signal_name,
        signal,
        units=signal_units,
        long_name=names.get(signal_name, signal_name),
    )
    for index, (axis_name, values) in enumerate(axes.items()):
        # NX_UINT, not a Python int: the validator checks the stored dtype and
        # a plain int lands as int64, which it rejects.
        group.attrs[f"{axis_name}_indices"] = _np_uint(index)
        # Per-axis units, because a spectrum image mixes them: two spatial
        # axes in NX_LENGTH and an energy axis in NX_ENERGY. A single shared
        # unit silently mislabels one of them, and the validator checks unit
        # *category* per axis.
        units = (
            axis_units.get(axis_name)
            if isinstance(axis_units, dict)
            else axis_units
        )
        group.field(
            axis_name,
            values,
            units=units,
            long_name=names.get(axis_name, axis_name),
        )
    return group


def collection(**fields: Any) -> Group:
    """An ``NXcollection`` — the sanctioned home for anything NeXus has no name
    for.

    Verified in the Phase 0 spike: custom fields inside an ``NXcollection``
    produce no validator findings, while the same fields loose in a group are
    flagged as undocumented. So this is where ``rot90_k``, the conventions
    version and the scan-rotation source belong — not suppressed with
    ``--ignore-undocumented``, which merely hides the signal that a field is in
    the wrong place.
    """
    group = Group(nx_class="NXcollection")
    for name, value in fields.items():
        group.field(name, value)
    return group
