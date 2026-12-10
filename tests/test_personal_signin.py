"""Personal sign-in, piece by piece: the switch, the site's projects, the store, the binding, the token.

The commands as a person runs them are in ``tests/test_personal_signin_e2e.py``.
Here each piece is held alone, with Dataerai's SDK stood in for by an object
that answers what the SDK was measured to answer, and no child process.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from nimbus.catalog import config as catalog_config
from nimbus.catalog.backends import dataerai_personal as personal
from nimbus.catalog.backends import dataerai_signin as signin
from nimbus.catalog.config import CatalogConfig, CatalogConfigError
from nimbus.metadata import operator

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="personal sign-in is measured, and allowed, on Linux only")

HOST = "https://dataerai.example.org"
SWITCH = "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"
PROJECTS = "NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE"
TOKEN = "drai_unit7Qm2xVb9LkR4tYw8ZpC3nHs6JdF1gUe5oAi"
P1, C1 = "aaaaaaaa-0000-4000-8000-00000000000a", "aaaaaaaa-0000-4000-8000-0000000000c1"
P2, C2 = "bbbbbbbb-0000-4000-8000-00000000000b", "bbbbbbbb-0000-4000-8000-0000000000c2"
ADA_ID = "11111111-aaaa-4aaa-8aaa-111111111111"


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A site with the switch on, two users and two projects. Returns the site folder."""
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "users.json").write_text(json.dumps({
        "ada": {"name": "Ada Lovelace", "email": "ada@fkf.example"},
        "bob": {"name": "Bob Burnell", "email": "bob@fkf.example"},
    }), encoding="utf-8")
    (folder / "dataerai-projects.json").write_text(json.dumps({
        "battery": {"project": P1, "collection": C1},
        "catalysis": {"project": P2, "collection": C2},
    }), encoding="utf-8")
    monkeypatch.setenv("NIMBUS_USERS_FILE", str(folder / "users.json"))
    monkeypatch.setenv("NIMBUS_CATALOG_BACKEND", "dataerai")
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", HOST)
    monkeypatch.setenv(SWITCH, "1")
    for name in list(os.environ):
        if name.startswith("DATAERAI_"):
            monkeypatch.delenv(name)
    # The session's folder is the home of the stores; it must be private.
    os.chmod(operator.SESSION_PATH.parent, 0o700)
    return folder


def _write_projects(folder: Path, listed: Any) -> None:
    text = listed if isinstance(listed, str) else json.dumps(listed)
    (folder / "dataerai-projects.json").write_text(text, encoding="utf-8")


# --- the switch ---------------------------------------------------------------------------


@pytest.mark.parametrize("value, on", [("1", True), ("0", False), ("", False)])
def test_the_switch_is_1_for_on_and_0_or_empty_for_off(site, monkeypatch, value, on):
    monkeypatch.setenv(SWITCH, value)
    if not on:
        monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", P1)
        monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", C1)
    assert CatalogConfig.from_env().dataerai_personal is on


@pytest.mark.parametrize("value", ["true", "yes", "on", "2", " 1", "1 ", "TRUE"])
def test_any_other_value_of_the_switch_is_refused_and_not_repeated(site, monkeypatch, value):
    monkeypatch.setenv(SWITCH, value)
    with pytest.raises(CatalogConfigError) as refused:
        CatalogConfig.from_env()
    assert SWITCH in str(refused.value)
    assert repr(value) not in str(refused.value)


def test_unset_the_configuration_is_what_it_was(site, monkeypatch):
    monkeypatch.delenv(SWITCH)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", P1)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", C1)
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    config = CatalogConfig.from_env()
    assert config.dataerai_personal is False
    assert config.require_dataerai_place() == (P1, C1)


def test_the_switch_is_not_read_for_kadi(site, monkeypatch):
    monkeypatch.setenv("NIMBUS_CATALOG_BACKEND", "kadi")
    monkeypatch.setenv(SWITCH, "nonsense")
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    assert CatalogConfig.from_env().dataerai_personal is False


