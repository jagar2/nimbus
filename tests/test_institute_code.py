"""The institute code is a property of the installation, not of the source.

Three sites run this package from one `main`. A git-tracked site value means
each of them either keeps a permanently dirty tree that conflicts on every
pull, or commits its own setting and imposes it on everyone else — the exact
failure the material list already outgrew, documented in this module two lines
below where the constant used to sit.

Found 2026-09-03: nothing in the codebase had ever called `make_sample_id` with
`institute=`, so LBL's `lbl-` identifiers were typed by hand and nothing checked
them.
"""

from __future__ import annotations

from datetime import date

import pytest

from nimbus.metadata import conventions as C


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(C.INSTITUTE_CODE_ENV_VAR, raising=False)


# --- reading it -----------------------------------------------------------


def test_unset_falls_back_to_the_default(monkeypatch):
    """An existing MPI install must need no change."""
    assert C.institute_code() == C.DEFAULT_INSTITUTE_CODE == "fkf"


def test_the_environment_wins(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert C.institute_code() == "lbl"


def test_it_is_normalised(monkeypatch):
    """Sample ids are lower case, so `LBL` must not mint `LBL-au-...`."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "  LBL  ")
    assert C.institute_code() == "lbl"


def test_a_hyphen_is_refused(monkeypatch):
    """It would be ambiguous with the field separator, and the resulting id
    would parse with the wrong material."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "max-planck")
    with pytest.raises(ValueError, match="no hyphen"):
        C.institute_code()


def test_the_refusal_names_the_variable(monkeypatch):
    """Otherwise the reader goes looking in the source for a constant that is
    no longer the authority."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "bad code")
    with pytest.raises(ValueError, match="NIMBUS_INSTITUTE_CODE"):
        C.institute_code()


def test_it_is_not_cached(monkeypatch):
    """A cheap read. Caching would freeze the value for a long-running
    companion process, and make tests order-dependent."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert C.institute_code() == "lbl"
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "slac")
    assert C.institute_code() == "slac"


# --- minting --------------------------------------------------------------


