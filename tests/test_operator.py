"""Who acquired the data, and the one thing that must never supply it.

Attribution has to be captured where the acquisition happens: the instrument
cannot know it, and the catalog only knows who *deposited* a record, which on
a shared control-PC account is whoever was logged in.
"""

from __future__ import annotations

import json
import warnings

import numpy as np
import pytest

from nimbus.metadata.operator import (
    OPERATOR_ENV_VAR,
    ORCID_ENV_VAR,
    operator_from_env,
    reset_warning_state,
)
from nimbus.metadata.sample import StaticSampleSource
from nimbus.metadata.snapshot import acquisition_metadata
from nimbus.microscopes.mock import MockMicroscope
from nimbus.nxem import build_nxem_tree

SAMPLE = "fkf-tio2-20260808-01"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(OPERATOR_ENV_VAR, raising=False)
    monkeypatch.delenv(ORCID_ENV_VAR, raising=False)
    reset_warning_state()


def _snapshot():
    source = StaticSampleSource(
        {SAMPLE: {"atom_types": "Ti,O",
                  "preparation_date": "2026-08-08T09:00:00+00:00"}}
    )
    mic = MockMicroscope(rng=np.random.default_rng(0))
    return acquisition_metadata(
        mic, sample_id=SAMPLE, parameters={}, sample_source=source
    )


# --- where the identity comes from, and where it must not ------------------


def test_the_login_name_is_never_used_as_the_operator():
    """The single most important thing in this module.

    ``getpass.getuser()`` is already computed in microscopes/tfs/transport.py
    for the run lock and is right there to reuse. But an institute control PC
    is a shared login, so every archive would carry one name whoever was
    actually at the microscope — a field present, plausible and wrong, which
    no downstream reader could detect.
    """
    import ast
    import inspect

    from nimbus.metadata import operator as module

    # Asked of the parsed module, not of its text: the docstring says
    # "getpass" precisely to explain why it is absent, and a grep would trip
    # over the explanation for the rule it is checking.
    tree = ast.parse(inspect.getsource(module))

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "getpass" not in imported, (
        "the login name is being used to identify a person"
    )

    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "getuser" not in called
    assert "getlogin" not in called


def test_unset_yields_no_operator_and_warns_once():
    """Absence is honest and must not stop a run. One warning per process: a
    tilt series is fifty acquisitions, and fifty identical warnings is noise
    nobody reads."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert operator_from_env() is None
        assert operator_from_env() is None
        assert operator_from_env() is None

    relevant = [w for w in caught if OPERATOR_ENV_VAR in str(w.message)]
    assert len(relevant) == 1, f"warned {len(relevant)} times, want exactly 1"
    assert "export" in str(relevant[0].message), "must say how to fix it"


def test_a_name_alone_is_enough(monkeypatch):
    monkeypatch.setenv(OPERATOR_ENV_VAR, "Tara Matsci")
    assert operator_from_env() == {"name": "Tara Matsci"}


def test_an_orcid_travels_with_the_name(monkeypatch):
    monkeypatch.setenv(OPERATOR_ENV_VAR, "Tara Matsci")
    monkeypatch.setenv(ORCID_ENV_VAR, "0000-0002-1825-0097")
    assert operator_from_env() == {
        "name": "Tara Matsci", "orcid": "0000-0002-1825-0097"
    }


def test_whitespace_is_absence(monkeypatch):
    """A key holding "" would claim somebody was recorded when nobody was."""
    monkeypatch.setenv(OPERATOR_ENV_VAR, "   ")
    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        assert operator_from_env() is None


# --- what reaches the archive ----------------------------------------------


def test_the_tree_carries_the_operator(monkeypatch):
    monkeypatch.setenv(OPERATOR_ENV_VAR, "Tara Matsci")
    monkeypatch.setenv(ORCID_ENV_VAR, "0000-0002-1825-0097")

    from nimbus.nxem.build import USER_GROUP_NAME

    tree = build_nxem_tree(_snapshot())
    user = tree.children["entry"].children[USER_GROUP_NAME]
    assert user.nx_class == "NXuser"
    assert user.children["name"].value == "Tara Matsci"

    orcid = user.children["identifier_orcid"]
    assert orcid.value == "0000-0002-1825-0097"
    # ORCID is in NeXus's registered enumeration, so unlike the deliberately
    # local sample scheme it needs no custom declaration.
    assert orcid.attrs.get("type") == "ORCID"
    assert "type_custom" not in orcid.attrs


def test_no_operator_means_no_group_at_all(monkeypatch):
    """An empty NXuser would claim somebody was recorded. NXem declares the
    group minOccurs="0", so absence is valid and is the honest answer."""
    from nimbus.nxem.build import USER_GROUP_NAME

    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        tree = build_nxem_tree(_snapshot())

    assert USER_GROUP_NAME not in tree.children["entry"].children


def test_the_operator_reaches_the_catalog_with_a_concept_iri(monkeypatch):
    """No catalog change was needed — extras_from_tree walks every leaf. That
    is asserted rather than assumed."""
    monkeypatch.setenv(OPERATOR_ENV_VAR, "Tara Matsci")
    monkeypatch.setenv(ORCID_ENV_VAR, "0000-0002-1825-0097")

    from nimbus.catalog import record_from_tree

    record = record_from_tree(
        build_nxem_tree(_snapshot()), sample_id=SAMPLE, run_id="run-1"
    )
    entry = record.extras["entry.user1.name"]
    assert entry["value"] == "Tara Matsci"
    assert "term_iri" in entry, "the binding that makes it readable elsewhere"
    assert record.extras["entry.user1.identifier_orcid"]["value"] == (
        "0000-0002-1825-0097"
    )


# --- nimbus login -----------------------------------------------------------


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A registry and a session path nobody else shares."""
    from nimbus.metadata import operator as module
    from nimbus.metadata.operator import USERS_FILE_ENV_VAR

    monkeypatch.setenv(USERS_FILE_ENV_VAR, str(tmp_path / "users.json"))
    monkeypatch.setattr(module, "SESSION_PATH", tmp_path / "session.json")
    reset_warning_state()
    return tmp_path