@pytest.mark.parametrize("variable", [
    "NIMBUS_CATALOG_PAT", "DATAERAI_TOKEN", "DATAERAI_CREDENTIALS_JSON",
    "DATAERAI_CREDENTIALS_JSON_FILE", "NIMBUS_CATALOG_DATAERAI_PROJECT",
    "NIMBUS_CATALOG_DATAERAI_COLLECTION",
])
def test_what_personal_sign_in_replaces_is_refused_by_name_and_never_repeated(
        site, monkeypatch, variable):
    monkeypatch.setenv(variable, TOKEN)
    with pytest.raises(CatalogConfigError) as refused:
        CatalogConfig.from_env()
    said = str(refused.value)
    assert variable in said and SWITCH in said
    assert TOKEN not in said and TOKEN[:12] not in said


def test_with_the_switch_on_no_place_is_asked_of_the_environment(site):
    config = CatalogConfig.from_env()
    assert config.dataerai_personal is True
    with pytest.raises(CatalogConfigError) as refused:
        config.require_dataerai_place()
    assert SWITCH in str(refused.value)


# --- the site's projects ----------------------------------------------------------------------


def test_the_projects_file_is_beside_the_users_file_unless_named(site, monkeypatch, tmp_path):
    assert catalog_config.dataerai_projects_path() == str(site / "dataerai-projects.json")
    projects = catalog_config.read_dataerai_projects()
    assert sorted(projects) == ["battery", "catalysis"]
    assert (projects["battery"].project, projects["battery"].collection) == (P1, C1)
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"only": {"project": P2, "collection": C2}}))
    monkeypatch.setenv(PROJECTS, str(elsewhere))
    assert list(catalog_config.read_dataerai_projects()) == ["only"]


@pytest.mark.parametrize("listed, why", [
    ("{not json", "not JSON"),
    ([], "not a JSON object"),
    ({}, "names none"),
    ({"battery": {"project": "not-a-uuid", "collection": C1}}, "UUID"),
    ({"battery": {"project": P1}}, "collection"),
    ({"battery": {"project": P1, "collection": C1, "note": "x"}}, "does not know"),
    ({"Battery": {"project": P1, "collection": C1}}, "not a name nimbus takes"),
    ({"bat tery": {"project": P1, "collection": C1}}, "not a name nimbus takes"),
    ({"../up": {"project": P1, "collection": C1}}, "not a name nimbus takes"),
    ({"battery": [P1, C1]}, "something other than an object"),
    ({"battery": {"project": P1, "collection": C1},
      "copy": {"project": P1, "collection": C1}}, "same project and collection"),
    ((f'{{"battery": {{"project": "{P1}", "collection": "{C1}"}}, '
      f'"battery": {{"project": "{P2}", "collection": "{C2}"}}}}'), "twice"),
])
def test_a_projects_file_with_one_fault_is_refused_whole_and_no_id_is_repeated(
        site, listed, why):
    _write_projects(site, listed)
    with pytest.raises(CatalogConfigError) as refused:
        catalog_config.read_dataerai_projects()
    said = str(refused.value)
    assert PROJECTS in said and why in said, said
    for value in (P1, C1, P2, C2, "not-a-uuid"):
        assert value not in said


def test_a_missing_projects_file_says_what_goes_in_it(site):
    (site / "dataerai-projects.json").unlink()
    with pytest.raises(CatalogConfigError) as refused:
        catalog_config.read_dataerai_projects()
    assert '"project": "<UUID>"' in str(refused.value)


# --- the registry: written whole or not at all, and the binding --------------------------------


def test_the_registry_is_replaced_by_a_rename_and_keeps_its_mode(site, monkeypatch):
    users = site / "users.json"
    os.chmod(users, 0o640)
    replaced: list[tuple[str, str]] = []
    real = os.replace

    def watched(src, dst, **kw):
        replaced.append((str(src), str(dst)))
        return real(src, dst, **kw)

    monkeypatch.setattr(os, "replace", watched)
    operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert [dst for _, dst in replaced] == [str(users)]
    assert Path(replaced[0][0]).parent == site
    assert stat.S_IMODE(users.stat().st_mode) == 0o640
    assert set(operator.read_users()) == {"ada", "bob", "cyd"}
    assert [p.name for p in site.iterdir() if p.name.startswith(".")] == []


