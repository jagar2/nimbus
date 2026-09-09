"""A commercially obtained specimen has no preparation date.

Raised by an operator, 2026-09-09, part-way through acquiring a demonstration
dataset on a bought specimen. The identifier format *defines* its date field as
the preparation date — "a sample is measured many times but prepared once" —
and the snapshot reads it into `sample/preparation_date`.

For a commercial sample that is a claim nobody can support. Nobody prepared it;
it was purchased. The identifier still carries a date because the format
requires one, so the archive asserted a preparation date that was really the
date somebody typed an identifier.

Present, plausible and wrong — on the sample side rather than the instrument
side, which is the first time that category has appeared there.

What identifies a commercial specimen is its supplier and lot. That is what
goes in the record.
"""

from __future__ import annotations

import pytest

from nimbus.metadata.sample import UNKNOWN, StaticSampleSource
from nimbus.metadata.snapshot import acquisition_snapshot
from nimbus.microscopes.mock import MockMicroscope

SID = "fkf-magical-20260909-01"


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("NIMBUS_MATERIALS_FILE", str(tmp_path / "m.txt"))
    (tmp_path / "m.txt").write_text("magical: Au C\n")
    monkeypatch.setenv("NIMBUS_INSTITUTE_CODE", "fkf")
    from nimbus.metadata.conventions import reload_materials
    reload_materials()
    yield
    reload_materials()


def snapshot(record):
    return acquisition_snapshot(
        MockMicroscope(), sample_id=SID,
        sample_source=StaticSampleSource({SID: record}),
    )


# --- the sentinel ---------------------------------------------------------


def test_unknown_stops_the_identifier_fallback():
    """THE POINT. Without this the identifier's date becomes a preparation
    date, and no one can tell it apart from a real one."""
    snap = snapshot({"atom_types": ["Au"], "preparation_date": UNKNOWN})
    assert snap["sample"]["preparation_date"] is None


def test_none_still_falls_back():
    """`None` means the source had nothing to say, and the identifier's date
    field IS defined as the preparation date — so for a specimen that really
    was prepared, reading it is correct rather than a guess."""
    snap = snapshot({"atom_types": ["Au"], "preparation_date": None})
    assert snap["sample"]["preparation_date"].startswith("2026-09-09")


def test_unknown_is_distinguishable_from_none():
    """Two states, two meanings. Collapsing them is what produced the wrong
    claim in the first place."""
    assert UNKNOWN is not None
    assert not UNKNOWN, "falsy, so a careless truth test does not treat it as data"


def test_the_absent_date_is_declared_unavailable():
    """Not silently missing: it joins everything else the run could not
    supply, so a reader sees that it was looked for."""
    snap = snapshot({"atom_types": ["Au"], "preparation_date": UNKNOWN})
    assert "sample.preparation_date" in snap["nulls"]


def test_unknown_works_for_atom_types_too():
    """A material whose composition genuinely is not known should be able to
    say so rather than inherit one from the material token."""
    snap = snapshot({"atom_types": UNKNOWN, "preparation_date": None})
    assert snap["sample"]["atom_types"] is None


# --- what identifies a commercial specimen --------------------------------


def test_supplier_and_lot_reach_the_record():
    """NXsample's own free-text field. A supplier and lot reproduce the
    material; a date does not."""
    snap = snapshot({
        "atom_types": ["Au"],
        "preparation_date": UNKNOWN,
        "description": "Ted Pella, product 12345, lot 6789",
    })
    assert "lot 6789" in snap["sample"]["description"]


def test_optional_fields_are_absent_when_not_supplied():
    """A lab that records nothing here gets no empty field, rather than an
    explicit null in every archive it ever writes."""
    snap = snapshot({"atom_types": ["Au"], "preparation_date": None})
    assert "description" not in snap["sample"]


def test_the_archive_carries_the_description(tmp_path, monkeypatch):
    """End to end, since the snapshot holding it is not the same as the file
    holding it — a distinction this project has been caught by before."""
    h5py = pytest.importorskip("h5py")
    from nimbus.experiments.single_frame import run_single_frame

    monkeypatch.setenv("NIMBUS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NIMBUS_OPERATOR", "Test")
    source = StaticSampleSource({SID: {
        "atom_types": ["Au"],
        "preparation_date": UNKNOWN,
        "description": "Ted Pella, lot 6789",
    }})
    result = run_single_frame(MockMicroscope(), sample_id=SID,
                              sample_source=source, dwell=1e-5, shape=(32, 32))
    with h5py.File(result.archive) as handle:
        sample = handle["entry/sample"]
        assert sample["description"][()].decode() == "Ted Pella, lot 6789"
        assert "preparation_date" not in sample