def test_a_username_is_case_insensitive_and_path_safe():
    """It names the folder every run lands in, so TPM and tpm must be one
    person rather than two directories."""
    from nimbus.metadata.operator import normalise_username

    assert normalise_username("TPM") == "tpm"
    assert normalise_username("  Tpm  ") == "tpm"
    for bad in ("Tara Matsci", "tp/m", "", "tpm!"):
        with pytest.raises(ValueError):
            normalise_username(bad)


def test_walltime_must_be_stated_and_parses_hpc_style():
    from nimbus.metadata.operator import parse_walltime

    assert parse_walltime("4h").total_seconds() == 4 * 3600
    assert parse_walltime("90m").total_seconds() == 90 * 60
    assert parse_walltime("2h30m").total_seconds() == 2.5 * 3600
    for bad in ("", "4", "forever", "0h"):
        with pytest.raises(ValueError):
            parse_walltime(bad)


def test_a_live_session_supplies_the_operator_and_the_folder(site):
    from nimbus.metadata.operator import (
        current_operator,
        operator_directory,
        parse_walltime,
        start_session,
        write_user,
    )

    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de",
                       "orcid": "0000-0002-1825-0097"})
    start_session("tpm", parse_walltime("4h"))

    assert current_operator() == {
        "name": "Tara Matsci", "email": "t@fkf.mpg.de",
        "orcid": "0000-0002-1825-0097",
    }
    assert operator_directory() == "tpm"


def test_an_expired_session_stops_attributing_but_never_kills_a_run(site):
    """The point of walltime: the NEXT person's data is not credited to the
    last person who logged in.

    Deliberately not HPC's kill-at-walltime. acquisition_metadata runs per
    particle in particle_loop, so refusing would abort a six-hour acquisition
    over a bookkeeping value.
    """
    from datetime import datetime, timedelta, timezone

    from nimbus.metadata import operator as module
    from nimbus.metadata.operator import current_operator, write_user

    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    module.SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    module.SESSION_PATH.write_text(json.dumps({
        "username": "tpm",
        "started_utc": (datetime.now(timezone.utc)
                        - timedelta(hours=5)).isoformat(),
        "walltime_s": 3600,
    }))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert current_operator() is None          # not attributed
    assert any("session for 'tpm'" in str(w.message) for w in caught)
    assert any("nimbus login" in str(w.message) for w in caught)


def test_an_unreadable_session_is_no_session_rather_than_a_crash(site):
    """A session is bookkeeping; a malformed one must not stop an
    acquisition."""
    from nimbus.metadata import operator as module
    from nimbus.metadata.operator import read_session

    module.SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    module.SESSION_PATH.write_text("{not json")
    assert read_session() is None


def test_the_session_wins_over_the_environment(site, monkeypatch):
    from nimbus.metadata.operator import (
        OPERATOR_ENV_VAR,
        current_operator,
        parse_walltime,
        start_session,
        write_user,
    )

    monkeypatch.setenv(OPERATOR_ENV_VAR, "Somebody Else")
    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    start_session("tpm", parse_walltime("4h"))

    assert current_operator()["name"] == "Tara Matsci"


