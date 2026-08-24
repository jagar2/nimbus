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

import contextlib
import json
import os
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from ..metadata.conventions import validate_sample_id
from .logging import get_logger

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


# --- the run archive ------------------------------------------------------


@dataclass(slots=True)
class RunArchive:
    """What one archived run produced, and the sink it wrote through.

    ``directory`` and ``archive`` are ``None`` when the caller supplied its own
    sink: it has taken over archiving, and writing to the data root as well
    would produce two copies of one acquisition in different places.
    """

    sink: Any
    run_id: str
    directory: Path | None = None
    archive: Path | None = None
    preview: Path | None = None
    #: The acquisition snapshot, attached by the experiment. Supplies the
    #: manifest's vendor, model and timestamp, so those come from the same
    #: place the archive does rather than being restated.
    snapshot: dict | None = None
    #: Set by ``offer_preview``; rendered on exit once the sink has closed.
    _preview_source: tuple[Any, float | None] | None = None
    _map_preview_source: tuple[Any, Any, float | None] | None = None
    _incomplete: bool = False

    def offer_preview(self, image: Any, pixel_size_m: float | None = None) -> None:
        """Nominate a frame for the quick-look image.

        Optional, and only the first offer is taken. A tilt series has fifty
        frames and one preview; taking the first means the file is written even
        if the run is interrupted, and means the same frame every time rather
        than whichever happened to be last.
        """
        if self._preview_source is None:
            self._preview_source = (image, pixel_size_m)

    def offer_map_preview(
        self, image: Any, cube: Any, pixel_size_m: float | None = None
    ) -> None:
        if self._map_preview_source is None:
            self._map_preview_source = (image, cube, pixel_size_m)

    def mark_incomplete(self) -> None:
        """A deliberate stop is not a finished run.

        The abort path calls this so the manifest reads complete: false even
        though the sink closes through the success path — an operator reading
        the archive later must be able to tell a full series from one that
        was stopped at step k. The exception path never needs it; run_context
        marks the sink on the way out.
        """
        self._incomplete = True
        marker = getattr(self.sink, "mark_incomplete", None)
        if marker is not None:
            marker()


@contextlib.contextmanager
def archived_run(
    experiment: str,
    *,
    sample_id: str,
    run_id: str | None = None,
    data_root: str | Path | None = None,
    sink: Any = None,
    preview: str | None = "png",
    resume_from: str | Path | None = None,
) -> "Iterator[RunArchive]":
    """Open a run directory and a sink; package and describe it on exit.

    This is what ``single_frame`` did inline. Extracted because the other four
    experiments did **none** of it: their ``sink`` defaulted to ``None`` and
    they archived nothing at all unless a caller built one by hand, so running
    ``run_point_eds`` produced objects in memory and no NXem.

    Composes with ``run_context`` rather than replacing it — that owns the run
    identity, the logging and the guaranteed ``close()``. This owns *where the
    files go*. Nest them::

        with archived_run("point_eds", sample_id=..., ) as archive:
            with run_context("point_eds", sink=archive.sink, ...) as run:
                archive.sink.append(0, payload)      # any number of events
            # run_context has closed and consolidated the store by here
        # archived_run has packaged the .nxs and written run.json by here

    Packaging deliberately happens **after** the sink closes, so it reads a
    consolidated store.

    A run that raises — ``KeyboardInterrupt`` included — is still packaged and
    still described, but as ``complete: false`` in both the manifest and the
    store's own attributes. An interrupted acquisition that leaves no
    ``run.json`` is invisible to every sweep and gallery there is, which is a
    worse outcome than a record that says plainly it did not finish. Everything
    on that path is best-effort and the original exception is re-raised
    untouched.

    Passing ``sink`` hands archiving to the caller entirely: nothing is written
    to the data root and ``directory`` comes back ``None``.

    ``resume_from`` is a path to an **existing store**. A resumed run must
    continue the directory it was interrupted in rather than open a second one
    beside it — two half-archives of one acquisition are worse than one
    complete record, and the run id has to stay the same or the resumed steps
    are attributed to a run that never happened.
    """
    from ..nxem.sink import ZarrSink
    from .sink import new_run_id

    if sink is not None:
        yield RunArchive(sink=sink, run_id=run_id or new_run_id())
        return

    if resume_from is not None:
        # The store, not the run directory — that is what read_resume_state
        # takes and what tilt_series already passes around.
        store = Path(resume_from)
        directory = store.parent
        archive = RunArchive(
            sink=ZarrSink(store, resume=True),
            run_id=run_id or "",
            directory=directory,
        )
    else:
        # Resolved before the instrument is touched: an unset data root should
        # stop a run at the start, not after an hour of acquisition.
        resolved_run_id = run_id or new_run_id()
        directory = run_directory(
            sample_id, resolved_run_id, root=data_root, create=True
        )
        archive = RunArchive(
            sink=ZarrSink(directory / STORE_NAME),
            run_id=resolved_run_id,
            directory=directory,
        )
    try:
        yield archive
    except BaseException:
        _describe_interrupted_run(
            archive,
            experiment=experiment,
            sample_id=sample_id,
            directory=directory,
            resume_from=resume_from,
            preview=preview,
        )
        raise

    from ..nxem.package import package

    package(_store_path(directory, resume_from), directory / ARCHIVE_NAME)
    archive.archive = directory / ARCHIVE_NAME

    _render_preview(archive, directory, preview)

    write_manifest(
        archive,
        experiment=experiment,
        sample_id=sample_id,
        snapshot=archive.snapshot,
        complete=False if archive._incomplete else None,
    )


