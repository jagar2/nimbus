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

    <root>/[<operator>/]<sample_id>/<run_id>/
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
from ..metadata.operator import operator_directory
from .placement import _manifest_place, _placement, _was_deposited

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

    # Per-user when a token is configured, flat when it is not. Separate
    # directories are what make filesystem permissions possible — chmod 700 on
    # your own is enforcement that holds when the catalog is down or somebody
    # bypasses nimbus entirely — and they turn "delete my data" into removing
    # one folder rather than picking runs out of shared sample directories.
    #
    # Mixed layouts are expected and fine: runs from before this stay where
    # they are, nothing enumerates the root, and both `nimbus deposit` and
    # resume take explicit paths.
    base = resolve_data_root(root)
    user = operator_directory()
    if user:
        base = base / user
    directory = base / sample_id / run_id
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
    #: Outcome of catalog deposition: ``{"identifier": ..., "error": ...}``, or
    #: ``None`` when no catalog is configured. Recorded rather than raised so a
    #: failed deposit is visible without having cost the acquisition.
    deposit: dict[str, Any] | None = None
    #: The acquisition snapshot, attached by the experiment. Supplies the
    #: manifest's vendor, model and timestamp, so those come from the same
    #: place the archive does rather than being restated.
    snapshot: dict | None = None
    #: With personal sign-in on (``catalog/backends/dataerai_personal.py``):
    #: who was logged in when the run began and the Dataerai project they had
    #: picked, as the manifest records them (``acquired_by``, ``dataerai``).
    #: ``None`` otherwise, and then the manifest holds neither.
    placement: dict[str, Any] | None = None
    #: The manifest a resumed run found in its directory, as it was read
    #: when the run was resumed; ``None`` for a new run, or where there was
    #: none; ``_UNREADABLE`` where there was one that could not be read.
    _resumed_manifest: dict[str, Any] | None = None
    #: Set by ``offer_preview``; rendered on exit once the sink has closed.
    _preview_source: tuple[Any, float | None, Any, Any, Any] | None = None

    def offer_preview(
        self,
        image: Any,
        pixel_size_m: float | None = None,
        *,
        region_px: tuple[int, int, int, int] | None = None,
        point_px: tuple[int, int] | None = None,
        points_px: Any = None,
    ) -> None:
        """Nominate a frame for the quick-look image.

        Optional, and only the first offer is taken. A tilt series has fifty
        frames and one preview; taking the first means the file is written even
        if the run is interrupted, and means the same frame every time rather
        than whichever happened to be last.

        ``region_px`` and ``point_px`` mark where on this frame the measurement
        was taken — a box for a spectrum image, a crosshair for a point
        spectrum. A survey with no marker records the area but not the place,
        which is the thing an operator actually wants to know later.

        ``points_px`` is the many-places case: one marker per measurement, for
        a loop that visited several. They are numbered in the order given.
        """
        if self._preview_source is None:
            self._preview_source = (
                image, pixel_size_m, region_px, point_px, points_px,
            )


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
    consolidated store. ``run_context`` closes and consolidates on the failure
    path too, so this holds for a run that raised.

    **A refused run is not a run.** When another client holds the run lock
    (``InstrumentBusyError``) before any step was written, nothing is packaged,
    previewed, deposited or described: the directory keeps only its working
    store, marked incomplete. The refusal itself is reported to whoever asked,
    which is where it belongs.

    **A run that raised is still archived, and says so.** This reverses an
    earlier decision — that a failed run should leave no ``.nxs`` "implying it
    succeeded" — which was right only because completeness did not survive
    packaging: ``read_store`` dropped the store's ``complete`` attribute, so
    every archive looked finished. Now that it travels into ``entry/nimbus``,
    refusing to package costs the data and buys nothing. An interrupted run
    previously left only the working store, which is not deposited, not
    NXem-validatable and unreadable by every NeXus tool — so a crash at
    particle 28 of 30 discarded all 28.

    Passing ``sink`` hands archiving to the caller entirely: nothing is written
    to the data root and ``directory`` comes back ``None``.

    ``resume_from`` is a path to an **existing store**. A resumed run must
    continue the directory it was interrupted in rather than open a second one
    beside it — two half-archives of one acquisition are worse than one
    complete record, and the run id has to stay the same or the resumed steps
    are attributed to a run that never happened.
    """
    from ..microscopes.tfs.transport import InstrumentBusyError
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
    # Taken as the run begins and not at its end: a booking may run out
    # during a long acquisition, and the run still belongs to whoever began
    # it, in the project they had picked.
    archive.placement = _placement_now()
    if resume_from is not None:
        # A resumed run is the run that was begun: it belongs to whoever
        # began it and where its manifest says, not to whoever resumes it.
        archive._resumed_manifest, archive.placement = _placement_of_resumed(
            directory, archive.placement)
    refused = False
    try:
        yield archive
    except InstrumentBusyError:
        # Another client holds the run lock and nothing was recorded: the
        # instrument was never touched, so there is no acquisition to archive.
        # Packaging and depositing it would put a record of a run that did not
        # happen into the catalog. A lock lost after steps were written is an
        # interrupted run, and takes the ordinary path below.
        refused = getattr(archive.sink, "steps_written", None) == 0
        raise
    finally:
        if not refused:
            _finish_run(
                archive,
                directory=directory,
                experiment=experiment,
                sample_id=sample_id,
                preview=preview,
                resume_from=resume_from,
            )


def _placement_now() -> dict[str, Any] | None:
    """Whom a run beginning now belongs to and where, with personal sign-in on; else ``None``.

    Read from the environment first, so a site that has not turned personal
    sign-in on imports nothing and does nothing here. **Never raises**: this
    is bookkeeping, and bookkeeping does not stop an acquisition.
    """
    if os.environ.get("NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN", "") in ("", "0"):
        return None
    try:
        from ..catalog.backends import dataerai_personal

        return dataerai_personal.placement_now()
    except Exception as exc:  # noqa: BLE001 - bookkeeping never fails a run
        # Nor does saying so: where warnings are made errors (-W error) the
        # warning itself would be raised into the run that is beginning.
        with contextlib.suppress(Exception):
            warnings.warn(
                "could not record whom this run belongs to for its deposit "
                f"({type(exc).__name__}); the run goes on, and nimbus deposit will ask the "
                "session.", RuntimeWarning, stacklevel=3)
        return None


#: What ``_placement_of_resumed`` gives for a manifest that is there and
#: cannot be read. Known by being this very object.
_UNREADABLE: dict[str, Any] = {}


def _placement_of_resumed(
    directory: Path, now: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The manifest a resumed run already has, and whom the run belongs to and where by it.

    Until 2026-12-10 a resumed run took the place of whoever resumed it:
    the manifest in its directory was never read, so a run begun for one
    project and resumed by a person logged in for another was deposited a
    second time, there, and its manifest then named the second place.

    What the manifest records of the run is what the run has, not ``now``
    (the session of whoever resumes): ``acquired_by``, and the Dataerai
    place, which is its ``dataerai`` or else where its own deposit says the
    record was made.
    Of ``now``, only the place is taken, and only where the manifest
    names none **and no record of the run was made before**: the run then
    goes where whoever resumes it is logged in for, as ``nimbus deposit``
    would send it, and the manifest says so from then on. A run deposited
    before whose manifest names no place gets none here (its deposit is
    refused, ``_refusal_of_resumed``, and the manifest must not come to
    name a place the record is not in); and whoever resumes a run did not
    begin it, so ``acquired_by`` is the manifest's or nobody's. Read
    whatever the mode, so a manifest that names a place keeps it when the
    run is resumed with personal sign-in off. **Never raises**: a manifest
    that is missing is no manifest, and the acquisition goes on.

    **A manifest that is there and cannot be read** (not JSON, or not an
    object) gives ``_UNREADABLE`` and no placement at all, not ``now``:
    what it said of where the run belongs, and whether the run was
    deposited before, is not known, so the place of whoever resumes it is
    not taken in its stead, and the run's own deposit is withheld
    (``_refusal_of_resumed``). Until 2026-12-10 such a run went on as one
    with no manifest, and was deposited where whoever resumed it was logged
    in for. The acquisition goes on all the same.
    """
    try:
        manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise TypeError("the manifest is not a JSON object")
        kept: dict[str, Any] = {}
        if isinstance(manifest.get("acquired_by"), str):
            kept["acquired_by"] = manifest["acquired_by"]
        place = _manifest_place(manifest)
        if place is None and not _was_deposited(manifest):
            place = (now or {}).get("dataerai")
        if place is not None:
            kept["dataerai"] = place
    except FileNotFoundError:
        return None, now
    except Exception as exc:  # noqa: BLE001 - bookkeeping never fails a run
        with contextlib.suppress(Exception):  # nor does saying so, under -W error
            warnings.warn(
                "could not read the manifest of the run being resumed "
                f"({type(exc).__name__}); the run goes on, and what that manifest said of "
                "where the run belongs is not known: a deposit into Dataerai at the end "
                "of this run is withheld.",
                RuntimeWarning, stacklevel=3)
        return _UNREADABLE, None
    return manifest, kept or None


