"""Personal sign-in, piece by piece: the switch, the site's projects, the store, the binding, the token.

The commands as a person runs them are in ``tests/test_personal_signin_e2e.py``.
Here each piece is held alone. Dataerai's SDK is stood in for by a module
``dataerai.rest`` written into a folder on the import path (``Rest``), which
answers what the SDK was measured to answer: nimbus asks the SDK in a child
process that has the person's environment, never in this one, so the
stand-in is one a child can import, and it writes down which process asked
it and with what environment.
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
    # No test here asks this machine's systemd for anything.
    monkeypatch.setattr(personal, "_scheduler", lambda command: None)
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


def test_this_process_environment_is_never_changed_to_ask_the_sdk(site, monkeypatch, rest):
    """S2: the SDK is asked in a child given the person's environment; ``os.environ`` is not
    swapped, so a call given up on can neither hold a swap nor wake in the OS account's."""
    monkeypatch.setenv("XDG_CONFIG_HOME", "/somewhere/else")
    monkeypatch.setenv("DATAERAI_SERVER_URL", "https://elsewhere.example.org")
    sdk = rest()
    store = _signed_in()
    before = dict(os.environ)
    seen: list[dict[str, str]] = []
    real = personal._spawn

    def watched(argv, env, cwd, **pipes):
        seen.append(dict(os.environ))
        return real(argv, env, cwd, **pipes)

    monkeypatch.setattr(personal, "_spawn", watched)
    assert personal.store_token(store, HOST) == TOKEN
    assert seen == [before] and dict(os.environ) == before
    assert not hasattr(personal.Store, "environment")
    # The SDK saw the person's environment all the same, in another process.
    assert {a["xdg"] for a in sdk.asked} == {str(store.path)}
    assert {a["pid"] for a in sdk.asked}.isdisjoint({os.getpid()})
    assert all(a["dataerai_env"] == [] for a in sdk.asked)


def test_the_sign_in_command_is_dataerais_and_names_the_server_and_no_token(site):
    for method, flag in (("device", "--device"), ("pat", "--pat-stdin")):
        argv = personal.sign_in_argv(HOST, method)
        assert argv[:5] == ["dataerai", "auth", "login", "--server", HOST]
        assert flag in argv and "--timeout" in argv
        assert not any("drai_" in a for a in argv)
    with pytest.raises(ValueError):
        personal.sign_in_argv(HOST, "browser")


# --- the token: from the person's own store, or not at all ---------------------------------------


_REST = r"""
import json, os, time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
conf = json.loads((HERE / "rest.json").read_text(encoding="utf-8"))
if conf.get("import_error"):
    raise ImportError("No module named 'dataerai'")


def _asked(what):
    with open(HERE / "asked.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "what": what, "pid": os.getpid(), "xdg": os.environ.get("XDG_CONFIG_HOME"),
            "dataerai_env": sorted(k for k in os.environ if k.startswith("DATAERAI_")
                                   and k != "DATAERAI_ALLOW_INSECURE_HTTP"),
            "keyring": os.environ.get("PYTHON_KEYRING_BACKEND")}) + "\n")


if not conf.get("no_where"):
    def credentials_path():
        _asked("credentials_path")
        if conf.get("path") is not None:
            return Path(conf["path"])
        return Path(os.environ["XDG_CONFIG_HOME"]) / "dataerai" / "credentials"


def resolve_server_url():
    _asked("resolve_server_url")
    if conf.get("hang"):
        time.sleep(conf["hang"])
    return conf["server"]


def resolve_token():
    _asked("resolve_token")
    if conf.get("token_raises"):
        raise RuntimeError(conf["token_raises"])
    if conf.get("slow_token"):
        time.sleep(conf["slow_token"])
    return conf["token"]
"""


class Rest:
    """Dataerai's ``dataerai.rest`` as nimbus uses it, as a module a child process imports.

    Written into ``folder``, which the test puts on the import path; its
    answers are the settings given, and each call is written down with the
    process that made it and the environment that process had.
    """

    def __init__(self, folder: Path, **settings: Any):
        self.folder = folder
        package = folder / "dataerai"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "rest.py").write_text(_REST, encoding="utf-8")
        self.configure(**settings)

    def configure(self, **settings: Any) -> None:
        conf = {"server": HOST, "token": TOKEN, **settings}
        if conf.get("path") is not None:
            conf["path"] = str(conf["path"])
        (self.folder / "rest.json").write_text(json.dumps(conf), encoding="utf-8")

    @property
    def asked(self) -> list[dict[str, Any]]:
        path = self.folder / "asked.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    @property
    def whats(self) -> list[str]:
        return [a["what"] for a in self.asked]