def _store_path(directory: Path, resume_from: str | Path | None) -> Path:
    store_path = directory / STORE_NAME
    if not store_path.exists() and resume_from is not None:
        store_path = Path(resume_from)
    return store_path


def _render_preview(
    archive: RunArchive, directory: Path, preview: str | None
) -> None:
    if not preview:
        return

    try:
        if archive._map_preview_source is not None:
            from ..nxem.preview import write_map_preview

            image, cube, pixel_size_m = archive._map_preview_source
            archive.preview = write_map_preview(
                image,
                cube,
                directory / f"{PREVIEW_STEM}.{preview}",
                pixel_size_m=pixel_size_m,
                fmt=preview,
            )
        elif archive._preview_source is not None:
            from ..nxem.preview import write_preview

            image, pixel_size_m = archive._preview_source
            archive.preview = write_preview(
                image,
                directory / f"{PREVIEW_STEM}.{preview}",
                pixel_size_m=pixel_size_m,
                fmt=preview,
            )
    except Exception as exc:  # noqa: BLE001
        archive.preview = None
        get_logger().warning(
            "preview not written for %s: %s: %s",
            directory,
            type(exc).__name__,
            exc,
        )


def _describe_interrupted_run(
    archive: RunArchive,
    *,
    experiment: str,
    sample_id: str,
    directory: Path,
    resume_from: str | Path | None,
    preview: str | None,
) -> None:
    log = get_logger()
    archive._incomplete = True

    marker = getattr(archive.sink, "mark_incomplete", None)
    if marker is not None:
        with contextlib.suppress(Exception):
            marker()
    with contextlib.suppress(Exception):
        archive.sink.close()

    try:
        from ..nxem.package import package

        package(_store_path(directory, resume_from), directory / ARCHIVE_NAME)
        archive.archive = directory / ARCHIVE_NAME
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "interrupted run at %s could not be packaged: %s: %s",
            directory,
            type(exc).__name__,
            exc,
        )

    _render_preview(archive, directory, preview)

    try:
        write_manifest(
            archive,
            experiment=experiment,
            sample_id=sample_id,
            snapshot=archive.snapshot,
            complete=False,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "interrupted run at %s left no manifest: %s: %s",
            directory,
            type(exc).__name__,
            exc,
        )


def write_manifest(archive: RunArchive, *, experiment: str, sample_id: str,
                   snapshot: dict | None = None,
                   complete: bool | None = None) -> Path | None:
    """A small flat record beside the run, for enumeration without HDF5.

    Deliberately **not** authoritative — the ``.nxs`` holds the metadata, and
    anything here contradicting it is wrong by definition. Its job is to let a
    catalog sweep list runs, and see which completed, without opening every
    archive.
    """
    if archive.directory is None:
        return None

    # Falls back to what the sink actually wrote. An experiment may set
    # ``archive.snapshot`` explicitly, but historically only one ever did, and the
    # silent result was a manifest whose vendor, model and start time were all
    # null — readable as "an instrument nobody identified". Deriving it from
    # the store removes the step somebody has to remember.
    snapshot = snapshot or getattr(archive.sink, "first_snapshot", None) or {}
    files = {"store": STORE_NAME}
    if archive.archive is not None or (archive.directory / ARCHIVE_NAME).exists():
        files["archive"] = ARCHIVE_NAME
    if archive.preview is not None:
        files["preview"] = archive.preview.name

    if complete is None:
        complete = bool(getattr(archive.sink, "closed", False)) and not bool(
            getattr(archive.sink, "_failed", False)
        )

    payload = {
        "run_id": archive.run_id,
        "sample_id": sample_id,
        "experiment": experiment,
        "started_utc": snapshot.get("timestamp_utc"),
        "vendor": snapshot.get("vendor"),
        "instrument_model": snapshot.get("instrument_model"),
        # Mirrored from the snapshot, like vendor and model above — the
        # authoritative copy is entry/experiment_description in the .nxs. It is
        # here because "which of these forty runs was the good one" is a
        # question asked against a directory listing, not against HDF5.
        "note": snapshot.get("note"),
        "files": files,
        # Mirrors the store's own flag, so an interrupted run is visible from a
        # directory listing rather than only from inside the Zarr attributes.
        "complete": bool(complete),
    }
    path = archive.directory / MANIFEST_NAME
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def warn_save_dir_deprecated(experiment: str) -> None:
    """Announce that ``save_dir`` is superseded, once per run.

    It writes a quantem ``.zip`` and predates the NXem work. Since 2026-08-19
    every experiment archives by default, so ``save_dir`` is a second and
    weaker output path: no instrument state beyond what quantem's metadata
    dictionary holds, no sample identity usable as a catalog key, no
    conventions block, and nothing a NeXus reader can open.

    Kept working rather than removed in the experiments that shipped with it
    — something outside this repository may depend on it, and the cost of
    keeping it is one warning. Experiments that adopted archiving later
    (``tracked_tilt_series``) never expose ``save_dir`` at all. Emitted from the
    experiment entry point rather than at each write, so a particle loop over
    two hundred particles says this once.
    """
    warnings.warn(
        f"save_dir is deprecated in {experiment} and will be removed. Every "
        "experiment now archives to NIMBUS_DATA_ROOT as NXem by default — a "
        "Zarr working store, a packaged .nxs, a preview and a manifest. The "
        "quantem .zip that save_dir writes carries no sample identity, no "
        "conventions block and no per-event instrument state, so it cannot be "
        "deposited in a catalog or read by a NeXus tool. Drop save_dir, or "
        "pass data_root= to choose where the archive goes.",
        DeprecationWarning,
        stacklevel=3,
    )