def test_login_does_not_reprompt_for_an_existing_user(site, capsys):
    """Piped stdin would hang or fail if it prompted."""
    import io
    import sys

    from nimbus.metadata.operator import write_user
    from nimbus.tools.login import main

    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    sys.stdin = io.StringIO("")          # nothing to read
    try:
        assert main(["username=tpm", "walltime=90m"]) == 0
    finally:
        sys.stdin = sys.__stdin__
    assert "Creating one" not in capsys.readouterr().out


def test_login_requires_a_walltime(site, capsys):
    from nimbus.tools.login import main

    assert main(["username=tpm"]) == 2
    assert "walltime is required" in capsys.readouterr().out


def test_logout_clears_attribution(site):
    from nimbus.metadata.operator import (
        current_operator,
        parse_walltime,
        start_session,
        write_user,
    )
    from nimbus.tools.login import logout

    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    start_session("tpm", parse_walltime("4h"))
    assert logout([]) == 0

    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        assert current_operator() is None


# --- the registry file: one writer at a time, and the same file afterwards ----------------


def test_a_registry_write_waits_for_another_writer_and_is_then_made(site):
    """S3: read, change, write with no lock: two logins at once lost one of the two entries."""
    import fcntl
    import os
    import threading

    from nimbus.metadata.operator import read_users, write_user

    write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    lock = site / ".users.json.lock"
    held = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(held, fcntl.LOCK_EX)  # another nimbus is in the middle of its write
    written = threading.Event()
    failed: list[BaseException] = []

    def write():
        try:
            write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
        except BaseException as exc:  # noqa: BLE001 - shown by the test
            failed.append(exc)
        written.set()

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert not written.wait(0.5), "written while another writer held the registry"
        assert set(read_users()) == {"tpm"}
    finally:
        fcntl.flock(held, fcntl.LOCK_UN)
        os.close(held)
    assert written.wait(20) and not failed, failed
    writer.join(5)
    assert set(read_users()) == {"tpm", "cyd"}
    assert [p.name for p in site.iterdir() if p.name.startswith(".")] == [], "no lock is left"