@pytest.fixture
def rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Put a stand-in ``dataerai.rest`` on the import path: ``rest(**settings)`` gives it."""
    made: list[Rest] = []

    def make(**settings: Any) -> Rest:
        if made:
            made[0].configure(**settings)
            return made[0]
        folder = tmp_path / "stand-in-rest"
        made.append(Rest(folder, **settings))
        monkeypatch.syspath_prepend(str(folder))
        return made[0]

    return make


def _signed_in(username: str = "ada") -> personal.Store:
    store = personal.store_for(username, create=True)
    store.credentials.write_text("{}")
    os.chmod(store.credentials, 0o600)
    return store


def test_the_token_is_asked_of_the_sdk_in_the_persons_store_and_remembered_for_hiding(
        site, rest):
    sdk = rest()
    store = _signed_in()
    assert personal.store_token(store, HOST) == TOKEN
    assert sdk.whats == ["credentials_path", "resolve_server_url", "resolve_token"]
    assert {a["xdg"] for a in sdk.asked} == {str(store.path)}
    assert {a["keyring"] for a in sdk.asked} == {"keyring.backends.null.Keyring"}
    assert TOKEN not in catalog_config.shown(f"the token is {TOKEN}", 200)


def test_an_sdk_that_reads_another_file_is_not_asked_for_a_token(site, rest, tmp_path):
    sdk = rest(path=tmp_path / "dataerai" / "credentials")
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "does not read its sign-in from the person's own store" in str(refused.value)
    assert sdk.whats == ["credentials_path"]


def test_an_sdk_that_cannot_say_where_it_reads_is_not_asked_for_a_token(site, rest):
    old = rest(no_where=True)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "credentials_path" in str(refused.value)
    assert old.asked == []


def test_a_sign_in_for_another_server_gives_no_token(site, rest):
    sdk = rest(server="https://elsewhere.example.org")
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "another server" in str(refused.value)
    assert "resolve_token" not in sdk.whats


def test_an_sdk_that_fails_is_named_by_its_type_and_its_words_are_not_repeated(site, rest):
    rest(token_raises=f"refresh failed for {TOKEN}")
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST)
    assert "RuntimeError" in str(refused.value)
    assert TOKEN not in str(refused.value)
    assert refused.value.__context__ is None and refused.value.__cause__ is None


def test_an_sdk_that_does_not_answer_is_given_up_on(site, rest):
    rest(hang=30)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(_signed_in(), HOST, within=0.3)
    assert "within the 0.3 s" in str(refused.value)


def test_an_sdk_that_does_not_answer_is_killed_and_holds_nothing(site, rest):
    """S2: the call given up on is a process, ended with the wait: it cannot wake later and
    read or refresh anything, and it holds no lock another asking would wait for."""
    import time

    sdk = rest(hang=60)
    store = _signed_in()
    before = dict(os.environ)
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.store_token(store, HOST, within=5)
    assert "say which server it is signed in to within the 5 s" in str(refused.value)
    hung = {a["pid"] for a in sdk.asked}
    assert len(hung) == 1 and hung.isdisjoint({os.getpid()})
    assert personal._process_began(hung.pop()) is None, "the child still runs"
    assert dict(os.environ) == before
    # The next asking is not held up by the one that hung.
    sdk.configure()
    began = time.monotonic()
    assert personal.store_token(store, HOST, within=20) == TOKEN
    assert time.monotonic() - began < 15


def test_two_askings_at_once_never_ask_the_sdk_for_one_token_together(site, rest):
    """N29, per store: one process at a time refreshes a sign-in; a second waits its turn,
    or fails closed where the first does not finish in the time it has."""
    import threading

    sdk = rest(slow_token=1.5)
    store = _signed_in()
    results: list[object] = []

    def ask(within: float) -> None:
        try:
            results.append(personal.store_token(store, HOST, within=within))
        except personal.PersonalSignInError as exc:
            results.append(exc)

    first = threading.Thread(target=ask, args=(30,))
    first.start()
    while "resolve_token" not in sdk.whats:
        first.join(0.05)
    ask(0.5)  # the first holds the store's lock for another second and more
    first.join(30)
    assert results[1] == TOKEN
    assert isinstance(results[0], personal.PersonalSignInError)
    assert "another nimbus on this PC is asking" in str(results[0])
    assert sdk.whats.count("resolve_token") == 1


def test_without_the_extra_the_refusal_says_how_to_install_it(site, rest):
    rest(import_error=True)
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
    # N21: the block also names everyone who deposited, this one first (with the time).
    (depositor,) = block.pop("depositors")
    assert {k: depositor[k] for k in ("username", "dataerai_user_id")} == {
        "username": "ada", "dataerai_user_id": ADA_ID}
    assert depositor["utc"].endswith("+00:00")
    assert block == {
        "deposited_by": {"username": "ada", "dataerai_user_id": ADA_ID},
        "acquired_by": {"username": "bob", "name": "Bob Burnell",
                        "orcid": "0000-0002-1825-0097"},
        "project": "battery",
    }
    assert person.deposit_block({})["acquired_by"] == {"username": "bob"}


# --- every token is shown to be the bound account's before it is used ------------------------------


def _tokens(monkeypatch, me: dict[str, Any], rest: Any):
    rest = rest()
    asked: list[str] = []

    def account_of(config, token):
        asked.append(token)
        return personal.Account(id=me["id"], name=me.get("name", ""))

    monkeypatch.setattr(personal, "account_of", account_of)
    config = CatalogConfig.from_env()
    person = personal.person_for(config)
    return personal.PersonTokens(config, person), asked, rest


def test_a_token_is_checked_against_the_binding_once_and_then_given(site, monkeypatch, rest):
    _logged_in()
    tokens, asked, _ = _tokens(monkeypatch, {"id": ADA_ID, "name": "Ada Lovelace"}, rest)
    assert tokens(HOST) == TOKEN
    assert tokens(HOST) == TOKEN
    assert asked == [TOKEN]


def test_a_token_that_is_another_accounts_is_never_given_and_the_store_is_signed_out(
        site, monkeypatch, rest):
    _logged_in()
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "not installed")
    tokens, _asked, _ = _tokens(
        monkeypatch, {"id": "22222222-bbbb-4bbb-8bbb-222222222222", "name": "Bob Burnell"}, rest)
    with pytest.raises(personal.PersonalSignInError) as refused:
        tokens(HOST)
    said = str(refused.value)
    for text in (ADA_ID, "Ada Lovelace", "22222222-bbbb-4bbb-8bbb-222222222222",
                 "Bob Burnell", "Nothing was sent"):
        assert text in said
    assert TOKEN not in said
    assert not personal.store_for("ada").credentials.exists()


def test_a_token_is_not_given_once_the_session_has_ended_or_become_someone_elses(
        site, monkeypatch, rest):
    _logged_in()
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "not installed")
    tokens, _, _ = _tokens(monkeypatch, {"id": ADA_ID}, rest)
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


def test_a_token_is_given_only_for_the_configured_host(site, monkeypatch, rest):
    _logged_in()
    tokens, asked, _ = _tokens(monkeypatch, {"id": ADA_ID}, rest)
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


# --- review of 2026-12-10: the binding under the lock, the daemon, the guards ------------------


def test_one_dataerai_account_is_never_bound_to_two_users_whoever_asks(site):
    """S3: the rule was checked by the login before it asked, not where the binding is written."""
    operator.bind_dataerai("ada", HOST, ADA_ID, "Ada Lovelace")
    with pytest.raises(RuntimeError, match="already bound to the nimbus user 'ada'"):
        operator.bind_dataerai("bob", HOST, ADA_ID, "Ada Lovelace")
    assert operator.dataerai_binding(operator.read_users()["bob"], HOST) is None
    # Another origin is another instance: its accounts are its own.
    operator.bind_dataerai("bob", "https://other.example.org", ADA_ID, "Ada Lovelace")


def _stand_in_command(tmp_path: Path, **settings: Any):
    from .stand_in_dataerai_cli import install

    return install(tmp_path / "bin", sys.executable, **settings)


def _alive(pid: int) -> bool:
    return personal._process_began(pid) is not None


def test_nimbus_starts_the_persons_daemon_itself_and_sign_out_ends_that_process(site, tmp_path):
    """N7, N11: the daemon gets the person's environment outright, is recorded, and is seen to be gone."""
    cli = _stand_in_command(tmp_path, watch=[TOKEN])
    store = _signed_in()
    started = personal.start_daemon(store, str(cli.bin / "dataerai"))
    try:
        assert started.why_not is None and started.process is not None
        pid = started.process.pid
        (call,) = cli.calls()
        assert call["outcome"] == "daemon" and call["xdg_config_home"] == str(store.path)
        assert call["socket"] == call["socket_env"] == str(store.socket_path)
        assert call["keyring_out_of_reach"] is True and call["env_holds"] == []
        record = json.loads(store.pid_path.read_text(encoding="utf-8"))
        assert record["pid"] == pid and record["began"] == personal._process_began(pid)
        assert stat.S_IMODE(store.pid_path.stat().st_mode) == 0o600
        assert personal.live_daemon(store.path) == pid
        # One already serving the store is left to serve, and not started twice.
        assert personal.start_daemon(store, str(cli.bin / "dataerai")).process is None
        assert len(cli.calls()) == 1

        done = personal.sign_out("ada")
        assert (done.daemon, done.daemon_pid, done.clean) == ("stopped", pid, True)
        assert f"(PID {pid}) was stopped, and is gone" in done.said()
        started.process.wait(timeout=10)
        assert not _alive(pid)
        assert not store.socket_path.exists() and not store.pid_path.exists()
        assert personal.holds_anything("ada") is False
    finally:
        if started.process is not None and started.process.poll() is None:
            started.process.kill()
            started.process.wait()


def test_a_daemon_that_ignores_a_polite_request_is_killed_and_seen_gone(
        site, tmp_path, monkeypatch):
    cli = _stand_in_command(tmp_path, daemon_start="ignore-term")
    monkeypatch.setattr(personal, "DAEMON_STOP_TIMEOUT_S", 0.5)
    store = _signed_in()
    started = personal.start_daemon(store, str(cli.bin / "dataerai"))
    assert started.process is not None, started.why_not
    try:
        done = personal.sign_out("ada")
        assert done.daemon == "stopped" and done.clean
        started.process.wait(timeout=10)
    finally:
        if started.process.poll() is None:
            started.process.kill()
            started.process.wait()


@pytest.mark.parametrize("how, why", [("exit", "ended as it was started (status 3)"),
                                      ("silent", "did not listen within")])
def test_a_daemon_that_does_not_start_is_ended_and_nothing_of_it_is_left(
        site, tmp_path, monkeypatch, how, why):
    cli = _stand_in_command(tmp_path, daemon_start=how)
    monkeypatch.setattr(personal, "DAEMON_START_TIMEOUT_S", 1.0)
    monkeypatch.setattr(personal, "DAEMON_STOP_TIMEOUT_S", 1.0)
    store = _signed_in()
    started = personal.start_daemon(store, str(cli.bin / "dataerai"))
    assert started.process is None and why in started.why_not
    (call,) = cli.calls()
    assert not _alive(call["pid"])
    assert not store.pid_path.exists() and not store.socket_path.exists()
    assert personal.start_daemon(store, None).why_not == "the `dataerai` command is not installed"


def test_a_daemon_nimbus_cannot_end_is_said_to_be_still_running(site, monkeypatch):
    """N7: ``the daemon was stopped`` was said where a stop had only been asked for."""
    import subprocess

    store = _signed_in()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        store.pid_path.write_text(json.dumps(
            {"pid": other.pid, "began": personal._process_began(other.pid)}), encoding="utf-8")

        def refused(pid, sig):
            raise PermissionError(1, "Operation not permitted")

        with monkeypatch.context() as patched:
            patched.setattr(personal.os, "kill", refused)
            done = personal.sign_out("ada")
        assert (done.daemon, done.daemon_pid) == ("left", other.pid)
        assert done.removed is True and done.clean is False
        said = done.said()
        assert "STILL RUNNING" in said and f"kill {other.pid}" in said
        assert "was stopped" not in said
        assert personal.holds_anything("ada") is True, "the record of it stays, to be ended later"
    finally:
        other.kill()
        other.wait()


def test_a_recorded_number_that_is_another_process_by_now_is_never_signalled(site, monkeypatch):
    import subprocess

    store = _signed_in()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        store.pid_path.write_text(json.dumps({"pid": other.pid, "began": "1"}),
                                  encoding="utf-8")
        signalled: list[int] = []
        with monkeypatch.context() as patched:
            patched.setattr(personal.os, "kill", lambda pid, sig: signalled.append(pid))
            done = personal.sign_out("ada")
        assert done.daemon == "stale" and signalled == [] and other.poll() is None
        assert not store.pid_path.exists()
    finally:
        other.kill()
        other.wait()