def test_a_write_that_fails_leaves_the_registry_as_it_was(site, monkeypatch):
    before = (site / "users.json").read_bytes()

    def fails(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fails)
    with pytest.raises(OSError):
        operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert (site / "users.json").read_bytes() == before
    assert sorted(p.name for p in site.iterdir()) == ["dataerai-projects.json", "users.json"]


def test_a_binding_is_per_origin_and_is_never_written_over(site):
    assert operator.dataerai_binding(operator.read_users()["ada"], HOST) is None
    operator.bind_dataerai("ada", HOST, ADA_ID.upper(), "Ada Lovelace")
    entry = operator.read_users()["ada"]
    assert entry["name"] == "Ada Lovelace" and entry["email"] == "ada@fkf.example"
    assert operator.dataerai_binding(entry, HOST) == {"user_id": ADA_ID, "name": "Ada Lovelace"}
    assert operator.dataerai_binding(entry, "https://other.example.org") is None
    assert "bound_utc" in entry["dataerai"][HOST]
    with pytest.raises(RuntimeError):
        operator.bind_dataerai("ada", HOST, "22222222-bbbb-4bbb-8bbb-222222222222", "Bob")
    assert operator.dataerai_binding(operator.read_users()["ada"], HOST)["user_id"] == ADA_ID
    with pytest.raises(RuntimeError):
        operator.bind_dataerai("nobody", HOST, ADA_ID, "x")


def test_unbinding_removes_one_origin_and_leaves_the_rest_of_the_entry(site):
    operator.bind_dataerai("ada", HOST, ADA_ID, "Ada Lovelace")
    operator.bind_dataerai("ada", "https://other.example.org", ADA_ID, "Ada Lovelace")
    assert operator.unbind_dataerai("ada", HOST) is True
    entry = operator.read_users()["ada"]
    assert list(entry["dataerai"]) == ["https://other.example.org"]
    assert operator.unbind_dataerai("ada", HOST) is False
    assert operator.unbind_dataerai("ada", "https://other.example.org") is True
    assert operator.read_users()["ada"] == {"name": "Ada Lovelace", "email": "ada@fkf.example"}


@pytest.mark.parametrize("bindings", [None, "x", [], {HOST: "x"}, {HOST: {}},
                                      {HOST: {"user_id": 7}}, {HOST: {"user_id": ""}}])
def test_a_binding_in_another_shape_reads_as_unbound(bindings):
    assert operator.dataerai_binding({"name": "A", "dataerai": bindings}, HOST) is None


def test_a_session_records_its_project_only_when_given_one(site):
    plain = operator.start_session("ada", timedelta(hours=1))
    assert "project" not in plain
    assert "project" not in json.loads(operator.SESSION_PATH.read_text())
    with_project = operator.start_session("ada", timedelta(hours=1), project="battery")
    assert with_project["project"] == "battery"
    assert operator.read_session()["project"] == "battery"


# --- the store ------------------------------------------------------------------------------