def test_a_minted_id_uses_this_site(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert C.make_sample_id("au", date(2026, 9, 3), 1) == "lbl-au-20260903-01"


def test_the_default_is_resolved_at_call_time(monkeypatch):
    """THE BUG THIS FIXES. `institute: str = INSTITUTE_CODE` is evaluated once
    at import and frozen into the signature, so no environment variable could
    ever have reached it — the site setting was unreachable by design."""
    import inspect

    default = inspect.signature(C.make_sample_id).parameters["institute"].default
    assert default is None, "a module constant here cannot see the environment"


def test_an_explicit_institute_still_wins(monkeypatch):
    """Minting an id for a collaborator's specimen."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert C.make_sample_id(
        "au", date(2026, 9, 3), 1, institute="fkf"
    ) == "fkf-au-20260903-01"


# --- the mismatch ---------------------------------------------------------


def test_this_site_is_not_foreign(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "fkf")
    assert C.foreign_institute("fkf-au-20260903-01") is None


def test_another_site_is_reported(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "fkf")
    assert C.foreign_institute("lbl-au-20260903-01") == "lbl"


def test_a_foreign_prefix_is_not_an_error(monkeypatch):
    """The institute code records where the specimen was PREPARED, not where it
    is measured. A sample from a collaborating site legitimately keeps its own
    code, so refusing would be wrong — which is why this reports rather than
    raises."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "fkf")
    C.validate_sample_id("lbl-au-20260903-01")   # must not raise


def test_a_typo_is_visible(monkeypatch):
    """The reason the check exists at all: an unguarded prefix means a typo
    attributes an archive to an institute that does not exist, silently and
    permanently."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "fkf")
    assert C.foreign_institute("fkg-au-20260903-01") == "fkg"


def test_a_malformed_id_reports_nothing(monkeypatch):
    """validate_sample_id owns that error; this must not pre-empt it with a
    confusing one about institutes."""
    assert C.foreign_institute("not a sample id") is None


# --- the seam -------------------------------------------------------------


def test_the_constant_is_a_default_not_the_authority():
    """INSTITUTE_CODE is kept so existing imports do not break, but anything
    deciding what to WRITE must call institute_code()."""
    assert C.INSTITUTE_CODE == C.DEFAULT_INSTITUTE_CODE


def test_nothing_in_the_package_reads_the_constant_to_decide(monkeypatch):
    """A regression guard. The whole point is that the site value is read
    through the function; a new call site using the constant would silently
    reintroduce the bug at exactly one site."""
    import pathlib

    root = pathlib.Path(C.__file__).parent.parent
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "conventions.py":
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            text = line.strip().rstrip(",").strip('"')
            if text in {
                "INSTITUTE_CODE", "DEFAULT_INSTITUTE_CODE",
                "INSTITUTE_CODE_ENV_VAR", "institute_code",
            }:
                continue                      # a re-export, not a decision
            if "INSTITUTE_CODE" in line and "ENV_VAR" not in line:
                offenders.append(f"{path.name}:{number}: {line.strip()}")
    assert not offenders, f"read institute_code() instead: {offenders}"


# --- prepared here, measured there ----------------------------------------
#
# Until 2026-09-03 the archive recorded only where a specimen was PREPARED, via
# the sample id's prefix. A sample that travelled between sites was therefore
# indistinguishable from one that never left — which for a package running at
# three institutions on one `main` is a hole in the provenance, not a detail.


def _snapshot(sample_id="fkf-au-20260903-01"):
    from nimbus.metadata.snapshot import acquisition_snapshot
    from nimbus.microscopes.mock import MockMicroscope

    return acquisition_snapshot(MockMicroscope(), sample_id=sample_id)


def test_the_snapshot_records_where_it_was_measured(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert _snapshot()["measured_at_institute"] == "lbl"


def test_measured_at_is_independent_of_the_sample_id(monkeypatch):
    """The whole point. The id says fkf, the site says lbl, and both survive."""
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    snap = _snapshot("fkf-au-20260903-01")
    assert snap["sample"]["identifier_sample"].startswith("fkf-")
    assert snap["measured_at_institute"] == "lbl"


def test_they_agree_for_a_specimen_that_did_not_travel(monkeypatch):
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "fkf")
    snap = _snapshot("fkf-au-20260903-01")
    assert C.foreign_institute(snap["sample"]["identifier_sample"]) is None
    assert snap["measured_at_institute"] == "fkf"


def test_the_location_is_free_text(monkeypatch):
    monkeypatch.setenv(C.INSTRUMENT_LOCATION_ENV_VAR, "Molecular Foundry, LBNL")
    assert C.instrument_location() == "Molecular Foundry, LBNL"


def test_an_unset_location_is_none_not_the_institute_code(monkeypatch):
    """A plausible-looking wrong answer is worse than an absent one: the
    institute code is an ORGANISATION, and NXem's `location` is documented as a
    geographic place, GEOREF preferred."""
    monkeypatch.delenv(C.INSTRUMENT_LOCATION_ENV_VAR, raising=False)
    monkeypatch.setenv(C.INSTITUTE_CODE_ENV_VAR, "lbl")
    assert C.instrument_location() is None


def test_the_location_reaches_the_standard_nxem_slot(monkeypatch):
    """`NXem_instrument/location`, not a nimbus invention — a reader who knows
    NXem and nothing about nimbus should find it."""
    from nimbus.nxem import build_nxem_tree

    monkeypatch.setenv(C.INSTRUMENT_LOCATION_ENV_VAR, "Stuttgart, DE")
    tree = build_nxem_tree(_snapshot())
    instrument = (
        tree.children["entry"].children["measurement"].children["instrument"]
    )
    assert instrument.children["location"].value == "Stuttgart, DE"


def test_an_absent_location_writes_no_field(monkeypatch):
    """Rather than an empty string, which reads as a measured value."""
    from nimbus.nxem import build_nxem_tree

    monkeypatch.delenv(C.INSTRUMENT_LOCATION_ENV_VAR, raising=False)
    tree = build_nxem_tree(_snapshot())
    instrument = (
        tree.children["entry"].children["measurement"].children["instrument"]
    )
    assert "location" not in instrument.children
