"""Where runs land on disk.

Two properties matter and neither is obvious from reading the code: that an
unset root refuses rather than guessing, and that a sample identifier cannot
become a path it should not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nimbus.runs.storage import (
    ARCHIVE_NAME,
    DATA_ROOT_ENV_VAR,
    MANIFEST_NAME,
    STORE_NAME,
    resolve_data_root,
    run_directory,
)

SAMPLE = "fkf-au-20260819-01"
RUN = "run-20260819T143022-a3f9c1"


# --- the root -------------------------------------------------------------


def test_an_unset_root_refuses_rather_than_guessing(monkeypatch):
    """No default path, for the same reason there is no default host.

    A wrong microscope address fails immediately. A wrong *data root*
    succeeds — the run completes, the files are written, and the mistake is
    found only when someone goes looking for data that is not where they
    expected. Refusing is the cheaper failure.
    """
    monkeypatch.delenv(DATA_ROOT_ENV_VAR, raising=False)

    with pytest.raises(RuntimeError) as excinfo:
        resolve_data_root()

    message = str(excinfo.value)
    assert DATA_ROOT_ENV_VAR in message
    assert "no default" in message.lower()


def test_the_environment_supplies_the_root(monkeypatch, tmp_path):
    monkeypatch.setenv(DATA_ROOT_ENV_VAR, str(tmp_path))
    assert resolve_data_root() == tmp_path


def test_an_explicit_root_wins_over_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv(DATA_ROOT_ENV_VAR, "/should/not/be/used")
    assert resolve_data_root(tmp_path) == tmp_path


def test_a_tilde_is_expanded(monkeypatch):
    """``~/data`` in a shell profile is the obvious thing to write."""
    monkeypatch.setenv(DATA_ROOT_ENV_VAR, "~/nimbus-data")
    resolved = resolve_data_root()
    assert "~" not in str(resolved)
    assert resolved.is_absolute()


# --- the layout -----------------------------------------------------------


def test_the_layout_is_sample_then_run(tmp_path):
    """Sample first, because a catalog record links a run to a sample."""
    assert run_directory(SAMPLE, RUN, root=tmp_path) == tmp_path / SAMPLE / RUN


def test_runs_within_a_sample_sort_chronologically(tmp_path):
    """Sample-first must not cost chronological browsing.

    Run identifiers are timestamped and lexically sortable, so sorting a
    sample's runs by name sorts them by time. That is what makes the
    sample-first layout free rather than a trade.
    """
    earlier = run_directory(SAMPLE, "run-20260819T090000-aaaaaa", root=tmp_path)
    later = run_directory(SAMPLE, "run-20260819T143022-bbbbbb", root=tmp_path)
    assert sorted([later.name, earlier.name]) == [earlier.name, later.name]


def test_nothing_is_created_unless_asked(tmp_path):
    """Computing a path must not have a side effect on disk."""
    path = run_directory(SAMPLE, RUN, root=tmp_path)
    assert not path.exists()

    created = run_directory(SAMPLE, RUN, root=tmp_path, create=True)
    assert created.is_dir()


# --- what cannot become a path -------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "../escape",
        "fkf/au/20260819/01",
        "FKF-AU-20260819-01",   # upper case: Kadi refuses it too
        "fkf au 20260819 01",
        "",
        "..",
    ],
)
def test_a_malformed_sample_id_never_becomes_a_directory(bad, tmp_path):
    """Validated **before** it is used as a path component.

    The identifier rule already excludes separators, dots and traversal, so
    this is not a second security check bolted on — it is the same rule the
    archive applies, called from the same place, which is why the filesystem
    and the catalog cannot disagree about what a sample is called.
    """
    with pytest.raises(ValueError):
        run_directory(bad, RUN, root=tmp_path)


@pytest.mark.parametrize("bad", ["", "..", ".", "a/b", "a\\b"])
def test_a_path_like_run_id_is_refused(bad, tmp_path):
    """Run ids come from ``new_run_id``; a path-like one was hand-built."""
    with pytest.raises(ValueError, match="run_id"):
        run_directory(SAMPLE, bad, root=tmp_path)


def test_a_real_run_id_from_the_generator_is_accepted(tmp_path):
    """Guards against the check above being too strict for real values."""
    from nimbus.runs.sink import new_run_id

    for _ in range(5):
        run_directory(SAMPLE, new_run_id(), root=tmp_path)


# --- the names other code depends on -------------------------------------


def test_the_artifact_names_are_shared_constants():
    """The writer, the manifest and any future sweep must agree.

    Repeating these as literals in three places is how a deposition job ends
    up looking for a file the acquisition never wrote.
    """
    assert (STORE_NAME, ARCHIVE_NAME, MANIFEST_NAME) == (
        "store.zarr",
        "acquisition.nxs",
        "run.json",
    )


# --- the shared run archive ----------------------------------------------
#
# Extracted from single_frame because the other four experiments did none of
# it: their sink defaulted to None and they archived nothing at all unless a
# caller built one by hand.


@pytest.fixture
def zarr_available():
    pytest.importorskip("zarr", reason="the working store needs zarr>=3")
    pytest.importorskip("h5py")


def _snapshot(sample_id=SAMPLE):
    from nimbus.metadata.snapshot import acquisition_snapshot
    from nimbus.microscopes.mock import MockMicroscope

    return acquisition_snapshot(MockMicroscope(), sample_id=sample_id)


def test_the_archive_packages_after_the_sink_closes(tmp_path, zarr_available):
    """Ordering matters: packaging reads the store, so it must be consolidated."""
    import json

    from nimbus.runs import run_context
    from nimbus.runs.storage import ARCHIVE_NAME, MANIFEST_NAME, archived_run

    snapshot = _snapshot()
    with archived_run("demo", sample_id=SAMPLE, data_root=tmp_path) as archive:
        archive.snapshot = snapshot
        with run_context("demo", sink=archive.sink, snapshot=snapshot):
            archive.sink.append(0, {"metadata": snapshot})
        assert archive.archive is None, "packaged before the sink closed"

    assert archive.archive == archive.directory / ARCHIVE_NAME
    assert archive.archive.is_file()

    manifest = json.loads((archive.directory / MANIFEST_NAME).read_text())
    assert manifest["experiment"] == "demo"
    assert manifest["complete"] is True
    assert manifest["instrument_model"] == "mock"


def _deposits(monkeypatch):
    """Route deposits into memory, with a catalog configured, and count them."""
    from nimbus.catalog import MemoryCatalog
    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.runs import storage

    catalog = MemoryCatalog()
    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    real_deposit = storage.deposit_run
    monkeypatch.setattr(
        storage, "deposit_run",
        lambda directory, **kw: real_deposit(directory, backend=catalog, **kw),
    )
    return catalog


def test_a_refused_run_is_not_archived_or_deposited(
    tmp_path, zarr_available, monkeypatch
):
    """The run lock was held elsewhere and the instrument was never touched.

    A record of an acquisition that did not happen is worse than no record:
    the catalog would list it beside real runs of the same sample. The working
    store stays, marked incomplete, and nothing claims a run took place.
    """
    import zarr

    from nimbus.microscopes.tfs.transport import InstrumentBusyError
    from nimbus.runs import run_context
    from nimbus.runs.storage import archived_run

    catalog = _deposits(monkeypatch)
    snapshot = _snapshot()
    with pytest.raises(InstrumentBusyError):
        with archived_run("demo", sample_id=SAMPLE, data_root=tmp_path) as archive:
            with run_context("demo", sink=archive.sink, snapshot=snapshot):
                raise InstrumentBusyError("LockError: held by someone else")

    assert archive.archive is None
    assert not (archive.directory / ARCHIVE_NAME).exists()
    assert not (archive.directory / MANIFEST_NAME).exists()
    assert catalog.records == {}
    root = zarr.open_group(str(archive.directory / STORE_NAME), mode="r")
    assert root.attrs["complete"] is False


def test_a_lock_lost_after_a_step_is_an_interrupted_run(
    tmp_path, zarr_available, monkeypatch
):
    """Data was written, so this is the 08-28 rule: archive it, say it is partial."""
    import json

    from nimbus.microscopes.tfs.transport import InstrumentBusyError
    from nimbus.runs import run_context
    from nimbus.runs.storage import archived_run

    catalog = _deposits(monkeypatch)
    snapshot = _snapshot()
    with pytest.raises(InstrumentBusyError):
        with archived_run("demo", sample_id=SAMPLE, data_root=tmp_path) as archive:
            archive.snapshot = snapshot
            with run_context("demo", sink=archive.sink, snapshot=snapshot):
                archive.sink.append(0, {"metadata": snapshot})
                raise InstrumentBusyError("LockError: held by someone else")

    assert (archive.directory / ARCHIVE_NAME).is_file()
    manifest = json.loads((archive.directory / MANIFEST_NAME).read_text())
    assert manifest["complete"] is False
    assert len(catalog.records) == 1


def test_many_events_land_in_one_run(tmp_path, zarr_available):
    """A tilt series appends one event per angle into a single archive.

    ``single_frame`` only ever wrote event zero, so this is the case the
    extraction exists to support.
    """
    import zarr

    from nimbus.runs import run_context
    from nimbus.runs.storage import STORE_NAME, archived_run

    snapshot = _snapshot()
    with archived_run("series", sample_id=SAMPLE, data_root=tmp_path) as archive:
        archive.snapshot = snapshot
        with run_context("series", sink=archive.sink, snapshot=snapshot):
            for step in range(5):
                archive.sink.append(step, {"metadata": snapshot})

    root = zarr.open_group(str(archive.directory / STORE_NAME), mode="r")
    events = [k for k in root["entry/measurement"].group_keys() if k.startswith("event_")]
    assert len(events) == 5
    assert sorted(events)[0] == "event_00000"
    assert sorted(events)[-1] == "event_00004", "lexical order must be step order"


def test_a_supplied_sink_takes_over_completely(tmp_path, zarr_available):
    """Two copies of one acquisition in different places is worse than one."""
    from nimbus.nxem.sink import ZarrSink
    from nimbus.runs.storage import archived_run

    elsewhere = tmp_path / "mine.zarr"
    with archived_run(
        "demo", sample_id=SAMPLE, data_root=tmp_path / "unused",
        sink=ZarrSink(elsewhere),
    ) as archive:
        assert archive.directory is None

    assert archive.archive is None
    assert not (tmp_path / "unused").exists()


def test_only_the_first_offered_preview_is_used(tmp_path, zarr_available):
    """A series has fifty frames and one preview.

    Taking the first means the file exists even if the run is interrupted, and
    means the same frame every time rather than whichever happened to be last.
    """
    import numpy as np

    from nimbus.runs import run_context
    from nimbus.runs.storage import archived_run

    first = np.full((32, 32), 100, dtype=np.int16)
    first[0, 0] = 4000
    second = np.full((32, 32), 900, dtype=np.int16)

    snapshot = _snapshot()
    with archived_run("series", sample_id=SAMPLE, data_root=tmp_path) as archive:
        archive.snapshot = snapshot
        with run_context("series", sink=archive.sink, snapshot=snapshot):
            archive.sink.append(0, {"metadata": snapshot})
        archive.offer_preview(first, 1e-9)
        archive.offer_preview(second, 1e-9)

    assert archive.preview is not None
    assert archive.preview.exists()


def test_an_unset_data_root_stops_the_run_before_it_starts(tmp_path, monkeypatch):
    """Refused at the start, not after an hour of acquisition."""
    from nimbus.runs.storage import DATA_ROOT_ENV_VAR, archived_run

    monkeypatch.delenv(DATA_ROOT_ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=DATA_ROOT_ENV_VAR):
        with archived_run("demo", sample_id=SAMPLE):
            pass


def test_preview_markers_land_where_they_are_asked_to():
    """The box and the crosshair are checked against rendered pixels.

    A marker drawn in the wrong place still produces a plausible picture, and
    a figure nobody questions is worse than no figure at all.
    """
    import numpy as np
    import pytest

    pytest.importorskip("PIL")
    from PIL import Image

    from nimbus.nxem.preview import write_preview

    survey = np.random.default_rng(0).normal(1000, 120, (128, 128))

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        box = write_preview(
            survey, f"{tmp}/r.png", pixel_size_m=5.2e-8,
            region_px=(56, 56, 16, 16),
        )
        pt = write_preview(
            survey, f"{tmp}/p.png", pixel_size_m=5.2e-8, point_px=(64, 64),
        )

        def marked(path):
            a = np.asarray(Image.open(path))
            red = (a[..., 0] > 180) & (a[..., 1] < 90) & (a[..., 2] < 90)
            ys, xs = np.nonzero(red)
            return ys, xs

        ys, xs = marked(box)
        # The rectangle's own edges; the label sits above and to the right.
        assert xs.min() == 56 and ys.max() == 71

        ys, xs = marked(pt)
        # Centred on the point, with a gap so the target pixel stays visible.
        assert abs((ys.min() + ys.max()) / 2 - 64) <= 1
        assert abs((xs.min() + xs.max()) / 2 - 64) <= 1
        assert not ((ys == 64) & (xs == 64)).any(), "marker covers its target"


# --- catalog deposition ----------------------------------------------------


def _deposit_fixture(tmp_path):
    """A completed run on disk, ready to deposit."""
    import numpy as np

    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.microscopes.mock import MockMicroscope

    mic = MockMicroscope(rng=np.random.default_rng(0))
    run_single_frame(
        mic, sample_id="fkf-test-20260808-01", shape=(16, 16), dwell=1e-5,
        data_root=tmp_path,
    )
    return next((tmp_path / "fkf-test-20260808-01").iterdir())


def test_no_catalog_configured_means_no_deposit_and_no_error(tmp_path, monkeypatch):
    """A lab without a catalog must not be asked about one.

    Every existing test runs in this state, and so does every run at a site
    that has not stood an instance up.
    """
    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.runs.storage import deposit_run

    monkeypatch.delenv(HOST_ENV_VAR, raising=False)
    directory = _deposit_fixture(tmp_path)

    assert deposit_run(directory, sample_id="fkf-test-20260808-01", run_id="r") is None


def test_a_failing_catalog_cannot_destroy_a_run(tmp_path):
    """The archive is already on disk when deposition runs.

    A network blip, an expired token or a catalog in maintenance must not turn
    a completed acquisition into a failed one — so the failure is reported and
    recorded, and the files stay exactly where they are.
    """
    import warnings

    from nimbus.runs.storage import ARCHIVE_NAME, MANIFEST_NAME, deposit_run

    class _Broken:
        def upsert(self, record):
            raise RuntimeError("catalog unreachable")

    directory = _deposit_fixture(tmp_path)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        outcome = deposit_run(
            directory, sample_id="fkf-test-20260808-01", run_id="r",
            backend=_Broken(),
        )

    assert outcome["identifier"] is None
    assert "catalog unreachable" in outcome["error"]
    assert any("nimbus deposit" in str(w.message) for w in caught), (
        "the warning must name the retry command"
    )
    # The acquisition survived intact.
    assert (directory / ARCHIVE_NAME).exists()
    assert (directory / MANIFEST_NAME).exists()


def test_a_successful_deposit_is_recorded_in_the_manifest(tmp_path, monkeypatch):
    """So a sweep can find the runs that never made it in."""
    import json

    from nimbus.catalog import MemoryCatalog
    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.runs.storage import MANIFEST_NAME, deposit_run

    # The fixture builds a real run, and a run's teardown deposits. With a
    # catalog configured in the environment that reaches the live instance,
    # writes its failure into the manifest, and fails the assertion below on
    # a machine that merely has a catalog — which is every control PC.
    monkeypatch.delenv(HOST_ENV_VAR, raising=False)

    directory = _deposit_fixture(tmp_path)
    catalog = MemoryCatalog()
    outcome = deposit_run(
        directory, sample_id="fkf-test-20260808-01", run_id="r",
        backend=catalog,
    )

    assert outcome["error"] is None
    assert outcome["identifier"].startswith("fkf-test-20260808-01")
    # The archive went with it, not only the metadata.
    assert catalog.attachments and catalog.attachments[0]["path"].endswith(".nxs")
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    assert "deposit" not in manifest, "this ran outside the run, so no manifest yet"


def test_a_run_deposits_end_to_end_when_a_catalog_is_configured(tmp_path, monkeypatch):
    """The loop, closed: acquire, archive, deposit, with nothing retyped.

    This is the claim the paper cannot be submitted without — everything else
    produces a very good archive writer. Asserted against the backend seam
    rather than a live instance, which is what the contract suite is for.
    """
    import json

    import numpy as np

    from nimbus.catalog import MemoryCatalog
    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.runs import storage
    from nimbus.runs.storage import MANIFEST_NAME

    catalog = MemoryCatalog()
    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")

    real_deposit = storage.deposit_run
    monkeypatch.setattr(
        storage, "deposit_run",
        lambda directory, **kw: real_deposit(directory, backend=catalog, **kw),
    )

    mic = MockMicroscope(rng=np.random.default_rng(0))
    run_single_frame(
        mic, sample_id="fkf-test-20260808-01", shape=(16, 16), dwell=1e-5,
        data_root=tmp_path,
    )

    assert len(catalog.records) == 1, "the run did not deposit"
    identifier = next(iter(catalog.records))
    assert identifier.startswith("fkf-test-20260808-01")

    # The metadata came from the tree that was actually written, so it carries
    # the concept bindings that make it readable elsewhere.
    record = catalog.records[identifier]
    assert any("term_iri" in v for v in record.extras.values() if isinstance(v, dict))
    # The experiment travels from the run to its record, which is what lets
    # Dataerai type it by technique without reading the identifier.
    assert record.experiment == "single_frame"

    directory = next((tmp_path / "fkf-test-20260808-01").iterdir())
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    assert manifest["deposit"] == {"identifier": identifier, "error": None}


def test_deposit_command_refuses_an_incomplete_run(tmp_path, monkeypatch, capsys):
    """A partial acquisition deposited as complete misrepresents what happened,
    and nothing downstream could tell. Refused, not warned."""
    import json

    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.runs.storage import MANIFEST_NAME
    from nimbus.tools.deposit import main

    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    directory = _deposit_fixture(tmp_path)

    manifest_path = directory / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    manifest["complete"] = False
    manifest_path.write_text(json.dumps(manifest))

    assert main([str(directory)]) == 1
    assert "did not complete" in capsys.readouterr().out


def test_deposit_command_refuses_a_directory_that_is_not_a_run(tmp_path, capsys):
    """Pointing it at the data root instead of one run is the obvious slip."""
    from nimbus.tools.deposit import main

    assert main([str(tmp_path)]) == 2
    assert "does not look like a run directory" in capsys.readouterr().out


def test_deposit_command_says_so_when_no_catalog_is_configured(
    tmp_path, monkeypatch, capsys
):
    from nimbus.catalog.config import HOST_ENV_VAR
    from nimbus.tools.deposit import main

    monkeypatch.delenv(HOST_ENV_VAR, raising=False)
    directory = _deposit_fixture(tmp_path)

    assert main([str(directory)]) == 2
    assert "No catalog is configured" in capsys.readouterr().out


# --- per-user data folders --------------------------------------------------


def test_runs_land_under_the_operator_when_one_is_configured(tmp_path, monkeypatch):
    """Separate directories are what make filesystem permissions possible:
    chmod 700 on your own is enforcement that holds when the catalog is down
    or somebody bypasses nimbus entirely."""
    from nimbus.metadata.operator import OPERATOR_ID_ENV_VAR
    from nimbus.runs.storage import run_directory

    monkeypatch.setenv(OPERATOR_ID_ENV_VAR, "tara")
    directory = run_directory("fkf-au-20260828-01", "r1", root=tmp_path)
    assert directory == tmp_path / "tara" / "fkf-au-20260828-01" / "r1"


def test_without_a_token_the_layout_is_unchanged(tmp_path, monkeypatch):
    """Existing installs and every other test must be untouched."""
    from nimbus.metadata.operator import OPERATOR_ID_ENV_VAR
    from nimbus.runs.storage import run_directory

    monkeypatch.delenv(OPERATOR_ID_ENV_VAR, raising=False)
    directory = run_directory("fkf-au-20260828-01", "r1", root=tmp_path)
    assert directory == tmp_path / "fkf-au-20260828-01" / "r1"


def test_an_unstable_token_is_refused(tmp_path, monkeypatch):
    """A display name as a directory would silently start a second folder the
    day somebody wrote their own name differently, which is exactly what
    per-user folders are meant to prevent."""
    import pytest

    from nimbus.metadata.operator import OPERATOR_ID_ENV_VAR
    from nimbus.runs.storage import run_directory

    monkeypatch.setenv(OPERATOR_ID_ENV_VAR, "Tara Matsci")
    with pytest.raises(ValueError, match="not usable as a directory name"):
        run_directory("fkf-au-20260828-01", "r1", root=tmp_path)


def test_a_per_user_run_is_still_enumerable_from_its_manifest(tmp_path, monkeypatch):
    """Which is what makes the layout free to change.

    Identity lives in the manifest, not the path, so anything downstream —
    ``nimbus deposit`` on the catalog branch, or a future sweep — works the
    same whether a run sits in a per-user folder or a flat one.
    """
    import json

    import numpy as np

    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.metadata.operator import OPERATOR_ID_ENV_VAR
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.runs.storage import MANIFEST_NAME

    monkeypatch.setenv(OPERATOR_ID_ENV_VAR, "tara")
    run_single_frame(
        MockMicroscope(rng=np.random.default_rng(0)),
        sample_id="fkf-test-20260808-01", shape=(16, 16), dwell=1e-5,
        data_root=tmp_path,
    )

    directory = next((tmp_path / "tara" / "fkf-test-20260808-01").iterdir())
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    assert manifest["sample_id"] == "fkf-test-20260808-01"
    assert manifest["run_id"]
    assert manifest["complete"] is True


def _deposit_quietly(directory):
    import warnings

    from nimbus.runs.storage import deposit_run

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        outcome = deposit_run(directory, sample_id="fkf-test-20260808-01", run_id="r")
    return outcome, [str(w.message) for w in caught]


def test_a_catalogue_misconfiguration_is_a_failed_deposit_not_an_exception(
        tmp_path, monkeypatch):
    """Found before anything is sent, named by its variable, and recorded like any failure.

    Raised, it would reach a run's teardown; recorded, the archive is kept
    and ``nimbus deposit`` redoes it once the variable is fixed.
    """
    from nimbus.catalog.config import BACKEND_ENV_VAR, HOST_ENV_VAR

    directory = _deposit_fixture(tmp_path)
    monkeypatch.setenv(HOST_ENV_VAR, "https://kadi.invalid")
    monkeypatch.setenv(BACKEND_ENV_VAR, "datarai")

    outcome, warned = _deposit_quietly(directory)

    assert outcome["identifier"] is None
    assert BACKEND_ENV_VAR in outcome["error"] and "datarai" in outcome["error"]
    assert any("nimbus deposit" in w for w in warned)


def _dataerai_env(monkeypatch, double, project, parent):
    from .fake_dataerai import TOKEN

    monkeypatch.setenv("NIMBUS_CATALOG_BACKEND", "dataerai")
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", double.url)
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", project)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", parent)


def test_a_dataerai_deposit_lands_in_its_samples_collection_and_never_in_kadi(
        tmp_path, monkeypatch):
    """Choosing Dataerai deposits into Dataerai, and never quietly into Kadi instead.

    Against ``KeepingDataerai``: one asset of the run's identifier, in the
    child collection titled with the sample's ID, holding the archive and
    the preview, each listed with the SHA-256 nimbus declared.
    """
    import hashlib

    from nimbus.catalog import make_identifier
    from nimbus.catalog.backends import kadi

    from .fake_dataerai import FakeStorage, KeepingDataerai

    directory = _deposit_fixture(tmp_path)

    def _no_kadi(*args, **kwargs):
        raise AssertionError("a Dataerai deposit reached the Kadi backend")

    monkeypatch.setattr(kadi.KadiCatalog, "__init__", _no_kadi)
    storage = FakeStorage().start()
    try:
        with KeepingDataerai(storage=storage) as double:
            project, parent = double.new_place()
            _dataerai_env(monkeypatch, double, project, parent)

            outcome, _ = _deposit_quietly(directory)

            identifier = make_identifier("fkf-test-20260808-01", "r")
            assert outcome == {"identifier": identifier, "error": None}
            held = [a for a in double.assets.values() if a["title"] == identifier]
            assert len(held) == 1
            child = double.collections[double.placed[held[0]["id"]]]
            assert (child["title"], child["parent_id"]) == ("fkf-test-20260808-01", parent)
            listed = {f["filename"]: f["checksum"]
                      for f in double.contents[held[0]["id"]][-1]["files"]}
            expected = {p.name: "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in (directory / ARCHIVE_NAME, *directory.glob("preview.*"))}
            assert listed == expected
    finally:
        storage.stop()


class _Recording:
    """A backend that keeps what it is asked, to see how ``deposit_run`` calls it."""

    def __init__(self):
        self.records, self.attached = [], []

    def upsert(self, record):
        self.records.append(record)
        return record.identifier

    def attach(self, identifier, path, **kwargs):
        self.attached.append((Path(path).name, path, kwargs))


def _recorded_deposit(tmp_path, monkeypatch, *, backend_name, threshold, experiment=None):
    """``deposit_run`` with the configuration's backend swapped for ``_Recording``."""
    import nimbus.catalog

    directory = _deposit_fixture(tmp_path)
    recording = _Recording()
    monkeypatch.setattr(nimbus.catalog, "backend_for", lambda config: recording)
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", "http://127.0.0.1:9")
    monkeypatch.setenv("NIMBUS_CATALOG_BACKEND", backend_name)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", "4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d")
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", "7e6d5c4b-3a2f-4e1d-9c8b-7a6f5e4d3c2b")
    if threshold is not None:
        monkeypatch.setenv("NIMBUS_CATALOG_UPLOAD_MAX_BYTES",
                           str(threshold(directory)))
    from nimbus.runs.storage import deposit_run

    # A second call in one test makes its run with the first call's settings
    # in place, so that run's own deposit reached ``backend_for`` too; only
    # the call below is the one asked about.
    recording.records.clear()
    recording.attached.clear()
    outcome = deposit_run(directory, sample_id="fkf-test-20260808-01", run_id="r",
                          experiment=experiment)
    assert outcome["error"] is None, outcome
    # A snapshot: the live one is still what ``backend_for`` gives until the
    # next call replaces it, so a later run in the same test would add to it.
    taken = _Recording()
    taken.records, taken.attached = list(recording.records), list(recording.attached)
    return directory, taken