def test_a_store_is_made_private_under_nimbus_own_folder(site):
    store = personal.store_for("ada", create=True)
    root = operator.SESSION_PATH.parent / "dataerai"
    assert store.path == root / "ada"
    assert store.credentials == root / "ada" / "dataerai" / "credentials"
    for folder in (root, store.path, store.path / "dataerai"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_a_store_that_does_not_exist_is_no_sign_in(site):
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_for("ada")
    assert "nimbus login username=ada" in str(refused.value)
    assert personal.holds_sign_in("ada") is False


@pytest.mark.parametrize("username", ["../ada", "a/b", "..", "", "ada\x00", "a" * 65, "ädä",
                                      "ada/../../etc"])
def test_a_username_cannot_name_anything_outside_the_stores(site, username):
    with pytest.raises(personal.PersonalSignInError):
        personal.store_for(username, create=True)
    root = operator.SESSION_PATH.parent
    made = [p for p in root.rglob("*")]
    assert all(root in p.parents for p in made)
    assert not (root.parent / "etc").exists()


@pytest.mark.parametrize("fault", ["store-mode", "inner-mode", "root-mode", "symlink",
                                   "file", "ancestor"])
def test_a_store_that_is_not_private_is_refused_naming_the_folder(site, tmp_path, fault):
    store = personal.store_for("ada", create=True)
    root = store.path.parent
    if fault == "store-mode":
        os.chmod(store.path, 0o750)
        named = store.path
    elif fault == "inner-mode":
        os.chmod(store.path / "dataerai", 0o701)
        named = store.path / "dataerai"
    elif fault == "root-mode":
        os.chmod(root, 0o770)
        named = root
    elif fault == "symlink":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        (store.path / "dataerai").rmdir()
        store.path.rmdir()
        store.path.symlink_to(elsewhere, target_is_directory=True)
        named = store.path
    elif fault == "file":
        (store.path / "dataerai").rmdir()
        (store.path / "dataerai").write_text("x")
        named = store.path / "dataerai"
    else:
        os.chmod(root.parent, 0o777)
        named = root.parent
    try:
        with pytest.raises(personal.PersonalSignInError) as refused:
            personal.store_for("ada")
        assert str(named) in str(refused.value)
        assert personal.holds_sign_in("ada") is False
    finally:
        os.chmod(root.parent, 0o700)


def test_creating_a_store_takes_group_and_other_write_off_nimbus_own_folder(site):
    home = operator.SESSION_PATH.parent
    os.chmod(home, 0o775)
    personal.store_for("ada", create=True)
    assert stat.S_IMODE(home.stat().st_mode) == 0o755


@pytest.mark.parametrize("fault", ["mode", "symlink", "folder"])
def test_a_sign_in_file_that_is_not_private_is_not_one(site, tmp_path, fault):
    store = personal.store_for("ada", create=True)
    if fault == "mode":
        store.credentials.write_text("{}")
        os.chmod(store.credentials, 0o640)
    elif fault == "symlink":
        real = tmp_path / "real"
        real.write_text("{}")
        os.chmod(real, 0o600)
        store.credentials.symlink_to(real)
    else:
        store.credentials.mkdir()
    # Something lies there, so a sign-out still clears it; it is never used.
    assert personal.holds_sign_in("ada") is True
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(store, HOST)
    assert "not a private file" in str(refused.value)


def test_what_dataerais_tools_are_run_with_holds_no_credential_and_no_keyring(
        site, monkeypatch):
    monkeypatch.setenv("DATAERAI_TOKEN", TOKEN)
    monkeypatch.setenv("DATAERAI_CREDENTIALS_JSON", TOKEN)
    monkeypatch.setenv("DATAERAI_SERVER_URL", "https://elsewhere.example.org")
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    monkeypatch.setenv("DATAERAI_ALLOW_INSECURE_HTTP", "1")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    store = personal.store_for("ada", create=True)
    env = store.child_env()
    assert env["XDG_CONFIG_HOME"] == str(store.path)
    assert [k for k in env if k.startswith("DATAERAI_")] == ["DATAERAI_ALLOW_INSECURE_HTTP"]
    assert "NIMBUS_CATALOG_PAT" not in env
    assert TOKEN not in "\n".join(f"{k}={v}" for k, v in env.items())
    bus = env["DBUS_SESSION_BUS_ADDRESS"]
    assert bus.startswith(f"unix:path={store.path}/")
    assert not os.path.exists(bus[len("unix:path="):])
    assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"


def test_the_environment_is_put_back_after_the_sdk_was_asked(site, monkeypatch):
    monkeypatch.setenv("DATAERAI_TOKEN", TOKEN)
    monkeypatch.setenv("XDG_CONFIG_HOME", "/somewhere/else")
    store = personal.store_for("ada", create=True)
    before = dict(os.environ)
    with store.environment():
        assert os.environ["XDG_CONFIG_HOME"] == str(store.path)
        assert "DATAERAI_TOKEN" not in os.environ
    assert dict(os.environ) == before
    with pytest.raises(RuntimeError), store.environment():
        raise RuntimeError("inside")
    assert dict(os.environ) == before


def test_the_sign_in_command_is_dataerais_and_names_the_server_and_no_token(site):
    for method, flag in (("device", "--device"), ("pat", "--pat-stdin")):
        argv = personal.sign_in_argv(HOST, method)
        assert argv[:5] == ["dataerai", "auth", "login", "--server", HOST]
        assert flag in argv and "--timeout" in argv
        assert not any("drai_" in a for a in argv)
    with pytest.raises(ValueError):
        personal.sign_in_argv(HOST, "browser")


# --- the token: from the person's own store, or not at all ---------------------------------------


class Rest:
    """Dataerai's ``dataerai.rest`` as nimbus uses it, reading the environment as the SDK does."""

    def __init__(self, server: str = HOST, token: str = TOKEN, path: Any = None):
        self.server, self.token, self.path = server, token, path
        self.asked: list[tuple[str, str | None]] = []

    def credentials_path(self):
        self.asked.append(("credentials_path", os.environ.get("XDG_CONFIG_HOME")))
        if self.path is not None:
            return self.path
        return Path(os.environ["XDG_CONFIG_HOME"]) / "dataerai" / "credentials"

    def resolve_server_url(self):
        self.asked.append(("resolve_server_url", os.environ.get("XDG_CONFIG_HOME")))
        return self.server

    def resolve_token(self):
        self.asked.append(("resolve_token", os.environ.get("XDG_CONFIG_HOME")))
        return self.token


def _signed_in(username: str = "ada") -> personal.Store:
    store = personal.store_for(username, create=True)
    store.credentials.write_text("{}")
    os.chmod(store.credentials, 0o600)
    return store


def test_the_token_is_asked_of_the_sdk_in_the_persons_store_and_remembered_for_hiding(
        site, monkeypatch):
    rest = Rest()
    monkeypatch.setattr(signin, "_sdk_rest", lambda: rest)
    store = _signed_in()
    assert personal.store_token(store, HOST) == TOKEN
    assert [what for what, _ in rest.asked] == [
        "credentials_path", "resolve_server_url", "resolve_token"]
    assert {xdg for _, xdg in rest.asked} == {str(store.path)}
    assert TOKEN not in catalog_config.shown(f"the token is {TOKEN}", 200)


def test_an_sdk_that_reads_another_file_is_not_asked_for_a_token(site, monkeypatch, tmp_path):
    rest = Rest(path=tmp_path / "dataerai" / "credentials")
    monkeypatch.setattr(signin, "_sdk_rest", lambda: rest)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "does not read its sign-in from the person's own store" in str(refused.value)
    assert [what for what, _ in rest.asked] == ["credentials_path"]


def test_an_sdk_that_cannot_say_where_it_reads_is_not_asked_for_a_token(site, monkeypatch):
    class Old:
        def __init__(self):
            self.asked: list[str] = []

        def resolve_server_url(self):
            self.asked.append("server")
            return HOST

        def resolve_token(self):
            self.asked.append("token")
            return TOKEN

    old = Old()
    monkeypatch.setattr(signin, "_sdk_rest", lambda: old)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "credentials_path" in str(refused.value)
    assert old.asked == []


def test_a_sign_in_for_another_server_gives_no_token(site, monkeypatch):
    rest = Rest(server="https://elsewhere.example.org")
    monkeypatch.setattr(signin, "_sdk_rest", lambda: rest)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "another server" in str(refused.value)
    assert "resolve_token" not in [what for what, _ in rest.asked]


def test_an_sdk_that_fails_is_named_by_its_type_and_its_words_are_not_repeated(
        site, monkeypatch):
    class Failing(Rest):
        def resolve_token(self):
            raise RuntimeError(f"refresh failed for {TOKEN}")

    monkeypatch.setattr(signin, "_sdk_rest", Failing)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "RuntimeError" in str(refused.value)
    assert TOKEN not in str(refused.value)
    assert refused.value.__context__ is None and refused.value.__cause__ is None


def test_an_sdk_that_does_not_answer_is_given_up_on(site, monkeypatch):
    import threading

    release = threading.Event()

    class Hanging(Rest):
        def resolve_server_url(self):
            release.wait(30)
            return HOST

    monkeypatch.setattr(signin, "_sdk_rest", Hanging)
    try:
        with pytest.raises(personal.PersonalSignInError) as refused:
            personal.store_token(_signed_in(), HOST, within=0.3)
        assert "within the 0.3 s" in str(refused.value)
    finally:
        release.set()


def test_without_the_extra_the_refusal_says_how_to_install_it(site, monkeypatch):
    def missing():
        raise ImportError("No module named 'dataerai'")

    monkeypatch.setattr(signin, "_sdk_rest", missing)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "pip install 'nimbus[dataerai]'" in str(refused.value)


# --- who deposits, and where ---------------------------------------------------------------------


def _logged_in(username: str = "ada", project: str = "battery",
               bound: str | None = ADA_ID) -> None:
    if bound is not None:
        operator.bind_dataerai(username, HOST, bound, "Ada Lovelace")
    _signed_in(username)
    operator.start_session(username, timedelta(hours=1), project=project)


def test_the_person_of_a_deposit_is_the_sessions_in_the_sessions_project(site):
    _logged_in()
    person = personal.person_for(CatalogConfig.from_env())
    assert (person.username, person.user_id, person.origin) == ("ada", ADA_ID, HOST)
    assert (person.project.name, person.project.project, person.project.collection) == (
        "battery", P1, C1)
    assert person.notes == []
    assert person.place() == {"host": HOST, "project_name": "battery",
                              "project": P1, "collection": C1}
    placed = personal.placed(CatalogConfig.from_env(), person)
    assert placed.require_dataerai_place() == (P1, C1)


@pytest.mark.parametrize("state, said", [
    ("nobody", "nobody is logged in"),
    ("no-project", "names no Dataerai project"),
    ("project-gone", "names no Dataerai project"),
    ("unbound", "not bound"),
    ("no-store", "no Dataerai sign-in"),
])
def test_with_nobody_to_deposit_as_nothing_is_sent_and_the_reason_says_what_to_run(
        site, state, said):
    if state == "no-project":
        operator.bind_dataerai("ada", HOST, ADA_ID, "Ada Lovelace")
        _signed_in()
        operator.start_session("ada", timedelta(hours=1))
    elif state == "project-gone":
        _logged_in(project="polymers")
    elif state == "unbound":
        _logged_in(bound=None)
    elif state == "no-store":
        operator.bind_dataerai("ada", HOST, ADA_ID, "Ada Lovelace")
        operator.start_session("ada", timedelta(hours=1), project="battery")
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.person_for(CatalogConfig.from_env())
    assert said in str(refused.value), str(refused.value)
    assert "nimbus login" in str(refused.value)
    assert "Nothing was sent" in str(refused.value)


def test_an_ended_session_is_signed_out_where_it_is_found_and_refused(site, monkeypatch):
    _logged_in()
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "not installed")
    session = json.loads(operator.SESSION_PATH.read_text())
    session["walltime_s"] = 0
    operator.SESSION_PATH.write_text(json.dumps(session))
    store = personal.store_for("ada")
    assert store.credentials.exists()
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.person_for(CatalogConfig.from_env())
    assert "ended" in str(refused.value) and "never used" in str(refused.value)
    assert not store.credentials.exists()