def test_a_store_with_no_sign_in_file_and_something_else_of_a_sign_in_is_not_empty(site):
    """N7: ``sign_out_others`` and the login skipped a store that held a daemon's socket and no file."""
    store = _signed_in()
    store.credentials.unlink()
    assert personal.holds_sign_in("ada") is False and personal.holds_anything("ada") is False
    for left in ("daemon.sock", "daemon.pid"):
        (store.path / left).write_text("", encoding="utf-8")
        assert personal.holds_anything("ada") is True, left
        assert [d.username for d in personal.sign_out_others(None)] == ["ada"]
        assert personal.holds_anything("ada") is False or left == "daemon.sock"
        (store.path / left).unlink(missing_ok=True)
    (store.path / "dataerai" / ".credentials.tmp").write_text("{}", encoding="utf-8")
    assert personal.holds_anything("ada") is True


def test_a_sign_in_that_cannot_be_removed_is_not_clean_and_says_where_it_lies(site):
    """S1: what ``logout`` and ``login`` judge by."""
    store = _signed_in()
    folder = store.credentials.parent
    os.chmod(folder, 0o500)
    try:
        done = personal.sign_out("ada")
    finally:
        os.chmod(folder, 0o700)
    assert done.removed is False and done.clean is False
    said = done.said()
    assert "could NOT be removed" in said and str(store.path) in said
    assert "signed out of Dataerai on this PC" not in said
    assert personal.holds_sign_in("ada") is True


def test_a_request_with_personal_sign_in_cannot_be_made_with_the_shared_credential(site):
    """N9: ``DataeraiHttp(config)`` and ``DataeraiInstance(config)`` fell back to the PC's own sign-in."""
    from nimbus.catalog.backends.dataerai import DataeraiInstance
    from nimbus.catalog.backends.dataerai_http import DataeraiHttp

    config = CatalogConfig.from_env()
    assert config.dataerai_personal is True
    for make in (DataeraiHttp, DataeraiInstance):
        with pytest.raises(CatalogConfigError) as refused:
            make(config)
        assert SWITCH in str(refused.value) and "Nothing was sent" in str(refused.value)
    # Given whose sign-in a request carries, it is made as before.
    assert DataeraiHttp(config, token_for=lambda host: TOKEN) is not None


@pytest.mark.parametrize("project", [5, ["battery"], {"name": "battery"}, None, True])
def test_a_session_whose_project_is_not_text_names_no_project_and_stops_no_run(site, project):
    """N12: a hand-edited session with a list for its project raised ``TypeError`` as a run began."""
    _logged_in()
    session = json.loads(operator.SESSION_PATH.read_text(encoding="utf-8"))
    session["project"] = project
    operator.SESSION_PATH.write_text(json.dumps(session), encoding="utf-8")
    assert personal.placement_now() == {"acquired_by": "ada"}


def test_a_pc_with_nothing_to_schedule_a_sign_out_with_says_why(site, monkeypatch):
    """S5: the reason is the login's to say; the sign-out is then made by the next command."""
    assert "no systemd-run" in personal.schedule_sign_out(3600)
    personal.cancel_scheduled_sign_out()  # and taking one back, where there is none, is nothing

    ran: list[list[str]] = []
    monkeypatch.setattr(personal, "_scheduler", lambda command: f"/usr/bin/{command}")
    monkeypatch.setattr(personal, "_run_scheduler", lambda argv: ran.append(argv) or 1)
    assert "did not take the job" in personal.schedule_sign_out(3600)
    # What was scheduled before is taken back first: the timer, and the job
    # itself where it is running (N5), each by the name that is this home's.
    unit = personal.sign_out_unit()
    assert unit.startswith("nimbus-dataerai-sign-out-") and len(unit) == len(
        "nimbus-dataerai-sign-out-") + 10
    assert [argv[0] for argv in ran] == [
        "/usr/bin/systemctl", "/usr/bin/systemctl", "/usr/bin/systemd-run"]
    assert [argv[-2:] for argv in ran[:2]] == [
        ["stop", f"{unit}.timer"], ["stop", f"{unit}.service"]]
    job = ran[2]
    assert f"--unit={unit}" in job and "--property=WorkingDirectory=/" in job
    # The job is nimbus's own sign-out, by this Python, isolated (S3): no
    # `-m`, which would import from the folder systemd starts it in.
    command = job[job.index("--") + 1:]
    assert command[:3] == [sys.executable, "-I", "-c"] and "-m" not in command
    assert "--on-active=3605s" in job and job[-2:] == ["logout", "--expired"]
    assert not [a for a in job if TOKEN in a or a.startswith("--setenv=NIMBUS")]


def test_the_scheduled_sign_out_leaves_a_live_session_alone_whoever_it_was_meant_for(site,
                                                                                    monkeypatch):
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _logged_in("ada")
    _signed_in("bob")
    assert [d.username for d in personal.sign_out_expired()] == ["bob"]
    assert personal.holds_sign_in("ada") is True
    session = json.loads(operator.SESSION_PATH.read_text(encoding="utf-8"))
    session["walltime_s"] = 0
    operator.SESSION_PATH.write_text(json.dumps(session), encoding="utf-8")
    assert [d.username for d in personal.sign_out_expired()] == ["ada"]
    assert personal.holds_sign_in("ada") is False


# --- the last review round (2026-12-10) ---------------------------------------------------------


def _end_booking() -> None:
    session = json.loads(operator.SESSION_PATH.read_text(encoding="utf-8"))
    session["walltime_s"] = 0
    operator.SESSION_PATH.write_text(json.dumps(session), encoding="utf-8")


