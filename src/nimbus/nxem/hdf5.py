"""Tree IR -> a NeXus HDF5 file.

The canonical, validated artifact. HDF5 rather than Zarr because there is no
ratified NeXus-Zarr specification and ``pynxtools`` validates HDF5 only — a
NeXus-Zarr store would be unvalidatable, which removes the reason NeXus was
chosen over a homegrown schema. The Zarr store is the working copy during a
run; this is what outlives it.

Deliberately small. Everything about *what* an NXem file contains lives in
``build.py``; this only knows how to put a tree on disk.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .tree import Field, Group


def _write_attrs(target: Any, attrs: dict[str, Any]) -> None:
    import numpy as np

    for key, value in attrs.items():
        if value is None:
            continue
        # ``@AXISNAME_indices`` is NX_UINT, and the validator checks the stored
        # dtype rather than the value — a Python int lands as int64 and is
        # rejected.
        #
        # The tree already builds these as np.uint32, so the direct
        # build -> write_nxs path was always correct and every test of it
        # passed. **The Zarr round trip is what loses it**: Zarr attributes are
        # JSON, so uint32 serialises to a plain number and reads back as int.
        # Every archive produced through the sink — which is every real
        # acquisition — therefore failed validation on a field the unit tests
        # proved correct.
        #
        # Coerced here rather than on the way out of Zarr because this is the
        # writer that has to satisfy the NXDL, so no future path can bypass it.
        if key.endswith("_indices"):
            value = np.uint32(value) if np.isscalar(value) else np.asarray(
                value, dtype=np.uint32
            )
        target.attrs[key] = value


def _h5_value(value: Any) -> Any:
    """Convert a value into something ``h5py`` will accept.

    Fixed-width unicode arrays — what numpy produces from a list of strings,
    e.g. the null-field list in the nimbus collection — have no HDF5 type and
    raise ``No conversion path for dtype``. They become variable-length UTF-8,
    which is what NeXus uses for character data anyway.
    """
    import h5py
    import numpy as np

    array = value
    if isinstance(value, (list, tuple)) and value and isinstance(value[0], str):
        array = np.asarray(value)
    if isinstance(array, np.ndarray) and array.dtype.kind in ("U", "O"):
        return array.astype(h5py.string_dtype(encoding="utf-8"))
    return value


def _write_group(h5group: Any, group: Group) -> None:
    h5group.attrs["NX_class"] = group.nx_class
    _write_attrs(h5group, group.attrs)

    for name, node in group.children.items():
        if isinstance(node, Group):
            _write_group(h5group.create_group(name), node)
        elif isinstance(node, Field):
            dataset = h5group.create_dataset(name, data=_h5_value(node.value))
            _write_attrs(dataset, node.all_attrs())


def write_nxs(tree: Group, path: str | Path) -> Path:
    """Write *tree* to ``path`` as a NeXus HDF5 file.

    Overwrites rather than appends. Packaging must be idempotent and
    re-runnable so a run can be repackaged after a schema fix without
    re-acquiring, and an append mode would quietly accumulate two versions of
    the same entry instead.
    """
    import h5py

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(destination, "w") as handle:
        handle.attrs["NX_class"] = tree.nx_class
        _write_attrs(handle, tree.attrs)
        for name, node in tree.children.items():
            if isinstance(node, Group):
                _write_group(handle.create_group(name), node)
            elif isinstance(node, Field):
                dataset = handle.create_dataset(name, data=_h5_value(node.value))
                _write_attrs(dataset, node.all_attrs())
    return destination


def validate(path: str | Path, *, executable: str | None = None) -> tuple[bool, str]:
    """Run ``pynx validate`` and say whether the file is valid.

    **The exit code is unusable.** Measured in the Phase 0 spike: the validator
    returns 0 even while printing "is NOT valid according to the NXem
    application definition". Anything trusting the return code passes on broken
    files, so this parses the output instead.

    Returns ``(is_valid, report)``. Raises ``FileNotFoundError`` when
    ``pynxtools`` is not installed — an optional extra, never core.
    """
    import shutil
    import subprocess
    import sys
    from pathlib import Path as _Path

    # Look beside the running interpreter before falling back to PATH: if this
    # process is on a Python that has pynxtools installed, that environment's
    # pynx is the right one, and a venv's bin directory is frequently not on
    # PATH even when its interpreter is the one executing.
    binary = executable
    if binary is None:
        candidate = _Path(sys.executable).parent / "pynx"
        binary = str(candidate) if candidate.exists() else shutil.which("pynx")
    if binary is None:
        raise FileNotFoundError(
            "pynx not found. Validation needs the optional extra: "
            "pip install 'pynxtools==0.15.0' (bare — never pynxtools[em], "
            "whose pyxem dependency pins zarr<3 and breaks the working store)."
        )

    result = subprocess.run(
        [binary, "validate", str(path)], capture_output=True, text=True
    )
    report = result.stdout + result.stderr
    invalid = "is NOT valid" in report
    return (not invalid), report


def validation_findings(report: str) -> list[str]:
    """The validator's complaints, one per line, deprecation noise removed."""
    keep = []
    for line in report.splitlines():
        text = line.strip()
        if not text or "DeprecationWarning" in text:
            continue
        if text.startswith(("WARNING:", "ERROR:")):
            keep.append(text)
    return keep