def test_a_manifests_project_is_used_and_a_differing_session_is_said(site):
    _logged_in(project="catalysis")
    manifest = {"acquired_by": "bob",
                "dataerai": {"host": HOST, "project_name": "battery",
                             "project": P1, "collection": C1}}
    person = personal.person_for(CatalogConfig.from_env(), manifest)
    assert person.project.name == "battery" and person.session_project.name == "catalysis"
    assert person.acquired_by == "bob"
    notes = " ".join(person.notes)
    assert "'battery'" in notes and "'catalysis'" in notes
    assert "acquired by 'bob' and is deposited by 'ada'" in notes


def test_a_manifest_that_names_no_project_goes_into_the_sessions(site):
    _logged_in(project="catalysis")
    person = personal.person_for(CatalogConfig.from_env(), {})
    assert person.project.name == "catalysis"


@pytest.mark.parametrize("place, said", [
    ({"host": HOST, "project": P1, "collection": C2}, "not in the site's list"),
    ({"host": HOST, "project": "x", "collection": C1}, "not two UUIDs"),
    ({"host": "https://other.example.org", "project": P1, "collection": C1},
     "another instance"),
    ("battery", "not two UUIDs"),
])
def test_a_manifest_whose_place_cannot_be_trusted_is_not_deposited_elsewhere(
        site, place, said):
    _logged_in()
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.person_for(CatalogConfig.from_env(), {"dataerai": place})
    assert said in str(refused.value), str(refused.value)