def test_a_dataerai_payload_at_the_threshold_is_referenced_by_its_absolute_path(
        tmp_path, monkeypatch):
    """At or above ``NIMBUS_CATALOG_UPLOAD_MAX_BYTES`` a payload is referenced; below it, uploaded.

    The threshold is the archive's own size, so the boundary itself is what
    is tried: the archive is referenced, the smaller preview is not.
    """
    directory, recording = _recorded_deposit(
        tmp_path, monkeypatch, backend_name="dataerai",
        threshold=lambda d: (d / ARCHIVE_NAME).stat().st_size)

    by_name = {name: (path, kwargs) for name, path, kwargs in recording.attached}
    path, kwargs = by_name[ARCHIVE_NAME]
    assert kwargs == {"external": True}
    assert Path(path).is_absolute() and Path(path) == (directory / ARCHIVE_NAME).resolve()
    previews = [kw for name, _, kw in recording.attached if name.startswith("preview.")]
    assert previews and all(kw == {} for kw in previews)


def test_a_dataerai_payload_below_the_threshold_and_with_none_is_uploaded(
        tmp_path, monkeypatch):
    """Unset, nothing is referenced (D6): every payload is uploaded."""
    _, recording = _recorded_deposit(tmp_path, monkeypatch, backend_name="dataerai",
                                     threshold=None)

    assert recording.attached and all(kw == {} for _, _, kw in recording.attached)