def _refusal_of_resumed(archive: RunArchive) -> str | None:
    """Why a resumed run is not deposited by its own teardown; ``None`` where it may be, and for a new run.

    The rule of ``nimbus deposit`` (``tools/deposit.py``), asked of the
    manifest the run had when it was resumed: **a run already deposited
    somewhere is not deposited somewhere else.** With personal sign-in off,
    a manifest that names another Dataerai place than the PC-wide one; with
    it on, a manifest whose run was deposited and does not say into which
    project. A place the manifest does name is where the deposit goes
    (``archive.placement``), and that is no refusal.

    Asked of the manifest and the configuration alone (``say=None``): the
    session is not read here, nobody is signed out and no lock is waited
    for; the deposit itself does what it needs of those.

    **A manifest that could not be read** (``_UNREADABLE``) is a refusal
    where the catalogue is Dataerai: the run may have been deposited
    before, into a place only that manifest named. Kadi has one place and
    ``upsert`` finds the record by the run, so nothing is withheld there.
    """
    manifest = archive._resumed_manifest
    if not isinstance(manifest, dict):
        return None
    try:
        if manifest is _UNREADABLE:
            from ..catalog import CatalogConfig

            config = CatalogConfig.from_env()
            if config is None or config.backend != "dataerai":
                return None
            return (
                f"the {MANIFEST_NAME} of this run could not be read when the run was "
                "resumed, so where the run belongs in Dataerai, and whether it was "
                "deposited before, is not known. nimbus does not deposit a run a second "
                "time somewhere else, so the run's own deposit was withheld. Look for the "
                "run in Dataerai first. If it is in no project, nimbus deposit <run> "
                "deposits it; if it is in one, deposit it from a session (or a PC) of "
                "that project. Nothing was sent.")
        return _placement(manifest, say=None)[1]
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return None