def test_the_deposit_block_says_who_deposited_and_who_acquired_in_nimbus_own_keys(site):
    _logged_in()
    person = personal.person_for(CatalogConfig.from_env(), {"acquired_by": "bob"})
    block = person.deposit_block({
        "entry.user1.name": {"value": "Bob Burnell"},
        "entry.user1.identifier_orcid": {"value": "0000-0002-1825-0097"},
        "entry.title": {"value": "unrelated"}})
    assert block == {
        "deposited_by": {"username": "ada", "dataerai_user_id": ADA_ID},
        "acquired_by": {"username": "bob", "name": "Bob Burnell",
                        "orcid": "0000-0002-1825-0097"},
        "project": "battery",
    }
    assert person.deposit_block({})["acquired_by"] == {"username": "bob"}


# --- every token is shown to be the bound account's before it is used ------------------------------


def _tokens(monkeypatch, me: dict[str, Any], rest: Rest | None = None):
    rest = rest or Rest()
    monkeypatch.setattr(signin, "_sdk_rest", lambda: rest)
    asked: list[str] = []

    def account_of(config, token):
        asked.append(token)
        return personal.Account(id=me["id"], name=me.get("name", ""))

    monkeypatch.setattr(personal, "account_of", account_of)
    config = CatalogConfig.from_env()
    person = personal.person_for(config)
    return personal.PersonTokens(config, person), asked, rest


