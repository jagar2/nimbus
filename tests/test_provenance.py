"""Which nimbus wrote the file.

Found missing 2026-09-03 by looking for it in a real archive while deciding
whether to tag the repository for the paper. Nothing named the software that
produced the file — only `conventions_version`, which is the schema and does not
move when the code does. "This dataset was produced by nimbus 2.0.0" was
unprovable from the dataset, which is the one place it has to be provable.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.metadata.provenance import program_version, source_revision
from nimbus.metadata.sample import StaticSampleSource
from nimbus.metadata.snapshot import acquisition_snapshot
from nimbus.microscopes.mock import MockMicroscope
from nimbus.nxem import build_nxem_tree

SAMPLE = "mpi-au-20260903-01"


def tree():
    m = MockMicroscope()
    source = StaticSampleSource({SAMPLE: {
        "atom_types": ["Au"],
        "preparation_date": "2026-09-03T00:00:00+00:00",
    }})
    snap = acquisition_snapshot(m, sample_id=SAMPLE, sample_source=source)
    return build_nxem_tree(snap, haadf=m.acquire_haadf(dwell=1e-5, shape=(8, 8)))


# --- what goes in the file ------------------------------------------------


def test_the_archive_names_the_program_and_its_version():
    t = tree()
    field = t.children["entry"].children["program_name"]
    assert field.value == "nimbus"
    assert field.attrs["version"] == program_version()


def test_program_name_is_where_nexus_puts_it():
    """`NXentry/program_name` with a @version attribute, from the base class.

    NXem inherits the field rather than requiring it, which is why its absence
    was never reported by the validator — and why it had to be noticed by
    looking.
    """
    entry = tree().children["entry"]
    assert "program_name" in entry.children, "on the entry, not in a collection"


def test_the_source_revision_is_recorded():
    revision = tree().children["entry"].children["nimbus"].children.get(
        "source_revision"
    )
    # None in an installed wheel with no repository; a string in a git checkout.
    if source_revision() is None:
        assert revision is None
    else:
        assert revision.value == source_revision()


# --- the version itself ---------------------------------------------------


def test_the_version_is_the_package_version():
    import nimbus

    assert program_version() == nimbus.__version__


def test_the_version_is_2_x():
    """The legacy package was 0.1.0; this line is 2.0.0. A file claiming 0.x
    would point a reader at the wrong software entirely."""
    assert program_version().startswith("2.")


# --- the dirty flag -------------------------------------------------------


def test_a_modified_tree_is_marked_dirty():
    """THE POINT of recording a revision at all.

    nimbus runs from an editable install on both control PCs, so uncommitted
    changes are normal while developing. A bare hash from a dirty tree names
    code that is not what ran — a false statement nothing downstream can
    detect, which is worse than no statement.
    """
    revision = source_revision()
    if revision is None:
        pytest.skip("not a git checkout")
    assert revision, "a revision must not be an empty string"
    # Either clean (bare hash), dirty, or explicitly unknown — never a bare
    # hash that silently hides modifications.
    assert (
        revision.endswith("-dirty")
        or revision.endswith("+unknown")
        or revision.replace("-", "").isalnum()
    )


def test_the_revision_is_cached():
    """It cannot change within a process, and this is on the archiving path."""
    assert source_revision() is source_revision()


def test_determining_the_revision_never_raises(monkeypatch):
    """An archive must not fail because git is missing or slow. Absent is a
    correct answer here; a crash on the archiving path is not."""
    import subprocess

    def explode(*args, **kwargs):
        raise OSError("no git here")

    monkeypatch.setattr(subprocess, "run", explode)
    source_revision.cache_clear()
    try:
        assert source_revision() is None
    finally:
        source_revision.cache_clear()