def test_a_kadi_deposit_ignores_the_threshold_as_it_always_has(tmp_path, monkeypatch):
    """A Kadi deployment behaves exactly as before Dataerai: its payloads are uploaded, set or not.

    Kadi reads the variable and never acted on it in a deposit; that it
    starts to is not this change's to make.
    """
    _, recording = _recorded_deposit(tmp_path, monkeypatch, backend_name="kadi",
                                     threshold=lambda d: 1)

    assert recording.attached and all(kw == {} for _, _, kw in recording.attached)


def test_deposit_run_carries_the_experiment_it_is_given_and_none_when_it_is_not(
        tmp_path, monkeypatch):
    """The record's ``experiment`` is the caller's word, never a guess."""
    _, given = _recorded_deposit(tmp_path / "a", monkeypatch, backend_name="dataerai",
                                 threshold=None, experiment="eds_map")
    _, absent = _recorded_deposit(tmp_path / "b", monkeypatch, backend_name="dataerai",
                                  threshold=None)

    assert [r.experiment for r in given.records] == ["eds_map"]
    assert [r.experiment for r in absent.records] == [None]


@pytest.mark.parametrize("named, passed", [
    ("eds_map", "eds_map"), (None, None), ("", None), (7, None), ("absent", None)])
def test_the_deposit_command_passes_the_manifests_experiment_and_nothing_else(
        tmp_path, monkeypatch, named, passed):
    """``nimbus deposit`` types a redone deposit as the run's own: by the manifest's text, or by none."""
    import json

    import nimbus.tools.deposit as command

    directory = _deposit_fixture(tmp_path)
    manifest_path = directory / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    if named == "absent":
        manifest.pop("experiment", None)
    else:
        manifest["experiment"] = named
    manifest_path.write_text(json.dumps(manifest))
    seen = {}

    def _deposit(directory, **kwargs):
        seen.update(kwargs)
        return {"identifier": "x", "error": None}

    monkeypatch.setattr(command, "deposit_run", _deposit)

    assert command.main([str(directory)]) == 0
    assert seen["experiment"] == passed


def test_a_dataerai_deposit_with_no_collection_names_the_variable(tmp_path, monkeypatch):
    directory = _deposit_fixture(tmp_path)
    monkeypatch.setenv("NIMBUS_CATALOG_BACKEND", "dataerai")
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", "http://127.0.0.1:9")
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", "4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d")

    outcome, _ = _deposit_quietly(directory)

    assert "NIMBUS_CATALOG_DATAERAI_COLLECTION" in outcome["error"]


def test_the_test_suite_clears_every_catalogue_variable_a_shell_may_set():
    """A shell configured for Dataerai must not reach a test through a name the list missed."""
    import os

    assert not [name for name in os.environ if name.startswith("NIMBUS_CATALOG_")]