def test_a_token_is_checked_against_the_binding_once_and_then_given(site, monkeypatch):
    _logged_in()
    tokens, asked, _ = _tokens(monkeypatch, {"id": ADA_ID, "name": "Ada Lovelace"})
    assert tokens(HOST) == TOKEN
    assert tokens(HOST) == TOKEN
    assert asked == [TOKEN]


def test_a_token_that_is_another_accounts_is_never_given_and_the_store_is_signed_out(
        site, monkeypatch):
    _logged_in()
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "not installed")
    tokens, _asked, _ = _tokens(
        monkeypatch, {"id": "22222222-bbbb-4bbb-8bbb-222222222222", "name": "Bob Burnell"})
    with pytest.raises(personal.PersonalSignInError) as refused:
        tokens(HOST)
    said = str(refused.value)
    for text in (ADA_ID, "Ada Lovelace", "22222222-bbbb-4bbb-8bbb-222222222222",
                 "Bob Burnell", "Nothing was sent"):
        assert text in said
    assert TOKEN not in said
    assert not personal.store_for("ada").credentials.exists()


def test_a_token_is_not_given_once_the_session_has_ended_or_become_someone_elses(
        site, monkeypatch):
    _logged_in()
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "not installed")
    tokens, _, _ = _tokens(monkeypatch, {"id": ADA_ID})
    assert tokens(HOST) == TOKEN
    operator.start_session("bob", timedelta(hours=1), project="battery")
    with pytest.raises(personal.PersonalSignInError):
        tokens(HOST)
    operator.start_session("ada", timedelta(hours=1), project="battery")
    assert tokens(HOST) == TOKEN
    session = json.loads(operator.SESSION_PATH.read_text())
    session["walltime_s"] = 0
    operator.SESSION_PATH.write_text(json.dumps(session))
    with pytest.raises(personal.PersonalSignInError):
        tokens(HOST)
    assert not personal.store_for("ada", create=True).credentials.exists()