@contextlib.contextmanager
def _teardown_step(what: str) -> "Iterator[None]":
    """Run one teardown step; warn instead of raising if it fails.

    **Nothing here may raise.** The teardown runs in a ``finally``, so an
    exception from it would *replace* the acquisition's — the operator would be
    told the preview failed when what actually happened is that the detector
    dropped out an hour in. ``BaseException`` rather than ``Exception`` so a
    second Ctrl-C during teardown cannot do it either.

    Steps are guarded one at a time so they stay independent: a preview that
    fails must not cost the manifest, which is what records the run happened
    at all.
    """
    try:
        yield
    except BaseException as exc:  # noqa: BLE001 - teardown must not mask the run
        # Neutral about how the run ended: this fires on the failure path too,
        # where "the run finished" would be a second false statement on top of
        # whatever actually went wrong.
        warnings.warn(
            f"the run ended and {what} failed: {type(exc).__name__}: {exc}",
            RuntimeWarning,
            stacklevel=3,
        )


def _finish_run(
    archive: RunArchive,
    *,
    directory: Path,
    experiment: str,
    sample_id: str,
    preview: str | None,
    resume_from: str | Path | None,
) -> None:
    """Package, preview, deposit and describe a run — finished or not."""
    from ..nxem.package import package

    store_path = directory / STORE_NAME
    if not store_path.exists() and resume_from is not None:
        store_path = Path(resume_from)

    with _teardown_step("packaging the .nxs"):
        package(store_path, directory / ARCHIVE_NAME)
        archive.archive = directory / ARCHIVE_NAME

    if preview and archive._preview_source is not None:
        with _teardown_step("writing the preview"):
            from ..nxem.preview import write_preview

            image, pixel_size_m, region_px, point_px, points_px = (
                archive._preview_source
            )
            archive.preview = write_preview(
                image,
                directory / f"{PREVIEW_STEM}.{preview}",
                pixel_size_m=pixel_size_m,
                fmt=preview,
                region_px=region_px,
                points_px=points_px,
                point_px=point_px,
            )

    # Deposited even when the run failed, and marked incomplete rather than
    # withheld. Data that exists but which the catalog has never heard of is
    # worse than a record that says plainly it is partial; ``upsert`` is
    # idempotent on run id, so resuming and re-depositing replaces this record
    # rather than adding a second one for the same acquisition.
    with _teardown_step("depositing into the catalog"):
        refusal = _refusal_of_resumed(archive)
        # The record a resumed run's manifest says was made before still
        # exists, whatever this deposit comes to: an outcome that fails
        # keeps naming it, or the manifest would forget the run was ever
        # deposited, and `nimbus deposit` reads that.
        before = (archive._resumed_manifest or {}).get("deposit")
        made_before = before.get("identifier") if isinstance(before, dict) else None
        if refusal is not None:
            # The manifest records why.
            archive.deposit = _deposit_failed(
                directory, NotDepositedElsewhere(refusal), identifier=made_before)
        else:
            try:
                archive.deposit = deposit_run(
                    directory, sample_id=sample_id, run_id=archive.run_id,
                    experiment=experiment,
                    **({"placement": archive.placement}
                       if archive.placement is not None else {}),
                )
            except BaseException as exc:
                # Told to end in the middle of it (every other failure is
                # returned): the record it had made by then, or the one
                # made before, is recorded all the same.
                kept = getattr(exc, "nimbus_deposit", None)
                if isinstance(kept, dict):
                    archive.deposit = kept
                elif made_before:
                    archive.deposit = {"identifier": made_before,
                                       "error": f"{type(exc).__name__}: {exc}"}
                raise
            finally:
                held = archive.deposit
                if (made_before and isinstance(held, dict) and held.get("error")
                        and not held.get("identifier")):
                    held["identifier"] = made_before

    # Last, and separately guarded: the manifest is how a run is found without
    # opening HDF5, so it is the one thing worth writing even if everything
    # above went wrong.
    with _teardown_step("writing the manifest"):
        write_manifest(
            archive,
            experiment=experiment,
            sample_id=sample_id,
            snapshot=archive.snapshot,
        )