def _hold_login_lock() -> int:
    """Hold the login lock as another process's login would: a lock of an open file of its own."""
    import fcntl

    descriptor = os.open(personal.stores_root() / personal.LOGIN_LOCK_NAME,
                         os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return descriptor


def test_no_sign_out_made_unasked_removes_the_sign_in_of_a_login_under_way(site, monkeypatch):
    """S1: the booking before had ended, and its scheduled sign-out removed the sign-in a login had just made."""
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    monkeypatch.setattr(personal, "UNASKED_LOCK_WAIT_S", 0.2)
    _logged_in("ada")
    _end_booking()
    _signed_in("bob")  # the login under way has signed Bob in, and started no session yet
    held = _hold_login_lock()
    try:
        assert personal.sign_out_expired(wait=0.2) is None
        assert personal.end_expired_session() is None
        assert personal.sign_out_others(None) == []
        with pytest.raises(personal.PersonalSignInError, match="ended"):
            personal.person_for(CatalogConfig.from_env())
        assert personal.holds_sign_in("bob") is True and personal.holds_sign_in("ada") is True
    finally:
        os.close(held)
    # The login is over (or died: a lock ends with whatever held it), and
    # what has ended is signed out after all.
    done = personal.sign_out_expired(wait=0.2)
    assert sorted(d.username for d in done) == ["ada", "bob"]
    assert personal.holds_sign_in("ada") is False and personal.holds_sign_in("bob") is False


def test_a_login_that_dies_holds_no_lock_and_its_own_sign_outs_are_not_held_up(site, monkeypatch):
    """S1: the lock is the kernel's, gone with the process; and a login signs others out under its own."""
    import subprocess

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _signed_in("ada")
    lock = personal.stores_root() / personal.LOGIN_LOCK_NAME
    holder = subprocess.Popen(
        [sys.executable, "-I", "-c",
         ("import fcntl, os, sys, time\n"
          "d = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
          "fcntl.flock(d, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(600)\n"),
         str(lock)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with personal.login_lock(0.2) as free:
            assert free is False
        holder.kill()
        holder.wait(timeout=30)
        with personal.login_lock(5.0, create=True) as free:
            assert free is True
            # Held by this process, as by a login: what it signs out itself goes on.
            with personal.login_lock(0.0) as again:
                assert again is True
            assert [d.username for d in personal.sign_out_others(None)] == ["ada"]
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()
    assert personal.stored_usernames() == ["ada"], "the lock is a file, and no store"


@pytest.mark.parametrize("fault, status", [(KeyboardInterrupt, 1), (OSError, None)])
def test_a_login_that_is_cut_short_anywhere_signs_its_store_out(site, monkeypatch, fault, status):
    """S2: one way out for the whole of the sign-in: the store is signed out, and the status is not zero."""
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")

    def signs_in_and_is_cut_short(config, username, entry, method, *, extends=False,
                                  fresh=None):
        _signed_in(username)
        raise fault("the terminal is gone")

    monkeypatch.setattr(login, "_sign_in_personal", signs_in_and_is_cut_short)
    try:
        code = login.main(["username=ada", "walltime=1h", "project=battery"])
    except KeyboardInterrupt:  # must not reach pytest, which would take it for its own
        pytest.fail("the interruption left the login as it was raised")
    except OSError:
        code = None
    assert code == status
    assert personal.holds_sign_in("ada") is False, "the sign-in outlived the login"
    assert operator.read_session() is None


def test_the_sign_out_that_answers_an_interruption_is_not_itself_interrupted(site, monkeypatch):
    """S2: a second Ctrl-C, or SIGTERM then SIGHUP, would have ended the sign-out half way."""
    import signal

    seen: list[str] = []

    def slow_sign_out(username):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            os.kill(os.getpid(), sig)
        seen.append(username)
        return personal.SignedOut(username=username)

    monkeypatch.setattr(personal, "sign_out", slow_sign_out)
    before = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
    try:
        personal.sign_out_whatever_is_told("ada")
    except KeyboardInterrupt:
        pytest.fail("the sign-out was interrupted")
    assert seen == ["ada"]
    assert [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)] == before


def test_the_sdk_is_asked_in_an_isolated_python_that_imports_nothing_from_the_store(
        site, rest, monkeypatch):
    """S3: the child ran ``python -c`` in the store, where ``json.py`` was imported before the SDK."""
    rest()
    store = _signed_in()
    marker = site / "planted-ran"
    for name in ("json", "keyring", "importlib", "os"):
        (store.path / f"{name}.py").write_text(
            f"open({str(marker)!r}, 'a').write({name!r} + '\\n')\n", encoding="utf-8")
    started: list[tuple[list[str], str]] = []
    real = personal._spawn

    def watched(argv, env, cwd, **pipes):
        started.append((list(argv), str(cwd)))
        return real(argv, env, cwd, **pipes)

    monkeypatch.setattr(personal, "_spawn", watched)
    monkeypatch.setenv("PYTHONPATH", str(store.path))
    monkeypatch.chdir(store.path)
    monkeypatch.setattr(sys, "path", ["", *sys.path])  # as `python -c` in the store has it
    assert personal.store_token(store, HOST) == TOKEN
    assert not marker.exists(), marker.read_text()
    ((argv, cwd),) = started
    assert argv[:4] == [sys.executable, "-I", "-B", "-c"] and cwd == "/"
    assert str(store.path) not in json.loads(argv[5]) and "" not in json.loads(argv[5])


def test_the_import_path_of_a_helper_leaves_out_where_nimbus_stood_and_its_own_state(
        site, monkeypatch, tmp_path):
    here = tmp_path / "stood-here"
    here.mkdir()
    # nimbus itself is always found, by where this very package lies.
    own = str(Path(personal.__file__).resolve().parents[3])
    store = personal.store_for("ada", create=True)
    monkeypatch.chdir(here)
    for first in ("", str(here)):
        monkeypatch.setattr(sys, "path", [first, "/usr/lib/somewhere", str(store.path),
                                          str(personal.stores_root().parent), "relative"])
        assert personal._import_path() == ["/usr/lib/somewhere", str(here / "relative"), own]
    # Named again further on (PYTHONPATH), the folder is a choice, and stays.
    monkeypatch.setattr(sys, "path", ["/usr/lib/somewhere", str(here)])
    assert personal._import_path() == ["/usr/lib/somewhere", str(here), own]


def test_the_scheduled_job_runs_nimbus_itself_whatever_lies_where_systemd_starts_it(
        site, tmp_path):
    """S3: ``python -m nimbus.tools`` in the account's home ran a ``nimbus.py`` found there."""
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    marker = tmp_path / "planted-ran"
    (home / "nimbus.py").write_text(f"open({str(marker)!r}, 'w').write('ran')\n",
                                    encoding="utf-8")
    done = subprocess.run(
        personal.expiry_command(), cwd=str(home), capture_output=True, text=True, timeout=120,
        env={"HOME": str(home), "PATH": os.environ.get("PATH", ""),
             "PYTHONPATH": str(home)}, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not marker.exists(), "a file in the job's folder was run for nimbus"


class _CutShort:
    """A file whose writes are cut short: ``after`` of them are made whole, then one half, then the power is lost."""

    def __init__(self, handle, after: int):
        self._handle, self._left = handle, after

    def write(self, data):
        if self._left <= 0:
            self._handle.write(data[:len(data) // 2])
            self._handle.flush()
            raise OSError("the power is lost")
        self._left -= 1
        return self._handle.write(data)

    def __getattr__(self, name):
        return getattr(self._handle, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()
        return False


@pytest.mark.parametrize("after", [0, 1, 2])
def test_a_registry_written_in_place_is_never_left_half_written_for_a_reader(
        site, monkeypatch, after):
    """S4: the write in place emptied the file first, and a crash, or a reader at that moment, found that."""
    import builtins

    users = site / "users.json"
    os.link(users, site / "another-name-of-it")  # so it is written in place
    before = operator.read_users()
    inode = users.stat().st_ino

    def cut_short(path, mode="r", *args, **kwargs):
        handle = builtins.open(path, mode, *args, **kwargs)  # noqa: SIM115 - handed on, as open is
        if Path(path) == users and mode != "r" and "r" != mode[:1] + mode[1:2].replace("b", ""):
            return _CutShort(handle, after)
        return handle

    monkeypatch.setattr(operator, "open", cut_short, raising=False)
    with pytest.raises(OSError, match="power"):
        operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    # Whoever reads it now, with no lock, finds the registry as it was.
    assert operator.read_users() == before
    monkeypatch.delattr(operator, "open")
    # And the next write makes it whole, the same file still, with no copy left beside it.
    operator.write_user("dee", {"name": "Dee", "email": "dee@fkf.example"})
    assert set(operator.read_users()) == {"ada", "bob", "dee"}
    assert json.loads(users.read_text(encoding="utf-8")) == operator.read_users()
    assert users.stat().st_ino == inode
    assert sorted(p.name for p in site.iterdir()) == [
        "another-name-of-it", "dataerai-projects.json", "users.json"]


def test_a_registry_that_does_not_parse_is_read_from_the_copy_and_never_as_empty(site):
    """S4: a reader finds the registry as it was; with no copy it is refused, not taken for empty."""
    users = site / "users.json"
    whole = users.read_bytes()
    before = operator.read_users()
    copy = operator._backup_path(users)
    copy.write_bytes(whole)
    users.write_bytes(b"\0" + whole[1:len(whole) // 2])
    assert operator.read_users() == before
    copy.unlink()
    with pytest.raises(ValueError):
        operator.read_users()
    with pytest.raises(ValueError):
        operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert users.read_bytes() == b"\0" + whole[1:len(whole) // 2], "nothing was written over it"


def test_a_registry_that_cannot_be_read_does_not_stop_an_acquisition(site, monkeypatch):
    """S4: ``current_operator`` is called for every frame, and raised what the registry raised."""
    operator.start_session("ada", timedelta(hours=1))
    assert operator.current_operator()["name"] == "Ada Lovelace"
    (site / "users.json").write_bytes(b"\0half a regis")
    monkeypatch.setenv("NIMBUS_OPERATOR", "Whoever The Environment Says")
    with pytest.warns(RuntimeWarning, match="user registry could not be read"):
        assert operator.current_operator() == {"name": "Whoever The Environment Says"}


def test_a_copy_left_by_a_write_that_did_not_finish_does_not_outlive_the_next_write(site):
    stale = operator._backup_path(site / "users.json")
    stale.write_text(json.dumps({"mallory": {"name": "Long Gone"}}), encoding="utf-8")
    operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert not stale.exists()
    assert set(operator.read_users()) == {"ada", "bob", "cyd"}


def test_a_session_that_names_no_project_deposits_nothing_whatever_the_manifest_says(site):
    """S8: an administrator's session, begun to write the site's list, deposited where a manifest named."""
    operator.bind_dataerai("ada", HOST, ADA_ID, "Ada Lovelace")
    _signed_in("ada")
    operator.start_session("ada", timedelta(hours=1))  # no project
    config = CatalogConfig.from_env()
    named = {"dataerai": {"host": HOST, "project_name": "battery", "project": P1,
                          "collection": C1}}
    for placement in (None, {}, named):
        with pytest.raises(personal.PersonalSignInError, match="names no Dataerai project"):
            personal.person_for(config, placement)
        with pytest.raises(personal.PersonalSignInError, match="names no Dataerai project"):
            personal.backend(config, placement)
    # It still reads the instance, to list the places for the site's list.
    assert personal.person_for(config, need_project=False).project is None
    # And a session whose project has left the list is no better placed.
    operator.start_session("ada", timedelta(hours=1), project="retired")
    with pytest.raises(personal.PersonalSignInError, match="names no Dataerai project"):
        personal.person_for(config, named)


def test_a_manifest_place_that_left_the_list_says_what_an_administrator_adds(site):
    """N10: "adds the project back" did not cover a project listed with another parent collection."""
    _logged_in()
    moved = {"dataerai": {"host": HOST, "project_name": "battery", "project": P1,
                          "collection": C2}}
    with pytest.raises(personal.PersonalSignInError) as refused:
        personal.person_for(CatalogConfig.from_env(), moved)
    said = str(refused.value)
    assert P1 in said and C2 in said
    assert "listed with another parent collection" in said
    assert "adds an entry to the list with that project and that parent collection" in said


# --- a resumed run (S9) -------------------------------------------------------------------------


SAMPLE = "fkf-au-20260819-01"


def _interrupted_run(root: Path):
    """A run that began and was cut short: its directory holds a store and a manifest."""
    from nimbus.metadata.snapshot import acquisition_snapshot
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.runs import run_context
    from nimbus.runs.storage import archived_run

    snapshot = acquisition_snapshot(MockMicroscope(), sample_id=SAMPLE)
    with pytest.raises(RuntimeError, match="dropped out"), \
            archived_run("series", sample_id=SAMPLE, data_root=root) as archive:
        archive.snapshot = snapshot
        with run_context("series", sink=archive.sink, snapshot=snapshot):
            archive.sink.append(0, {"metadata": snapshot})
            raise RuntimeError("the detector dropped out")
    return archive, snapshot


def _resume(archive, snapshot, step: int = 1):
    from nimbus.runs import run_context
    from nimbus.runs.storage import STORE_NAME, archived_run

    with archived_run("series", sample_id=SAMPLE, run_id=archive.run_id,
                      resume_from=archive.directory / STORE_NAME) as again, \
            run_context("series", sink=again.sink, snapshot=snapshot, run_id=archive.run_id):
        again.sink.append(step, {"metadata": snapshot})
    return again


def _manifest(archive) -> dict[str, Any]:
    return json.loads((archive.directory / "run.json").read_text(encoding="utf-8"))


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_a_resumed_run_stays_where_its_manifest_says_whoever_resumes_it(
        site, monkeypatch, tmp_path):
    """S9: a resumed run took the place of whoever resumed it, and was deposited a second time there."""
    from nimbus.runs import storage

    asked: list[dict[str, Any] | None] = []

    def recorded(directory, *, sample_id, run_id, experiment=None, placement=None):
        asked.append(placement)
        return {"identifier": None, "error": "the instance was away"}

    monkeypatch.setattr(storage, "deposit_run", recorded)
    battery = {"host": HOST, "project_name": "battery", "project": P1, "collection": C1}
    _logged_in("ada", "battery")
    archive, snapshot = _interrupted_run(tmp_path / "data")
    assert _manifest(archive)["dataerai"] == battery and _manifest(archive)["acquired_by"] == "ada"

    # Bob resumes it, logged in for another project.
    operator.bind_dataerai("bob", HOST, "22222222-bbbb-4bbb-8bbb-222222222222", "Bob Burnell")
    _signed_in("bob")
    operator.start_session("bob", timedelta(hours=1), project="catalysis")
    _resume(archive, snapshot)
    assert asked[-1] == {"acquired_by": "ada", "dataerai": battery}
    manifest = _manifest(archive)
    assert manifest["dataerai"] == battery and manifest["acquired_by"] == "ada"
    assert manifest["complete"] is True

    # A manifest that names its place only where its deposit says the record was made.
    manifest.pop("dataerai")
    manifest["deposit"] = {"identifier": "rec-1", "error": None, "deposited_by": "ada",
                           "dataerai": battery}
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    _resume(archive, snapshot, 2)
    assert asked[-1]["dataerai"] == battery and _manifest(archive)["dataerai"] == battery


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_a_resumed_run_is_not_deposited_where_nimbus_deposit_would_refuse_it(
        site, monkeypatch, tmp_path):
    """S9: the rule of ``nimbus deposit`` holds for a resumed run's own deposit, and the manifest says why."""
    from nimbus.runs import storage

    asked: list[dict[str, Any] | None] = []
    monkeypatch.setattr(
        storage, "deposit_run",
        lambda directory, **given: asked.append(given.get("placement")) or None)
    battery = {"host": HOST, "project_name": "battery", "project": P1, "collection": C1}
    _logged_in("ada", "battery")
    archive, snapshot = _interrupted_run(tmp_path / "data")
    asked.clear()

    # Resumed with personal sign-in off, on a PC that deposits somewhere else.
    monkeypatch.delenv(SWITCH)
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", P2)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", C2)
    _resume(archive, snapshot)
    manifest = _manifest(archive)
    assert asked == [], "it was sent to the PC-wide place"
    assert manifest["dataerai"] == battery and manifest["acquired_by"] == "ada"
    assert "second record" in manifest["deposit"]["error"]
    assert manifest["deposit"]["identifier"] is None and manifest["complete"] is True

    # Where the PC-wide place is the manifest's, it is deposited as any run is.
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", P1)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", C1)
    _resume(archive, snapshot, 2)
    assert len(asked) == 1 and _manifest(archive)["dataerai"] == battery

    # With it on: a run deposited before, whose manifest does not say where.
    asked.clear()
    for name in ("NIMBUS_CATALOG_PAT", "NIMBUS_CATALOG_DATAERAI_PROJECT",
                 "NIMBUS_CATALOG_DATAERAI_COLLECTION"):
        monkeypatch.delenv(name)
    monkeypatch.setenv(SWITCH, "1")
    manifest = _manifest(archive)
    manifest.pop("dataerai")
    manifest.pop("acquired_by")
    manifest["deposit"] = {"identifier": "rec-1", "error": None}
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    _resume(archive, snapshot, 3)
    manifest = _manifest(archive)
    assert asked == [] and "dataerai" not in manifest
    assert "--project <name>" in manifest["deposit"]["error"]
    # The record made before is still named, so `nimbus deposit` still asks where it lies.
    assert manifest["deposit"]["identifier"] == "rec-1"
    from nimbus.runs.placement import _placement

    assert "--project <name>" in _placement(manifest, say=lambda *said: None)[1]

    # Begun with nobody logged in and never deposited: it goes where whoever
    # resumes it is logged in for, and nobody is said to have acquired it.
    manifest.pop("deposit")
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    _resume(archive, snapshot, 4)
    assert asked == [{"dataerai": battery}]
    assert _manifest(archive)["dataerai"] == battery and "acquired_by" not in _manifest(archive)


def test_a_resumed_run_with_no_manifest_to_read_goes_on(site, tmp_path):
    from nimbus.runs import storage

    _logged_in("ada", "battery")
    now = personal.placement_now()
    assert now["acquired_by"] == "ada"
    assert storage._placement_of_resumed(tmp_path, now) == (None, now)
    (tmp_path / "run.json").write_text("{ not json", encoding="utf-8")
    with pytest.warns(RuntimeWarning, match="manifest of the run being resumed"):
        # Since the fourth review round (N7) not the place of whoever resumes it:
        # what the manifest said is not known, and the deposit is withheld.
        found = storage._placement_of_resumed(tmp_path, now)
    assert found[0] is storage._UNREADABLE and found[1] is None


# --- the patterns kept for hiding (N14) ---------------------------------------------------------


def test_a_token_no_longer_remembered_is_not_kept_in_the_patterns_made_of_it(monkeypatch):
    """N14: a token pushed out of the sixteen, or a PAT since changed, lived on in the cache's keys."""
    first = "drai_first0Qm2xVb9LkR4tYw8ZpC3nHs6JdF1gUe5oAi"
    catalog_config.remember_secret(first)
    assert first not in catalog_config.shown(f"it is {first}", 200)
    assert catalog_config._pattern_of.cache_info().currsize == 1
    for index in range(catalog_config.MAX_REMEMBERED_SECRETS):
        catalog_config.remember_secret(f"drai_later{index:02d}xVb9LkR4tYw8ZpC3nHs6JdF1gUe5")
    assert catalog_config._pattern_of.cache_info().currsize == 0
    catalog_config.shown("anything", 200)
    # Named again, with nothing new known: what is kept stays kept.
    catalog_config.remember_secret(
        f"drai_later{catalog_config.MAX_REMEMBERED_SECRETS - 1:02d}xVb9LkR4tYw8ZpC3nHs6JdF1gUe5")
    assert catalog_config._pattern_of.cache_info().currsize == 1

    catalog_config.forget_secrets()
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", first)
    assert first not in catalog_config.shown(f"it is {first}", 200)
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", "drai_second3Nf8wKc1PzX6vRt2YqL9mGh4SjD7aEu0")
    catalog_config.shown("anything", 200)
    assert catalog_config._pattern_of.cache_info().currsize == 1, "the old token's pattern stayed"


# --- the fourth review round (2026-12-10) -------------------------------------------------------


def test_a_run_that_begins_never_waits_for_a_login_under_way(site, monkeypatch):
    """S1: every run start took the login lock before it looked, and waited for whoever was logging in."""
    import time

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    monkeypatch.setattr(personal, "UNASKED_LOCK_WAIT_S", 5.0)
    _logged_in("ada")
    held = _hold_login_lock()
    try:
        began = time.monotonic()
        # A live session: nothing to sign out, so the lock is never asked for.
        assert personal.placement_now()["acquired_by"] == "ada"
        assert personal.end_expired_session() is None
        # An ended one with a sign-in in its store: a run asks once and goes on.
        _end_booking()
        assert personal.placement_now() is None
        assert time.monotonic() - began < 2.0, "a run waited for a login"
        assert personal.holds_sign_in("ada") is True, "signed out beside a login under way"
    finally:
        os.close(held)
    assert personal.placement_now() is None
    assert personal.holds_sign_in("ada") is False, "with no login under way it is signed out"


def test_the_refusal_of_a_resumed_run_reads_no_session_and_signs_nobody_out(site, monkeypatch):
    """S1: the teardown asked for the refusal alone, and the session work was done and thrown away."""
    from nimbus.runs import storage

    done: list[str] = []
    monkeypatch.setattr(personal, "end_expired_session",
                        lambda *a, **k: done.append("end_expired_session"))
    monkeypatch.setattr(personal, "person_for", lambda *a, **k: done.append("person_for"))
    _logged_in("ada")
    battery = {"host": HOST, "project_name": "battery", "project": P1, "collection": C1}
    archive = storage.RunArchive(sink=None, run_id="r")
    archive._resumed_manifest = {"deposit": {"identifier": "rec-1", "error": None}}
    assert "--project <name>" in storage._refusal_of_resumed(archive)
    archive._resumed_manifest = {"acquired_by": "ada", "dataerai": battery}
    assert storage._refusal_of_resumed(archive) is None
    assert done == []


@pytest.mark.parametrize("began_its_own", [False, True])
def test_an_extension_that_is_interrupted_removes_only_a_sign_in_it_made(
        site, monkeypatch, capsys, began_its_own):
    """S2: an interrupted extension signed the store out under a session that stayed live, and did not say so."""
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _logged_in("ada")

    def cut_short(config, username, entry, method, *, extends=False, fresh=None):
        assert extends is True
        if began_its_own:
            fresh.append(True)
        raise KeyboardInterrupt

    monkeypatch.setattr(login, "_sign_in_personal", cut_short)
    before = operator.SESSION_PATH.read_bytes()
    try:
        code = login.main(["username=ada", "walltime=2h", "project=battery"])
    except KeyboardInterrupt:
        pytest.fail("the interruption left the login as it was raised")
    said = capsys.readouterr().out
    assert code == 1 and operator.SESSION_PATH.read_bytes() == before
    if began_its_own:
        assert personal.holds_sign_in("ada") is False
        assert "The booking was not extended" in said and "holds no Dataerai sign-in now" in said
    else:
        assert personal.holds_sign_in("ada") is True, "the live session's sign-in was removed"
        assert "The booking was not extended" in said and "as they were" in said


def test_an_extension_cancelled_before_its_own_sign_in_leaves_the_sessions(
        site, monkeypatch, capsys):
    """S2: Ctrl-C at the question for the token signed out the sign-in of the session being extended."""
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _logged_in("ada")

    def no_longer_valid(store, host, *a, **k):
        raise personal.PersonalSignInError("the sign-in has expired")

    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(personal, "store_token", no_longer_valid)
    monkeypatch.setattr(login, "_read_pat", interrupted)
    fresh: list[bool] = []
    entry = operator.read_users()["ada"]
    assert login._sign_in_personal(CatalogConfig.from_env(), "ada", entry, "pat",
                                   extends=True, fresh=fresh) is None
    assert fresh == [] and personal.holds_sign_in("ada") is True
    assert "The booking was not extended" in capsys.readouterr().out
    # A login that extends nothing is refused as it was, and its store signed out.
    monkeypatch.setattr(personal, "holds_anything", lambda username: False)
    assert login._sign_in_personal(CatalogConfig.from_env(), "ada", entry, "pat") is None
    assert personal.holds_sign_in("ada") is False
    assert "not logged in: cancelled" in capsys.readouterr().out


def test_an_extension_cancelled_in_its_own_sign_in_says_the_session_holds_none(
        site, monkeypatch, capsys):
    """S1 (round 5): cancelled after it began a sign-in of its own, an extension signed the
    store out under the live session and said only "not logged in: cancelled"."""
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _logged_in("ada")

    def no_longer_valid(store, host, *a, **k):
        raise personal.PersonalSignInError("the sign-in has expired")

    def interrupted(store, host, method, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(personal, "store_token", no_longer_valid)
    monkeypatch.setattr(login, "_read_pat", lambda: TOKEN)
    monkeypatch.setattr(personal, "sign_in", interrupted)
    fresh: list[bool] = []
    entry = operator.read_users()["ada"]
    assert login._sign_in_personal(CatalogConfig.from_env(), "ada", entry, "pat",
                                   extends=True, fresh=fresh) is None
    said = capsys.readouterr().out
    assert fresh == [True] and personal.holds_sign_in("ada") is False
    assert "not logged in: cancelled" in said
    assert "The booking was not extended" in said
    assert "holds no Dataerai sign-in now: log in again to deposit" in said


@pytest.mark.parametrize("status, begins", [(None, False), (503, False), (401, True)])
def test_an_extension_begins_a_sign_in_only_where_the_instance_refused_the_old_one(
        site, monkeypatch, capsys, status, begins):
    """S1 (round 5): an instance that could not be asked was taken for one that had refused
    the live session's sign-in, and a new sign-in begun in its place."""
    from nimbus.catalog.backends.dataerai_http import DataeraiError
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    _logged_in("ada")
    began: list[str] = []

    def answered(config, token):
        raise DataeraiError("the instance did not say whose it is", status=status)

    def begun(store, host, method, **k):
        began.append(method)
        raise personal.PersonalSignInError("the sign-in was not made")

    monkeypatch.setattr(personal, "store_token", lambda store, host, *a, **k: TOKEN)
    monkeypatch.setattr(personal, "account_of", answered)
    monkeypatch.setattr(login, "_read_pat", lambda: TOKEN)
    monkeypatch.setattr(personal, "sign_in", begun)
    fresh: list[bool] = []
    entry = operator.read_users()["ada"]
    assert login._sign_in_personal(CatalogConfig.from_env(), "ada", entry, "pat",
                                   extends=True, fresh=fresh) is None
    said = capsys.readouterr().out
    assert (began == ["pat"]) is begins and bool(fresh) is begins
    assert personal.holds_sign_in("ada") is not begins
    assert "The booking was not extended" in said
    assert ("holds no Dataerai sign-in now" if begins else "as they were") in said


def test_a_question_nobody_answers_leaves_nothing_typed_for_the_shell(monkeypatch, capsys):
    """N6 (round 5): what was typed and not entered when the wait ended stayed in the
    terminal's queue, and went to the shell after the login."""
    import io

    from nimbus.tools import login

    ours, theirs = os.openpty()
    try:
        terminal = io.TextIOWrapper(io.FileIO(theirs, "r", closefd=False))
        monkeypatch.setattr(sys, "stdin", terminal)
        os.write(ours, b"rm -rf half-typed")
        with pytest.raises(TimeoutError):
            login._answer("  Bind them? ", 0.3)
        os.write(ours, b"\n")
        assert os.read(theirs, 100) == b"\n"
    finally:
        os.close(ours)
        os.close(theirs)


def test_a_resumed_run_with_no_catalogue_keeps_what_its_manifest_says_of_the_deposit(
        site, monkeypatch, tmp_path):
    """S2 (round 5): resumed with no catalogue configured, a run's manifest lost its
    ``deposit``, and with it that the run was ever deposited."""
    for name in list(os.environ):
        if name.startswith("NIMBUS_CATALOG"):
            monkeypatch.delenv(name)
    archive, snapshot = _interrupted_run(tmp_path / "data")
    assert "deposit" not in _manifest(archive)
    battery = {"host": HOST, "project_name": "battery", "project": P1, "collection": C1}
    for deposit, place in (({"identifier": "rec-1", "error": None}, None),
                           ({"identifier": "rec-1", "error": "the upload failed",
                             "dataerai": battery}, battery)):
        manifest = {k: v for k, v in _manifest(archive).items() if k != "dataerai"}
        manifest["deposit"] = deposit
        if place is not None:
            manifest["dataerai"] = place
        (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
        _resume(archive, snapshot, 1 if place is None else 2)
        assert _manifest(archive).get("deposit") == deposit
        assert _manifest(archive).get("dataerai") == place


def test_a_manifest_in_a_folder_that_cannot_be_written_is_written_in_place(tmp_path):
    """N3 (round 5): the rename had nothing to fall back on, and the manifest stayed stale."""
    from nimbus.runs import storage

    folder = tmp_path / "run"
    folder.mkdir()
    path = folder / "run.json"
    path.write_text('{"run_id": "before"}', encoding="utf-8")
    os.chmod(folder, 0o500)
    try:
        storage.replace_manifest(path, {"run_id": "after"})
    finally:
        os.chmod(folder, 0o700)
    assert json.loads(path.read_text(encoding="utf-8")) == {"run_id": "after"}
    assert [p.name for p in folder.iterdir()] == ["run.json"]


def test_a_manifest_that_is_a_link_stays_one_and_its_target_is_written(tmp_path):
    """N4 (round 5): the rename put a regular file where the link was, and the target kept the old manifest."""
    from nimbus.runs import storage

    kept = tmp_path / "kept"
    kept.mkdir()
    target = kept / "run.json"
    target.write_text('{"run_id": "before"}', encoding="utf-8")
    link = tmp_path / "run.json"
    link.symlink_to(target)
    storage.replace_manifest(link, {"run_id": "after"})
    assert link.is_symlink()
    assert json.loads(target.read_text(encoding="utf-8")) == {"run_id": "after"}
    assert [p.name for p in kept.iterdir()] == ["run.json"]


def test_told_once_a_login_is_told_nothing_more_until_its_block_is_left(site, monkeypatch):
    """N12: between the block that made SIGTERM an exception and the sign-out that waits it out, it was the default again."""
    import signal
    import time

    from nimbus.tools import login

    three = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    kept = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        before = [signal.getsignal(s) for s in three]
        with personal.ended_when_told():
            with pytest.raises(KeyboardInterrupt):
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            try:
                for sig in three:
                    os.kill(os.getpid(), sig)
                    time.sleep(0.05)
            except KeyboardInterrupt:
                pytest.fail("told a second time, in the middle of what answers the first")
        assert [signal.getsignal(s) for s in three] == before

        # And the login makes its sign-out inside that block.
        during: list[Any] = []

        def cut_short(config, username, entry, method, *, extends=False, fresh=None):
            _signed_in(username)
            raise KeyboardInterrupt

        def watched(username):
            during.extend(signal.getsignal(s) for s in three)
            return personal.sign_out(username)

        monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
        monkeypatch.setattr(login, "_sign_in_personal", cut_short)
        monkeypatch.setattr(personal, "sign_out_whatever_is_told", watched)
        assert login.main(["username=ada", "walltime=1h", "project=battery"]) == 1
        assert len(during) == 3
        assert not [h for h in during if h in (signal.SIG_DFL, signal.default_int_handler)]
        assert personal.holds_sign_in("ada") is False
    finally:
        signal.signal(signal.SIGINT, kept)


def test_a_question_nobody_answers_at_a_terminal_ends(monkeypatch):
    """N10: a question left at a terminal held the login lock without end."""
    import pty

    from nimbus.tools import login

    master, slave = pty.openpty()
    terminal = os.fdopen(slave, "r")
    monkeypatch.setattr(sys, "stdin", terminal)
    try:
        with pytest.raises(TimeoutError, match="no answer within"):
            login._answer("  Bind them? Type yes to bind: ", 0.2)
        os.write(master, b"yes\n")
        assert login._answer("  Bind them? Type yes to bind: ", 30.0) == "yes"
    finally:
        terminal.close()
        os.close(master)


def test_a_binding_nobody_confirms_in_time_signs_the_new_sign_in_out(site, monkeypatch, capsys):
    """N10: the sign-in just made lay in the store, under the lock, for as long as nobody answered."""
    from nimbus.tools import login

    asked: list[float | None] = []

    def nobody(prompt, within=None):
        asked.append(within)
        raise TimeoutError("no answer within 120 s")

    monkeypatch.setattr(login, "_answer", nobody)
    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    monkeypatch.setattr(personal, "sign_in",
                        lambda store, host, method, pat=None: _signed_in("ada"))
    monkeypatch.setattr(personal, "store_token", lambda store, host, *a, **k: TOKEN)
    monkeypatch.setattr(personal, "account_of",
                        lambda config, token: personal.Account(id=ADA_ID, name="Ada Lovelace"))
    entry = operator.read_users()["ada"]
    assert login._sign_in_personal(CatalogConfig.from_env(), "ada", entry, "device") is None
    assert asked == [login.PROMPT_TIMEOUT_S]
    assert personal.holds_sign_in("ada") is False
    assert "not confirmed within 120 s" in capsys.readouterr().out
    assert operator.dataerai_binding(operator.read_users()["ada"], HOST) is None

    # The questions for a new user: bounded with the lock held, and as they were without.
    asked.clear()
    assert login.main(["username=cyd", "walltime=1h", "project=battery"]) == 1
    assert asked == [login.PROMPT_TIMEOUT_S]
    assert "not created: no answer within 120 s" in capsys.readouterr().out
    with personal.login_lock(0.0) as free:
        assert free is True
    asked.clear()
    monkeypatch.delenv(SWITCH)
    assert login.main(["username=cyd", "walltime=1h"]) == 1
    assert asked == [None]


def test_a_logout_signs_out_what_the_job_it_stops_had_not_come_to(site, monkeypatch):
    """N11: logout skipped the stores the running job held the lock for, then stopped the job, and ended with 0."""
    from nimbus.tools import login

    monkeypatch.setattr(personal, "_run_sign_out", lambda store: "ran")
    monkeypatch.setattr(personal, "UNASKED_LOCK_WAIT_S", 0.2)
    _logged_in("ada")
    _signed_in("bob")
    job = [_hold_login_lock()]  # the scheduled job, in the middle of its sign-outs

    def stopped() -> None:  # a job that is stopped holds no lock
        while job:
            os.close(job.pop())

    monkeypatch.setattr(personal, "cancel_scheduled_sign_out", stopped)
    try:
        assert login.logout([]) == 0
    finally:
        stopped()
    assert personal.holds_sign_in("ada") is False
    assert personal.holds_sign_in("bob") is False, "left by the job and by the logout"


def test_the_import_path_of_a_helper_keeps_an_environment_installed_under_nimbus_folder(
        site, monkeypatch):
    """N13: a venv under ~/.nimbus lost its site-packages, and every sign-in said the SDK was missing."""
    own = str(Path(personal.__file__).resolve().parents[3])
    store = personal.store_for("ada", create=True)
    state = personal.stores_root().parent
    packages = state / "venv" / "lib" / "site-packages"
    packages.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", [str(packages), str(store.path),
                                      str(personal.stores_root()), str(state)])
    assert personal._import_path() == [str(packages), own]


def test_a_copy_that_outlived_its_write_is_never_read_for_a_registry_with_a_typo(site):
    """S3: any registry that did not parse was read from the copy, and the next write wrote the old one back."""
    users = site / "users.json"
    copy = operator._backup_path(users)
    copy.write_bytes(users.read_bytes())  # left by a write that never began
    typo = '{"ada": {"name": "Ada Lovelace", "email": "ada@fkf.example"},}'
    users.write_text(typo, encoding="utf-8")  # bob removed by hand, with a comma too many
    with pytest.raises(ValueError):
        operator.read_users()
    with pytest.raises(ValueError):
        operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert users.read_text(encoding="utf-8") == typo, "the older registry was written back"


def test_a_write_in_place_that_cannot_open_the_registry_leaves_no_copy(site, monkeypatch):
    """S3: the copy was made before the registry was opened, and a failed open left it lying."""
    import builtins

    users = site / "users.json"
    os.link(users, site / "another-name-of-it")  # so it is written in place
    whole = users.read_bytes()

    def refuses(path, mode="r", *args, **kwargs):
        if Path(path) == users and mode == "r+b":
            raise PermissionError(13, "Permission denied")
        return builtins.open(path, mode, *args, **kwargs)

    monkeypatch.setattr(operator, "open", refuses, raising=False)
    with pytest.raises(PermissionError):
        operator.write_user("cyd", {"name": "Cyd", "email": "cyd@fkf.example"})
    assert not operator._backup_path(users).exists()
    assert users.read_bytes() == whole


class _Backend:
    """A Dataerai backend as ``deposit_run`` uses one: it makes the record, and then something fails."""

    def __init__(self, fails: str):
        self.fails = fails
        self.written: str | None = None

    def upsert(self, record):
        if self.fails == "nothing made":
            raise RuntimeError("the instance was away")
        self.written = record.identifier
        if self.fails == "a link":
            raise RuntimeError("a link could not be made")
        if self.fails == "interrupted":
            raise KeyboardInterrupt
        return record.identifier

    def attach(self, identifier, path, **how):
        raise RuntimeError("the storage was away")


def _shared_credential(monkeypatch) -> None:
    """Personal sign-in off: this PC's one credential, into this PC's one place."""
    monkeypatch.delenv(SWITCH)
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_PROJECT", P2)
    monkeypatch.setenv("NIMBUS_CATALOG_DATAERAI_COLLECTION", C2)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("fails", ["the upload", "a link"])
def test_a_shared_credential_deposit_that_fails_after_the_record_was_made_says_so(
        site, monkeypatch, tmp_path, capsys, fails):
    """S4, N6: it left no trace, and after the switch was turned on a second asset was made in another project."""
    import nimbus.catalog
    from nimbus.runs import storage
    from nimbus.tools import deposit

    archive, snapshot = _interrupted_run(tmp_path / "data")  # nobody logged in: nothing deposited
    assert "dataerai" not in _manifest(archive)
    _shared_credential(monkeypatch)
    monkeypatch.setattr(nimbus.catalog, "backend_for", lambda config: _Backend(fails))
    outcome = storage.deposit_run(archive.directory, sample_id=SAMPLE, run_id=archive.run_id)
    assert outcome["identifier"] and outcome["error"] and "dataerai" not in outcome
    # Where no record was made, and for a backend the caller hands in, it is as it was.
    monkeypatch.setattr(nimbus.catalog, "backend_for", lambda config: _Backend("nothing made"))
    assert storage.deposit_run(archive.directory, sample_id=SAMPLE,
                               run_id=archive.run_id)["identifier"] is None
    assert storage.deposit_run(archive.directory, sample_id=SAMPLE, run_id=archive.run_id,
                               backend=_Backend(fails))["identifier"] is None

    # The run's own teardown records it ...
    monkeypatch.setattr(nimbus.catalog, "backend_for", lambda config: _Backend(fails))
    _resume(archive, snapshot)
    made = _manifest(archive)["deposit"]
    assert made["identifier"] == outcome["identifier"] and made["error"]
    # ... and so does `nimbus deposit`, for a manifest that did not say it yet.
    manifest = _manifest(archive)
    manifest.pop("deposit")
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert deposit.main([str(archive.directory)]) == 1
    assert _manifest(archive)["deposit"]["identifier"] == outcome["identifier"]
    assert "the manifest now records it" in capsys.readouterr().out

    # The site turns personal sign-in on, and someone in another project deposits it.
    for name in ("NIMBUS_CATALOG_PAT", "NIMBUS_CATALOG_DATAERAI_PROJECT",
                 "NIMBUS_CATALOG_DATAERAI_COLLECTION"):
        monkeypatch.delenv(name)
    monkeypatch.setenv(SWITCH, "1")
    _logged_in("ada", "battery")
    sent: list[Any] = []
    monkeypatch.setattr(deposit, "deposit_run", lambda *a, **k: sent.append(k) or None)
    assert deposit.main([str(archive.directory)]) == 1
    assert sent == [] and "--project <name>" in capsys.readouterr().out


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_a_resumed_run_whose_deposit_fails_still_says_it_was_deposited(
        site, monkeypatch, tmp_path):
    """S4: a deposited run resumed with the switch off had its record's identifier written over with none."""
    from nimbus.runs import storage

    archive, snapshot = _interrupted_run(tmp_path / "data")
    _shared_credential(monkeypatch)
    manifest = _manifest(archive)
    manifest["deposit"] = {"identifier": "rec-1", "error": None}
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(storage, "deposit_run", lambda directory, **given: {
        "identifier": None, "error": "DataeraiError: the instance was away"})
    _resume(archive, snapshot)
    assert _manifest(archive)["deposit"] == {
        "identifier": "rec-1", "error": "DataeraiError: the instance was away"}

    # Told to end in the middle of it: recorded all the same, and the run's teardown goes on.
    def interrupted(directory, **given):
        raise KeyboardInterrupt

    monkeypatch.setattr(storage, "deposit_run", interrupted)
    _resume(archive, snapshot, 2)
    held = _manifest(archive)
    assert held["deposit"]["identifier"] == "rec-1" and "KeyboardInterrupt" in held["deposit"]["error"]
    assert held["complete"] is True


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_an_upload_that_is_interrupted_is_not_swallowed_and_its_record_is_recorded(
        site, monkeypatch, tmp_path):
    """N6: Ctrl-C during a deposit passed every handler, and the record it had made was written down nowhere."""
    import nimbus.catalog
    from nimbus.runs import storage
    from nimbus.tools import deposit

    archive, snapshot = _interrupted_run(tmp_path / "data")
    _shared_credential(monkeypatch)
    monkeypatch.setattr(nimbus.catalog, "backend_for", lambda config: _Backend("interrupted"))
    with pytest.raises(KeyboardInterrupt) as told:
        storage.deposit_run(archive.directory, sample_id=SAMPLE, run_id=archive.run_id)
    made = told.value.nimbus_deposit
    assert made["identifier"] and "KeyboardInterrupt" in made["error"]
    # A run's teardown records it, and goes on to its manifest.
    _resume(archive, snapshot)
    assert _manifest(archive)["deposit"]["identifier"] == made["identifier"]
    # `nimbus deposit` records it, and is still interrupted.
    manifest = _manifest(archive)
    manifest.pop("deposit")
    (archive.directory / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        deposit.main([str(archive.directory)])
    assert _manifest(archive)["deposit"]["identifier"] == made["identifier"]


def test_the_rules_of_placement_are_held_where_neither_side_binds_the_others_names(tmp_path):
    """S5: ``runs`` imported ``tools.deposit`` as a run was resumed, which bound whatever ``deposit_run`` was then."""
    import subprocess

    (tmp_path / "run.json").write_text(json.dumps(
        {"deposit": {"identifier": "rec-1", "error": None}}), encoding="utf-8")
    asked = (
        "import sys\n"
        "from pathlib import Path\n"
        "from nimbus.runs import storage\n"
        "archive = storage.RunArchive(sink=None, run_id='r')\n"
        "archive._resumed_manifest, archive.placement = "
        "storage._placement_of_resumed(Path(sys.argv[1]), None)\n"
        "assert archive._resumed_manifest['deposit']['identifier'] == 'rec-1'\n"
        "storage._refusal_of_resumed(archive)\n"
        "print(sorted(m for m in sys.modules if m.startswith('nimbus.tools')))\n")
    done = subprocess.run([sys.executable, "-c", asked, str(tmp_path)], capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
    from nimbus.runs import placement
    from nimbus.tools import deposit

    assert deposit._placement is placement._placement
    assert not hasattr(placement, "deposit_run")


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_a_run_resumed_over_a_manifest_that_cannot_be_read_is_not_deposited_by_it(
        site, monkeypatch, tmp_path):
    """N7: it went on as a run with no manifest, and was deposited where whoever resumed it was logged in for."""
    from nimbus.runs import storage

    asked: list[Any] = []
    monkeypatch.setattr(storage, "deposit_run",
                        lambda directory, **given: asked.append(given) or None)
    _logged_in("ada", "battery")
    archive, snapshot = _interrupted_run(tmp_path / "data")
    asked.clear()
    (archive.directory / "run.json").write_text('{"dataerai": {"host": "htt', encoding="utf-8")
    _resume(archive, snapshot)
    manifest = _manifest(archive)
    assert asked == [], "deposited where whoever resumed it was logged in for"
    assert "could not be read" in manifest["deposit"]["error"]
    assert "dataerai" not in manifest and "acquired_by" not in manifest
    assert manifest["complete"] is True

    # Kadi has one place, and finds the record by the run: nothing is withheld there.
    (archive.directory / "run.json").write_text("[1, 2]", encoding="utf-8")
    monkeypatch.delenv(SWITCH)
    monkeypatch.delenv("NIMBUS_CATALOG_BACKEND")
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    _resume(archive, snapshot, 2)
    assert len(asked) == 1


def test_a_manifest_is_replaced_whole_or_not_at_all(tmp_path, monkeypatch):
    """N7: one ``write_text``, which empties the file first; a crash in the middle left half a manifest."""
    from nimbus.runs import storage

    path = tmp_path / "run.json"
    path.write_text('{"run_id": "before"}', encoding="utf-8")
    os.chmod(path, 0o640)

    def fails(*a, **k):
        raise OSError("the disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(storage.os, "fsync", fails)
        with pytest.raises(OSError, match="full"):
            storage.replace_manifest(path, {"run_id": "after"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"run_id": "before"}
    assert [p.name for p in tmp_path.iterdir()] == ["run.json"]
    storage.replace_manifest(path, {"run_id": "after"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"run_id": "after"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["run.json"]


def test_saying_that_bookkeeping_failed_cannot_stop_a_run_either(site, monkeypatch, tmp_path):
    """N8: with warnings made errors, the warning itself was raised into the run that was beginning."""
    import warnings

    from nimbus.runs import storage

    def fails():
        raise RuntimeError("the registry is unreadable")

    monkeypatch.setattr(personal, "placement_now", fails)
    (tmp_path / "run.json").write_text("{ not json", encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert storage._placement_now() is None
        assert storage._placement_of_resumed(tmp_path, None) == (storage._UNREADABLE, None)
