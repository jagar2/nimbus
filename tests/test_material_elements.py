"""Materials carry their elements, because NXem requires atom_types.

Found by validating the LBL run of 2026-09-02 rather than by any test: three
archives, all invalid, on a required field. The material `autetorpedos` had been
registered successfully, and `MATERIAL_ATOM_TYPES` — a five-entry dict in the
source tree — could not know about it. So the vocabulary was site-extensible
while the formulas were not, and `nimbus materials add` said yes to something
that failed validation days later.

The ZarrSink shape again: two components agreeing on a contract nothing
enforces.
"""

from __future__ import annotations

import pytest

from nimbus.metadata import conventions as C
from nimbus.tools import materials as materials_cli


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "materials.txt"
    monkeypatch.setenv(C.MATERIALS_FILE_ENV_VAR, str(path))
    C.reload_materials()
    yield path
    C.reload_materials()


def add(*argv):
    return materials_cli.main(["add", *argv])


# --- the file format ------------------------------------------------------


def test_elements_are_read_from_the_site_file(site):
    site.write_text("autetorpedos: Au Te\n")
    assert C.atom_types_for_sample_id("lbl-autetorpedos-20260902-01") == ["Au", "Te"]


def test_commas_are_accepted_because_people_write_them(site):
    site.write_text("aupd: Au, Pd\n")
    assert C.atom_types_for_sample_id("mpi-aupd-20260902-01") == ["Au", "Pd"]


def test_a_trailing_colon_means_deliberately_none(site):
    """An alloy of varying grade, a test specimen. Distinguishable from an
    omission, which is the whole reason the colon is required."""
    site.write_text("steel:\n")
    assert "steel" in C.materials()
    assert C.atom_types_for_sample_id("mpi-steel-20260902-01") is None


def test_a_bare_token_still_loads(site):
    """Files written before elements existed must not become unreadable — the
    lab's vocabulary is not something to invalidate on an upgrade."""
    site.write_text("# older file\nau\ntio2\n")
    assert C.materials() == frozenset({"au", "tio2"})


def test_a_bare_token_falls_back_to_the_built_in_table(site):
    site.write_text("au\n")
    assert C.atom_types_for_sample_id("mpi-au-20260902-01") == ["Au"]


def test_the_site_file_wins_over_the_built_in_table(site):
    """A five-entry constant in the source tree is a seed, not an authority.
    A site that has declared something has said something more specific."""
    site.write_text("au: Au Ag\n")          # a gold-silver specimen, say
    assert C.atom_types_for_sample_id("mpi-au-20260902-01") == ["Au", "Ag"]


def test_free_text_where_a_symbol_belongs_is_refused(site):
    site.write_text("gold: gold\n")
    with pytest.raises(ValueError, match="not an element symbol"):
        C.materials()


def test_the_refusal_quotes_the_line(site):
    """A vocabulary file is edited by hand, so the error has to say where."""
    site.write_text("au: Au\nbad: AuTe alloy\n")
    with pytest.raises(ValueError) as excinfo:
        C.materials()
    assert "bad: AuTe alloy" in str(excinfo.value)


# --- the gate at `materials add` ------------------------------------------


def test_adding_without_elements_is_refused(site, capsys):
    """The point of the change. Registering a material with no formula produces
    archives that fail validation days later, three files deep."""
    assert add("autetorpedos") == 1
    out = capsys.readouterr().out
    assert "atom_types" in out
    assert "--elements Au Te" in out, "the refusal must show the fix"
    assert "--no-elements" in out, "and the escape hatch"
    assert "autetorpedos" not in C.materials()


def test_adding_with_elements_records_them(site, capsys):
    assert add("autetorpedos", "--elements", "Au", "Te") == 0
    C.reload_materials()
    assert C.atom_types_for_sample_id("lbl-autetorpedos-20260902-01") == ["Au", "Te"]


def test_no_elements_is_recorded_as_a_decision(site):
    """`steel:` not `steel` — the colon says a human considered it."""
    assert add("steel", "--no-elements") == 0
    assert "steel:" in site.read_text()


def test_no_elements_says_what_it_costs(site, capsys):
    assert add("steel", "--no-elements") == 0
    assert "atom_types" in capsys.readouterr().out


def test_an_element_name_is_refused_not_stored(site, capsys):
    assert add("gold", "--elements", "gold") == 1
    assert "not an element symbol" in capsys.readouterr().out
    assert "gold" not in C.materials()


def test_one_formula_cannot_describe_two_materials(site, capsys):
    """Applying it to both would put a wrong composition in an archive, which
    nothing downstream can detect."""
    assert add("ni", "cu", "--elements", "Ni") == 1
    assert "ONE material" in capsys.readouterr().out
    assert "ni" not in C.materials()


def test_nothing_is_written_when_the_batch_is_refused(site):
    """Validated before anything is written, as the token check already was.

    Checked through the parser, not by substring: the file's own header
    contains the word "nimbus", so searching it for "ni" always matches.
    """
    add("ni", "cu", "--elements", "Ni")
    C.reload_materials()
    assert not {"ni", "cu"} & C.materials()


# --- carbon ---------------------------------------------------------------


def test_carbon_has_a_formula():
    """The vocabulary already treats support films as real data rather than as
    'test', so leaving them without a formula failed validation on a field the
    token answers."""
    assert C.MATERIAL_ATOM_TYPES["c"] == ("C",)