def deposit_run(
    directory: Path,
    *,
    sample_id: str,
    run_id: str,
    experiment: str | None = None,
    backend: Any = None,
    placement: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Deposit a finished run into the catalog. ``None`` when none is configured.

    **Off unless configured, and that is not a flag.** A lab with no catalog
    runs acquisitions, gets archives, and is never asked about something it
    does not have — the same shape as ``resolve_data_root``, which raises only
    when a path is actually needed.

    **A failed deposit never costs the acquisition.** The ``.nxs`` is already
    on disk by the time this runs; a network blip, an expired token or a
    catalog in maintenance must not turn a completed run into a failed one. So
    everything here is caught, reported in the return value, and written into
    the manifest — and ``nimbus deposit`` can redo it later, safely, because
    ``upsert`` is idempotent.

    The record is rebuilt from the store rather than held in memory, which is
    what makes that retry possible at all: the same function serves the run's
    own teardown and a deposit weeks afterwards.

    **A configuration fault is a failed deposit, recorded like any other.** A
    backend nimbus does not know, or a Dataerai setting that is wrong, is
    found before anything is sent and returned as the error, naming the
    variable — never raised into a run's teardown, and never answered by
    sending the run to the other catalogue.

    **The experiment travels with the record.** ``experiment`` is the name
    the run was made by (the manifest's, for ``nimbus deposit``), and
    ``None`` where the caller does not know it. Dataerai types a record by
    it (``stem_imaging`` for ``single_frame``, ``experiment`` for none);
    Kadi ignores it, so a Kadi deposit sends what it always sent.

    **A size threshold is consulted for Dataerai only.** Where
    ``NIMBUS_CATALOG_UPLOAD_MAX_BYTES`` is set, a payload at or above it is
    referenced in the record (its path, size and SHA-256) rather than
    uploaded; unset, every payload is uploaded (REQ-0001, D6 and Q22). Kadi
    reads the variable and has never acted on it here, and a Kadi
    deployment must behave exactly as it did before Dataerai existed, so its
    deposit is left as it was: that a Kadi site's threshold starts to take
    effect is a change for that site to ask for, not a side effect of this
    one. A backend handed in by the caller is given no threshold either:
    there is no configuration to read one from.

    **With personal sign-in on, the deposit is the logged-in person's, into
    the run's project** (``catalog/backends/dataerai_personal.py``; the
    developer's decisions D15 to D17 of 2026-12-10). ``placement`` is what
    the run's manifest records of whom it belongs to and where
    (``acquired_by``, ``dataerai``), or what the run recorded as it began;
    without it the session's project is used. Nobody logged in, an ended
    session, no sign-in of the person's own, or one that is another
    account's is a failed deposit like any other: nothing is sent, the run
    stays archived, and the error says what to run. The outcome then also
    says who deposited and where (``deposited_by``, ``dataerai``).
    """
    threshold = None
    person = None
    if backend is None:
        from ..catalog import CatalogConfig, CatalogConfigError, backend_for

        try:
            config = CatalogConfig.from_env()
        except CatalogConfigError as exc:
            return _deposit_failed(directory, exc)
        if config is None:
            return None
        try:
            if config.backend == "dataerai" and config.dataerai_personal:
                from ..catalog.backends import dataerai_personal

                person = dataerai_personal.person_for(config, placement)
                backend = dataerai_personal.backend(config, person=person)
            else:
                backend = backend_for(config)
        except Exception as exc:  # noqa: BLE001 - a deposit may not fail a run
            return _deposit_failed(directory, exc)
        if config.backend == "dataerai":
            threshold = config

    from ..catalog import record_from_tree
    from ..nxem.package import read_store

    def attach(identifier: str, path: Path) -> None:
        # Only a payload the threshold sends elsewhere is attached with
        # ``external``, so a backend that has none (or a caller's double) is
        # called exactly as before. The reference names the file by its
        # absolute path: a relative one would mean nothing to whoever reads
        # the record from another directory, let alone another machine.
        if threshold is not None and threshold.is_external(path.stat().st_size):
            backend.attach(identifier, str(path.resolve()), external=True)
        else:
            backend.attach(identifier, str(path))

    store_path = directory / STORE_NAME
    #: Known from the moment ``upsert`` has returned: the record exists
    #: then, whatever fails after.
    identifier: str | None = None

    def failed(exc: BaseException) -> dict[str, Any]:
        # A record made in Dataerai is named in the outcome whatever failed
        # after it, **in either mode**: with personal sign-in the place is
        # the person's choice and is named too, or the next deposit, by
        # someone logged in for another project, would make a second
        # record there; with the PC's shared credential the identifier
        # alone says the run was deposited, which is what stops that once
        # the site turns personal sign-in on. ``upsert`` may fail after the
        # asset exists (its links, the lookup made again), and the backend
        # says so (``written``). Kadi, and a backend the caller handed in,
        # are as they were: no identifier beside an error.
        made = identifier
        if made is None and threshold is not None:
            made = getattr(backend, "written", None)
        if made is None or threshold is None:
            return _deposit_failed(directory, exc)
        place = None
        if person is not None:
            try:
                place = person.place()
            except Exception:  # noqa: BLE001 - the failure itself is what is reported
                place = None
        return _deposit_failed(directory, exc, identifier=made, place=place)

    try:
        record = record_from_tree(
            read_store(store_path), sample_id=sample_id, run_id=run_id,
            experiment=experiment,
        )
        identifier = backend.upsert(record)

        archive_path = directory / ARCHIVE_NAME
        if archive_path.exists():
            attach(identifier, archive_path)

        # **The preview goes too, and it is not decoration.** A record whose
        # only attachment is an opaque HDF5 is not findable in any sense a
        # colleague would recognise: browsing a collection would mean
        # downloading several megabytes and writing code to see whether the
        # acquisition is the one you wanted. The catalog renders an image
        # inline, so this is what makes the record answer "what is this?"
        # without leaving the page.
        #
        # Attached after the archive deliberately: the archive is the record
        # and must land first, and a preview that fails to upload must not
        # take a successful deposit with it.
        for preview_path in sorted(directory.glob(f"{PREVIEW_STEM}.*")):
            try:
                attach(identifier, preview_path)
            except Exception as exc:  # noqa: BLE001 — a preview is not the record
                warnings.warn(
                    f"deposited {identifier!r} but could not attach "
                    f"{preview_path.name}: {type(exc).__name__}: {exc}. "
                    "The archive is deposited; only the preview is missing.",
                    RuntimeWarning,
                    stacklevel=2,
                )
        if person is not None:
            return {"identifier": identifier, "error": None,
                    "deposited_by": person.username, "dataerai": person.place()}
        return {"identifier": identifier, "error": None}
    except Exception as exc:  # noqa: BLE001 - a deposit may not fail a run
        return failed(exc)
    except BaseException as exc:
        # Told to end (Ctrl-C during an upload): that is not swallowed. What
        # was made by then goes with it for whoever records the run
        # (``_finish_run``, ``nimbus deposit``); nothing here may take the
        # interruption's place.
        with contextlib.suppress(Exception):
            if threshold is not None and (identifier or getattr(backend, "written", None)):
                exc.nimbus_deposit = failed(exc)  # type: ignore[attr-defined]
        raise


class NotDepositedElsewhere(Exception):
    """A resumed run that its own teardown does not deposit, by the rule of ``nimbus deposit``."""


def _deposit_failed(directory: Path, exc: BaseException, *, identifier: str | None = None,
                    place: dict[str, Any] | None = None) -> dict[str, Any]:
    """Warn that a deposit failed, and return the outcome the manifest records.

    ``identifier`` is the record's where one is known to exist all the
    same (it was made before the failure, or by an earlier deposit), and
    ``place`` the Dataerai place it was made in, with personal sign-in:
    both are kept in the outcome, beside the error, so that what is
    deposited next goes to the same record. Without them the outcome is
    what it always was.
    """
    outcome: dict[str, Any] = {"identifier": identifier,
                               "error": f"{type(exc).__name__}: {exc}"}
    if place is not None:
        outcome["dataerai"] = place
    warnings.warn(
        # Neutral about how the run ended, as in _teardown_step: this also
        # fires for an interrupted run, where "completed" would be false.
        f"the run was archived, but depositing it into the "
        f"catalog failed: {type(exc).__name__}: {exc}. The archive is at "
        f"{directory}. Retry with: nimbus deposit {directory}",
        RuntimeWarning,
        stacklevel=3,
    )
    return outcome


def write_manifest(archive: RunArchive, *, experiment: str, sample_id: str,
                   snapshot: dict | None = None) -> Path | None:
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
    files = {"store": STORE_NAME, "archive": ARCHIVE_NAME}
    if archive.preview is not None:
        files["preview"] = archive.preview.name

    # Where the run belongs: the place recorded as it began, or, where it
    # began with nobody logged in and was deposited at its end by someone
    # who logged in meanwhile, **the place it was in fact deposited into**.
    # Without that a later `nimbus deposit` by someone in another project
    # would deposit it a second time there.
    # A deposit that failed names a place only where the record was made
    # there before it failed, and that is where the run belongs just as much.
    placement = dict(archive.placement or {})
    went = archive.deposit.get("dataerai") if isinstance(archive.deposit, dict) else None
    if "dataerai" not in placement and isinstance(went, dict):
        placement["dataerai"] = went

    # A resumed run that made no deposit attempt of its own (no catalogue is
    # configured now) keeps what its manifest said of the deposit made
    # before, unchanged: until 2026-12-10 the key was dropped, and the
    # manifest forgot that the run was ever deposited.
    deposit = archive.deposit
    before = (archive._resumed_manifest or {}).get("deposit")
    if deposit is None and isinstance(before, dict):
        deposit = before

    payload = {
        "run_id": archive.run_id,
        # Present only when a catalog is configured, or was when the run
        # was deposited before. A sweep looking for runs that never made it
        # in wants the ones where this is non-null and carries an error.
        **({"deposit": deposit} if deposit is not None else {}),
        "sample_id": sample_id,
        "experiment": experiment,
        # With personal sign-in on: the nimbus username logged in when the
        # run began, and the Dataerai project they had picked (or the one
        # the run was deposited into, where nobody had), so a later
        # `nimbus deposit` goes to the same place whoever runs it.
        **placement,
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
        "complete": bool(getattr(archive.sink, "closed", False))
        and not bool(getattr(archive.sink, "_failed", False)),
    }
    path = archive.directory / MANIFEST_NAME
    replace_manifest(path, payload)
    return path


def replace_manifest(path: Path, payload: dict[str, Any]) -> None:
    """Write ``payload`` as the manifest ``path``, whole or not at all.

    A temporary file in the same folder, flushed to the disk, given the
    mode of the manifest that is there, then renamed over it. Until
    2026-12-10 this was one ``write_text``, which empties the file first:
    a crash or a full disk in the middle left half a manifest, and a
    manifest is what says where a run was deposited.

    A manifest that is a symbolic link stays one: its target is replaced.
    Where the folder does not let the temporary file be made or renamed
    (``PermissionError``: a folder that cannot be written, around a
    manifest that can) the manifest is written in place, as it was before,
    which is not whole-or-nothing: a manifest that stays stale after a
    deposit is worse than one a crash might cut. Any other failure (a full
    disk) leaves the manifest as it was, and is raised.
    """
    path = Path(os.path.realpath(path))
    text = json.dumps(payload, indent=2, default=str)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        try:
            handle = open(temporary, "w", encoding="utf-8")  # noqa: SIM115 - used below
        except PermissionError:
            path.write_text(text, encoding="utf-8")
            return
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(OSError):
            os.chmod(temporary, os.stat(path).st_mode & 0o7777)
        try:
            os.replace(temporary, path)
        except PermissionError:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            path.write_text(text, encoding="utf-8")
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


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
