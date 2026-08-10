"""A Zarr working store behind the Phase 2A sink protocol.

``open`` writes the session-invariant part of the tree; each ``append`` adds one
event group; ``close`` consolidates. Teardown already guarantees ``close``, so a
run that dies leaves a store whose completed steps are intact — the reason the
seam landed before the writer.

**The store outlives the run**, so it must be self-describing: the snapshot goes
into its attributes at acquire time, not only into the packaged file. A store
retained for months and then found next to no ``.nxs`` should still say what
instrument wrote it, under which conventions, and what it could not measure.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .build import build_nxem_tree
from .tree import Group
from .zarr_store import STORE_ATTRS, consolidate, _write_group


class ZarrSink:
    """Writes an NXem-layout Zarr store, one event group per acquisition."""

    def __init__(self, store_dir: str | Path):
        self.path = Path(store_dir)
        self.run_id: str | None = None
        self.snapshot: dict[str, Any] | None = None
        self.steps_written = 0
        self.closed = False
        self._root: Any = None

    # --- protocol -------------------------------------------------------

    def open(self, run_id: str, snapshot: dict[str, Any]) -> None:
        import zarr

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.snapshot = snapshot
        self.steps_written = 0
        self.closed = False

        self._root = zarr.open_group(str(self.path), mode="w")
        for key, value in STORE_ATTRS.items():
            self._root.attrs[key] = value
        self._root.attrs["run_id"] = run_id

        # The static half of the tree, written once. Built through the same IR
        # the HDF5 writer uses, so the two containers cannot describe the
        # instrument differently.
        static = build_nxem_tree(snapshot or {})
        entry = static.get("/entry")
        if isinstance(entry, Group):
            _write_group(self._root.create_group("entry"), entry)

    def append(self, step_index: int, payload: dict[str, Any]) -> None:
        if self.closed:
            raise RuntimeError("append() after close() — the run is finished")
        if self._root is None:
            raise RuntimeError("append() before open()")

        # Per-step snapshot when the caller supplied one, so an event group
        # describes the instrument at *its* moment rather than the run's start.
        step_snapshot = payload.get("metadata") or self.snapshot or {}
        step_tree = build_nxem_tree(
            step_snapshot,
            haadf=payload.get("_haadf"),
            eds_spectrum=payload.get("_eds"),
            eds_cube=payload.get("_eds_map"),
            diffraction=payload.get("_diffraction"),
        )
        event = step_tree.get("/entry/measurement/event")
        if not isinstance(event, Group):
            return

        events = self._root.require_group("entry/measurement/events")
        _write_group(events.create_group(f"event_{step_index:05d}"), event)
        self.steps_written += 1

    def close(self) -> None:
        """Finish the run and consolidate — the only place consolidation happens.

        Guarded so a double close, which teardown can produce when a run fails
        during its own cleanup, does not raise.
        """
        if self.closed or self._root is None:
            self.closed = True
            return
        self._root.attrs["steps"] = self.steps_written
        self._root.attrs["complete"] = True
        consolidate(self.path)
        self.closed = True
