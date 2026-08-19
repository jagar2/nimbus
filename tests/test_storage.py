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
