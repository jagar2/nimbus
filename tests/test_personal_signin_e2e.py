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

import json
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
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
        self.server.respond(self._me)
        self.sdk: StandInSdk = install_sdk(
            tmp_path / "stand-in-sdk", mode="environment", watch=[TOKEN_ADA, TOKEN_BOB])
        self.cli: StandInCli = install_cli(
            tmp_path / "bin", PYTHON, watch=[TOKEN_ADA, TOKEN_BOB])
        self.said: list[str] = []

    def _me(self, request: Received) -> Canned | None:
        if request.path == "/api/me/" and request.method == "GET":
            account = self.accounts.get(_bearer(request) or "")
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


def test_a_booking_that_ends_during_a_run_keeps_the_run_and_sends_nothing(site: Site):
    assert site.login("ada", "battery", TOKEN_ADA).returncode == 0
    directory = _acquire(site)
    assert read_manifest(directory)["deposit"]["error"] is None
    # The same run, made again after the booking has ended.
    site.end_booking()
    seen = len(site.server.requests())
    later = _acquire(site)
    manifest = read_manifest(later)
    assert manifest["complete"] is True
    assert "ended" in manifest["deposit"]["error"]
    assert len(site.server.requests()) == seen
    assert not site.credentials("ada").exists()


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
    assert site.sdk.calls("update_content"), "nothing was handed to the daemon"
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