def test_a_registry_that_stays_held_is_not_written_without_the_lock(site, monkeypatch):
    import fcntl
    import os

    from nimbus.metadata import operator as module

    module.write_user("tpm", {"name": "Tara Matsci", "email": "t@fkf.mpg.de"})
    before = (site / "users.json").read_bytes()
    monkeypatch.setattr(module, "REGISTRY_LOCK_WAIT_S", 0.3)
    held = os.open(site / ".users.json.lock", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        with pytest.raises(TimeoutError, match="being written by another nimbus"):
            module.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    finally:
        os.close(held)
    assert (site / "users.json").read_bytes() == before


def test_many_processes_writing_the_registry_at_once_lose_nothing(site):
    """S3, across processes: every entry of every writer is there at the end."""
    import os
    import subprocess
    import sys

    from nimbus.metadata.operator import read_users

    script = (
        "import sys\n"
        "from nimbus.metadata.operator import write_user\n"
        "for n in range(8):\n"
        "    write_user(f'w{sys.argv[1]}n{n}', {'name': 'W', 'email': 'w@fkf.example'})\n"
    )
    writers = [subprocess.Popen([sys.executable, "-c", script, str(k)], env=dict(os.environ))
               for k in range(6)]
    assert [w.wait(timeout=120) for w in writers] == [0] * 6
    assert set(read_users()) == {f"w{k}n{n}" for k in range(6) for n in range(8)}
    assert sorted(p.name for p in site.iterdir()) == ["users.json"]


def test_a_registry_that_is_a_link_is_written_through_and_stays_a_link(site, tmp_path):
    """S4: the write replaced the link with a file, and the shared registry it pointed at went stale."""
    import os

    from nimbus.metadata.operator import read_users, write_user

    shared = tmp_path / "shared"
    shared.mkdir()
    real = shared / "registry.json"
    real.write_text(json.dumps({"tpm": {"name": "Tara Matsci", "email": "t@fkf.mpg.de"}}),
                    encoding="utf-8")
    os.chmod(real, 0o664)
    link = site / "users.json"
    os.symlink(real, link)
    write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert link.is_symlink() and os.readlink(link) == str(real)
    assert set(json.loads(real.read_text(encoding="utf-8"))) == {"tpm", "cyd"}
    assert set(read_users()) == {"tpm", "cyd"}
    assert real.stat().st_mode & 0o777 == 0o664
    assert sorted(p.name for p in shared.iterdir()) == ["registry.json"]


def test_a_registry_with_another_name_keeps_both_names(site):
    """S4: a hard-linked registry is written in place: a rename would leave the other name stale."""
    import os

    from nimbus.metadata.operator import write_user

    users = site / "users.json"
    users.write_text("{}", encoding="utf-8")
    os.link(users, site / "also.json")
    inode = users.stat().st_ino
    write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert users.stat().st_ino == inode and users.stat().st_nlink == 2
    assert "cyd" in json.loads((site / "also.json").read_text(encoding="utf-8"))


def test_a_registry_in_a_folder_that_cannot_be_written_is_written_in_place(site, tmp_path):
    """S4: before the rename, a writable file in a read-only folder could be written; it can again."""
    import os

    from nimbus.metadata.operator import read_users, write_user

    folder = tmp_path / "ro"
    folder.mkdir()
    users = folder / "users.json"
    users.write_text("{}", encoding="utf-8")
    os.environ["NIMBUS_USERS_FILE"] = str(users)  # put back by the fixture's monkeypatch
    inode = users.stat().st_ino
    os.chmod(folder, 0o500)
    try:
        write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
        assert users.stat().st_ino == inode
        assert set(read_users()) == {"cyd"}
    finally:
        os.chmod(folder, 0o700)
    assert sorted(p.name for p in folder.iterdir()) == ["users.json"]


def test_login_says_a_registry_cannot_be_written_and_does_not_crash(site, tmp_path, capsys):
    """S4: ``PermissionError`` went uncaught out of ``nimbus login``, as a traceback."""
    import io
    import os
    import sys

    from nimbus.metadata.operator import read_session
    from nimbus.tools.login import main

    folder = tmp_path / "ro"
    folder.mkdir()
    users = folder / "users.json"
    users.write_text("{}", encoding="utf-8")
    os.environ["NIMBUS_USERS_FILE"] = str(users)
    os.chmod(users, 0o400)
    os.chmod(folder, 0o500)
    sys.stdin = io.StringIO("Cyd\ncyd@fkf.example\n\n")
    try:
        assert main(["username=cyd", "walltime=1h"]) == 1
    finally:
        sys.stdin = sys.__stdin__
        os.chmod(folder, 0o700)
        os.chmod(users, 0o600)
    out = capsys.readouterr().out
    assert "not created: the user registry" in out and str(users) in out
    assert "could not be written" in out and "Nothing was changed" in out
    assert users.read_text(encoding="utf-8") == "{}" and read_session() is None


def test_login_says_a_registry_cannot_be_read_and_does_not_crash(site, capsys):
    """N9 (round 5): a registry marked unfinished with no copy beside it left ``nimbus login`` as a traceback."""
    import os
    from pathlib import Path

    from nimbus.metadata.operator import read_session
    from nimbus.tools.login import main

    users = Path(os.environ["NIMBUS_USERS_FILE"])
    users.write_bytes(b"\0" + users.read_bytes()[1:] if users.exists() else b"\0}")
    assert main(["username=cyd", "walltime=1h"]) == 1
    out = capsys.readouterr().out
    assert "not logged in: the user registry" in out and str(users) in out
    assert "could not be read" in out and read_session() is None


def test_a_write_in_place_does_not_mark_the_registry_beside_an_older_copy(site, tmp_path):
    """N7 (round 5): where the copy could not be made fresh, the mark was written beside an
    older one, and a reader in the middle of the write took the older one for the registry."""
    import os

    from nimbus.metadata.operator import _backup_path, write_user

    folder = tmp_path / "ro"
    folder.mkdir()
    users = folder / "users.json"
    users.write_text('{"now": {"name": "Now"}}', encoding="utf-8")
    older = _backup_path(users)
    older.write_text('{"older": {"name": "Older"}}', encoding="utf-8")
    os.environ["NIMBUS_USERS_FILE"] = str(users)  # put back by the fixture's monkeypatch
    os.chmod(older, 0o400)
    os.chmod(folder, 0o500)
    try:
        with pytest.raises(OSError):
            write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
        assert users.read_text(encoding="utf-8") == '{"now": {"name": "Now"}}'
    finally:
        os.chmod(folder, 0o700)
    # One that can be removed is, before the mark: no reader is sent to it.
    os.chmod(folder, 0o700)
    older.unlink()
    older.symlink_to(tmp_path / "elsewhere")  # cannot be written afresh (never through a link)
    os.link(users, folder / "another-name-of-it")  # so it is written in place
    write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert not os.path.lexists(older) and not (tmp_path / "elsewhere").exists()
    assert json.loads(users.read_text(encoding="utf-8")).keys() == {"now", "cyd"}