def test_a_token_is_given_only_for_the_configured_host(site, monkeypatch):
    _logged_in()
    tokens, asked, _ = _tokens(monkeypatch, {"id": ADA_ID})
    with pytest.raises(Exception) as refused:
        tokens("https://elsewhere.example.org")
    assert TOKEN not in str(refused.value)
    assert asked == []


def test_a_backend_with_personal_sign_in_cannot_be_made_without_a_person(site):
    from nimbus.catalog.backends.dataerai import DataeraiCatalog

    with pytest.raises(CatalogConfigError) as refused:
        DataeraiCatalog(CatalogConfig.from_env())
    assert SWITCH in str(refused.value)


# --- signing out ------------------------------------------------------------------------------------


def test_signing_out_removes_the_sign_in_whatever_dataerais_command_did(site, monkeypatch):
    for outcome in ("ran", "failed", "not installed", "no answer"):
        store = _signed_in()
        (store.path / "dataerai" / ".credentials.tmp").write_text("{}")
        monkeypatch.setattr(personal, "_run_sign_out", lambda s, o=outcome: o)
        done = personal.sign_out("ada")
        assert done.removed is True, outcome
        assert not store.credentials.exists()
        assert not (store.path / "dataerai" / ".credentials.tmp").exists()
        said = done.said()
        assert said.startswith("ada: signed out of Dataerai on this PC")
        assert "not revoked on the server" in said
    assert personal.holds_sign_in("ada") is False


def test_signing_out_someone_with_no_store_says_so_and_does_not_fail(site):
    done = personal.sign_out("ada")
    assert done.held is False and done.removed is True
    assert "no Dataerai sign-in" in done.said()


def test_everyone_else_is_signed_out_and_the_one_kept_is_not(site, monkeypatch):
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _signed_in("ada")
    _signed_in("bob")
    assert sorted(personal.stored_usernames()) == ["ada", "bob"]
    done = personal.sign_out_others("bob")
    assert [d.username for d in done] == ["ada"]
    assert personal.holds_sign_in("ada") is False and personal.holds_sign_in("bob") is True
    assert [d.username for d in personal.sign_out_others(None)] == ["bob"]


# --- the manifest ----------------------------------------------------------------------------------


def test_a_run_begun_by_a_logged_in_person_records_them_and_their_project(site):
    _logged_in()
    assert personal.placement_now() == {
        "acquired_by": "ada",
        "dataerai": {"host": HOST, "project_name": "battery", "project": P1,
                     "collection": C1},
    }


def test_a_run_begun_with_nobody_logged_in_records_nobody(site):
    assert personal.placement_now() is None


def test_with_the_switch_off_a_run_asks_nothing_of_this_module(site, monkeypatch):
    from nimbus.runs import storage

    monkeypatch.delenv(SWITCH)
    monkeypatch.setattr(personal, "placement_now",
                        lambda: (_ for _ in ()).throw(AssertionError("asked")))
    assert storage._placement_now() is None
    monkeypatch.setenv(SWITCH, "0")
    assert storage._placement_now() is None


def test_bookkeeping_that_fails_does_not_stop_a_run(site, monkeypatch):
    from nimbus.runs import storage

    def fails():
        raise RuntimeError(f"broken with {TOKEN}")

    monkeypatch.setattr(personal, "placement_now", fails)
    with pytest.warns(RuntimeWarning) as warned:
        assert storage._placement_now() is None
    assert TOKEN not in str(warned[0].message)


def test_personal_sign_in_is_refused_off_linux(site, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_for("ada", create=True)
    assert "Linux" in str(refused.value)
