"""Personal sign-in, end to end: the real commands in a child process, against stand-ins.

``nimbus login``, ``logout``, ``deposit`` and ``check-catalog`` are run as a
person runs them, with ``NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1``, against
the suite's stand-in instance (``tests/acceptance/dataerai_server.py``), its
stand-in SDK (``tests/acceptance/stand_in_sdk.py``, in its ``environment``
mode, which resolves a sign-in as the SDK was measured to) and a stand-in of
Dataerai's command (``tests/stand_in_dataerai_cli.py``), which models only
what was measured and refuses to store a sign-in unless the keyring is out of
reach.

The instance has two accounts, told apart by token, as a real one's are: the
server answers ``GET /api/me/`` with the account whose token the request
carried. Every request it received is kept with its token, so a test can say
whose token went where.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from .acceptance.dataerai_server import Canned, DataeraiServer, Received, StorageServer
from .acceptance.outside import (
    PYTHON,
    RunOnDisk,
    copy_run,
    make_run,
    read_manifest,
    shows_secret,
    subprocess_env,
)
from .acceptance.stand_in_sdk import DAEMON_TOKEN, StandInSdk
from .acceptance.stand_in_sdk import install as install_sdk
from .stand_in_dataerai_cli import StandInCli, sign_in_by_hand
from .stand_in_dataerai_cli import install as install_cli

TOKEN_ADA = "drai_ada7Qm2xVb9LkR4tYw8ZpC3nHs6JdF1gUe5oAi0"
TOKEN_BOB = "drai_bob3Nf8wKc1PzX6vRt2YqL9mGh4SjD7aEu0oBi5"
REFRESH_ADA = "stand-in-refresh-ada-5Jw2Xk9QbV7nLr3T"

ADA = {"id": "11111111-aaaa-4aaa-8aaa-111111111111", "email": "ada@example.org",
       "name": "Ada Lovelace"}
BOB = {"id": "22222222-bbbb-4bbb-8bbb-222222222222", "email": "bob@example.org",
       "name": "Bob Burnell"}

BATTERY = ("aaaaaaaa-0000-4000-8000-00000000000a", "aaaaaaaa-0000-4000-8000-0000000000c1")
CATALYSIS = ("bbbbbbbb-0000-4000-8000-00000000000b", "bbbbbbbb-0000-4000-8000-0000000000c2")

SWITCH = "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"


def _bearer(request: Received) -> str | None:
    values = request.header_values("Authorization")
    if len(values) == 1 and values[0].startswith("Bearer "):
        return values[0][len("Bearer "):]
    return None


class Site:
    """One control PC: a home, a site folder, the stand-ins, and the instance."""

    def __init__(self, tmp_path: Path):
        # A short path of its own: the person's daemon socket lies in their
        # store, and a Unix socket's path has room for some 100 bytes.
        self.home = Path(tempfile.mkdtemp(prefix="nps-"))
        os.chmod(self.home, 0o700)
        self.folder = tmp_path / "site"
        self.folder.mkdir()
        self.data = tmp_path / "data"
        self.data.mkdir()
        self.users_file = self.folder / "users.json"
        self.users_file.write_text(json.dumps({
            "ada": {"name": "Ada Lovelace", "email": "ada@fkf.example",
                    "orcid": "0000-0002-1825-0097"},
            "bob": {"name": "Bob Burnell", "email": "bob@fkf.example"},
        }), encoding="utf-8")
        self.projects_file = self.folder / "dataerai-projects.json"
        self.projects_file.write_text(json.dumps({
            "battery": {"project": BATTERY[0], "collection": BATTERY[1]},
            "catalysis": {"project": CATALYSIS[0], "collection": CATALYSIS[1]},
        }), encoding="utf-8")
        self.server = DataeraiServer(TOKEN_ADA).start()
        self.server.accept_token(TOKEN_BOB)
        self.server.accept_token(DAEMON_TOKEN)
        self.storage = StorageServer().start()
        self.server.storage = self.storage
        for (project, collection), name in ((BATTERY, "Battery"), (CATALYSIS, "Catalysis")):
            self.server.add_project(project, name)
            self.server.add_collection(collection, f"{name} runs", project)
        self.url = self.server.url
        self.accounts = {TOKEN_ADA: ADA, TOKEN_BOB: BOB}
        #: How often the instance was asked whose a token is, and, where
        #: set, what the second and later askings wait for: the first is
        #: Dataerai's own command's, the second is nimbus's.
        self.me_asked = 0
        self.me_waits: threading.Event | None = None
        self.server.respond(self._me)
        self.sdk: StandInSdk = install_sdk(
            tmp_path / "stand-in-sdk", mode="environment", watch=[TOKEN_ADA, TOKEN_BOB])
        self.cli: StandInCli = install_cli(
            tmp_path / "bin", PYTHON, watch=[TOKEN_ADA, TOKEN_BOB])
        self.said: list[str] = []

    def _me(self, request: Received) -> Canned | None:
        if request.path == "/api/me/" and request.method == "GET":
            account = self.accounts.get(_bearer(request) or "")
            self.me_asked += 1
            if self.me_waits is not None and self.me_asked >= 2:
                self.me_waits.wait(60)
            if account is not None:
                return Canned(200, dict(account))
        return None

    def stop(self) -> None:
        self.server.stop()
        self.storage.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    # --- the environment and the commands ---------------------------------------

    def variables(self, **changes: str | None) -> dict[str, str]:
        env: dict[str, str | None] = {
            "NIMBUS_CATALOG_BACKEND": "dataerai",
            "NIMBUS_CATALOG_HOST": self.url,
            SWITCH: "1",
            "NIMBUS_USERS_FILE": str(self.users_file),
            "NIMBUS_DATA_ROOT": str(self.data),
            "PYTHONPATH": str(self.sdk.root),
            "PATH": f"{self.cli.bin}{os.pathsep}{os.environ.get('PATH', '')}",
        }
        env.update(changes)
        return {k: v for k, v in env.items() if v is not None}

    def nimbus(self, *args: str, stdin: str = "", **changes: str | None,
               ) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [PYTHON, "-W", "ignore", "-m", "nimbus.tools", *args],
            env=subprocess_env(self.variables(**changes), self.home), cwd=str(self.home),
            input=stdin, capture_output=True, text=True, timeout=180, check=False)
        self.said.append(done.stdout + done.stderr)
        return done

    def login(self, username: str, project: str, token: str, *, confirm: str = "yes",
              walltime: str = "1h") -> subprocess.CompletedProcess[str]:
        return self.nimbus("login", f"username={username}", f"walltime={walltime}",
                           f"project={project}", "signin=pat", stdin=f"{token}\n{confirm}\n")

    # --- what is on disk ------------------------------------------------------------

    def store(self, username: str) -> Path:
        return self.home / ".nimbus" / "dataerai" / username

    def credentials(self, username: str) -> Path:
        return self.store(username) / "dataerai" / "credentials"

    def session(self) -> dict[str, Any] | None:
        path = self.home / ".nimbus" / "session.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def end_booking(self) -> None:
        """Make the session's walltime have passed, as time would."""
        path = self.home / ".nimbus" / "session.json"
        session = json.loads(path.read_text(encoding="utf-8"))
        session["started_utc"] = (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()
        path.write_text(json.dumps(session), encoding="utf-8")

    def users(self) -> dict[str, Any]:
        return json.loads(self.users_file.read_text(encoding="utf-8"))

    # --- what the instance saw --------------------------------------------------------

    def requests_with(self, token: str) -> list[Received]:
        return [r for r in self.server.requests() if _bearer(r) == token]

    def assets_in(self, project: str) -> list[dict[str, Any]]:
        return [a for a in self.server.assets.values() if a.get("owner_project_id") == project
                or a.get("owner_id") == project]

    def no_token_was_shown(self) -> None:
        """No command printed a token, or a run of 12 characters of one, and none reached an
        argument or a variable of Dataerai's command or SDK."""
        everything = "\n".join(self.said)
        for token in (TOKEN_ADA, TOKEN_BOB, REFRESH_ADA):
            assert shows_secret(everything, token) == [], everything
        for call in self.cli.calls():
            assert call["argv_holds"] == [], call
            assert call["env_holds"] == [], call
        for call in self.sdk.calls():
            assert call.get("env_holds", []) == [], call


@pytest.fixture
def site(tmp_path: Path):
    made = Site(tmp_path)
    try:
        yield made
    finally:
        made.stop()


@pytest.fixture(scope="module")
def _template(tmp_path_factory: pytest.TempPathFactory) -> RunOnDisk:
    """A completed mock run, made once with no catalogue and nobody logged in."""
    return make_run(tmp_path_factory.mktemp("personal-run-template"))


@pytest.fixture
def run(_template: RunOnDisk, tmp_path: Path) -> RunOnDisk:
    return copy_run(_template, tmp_path / "runs")


def _second(run: RunOnDisk, tmp_path: Path) -> RunOnDisk:
    """Another run of another sample, so two deposits make two records."""
    other = copy_run(run, tmp_path / "runs-2")
    manifest = read_manifest(other.directory)
    manifest["run_id"] = manifest["run_id"] + "b"
    (other.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    return other


# --- two people, two tokens, two projects -----------------------------------------------


def test_two_people_in_turn_deposit_under_their_own_tokens_into_their_own_projects(
        site: Site, run: RunOnDisk, tmp_path: Path):
    other = _second(run, tmp_path)  # copied before the first is deposited
    first = site.login("ada", "battery", TOKEN_ADA)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "First Dataerai sign-in of nimbus user 'ada'" in first.stdout
    assert ADA["id"] in first.stdout and "Ada Lovelace" in first.stdout
    assert site.session()["project"] == "battery"
    assert site.users()["ada"]["dataerai"][site.server.url]["user_id"] == ADA["id"]
    # The store is private, and so is the sign-in in it.
    for folder in (site.home / ".nimbus" / "dataerai", site.store("ada"),
                   site.store("ada") / "dataerai"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder
    assert stat.S_IMODE(site.credentials("ada").stat().st_mode) == 0o600

    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "as ada, into the project battery" in done.stdout
    ada_requests = len(site.server.requests())
    assert site.requests_with(TOKEN_BOB) == []

    second = site.login("bob", "catalysis", TOKEN_BOB)
    assert second.returncode == 0, second.stdout + second.stderr
    # Ada was signed out of this PC before Bob was signed in.
    assert "ada: signed out of Dataerai on this PC" in second.stdout
    assert not site.credentials("ada").exists()
    assert site.credentials("bob").exists()

    done = site.nimbus("deposit", str(other.directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "as bob, into the project catalysis" in done.stdout

    # Neither token was ever sent for the other: Ada's only before Bob's login,
    # Bob's only after it, and each asset lies in its own person's project.
    requests = site.server.requests()
    assert all(_bearer(r) == TOKEN_ADA for r in requests[:ada_requests])
    assert all(_bearer(r) == TOKEN_BOB for r in requests[ada_requests:])
    battery, catalysis = site.assets_in(BATTERY[0]), site.assets_in(CATALYSIS[0])
    assert len(battery) == 1 and len(catalysis) == 1
    by_ada = battery[0]["metadata"]["nimbus_deposit"]
    assert by_ada["deposited_by"] == {"username": "ada", "dataerai_user_id": ADA["id"]}
    assert by_ada["project"] == "battery"
    by_bob = catalysis[0]["metadata"]["nimbus_deposit"]
    assert by_bob["deposited_by"] == {"username": "bob", "dataerai_user_id": BOB["id"]}
    for request in requests:
        body = request.json()
        if isinstance(body, dict) and body.get("owner_id") in (BATTERY[0], CATALYSIS[0]):
            assert _bearer(request) == (TOKEN_ADA if body["owner_id"] == BATTERY[0]
                                        else TOKEN_BOB)
    # Each manifest now says where its run went and who deposited it.
    assert read_manifest(run.directory)["dataerai"]["project_name"] == "battery"
    assert read_manifest(run.directory)["deposit"]["deposited_by"] == "ada"
    assert read_manifest(other.directory)["dataerai"]["project"] == CATALYSIS[0]
    site.no_token_was_shown()


def test_a_second_deposit_by_the_same_person_writes_nothing_more(site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert site.nimbus("deposit", str(run.directory)).returncode == 0
    writes = [r for r in site.server.requests() if r.method not in ("GET", "HEAD")]
    again = site.nimbus("deposit", str(run.directory))
    assert again.returncode == 0, again.stdout + again.stderr
    after = [r for r in site.server.requests() if r.method not in ("GET", "HEAD")]
    assert len(after) == len(writes), [f"{r.method} {r.path}" for r in after[len(writes):]]


# --- logout and expiry --------------------------------------------------------------------


def test_logout_removes_the_sign_in_and_it_is_not_used_afterwards(site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    out = site.nimbus("logout")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "ada: signed out of Dataerai on this PC" in out.stdout
    assert "Dataerai's own sign-out" in out.stdout
    assert "It was not revoked on the server" in out.stdout
    assert "logged out ada" in out.stdout
    assert not site.credentials("ada").exists()
    assert site.session() is None
    assert site.cli.calls("auth", "logout")[-1]["xdg_config_home"] == str(site.store("ada"))

    seen = len(site.server.requests())
    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "nobody is logged in" in done.stdout
    assert len(site.server.requests()) == seen
    site.no_token_was_shown()


def test_logout_removes_the_sign_in_when_the_instance_cannot_be_reached(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    site.server.stop()
    out = site.nimbus("logout")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "the sign-in is gone from this PC" in out.stdout
    assert not site.credentials("ada").exists()


def test_logout_removes_the_sign_in_without_dataerais_command(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    (site.cli.bin / "dataerai").unlink()
    out = site.nimbus("logout", PATH=f"{site.cli.bin}{os.pathsep}/usr/bin{os.pathsep}/bin")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Dataerai's command is not installed, so nimbus removed the stored sign-in itself" \
        in out.stdout
    assert not site.credentials("ada").exists()


@pytest.mark.parametrize("command", ["deposit", "check-catalog", "login", "login-other"])
def test_an_ended_booking_is_signed_out_before_anything_else_and_its_sign_in_never_used(
        site: Site, run: RunOnDisk, command: str):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert site.credentials("ada").exists()
    site.end_booking()
    seen = len(site.requests_with(TOKEN_ADA))

    if command == "deposit":
        done = site.nimbus("deposit", str(run.directory))
        assert done.returncode == 1
        assert "ended" in done.stdout and "never used" in done.stdout
    elif command == "check-catalog":
        done = site.nimbus("check-catalog")
        assert done.returncode == 1
        assert "The session had ended" in done.stdout
    elif command == "login":
        done = site.nimbus("login")
        assert done.returncode == 1
        assert "The earlier session had ended" in done.stdout
    else:
        done = site.login("bob", "catalysis", TOKEN_BOB)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "The earlier session had ended" in done.stdout
    assert "ada: signed out of Dataerai on this PC" in done.stdout, done.stdout
    assert not site.credentials("ada").exists()
    assert len(site.requests_with(TOKEN_ADA)) == seen
    site.no_token_was_shown()


def test_a_sign_in_left_behind_with_no_session_is_not_picked_up_by_typing_the_username(
        site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    (site.home / ".nimbus" / "session.json").unlink()
    # Somebody types ada's username, with a token that is not ada's.
    done = site.login("ada", "battery", TOKEN_BOB)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ada: signed out of Dataerai on this PC" in done.stdout
    assert "is not the account of 'ada'" in done.stdout
    assert site.session() is None
    assert not site.credentials("ada").exists()


def test_a_login_that_extends_a_live_booking_keeps_the_sign_in(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    logins = len(site.cli.calls("auth", "login"))
    again = site.nimbus("login", "username=ada", "walltime=2h", "project=catalysis")
    assert again.returncode == 0, again.stdout + again.stderr
    assert len(site.cli.calls("auth", "login")) == logins
    assert site.session()["project"] == "catalysis"
    assert site.credentials("ada").exists()


def test_an_extension_that_cannot_reach_the_instance_leaves_the_live_sign_in(site: Site):
    """S1 (round 5): the stored sign-in could not be checked, a new one was begun, and its
    failure signed out the live session's valid sign-in, saying only "not logged in"."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    logins = len(site.cli.calls("auth", "login"))
    session = (site.home / ".nimbus" / "session.json").read_bytes()
    site.server.stop()
    again = site.nimbus("login", "username=ada", "walltime=2h", "project=catalysis",
                        "signin=pat", NIMBUS_CATALOG_DATAERAI_TIMEOUT_S="1")
    assert again.returncode == 1, again.stdout + again.stderr
    assert "not logged in again" in again.stdout, again.stdout
    assert "The booking was not extended" in again.stdout and "as they were" in again.stdout
    assert len(site.cli.calls("auth", "login")) == logins
    assert site.cli.calls("auth", "logout") == []
    assert site.credentials("ada").exists(), "the live session's sign-in was removed"
    assert (site.home / ".nimbus" / "session.json").read_bytes() == session


def test_an_extension_whose_new_sign_in_fails_says_the_session_holds_none(site: Site):
    """S1 (round 5): the instance refuses the stored sign-in, the new one fails, and the
    session that stays live holds no sign-in: the refusal has to say so."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    session = (site.home / ".nimbus" / "session.json").read_bytes()
    logins = len(site.cli.calls("auth", "login"))
    site.server.respond(lambda request: Canned(401, {"detail": "Invalid token."})
                        if request.path == "/api/me/" else None)
    again = site.nimbus("login", "username=ada", "walltime=2h", "project=battery",
                        "signin=pat", stdin=f"{TOKEN_ADA}\n")
    assert again.returncode == 1, again.stdout + again.stderr
    assert len(site.cli.calls("auth", "login")) == logins + 1
    assert not site.credentials("ada").exists()
    assert "ada: signed out of Dataerai on this PC" in again.stdout, again.stdout
    assert "The booking was not extended" in again.stdout
    assert "holds no Dataerai sign-in now: log in again to deposit" in again.stdout
    assert (site.home / ".nimbus" / "session.json").read_bytes() == session
    site.no_token_was_shown()


# --- the binding (D17) -------------------------------------------------------------------


def test_the_first_binding_needs_a_yes_and_without_it_nothing_is_bound(site: Site):
    done = site.login("ada", "battery", TOKEN_ADA, confirm="no")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the binding was not confirmed" in done.stdout
    assert "dataerai" not in site.users()["ada"]
    assert site.session() is None
    assert not site.credentials("ada").exists()


def test_a_sign_in_that_is_another_account_is_refused_at_login_naming_both(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert site.nimbus("logout").returncode == 0
    done = site.login("ada", "battery", TOKEN_BOB)
    assert done.returncode == 1, done.stdout + done.stderr
    for text in (ADA["id"], "Ada Lovelace", BOB["id"], "Bob Burnell"):
        assert text in done.stdout, done.stdout
    assert "ada@example.org" not in done.stdout and "bob@example.org" not in done.stdout
    assert site.session() is None
    assert not site.credentials("ada").exists()
    assert site.users()["ada"]["dataerai"][site.server.url]["user_id"] == ADA["id"]
    site.no_token_was_shown()


def test_a_mismatch_at_the_deposit_sends_nothing_and_signs_the_store_out(
        site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    # Someone signs Bob's account in to Ada's store by hand, with Dataerai's own command.
    assert sign_in_by_hand(site.cli, PYTHON, site.store("ada"), site.server.url, TOKEN_BOB) == 0
    seen = len(site.server.requests())

    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 1, done.stdout + done.stderr
    for text in (ADA["id"], "Ada Lovelace", BOB["id"], "Bob Burnell"):
        assert text in done.stdout, done.stdout
    # The one request made with it asked whose it was. Nothing else was sent.
    sent = site.server.requests()[seen:]
    assert [(r.method, r.path) for r in sent] == [("GET", "/api/me/")]
    assert site.server.assets == {}
    assert not site.credentials("ada").exists()
    assert "deposit" not in read_manifest(run.directory) or \
        read_manifest(run.directory)["deposit"].get("identifier") is None
    site.no_token_was_shown()


def test_two_nimbus_users_cannot_be_bound_to_one_dataerai_account(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = site.login("bob", "battery", TOKEN_ADA)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "already bound to the nimbus user 'ada'" in done.stdout
    assert "dataerai" not in site.users()["bob"]
    assert not site.credentials("bob").exists()


def test_unbinding_is_a_step_of_its_own_and_the_next_login_binds_again(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    refused = site.nimbus("login", "unbind=ada", stdin="no\n")
    assert refused.returncode == 1 and "not unbound" in refused.stdout
    assert "dataerai" in site.users()["ada"]

    done = site.nimbus("login", "unbind=ada", stdin="ada\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "dataerai" not in site.users()["ada"]
    assert not site.credentials("ada").exists()
    assert site.session() is None

    again = site.login("ada", "battery", TOKEN_BOB)
    assert again.returncode == 0, again.stdout + again.stderr
    assert site.users()["ada"]["dataerai"][site.server.url]["user_id"] == BOB["id"]


# --- refusals of what personal sign-in replaces ----------------------------------------------


@pytest.mark.parametrize("variable", ["NIMBUS_CATALOG_PAT", "DATAERAI_TOKEN",
                                      "DATAERAI_CREDENTIALS_JSON"])
def test_a_shared_credential_is_refused_by_name_and_nothing_is_sent(
        site: Site, run: RunOnDisk, variable: str):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    seen = len(site.server.requests())
    shared = {variable: TOKEN_BOB}

    done = site.nimbus("deposit", str(run.directory), **shared)
    assert done.returncode == 1, done.stdout + done.stderr
    assert variable in done.stdout and "personal" in done.stdout.lower()
    check = site.nimbus("check-catalog", **shared)
    assert check.returncode == 2 and variable in check.stdout
    login = site.nimbus("login", "username=bob", "walltime=1h", "project=battery",
                        "signin=pat", stdin=f"{TOKEN_BOB}\nyes\n", **shared)
    assert login.returncode == 2 and variable in login.stdout
    assert len(site.server.requests()) == seen
    site.no_token_was_shown()


@pytest.mark.parametrize("variable", ["NIMBUS_CATALOG_DATAERAI_PROJECT",
                                      "NIMBUS_CATALOG_DATAERAI_COLLECTION"])
def test_the_pc_wide_place_is_refused_by_name(site: Site, run: RunOnDisk, variable: str):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    seen = len(site.server.requests())
    done = site.nimbus("deposit", str(run.directory), **{variable: CATALYSIS[0]})
    assert done.returncode == 1 and variable in done.stdout
    assert len(site.server.requests()) == seen


def test_a_project_that_is_not_in_the_sites_list_starts_no_session(site: Site):
    done = site.login("ada", "polymers", TOKEN_ADA)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "battery, catalysis" in done.stdout
    assert site.session() is None and site.server.requests() == []
    missing = site.nimbus("login", "username=ada", "walltime=1h", "signin=pat",
                          stdin=f"{TOKEN_ADA}\nyes\n")
    assert missing.returncode == 2 and "project is required" in missing.stdout


def test_without_dataerais_command_login_says_how_to_install_it(site: Site):
    (site.cli.bin / "dataerai").unlink()
    done = site.nimbus("login", "username=ada", "walltime=1h", "project=battery", "signin=pat",
                       stdin=f"{TOKEN_ADA}\nyes\n",
                       PATH=f"{site.cli.bin}{os.pathsep}/usr/bin{os.pathsep}/bin")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "pip install 'nimbus[dataerai]'" in done.stdout
    assert site.session() is None
    site.no_token_was_shown()


def test_without_the_sdk_login_says_how_to_install_it(site: Site, tmp_path: Path):
    empty = tmp_path / "no-sdk"
    empty.mkdir()
    done = site.nimbus("login", "username=ada", "walltime=1h", "project=battery", "signin=pat",
                       stdin=f"{TOKEN_ADA}\nyes\n", PYTHONPATH=str(empty))
    if "pip install 'nimbus[dataerai]'" not in done.stdout:
        pytest.skip("Dataerai's real SDK is installed in this environment")
    assert done.returncode == 1
    assert site.session() is None
    assert not site.credentials("ada").exists()


def test_a_token_the_instance_refuses_starts_no_session(site: Site):
    done = site.login("ada", "battery", "drai_notAtokenTheInstanceKnows0000000000000")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "did not sign 'ada' in" in done.stdout
    assert site.session() is None
    assert not site.credentials("ada").exists()


def test_an_instance_that_gives_the_token_back_as_a_name_does_not_make_it_show(
        site: Site, run: RunOnDisk):
    """The account's display name is the instance's to choose, and is shown at login,
    by ``nimbus login``, by ``check-catalog`` and in a mismatch: never with the token in it."""
    site.accounts[TOKEN_ADA] = {**ADA, "name": f"Ada {TOKEN_ADA} Lovelace"}
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert site.nimbus("login").returncode == 0
    assert site.nimbus("check-catalog").returncode == 0
    assert site.nimbus("deposit", str(run.directory)).returncode == 0
    assert site.nimbus("logout").returncode == 0
    site.accounts[TOKEN_BOB] = {**BOB, "name": f"Bob {TOKEN_BOB}"}
    assert site.login("ada", "battery", TOKEN_BOB).returncode == 1
    site.no_token_was_shown()
    assert TOKEN_ADA not in site.users_file.read_text(encoding="utf-8")


# --- the device flow ----------------------------------------------------------------------


def test_the_device_flow_signs_a_person_in_and_shows_the_code_and_no_token(site: Site):
    site.cli.configure(watch=[TOKEN_ADA, REFRESH_ADA],
                       device={"access_token": TOKEN_ADA, "refresh_token": REFRESH_ADA})
    done = site.nimbus("login", "username=ada", "walltime=1h", "project=battery",
                       stdin="yes\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Enter code: O5Z5-NTPM" in done.stdout
    assert f"{site.server.url}/activate/" in done.stdout
    login = site.cli.calls("auth", "login")[-1]
    assert login["argv"][2:4] == ["--server", site.server.url]
    assert "--device" in login["argv"]
    assert login["xdg_config_home"] == str(site.store("ada"))
    assert login["dataerai_env"] == []
    assert site.session()["username"] == "ada"
    site.no_token_was_shown()


def test_a_device_flow_nobody_approves_starts_no_session(site: Site):
    done = site.nimbus("login", "username=ada", "walltime=1h", "project=battery")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "did not sign 'ada' in" in done.stdout
    assert site.session() is None


# --- nimbus login with no arguments, and check-catalog -----------------------------------------


def test_login_with_no_arguments_says_who_which_project_how_long_and_whether_signed_in(
        site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    shown = site.nimbus("login")
    assert shown.returncode == 0, shown.stdout + shown.stderr
    assert "remaining" in shown.stdout and "ada — Ada Lovelace" in shown.stdout
    assert "project: battery" in shown.stdout
    assert f"signed in at {site.server.url} as Ada Lovelace ({ADA['id']})" in shown.stdout
    assert str(site.store("ada")) in shown.stdout

    site.credentials("ada").unlink()
    gone = site.nimbus("login")
    assert gone.returncode == 1 and "the sign-in is NOT valid" in gone.stdout
    site.no_token_was_shown()


def test_check_catalog_says_who_where_whose_account_and_that_the_binding_holds(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = site.nimbus("check-catalog")
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "personal sign-in: on" in out
    assert "logged in: ada — Ada Lovelace" in out
    assert f"project: battery (project {BATTERY[0]}, parent collection {BATTERY[1]})" in out
    assert f"sign-in store: {site.store('ada')}" in out
    assert f"Ada Lovelace ({ADA['id']})" in out and "the binding holds" in out
    assert "Only reads were sent" in out
    assert {r.method for r in site.server.requests()} == {"GET"}

    places = site.nimbus("check-catalog", "--places")
    assert places.returncode == 0, places.stdout + places.stderr
    assert BATTERY[0] in places.stdout and CATALYSIS[0] in places.stdout
    assert BATTERY[1] in places.stdout
    site.no_token_was_shown()


def test_check_catalog_fails_where_the_store_holds_another_account(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert sign_in_by_hand(site.cli, PYTHON, site.store("ada"), site.server.url, TOKEN_BOB) == 0
    done = site.nimbus("check-catalog")
    assert done.returncode == 1, done.stdout + done.stderr
    assert BOB["id"] in done.stdout and ADA["id"] in done.stdout
    assert not site.credentials("ada").exists()
    site.no_token_was_shown()


def test_check_catalog_with_nobody_logged_in_says_what_to_run(site: Site):
    done = site.nimbus("check-catalog")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "nobody is logged in" in done.stdout and "nimbus login" in done.stdout
    assert site.server.requests() == []


def test_check_catalog_write_runs_with_the_persons_sign_in(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    site.sdk.daemon(site.server.url, user_id=ADA["id"])
    done = site.nimbus("check-catalog", "--write")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Every assumption held" in done.stdout
    # Every request was Ada's, or her own daemon's (the stand-in daemon has
    # a sign-in of its own to tell its requests apart).
    assert {_bearer(r) for r in site.server.requests()} == {TOKEN_ADA, DAEMON_TOKEN}
    assert site.requests_with(TOKEN_BOB) == []
    site.no_token_was_shown()


# --- the manifest, and a deposit by someone else ---------------------------------------------

ACQUIRE = (
    "import sys, warnings\n"
    "warnings.simplefilter('ignore')\n"
    "import numpy as np\n"
    "from nimbus.experiments.single_frame import run_single_frame\n"
    "from nimbus.microscopes.mock import MockMicroscope\n"
    "r = run_single_frame(MockMicroscope(rng=np.random.default_rng(0)),\n"
    "                     sample_id='fkf-tio2-20260808-01', shape=(16, 16), dwell=1e-5)\n"
    "print(r.directory)\n"
)


def _acquire(site: Site) -> Path:
    done = subprocess.run(
        [PYTHON, "-c", ACQUIRE], env=subprocess_env(site.variables(), site.home),
        cwd=str(site.home), capture_output=True, text=True, timeout=180, check=False)
    site.said.append(done.stdout + done.stderr)
    assert done.returncode == 0, done.stdout + done.stderr
    return Path(done.stdout.strip().splitlines()[-1])


def test_a_run_records_who_acquired_it_and_its_project_and_deposits_itself_there(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    directory = _acquire(site)
    manifest = read_manifest(directory)
    assert manifest["acquired_by"] == "ada"
    assert manifest["dataerai"] == {"host": site.server.url, "project_name": "battery",
                                    "project": BATTERY[0], "collection": BATTERY[1]}
    assert manifest["deposit"]["error"] is None, manifest["deposit"]
    assert manifest["deposit"]["deposited_by"] == "ada"
    asset = site.assets_in(BATTERY[0])[0]
    # N21: everyone who deposited is named, oldest first, each with when.
    (depositor,) = asset["metadata"]["nimbus_deposit"].pop("depositors")
    assert (depositor["username"], depositor["dataerai_user_id"]) == ("ada", ADA["id"])
    assert depositor["utc"]
    assert asset["metadata"]["nimbus_deposit"] == {
        "deposited_by": {"username": "ada", "dataerai_user_id": ADA["id"]},
        "acquired_by": {"username": "ada", "name": "Ada Lovelace",
                        "orcid": "0000-0002-1825-0097"},
        "project": "battery",
    }
    site.no_token_was_shown()


def test_with_nobody_signed_in_a_run_is_archived_and_its_manifest_says_why_not_deposited(
        site: Site):
    directory = _acquire(site)
    manifest = read_manifest(directory)
    assert manifest["complete"] is True
    assert (directory / "acquisition.nxs").exists()
    assert manifest["deposit"]["identifier"] is None
    assert "nobody is logged in" in manifest["deposit"]["error"]
    assert "acquired_by" not in manifest and "dataerai" not in manifest
    assert site.server.requests() == []


ACQUIRE_PAUSED = (
    "import os, sys, time, warnings\n"
    "warnings.simplefilter('ignore')\n"
    "import numpy as np\n"
    "from nimbus.experiments.single_frame import run_single_frame\n"
    "from nimbus.microscopes.mock import MockMicroscope\n"
    "class Paused(MockMicroscope):\n"
    "    def acquire_haadf(self, *args, **kwargs):\n"
    "        open(sys.argv[1], 'w').close()\n"
    "        while not os.path.exists(sys.argv[2]):\n"
    "            time.sleep(0.05)\n"
    "        return super().acquire_haadf(*args, **kwargs)\n"
    "r = run_single_frame(Paused(rng=np.random.default_rng(0)),\n"
    "                     sample_id='fkf-tio2-20260808-01', shape=(16, 16), dwell=1e-5)\n"
    "print(r.directory)\n"
)


@contextmanager
def _acquiring(site: Site):
    """A run that has begun and waits at its frame: the block is what happens meanwhile.

    Gives a dict that holds the run's ``directory`` once the block is left
    and the run has ended.
    """
    flags = Path(tempfile.mkdtemp(prefix="nps-run-"))
    started, go = flags / "started", flags / "go"
    child = subprocess.Popen(
        [PYTHON, "-c", ACQUIRE_PAUSED, str(started), str(go)],
        env=subprocess_env(site.variables(), site.home), cwd=str(site.home),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    result: dict[str, Path] = {}
    try:
        deadline = time.monotonic() + 120
        while not started.exists():
            assert child.poll() is None, child.stdout.read() if child.stdout else ""
            assert time.monotonic() < deadline, "the run did not reach its frame"
            time.sleep(0.05)
        yield result
        go.touch()
        out, _ = child.communicate(timeout=180)
        site.said.append(out)
        assert child.returncode == 0, out
        result["directory"] = Path(out.strip().splitlines()[-1])
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        shutil.rmtree(flags, ignore_errors=True)


def test_a_booking_that_ends_during_a_run_keeps_the_run_and_sends_nothing(site: Site):
    """S17: the booking ends **between the run's start and its teardown**, not before the run."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    with _acquiring(site) as run:
        # The run has begun, as Ada's and for her project; now her booking ends.
        site.end_booking()
        seen = len(site.server.requests())
    manifest = read_manifest(run["directory"])
    assert manifest["complete"] is True
    assert (run["directory"] / "acquisition.nxs").exists()
    # What the run recorded as it began is kept ...
    assert manifest["acquired_by"] == "ada"
    assert manifest["dataerai"] == {"host": site.server.url, "project_name": "battery",
                                    "project": BATTERY[0], "collection": BATTERY[1]}
    # ... nothing was sent with a sign-in whose booking had ended, and it is gone.
    assert manifest["deposit"]["identifier"] is None
    assert "ended" in manifest["deposit"]["error"]
    assert len(site.server.requests()) == seen
    assert not site.credentials("ada").exists()
    assert site.server.assets == {}
    # Whoever deposits it later, it lands in the manifest's project.
    assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    done = site.nimbus("deposit", str(run["directory"]))
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.assets_in(CATALYSIS[0]) == []
    (asset,) = site.assets_in(BATTERY[0])
    assert asset["metadata"]["nimbus_deposit"]["acquired_by"]["username"] == "ada"
    assert asset["metadata"]["nimbus_deposit"]["deposited_by"]["username"] == "bob"
    site.no_token_was_shown()


def test_a_run_begun_with_nobody_logged_in_belongs_where_it_was_deposited(site: Site):
    """S13: its manifest named no place, and the next person's ``nimbus deposit`` made a second record in theirs."""
    with _acquiring(site) as run:
        assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    directory = run["directory"]
    manifest = read_manifest(directory)
    assert "acquired_by" not in manifest, "nobody was logged in as it began"
    assert manifest["deposit"]["error"] is None, manifest["deposit"]
    assert manifest["deposit"]["deposited_by"] == "bob"
    place = {"host": site.server.url, "project_name": "catalysis",
             "project": CATALYSIS[0], "collection": CATALYSIS[1]}
    assert manifest["deposit"]["dataerai"] == place
    assert manifest["dataerai"] == place, "the place it went to is where it belongs from now on"
    assert len(site.assets_in(CATALYSIS[0])) == 1

    # Ada, in another project, deposits it again: it goes where it lies.
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = site.nimbus("deposit", str(directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.assets_in(BATTERY[0]) == [] and len(site.assets_in(CATALYSIS[0])) == 1

    # A manifest written before this was recorded at the top says it only
    # under ``deposit``: that is read too, and written where it belongs.
    manifest = read_manifest(directory)
    del manifest["dataerai"]
    (directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    done = site.nimbus("deposit", str(directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.assets_in(BATTERY[0]) == [] and len(site.assets_in(CATALYSIS[0])) == 1
    assert read_manifest(directory)["dataerai"] == place
    site.no_token_was_shown()


def test_a_later_deposit_goes_to_the_manifests_project_and_says_who_acquired_and_who_deposited(
        site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    directory = _acquire(site)
    # Bob deposits Ada's run again, his own session naming another project.
    assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    done = site.nimbus("deposit", str(directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "acquired for the project 'battery'" in done.stdout
    assert "the session's project is 'catalysis'" in done.stdout
    assert "acquired by 'ada' and is deposited by 'bob'" in done.stdout
    assert site.assets_in(CATALYSIS[0]) == []
    asset = site.assets_in(BATTERY[0])[0]
    assert asset["metadata"]["nimbus_deposit"]["deposited_by"] == {
        "username": "bob", "dataerai_user_id": BOB["id"]}
    assert asset["metadata"]["nimbus_deposit"]["acquired_by"]["username"] == "ada"
    assert asset["metadata"]["nimbus_deposit"]["acquired_by"]["name"] == "Ada Lovelace"
    assert read_manifest(directory)["dataerai"]["project_name"] == "battery"
    # N21: Ada's deposit is not written over by Bob's: both are kept, oldest
    # first, each with whose account and when.
    history = asset["metadata"]["nimbus_deposit"]["depositors"]
    assert [(d["username"], d["dataerai_user_id"]) for d in history] == [
        ("ada", ADA["id"]), ("bob", BOB["id"])]
    assert all(d["utc"] for d in history)
    # The same person again adds nothing: a deposit repeated is not history.
    assert site.nimbus("deposit", str(directory)).returncode == 0
    asset = site.assets_in(BATTERY[0])[0]
    assert [d["username"] for d in asset["metadata"]["nimbus_deposit"]["depositors"]] == [
        "ada", "bob"]


def test_a_manifest_whose_project_left_the_sites_list_is_not_deposited_elsewhere(
        site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    manifest = read_manifest(run.directory)
    manifest["dataerai"] = {"host": site.server.url, "project_name": "retired",
                            "project": str(uuid.uuid4()), "collection": str(uuid.uuid4())}
    (run.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    seen = len(site.server.requests())
    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "not in the site's list" in done.stdout
    assert len(site.server.requests()) == seen and site.server.assets == {}


# --- the daemon ------------------------------------------------------------------------------


def _large_files(site: Site, daemon_user: str) -> dict[str, str]:
    site.sdk.configure(mode="environment", watch=[TOKEN_ADA, TOKEN_BOB])
    site.sdk.daemon(site.server.url, user_id=daemon_user)
    return {"NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES": "0"}


def test_a_large_file_goes_through_the_persons_own_daemon(site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = site.nimbus("deposit", str(run.directory), **_large_files(site, ADA["id"]))
    assert done.returncode == 0, done.stdout + done.stderr
    clients = site.sdk.calls("DataeraiClient")
    assert clients, "the daemon was not asked"
    for client in clients:
        assert "socket_path" in client["kwargs"], client
        assert client["daemon_env_holds"] == [], client
        # N11: the SDK is told to start nothing; nimbus started the daemon.
        assert client["auto_start"] is False, client
    assert site.sdk.calls("update_content"), "nothing was handed to the daemon"
    daemons = [c for c in site.cli.calls() if c["outcome"] == "daemon"]
    assert daemons, "nimbus started no daemon"
    store = site.store("ada")
    for started in daemons:
        assert started["xdg_config_home"] == str(store)
        assert started["socket"] == started["socket_env"] == str(store / "daemon.sock")
        assert started["env_holds"] == [] and started["keyring_out_of_reach"] is True
        # Each is ended with the upload it served, and nothing of it is left.
        assert _gone(started["pid"])
    assert not (store / "daemon.sock").exists() and not (store / "daemon.pid").exists()
    site.no_token_was_shown()


def test_a_daemon_signed_in_as_someone_else_is_refused_and_not_used(site: Site, run: RunOnDisk):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = subprocess.run(
        [PYTHON, "-W", "always", "-m", "nimbus.tools", "deposit", str(run.directory)],
        env=subprocess_env(site.variables(**_large_files(site, BOB["id"])), site.home),
        cwd=str(site.home), capture_output=True, text=True, timeout=180, check=False)
    site.said.append(done.stdout + done.stderr)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "signed in as another user" in done.stderr, done.stderr
    assert "nimbus login username=ada" in done.stderr
    assert site.sdk.calls("auth_status")
    assert site.sdk.calls("update_content") == []
    # The file went by nimbus's own upload, with Ada's sign-in.
    assert site.requests_with(DAEMON_TOKEN) == []
    site.no_token_was_shown()


# --- a credential that could not be removed (S1), and the daemon (N7) ------------------------


def _runs(pid: int) -> bool:
    """Whether ``pid`` is a process still running (a zombie is one that has ended)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _gone(pid: int, within: float = 10.0) -> bool:
    deadline = time.monotonic() + within
    while _runs(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def test_a_logout_that_cannot_remove_the_sign_in_fails_and_nobody_logs_in_beside_it(site: Site):
    """S1: logout said ``logged out`` with status 0, and the next login used the credential left."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    folder = site.credentials("ada").parent
    os.chmod(folder, 0o500)  # nothing in it can be removed
    try:
        out = site.nimbus("logout")
        assert out.returncode == 1, out.stdout + out.stderr
        assert "NOT signed out of Dataerai" in out.stdout
        assert "could NOT be removed" in out.stdout
        assert str(site.store("ada")) in out.stdout, "where it still lies is said"
        assert "Traceback" not in out.stdout + out.stderr
        assert site.credentials("ada").exists() and site.session() is None

        # Nobody is logged in while it lies there: not someone else ...
        seen = len(site.server.requests())
        bob = site.login("bob", "catalysis", TOKEN_BOB)
        assert bob.returncode == 1, bob.stdout + bob.stderr
        assert "not logged in" in bob.stdout and str(site.store("ada")) in bob.stdout
        assert site.session() is None and not site.credentials("bob").exists()
        # ... and not its owner by typing the username: it is not used again.
        ada = site.nimbus("login", "username=ada", "walltime=1h", "project=battery")
        assert ada.returncode == 1, ada.stdout + ada.stderr
        assert site.session() is None
        assert len(site.server.requests()) == seen, "and nothing was sent with it"
        # The scheduled job says so too, by its status.
        assert site.nimbus("logout", "--expired").returncode == 1
    finally:
        os.chmod(folder, 0o700)
    # Removed by hand (here: made removable), the PC takes a login again.
    out = site.nimbus("logout")
    assert out.returncode == 0, out.stdout + out.stderr
    assert not site.credentials("ada").exists()
    assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    site.no_token_was_shown()


def test_logout_says_dataerais_own_sign_out_ran_where_it_succeeded(site: Site):
    """N23: the stand-in's ``auth logout`` always failed, so this branch was never run."""
    site.cli.configure(watch=[TOKEN_ADA, TOKEN_BOB], logout_succeeds=True)
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    out = site.nimbus("logout")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Dataerai's own sign-out (`dataerai auth logout`) ran; the sign-in is gone" \
        in out.stdout
    assert "reported a failure" not in out.stdout
    assert "It was not revoked on the server" in out.stdout
    assert not site.credentials("ada").exists()


def _left_daemon(site: Site, username: str, **settings: Any) -> subprocess.Popen:
    """A daemon left listening in ``username``'s store, as one started outside nimbus is."""
    site.cli.configure(watch=[TOKEN_ADA, TOKEN_BOB], **settings)
    store = site.store(username)
    env = subprocess_env(site.variables(), site.home)
    env["XDG_CONFIG_HOME"] = str(store)
    child = subprocess.Popen(
        [PYTHON, str(site.cli.bin / "dataerai"), "--socket", str(store / "daemon.sock")],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 30
    while not (store / "daemon.sock").exists():
        assert child.poll() is None and time.monotonic() < deadline
        time.sleep(0.05)
    return child


@pytest.mark.parametrize("how", ["polite", "ignore-term"])
def test_logout_ends_a_daemon_left_running_and_says_what_it_did(site: Site, how: str):
    """N7: ``the daemon was stopped`` was said of a request made, with the process still running."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    daemon = _left_daemon(site, "ada", **({"daemon_start": how} if how != "polite" else {}))
    try:
        out = site.nimbus("logout")
        daemon.wait(timeout=15)  # reaped: it was this test's child
        assert out.returncode == 0, out.stdout + out.stderr
        assert f"(PID {daemon.pid}) was stopped, and is gone" in out.stdout
        assert not (site.store("ada") / "daemon.sock").exists()
        assert not site.credentials("ada").exists()
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait()


def test_a_store_that_holds_only_a_daemon_is_signed_out_too(site: Site):
    """N7: a store with no credential file and a daemon still holding the sign-in was skipped."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    daemon = _left_daemon(site, "ada")
    try:
        site.credentials("ada").unlink()
        (site.home / ".nimbus" / "session.json").unlink()
        # Bob's login signs out whoever was here before: Ada's daemon with it.
        done = site.login("bob", "catalysis", TOKEN_BOB)
        daemon.wait(timeout=15)
        assert done.returncode == 0, done.stdout + done.stderr
        assert f"(PID {daemon.pid}) was stopped, and is gone" in done.stdout
        assert not (site.store("ada") / "daemon.sock").exists()
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait()


# --- a sign-in found to be another account's (N8) --------------------------------------------


def test_login_with_no_arguments_signs_out_a_sign_in_that_is_another_accounts(site: Site):
    """N8: the bare ``nimbus login`` reported the mismatch and left the credential where it was."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    assert sign_in_by_hand(site.cli, PYTHON, site.store("ada"), site.server.url, TOKEN_BOB) == 0
    done = site.nimbus("login")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the sign-in is NOT valid" in done.stdout
    assert BOB["id"] in done.stdout and ADA["id"] in done.stdout
    assert "ada: signed out of Dataerai on this PC" in done.stdout
    assert not site.credentials("ada").exists()
    site.no_token_was_shown()


# --- the sign-out at the booking's end (S5) ---------------------------------------------------


def test_login_schedules_the_sign_out_for_the_bookings_end_and_logout_takes_it_back(site: Site):
    """S5: an ended booking's refresh token stayed on disk until someone next ran nimbus."""
    done = site.login("ada", "battery", TOKEN_ADA, walltime="1h")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sign-out → scheduled for the end of the booking" in done.stdout
    (job,) = site.cli.scheduled("systemd-run")
    argv = job["argv"]
    # N5: the unit is this home's, so two homes of one OS account do not
    # take each other's sign-out back.
    unit = "nimbus-dataerai-sign-out-" + hashlib.sha256(
        os.fsencode(os.path.realpath(site.home))).hexdigest()[:10]
    assert "--user" in argv and f"--unit={unit}" in argv
    assert "--on-active=3605s" in argv and "--collect" in argv
    # S3: nimbus's own sign-out, by the Python that scheduled it, isolated and
    # in the root folder: not `-m`, which imports from the account's home.
    command = argv[argv.index("--") + 1:]
    assert command[1:3] == ["-I", "-c"] and "-m" not in command
    assert command[-2:] == ["logout", "--expired"]
    assert "--property=WorkingDirectory=/" in argv
    assert f"--setenv=HOME={site.home}" in argv
    assert not [a for a in argv if a.startswith("--setenv=") and "NIMBUS" in a]
    assert job["argv_holds"] == [] and job["env_holds"] == []
    # One at a time: whatever was scheduled before is taken back first, the
    # timer and then the job itself, should it be running (N5).
    assert [c["program"] for c in site.cli.scheduled()[:2]] == ["systemctl", "systemctl"]
    assert [c["argv"][-2:] for c in site.cli.scheduled()[:2]] == [
        ["stop", f"{unit}.timer"], ["stop", f"{unit}.service"]]
    # What was scheduled runs as it stands, from the home systemd starts it in.
    ran = subprocess.run(command, env=subprocess_env({"PATH": site.variables()["PATH"]},
                                                     site.home),
                         cwd=str(site.home), capture_output=True, text=True, timeout=120,
                         check=False)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert site.credentials("ada").exists(), "the booking has not ended"

    # A login that extends the booking moves the sign-out to the new end.
    again = site.nimbus("login", "username=ada", "walltime=2h", "project=battery")
    assert again.returncode == 0, again.stdout + again.stderr
    jobs = site.cli.scheduled("systemd-run")
    assert len(jobs) == 2 and "--on-active=7205s" in jobs[1]["argv"]
    assert [c["program"] for c in site.cli.scheduled()[-3:-1]] == ["systemctl", "systemctl"]

    # Logout takes it back: the timer, and the job.
    before = len(site.cli.scheduled("systemctl"))
    assert site.nimbus("logout").returncode == 0
    assert len(site.cli.scheduled("systemctl")) == before + 2
    assert len(site.cli.scheduled("systemd-run")) == 2


def test_a_pc_that_cannot_schedule_the_sign_out_says_so_and_still_logs_in(site: Site):
    site.cli.configure(watch=[TOKEN_ADA, TOKEN_BOB], scheduler=1)
    done = site.login("ada", "battery", TOKEN_ADA)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sign-out → NOT scheduled for the end of the booking" in done.stdout
    assert "systemd user session" in done.stdout
    assert site.session()["username"] == "ada"
    # What it was before stays: the next nimbus command after the end signs out.
    site.end_booking()
    assert site.nimbus("check-catalog").returncode == 1
    assert not site.credentials("ada").exists()


def test_the_scheduled_job_signs_out_what_has_ended_and_nothing_that_is_live(site: Site):
    """What systemd runs at the booking's end: ``nimbus logout --expired``."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    # It fires early, or after the booking was extended: the live session's sign-in stays.
    live = site.nimbus("logout", "--expired")
    assert live.returncode == 0, live.stdout + live.stderr
    assert site.credentials("ada").exists() and site.session()["username"] == "ada"
    # Someone else's left behind goes, the live one's stays.
    env = subprocess_env(site.variables(), site.home)
    (site.store("bob")).mkdir(mode=0o700)
    assert sign_in_by_hand(site.cli, PYTHON, site.store("bob"), site.server.url, TOKEN_BOB,
                           environ=env) == 0
    other = site.nimbus("logout", "--expired")
    assert other.returncode == 0 and "bob: signed out of Dataerai on this PC" in other.stdout
    assert not site.credentials("bob").exists() and site.credentials("ada").exists()
    # The booking ends: with nobody at the PC, the job removes the sign-in.
    site.end_booking()
    seen = len(site.server.requests())
    ended = site.nimbus("logout", "--expired")
    assert ended.returncode == 0, ended.stdout + ended.stderr
    assert "ada: signed out of Dataerai on this PC" in ended.stdout
    assert not site.credentials("ada").exists()
    assert len(site.server.requests()) == seen
    # With personal sign-in since turned off, it does the same: HOME is all it is given.
    assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    site.end_booking()
    bare = site.nimbus("logout", "--expired", **{SWITCH: None, "NIMBUS_CATALOG_HOST": None,
                                                 "NIMBUS_CATALOG_BACKEND": None})
    assert bare.returncode == 0, bare.stdout + bare.stderr
    assert not site.credentials("bob").exists()
    site.no_token_was_shown()


# --- a sign-in that is interrupted (S6) -------------------------------------------------------


@pytest.mark.parametrize("ended_by", [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
def test_a_sign_in_that_is_interrupted_leaves_no_command_running(site: Site, ended_by):
    """S6: Ctrl-C left Dataerai's command running, to store a sign-in later with no session."""
    site.cli.configure(watch=[TOKEN_ADA, TOKEN_BOB], device_waits=True,
                       device={"access_token": TOKEN_ADA, "refresh_token": REFRESH_ADA})
    child = subprocess.Popen(
        [PYTHON, "-W", "ignore", "-m", "nimbus.tools", "login", "username=ada", "walltime=1h",
         "project=battery", "signin=device"],
        env=subprocess_env(site.variables(), site.home), cwd=str(site.home),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 120
        waiting: list[dict[str, Any]] = []
        while not waiting:
            assert child.poll() is None and time.monotonic() < deadline
            waiting = [c for c in site.cli.calls() if c["outcome"] == "waiting"]
            time.sleep(0.05)
        command, helper = waiting[0]["pid"], waiting[0]["helper"]
        assert _runs(command) and _runs(helper)
        child.send_signal(ended_by)
        out, _ = child.communicate(timeout=60)
        site.said.append(out)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    # Dataerai's command, and what it had started, are gone with nimbus.
    assert _gone(command), "Dataerai's command outlived the login that started it"
    if ended_by != signal.SIGKILL:
        # Told to end, nimbus ends the command's whole group. Killed
        # outright it ends nothing itself: the kernel ends the command
        # (it dies with nimbus), and a helper of the command's is its own.
        assert _gone(helper), "and so did a process it had started"
    else:
        os.kill(helper, signal.SIGKILL)
    assert site.session() is None
    assert not site.credentials("ada").exists(), "and no sign-in was stored afterwards"
    if ended_by == signal.SIGINT:
        assert "not logged in: cancelled" in out and "Traceback" not in out


# --- the administrator's first steps (S15) ---------------------------------------------------


def test_an_administrator_lists_the_places_before_the_sites_list_exists(
        site: Site, run: RunOnDisk):
    """S15: ``--places`` needed a login, and a login needed the list ``--places`` is run to write."""
    site.projects_file.unlink()
    nobody = site.nimbus("check-catalog", "--places")
    assert nobody.returncode == 1, nobody.stdout + nobody.stderr
    assert "nobody is logged in" in nobody.stdout
    assert "logs in without a project: nimbus login username=<you> walltime=30m" in nobody.stdout
    assert site.server.requests() == []

    # 1. The administrator logs in, with no project: there is none to pick yet.
    done = site.nimbus("login", "username=ada", "walltime=30m", "signin=pat",
                       stdin=f"{TOKEN_ADA}\nyes\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "project" not in site.session()
    # 2. They list what their account can see ...
    places = site.nimbus("check-catalog", "--places")
    assert places.returncode == 0, places.stdout + places.stderr
    assert BATTERY[0] in places.stdout and CATALYSIS[0] in places.stdout
    assert "check-catalog --places --project <ID>" in places.stdout
    # ... and the collections of each project they mean to list.
    for project, collection in (BATTERY, CATALYSIS):
        one = site.nimbus("check-catalog", "--places", "--project", project)
        assert one.returncode == 0, one.stdout + one.stderr
        assert collection in one.stdout
    assert {r.method for r in site.server.requests()} == {"GET"}
    # With no project nothing is deposited, and that is said as what it is.
    seen = len(site.server.requests())
    refused = site.nimbus("deposit", str(run.directory))
    assert refused.returncode == 1 and "Traceback" not in refused.stdout + refused.stderr
    assert "project" in refused.stdout and site.server.assets == {}
    assert len([r for r in site.server.requests()[seen:] if r.method != "GET"]) == 0
    # 3. They write the list, and from then on a login names a project of it.
    site.projects_file.write_text(json.dumps({
        "battery": {"project": BATTERY[0], "collection": BATTERY[1]}}), encoding="utf-8")
    bare = site.nimbus("login", "username=ada", "walltime=1h")
    assert bare.returncode == 2, bare.stdout + bare.stderr
    full = site.nimbus("login", "username=ada", "walltime=1h", "project=battery")
    assert full.returncode == 0, full.stdout + full.stderr
    assert site.nimbus("deposit", str(run.directory)).returncode == 0
    assert len(site.assets_in(BATTERY[0])) == 1
    site.no_token_was_shown()


def test_the_places_of_a_project_are_asked_only_with_places_and_by_an_id(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    seen = len(site.server.requests())
    for args in (["--project", BATTERY[0]], ["--places", "--project", "battery"]):
        done = site.nimbus("check-catalog", *args)
        assert done.returncode == 2, done.stdout + done.stderr
        assert "Nothing was sent" in done.stdout
    assert len(site.server.requests()) == seen


# --- a run already deposited somewhere is not deposited somewhere else (S13, S14) -------------


def _off(token: str, place: tuple[str, str]) -> dict[str, str | None]:
    return {SWITCH: None, "NIMBUS_CATALOG_PAT": token,
            "NIMBUS_CATALOG_DATAERAI_PROJECT": place[0],
            "NIMBUS_CATALOG_DATAERAI_COLLECTION": place[1]}


def test_with_the_switch_off_a_run_of_a_persons_project_is_not_sent_to_the_pcs(site: Site):
    """S14: acquired with personal sign-in on, deposited with it off, it went into the PC-wide project unsaid."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    directory = _acquire(site)
    (asset,) = site.assets_in(BATTERY[0])
    block = json.loads(json.dumps(asset["metadata"]["nimbus_deposit"]))
    assert site.nimbus("logout").returncode == 0

    seen = len(site.server.requests())
    done = site.nimbus("deposit", str(directory), **_off(TOKEN_BOB, CATALYSIS))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAILED" in done.stdout and "second record" in done.stdout
    assert "battery" in done.stdout and "Nothing was sent" in done.stdout
    assert len(site.server.requests()) == seen and site.assets_in(CATALYSIS[0]) == []
    assert read_manifest(directory)["deposit"]["error"] is None, "the manifest is as it was"

    # Where the PC-wide place is the manifest's, the deposit is the same
    # record again, and what the record says of who deposited it stays (N20).
    same = site.nimbus("deposit", str(directory), **_off(TOKEN_ADA, BATTERY))
    assert same.returncode == 0, same.stdout + same.stderr
    (asset,) = site.assets_in(BATTERY[0])
    assert asset["metadata"]["nimbus_deposit"] == block
    assert read_manifest(directory)["dataerai"]["project_name"] == "battery"
    site.no_token_was_shown()


def test_a_run_deposited_with_the_switch_off_is_not_sent_to_a_sessions_project_unasked(
        site: Site, run: RunOnDisk):
    """S14, the other way: deposited into the PC-wide place, then again into whatever project a session named."""
    first = site.nimbus("deposit", str(run.directory), **_off(TOKEN_ADA, BATTERY))
    assert first.returncode == 0, first.stdout + first.stderr
    assert len(site.assets_in(BATTERY[0])) == 1 and "dataerai" not in read_manifest(run.directory)

    assert site.login("ada", "catalysis", TOKEN_ADA).returncode == 0
    seen = len(site.server.requests())
    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "nimbus deposit <run> --project <name>" in done.stdout
    assert "Nothing was sent" in done.stdout
    assert len(site.server.requests()) == seen and site.assets_in(CATALYSIS[0]) == []
    assert "dataerai" not in read_manifest(run.directory)

    unknown = site.nimbus("deposit", str(run.directory), "--project", "no-such")
    assert unknown.returncode == 1 and "not in the site's list" in unknown.stdout
    assert len(site.server.requests()) == seen

    # Said by name, once: it is the same record, and the manifest records the place.
    named = site.nimbus("deposit", str(run.directory), "--project", "battery")
    assert named.returncode == 0, named.stdout + named.stderr
    assert len(site.assets_in(BATTERY[0])) == 1 and site.assets_in(CATALYSIS[0]) == []
    assert read_manifest(run.directory)["dataerai"] == {
        "host": site.server.url, "project_name": "battery",
        "project": BATTERY[0], "collection": BATTERY[1]}
    # From then on it needs no saying, and cannot be said to be elsewhere.
    assert site.nimbus("deposit", str(run.directory)).returncode == 0
    seen = len(site.server.requests())
    moved = site.nimbus("deposit", str(run.directory), "--project", "catalysis")
    assert moved.returncode == 1, moved.stdout + moved.stderr
    assert "already names the Dataerai place" in moved.stdout
    assert len(site.server.requests()) == seen and site.assets_in(CATALYSIS[0]) == []
    site.no_token_was_shown()


def test_naming_a_project_is_for_personal_sign_in_only(site: Site, run: RunOnDisk):
    done = site.nimbus("deposit", str(run.directory), "--project", "battery",
                       **_off(TOKEN_ADA, BATTERY))
    assert done.returncode == 1 and "Nothing was sent" in done.stdout
    assert site.server.requests() == []


# --- off is off ------------------------------------------------------------------------------


def test_with_the_switch_off_login_does_not_take_a_project_and_no_store_is_made(site: Site):
    off = {SWITCH: None, "NIMBUS_CATALOG_PAT": TOKEN_ADA,
           "NIMBUS_CATALOG_DATAERAI_PROJECT": BATTERY[0],
           "NIMBUS_CATALOG_DATAERAI_COLLECTION": BATTERY[1]}
    refused = site.nimbus("login", "username=ada", "walltime=1h", "project=battery", **off)
    assert refused.returncode == 2 and "unknown setting(s): project" in refused.stdout
    done = site.nimbus("login", "username=ada", "walltime=1h", **off)
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.session().keys() == {"username", "started_utc", "walltime_s"}
    assert not (site.home / ".nimbus" / "dataerai").exists()
    assert site.cli.calls() == [] and site.server.requests() == []


def test_with_the_switch_off_a_deposit_is_the_shared_tokens_and_the_manifest_names_nobody(
        site: Site, run: RunOnDisk):
    off = {SWITCH: None, "NIMBUS_CATALOG_PAT": TOKEN_ADA,
           "NIMBUS_CATALOG_DATAERAI_PROJECT": BATTERY[0],
           "NIMBUS_CATALOG_DATAERAI_COLLECTION": BATTERY[1]}
    done = site.nimbus("deposit", str(run.directory), **off)
    assert done.returncode == 0, done.stdout + done.stderr
    manifest = read_manifest(run.directory)
    assert manifest["deposit"].keys() == {"identifier", "error"}
    assert "dataerai" not in manifest and "acquired_by" not in manifest
    asset = site.assets_in(BATTERY[0])[0]
    assert "nimbus_deposit" not in asset["metadata"]
    assert ("GET", "/api/me/") not in [(r.method, r.path) for r in site.server.requests()]


# --- the last review round (2026-12-10) -------------------------------------------------------


class _Login:
    """A ``nimbus login`` left running, with what it has said so far."""

    def __init__(self, site: Site, *args: str):
        self.site = site
        self.child = subprocess.Popen(
            [PYTHON, "-u", "-W", "ignore", "-m", "nimbus.tools", "login", *args],
            env=subprocess_env(site.variables(), site.home), cwd=str(site.home),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self._said: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.child.stdout is not None
        while True:
            piece = self.child.stdout.read(1)
            if not piece:
                return
            self._said.append(piece)

    @property
    def said(self) -> str:
        return "".join(self._said)

    def type(self, text: str) -> None:
        assert self.child.stdin is not None
        self.child.stdin.write(text)
        self.child.stdin.flush()

    def until(self, reached: Any, what: str, within: float = 120.0) -> None:
        deadline = time.monotonic() + within
        while not reached():
            assert self.child.poll() is None, f"the login ended before {what}: {self.said}"
            assert time.monotonic() < deadline, f"no {what} within {within:.0f} s: {self.said}"
            time.sleep(0.05)

    def ended(self, within: float = 90.0) -> int:
        code = self.child.wait(timeout=within)
        self._reader.join(timeout=10)
        self.site.said.append(self.said)
        return code

    def close(self) -> None:
        if self.child.poll() is None:
            self.child.kill()
            self.child.wait()


def test_the_sign_out_of_the_booking_before_waits_for_a_login_under_way(site: Site):
    """S1: Ada's booking had ended, and its scheduled sign-out removed the sign-in Bob's login had just made."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    site.end_booking()
    login = _Login(site, "username=bob", "walltime=1h", "project=catalysis", "signin=pat")
    job: subprocess.Popen[str] | None = None
    try:
        # Bob is signed in and is being asked about the binding: no session is his yet.
        login.type(f"{TOKEN_BOB}\n")
        login.until(lambda: "Bind them?" in login.said, "question about the binding")
        assert site.credentials("bob").exists() and site.session()["username"] == "ada"
        assert not site.credentials("ada").exists(), "the login signed the ended booking out"
        # The job scheduled for the end of Ada's booking fires now.
        job = subprocess.Popen(
            [PYTHON, "-W", "ignore", "-m", "nimbus.tools", "logout", "--expired"],
            env=subprocess_env(site.variables(), site.home), cwd=str(site.home),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(3.0)
        assert job.poll() is None, "it did not wait for the login: " + (job.stdout.read() or "")
        assert site.credentials("bob").exists(), "the login's sign-in was removed under it"
        login.type("yes\n")
        assert login.ended() == 0, login.said
        out, _ = job.communicate(timeout=120)
        site.said.append(out)
        assert job.returncode == 0, out
    finally:
        login.close()
        if job is not None and job.poll() is None:
            job.kill()
            job.wait()
    # Bob's session is live, and his sign-in is his.
    assert site.session()["username"] == "bob" and site.credentials("bob").exists()
    assert site.nimbus("check-catalog").returncode == 0
    site.no_token_was_shown()


def test_a_second_login_beside_one_under_way_is_refused_and_changes_nothing(site: Site):
    """S1: two logins at once each signed the other's person out, or in."""
    from nimbus.catalog.backends import dataerai_personal as personal

    login = _Login(site, "username=bob", "walltime=1h", "project=catalysis", "signin=pat")
    try:
        login.type(f"{TOKEN_BOB}\n")
        login.until(lambda: "Bind them?" in login.said, "question about the binding")
        lock = site.home / ".nimbus" / "dataerai" / personal.LOGIN_LOCK_NAME
        assert lock.is_file() and stat.S_IMODE(lock.stat().st_mode) == 0o600
        started = time.monotonic()
        beside = subprocess.run(
            [PYTHON, "-W", "ignore", "-c",
             ("import sys\n"
              "from nimbus.catalog.backends import dataerai_personal\n"
              "from nimbus.tools.login import main\n"
              "dataerai_personal.LOGIN_LOCK_WAIT_S = 1.0\n"
              "sys.exit(main(sys.argv[1:]))\n"),
             "username=ada", "walltime=1h", "project=battery", "signin=pat"],
            env=subprocess_env(site.variables(), site.home), cwd=str(site.home),
            input=f"{TOKEN_ADA}\nyes\n", capture_output=True, text=True, timeout=120,
            check=False)
        site.said.append(beside.stdout + beside.stderr)
        assert beside.returncode == 1, beside.stdout + beside.stderr
        assert "another nimbus login" in beside.stdout and time.monotonic() - started < 60
        assert site.credentials("bob").exists() and not site.credentials("ada").exists()
        assert site.session() is None
        login.type("yes\n")
        assert login.ended() == 0, login.said
    finally:
        login.close()
    assert site.session()["username"] == "bob"
    site.no_token_was_shown()


@pytest.mark.parametrize("ended_by", [signal.SIGTERM, signal.SIGHUP])
@pytest.mark.parametrize("at", ["asking whose the sign-in is", "the question about the binding"])
def test_a_login_told_to_end_after_the_sign_in_leaves_no_sign_in_behind(
        site: Site, ended_by, at):
    """S2: only Dataerai's own sign-in was guarded; a terminal closed a moment later left a fresh sign-in, no session, no timer."""
    if at.startswith("asking"):
        site.me_waits = threading.Event()
    login = _Login(site, "username=ada", "walltime=1h", "project=battery", "signin=pat")
    try:
        login.type(f"{TOKEN_ADA}\n")
        if at.startswith("asking"):
            login.until(lambda: site.me_asked >= 2, "asking of the instance")
            time.sleep(0.3)
        else:
            login.until(lambda: "Bind them?" in login.said, "question about the binding")
        assert site.credentials("ada").exists(), "Dataerai's sign-in has stored it by now"
        login.child.send_signal(ended_by)
        code = login.ended()
    finally:
        if site.me_waits is not None:
            site.me_waits.set()
        login.close()
    assert code not in (0, -ended_by), login.said
    assert not site.credentials("ada").exists(), "a sign-in outlived the login that made it"
    assert site.session() is None and site.cli.scheduled("systemd-run") == []
    assert "not logged in" in login.said and "Traceback" not in login.said
    assert "dataerai" not in site.users()["ada"], "and nothing was bound"
    site.no_token_was_shown()


def test_a_deposit_that_fails_after_the_record_was_made_says_where_it_was_made(
        site: Site, run: RunOnDisk):
    """S6: the record was made in Ada's project, the upload failed, and Bob's deposit made a second one in his."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    site.storage.respond(lambda r: Canned(403, {"error": "denied"}) if r.method == "PUT"
                         else None)
    failed = site.nimbus("deposit", str(run.directory))
    assert failed.returncode == 1 and "FAILED" in failed.stdout, failed.stdout + failed.stderr
    assert len(site.assets_in(BATTERY[0])) == 1, "the record was made before the upload failed"
    place = {"host": site.server.url, "project_name": "battery",
             "project": BATTERY[0], "collection": BATTERY[1]}
    manifest = read_manifest(run.directory)
    assert manifest["dataerai"] == place, "the manifest does not say where the record is"
    assert "the manifest now records where" in failed.stdout

    # Bob, logged in for another project, deposits it: it goes where the record is.
    site.storage.respond(None)
    assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    done = site.nimbus("deposit", str(run.directory))
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.assets_in(CATALYSIS[0]) == [] and len(site.assets_in(BATTERY[0])) == 1
    site.no_token_was_shown()


def test_a_run_whose_own_deposit_failed_after_the_record_was_made_records_the_place(site: Site):
    """S6, at a run's end: begun with nobody logged in, its record made, its upload refused."""
    site.storage.respond(lambda r: Canned(403, {"error": "denied"}) if r.method == "PUT"
                         else None)
    with _acquiring(site) as run:
        assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    manifest = read_manifest(run["directory"])
    place = {"host": site.server.url, "project_name": "catalysis",
             "project": CATALYSIS[0], "collection": CATALYSIS[1]}
    assert manifest["deposit"]["error"] and manifest["deposit"]["identifier"]
    assert manifest["deposit"]["dataerai"] == place and manifest["dataerai"] == place
    assert len(site.assets_in(CATALYSIS[0])) == 1

    site.storage.respond(None)
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    done = site.nimbus("deposit", str(run["directory"]))
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.assets_in(BATTERY[0]) == [] and len(site.assets_in(CATALYSIS[0])) == 1


def test_a_deposit_with_the_switch_off_does_not_forget_where_the_run_lies(site: Site):
    """S7: the place was named only under ``deposit``, a deposit with the switch off wrote over it, and the next went elsewhere."""
    with _acquiring(site) as run:
        assert site.login("bob", "catalysis", TOKEN_BOB).returncode == 0
    directory = run["directory"]
    manifest = read_manifest(directory)
    place = manifest.pop("dataerai")  # as a manifest written before the place was put at the top
    assert manifest["deposit"]["dataerai"] == place
    (directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert site.nimbus("logout").returncode == 0

    # The PC-wide place is the run's own: the same record again.
    same = site.nimbus("deposit", str(directory), **_off(TOKEN_BOB, CATALYSIS))
    assert same.returncode == 0, same.stdout + same.stderr
    manifest = read_manifest(directory)
    assert manifest["dataerai"] == place, "the manifest no longer says where the run lies"
    assert manifest["deposit"].keys() == {"identifier", "error"}

    # The PC-wide variables are changed: the run is not sent to the new place.
    seen = len(site.server.requests())
    moved = site.nimbus("deposit", str(directory), **_off(TOKEN_ADA, BATTERY))
    assert moved.returncode == 1, moved.stdout + moved.stderr
    assert "second record" in moved.stdout and "Nothing was sent" in moved.stdout
    assert len(site.server.requests()) == seen
    assert site.assets_in(BATTERY[0]) == [] and len(site.assets_in(CATALYSIS[0])) == 1
    site.no_token_was_shown()


def test_a_session_begun_before_the_sites_list_existed_deposits_nothing_once_it_does(
        site: Site, run: RunOnDisk):
    """S8: the administrator's session named no project, and deposited all the same where a manifest or ``--project`` named one."""
    site.projects_file.unlink()
    done = site.nimbus("login", "username=ada", "walltime=30m", "signin=pat",
                       stdin=f"{TOKEN_ADA}\nyes\n")
    assert done.returncode == 0, done.stdout + done.stderr
    site.projects_file.write_text(json.dumps({
        "battery": {"project": BATTERY[0], "collection": BATTERY[1]}}), encoding="utf-8")
    named = _second(run, site.data)
    manifest = read_manifest(named.directory)
    manifest["dataerai"] = {"host": site.server.url, "project_name": "battery",
                            "project": BATTERY[0], "collection": BATTERY[1]}
    (named.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    for args in ([str(run.directory), "--project", "battery"], [str(named.directory)]):
        refused = site.nimbus("deposit", *args)
        assert refused.returncode == 1, refused.stdout + refused.stderr
        assert "names no Dataerai project" in refused.stdout
        assert "Traceback" not in refused.stdout + refused.stderr
    assert site.server.assets == {}
    assert [r for r in site.server.requests() if r.method != "GET"] == []
    assert "dataerai" not in read_manifest(run.directory)
    # Logged in for a project, the same two deposits are made.
    assert site.nimbus("login", "username=ada", "walltime=1h",
                       "project=battery").returncode == 0
    assert site.nimbus("deposit", str(run.directory)).returncode == 0
    assert site.nimbus("deposit", str(named.directory)).returncode == 0
    assert len(site.assets_in(BATTERY[0])) == 2
    site.no_token_was_shown()


def test_the_refusals_of_a_deposit_say_what_works(site: Site, run: RunOnDisk):
    """N10: each named a remedy that did not work: the two variables for another instance; "sign-in off" for any catalogue."""
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    directory = _acquire(site)
    assert site.nimbus("logout").returncode == 0
    # Another instance than the manifest's: it is the host that has to change.
    elsewhere = DataeraiServer(TOKEN_ADA).start()
    there = elsewhere.url
    try:
        other = site.nimbus("deposit", str(directory),
                            **{**_off(TOKEN_ADA, BATTERY), "NIMBUS_CATALOG_HOST": there})
        assert elsewhere.requests() == []
    finally:
        elsewhere.stop()
    assert other.returncode == 1, other.stdout + other.stderr
    assert f"NIMBUS_CATALOG_HOST is {there}" in other.stdout
    assert "NIMBUS_CATALOG_HOST set to the manifest's instance" in other.stdout
    assert site.server.url in other.stdout and "Nothing was sent" in other.stdout
    # The same instance, another place: the two variables, and what to set them to.
    moved = site.nimbus("deposit", str(directory), **_off(TOKEN_ADA, CATALYSIS))
    assert moved.returncode == 1
    assert "set the two variables to the manifest's project and parent collection" in moved.stdout
    assert BATTERY[0] in moved.stdout and BATTERY[1] in moved.stdout

    # Deposited before with no place named: with the shared credential, or elsewhere.
    first = site.nimbus("deposit", str(run.directory), **_off(TOKEN_ADA, BATTERY))
    assert first.returncode == 0, first.stdout + first.stderr
    assert site.login("ada", "catalysis", TOKEN_ADA).returncode == 0
    unsaid = site.nimbus("deposit", str(run.directory))
    assert unsaid.returncode == 1
    assert "shared credential (personal sign-in off), or into another catalogue" in unsaid.stdout
    assert "has to be in the site's list" in unsaid.stdout
    assert "an administrator adds it" in unsaid.stdout
    site.no_token_was_shown()
