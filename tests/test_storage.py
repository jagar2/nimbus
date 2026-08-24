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


def test_an_interrupted_run_is_still_described(tmp_path, zarr_available):
    """Any run that started gets a manifest; whether it finished is a field.

    The alternative — writing ``run.json`` only on the success path — makes an
    interrupted acquisition invisible to every sweep and gallery there is,
    which is how an hour of EDS ended up in a directory nothing would list.
    """
    import json

    from nimbus.runs import run_context
    from nimbus.runs.storage import MANIFEST_NAME, archived_run

    snapshot = _snapshot()
    with pytest.raises(KeyboardInterrupt):
        with archived_run("demo", sample_id=SAMPLE, data_root=tmp_path) as archive:
            archive.snapshot = snapshot
            with run_context("demo", sink=archive.sink, snapshot=snapshot):
                archive.sink.append(0, {"metadata": snapshot})
                raise KeyboardInterrupt("operator stopped the run")

    manifest = json.loads((archive.directory / MANIFEST_NAME).read_text())
    assert manifest["complete"] is False
    assert manifest["files"]["store"] == STORE_NAME


def test_a_deliberate_stop_is_not_a_finished_run(tmp_path, zarr_available):
    """``mark_incomplete`` is for stopping short without failing.

    An operator's abort between tilts exits through the success path — the
    frames taken so far are worth packaging — so without this the partial
    archive would be indistinguishable from a complete one.
    """
    import json

    import zarr

    from nimbus.runs import run_context
    from nimbus.runs.storage import MANIFEST_NAME, archived_run

    snapshot = _snapshot()
    with archived_run("demo", sample_id=SAMPLE, data_root=tmp_path) as archive:
        archive.snapshot = snapshot
        with run_context("demo", sink=archive.sink, snapshot=snapshot):
            archive.sink.append(0, {"metadata": snapshot})
            archive.mark_incomplete()

    assert archive.archive.is_file(), "the steps it did take were dropped"
    manifest = json.loads((archive.directory / MANIFEST_NAME).read_text())
    assert manifest["complete"] is False
    root = zarr.open_group(str(archive.directory / STORE_NAME), mode="r")
    assert root.attrs.get("complete") is False
