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
    assert [argv[0] for argv in ran] == ["/usr/bin/systemctl", "/usr/bin/systemd-run"]
    assert "--on-active=3605s" in ran[1] and ran[1][-4:] == [
        "-m", "nimbus.tools", "logout", "--expired"]
    assert not [a for a in ran[1] if TOKEN in a or a.startswith("--setenv=NIMBUS")]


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
