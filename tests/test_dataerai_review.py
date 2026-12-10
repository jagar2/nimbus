"""What three reviews of the Dataerai backend found on 2026-12-10, each held by a test.

Each section names the finding it holds. The first is the one that matters
most: a token from Dataerai's stored sign-in is in no environment variable,
and every place that showed the instance's or a person's text without naming
the token printed it. The tests feed the token back through every channel an
instance has (a header, a status line, a body, a path, a storage's error, a
file's name), whole, in another case, and cut in two by white space, and look
in what nimbus then says for any run of ``SECRET_RUN_CHARS`` of it.
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import threading
import time
import warnings
from contextlib import contextmanager
from pathlib import Path

import pytest

from nimbus.catalog import DataeraiCatalog
from nimbus.catalog import config as catalog_config
from nimbus.catalog.backends import dataerai as dataerai_backend
from nimbus.catalog.backends import dataerai_daemon, dataerai_http, dataerai_signin
from nimbus.catalog.backends.dataerai import DataeraiInstance, ListingCut
from nimbus.catalog.backends.dataerai_http import (
    DataeraiError,
    DataeraiHttp,
    StorageAddressRefused,
    StorageFailed,
    Unanswered,
    storage_address,
)
from nimbus.catalog.backends.dataerai_signin import (
    SignInError,
    bearer_token,
    sign_in_command,
)

from .fake_dataerai import (
    CHANGED_DETAIL,
    COLLECTION,
    PROJECT,
    TOKEN,
    FakeDataerai,
    FakeStorage,
    KeepingDataerai,
    Scripted,
)
from .test_dataerai import (
    HELD,
    IDENT,
    OURS,
    PAT,
    STORED,
    _check,
    _config,
    _contact,
    _env,
    _family,
    _kept_backend,
    _OneAnswer,
    _preview,
    _record,
    _Sdk,
)

SRC = Path(__file__).resolve().parent.parent / "src" / "nimbus"


# --- helpers ---------------------------------------------------------------------------


def _leaks(text: str, token: str = STORED) -> list[str]:
    """The runs of ``SECRET_RUN_CHARS`` of ``token`` that ``text`` holds, in any case, across white space."""
    n = catalog_config.SECRET_RUN_CHARS
    low = text.lower()
    packed = "".join(low.split())
    runs = {token.lower()[i:i + n] for i in range(len(token) - n + 1)}
    return sorted(run for run in runs if run in low or run in packed)


def _given_back(token: str = STORED) -> dict[str, str]:
    """The forms an instance may give a token back in: whole, in capitals, a part, and cut in two."""
    half = len(token) // 2
    return {
        "whole": token,
        "capitals": token.upper(),
        "a part": token[3:-3],
        "cut by a space": f"{token[:half]} {token[half:]}",
        "cut by a tab": f"{token[:half]}\t{token[half:]}",
        "cut by spaces twice": f"{token[:9]}  {token[9:20]} {token[20:]}",
    }


@pytest.fixture
def fake():
    with FakeDataerai() as server:
        yield server.standard()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv(PAT, TOKEN)
    return TOKEN


@pytest.fixture
def stored(monkeypatch):
    """``NIMBUS_CATALOG_PAT`` unset, and a stand-in SDK whose stored sign-in is for the server named."""
    monkeypatch.delenv(PAT, raising=False)

    def install(server: str, **kwargs):
        stand_in = _Sdk(server, **kwargs)
        monkeypatch.setattr(dataerai_signin, "_sdk_rest", lambda: stand_in)
        return stand_in

    return install


def _signed_in(stored, fake) -> DataeraiHttp:
    """A transport over ``fake`` whose token is the stored sign-in's, asked for once already."""
    fake.accept_token(STORED)
    stored(fake.url)
    http = DataeraiHttp(_config(fake.url), sleep=lambda seconds: None)
    assert http.get("/api/me/").status == 200
    return http


class _Meddling(KeepingDataerai):
    """``KeepingDataerai``, whose answer a test may replace **after it was acted on**.

    ``after(req, answer)`` returns the answer to send in its place, or
    ``None``: how an answer that was lost on its way back is stood for, the
    instance having done what was asked.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.after = None

    def _answer(self, req):
        answer = super()._answer(req)
        changed = self.after(req, answer) if self.after is not None else None
        return answer if changed is None else changed


@pytest.fixture
def keeping():
    storage = FakeStorage().start()
    with _Meddling(storage=storage) as server:
        server.clock = float(int(time.time()))
        yield server
    storage.stop()


@contextmanager
def _unwarned():
    """The warnings of the measured instance (it lacks the nine record types) are not this module's matter."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        yield


def _backend(keeping):
    backend, asset = _kept_backend(keeping)
    backend._http._sleep = lambda seconds: None
    return backend, asset


def _sent(server, since: int = 0):
    return [(s.method, s.path) for s in server.seen[since:]]


class _Mute:
    """A loopback server that takes every connection, reads what is sent, and never answers."""

    def __init__(self):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._stop = threading.Event()
        self._held: list[socket.socket] = []
        self.connections = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._listener.getsockname()[1]}"

    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            self._held.append(conn)

    def __enter__(self):
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._listener.close()
        for conn in self._held:
            conn.close()


# === A1: no run of a stored sign-in's token is shown, by any channel =========================


def test_the_helper_of_these_tests_finds_a_token_however_it_is_given_back():
    """A test that can find nothing proves nothing: every form is one ``_leaks`` sees."""
    for name, form in _given_back().items():
        assert _leaks(f"the instance said {form}."), name
    assert not _leaks("the instance said <the token>.")


@pytest.mark.parametrize("form", list(_given_back()))
def test_shown_hides_a_remembered_token_in_every_form_without_being_told_it(form):
    """The structural fix: ``shown`` called with no token still knows a stored sign-in's."""
    text = f"announced {_given_back()[form]} bytes"
    assert _leaks(catalog_config.shown(text)), "nothing is known yet, so nothing is hidden"
    catalog_config.remember_secret(STORED)
    said = catalog_config.shown(text)
    assert not _leaks(said) and "<the token>" in said, said
    assert not _leaks(catalog_config.hidden(text))
    assert catalog_config.holds_secret(text)


def test_a_token_cut_in_pieces_by_white_space_is_hidden_whole_and_nothing_else_is(monkeypatch):
    monkeypatch.setenv(PAT, STORED)
    said = catalog_config.shown(f"before {STORED[:10]} \r\n\t {STORED[10:21]} {STORED[21:]} after")
    assert said == "before <the token> after"
    # Words that are no part of the token stay, white space and all.
    plain = "stored sign in token of the instance"
    assert catalog_config.shown(plain) == plain
    assert not catalog_config.holds_secret("/api/assets/ sign in")


