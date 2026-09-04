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


#: Above this, an array is chunked and compressed and copied in blocks rather
#: than handed to h5py whole.
#:
#: 100 MB is chosen so nothing nimbus writes today crosses it — a 512x512 int32
#: HAADF frame is 1 MB, a 4000-channel spectrum is 16 KB — and so the cost of
#: chunking is only paid where it buys something. Below it, files stay
#: contiguous and byte-comparable with what earlier nimbus produced.
LARGE_ARRAY_BYTES: int = 100 * 1024 * 1024

#: How much of a large array to hold at once while copying.
#:
#: Not a RAM limit for the process, a limit for ONE block: the point of the
#: exercise is that peak usage is a property of this constant rather than of the
#: dataset. Large enough that a 34 GB copy is not tens of thousands of tiny
#: writes, small enough to be unremarkable on a control PC.
COPY_BUFFER_BYTES: int = 128 * 1024 * 1024

#: Total bytes above which packaging says what it is doing. A silent
#: multi-minute operation is indistinguishable from a hang; a silent fast one is
#: what every test and script expects.
PROGRESS_BYTES: int = 512 * 1024 * 1024


def _is_lazy(value: Any) -> bool:
    """True for an array-like that has NOT been read into memory.

    Duck-typed on ``shape``/``dtype`` rather than importing zarr: this module
    knows how to put a tree on disk and should not acquire a dependency on
    where the tree came from. Anything offering a shape, a dtype and slicing
    can be streamed, which is also what makes the refuses-to-materialise test
    possible.
    """
    import numpy as np

    if isinstance(value, np.ndarray):
        return False
    return hasattr(value, "shape") and hasattr(value, "dtype")


def _nbytes(value: Any) -> int:
    """Size of an array-like without reading it."""
    import numpy as np

    declared = getattr(value, "nbytes", None)
    if isinstance(declared, int):
        return declared
    shape = getattr(value, "shape", ()) or ()
    count = 1
    for axis in shape:
        count *= int(axis)
    return count * np.dtype(value.dtype).itemsize


def _h5_chunks(value: Any) -> tuple[int, ...] | None:
    """Mirror the source's chunking, so the copy is a copy and not a rechunk.

    The sink already chose these per modality — a frame or spectrum whole, and
    a 4-D array at one detector frame per scan position. Re-deciding here would
    make packaging a full rechunk, which the sink's chunking rule exists to
    avoid.
    """
    chunks = getattr(value, "chunks", None)
    if not chunks:
        return None
    shape = tuple(int(s) for s in value.shape)
    # A chunk may not exceed the shape on any axis, and HDF5 rejects zero.
    return tuple(
        max(1, min(int(c), int(s))) for c, s in zip(tuple(chunks), shape)
    )


def _blocks(value: Any) -> Any:
    """``(start, stop)`` along axis 0, each at most ``COPY_BUFFER_BYTES``.

    Always at least one index wide: a single 4-D scan row can exceed the buffer
    on its own, and refusing to make progress would be worse than one large
    block.
    """
    import numpy as np

    length = int(value.shape[0]) if value.shape else 0
    if length == 0:
        return
    row = max(1, _nbytes(value) // length)
    step = max(1, int(COPY_BUFFER_BYTES // row))
    for start in range(0, length, step):
        yield start, min(start + step, length)


def _tree_bytes(group: Group) -> int:
    """Total array bytes in a tree, without reading anything."""
    total = 0
    for node in group.children.values():
        if isinstance(node, Group):
            total += _tree_bytes(node)
        elif isinstance(node, Field) and _is_lazy(node.value):
            total += _nbytes(node.value)
    return total


def _write_dataset(h5group: Any, name: str, node: Field) -> Any:
    """Create one dataset, streaming it if it is large and not yet in memory."""
    value = node.value

    if _is_lazy(value) and _nbytes(value) > LARGE_ARRAY_BYTES:
        # gzip, not blosc/zstd: every HDF5 reader has it without a plugin, and
        # an archive that needs one installed is a weaker archival artifact —
        # which is the reason NeXus/HDF5 is the permanent form and the Zarr
        # store is not.
        dataset = h5group.create_dataset(
            name,
            shape=tuple(int(s) for s in value.shape),
            dtype=value.dtype,
            chunks=_h5_chunks(value),
            compression="gzip",
            compression_opts=4,
        )
        for start, stop in _blocks(value):
            # The ONLY place a large array is in memory, one block at a time.
            dataset[start:stop] = value[start:stop]
        return dataset

    if _is_lazy(value):
        # Small and lazy: read it, then take the ordinary path so string
        # handling and dtype coercion stay in one place.
        import numpy as np

        value = np.asarray(value[...])

    return h5group.create_dataset(name, data=_h5_value(value))


def _write_group(h5group: Any, group: Group) -> None:
    h5group.attrs["NX_class"] = group.nx_class
    _write_attrs(h5group, group.attrs)

    for name, node in group.children.items():
        if isinstance(node, Group):
            _write_group(h5group.create_group(name), node)
        elif isinstance(node, Field):
            _write_attrs(_write_dataset(h5group, name, node), node.all_attrs())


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

    total = _tree_bytes(tree)
    if total > PROGRESS_BYTES:
        print(f"[nimbus] packaging {total / 1e9:.1f} GB")

    # Written beside the target and renamed on success. **A partially written
    # HDF5 file can be unreadable in its entirety**, so one appearing under the
    # archive's own name is worse than no file at all — the same reason a
    # crashed run marks itself incomplete rather than looking finished. A rename
    # within a directory is atomic on every filesystem nimbus runs on.
    partial = destination.with_name(destination.name + ".partial")
    try:
        with h5py.File(partial, "w") as handle:
            handle.attrs["NX_class"] = tree.nx_class
            _write_attrs(handle, tree.attrs)
            for name, node in tree.children.items():
                if isinstance(node, Group):
                    _write_group(handle.create_group(name), node)
                elif isinstance(node, Field):
                    _write_attrs(
                        _write_dataset(handle, name, node), node.all_attrs()
                    )
    except BaseException:
        # BaseException, not Exception: a KeyboardInterrupt during a
        # multi-minute copy is the likeliest interruption there is, and it must
        # not leave a partial file behind either.
        partial.unlink(missing_ok=True)
        raise

    partial.replace(destination)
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
