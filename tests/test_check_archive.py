"""Checking an archive before it becomes a paper's evidence.

Built 2026-09-03. `validate()` had existed for weeks but was called only from
tests — there was no way to check a real file from the command line, which is
how three invalid LBL archives sat on disk for a day without anyone knowing.
"""

from __future__ import annotations

import pytest

from nimbus.tools.check_archive import KNOWN_FINDINGS, classify

BUG = (
    "WARNING: The required attribute "
    "/entry/measurement/event_00000/image/image_2d/@AXISNAME_indices "
    "hasn't been supplied."
)
REAL = "WARNING: The required field /entry/sample/atom_types hasn't been supplied."
VERDICT = (
    "WARNING: Invalid: The entry `entry` in file `x.nxs` is NOT valid "
    "according to the `NXem` application definition."
)


def test_a_real_finding_is_new():
    new, known = classify([REAL])
    assert new == [REAL]
    assert not known


def test_the_pynxtools_bug_is_known_not_new():
    """Reporting a validator bug identically to a defect in the file trains the
    reader to ignore both."""
    new, known = classify([BUG])
    assert not new
    assert known == {"AXISNAME_indices": 1}


def test_repeats_are_counted_not_listed():
    """It fires once per axis per event, so a three-event run reports it six
    times — which buries the one line that matters."""
    _new, known = classify([BUG] * 6)
    assert known == {"AXISNAME_indices": 6}


def test_the_closing_verdict_is_not_a_finding():
    """It restates the findings above it. Counting it makes one defect look
    like two, and makes a file with only known findings look broken."""
    new, known = classify([BUG, VERDICT])
    assert not new
    assert VERDICT not in str(new)


def test_a_real_finding_survives_alongside_the_known_ones():
    """The case that matters: the LBL archives had six of the bug and one real
    defect, and the real one has to be visible."""
    new, known = classify([BUG, BUG, REAL, VERDICT])
    assert new == [REAL]
    assert known == {"AXISNAME_indices": 2}


def test_every_known_finding_carries_its_reason():
    """Each entry is a finding a reader will stop looking at, so each has to be
    a decision somebody made rather than a nuisance somebody silenced."""
    for marker, why in KNOWN_FINDINGS.items():
        assert len(why) > 40, f"{marker} needs a real explanation"


def test_the_known_list_stays_short():
    """A growing suppression list is how a validator stops meaning anything."""
    assert len(KNOWN_FINDINGS) <= 3


# --- the whole-file path --------------------------------------------------


def test_an_unreadable_file_is_reported_not_raised(tmp_path, capsys):
    from nimbus.tools.check_archive import main

    broken = tmp_path / "broken.nxs"
    broken.write_text("not hdf5")
    assert main([str(broken)]) == 1
    assert "UNREADABLE" in capsys.readouterr().out


def test_a_directory_is_searched(tmp_path, capsys):
    from nimbus.tools.check_archive import main

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "one.nxs").write_text("not hdf5")
    (tmp_path / "a" / "two.nxs").write_text("not hdf5")
    main([str(tmp_path)])
    assert "2 archive(s) checked" in capsys.readouterr().out


def test_nothing_found_is_not_a_pass(tmp_path, capsys):
    """An empty directory must not read as "all clean" — that is exactly the
    mistake this command exists to prevent."""
    from nimbus.tools.check_archive import main

    assert main([str(tmp_path)]) == 2
    assert "No .nxs files found" in capsys.readouterr().out


def test_a_path_that_does_not_exist_says_so(tmp_path, capsys):
    """It used to fall through to the file branch and reach h5py, which
    reported "unable to synchronously open file" — an HDF5 error for what is a
    typo, sending the reader to inspect an archive that was never there."""
    from nimbus.tools.check_archive import main

    assert main([str(tmp_path / "not-a-real-sample")]) == 2
    out = capsys.readouterr().out
    assert "NO SUCH PATH" in out
    assert "Unable to synchronously open" not in out


def test_it_lists_what_the_parent_does_contain(tmp_path, capsys):
    """The next question is always "then where is it?", and the answer is
    usually one directory along."""
    from nimbus.tools.check_archive import main

    (tmp_path / "tpm").mkdir()
    (tmp_path / "other-user").mkdir()
    main([str(tmp_path / "fkf-magical-20260907-01")])
    assert "tpm" in capsys.readouterr().out