def test_remembered_tokens_are_bounded_and_forgotten_on_request():
    tokens = [f"remembered-token-number-{n:04d}-x" for n in range(catalog_config.MAX_REMEMBERED_SECRETS + 5)]
    for one in tokens:
        catalog_config.remember_secret(one)
    catalog_config.remember_secret("")
    catalog_config.remember_secret(None)
    assert len(catalog_config._remembered) == catalog_config.MAX_REMEMBERED_SECRETS
    assert catalog_config.shown(tokens[-1]) == "<the token>"
    catalog_config.forget_secrets()
    assert catalog_config.shown(tokens[-1]) == tokens[-1]


def test_a_request_names_its_token_before_anything_can_be_shown_of_it(fake, stored):
    """Whatever hands a request its token names it, an injected source included."""
    fake.accept_token(STORED)
    http = DataeraiHttp(_config(fake.url), token_for=lambda host: STORED)
    assert catalog_config.shown(STORED) == STORED
    http.get("/api/me/")
    assert catalog_config.shown(STORED) == "<the token>"
    catalog_config.forget_secrets()
    stored(fake.url)
    assert bearer_token(fake.url) == STORED
    assert catalog_config.shown(STORED) == "<the token>"


@pytest.mark.parametrize("form", list(_given_back()))
def test_a_length_announced_as_the_token_is_not_shown(stored, form):
    """The review's first leak: ``Content-Length: <token>`` was shown but for five characters."""
    given = _given_back()[form]
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + given.encode("ascii") + b"\r\nConnection: close\r\n\r\n{}")
    with _OneAnswer(head) as server:
        stored(server.url)
        with pytest.raises(DataeraiError, match="announced an answer of") as raised:
            DataeraiHttp(_config(server.url)).get("/api/me/")
    assert not _leaks(str(raised.value)), str(raised.value)
    assert raised.value.__context__ is None


def test_a_length_longer_than_any_limit_that_is_the_token_is_not_shown(stored):
    digits = "9" * 30
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                    + digits.encode() + b"\r\nConnection: close\r\n\r\n{}") as server:
        stored(server.url, tokens=(digits,))
        with pytest.raises(DataeraiError, match="over the") as raised:
            DataeraiHttp(_config(server.url)).get("/api/me/")
    assert not _leaks(str(raised.value), digits), str(raised.value)


def test_a_header_folded_across_two_lines_does_not_carry_the_token_past(stored):
    """A folded header is one value with a line break in it: the token in two pieces."""
    half = len(STORED) // 2
    for name in ("Content-Length", "Content-Type"):
        head = (f"HTTP/1.1 200 OK\r\n{name}: {STORED[:half]}\r\n {STORED[half:]}\r\n"
                "Connection: close\r\n\r\n{}").encode("ascii")
        with _OneAnswer(head) as server:
            stored(server.url)
            with pytest.raises(DataeraiError) as raised:
                DataeraiHttp(_config(server.url)).get("/api/me/")
        assert not _leaks(str(raised.value)), (name, str(raised.value))


@pytest.mark.parametrize("form", list(_given_back()))
def test_no_header_status_line_or_body_gives_the_token_back_into_a_message(stored, form):
    given = _given_back()[form]
    as_json = json.dumps(given)
    answers = {
        "a media type": (f"HTTP/1.1 200 OK\r\nContent-Type: text/{given}\r\n"
                         "Content-Length: 2\r\nConnection: close\r\n\r\n{}"),
        "a status line": f"HTTP/1.1 abc Bearer {given}\r\n\r\n",
        "a reason": (f"HTTP/1.1 400 {given}\r\nContent-Type: application/json\r\n"
                     "Connection: close\r\n\r\n" + json.dumps({"detail": given})),
        "a refusal's detail": ("HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
                               f"Connection: close\r\n\r\n{{\"detail\": {as_json}}}"),
        "a refusal's field": ("HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n"
                              f"Connection: close\r\n\r\n{{{as_json}: [{as_json}]}}"),
        "a busy answer": ("HTTP/1.1 503 Busy\r\nContent-Type: application/json\r\n"
                          f"Retry-After: 0\r\nConnection: close\r\n\r\n{{\"error\": {as_json}}}"),
        "an answer cut short": ("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                f"X-Echo: {given}\r\nContent-Length: 900\r\n\r\n{as_json}"),
    }
    for channel, text in answers.items():
        with _OneAnswer(text.encode("utf-8")) as server:
            stored(server.url)
            http = DataeraiHttp(_config(server.url), sleep=lambda seconds: None)
            with pytest.raises(DataeraiError) as raised:
                http.get("/api/me/")
        said = str(raised.value) + str(raised.value.detail or "")
        assert not _leaks(said), (channel, said)
        assert raised.value.__context__ is None and raised.value.__cause__ is None, channel


def test_a_path_or_a_cursor_that_is_the_token_is_neither_sent_nor_shown(stored, fake):
    http = _signed_in(stored, fake)
    seen = len(fake.seen)
    with pytest.raises(ValueError, match="not an API path nimbus sends") as refused:
        http.get(f"/api/assets/../{STORED}/")
    assert not _leaks(str(refused.value)), str(refused.value)
    for form in (STORED, STORED.upper(), STORED[2:-2]):
        with pytest.raises(DataeraiError, match="handed back the token") as raised:
            http.get(f"/api/assets/{form}/")
        assert not _leaks(str(raised.value)), str(raised.value)
    fake.script("GET", "/api/projects/", Scripted(
        200, [{"id": PROJECT, "name": "Microscopy"}],
        {"X-Has-More": "true", "X-Next-Cursor": STORED.upper()}))
    with pytest.raises(ListingCut) as cut:
        DataeraiInstance(_config(fake.url), http).projects()
    assert not _leaks(str(cut.value)), str(cut.value)
    assert not [s for s in fake.seen[seen:] if _leaks(s.target)], "the token went into a URL"


def test_what_a_storage_says_of_a_failed_upload_does_not_carry_the_token(
        stored, fake, tmp_path, monkeypatch):
    """A ``PUT`` runs outside any operation, where no token is held: its errors are searched all the same."""
    transport = _signed_in(stored, fake)
    path = tmp_path / "acquisition.nxs"
    path.write_bytes(b"x" * 64)
    address = storage_address("http://127.0.0.1:9/b/acquisition.nxs?s=1",
                              instance_is_loopback=True)
    unverified = ssl.SSLCertVerificationError(1, "certificate verify failed")
    for form in _given_back().values():
        unverified.verify_message = f"Hostname mismatch, certificate is not valid for '{form}'."
        for failure in (OSError(f"cannot reach {form}"), ssl.SSLError(f"tls alert {form}"),
                        unverified, http.client.HTTPException(f"bad line {form}")):
            def fails(*args, _failure=failure, **kwargs):
                raise _failure

            monkeypatch.setattr(DataeraiHttp, "_put_once", fails)
            with pytest.raises(StorageFailed) as raised:
                transport.put_payload(address, str(path), 64, "00" * 32)
            assert not _leaks(str(raised.value)), (type(failure).__name__, str(raised.value))


def test_a_storage_whose_name_is_made_of_the_token_is_never_named(stored, fake):
    """An address is refused for the token whole; a server named for a part of it is taken, and not shown."""
    http = _signed_in(stored, fake)
    with pytest.raises(StorageAddressRefused, match="token"):
        http.storage_address(f"https://store.example.org/b/{STORED.upper()}/acq.nxs")
    address = http.storage_address(f"https://{STORED[:24]}.example.org/b/acq.nxs")
    assert address.hostname == f"{STORED[:24]}.example.org"
    assert not _leaks(address.shown), address.shown
    assert "<the token>" in address.shown


def test_a_file_name_or_a_source_that_is_the_token_is_not_shown_outside_an_operation(
        stored, fake, tmp_path):
    """``_resendable`` runs between operations: the reviews found it showing through the bare helper."""
    http = _signed_in(stored, fake)
    backend = DataeraiCatalog(_config(fake.url), http=http)
    sha = "ab" * 32
    name = f"{STORED}.nxs"
    listed = {"id": "c", "status": "available",
              "files": [{"filename": name, "size": 3, "checksum": f"sha256:{sha}"}]}
    gone = tmp_path / STORED.upper() / name
    entry = {"filename": name, "size_bytes": 3, "sha256": sha, "source": str(gone)}
    changed = tmp_path / name
    changed.write_bytes(b"other bytes")
    for entries in ([], [entry], [dict(entry, source=str(changed))],
                    [dict(entry, size_bytes=4)]):
        others, why = backend._resendable(IDENT, listed, entries, "new.bin")
        assert others == [] and why is not None
        assert not _leaks(why), why


_PRINTABLE_NAMES = frozenset({"printable", "_printable"})


def _uses_of_printable(source: str) -> list[str]:
    """Every way ``source`` reaches ``config``'s printable, read from its syntax tree.

    An import of the name (under an alias too), an attribute of that name on
    anything (``config.printable``, ``c._printable``, a module imported under
    another name), the bare name, and the name as text handed to ``getattr``.
    A search of the text for ``printable(`` saw none of the first three.
    """
    import ast

    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            found += [f"line {node.lineno}: from {node.module} import {alias.name}"
                      for alias in node.names if alias.name in _PRINTABLE_NAMES]
        elif isinstance(node, ast.Attribute) and node.attr in _PRINTABLE_NAMES:
            found.append(f"line {node.lineno}: .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in _PRINTABLE_NAMES:
            found.append(f"line {node.lineno}: {node.id}")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "getattr" and len(node.args) >= 2
              and isinstance(node.args[1], ast.Constant)
              and node.args[1].value in _PRINTABLE_NAMES):
            found.append(f"line {node.lineno}: getattr(..., {node.args[1].value!r})")
    return found


@pytest.mark.parametrize("source", [
    "from ..config import printable\nprintable(x)",
    "from ..config import _printable as safe\nsafe(x)",
    "from .. import config\nconfig.printable(x)",
    "from .. import config\nconfig._printable(x)",
    "import nimbus.catalog.config as c\ny = c._printable",
    "from nimbus.catalog import config as c\ngetattr(c, '_printable')(x)",
])
def test_the_scan_for_printable_sees_every_way_of_reaching_it(source):
    """S26: the scan that was a search for ``printable(`` missed all of these but the first."""
    assert _uses_of_printable(source), source


def test_no_module_shows_text_through_printable_alone():
    """``_printable`` looks for no secret: only ``config`` itself may name it, and it is private there."""
    from nimbus.catalog import config

    assert callable(config._printable) and not hasattr(config, "printable")
    for path in sorted(SRC.rglob("*.py")):
        if path == SRC / "catalog" / "config.py":
            continue
        uses = _uses_of_printable(path.read_text(encoding="utf-8"))
        assert not uses, (path, uses)


# === A2: a person is told to sign in to the configured server ================================


@pytest.mark.parametrize("host, command", [
    ("https://dataerai.example.org", "dataerai auth login --server https://dataerai.example.org"),
    ("https://dataerai.example.org:443/", "dataerai auth login --server https://dataerai.example.org"),
    ("https://dataerai.example.org:8443", "dataerai auth login --server https://dataerai.example.org:8443"),
    ("http://127.0.0.1:18473", "dataerai auth login --server http://127.0.0.1:18473"),
    ("https://[2001:db8::1]:8443", "dataerai auth login --server 'https://[2001:db8::1]:8443'"),
])
def test_the_sign_in_command_names_the_configured_server(host, command):
    assert sign_in_command(host) == command


@pytest.mark.parametrize("host", ["", "dataerai.example.org", "https://user:hunter2@x.example.org",
                                  "http://dataerai.example.org", None])
def test_a_host_that_is_no_dataerai_host_is_named_by_its_variable_and_not_repeated(host):
    command = sign_in_command(host)
    assert command == "dataerai auth login --server <the address in NIMBUS_CATALOG_HOST>"


def test_the_bare_command_which_signs_in_to_another_server_is_given_in_no_message():
    """``dataerai auth login`` alone signs in to Dataerai's development server (measured, D.2c)."""
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "dataerai_signin.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert "SIGN_IN_COMMAND" not in text, path
        for line in text.splitlines():
            if "dataerai auth login" in line and "``dataerai auth login``" not in line:
                assert "--server" in line or "--pat-stdin" in line, (path, line)


def test_every_refusal_of_a_stored_sign_in_says_which_server_to_sign_in_to(stored, monkeypatch):
    host = "http://127.0.0.1:18473"
    want = f"`dataerai auth login --server {host}`"

    def said() -> str:
        with pytest.raises(SignInError) as raised:
            bearer_token(host)
        return str(raised.value)

    stored("https://dev.dataerai.com")  # where the bare command signs in
    text = said()
    assert "another server" in text and "https://dev.dataerai.com," in text and want in text
    stored(host, fail=RuntimeError("no credentials"))
    assert want in said()
    stored(host, tokens=("",))
    assert want in said()

    def no_extra():
        raise ImportError("no dataerai here")

    monkeypatch.setattr(dataerai_signin, "_sdk_rest", no_extra)
    assert want in said()
    monkeypatch.setenv("DATAERAI_TOKEN", "x")
    assert want in said()


def test_a_refused_stored_sign_in_is_told_the_server_by_the_check_and_the_backend(
        fake, stored, monkeypatch, capsys):
    stored(fake.url)  # a token the double does not accept
    _env(monkeypatch, fake.url, **{PAT: None})
    code, out = _check(capsys)
    assert code == 1
    assert f"`dataerai auth login --server {fake.url}`" in out
    assert f"(dataerai auth login --server {fake.url})" in out, "the source of the token"
    with pytest.raises(DataeraiError, match="refused or has expired") as raised:
        DataeraiCatalog(_config(fake.url)).get(IDENT)
    assert f"`dataerai auth login --server {fake.url}`" in str(raised.value)


class _Status:
    def __init__(self, server_url, user_id="0c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"):
        self.server_url, self.user_id = server_url, user_id


class _Client:
    def __init__(self, status):
        self._status = status

    def auth_status(self):
        if isinstance(self._status, BaseException):
            raise self._status
        return self._status


def test_the_daemons_refusals_say_which_server_to_sign_it_in_to():
    host = "https://dataerai.example.org"
    want = f"`dataerai auth login --server {host}`"

    class Reauth(Exception):
        code = "ERR_AUTH_REAUTH_REQUIRED"

    for status in (Reauth(), RuntimeError("x"), _Status("https://dev.dataerai.com"),
                   _Status(host, user_id="11111111-1111-4111-8111-111111111111")):
        why = dataerai_daemon.Daemon(None, _Client(status)).signed_in_as(
            host, lambda: "0c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f")
        assert why is not None and want in why, why


# === B1: a tag nimbus dropped is never left looking like a person's ============================


def _tags(keeping, asset):
    return keeping.assets[asset]["tags"]


def _with_a_persons_tag(keeping):
    """A record deposited with ``alpha`` and ``beta``, and ``reviewed`` added by a person."""
    backend, asset = _backend(keeping)
    with _unwarned():
        backend.upsert(_record(sample_id=None, tags=["alpha", "beta"]))
    keeping.assets[asset]["tags"].append("reviewed")
    assert _tags(keeping, asset) == ["alpha", "beta", "reviewed"]
    return backend, asset


def test_a_dropped_tag_goes_though_the_patch_failed_at_the_deposit_that_dropped_it(keeping):
    """The review's reproduction: [alpha, beta], then [alpha] with the PATCH failing, then a clean deposit."""
    backend, asset = _with_a_persons_tag(keeping)
    path = f"/api/assets/{asset}/"
    again = _record(sample_id=None, tags=["alpha"])
    keeping.script("PATCH", path, Scripted(500, {"detail": "boom"}))
    with _unwarned(), pytest.raises(DataeraiError, match="500"):
        backend.upsert(again)
    # Nothing was written: the metadata still says which tags are nimbus's.
    assert keeping.assets[asset]["metadata"]["nimbus_record"]["tags"] == ["alpha", "beta"]
    del keeping._scripts[("PATCH", path)]
    with _unwarned():
        backend.upsert(again)
    assert _tags(keeping, asset) == ["alpha", "reviewed"]
    assert keeping.assets[asset]["metadata"]["nimbus_record"]["tags"] == ["alpha"]


def test_a_dropped_tag_goes_before_the_metadata_forgets_it_was_nimbuss(keeping):
    backend, asset = _with_a_persons_tag(keeping)
    merge = f"/api/assets/{asset}/merge-metadata/"
    again = _record(sample_id=None, tags=["alpha", "gamma"])
    keeping.script("POST", merge, Scripted(500, {"detail": "boom"}))
    seen = len(keeping.seen)
    with _unwarned(), pytest.raises(DataeraiError, match="taken off the asset") as raised:
        backend.upsert(again)
    assert "'beta'" in str(raised.value) and raised.value.__context__ is None
    assert _sent(keeping, seen)[:4] == [
        ("GET", "/api/assets/"), ("PATCH", f"/api/assets/{asset}/"),
        ("GET", f"/api/assets/{asset}/"), ("POST", merge)]
    # The tag that goes went; the one that comes is not on the asset before
    # the metadata names it; the person's stayed.
    assert _tags(keeping, asset) == ["alpha", "reviewed"]
    del keeping._scripts[("POST", merge)]
    with _unwarned():
        backend.upsert(again)
    assert _tags(keeping, asset) == ["alpha", "reviewed", "gamma"]
    assert keeping.assets[asset]["metadata"]["nimbus_record"]["tags"] == ["alpha", "gamma"]
    # And the one after drops gamma, which only the metadata says is nimbus's.
    with _unwarned():
        backend.upsert(_record(sample_id=None, tags=["alpha"]))
    assert _tags(keeping, asset) == ["alpha", "reviewed"]


def test_a_failure_after_the_tags_went_says_they_went_wherever_it_happens(keeping):
    """N31: the tags PATCH succeeded, the read after it failed, and the failure said nothing was written."""
    backend, asset = _with_a_persons_tag(keeping)
    path = f"/api/assets/{asset}/"
    keeping.script("GET", path, Scripted(500, {"detail": "boom"}))
    with _unwarned(), pytest.raises(DataeraiError, match="taken off the asset") as raised:
        backend.upsert(_record(sample_id=None, tags=["alpha"]))
    assert "'beta'" in str(raised.value) and raised.value.status == 500
    assert raised.value.__context__ is None
    assert _tags(keeping, asset) == ["alpha", "reviewed"], "and they were"


def test_a_dropped_tag_goes_though_the_metadata_write_was_made_and_then_answered_409(keeping):
    """The second trigger: a write whose answer was lost, sent again, answered 409, and read again."""
    backend, asset = _with_a_persons_tag(keeping)
    lost: list[str] = []

    def after(req, answer):
        if req.path.endswith("/merge-metadata/") and answer.status == 200 and not lost:
            lost.append(req.path)
            return Scripted(409, {"detail": CHANGED_DETAIL})
        return None

    keeping.after = after
    with _unwarned():
        backend.upsert(_record(sample_id=None, tags=["alpha"]))
    assert lost, "the write was made and its answer replaced"
    assert _tags(keeping, asset) == ["alpha", "reviewed"]
    assert keeping.assets[asset]["metadata"]["nimbus_record"]["tags"] == ["alpha"]


def test_an_upsert_that_drops_no_tag_sends_what_it_sent_before(keeping):
    """Only a record that lost a tag pays the extra PATCH and read."""
    backend, asset = _with_a_persons_tag(keeping)
    seen = len(keeping.seen)
    with _unwarned():
        backend.upsert(_record(sample_id=None, tags=["alpha", "beta", "delta"], title="again"))
    sent = _sent(keeping, seen)
    # The metadata first, as before; the fields after it (twice on this
    # double, which lacks the record types: with the type, then without).
    assert sent[:2] == [("GET", "/api/assets/"),
                        ("POST", f"/api/assets/{asset}/merge-metadata/")]
    assert set(sent[2:]) == {("PATCH", f"/api/assets/{asset}/")} and len(sent) <= 4
    assert _tags(keeping, asset) == ["alpha", "beta", "reviewed", "delta"]


# === B2: a request that makes something new is not sent twice =================================


def test_a_request_that_must_not_arrive_twice_is_sent_once_where_no_answer_comes(token):
    with _OneAnswer(b"") as server:  # takes the request and closes without a byte
        http = DataeraiHttp(_config(server.url), sleep=lambda seconds: None)
        with pytest.raises(Unanswered, match="does not send this one twice") as raised:
            http.request("POST", "/api/transfers/", body={}, resend=False)
        assert server.connections == 1
        assert raised.value.__context__ is None and raised.value.status is None
        with pytest.raises(DataeraiError, match="after 4 tries") as again:
            http.request("POST", "/api/assets/", body={})
        assert server.connections == 5 and not isinstance(again.value, Unanswered)


def test_a_request_that_must_not_arrive_twice_is_not_sent_again_after_a_silence(token):
    with _Mute() as server:
        http = DataeraiHttp(_config(server.url, timeout_s=0.2), sleep=lambda seconds: None)
        with pytest.raises(Unanswered, match="no byte within 0.2 s"):
            http.request("POST", "/api/transfers/", body={}, resend=False)
        assert server.connections == 1


def test_a_request_that_cannot_have_arrived_is_tried_again_whatever_it_makes(token):
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()  # nothing listens there: no connection is ever made
    waits: list[float] = []
    http = DataeraiHttp(_config(f"http://127.0.0.1:{port}"), sleep=waits.append)
    with pytest.raises(DataeraiError, match="after 4 tries") as raised:
        http.request("POST", "/api/transfers/", body={}, resend=False)
    assert len(waits) == 3 and not isinstance(raised.value, Unanswered)


def test_a_gateways_answer_is_no_answer_of_the_instance_and_a_busy_one_is(fake, token):
    waits: list[float] = []
    http = DataeraiHttp(_config(fake.url), sleep=waits.append)
    for status in (502, 504):
        fake.seen.clear()
        fake.script("POST", "/api/transfers/", Scripted(status, b"<html>gateway</html>",
                                                       {"Content-Type": "text/html"}))
        with pytest.raises(Unanswered, match="gateway") as raised:
            http.request("POST", "/api/transfers/", body={}, resend=False)
        assert raised.value.status == status and len(fake.seen) == 1 and not waits
    for status in (429, 503):
        fake.seen.clear()
        fake.script("POST", "/api/transfers/", Scripted(status, {"detail": "busy"}),
                    Scripted(201, {"transfer_id": "t"}))
        assert http.request("POST", "/api/transfers/", body={}, resend=False).status == 201
        assert len(fake.seen) == 2
    # A request that may be sent again still is, after a gateway's answer.
    fake.seen.clear()
    fake.script("GET", "/api/me/", Scripted(502, {"detail": "x"}), Scripted(200, {"id": "u"}))
    assert http.get("/api/me/").status == 200 and len(fake.seen) == 2


def _versions(keeping, asset):
    return [(c["id"], c["status"]) for c in keeping.contents.get(asset, [])]


def test_a_declaration_whose_answer_is_lost_leaves_no_version_behind(keeping, tmp_path):
    """The review's B2: sent again as it was, it made two versions, and one blocked the record for an hour."""
    backend, asset = _backend(keeping)
    base = keeping.add_content(asset, HELD)
    contents = f"/api/assets/{asset}/content/"
    lost: list[str] = []

    def after(req, answer):
        if req.method == "POST" and req.path == contents and not lost:
            lost.append(answer.body["id"])
            return Scripted(504, b"<html>gateway timeout</html>", {"Content-Type": "text/html"})
        return None

    keeping.after = after
    seen = len(keeping.seen)
    backend.attach(IDENT, _preview(tmp_path))
    sent = _sent(keeping, seen)
    assert sent.count(("POST", contents)) == 2, "declared again only once the first was removed"
    assert sent.index(("DELETE", f"{contents}{lost[0]}/")) < len(sent) - 1
    statuses = dict(_versions(keeping, asset))
    assert lost[0] not in statuses and base in statuses
    assert sorted(statuses.values()) == ["available", "available"], "nothing left uploading"
    current = keeping.assets[asset]["current_content"]
    assert {f["filename"] for f in current["files"]} == {"acquisition.nxs", "preview.png"}


def test_a_declaration_lost_removes_its_own_version_and_no_other(keeping, tmp_path):
    """What is removed is what was declared: this name, this size, this checksum, made just now."""
    backend, asset = _backend(keeping)
    theirs = keeping.add_content(asset, OURS, status="uploading")  # preview.png, other bytes
    contents = f"/api/assets/{asset}/content/"
    lost: list[str] = []

    def after(req, answer):
        if req.method == "POST" and req.path == contents:
            lost.append(answer.body["id"])
            return Scripted(502, b"", {"Content-Type": "text/html"})
        return None

    keeping.after = after
    with pytest.raises(DataeraiError, match="which nimbus removed") as raised:
        backend.attach(IDENT, _preview(tmp_path))
    assert not isinstance(raised.value, Unanswered) and raised.value.__context__ is None
    assert len(lost) == dataerai_http.MAX_ATTEMPTS
    assert _versions(keeping, asset) == [(theirs, "uploading")]


def test_a_version_made_before_the_declaration_is_not_taken_for_it(keeping, tmp_path):
    """One of the same file from an hour ago is another upload's, alive or dead: not this declaration's."""
    backend, asset = _backend(keeping)
    path = _preview(tmp_path)
    data = Path(path).read_bytes()
    import hashlib

    same = [{"filename": "preview.png", "size": len(data),
             "checksum": "sha256:" + hashlib.sha256(data).hexdigest()}]
    older = keeping.add_content(asset, same, status="uploading", age_s=600)

    def after(req, answer):
        if req.method == "POST" and req.path.endswith("/content/"):
            keeping.contents[asset][:] = [c for c in keeping.contents[asset]
                                          if c["id"] != answer.body["id"]]
            return Scripted(502, b"", {"Content-Type": "text/html"})
        return None

    keeping.after = after
    with pytest.raises(DataeraiError, match="lists no content version made by it"):
        backend.attach(IDENT, path)
    assert _versions(keeping, asset) == [(older, "uploading")]


def _same_file(path):
    import hashlib

    data = Path(path).read_bytes()
    return [{"filename": "preview.png", "size": len(data),
             "checksum": "sha256:" + hashlib.sha256(data).hexdigest()}]


class _Late:
    """A declaration whose answer is lost and whose version the instance makes only later.

    The first declaration is answered with a gateway's 504 and its version
    is taken out of the instance's list, as one not yet made; ``land()``
    puts it there, as the request arriving late.
    """

    def __init__(self, keeping, asset):
        self.keeping, self.asset = keeping, asset
        self.held: list[dict] = []
        self.lost: list[str] = []

    def lose(self, req, answer):
        if (req.method == "POST" and req.path == f"/api/assets/{self.asset}/content/"
                and not self.lost and answer.status in (200, 201)):
            self.lost.append(answer.body["id"])
            versions = self.keeping.contents[self.asset]
            self.held = [c for c in versions if c["id"] == self.lost[0]]
            versions[:] = [c for c in versions if c["id"] != self.lost[0]]
            return Scripted(504, b"<html>gateway timeout</html>", {"Content-Type": "text/html"})
        return None

    def land(self):
        if self.held:
            self.keeping.contents[self.asset].append(self.held.pop())


def test_a_declaration_that_lands_after_nimbus_looked_is_found_once_the_next_is_made(
        keeping, tmp_path):
    """S24: the lost declaration's version appeared after the look-up, and stayed ``uploading``."""
    backend, asset = _backend(keeping)
    late = _Late(keeping, asset)

    def after(req, answer):
        changed = late.lose(req, answer)
        if req.method == "POST" and req.path == "/api/transfers/":
            late.land()  # after the look-up found nothing and the second declaration was made
        return changed

    keeping.after = after
    waits: list[int] = []
    backend._http._sleep = lambda seconds: waits.append(len(keeping.seen))
    seen = len(keeping.seen)
    backend.attach(IDENT, _preview(tmp_path))
    sent = _sent(keeping, seen)
    contents = f"/api/assets/{asset}/content/"
    assert late.lost and ("DELETE", f"{contents}{late.lost[0]}/") in sent
    assert [status for _, status in _versions(keeping, asset)] == ["available"]
    # And nimbus waited before it looked the first time: between the
    # declaration that went unanswered and the listing.
    first_look = seen + sent.index(("GET", contents))
    assert any(at <= first_look for at in waits) and waits[0] >= seen + sent.index(
        ("POST", contents)) + 1


def test_a_declaration_that_lands_late_and_blocks_the_next_is_removed_and_the_upload_made(
        keeping, tmp_path):
    """S24, with a base: the late version answers the second declaration 409, and was left to block an hour."""
    backend, asset = _backend(keeping)
    base = keeping.add_content(asset, HELD)
    late = _Late(keeping, asset)
    contents = f"/api/assets/{asset}/content/"

    def after(req, answer):
        changed = late.lose(req, answer)
        if req.method == "GET" and req.path == contents and late.lost:
            late.land()  # just after nimbus looked and found none
        return changed

    keeping.after = after
    backend.attach(IDENT, _preview(tmp_path))
    statuses = dict(_versions(keeping, asset))
    assert late.lost[0] not in statuses and base in statuses
    assert sorted(statuses.values()) == ["available", "available"], "nothing left uploading"


def test_a_late_declaration_is_looked_for_again_when_the_upload_is_given_up(keeping, tmp_path):
    """S24: where what follows fails for good, the version that may have landed is still removed."""
    backend, asset = _backend(keeping)
    late = _Late(keeping, asset)

    def after(req, answer):
        changed = late.lose(req, answer)
        if req.method == "POST" and req.path == "/api/transfers/":
            late.land()
            return Scripted(403, {"detail": "You do not have permission."})
        return changed

    keeping.after = after
    with pytest.raises(DataeraiError, match="which nimbus removed") as raised:
        backend.attach(IDENT, _preview(tmp_path))
    assert raised.value.__context__ is None
    assert _versions(keeping, asset) == [], "neither declaration's version is left"


@pytest.mark.parametrize("unreadable", ["created_at", "Date"])
def test_a_version_whose_age_cannot_be_read_is_not_called_nothing_left(
        keeping, tmp_path, monkeypatch, unreadable):
    """S25: it was skipped and the failure said the instance listed none; the upload was then made again."""
    backend, asset = _backend(keeping)
    contents = f"/api/assets/{asset}/content/"
    made: list[str] = []

    def after(req, answer):
        if req.method == "POST" and req.path == contents and answer.status in (200, 201):
            made.append(answer.body["id"])
            if unreadable == "created_at":
                for content in keeping.contents[asset]:
                    content["created_at"] = "the other day"
            return Scripted(502, b"", {"Content-Type": "text/html"})
        return None

    if unreadable == "Date":
        monkeypatch.setattr(dataerai_backend, "_http_date", lambda text: None)
    keeping.after = after
    with pytest.raises(DataeraiError, match="A content version may be left unfinished") as raised:
        backend.attach(IDENT, _preview(tmp_path))
    said = str(raised.value)
    assert made[0] in said and "lists no content version" not in said
    assert "did not try again" in said and raised.value.__context__ is None
    assert len(made) == 1, "not declared again beside a version that may be this one's"
    assert _versions(keeping, asset) == [(made[0], "uploading")], "and not removed on a guess"


@pytest.mark.parametrize("age_s, taken", [(3.0, False), (1.5, False), (0.0, True)])
def test_only_a_version_no_older_than_the_declaration_is_taken_for_it(
        keeping, tmp_path, age_s, taken):
    """N28: five seconds of slack took another process's identical version, made before nimbus sent its own."""
    backend, asset = _backend(keeping)
    path = _preview(tmp_path)
    theirs = keeping.add_content(asset, _same_file(path), status="uploading", age_s=age_s)

    def after(req, answer):
        if req.method == "POST" and req.path.endswith("/content/") and answer.status in (200, 201):
            keeping.contents[asset][:] = [c for c in keeping.contents[asset]
                                          if c["id"] != answer.body["id"]]
            return Scripted(502, b"", {"Content-Type": "text/html"})
        return None

    keeping.after = after
    with pytest.raises(DataeraiError):
        backend.attach(IDENT, path)
    assert (_versions(keeping, asset) == []) is taken
    if not taken:
        assert _versions(keeping, asset) == [(theirs, "uploading")]


def test_the_window_of_a_declaration_is_what_the_clocks_can_show():
    """N28: the bound is the grain of ``Date`` and nothing more, and the docstring says what it does."""
    assert dataerai_backend.DATE_GRAIN_S == 1.0
    assert not hasattr(dataerai_backend, "DECLARED_SLACK_S")
    doc = dataerai_backend.DataeraiCatalog._remove_unanswered.__doc__
    assert "created no earlier than" in doc and "is another\n        process's and is left" in doc


def test_a_transfer_request_that_goes_unanswered_removes_the_version_and_starts_again(
        keeping, tmp_path):
    backend, asset = _backend(keeping)
    lost: list[str] = []

    def after(req, answer):
        if req.method == "POST" and req.path == "/api/transfers/" and not lost:
            lost.append(json.loads(req.body)["content_id"])
            return Scripted(502, b"", {"Content-Type": "text/html"})
        return None

    keeping.after = after
    seen = len(keeping.seen)
    backend.attach(IDENT, _preview(tmp_path))
    sent = _sent(keeping, seen)
    assert ("DELETE", f"/api/assets/{asset}/content/{lost[0]}/") in sent
    assert sent.count(("POST", "/api/transfers/")) == 2
    assert [status for _, status in _versions(keeping, asset)] == ["available"]


def test_an_upload_that_outlived_its_address_says_so_when_it_cannot_be_finished(
        keeping, tmp_path, monkeypatch):
    """C1: a version over an hour old is one another deposit may clear; a failure then says so."""
    backend, _ = _backend(keeping)
    monkeypatch.setattr(dataerai_backend, "DEAD_AFTER_S", 0)

    def after(req, answer):
        if req.path.endswith("/complete/"):
            return Scripted(404, {"detail": "Not found."})
        return None

    keeping.after = after
    with pytest.raises(DataeraiError, match="may clear as dead") as raised:
        backend.attach(IDENT, _preview(tmp_path))
    assert "Dataerai's daemon" in str(raised.value) and raised.value.__context__ is None


# === B3: a storage on this PC is taken only for an instance on this PC =======================


def test_plain_http_to_this_pc_is_a_storage_only_for_an_instance_on_this_pc():
    for url in ("http://127.0.0.1:9000/b/acq.nxs", "http://localhost:9000/b/acq.nxs",
                "http://[::1]:9000/b/acq.nxs"):
        with pytest.raises(StorageAddressRefused, match="instance itself is on another machine"):
            storage_address(url)
        assert storage_address(url, instance_is_loopback=True).port == 9000
    assert storage_address("https://127.0.0.1:9000/b/acq.nxs").scheme == "https"
    with pytest.raises(StorageAddressRefused, match="plain http to another machine"):
        storage_address("http://192.0.2.1/b/acq.nxs", instance_is_loopback=True)


@pytest.mark.parametrize("host, taken", [
    ("https://dataerai.example.org", False),
    ("https://192.0.2.7:8443", False),
    ("https://127.0.0.1:8443", True),
    ("http://localhost:18473", True),
    ("http://[::1]:18473", True),
])
def test_the_transport_judges_a_storage_by_the_instance_it_is_configured_for(host, taken):
    """The review's B3: a remote instance could name any port of the control PC to PUT a run's file to."""
    http = DataeraiHttp(_config(host))
    url = "http://127.0.0.1:6379/b/acquisition.nxs?X-Amz-Signature=abc"
    if taken:
        assert http.storage_address(url).port == 6379
    else:
        with pytest.raises(StorageAddressRefused, match="on another machine") as raised:
            http.storage_address(url)
        assert "abc" not in str(raised.value) and "6379" not in str(raised.value)
    assert http.storage_address("https://store.example.org/b/acq.nxs").hostname == "store.example.org"


# === B4, B5: the SDK is not waited for without end, and its server is not repeated ============


class _SlowSdk(_Sdk):
    """A stand-in whose ``slow`` call waits, as the SDK's refresh over a dead network does."""

    def __init__(self, server, slow):
        super().__init__(server)
        self.slow = slow
        self.release = threading.Event()

    def resolve_server_url(self, explicit=None):
        if self.slow == "server":
            self.release.wait(30)
        return super().resolve_server_url(explicit)

    def resolve_token(self, explicit=None, **kwargs):
        if self.slow == "token":
            self.release.wait(30)
        return super().resolve_token(explicit, **kwargs)


@pytest.mark.parametrize("slow", ["server", "token"])
def test_an_sdk_that_does_not_answer_is_given_up_within_the_bound_it_is_given(monkeypatch, slow):
    monkeypatch.delenv(PAT, raising=False)
    host = "http://127.0.0.1:18473"
    stand_in = _SlowSdk(host, slow)
    monkeypatch.setattr(dataerai_signin, "_sdk_rest", lambda: stand_in)
    began = time.monotonic()
    try:
        with pytest.raises(SignInError, match="within the 0.2 s") as raised:
            bearer_token(host, within=0.2)
    finally:
        stand_in.release.set()
    assert time.monotonic() - began < 5.0
    assert f"--server {host}" in str(raised.value) and raised.value.__context__ is None


def test_a_refresh_given_up_on_is_joined_and_never_made_twice(monkeypatch):
    """N29: a second asking beside a timed-out one sent the same refresh token, which revokes the sign-in."""
    monkeypatch.delenv(PAT, raising=False)
    host = "http://127.0.0.1:18473"
    begun: list[int] = []

    class Counted(_SlowSdk):
        def resolve_token(self, explicit=None, **kwargs):
            begun.append(1)  # the refresh token is spent from here on
            return super().resolve_token(explicit, **kwargs)

    stand_in = Counted(host, "token")
    monkeypatch.setattr(dataerai_signin, "_sdk_rest", lambda: stand_in)
    got: list[str] = []
    try:
        for _ in range(2):
            with pytest.raises(SignInError, match="within the 0.2 s"):
                bearer_token(host, within=0.2)
        assert len(begun) == 1, "the call under way was waited on, not made again"
        waiter = threading.Thread(target=lambda: got.append(bearer_token(host, within=10.0)))
        waiter.start()
        time.sleep(0.2)
        assert len(begun) == 1
    finally:
        stand_in.release.set()
    waiter.join(10)
    assert got == [STORED], "and whoever waited on it was given its answer"
    # Once it has ended, the next asking is a call of its own.
    assert bearer_token(host, within=5.0) == STORED
    assert len(begun) == 2


def test_the_pattern_that_hides_secrets_is_made_once_for_the_secrets_known():
    """N27: every ``shown`` rebuilt it, some eight thousand runs with sixteen tokens remembered."""
    catalog_config.forget_secrets()
    try:
        first = "Aa1-" + "first-token-0123456789" * 3
        second = "Bb2-" + "second-token-9876543210" * 3
        catalog_config.remember_secret(first)
        secrets = catalog_config._secrets(None)
        assert catalog_config._secret_pattern(secrets) is catalog_config._secret_pattern(
            list(secrets)), "the same secrets: the same pattern, not one made again"
        made = catalog_config._pattern_of.cache_info().misses
        for _ in range(50):
            assert first not in catalog_config.shown(f"x {first} y")
        assert catalog_config._pattern_of.cache_info().misses == made
        # A secret named later is looked for from then on: the kept pattern is not stale.
        assert second in catalog_config.shown(f"x {second} y")
        catalog_config.remember_secret(second)
        assert second not in catalog_config.shown(f"x {second} y")
        assert first not in catalog_config.shown(f"x {first} y")
    finally:
        catalog_config.forget_secrets()
    assert catalog_config._pattern_of.cache_info().currsize == 0, "and forgotten with them"


def test_the_sdk_is_given_what_the_operation_has_left_and_nothing_is_sent(fake, monkeypatch):
    monkeypatch.delenv(PAT, raising=False)
    stand_in = _SlowSdk(fake.url, "token")
    monkeypatch.setattr(dataerai_signin, "_sdk_rest", lambda: stand_in)
    http = DataeraiHttp(_config(fake.url, timeout_s=0.05))  # one operation: 0.5 s
    began = time.monotonic()
    try:
        with pytest.raises(SignInError, match="was not waited for"):
            DataeraiInstance(_config(fake.url, timeout_s=0.05), http).me()
    finally:
        stand_in.release.set()
    assert time.monotonic() - began < 5.0
    assert fake.seen == []


def test_a_sign_in_that_answers_in_time_is_used_as_before(fake, stored):
    fake.accept_token(STORED)
    stand_in = stored(fake.url)
    assert DataeraiHttp(_config(fake.url)).get("/api/me/").status == 200
    assert stand_in.calls == ["server", "token"]


@pytest.mark.parametrize("server", [
    "http://operator:hunter2@127.0.0.1:18474",
    "https://dev.dataerai.com/?session=secretquery",
    "https://dev.dataerai.com/login#secretfragment",
    "not a url hunter2",
])
def test_a_server_that_is_no_bare_origin_is_not_repeated_by_the_sign_in_or_the_daemon(
        stored, server):
    """B5: what the SDK calls its server is a URL someone typed, user, password and query and all."""
    host = "http://127.0.0.1:18473"
    stored(server)
    with pytest.raises(SignInError, match="a server it does not name as an origin") as raised:
        bearer_token(host)
    why = dataerai_daemon.Daemon(None, _Client(_Status(server))).signed_in_as(host, lambda: "")
    assert "a server it does not name as an origin" in why
    for text in (str(raised.value), why):
        assert not [part for part in ("hunter2", "secretquery", "secretfragment", "operator")
                    if part in text], text


def test_a_server_that_is_an_origin_is_named_as_one():
    assert dataerai_signin.named_origin("HTTPS://Dev.Dataerai.com:443/") == "https://dev.dataerai.com"
    assert dataerai_signin.named_origin("http://localhost:8080") == "http://localhost:8080"
    assert dataerai_signin.named_origin("https://x.example.org/api") is None
    assert dataerai_signin.named_origin(None) is None


# === C3: http.client's debug output is off, whatever the process set =========================


def test_a_debug_level_set_for_the_whole_process_prints_no_request_of_nimbuss(
        fake, token, monkeypatch, capsys):
    monkeypatch.setattr(http.client.HTTPConnection, "debuglevel", 1)
    transport = DataeraiHttp(_config(fake.url))
    assert transport._connection().debuglevel == 0
    address = storage_address("http://127.0.0.1:9/b/acq.nxs?X-Amz-Signature=abc",
                              instance_is_loopback=True)
    assert transport._storage_connection(address).debuglevel == 0
    assert DataeraiHttp(_config("https://dataerai.example.org"))._connection().debuglevel == 0
    capsys.readouterr()
    assert transport.get("/api/me/").status == 200
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and "send:" not in out.out


# === C4: a client made after nimbus stopped waiting for it is closed ==========================


def test_a_daemon_client_that_is_made_too_late_is_closed_and_not_left(monkeypatch):
    closed = threading.Event()
    made = threading.Event()

    class DataeraiClient:
        def __init__(self, *args, **kwargs):
            time.sleep(0.4)
            made.set()

        def close(self):
            closed.set()

    monkeypatch.setattr(dataerai_daemon, "_sdk",
                        lambda: type("dataerai", (), {"DataeraiClient": DataeraiClient}))
    monkeypatch.setattr(dataerai_daemon.shutil, "which", lambda name: None)
    monkeypatch.setattr(dataerai_daemon, "CALL_TIMEOUT_S", 0.05)
    monkeypatch.setattr(dataerai_daemon, "CLOSE_TIMEOUT_S", 2.0)
    host = "http://127.0.0.1:18473"
    reached = dataerai_daemon.reach(host, lambda: "u")
    assert reached.daemon is None and "gave no answer" in reached.why_not
    assert f"`dataerai auth login --server {host}`" in reached.why_not
    assert not made.is_set(), "it was given up before it was made"
    assert closed.wait(5.0), "the client that was made afterwards was never closed"


# === C7, C10: the check ======================================================================


def test_places_does_not_count_the_checks_own_collection_as_a_samples(fake, monkeypatch, capsys):
    _family(fake)
    fake.add_collection("99999999-9999-4999-8999-999999999999", "nimbus-selfcheck", PROJECT,
                        COLLECTION)
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, "--places")
    assert code == 0, out
    line = next(line for line in out.splitlines() if COLLECTION in line)
    assert "with 3 collection(s) under it, one for each sample, not listed" in line
    assert line.endswith("and the check's own nimbus-selfcheck")
    assert "99999999-9999-4999-8999-999999999999" not in out


def test_places_and_write_together_are_refused_and_nothing_is_sent(fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url)
    for args in (("--places", "--write"), ("--write", "--keep", "--places")):
        code, out = _check(capsys, *args)
        assert code == 2, out
        assert "--places and --write were given together" in out and "nothing was sent" in out
    assert fake.seen == []


# === C8: the second record's probe never ends in a traceback ==================================


def test_a_fault_nobody_foresaw_in_the_second_record_is_a_reason_and_not_a_traceback(
        keeping, tmp_path, monkeypatch):
    contact, _ = _contact(keeping, tmp_path)

    def odd() -> dict:
        raise KeyError(f"an answer of a shape nobody expected {TOKEN}")

    monkeypatch.setattr(contact, "_second_metadata", odd)
    with _unwarned():
        findings = list(contact.findings(daemon=False))
        contact.clean_up(keep=False)
    assert findings and findings[0].held
    said = " ".join(" ".join([f.verdict, *f.details]) for f in findings if not f.held)
    assert "the probe stopped on KeyError" in said and "Send this output back" in said
    assert TOKEN not in said


# === C9: the double's lock compares instants, as the instance was measured to =================


def test_the_doubles_lock_takes_any_writing_of_the_instant_and_only_its_precision_must_be_exact(
        keeping):
    from datetime import datetime, timezone

    backend, asset = _backend(keeping)
    path = f"/api/assets/{asset}/merge-metadata/"

    def write(stamp: str) -> int:
        body = {"mode": "replace", "expected_updated_at": stamp,
                "metadata": keeping.assets[asset]["metadata"]}
        try:
            return backend._http.request("POST", path, body=body).status
        except DataeraiError as exc:
            return exc.status

    def held() -> datetime:
        return datetime.fromisoformat(keeping.assets[asset]["updated_at"])

    keeping.clock += 0.123457
    assert write(keeping.assets[asset]["updated_at"]) == 200
    assert held().microsecond % 1000, "a stamp whose microseconds a cut to milliseconds changes"
    utc = held().astimezone(timezone.utc)
    assert write(utc.isoformat(timespec="microseconds").replace("+00:00", "Z")) == 200
    assert write(held().astimezone(timezone.utc).isoformat(timespec="microseconds")) == 200
    assert write(keeping.assets[asset]["updated_at"].replace("T", " ")) == 200
    from datetime import timedelta

    elsewhere = held().astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert write(elsewhere.isoformat(timespec="microseconds")) == 200
    assert write(keeping.assets[asset]["updated_at"]) == 200
    assert held().microsecond % 1000
    assert write(held().isoformat(timespec="milliseconds")) == 409
    assert write(held().isoformat(timespec="seconds")) == 409
    assert write("not a time") == 409
