"""Where a run's files go on disk.

Two things are decided here and nowhere else: the root, which is a site fact,
and the layout beneath it, which is a package convention.

**The root comes from the environment and has no default.** Same rule as
``microscopes/transport.py::resolve_host`` and
``catalog/config.py::PAT_ENV_VAR``: no path is correct at more than one
installation, and a wrong-but-plausible default is worse than a refusal —
data written somewhere nobody looks is the storage equivalent of connecting to
the wrong instrument, in that it looks like success until someone goes looking.

**The layout is sample first**::

    <root>/<sample_id>/<run_id>/
                       ├── store.zarr/        working store, resumable
                       ├── acquisition.nxs    the archive
                       └── run.json           enumerable without opening HDF5

Chosen because a catalog record links an acquisition to a *sample*, so a later
deposition sweep walks samples and then runs. Chronology is not lost: run
identifiers are timestamped and lexically sortable
(``runs/sink.py::new_run_id``), so sorting a sample's runs by name sorts them
by time.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..metadata.conventions import validate_sample_id

#: Environment variable holding the root directory for acquired data.
DATA_ROOT_ENV_VAR = "NIMBUS_DATA_ROOT"

#: Names of the artifacts inside a run directory. Referenced rather than
#: repeated so the manifest, the writer and any future sweep agree.
STORE_NAME = "store.zarr"
ARCHIVE_NAME = "acquisition.nxs"
MANIFEST_NAME = "run.json"

#: Stem of the quick-look image; the extension follows the chosen format.
PREVIEW_STEM = "preview"


def resolve_data_root(root: str | Path | None = None) -> Path:
    """The directory acquired data is written under, explicit or from the
    environment.

    Raises rather than falling back. A default here would put a run somewhere
    the operator did not choose — and unlike a wrong microscope address, which
    fails immediately, a wrong data root succeeds and is discovered only when
    someone cannot find the data.
    """
    if root:
        return Path(root).expanduser()

    value = os.environ.get(DATA_ROOT_ENV_VAR)
    if not value:
        raise RuntimeError(
            f"No data root given and {DATA_ROOT_ENV_VAR} is not set. Pass "
            f"root= explicitly, or set {DATA_ROOT_ENV_VAR} to the directory "
            "acquired data should be written under. There is no default: no "
            "path is correct at more than one installation, and writing to a "
            "guessed location succeeds silently."
        )
    return Path(value).expanduser()


def run_directory(
    sample_id: str,
    run_id: str,
    *,
    root: str | Path | None = None,
    create: bool = False,
) -> Path:
    """``<root>/<sample_id>/<run_id>/`` for one acquisition.

    ``sample_id`` is validated **before** it becomes a path component. The
    identifier rule (``^[a-z0-9-_]+$``, enforced in ``metadata/conventions``)
    already excludes separators, dots and traversal, so validating here means
    the filesystem never sees a name the catalog would refuse — and the two
    cannot drift, because this calls the same function the archive does.

    ``run_id`` is not validated: it is minted by ``new_run_id`` rather than
    supplied by a user, so it is checked for shape instead — a caller passing
    something path-like is a programming error worth failing on loudly.
    """
    validate_sample_id(sample_id)

    if not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        raise ValueError(
            f"run_id {run_id!r} is not usable as a directory name. Run "
            "identifiers come from runs.sink.new_run_id(); a path-like value "
            "here means one was constructed by hand."
        )

    directory = resolve_data_root(root) / sample_id / run_id
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory
