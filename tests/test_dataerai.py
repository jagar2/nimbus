"""The Dataerai backend: how nimbus reaches an instance, and what it reads there.

Run against ``tests/fake_dataerai.py``, a double on the loopback, so what is
tested is what goes over the wire. No test here waits in real time for a
retry: the transport's ``sleep`` is replaced by one that records the waits.
"""

from __future__ import annotations

import email.utils
import http.client
import http.server
import json
import socket
import threading
import time

import pytest

from nimbus.catalog import CatalogBackend, CatalogConfig, DataeraiCatalog
from nimbus.catalog.backends import dataerai_http
from nimbus.catalog.backends.dataerai import DataeraiInstance, ListingCut
from nimbus.catalog.backends.dataerai_http import DataeraiError, DataeraiHttp
from nimbus.catalog.backends.dataerai_record import document, replaced

from .fake_dataerai import COLLECTION, PROJECT, TOKEN, FakeDataerai, Scripted

PAT = "NIMBUS_CATALOG_PAT"


@pytest.fixture
def fake():
    with FakeDataerai() as server:
        yield server.standard()


def _config(host, **changes):
    values = dict(host=host, backend="dataerai", dataerai_project=PROJECT,
                  dataerai_collection=COLLECTION, timeout_s=5.0)
    values.update(changes)
    return CatalogConfig(**values)


def _http(host, waits=None, now=1_000_000.0, **changes):
    """A transport whose waits are recorded, not slept."""
    record = waits if waits is not None else []
    return DataeraiHttp(_config(host, **changes), sleep=record.append, clock=lambda: now)


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv(PAT, TOKEN)
    return TOKEN


def _env(monkeypatch, host, **changes):
    values = {
        "NIMBUS_CATALOG_BACKEND": "dataerai",
        "NIMBUS_CATALOG_HOST": host,
        PAT: TOKEN,
        "NIMBUS_CATALOG_DATAERAI_PROJECT": PROJECT,
        "NIMBUS_CATALOG_DATAERAI_COLLECTION": COLLECTION,
    }
    values.update(changes)
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


# --- the request ------------------------------------------------------------------


def test_a_request_carries_the_token_once_and_the_documented_headers(fake, token):
    _http(fake.url).get("/api/me/", {"limit": "1"})

    (seen,) = fake.seen
    assert seen.header("Authorization") == [f"Bearer {TOKEN}"]
    assert seen.header("Accept") == ["application/json"]
    assert len(seen.header("User-Agent")) == 1
    assert seen.header("User-Agent")[0].startswith("nimbus/")
    assert seen.header("Cookie") == []
    assert TOKEN not in seen.target


def test_a_body_is_strict_json_in_utf8(fake, token):
    """``NaN`` is not JSON, and Dataerai's parser need not accept what Python's would."""
    http = _http(fake.url)
    with pytest.raises(DataeraiError, match="405"):  # the double writes nothing yet
        http.request("POST", "/api/me/", body={"name": "Ångström"})
    (seen,) = fake.seen
    assert seen.header("Content-Type") == ["application/json"]
    assert seen.body == '{"name": "Ångström"}'.encode("utf-8")

    with pytest.raises(ValueError):
        http.request("POST", "/api/me/", body={"x": float("nan")})
    assert len(fake.seen) == 1, "a body that is not JSON is not sent"


def test_with_no_token_nothing_is_sent_and_the_variable_is_named(fake, monkeypatch):
    monkeypatch.delenv(PAT, raising=False)
    with pytest.raises(RuntimeError, match=PAT):
        _http(fake.url).get("/api/me/")
    assert fake.seen == []


def test_a_token_a_header_cannot_carry_is_refused_without_repeating_it(fake, monkeypatch):
    """http.client's own refusal quotes the header's value, token and all."""
    monkeypatch.setenv(PAT, "abc-secret\r\nX-Injected: 1")
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url).get("/api/me/")
    assert PAT in str(excinfo.value)
    assert "abc-secret" not in str(excinfo.value)
    assert fake.seen == []


def test_only_a_path_under_api_is_sent():
    with pytest.raises(ValueError):
        _http("http://127.0.0.1:9").get("https://elsewhere.example/api/me/")


def test_a_404_is_returned_as_absent_and_nothing_else_is(fake, token):
    answer = _http(fake.url).get("/api/projects/00000000-0000-4000-8000-000000000000/")
    assert answer.status == 404 and answer.body == {"detail": "Not found."}


@pytest.mark.parametrize("body, content_type", [
    (b"<!DOCTYPE html><html><body><h1>Not Found</h1></body></html>", "text/html; charset=utf-8"),
    (b"Not Found", "text/plain"),
    (b'{"detail": "Not found."}', "text/html"),
])
def test_a_404_that_is_not_json_is_a_path_not_routed_and_not_absence(
        fake, token, body, content_type):
    """Measured: an unrouted path is answered 404 with an HTML page; it is not "no such record".

    Read as absent, a wrong path or a proxy in front of the instance would
    make ``upsert`` create a second record, or ``get`` report none.
    """
    fake.script("GET", "/api/me/", Scripted(404, body, {"Content-Type": content_type}))
    with pytest.raises(DataeraiError, match="404 .* not JSON.*does not route") as excinfo:
        _http(fake.url).get("/api/me/")
    assert excinfo.value.status == 404


@pytest.mark.parametrize("body, said", [
    ({"title": ["This field may not be blank."]}, "title: This field may not be blank."),
    ({"collection_id": "Collection not found."}, "collection_id: Collection not found."),
    ({"file_hashes": {"0": {"sha256": ["Does not match."]}}}, "file_hashes.0.sha256: Does not match."),
    ({"non_field_errors": ["Expected a dictionary."]}, "It said: Expected a dictionary."),
    ({"detail": "No.", "code": "ERR_X"}, "It said: No."),
])
def test_a_refusal_is_given_in_the_instances_words_with_the_field_it_is_about(
        fake, token, body, said):
    """Dataerai refuses in several shapes (measured); a message without the field's name helps nobody."""
    fake.script("POST", "/api/assets/", Scripted(400, body))
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url).request("POST", "/api/assets/", body={})
    assert said in str(excinfo.value)
    assert "400" in str(excinfo.value)


def test_a_refusal_whose_body_is_not_json_says_so_and_shows_none_of_it(fake, token):
    page = b"<html><title>\x1b[31mBad</title>" + b"Wv" * 5000 + b"</html>"
    fake.script("POST", "/api/assets/", Scripted(400, page, {"Content-Type": "text/html"}))
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url).request("POST", "/api/assets/", body={})
    message = str(excinfo.value)
    assert "not JSON" in message and "WvWv" not in message and "\x1b" not in message


def test_a_body_over_the_instances_limit_is_refused_before_it_is_sent(fake, token):
    """D12: Dataerai answers a body over 2621440 bytes with an HTML 400 and a closed connection."""
    with pytest.raises(dataerai_http.BodyTooLarge, match="2621440") as excinfo:
        _http(fake.url).request("POST", "/api/assets/", body={"n": "x" * 2621440})
    assert isinstance(excinfo.value, ValueError)
    assert fake.seen == []
    exactly = 2621440 - len(b'{"n": ""}')
    fake.script("POST", "/api/assets/", Scripted(200, {}))
    _http(fake.url).request("POST", "/api/assets/", body={"n": "x" * exactly})
    assert len(fake.seen[-1].body) == 2621440


@pytest.mark.parametrize("status", [400, 401, 403, 409, 422, 500])
def test_any_other_failure_is_raised_once_with_its_status(fake, token, status):
    fake.script("GET", "/api/me/", Scripted(status, {"detail": "no"}))
    waits = []
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url, waits).get("/api/me/")
    assert excinfo.value.status == status
    assert str(status) in str(excinfo.value)
    assert len(fake.seen) == 1 and waits == []


def test_what_the_instance_says_is_shown_cut_short_without_the_token_or_controls(fake, token):
    """An instance that echoes the Authorization header must not put the token in an error."""
    fake.script("GET", "/api/me/", Scripted(
        400, {"detail": f"you sent Bearer {TOKEN}\x1b[2J" + "x" * 5000}))
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url).get("/api/me/")
    text = str(excinfo.value)
    assert TOKEN not in text
    assert "\x1b" not in text
    assert len(excinfo.value.detail) <= dataerai_http.MAX_SHOWN_CHARS


# --- what an answer must be -----------------------------------------------------------


@pytest.mark.parametrize("body, content_type", [
    (b"<html><body>Sign in</body></html>", "text/html"),
    (b"<html><body>Sign in</body></html>", "application/json"),
    (b'{"id": NaN}', "application/json"),
    (b"\xff\xfe", "application/json"),
])
def test_an_answer_that_is_not_strict_json_is_not_believed(fake, token, body, content_type):
    fake.script("GET", "/api/me/", Scripted(200, body, {"Content-Type": content_type}))
    with pytest.raises(DataeraiError, match="not what the API documents"):
        _http(fake.url).get("/api/me/")


def test_an_answer_announced_over_the_limit_is_not_read(fake, token, monkeypatch):
    monkeypatch.setattr(dataerai_http, "MAX_ANSWER_BYTES", 100)
    fake.script("GET", "/api/me/", Scripted(200, b"[" + b"1," * 100 + b"1]"))
    with pytest.raises(DataeraiError, match="100"):
        _http(fake.url).get("/api/me/")


def test_an_answer_over_the_limit_is_cut_off_while_it_is_read(token, monkeypatch):
    """With no length announced, reading stops at the limit rather than at the end."""
    monkeypatch.setattr(dataerai_http, "MAX_ANSWER_BYTES", 64 * 1024)

    class Endless(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                for _ in range(10_000):
                    self.wfile.write(b" " * 4096)
            except OSError:
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endless)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(DataeraiError, match="stopped reading"):
            _http(f"http://127.0.0.1:{server.server_address[1]}").get("/api/me/")
    finally:
        server.shutdown()
        server.server_close()


# --- redirects ----------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed(token, status):
    with FakeDataerai() as elsewhere, FakeDataerai() as fake:
        fake.script("GET", "/api/me/", Scripted(
            status, None, {"Location": f"{elsewhere.url}/api/me/"}))
        with pytest.raises(DataeraiError, match="redirect") as excinfo:
            _http(fake.url).get("/api/me/")
        assert excinfo.value.status == status
        assert len(fake.seen) == 1
        assert elsewhere.seen == []


# --- retries --------------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_a_busy_instance_is_retried_as_long_as_it_asks(fake, token, status):
    fake.script("GET", "/api/me/",
                Scripted(status, {"detail": "busy"}, {"Retry-After": "1"}),
                Scripted(status, {"detail": "busy"}, {"Retry-After": "1"}),
                Scripted(200, {"id": "u"}))
    waits = []
    assert _http(fake.url, waits).get("/api/me/").body == {"id": "u"}
    assert len(fake.seen) == 3
    assert waits == [1.0, 1.0]


def test_with_no_retry_after_the_waits_grow_and_the_tries_stop_at_four(fake, token):
    fake.script("GET", "/api/me/", Scripted(503, {"detail": "busy"}))
    waits = []
    with pytest.raises(DataeraiError, match="503") as excinfo:
        _http(fake.url, waits).get("/api/me/")
    assert excinfo.value.status == 503
    assert len(fake.seen) == dataerai_http.MAX_ATTEMPTS == 4
    assert len(waits) == 3
    for wait, floor in zip(waits, (0.5, 1.0, 2.0)):
        assert floor <= wait <= floor * 1.25


def test_a_retry_after_longer_than_a_minute_fails_at_once(fake, token):
    """An instance down for an hour must not hold a run's teardown for an hour."""
    fake.script("GET", "/api/me/", Scripted(503, {"detail": "down"}, {"Retry-After": "3600"}))
    waits = []
    with pytest.raises(DataeraiError, match="3600"):
        _http(fake.url, waits).get("/api/me/")
    assert len(fake.seen) == 1 and waits == []


def test_a_retry_after_given_as_a_date_is_honoured(fake, token):
    now = 1_000_000.0
    when = email.utils.formatdate(now + 2, usegmt=True)
    fake.script("GET", "/api/me/",
                Scripted(503, {"detail": "busy"}, {"Retry-After": when}),
                Scripted(200, {"id": "u"}))
    waits = []
    _http(fake.url, waits, now=now).get("/api/me/")
    assert waits == [pytest.approx(2.0)]


def test_a_connection_that_cannot_be_made_is_tried_four_times(token):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    waits = []
    with pytest.raises(DataeraiError, match="could not reach") as excinfo:
        _http(f"http://127.0.0.1:{port}", waits).get("/api/me/")
    assert len(waits) == 3
    assert TOKEN not in str(excinfo.value)


def test_an_instance_that_never_answers_fails_within_its_timeouts(token):
    """Four connections, each waiting at most the timeout.

    The timeout is 0.5 s, so the operation's five seconds hold the three
    waits between tries (recorded here, not slept) and the four timeouts.
    """
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    try:
        waits = []
        with pytest.raises(DataeraiError, match="did not answer in time"):
            _http(f"http://127.0.0.1:{listener.getsockname()[1]}", waits,
                  timeout_s=0.5).get("/api/me/")
        assert len(waits) == 3
    finally:
        listener.close()


def test_the_retry_after_reader():
    read = dataerai_http._retry_after
    assert read(None, 0) is None
    assert read("", 0) is None
    assert read("7", 0) == 7.0
    assert read("soon", 0) is None
    assert read(email.utils.formatdate(100, usegmt=True), 103) == 0.0


@pytest.mark.parametrize("value", ["²", "³", "¹", "٣", "7²", "x, 99 Jan 2020 99:99:99 GMT",
                                   "Fri, 31 Dec 99999 23:59:59 GMT"])
def test_a_retry_after_that_cannot_be_read_is_none_not_an_exception(value):
    """``str.isdigit`` is true for ``²``, and ``float`` refuses it."""
    assert dataerai_http._retry_after(value, 0) is None


def test_a_retry_after_of_endless_digits_cannot_be_read_and_changes_nothing(fake, token):
    """AC-0001-76 (c): a number of 5000 digits is as ``soon``: the backoff's waits, four tries."""
    fake.script("GET", "/api/me/", Scripted(503, {"detail": "busy"}, {"Retry-After": "9" * 5000}))
    waits = []
    with pytest.raises(DataeraiError, match="503"):
        _http(fake.url, waits).get("/api/me/")
    assert len(fake.seen) == 4
    assert [round(w, 1) // 1 for w in waits] == [0.0, 1.0, 2.0]


def test_a_retry_after_of_nine_digits_is_read_and_ten_is_not():
    read = dataerai_http._retry_after
    assert read("9" * dataerai_http.MAX_RETRY_AFTER_DIGITS, 0) == float("9" * 9)
    assert read("9" * (dataerai_http.MAX_RETRY_AFTER_DIGITS + 1), 0) is None


def test_a_busy_answer_with_an_unreadable_retry_after_is_retried_on_the_backoff(fake, token):
    fake.script("GET", "/api/me/",
                Scripted(503, {"detail": "busy"}, {"Retry-After": "²"}),
                Scripted(200, {"id": "u"}))
    waits = []
    assert _http(fake.url, waits).get("/api/me/").body == {"id": "u"}
    assert len(waits) == 1 and 0.5 <= waits[0] <= 0.625


@pytest.mark.parametrize("length", ["²", "9" * 5000])
def test_an_announced_length_that_is_no_number_or_too_long_is_refused_and_nothing_else(token, length):
    """A Content-Length is the instance's to write; only DataeraiError leaves the request."""
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: " + length.encode("latin-1") + b"\r\n"
                    b"Connection: close\r\n\r\n{}") as server, \
            pytest.raises(DataeraiError, match="announced an answer of .* bytes"):
        _http(server.url).get("/api/me/")


def test_an_answer_shorter_than_the_length_it_announced_is_not_believed(token):
    """Whole JSON that is not the whole answer: a cut connection, reported and not sent again.

    The F5 of the review 2026-12-08T1658: the status line came, so the request reached the
    instance, and the requirement retries only a connection that gave no
    byte. Before, it was sent four times.
    """
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 4000\r\n\r\n"
                    b'{"id": "u", "name": "Op"}') as server:
        waits = []
        with pytest.raises(DataeraiError, match="IncompleteRead") as excinfo:
            _http(server.url, waits).get("/api/me/")
    assert server.connections == 1 and waits == []
    assert "stopped partway" in str(excinfo.value)
    assert TOKEN not in str(excinfo.value)
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None


def test_an_answer_that_stalls_after_it_began_is_not_asked_for_again(token):
    """The review 2026-12-08T1658's F5: retried, a ``POST`` that was received would be sent twice."""
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 4000\r\n\r\n{\"id\": ", b"x", every=30) as server:
        waits = []
        with pytest.raises(DataeraiError, match="stopped partway") as excinfo:
            _http(server.url, waits, timeout_s=0.2).get("/api/me/")
    assert server.connections == 1 and waits == []
    assert excinfo.value.__context__ is None


@pytest.mark.parametrize("length", ["9_9_9_9_9_9_9_9_9_9", "+40", "4, 4", "0x10"])
def test_an_announced_length_that_is_not_ascii_digits_is_refused_unread(token, monkeypatch, length):
    """The review 2026-12-08T1658's F6: ``http.client`` reads ``9_9_9`` as a number."""
    read = []
    monkeypatch.setattr(http.client.HTTPResponse, "read1",
                        lambda self, n=-1: read.append(n) or b"")
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: " + length.encode() + b"\r\n"
                    b"Connection: close\r\n\r\n{}") as server:
        with pytest.raises(DataeraiError, match="which is not a length"):
            _http(server.url).get("/api/me/")
    assert read == []


@pytest.mark.parametrize("place", ["name", "detail", "media type"])
def test_the_check_shows_no_run_of_a_token_given_back_with_an_escape_before_a_capital(
        fake, monkeypatch, capsys, place):
    """The review 2026-12-08T1658's F1, through ``nimbus check-catalog``.

    One ``ESC`` before a capital letter was dropped with the letter, and the
    token was printed but for it: 39 of its 40 characters.
    """
    token = "tok-REVIEW;4f6c1d2e9aQWERTYuiopASDFGHjkl"
    given = token[:4] + "\x1b" + token[4:]
    fake.token = token
    if place == "name":
        fake.user["name"] = given
        fake.add_project(PROJECT, given)
    elif place == "detail":
        fake.script("GET", "/api/me/", Scripted(400, {"detail": given}))
    else:
        fake.script("GET", "/api/me/", Scripted(200, b"{}", {"Content-Type": f"text/{given}"}))
    _env(monkeypatch, fake.url, **{PAT: token})
    code, out = _check(capsys)
    assert code == (0 if place == "name" else 1), out
    low = out.lower()
    assert not [token[i:i + 12] for i in range(len(token) - 11)
                if token[i:i + 12].lower() in low], out
    assert "<the token>" in out


def test_an_answer_of_the_length_it_announced_is_read(token):
    body = b'{"id": "u", "name": "Op"}'
    with _OneAnswer(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body) as server:
        assert _http(server.url).get("/api/me/").body == {"id": "u", "name": "Op"}


@pytest.mark.parametrize("status", [200, 400, 503])
def test_an_answer_nested_past_the_parser_is_not_believed(fake, token, status):
    """200,000 ``[`` raise RecursionError in json, which is not a ValueError."""
    fake.script("GET", "/api/me/", Scripted(status, b"[" * 200_000))
    with pytest.raises(DataeraiError) as excinfo:
        _http(fake.url).get("/api/me/")
    if status == 200:
        assert "not what the API documents" in str(excinfo.value)
    else:
        assert excinfo.value.status == status


def test_a_server_name_the_resolver_cannot_encode_is_refused_before_anything_is_sent(token):
    """``config.from_env`` refuses such a name, and so does the client, for a configuration built by hand."""
    from nimbus.catalog import CatalogConfigError

    with pytest.raises(CatalogConfigError, match="NIMBUS_CATALOG_HOST"):
        _http("http://dataerai..example.org")


@pytest.mark.parametrize("host", [
    "http://192.0.2.1",
    "http://dataerai.example.org",
    "https://me:s3cret-pw@dataerai.example.org",
    "https://dataerai.example.org/dataerai",
    "https://[fe80::1%eth0]",
    "https://[v1.dataerai.example.org]",
])
def test_a_configuration_built_by_hand_is_held_to_the_host_s_rules(token, host):
    """``CatalogConfig`` and ``DataeraiCatalog`` are both exported, so a site's script can skip from_env."""
    from nimbus.catalog import CatalogConfigError

    for build in (lambda: _http(host), lambda: DataeraiCatalog(_config(host))):
        with pytest.raises(CatalogConfigError) as excinfo:
            build()
        assert excinfo.value.variable == "NIMBUS_CATALOG_HOST"
        assert "s3cret-pw" not in str(excinfo.value)


def test_a_configuration_built_by_hand_cannot_turn_tls_verification_off(token):
    from nimbus.catalog import CatalogConfigError

    with pytest.raises(CatalogConfigError, match="NIMBUS_CATALOG_INSECURE"):
        _http("https://dataerai.example.org", insecure=True)


@pytest.mark.parametrize("host, hostname, port", [
    ("https://[::1]", "::1", 443),
    ("https://[2001:db8::5]", "2001:db8::5", 443),
    ("https://[2001:db8::1:8443]", "2001:db8::1:8443", 443),
    ("https://[::1]:8443", "::1", 8443),
    ("http://127.0.0.1", "127.0.0.1", 80),
])
def test_the_connection_goes_to_the_server_and_port_written(token, host, hostname, port):
    """Not to the server cut at its last colon, which ``http.client`` given no port would take."""
    connection = _http(host)._connection()
    assert (connection.host, connection.port) == (hostname, port)


def test_a_cursor_that_holds_the_token_is_not_sent_in_a_url(fake, token):
    """Only the instance could hand it back; a URL reaches access logs that headers do not."""
    fake.script("GET", "/api/projects/", Scripted(
        200, [{"id": PROJECT, "name": "M"}],
        {"X-Has-More": "true", "X-Next-Cursor": f"page-{TOKEN}"}))
    with pytest.raises(DataeraiError, match="does not put the token in a URL") as excinfo:
        DataeraiInstance(_config(fake.url)).projects()
    assert TOKEN not in str(excinfo.value)
    assert len(fake.seen) == 1
    assert all(TOKEN not in seen.target for seen in fake.seen)


@pytest.mark.parametrize("cursor", [
    TOKEN[2:].upper(), "x" + TOKEN[:14] + "\x1b" + TOKEN[14:], TOKEN[:10] + "-" + TOKEN[10:]])
def test_a_cursor_that_holds_a_run_of_the_token_is_not_sent_in_a_url(fake, token, cursor):
    """The review 2026-12-08T1658's F1, where text is sent and not shown: a run of 12, any case.

    A cursor holding an escape is refused before that, as not printable;
    either way it is not sent.
    """
    fake.script("GET", "/api/projects/", Scripted(
        200, [{"id": PROJECT, "name": "M"}], {"X-Has-More": "true", "X-Next-Cursor": cursor}))
    with pytest.raises(DataeraiError, match="does not put the token in a URL|printable ASCII"):
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 1


class _OneAnswer:
    """A loopback server that answers every connection with the bytes given, then
    ``drip`` bytes one at a time every ``every`` seconds until told to stop."""

    def __init__(self, head: bytes, drip: bytes = b"", every: float = 0.05):
        self._head, self._drip, self._every = head, drip, every
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._stop = threading.Event()
        self.connections = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._listener.getsockname()[1]}"

    def _serve(self, conn):
        with conn:
            try:
                conn.recv(65536)
                conn.sendall(self._head)
                while self._drip and not self._stop.is_set():
                    conn.sendall(self._drip)
                    self._stop.wait(self._every)
            except OSError:
                pass

    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def __enter__(self):
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._listener.close()


_CHUNKED_CLOSE = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                  b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")


@pytest.mark.parametrize("head, drip", [
    (b"HTTP/1.1 200 OK\r\n", b"X"),  # a header line that never ends
    (b"", b"H"),  # a status line that never ends
    (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n", b" "),  # the body
    # The answer closes the connection, so http.client hands the socket to the
    # response and connection.sock is None: the watchdog must cut it anyway.
    (_CHUNKED_CLOSE, b"1"),  # a chunk's size that never ends
    (_CHUNKED_CLOSE + b"2\r\n{}\r\n0\r\n", b"X-T: y\r\n"),  # trailer lines without end
    (b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n", b" "),  # HTTP/1.0
])
def test_an_answer_that_trickles_in_is_cut_at_four_timeouts(token, head, drip):
    """A byte inside every socket timeout never trips it; the answer's deadline does.

    Not retried: an instance that answers that slowly will again, and four
    tries would hold a run's teardown four times as long. The socket's wait is
    twenty drips long, so a loaded machine that delays the drip does not trip it.
    """
    import time

    with _OneAnswer(head, drip) as server:
        waits = []
        started = time.monotonic()
        with pytest.raises(DataeraiError, match="took longer than 4 s"):
            _http(server.url, waits, timeout_s=1.0).get("/api/me/")
        took = time.monotonic() - started
        assert took < 8.0, f"cut after {took:.1f} s, not at 4 s"
        assert server.connections == 1 and waits == []


# --- TLS ------------------------------------------------------------------------------


def test_https_is_verified_and_a_failure_names_the_ca_bundle(token):
    """A plain server on the HTTPS port fails the handshake; no certificate is assumed good."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def _speak_plain():
        conn, _ = listener.accept()
        with conn:
            conn.recv(1024)
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")

    threading.Thread(target=_speak_plain, daemon=True).start()
    try:
        with pytest.raises(DataeraiError, match="NIMBUS_CATALOG_CA_BUNDLE"):
            _http(f"https://127.0.0.1:{listener.getsockname()[1]}").get("/api/me/")
    finally:
        listener.close()


def test_a_ca_bundle_that_is_not_a_certificate_is_named(token, tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("not a certificate")
    with pytest.raises(DataeraiError, match="NIMBUS_CATALOG_CA_BUNDLE"):
        _http("https://127.0.0.1:9", ca_bundle=str(bundle)).get("/api/me/")


# --- what the token can see -------------------------------------------------------------


def test_the_project_and_the_collection_are_read_by_their_ids(fake, token):
    instance = DataeraiInstance(_config(fake.url))
    assert instance.me().id == fake.user["id"]
    project = instance.project(PROJECT)
    collection = instance.collection(COLLECTION)
    assert (project.id, project.name) == (PROJECT, "Microscopy")
    assert (collection.name, collection.owner_project) == ("TEM runs", PROJECT)
    assert {s.method for s in fake.seen} == {"GET"}


def test_an_unseen_project_is_none(fake, token):
    assert DataeraiInstance(_config(fake.url)).project(
        "00000000-0000-4000-8000-000000000000") is None


def test_an_item_of_another_id_is_not_believed(fake, token):
    fake.script("GET", f"/api/projects/{PROJECT}/",
                Scripted(200, {"id": COLLECTION, "name": "Other"}))
    with pytest.raises(DataeraiError, match="another ID"):
        DataeraiInstance(_config(fake.url)).project(PROJECT)


@pytest.mark.parametrize("body", [[], {"name": "no id"}, {"id": "x"}, {"id": 1, "name": "n"}])
def test_an_item_of_the_wrong_shape_is_not_believed(fake, token, body):
    fake.script("GET", f"/api/projects/{PROJECT}/", Scripted(200, body))
    with pytest.raises(DataeraiError, match="not what the API documents"):
        DataeraiInstance(_config(fake.url)).project(PROJECT)


def test_a_listing_is_read_over_every_page(fake, token):
    for n in range(5):
        fake.add_project(f"00000000-0000-4000-8000-00000000000{n}", f"P{n}")
    projects = DataeraiInstance(_config(fake.url)).projects()
    assert len(projects) == 6
    assert len(fake.seen) == 3
    assert all(s.query.get("limit") for s in fake.seen), "always paged, never the cut legacy array"


def test_a_listing_that_says_more_and_gives_no_cursor_fails(fake, token):
    fake.script("GET", "/api/projects/", Scripted(200, [], {"X-Has-More": "true"}))
    with pytest.raises(DataeraiError, match="no cursor"):
        DataeraiInstance(_config(fake.url)).projects()


def test_a_listing_whose_cursor_repeats_fails_rather_than_looping(fake, token):
    # The cursor is held to its shape before the page's items are counted,
    # so it is the cursor that is named, and not the project it repeats.
    fake.script("GET", "/api/projects/", Scripted(
        200, [{"id": PROJECT, "name": "M"}], {"X-Has-More": "true", "X-Next-Cursor": "same"}))
    with pytest.raises(DataeraiError, match="repeats"):
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 2


def test_a_listing_that_never_ends_is_cut_at_max_pages(fake, token, monkeypatch):
    from nimbus.catalog.backends import dataerai

    monkeypatch.setattr(dataerai, "MAX_PAGES", 3)
    count = iter(range(1000))

    original = fake._answer

    def endless(req):
        if req.path == "/api/projects/":
            n = next(count)
            return Scripted(200, [{"id": f"00000000-0000-4000-8000-{n:012d}", "name": f"P{n}"}],
                            {"X-Has-More": "true", "X-Next-Cursor": str(n)})
        return original(req)

    fake._answer = endless
    with pytest.raises(ListingCut, match="more than 3 pages") as excinfo:
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 3
    assert [p.name for p in excinfo.value.places] == ["P0", "P1", "P2"]
    assert "not all the token can see" in str(excinfo.value)


def test_a_page_of_more_items_than_were_asked_for_is_not_believed(fake, token):
    """The instance would otherwise choose how much memory the control PC spends."""
    from nimbus.catalog.backends.dataerai import PAGE_LIMIT

    wide = [{"id": f"00000000-0000-4000-8000-{n:012d}", "name": "p"} for n in range(PAGE_LIMIT + 1)]
    fake.script("GET", "/api/projects/", Scripted(
        200, wide, {"X-Has-More": "true", "X-Next-Cursor": "c1"}))
    with pytest.raises(DataeraiError, match=f"a page of {PAGE_LIMIT + 1} items"):
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 1


def test_a_page_of_exactly_the_items_asked_for_is_read(fake, token):
    from nimbus.catalog.backends.dataerai import PAGE_LIMIT

    full = [{"id": f"00000000-0000-4000-8000-{n:012d}", "name": "p"} for n in range(PAGE_LIMIT)]
    fake.script("GET", "/api/projects/", Scripted(200, full, {"X-Has-More": "false"}))
    assert len(DataeraiInstance(_config(fake.url)).projects()) == PAGE_LIMIT


@pytest.mark.parametrize("headers", [
    {"X-Next-Cursor": "c1"},
    {"X-Has-More": "1", "X-Next-Cursor": "c1"},
    {"X-Has-More": "", "X-Next-Cursor": "c1"},
    {"X-Has-More": "yes", "X-Next-Cursor": "c1"},
], ids=["absent", "one", "empty", "yes"])
def test_a_page_that_does_not_say_whether_more_follow_is_not_a_short_list(fake, token, headers):
    fake.script("GET", "/api/projects/", Scripted(200, [{"id": PROJECT, "name": "M"}], headers))
    with pytest.raises(DataeraiError, match="X-Has-More"):
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 1


def test_a_cut_array_given_for_a_page_is_not_a_short_list(fake, token):
    fake.script("GET", "/api/projects/", Scripted(
        200, [{"id": PROJECT, "name": "M"}],
        {"X-List-Truncated": "true", "X-Has-More": "true", "X-Next-Cursor": "c1"}))
    with pytest.raises(DataeraiError, match="a cut array"):
        DataeraiInstance(_config(fake.url)).projects()


@pytest.mark.parametrize("owner", ["22222222-2222-4222-8222-222222222222", None],
                         ids=["another-project", "none"])
def test_a_collection_the_project_does_not_own_is_not_listed_as_its(fake, token, owner):
    """An instance that ignores the owner asked for has not answered what was asked."""
    fake.script("GET", "/api/collections/", Scripted(200, [
        {"id": COLLECTION, "title": "TEM runs", "owner_project_id": PROJECT},
        {"id": "11111111-1111-4111-8111-111111111111", "title": "Elsewhere",
         "owner_project_id": owner},
    ], {"X-Has-More": "false"}))
    with pytest.raises(DataeraiError, match="another project, or none, owns"):
        DataeraiInstance(_config(fake.url)).collections_of(PROJECT)


def test_an_owner_in_capitals_is_the_same_project(fake, token):
    fake.script("GET", "/api/collections/", Scripted(200, [
        {"id": COLLECTION, "title": "TEM runs", "owner_project_id": PROJECT.upper()},
    ], {"X-Has-More": "false"}))
    assert [p.id for p in DataeraiInstance(_config(fake.url)).collections_of(PROJECT)] == [COLLECTION]


def test_the_collections_of_a_project_are_asked_for_by_owner(fake, token):
    fake.add_collection("11111111-1111-4111-8111-111111111111", "Elsewhere", None)
    places = DataeraiInstance(_config(fake.url)).collections_of(PROJECT)
    assert [p.name for p in places] == ["TEM runs"]
    assert fake.seen[0].query["owner_type"] == ["project"]
    assert fake.seen[0].query["owner_id"] == [PROJECT]


# --- the backend -------------------------------------------------------------------------


def test_the_backend_satisfies_the_protocol():
    assert isinstance(DataeraiCatalog(_config("http://127.0.0.1:9")), CatalogBackend)


def test_constructing_the_backend_needs_neither_token_nor_network(monkeypatch):
    monkeypatch.delenv(PAT, raising=False)
    DataeraiCatalog(_config("http://127.0.0.1:9"))


@pytest.mark.parametrize("unset, variable", [
    ("dataerai_project", "NIMBUS_CATALOG_DATAERAI_PROJECT"),
    ("dataerai_collection", "NIMBUS_CATALOG_DATAERAI_COLLECTION"),
])
def test_the_backend_will_not_start_without_knowing_where_to_write(unset, variable):
    from nimbus.catalog import CatalogConfigError

    with pytest.raises(CatalogConfigError, match=variable):
        DataeraiCatalog(_config("http://127.0.0.1:9", **{unset: None}))


def test_the_backend_refuses_a_kadi_configuration():
    with pytest.raises(ValueError, match="kadi"):
        DataeraiCatalog(CatalogConfig(host="https://kadi.invalid"))


def test_an_upload_refuses_a_path_that_is_not_a_file_and_names_a_missing_token_before_sending(
        fake, monkeypatch, tmp_path):
    """A file is read and hashed before anything is sent, and the token is asked for at the first request.

    So a path that is no file here is refused with nothing sent, whatever
    the token; and with a file and no token the variable is named, and
    nothing is sent either.
    """
    backend = DataeraiCatalog(_config(fake.url))
    monkeypatch.delenv(PAT, raising=False)
    with pytest.raises(ValueError, match="not a file here"):
        backend.attach("fkf-tio2-20260808-01-run-1", str(tmp_path / "nowhere.nxs"))
    payload = tmp_path / "acquisition.nxs"
    payload.write_bytes(b"\x89HDF\r\n")
    with pytest.raises(RuntimeError, match=PAT):
        backend.attach("fkf-tio2-20260808-01-run-1", str(payload))
    assert fake.seen == []


def test_backend_for_builds_the_backend_the_configuration_names():
    from nimbus.catalog import KadiCatalog, backend_for

    assert isinstance(backend_for(CatalogConfig(host="https://kadi.invalid")), KadiCatalog)
    assert isinstance(backend_for(_config("http://127.0.0.1:9")), DataeraiCatalog)
    with pytest.raises(ValueError, match="openbis"):
        backend_for(CatalogConfig(host="https://x.invalid", backend="openbis"))


# --- nimbus check-catalog ---------------------------------------------------------------


def _check(capsys, *args):
    from nimbus.tools import check_catalog

    capsys.readouterr()
    code = check_catalog.main(list(args))
    return code, capsys.readouterr().out


def test_the_check_says_where_deposits_will_land_and_only_reads(fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 0, out
    assert fake.url in out and "Microscopy" in out and "TEM runs" in out
    assert "token was accepted" in out
    assert "not run" in out and "--write" in out
    assert {s.method for s in fake.seen} == {"GET"}


def test_the_check_reports_a_refused_token_by_its_variable(fake, monkeypatch, capsys):
    fake.token = "another"
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 1
    assert PAT in out and "refused or has expired" in out
    assert len(fake.seen) == 1, "nothing more is asked once the token is refused"


def test_the_check_reports_a_collection_of_another_project(fake, monkeypatch, capsys):
    """A deposit would land somewhere nobody configured, so it is a fault."""
    fake.add_collection(COLLECTION, "TEM runs", "22222222-2222-4222-8222-222222222222")
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 1
    assert "belongs to 22222222-2222-4222-8222-222222222222" in out
    assert "did NOT hold" in out


def test_the_check_runs_both_place_probes_when_the_first_fails(fake, monkeypatch, capsys):
    del fake.projects[PROJECT]
    del fake.collections[COLLECTION]
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 1
    assert "NIMBUS_CATALOG_DATAERAI_PROJECT" in out
    assert "NIMBUS_CATALOG_DATAERAI_COLLECTION" in out
    assert out.count("not visible to this token") == 2


def test_the_check_names_a_missing_token_and_sends_nothing(fake, monkeypatch, capsys):
    """No token and no SDK (the tests keep it unimportable): the token step fails, sending nothing."""
    _env(monkeypatch, fake.url, **{PAT: None})
    code, out = _check(capsys)
    assert code == 1 and PAT in out
    assert "nimbus[dataerai]" in out
    assert fake.seen == []


@pytest.mark.parametrize("flag", ["--write", "--keep"])
def test_the_writing_probes_are_not_run_while_a_read_does_not_hold(fake, monkeypatch, capsys,
                                                                     flag):
    """A collection of another project is where the probes would write: nothing is written there."""
    fake.add_collection(COLLECTION, "TEM runs", "22222222-2222-4222-8222-222222222222")
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, "--write", flag)
    assert code == 1
    assert "probes that write were not run" in out
    assert {s.method for s in fake.seen} == {"GET"}


def test_places_lists_projects_and_the_projects_collections(fake, monkeypatch, capsys):
    fake.add_project("33333333-3333-4333-8333-333333333333", "Bad \x1b]0;title\x07name")
    _env(monkeypatch, fake.url, NIMBUS_CATALOG_DATAERAI_COLLECTION=None)
    code, out = _check(capsys, "--places")
    assert code == 0, out
    assert PROJECT in out and "Microscopy" in out
    assert "33333333-3333-4333-8333-333333333333" in out
    assert COLLECTION in out and "TEM runs" in out
    assert "\x1b" not in out and "\x07" not in out


def test_places_without_a_project_lists_projects_only(fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url, NIMBUS_CATALOG_DATAERAI_PROJECT=None,
         NIMBUS_CATALOG_DATAERAI_COLLECTION=None)
    code, out = _check(capsys, "--places")
    assert code == 0
    assert PROJECT in out and COLLECTION not in out
    assert all(not s.path.startswith("/api/collections/") for s in fake.seen)


def test_places_is_refused_for_kadi(monkeypatch, capsys):
    monkeypatch.setenv("NIMBUS_CATALOG_HOST", "https://kadi.invalid")
    code, out = _check(capsys, "--places")
    assert code == 2 and "Dataerai" in out


def test_a_misconfiguration_is_reported_with_exit_two(monkeypatch, capsys):
    _env(monkeypatch, "http://192.0.2.1")
    code, out = _check(capsys)
    assert code == 2 and "NIMBUS_CATALOG_HOST" in out


def test_the_token_is_not_shown_when_the_instance_repeats_it_in_a_name(fake, monkeypatch, capsys):
    """A 2xx answer is no more trusted than an error's detail, split or whole."""
    fake.user["name"] = f"Bearer {TOKEN}"
    fake.add_project(PROJECT, f"Bearer {TOKEN[:5]}\x1b[0m{TOKEN[5:]}")
    fake.add_collection(COLLECTION, f"{TOKEN[:3]}​{TOKEN[3:]}", PROJECT)
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 0, out
    assert TOKEN not in out
    assert "<the token>" in out

    code, out = _check(capsys, "--places")
    assert code == 0, out
    assert TOKEN not in out


@pytest.mark.parametrize("args", [(), ("--places",)])
def test_a_name_holding_a_lone_surrogate_is_printed_without_it(fake, monkeypatch, capsys, args):
    """JSON's ``"\\ud800"`` decodes to a character no UTF-8 stream can write."""
    fake.add_project(PROJECT, "Micro\ud800scopy")
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, *args)
    assert code == 0, out
    assert "Microscopy" in out


def test_a_refusal_whose_reason_holds_a_lone_surrogate_is_printed(fake, monkeypatch, capsys):
    fake.script("GET", f"/api/projects/{PROJECT}/", Scripted(403, {"detail": "no\ud800pe"}))
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 1
    assert "nope" in out


@pytest.mark.parametrize("args", [(), ("--places",)])
def test_a_name_the_output_cannot_encode_is_replaced_not_a_traceback(fake, monkeypatch, args):
    """cp1252 is what Python writes to a redirected stream on a Windows control PC (AC-0001-82)."""
    import io
    import sys

    from nimbus.tools import check_catalog

    fake.add_project(PROJECT, "TiO₂ α-phase")
    _env(monkeypatch, fake.url)
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
    monkeypatch.setattr(sys, "stdout", stream)
    code = check_catalog.main(list(args))
    stream.flush()
    out = raw.getvalue().decode("cp1252")
    assert code == 0, out
    assert "TiO? ?-phase" in out


# --- the token, looked for before the text is changed ------------------------------------
#
# What the fourth review of S-0001-1 found (its F1), and the class it belongs
# to: text the instance or a person wrote is searched for the token before
# nimbus lowers, cuts, decodes, escapes or makes it printable, and reaches a
# message only through config.shown.

#: A token with capitals, a ';' and a backslash: each is a change nimbus could
#: make to text before looking in it (lowering, cutting at ';', repr).
ODD_TOKEN = "REVIEW-4f6c\\1d2e9a;Tok"


@pytest.fixture
def odd_token(monkeypatch):
    monkeypatch.setenv(PAT, ODD_TOKEN)
    return ODD_TOKEN


def _forms(token):
    """The token and what lowering, cutting at ';' and ``repr`` would make of it."""
    return [token, token.lower(), token.split(";")[0], token.lower().split(";")[0],
            repr(token)[1:-1]]


def test_a_media_type_that_repeats_the_token_is_not_shown_lowered_or_cut(fake, odd_token):
    """The review's ``repro.py type``: lowered before it was searched, the token was printed."""
    fake.token = odd_token
    fake.script("GET", "/api/me/", Scripted(200, b"{}", {"Content-Type": f"text/{odd_token}"}))
    with pytest.raises(DataeraiError, match="not what the API documents") as excinfo:
        _http(fake.url).get("/api/me/")
    text = str(excinfo.value)
    assert "<the token>" in text
    assert not [form for form in _forms(odd_token) if form in text], text


def test_the_check_shows_no_form_of_a_token_the_instance_gives_back_as_its_media_type(
        fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url, **{PAT: ODD_TOKEN})
    fake.token = ODD_TOKEN
    fake.script("GET", "/api/me/", Scripted(200, b"{}", {"Content-Type": f"Text/{ODD_TOKEN}"}))
    code, out = _check(capsys)
    assert code == 1
    assert not [form for form in _forms(ODD_TOKEN) if form in out], out


def test_a_status_line_that_repeats_the_token_leaves_it_in_no_exception_or_context(odd_token):
    """A cause raised over is kept as ``__context__``, which a traceback or a tool may show."""
    line = f"HTTP/1.1 abc Bearer {odd_token}\r\n\r\n".encode()
    with _OneAnswer(line) as server:
        with pytest.raises(DataeraiError) as excinfo:
            _http(server.url).get("/api/me/")
    error = excinfo.value
    assert error.__context__ is None and error.__cause__ is None
    assert not [form for form in _forms(odd_token) if form in str(error)], str(error)


def test_a_slow_answer_is_raised_with_no_context(token):
    with _OneAnswer(b"HTTP/1.1 200 OK\r\n", b"X") as server:
        with pytest.raises(DataeraiError, match="took longer") as excinfo:
            _http(server.url, timeout_s=0.2).get("/api/me/")
    assert excinfo.value.__context__ is None


def test_a_name_that_is_not_text_is_not_quoted_by_repr(fake, monkeypatch, capsys):
    """``str`` of a list would quote the token's backslash before it was searched."""
    fake.user["name"] = [ODD_TOKEN]
    fake.user["email"] = f"op-{ODD_TOKEN}@example.org"
    fake.token = ODD_TOKEN
    _env(monkeypatch, fake.url, **{PAT: ODD_TOKEN})
    code, out = _check(capsys)
    assert code == 0, out
    assert not [form for form in _forms(ODD_TOKEN) if form in out], out
    assert "signed in as op-<the token>@example.org" in out


def test_a_host_holding_the_token_is_not_shown(fake, monkeypatch, capsys):
    """A person may paste the token into the wrong variable; the output is pasted into reports."""
    token = "dtr_review_9f8e7d"
    monkeypatch.setenv(PAT, token)
    config = _config(f"https://{token}.example.org")
    assert token not in repr(config)

    def unreachable(*args, **kwargs):
        raise OSError(f"cannot reach {token}.example.org")

    # The host is never looked up: the exchange fails here, as an unreachable
    # one would, and the failure names the host.
    monkeypatch.setattr(DataeraiHttp, "_exchange", unreachable)
    http = DataeraiHttp(config, sleep=lambda seconds: None)
    with pytest.raises(DataeraiError) as excinfo:
        DataeraiCatalog(config, http).relations("fkf-tio2-20260808-01-run-1")
    assert "could not reach" in str(excinfo.value)
    assert token not in str(excinfo.value)
    assert token not in DataeraiHttp(config).host


def test_replacing_for_the_output_cannot_make_the_token(monkeypatch):
    """A character the stream cannot write becomes ``?``, which joins what stood either side."""
    import io
    import sys

    from nimbus.tools import check_catalog

    monkeypatch.setenv(PAT, "a?b")
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
    monkeypatch.setattr(sys, "stdout", stream)
    check_catalog._say("named a₂b")
    stream.flush()
    assert raw.getvalue().decode("cp1252") == "named <the token>\n"


# --- what the instance can make nimbus hold ---------------------------------------------
#
# The fourth review's F2: bounded as a whole, and not only a page at a time.


def _page(items, more=False, cursor=None):
    headers = {"X-Has-More": "true" if more else "false"}
    if cursor:
        headers["X-Next-Cursor"] = cursor
    return Scripted(200, items, headers)


def _uuid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


def test_a_name_past_the_bound_is_kept_to_it_and_not_refused(fake, token):
    """AC-0001-78 (b): a person still needs the ID; 255 characters of a name are kept."""
    from nimbus.catalog.backends.dataerai import MAX_NAME_CHARS

    fat = [{"id": _uuid(n), "name": "A" * 50_000} for n in range(100)]
    fake.script("GET", "/api/projects/", _page(fat))
    projects = DataeraiInstance(_config(fake.url)).projects()
    assert len(projects) == 100
    assert all(len(p.name) == MAX_NAME_CHARS and p.name.endswith("…") for p in projects)


def test_a_page_larger_than_an_answer_may_be_is_refused(fake, token):
    """The review's ``repro.py fat``: 100 items as asked, 31 MiB a page."""
    fat = [{"id": _uuid(n), "name": "A" * 310_000} for n in range(100)]
    fake.script("GET", "/api/projects/", _page(fat, True, "c1"))
    with pytest.raises(DataeraiError, match="over the 8388608"):
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 1


def test_a_name_at_the_bound_is_kept(fake, token):
    from nimbus.catalog.backends.dataerai import MAX_NAME_CHARS

    fake.script("GET", "/api/projects/", _page([{"id": PROJECT, "name": "n" * MAX_NAME_CHARS}]))
    (project,) = DataeraiInstance(_config(fake.url)).projects()
    assert len(project.name) == MAX_NAME_CHARS


def test_a_listing_is_bounded_by_its_items_over_all_its_pages(fake, token, monkeypatch):
    """Past ``MAX_ITEMS`` the listing is cut, and keeps the whole pages before."""
    from nimbus.catalog.backends import dataerai

    monkeypatch.setattr(dataerai, "MAX_ITEMS", 25)
    count = iter(range(10_000))
    original = fake._answer

    def pages(req):
        if req.path == "/api/projects/":
            n = next(count)
            return _page([{"id": _uuid(n * 10 + i), "name": "p"} for i in range(10)],
                         True, f"c{n}")
        return original(req)

    fake._answer = pages
    with pytest.raises(ListingCut, match="more than 25 items") as excinfo:
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 3
    assert len(excinfo.value.places) == 20


def test_a_listing_cut_by_the_operations_time_keeps_what_it_read(fake, token, monkeypatch):
    """AC-0001-76 (a): the listing as a whole is one operation of ten timeouts."""
    clock = [0.0]
    monkeypatch.setattr(dataerai_http.time, "monotonic", lambda: clock[0])
    count = iter(range(10_000))
    original = fake._answer

    def slow(req):
        if req.path == "/api/projects/":
            clock[0] += 0.9  # each page answered 0.9 timeouts after it was asked
            n = next(count)
            return _page([{"id": _uuid(n), "name": f"P{n}"}], True, f"c{n}")
        return original(req)

    fake._answer = slow
    with pytest.raises(ListingCut, match="did not answer in time") as excinfo:
        DataeraiInstance(_config(fake.url, timeout_s=1)).projects()
    assert len(fake.seen) == 12
    assert len(excinfo.value.places) == 12


@pytest.mark.parametrize("item, why", [
    ({"id": "1", "name": "p"}, "ID is not a UUID"),
    ({"id": PROJECT + "x" * 1000, "name": "p"}, "ID is not a UUID"),
    ({"id": PROJECT, "name": "p", "owner_project_id": "o" * 5000}, "owner is not a UUID"),
    ({"id": PROJECT, "name": "p", "access_scope": "d" * 65}, "access_scope is longer"),
])
def test_an_item_is_held_to_what_is_documented_before_any_of_it_is_kept(fake, token, item, why):
    fake.script("GET", "/api/projects/", _page([item]))
    with pytest.raises(DataeraiError, match=why):
        DataeraiInstance(_config(fake.url)).projects()


def test_an_answer_of_more_values_than_nimbus_reads_is_not_parsed(fake, token, monkeypatch):
    """32 MiB of ``{},`` is ten million dictionaries; counted, it is never parsed."""
    monkeypatch.setattr(dataerai_http, "MAX_ANSWER_VALUES", 50)
    parsed = []
    monkeypatch.setattr(dataerai_http.json, "loads", lambda *a, **k: parsed.append(a))
    fake.script("GET", "/api/me/", Scripted(200, b"[" + b"{}," * 60 + b"{}]"))
    with pytest.raises(DataeraiError, match="more than 50 JSON values"):
        _http(fake.url).get("/api/me/")
    assert parsed == []


def test_running_out_of_memory_is_a_refusal_not_a_memory_error(fake, token, monkeypatch):
    def exhausted(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(dataerai_http.json, "loads", exhausted)
    with pytest.raises(DataeraiError, match="ran out of memory") as excinfo:
        _http(fake.url).get("/api/me/")
    assert excinfo.value.__context__ is None


def test_the_check_prints_a_wide_listing_one_line_an_item(fake, monkeypatch, capsys):
    """AC-0001-78 (b): 40 characters of an ID and 120 of a name, each item on one line."""
    fat = [{"id": _uuid(n), "name": "A" * 50_000} for n in range(100)]
    fake.script("GET", "/api/projects/", _page(fat))
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, "--places")
    assert code == 0
    lines = [line for line in out.splitlines() if "AAAA" in line]
    assert len(lines) == 100
    assert all(line.count("A") <= 120 for line in lines)


def test_the_check_prints_what_a_cut_listing_read_and_says_it_is_cut(fake, monkeypatch, capsys):
    """AC-0001-78 (c): a listing without end is printed as far as it went, and called cut."""
    from nimbus.catalog.backends import dataerai

    monkeypatch.setattr(dataerai, "MAX_PAGES", 3)
    count = iter(range(1000))
    original = fake._answer

    def endless(req):
        if req.path == "/api/projects/":
            n = next(count)
            return _page([{"id": _uuid(n), "name": f"Project {n}"}], True, f"c{n}")
        return original(req)

    fake._answer = endless
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, "--places")
    assert code == 1
    assert "not all this token can see" in out
    assert all(f"Project {n}" in out for n in range(3))


# --- the smaller findings of the four reviews ---------------------------------------------


def test_a_paging_header_given_twice_is_not_read_as_its_last(token):
    """The fourth review's F4: ``true`` then ``false`` ended a listing short, in silence."""
    page = json.dumps([{"id": PROJECT, "name": "M"}]).encode()
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"X-Has-More: true\r\nX-Next-Cursor: c1\r\nX-Has-More: false\r\n"
            b"Content-Length: " + str(len(page)).encode() + b"\r\nConnection: close\r\n\r\n" + page)
    with _OneAnswer(head) as server:
        with pytest.raises(DataeraiError, match="X-Has-More"):
            DataeraiInstance(_config(server.url)).projects()
        assert server.connections == 1


def test_a_listing_that_repeats_an_item_is_not_read_as_many(fake, token):
    """The fourth review's F5: one project under a hundred cursors was a hundred projects."""
    count = iter(range(1000))
    original = fake._answer

    def again(req):
        if req.path == "/api/projects/":
            return _page([{"id": PROJECT, "name": "Microscopy"}], True, f"c{next(count)}")
        return original(req)

    fake._answer = again
    with pytest.raises(ListingCut, match="adds nothing new") as excinfo:
        DataeraiInstance(_config(fake.url)).projects()
    assert len(fake.seen) == 2
    assert [p.id for p in excinfo.value.places] == [PROJECT]


def test_an_item_listed_twice_on_one_page_is_counted_once(fake, token):
    fake.script("GET", "/api/projects/", _page([{"id": PROJECT, "name": "M"},
                                                {"id": PROJECT.upper(), "name": "M"}]))
    assert [p.id for p in DataeraiInstance(_config(fake.url)).projects()] == [PROJECT]


@pytest.mark.parametrize("headers, why", [
    ({"X-Has-More": "false", "X-Next-Cursor": "c1"}, "X-Next-Cursor all the same"),
    ({"X-Has-More": "True", "X-Next-Cursor": "c1"}, "X-Has-More"),
    ({"X-Has-More": "true", "X-Next-Cursor": "c" * 3000}, "printable ASCII"),
    ({"X-Has-More": "true", "X-Next-Cursor": "c\u00e91"}, "printable ASCII"),
    ({"X-Has-More": "false", "X-List-Truncated": "yes"}, "X-List-Truncated"),
])
def test_a_page_is_held_to_the_measured_paging_headers(fake, token, headers, why):
    fake.script("GET", "/api/projects/", Scripted(200, [{"id": PROJECT, "name": "M"}], headers))
    with pytest.raises(ListingCut, match=why) as excinfo:
        DataeraiInstance(_config(fake.url)).projects()
    assert excinfo.value.places == []
    assert len(fake.seen) == 1


def test_a_cursor_given_twice_is_not_read_as_either(token):
    """AC-0001-79 (b): two ``X-Next-Cursor`` of different values."""
    page = json.dumps([{"id": PROJECT, "name": "M"}]).encode()
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"X-Has-More: true\r\nX-Next-Cursor: c1\r\nX-Next-Cursor: c9\r\n"
            b"Content-Length: " + str(len(page)).encode() + b"\r\nConnection: close\r\n\r\n" + page)
    with _OneAnswer(head) as server:
        with pytest.raises(DataeraiError, match="X-Next-Cursor more than once"):
            DataeraiInstance(_config(server.url)).projects()
        assert server.connections == 1


@pytest.mark.parametrize("asked", ["0", "Thu, 01 Jan 1970 00:00:00 GMT"])
def test_a_retry_after_of_no_wait_still_waits_the_floor(fake, token, asked):
    """The third review's F6: four requests in a tenth of a second to an instance that is busy."""
    fake.script("GET", "/api/me/",
                Scripted(503, {"detail": "busy"}, {"Retry-After": asked}),
                Scripted(503, {"detail": "busy"}, {"Retry-After": asked}),
                Scripted(200, {"id": "u"}))
    waits = []
    _http(fake.url, waits).get("/api/me/")
    assert waits == [0.5, 1.0]


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), None, "5", True, 301])
def test_a_configuration_built_by_hand_is_held_to_a_wait_a_socket_takes(timeout):
    """The third review's F7: 0 makes every socket non-blocking; None was a TypeError."""
    from nimbus.catalog import CatalogConfigError

    with pytest.raises(CatalogConfigError, match="NIMBUS_CATALOG_DATAERAI_TIMEOUT_S"):
        _http("http://127.0.0.1:9", timeout_s=timeout)


@pytest.mark.parametrize("field, variable", [
    ("dataerai_project", "NIMBUS_CATALOG_DATAERAI_PROJECT"),
    ("dataerai_collection", "NIMBUS_CATALOG_DATAERAI_COLLECTION"),
])
def test_a_place_built_by_hand_is_held_to_a_uuid(field, variable):
    """The third review's F7: ``../../admin`` would have been a path, with the token."""
    from nimbus.catalog import CatalogConfigError

    with pytest.raises(CatalogConfigError, match=variable):
        DataeraiCatalog(_config("http://127.0.0.1:9", **{field: "../../admin"}))


@pytest.mark.parametrize("path", ["/api/projects/../../admin/", "/api/./me/",
                                  "/api//me/", "/api/me\\x/"])
def test_a_path_with_a_dot_or_empty_part_is_not_sent(fake, token, path):
    with pytest.raises(ValueError, match="not an API path"):
        _http(fake.url).get(path)
    assert fake.seen == []


def test_the_system_trust_store_is_not_widened_by_the_environment(monkeypatch, tmp_path):
    """The first review's F10: ``SSL_CERT_FILE`` was a second way to widen trust.

    And ``SSLKEYLOGFILE``, which ``ssl.create_default_context`` honours, would
    write every session's keys, and so the token, to a file.
    """
    import ssl

    empty = tmp_path / "none.pem"
    empty.write_text("")
    keys = tmp_path / "keys.log"
    before = dataerai_http.system_trust().cert_store_stats()
    monkeypatch.setenv("SSL_CERT_FILE", str(empty))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    monkeypatch.setenv("SSLKEYLOGFILE", str(keys))
    context = dataerai_http.system_trust()
    assert context.cert_store_stats() == before
    assert ssl.create_default_context().cert_store_stats() != before, (
        "the environment no longer moves the default context; this test shows nothing")
    assert context.keylog_filename is None
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_the_check_s_help_names_both_catalogues(capsys):
    from nimbus.tools import check_catalog

    with pytest.raises(SystemExit):
        check_catalog.main(["--help"])
    out = capsys.readouterr().out
    assert "Kadi4Mat" in out and "Dataerai" in out


# --- where the token comes from: the variable, or Dataerai's stored sign-in ----------------

#: The token a stand-in stored sign-in gives. Distinctive, so finding it is not chance.
STORED = "stored-sign-in-token-0a1b2c3d4e"


class _Sdk:
    """A stand-in for ``dataerai.rest``: the two functions the measured SDK offers nimbus.

    Measured (second live report of 2026-12-08, D.5): ``resolve_server_url()``
    and ``resolve_token()`` each give a text, or raise ``AuthError`` with no
    sign-in. It gives ``tokens`` one per call, the last repeated, and records
    each call.
    """

    def __init__(self, server, tokens=(STORED,), fail=None):
        self.server = server
        self.tokens = list(tokens)
        self.fail = fail
        self.calls = []

    def resolve_server_url(self, explicit=None):
        self.calls.append("server")
        if self.fail is not None:
            raise self.fail
        return self.server

    def resolve_token(self, explicit=None, *, allow_refresh=True, http_client=None):
        self.calls.append("token")
        if self.fail is not None:
            raise self.fail
        return self.tokens.pop(0) if len(self.tokens) > 1 else self.tokens[0]


@pytest.fixture
def sdk(monkeypatch):
    """Install a stand-in SDK for ``server``; ``NIMBUS_CATALOG_PAT`` unset."""
    from nimbus.catalog.backends import dataerai_signin

    monkeypatch.delenv(PAT, raising=False)

    def install(server, **kwargs):
        stand_in = _Sdk(server, **kwargs)
        monkeypatch.setattr(dataerai_signin, "_sdk_rest", lambda: stand_in)
        return stand_in

    return install


def test_the_variable_is_the_token_and_the_sdk_is_never_asked(monkeypatch):
    from nimbus.catalog.backends import dataerai_signin

    def no_sdk():
        raise AssertionError("the SDK was asked though NIMBUS_CATALOG_PAT is set")

    monkeypatch.setattr(dataerai_signin, "_sdk_rest", no_sdk)
    monkeypatch.setenv(PAT, TOKEN)
    assert dataerai_signin.bearer_token("https://dataerai.example.org") == TOKEN
    assert dataerai_signin.token_source() == dataerai_signin.FROM_VARIABLE


def test_without_the_variable_or_the_extra_both_ways_in_are_named(monkeypatch):
    """The tests keep ``dataerai`` unimportable, as on a control PC without the extra."""
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token, token_source

    monkeypatch.delenv(PAT, raising=False)
    with pytest.raises(SignInError) as excinfo:
        bearer_token("https://dataerai.example.org")
    assert PAT in str(excinfo.value) and "nimbus[dataerai]" in str(excinfo.value)
    assert excinfo.value.__context__ is None
    assert token_source() == "stored sign-in"


@pytest.mark.parametrize("host, stored", [
    ("https://dataerai.example.org", "https://dataerai.example.org"),
    ("https://dataerai.example.org", "https://DataErai.Example.org:443/"),
    ("http://127.0.0.1:18473", "http://127.0.0.1:18473"),
    ("https://[2001:db8::5]", "https://[2001:db8::5]:443"),
])
def test_a_stored_sign_in_for_the_host_gives_its_token(sdk, host, stored):
    """One origin however it is written: case of the name, the scheme's own port, a slash."""
    from nimbus.catalog.backends.dataerai_signin import bearer_token

    stand_in = sdk(stored)
    assert bearer_token(host) == STORED
    assert stand_in.calls == ["server", "token"]


@pytest.mark.parametrize("stored", [
    "http://localhost:18473",            # another name for this machine is another origin
    "http://127.0.0.1:18474",            # another port
    "https://127.0.0.1:18473",           # another scheme
    "http://127.0.0.1:18473/api",        # not an origin at all
    "http://user@127.0.0.1:18473",
    "http://127.0.0.1:notaport",
    "",
])
def test_a_stored_sign_in_for_another_server_is_refused_before_its_token_is_asked(sdk, stored):
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token, origin

    stand_in = sdk(stored)
    with pytest.raises(SignInError) as excinfo:
        bearer_token("http://127.0.0.1:18473")
    text = str(excinfo.value)
    assert "another server" in text and "http://127.0.0.1:18473" in text
    assert "`dataerai auth login --server http://127.0.0.1:18473`" in text
    if origin(stored) is not None:
        assert f"it was made for {stored}," in text
    else:
        # What is no bare origin is never repeated: it may carry a user, a
        # password or a query (the review's B5).
        assert "a server it does not name as an origin" in text
        assert not stored or stored not in text
    assert stand_in.calls == ["server"], "the token of another server's sign-in was asked for"


def test_a_server_the_sdk_gives_that_is_not_text_is_another_server(sdk):
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token

    sdk(["http://127.0.0.1:18473"])
    with pytest.raises(SignInError, match="another server"):
        bearer_token("http://127.0.0.1:18473")


@pytest.mark.parametrize("step", ["server", "token"])
def test_what_the_sdk_says_when_it_fails_is_not_shown(sdk, step):
    """Its error may quote a sign-in; nimbus names its type, in its own words, with no context."""
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token

    class AuthError(Exception):
        pass

    stand_in = sdk("http://127.0.0.1:18473")
    secret = "refresh-token-9f8e7d6c5b4a3"
    if step == "server":
        stand_in.fail = AuthError(f"no sign-in; refresh {secret}")
    else:
        stand_in.resolve_token = lambda *a, **k: (_ for _ in ()).throw(AuthError(secret))
    with pytest.raises(SignInError) as excinfo:
        bearer_token("http://127.0.0.1:18473")
    text = str(excinfo.value)
    assert secret not in text and "AuthError" in text
    assert PAT in text and "dataerai auth login" in text
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None


@pytest.mark.parametrize("token", ["", None, 42])
def test_a_stored_sign_in_that_gives_no_token_is_refused(sdk, token):
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token

    sdk("http://127.0.0.1:18473", tokens=[token])
    with pytest.raises(SignInError, match="no token"):
        bearer_token("http://127.0.0.1:18473")


@pytest.mark.parametrize("given, missing", [
    ("DATAERAI_SERVER", "DATAERAI_TOKEN"),
    ("DATAERAI_TOKEN", "DATAERAI_SERVER"),
])
def test_the_sdk_s_variables_must_pair_a_token_with_its_server(sdk, monkeypatch, given, missing):
    """Measured (D.5b, D.5i): the SDK takes each alone, pairing it with another's sign-in."""
    from nimbus.catalog.backends.dataerai_signin import SignInError, bearer_token

    stand_in = sdk("http://127.0.0.1:18473")
    monkeypatch.setenv(given, "http://127.0.0.1:18473" if given == "DATAERAI_SERVER" else "x" * 20)
    with pytest.raises(SignInError) as excinfo:
        bearer_token("http://127.0.0.1:18473")
    assert given in str(excinfo.value) and missing in str(excinfo.value)
    assert stand_in.calls == []


def test_the_token_is_asked_once_an_operation_and_forgotten_after(fake):
    """A listing of many pages asks once; the next operation asks again; none is kept."""
    fake.add_project("33333333-3333-4333-8333-333333333333", "Spectroscopy")
    fake.add_project("44444444-4444-4444-8444-444444444444", "Tomography")
    given = iter(f"{STORED}-{n}" for n in range(1, 10))
    asked = []
    for n in range(1, 10):
        fake.accept_token(f"{STORED}-{n}")

    def token_for(host):
        asked.append(host)
        return next(given)

    http = DataeraiHttp(_config(fake.url), sleep=lambda s: None, token_for=token_for)
    instance = DataeraiInstance(_config(fake.url), http)

    assert len(instance.projects()) == 3  # two pages
    assert len(asked) == 1
    assert instance.project(PROJECT) is not None
    assert len(asked) == 2
    sent = [s.header("Authorization") for s in fake.seen]
    assert sent == [[f"Bearer {STORED}-1"]] * 2 + [[f"Bearer {STORED}-2"]]
    assert getattr(http._held, "token", None) is None

    http.get("/api/me/")
    http.get("/api/me/")
    assert len(asked) == 4, "outside an operation each request asks"
    with http.operation():
        with http.operation():
            http.get("/api/me/")
        http.get("/api/me/")
    assert len(asked) == 5, "an operation inside another is part of it"


def test_what_an_operation_hands_back_is_searched_for_its_stored_token(fake):
    """The token is forgotten when the operation ends, so a name is made safe before then."""
    fake.accept_token(STORED)
    fake.user["name"] = f"Bearer {STORED}"
    fake.add_project(PROJECT, f"{STORED[:6]}\x1b[0m{STORED[6:]}")
    fake.add_collection(COLLECTION, f"{STORED[:4]}​{STORED[4:]}", PROJECT, None)
    http = DataeraiHttp(_config(fake.url), token_for=lambda host: STORED)
    instance = DataeraiInstance(_config(fake.url), http)

    names = [instance.me().name, instance.project(PROJECT).name,
             instance.collection(COLLECTION).name,
             *(p.name for p in instance.projects()),
             *(c.name for c in instance.collections_of(PROJECT))]
    assert all(STORED not in name and "<the token>" in name for name in names), names


def test_a_collection_s_parent_is_kept_and_held_to_a_uuid(fake, token):
    child = "55555555-5555-4555-8555-555555555555"
    fake.add_collection(child, "fkf-tio2-20260808-01", PROJECT, COLLECTION.upper())
    places = {p.id: p for p in DataeraiInstance(_config(fake.url)).collections_of(PROJECT)}
    assert places[COLLECTION].parent is None
    assert places[child].parent == COLLECTION

    fake.collections[child]["parent_id"] = "../../admin"
    with pytest.raises(DataeraiError, match="parent is not a UUID"):
        DataeraiInstance(_config(fake.url)).collections_of(PROJECT)


# --- the check, signed in either way, and what it says of the parent ------------------------


def test_the_check_signs_in_with_a_stored_sign_in_and_says_so(fake, sdk, monkeypatch, capsys):
    tokens = [f"{STORED}-{n}" for n in range(1, 5)]
    for t in tokens:
        fake.accept_token(t)
    stand_in = sdk(fake.url, tokens=tokens)
    _env(monkeypatch, fake.url, **{PAT: None})
    code, out = _check(capsys)
    assert code == 0, out
    assert "stored sign-in" in out and "dataerai auth login" in out
    assert stand_in.calls.count("token") == 3, "the token, the project, the collection"
    assert len({tuple(s.header("Authorization")) for s in fake.seen}) == 3
    assert not any(t in out for t in tokens)


def test_a_refused_stored_sign_in_says_how_to_sign_in_again(fake, sdk, monkeypatch, capsys):
    sdk(fake.url)  # a token the double does not accept
    _env(monkeypatch, fake.url, **{PAT: None})
    code, out = _check(capsys)
    assert code == 1
    assert "refused or has expired" in out and "dataerai auth login" in out
    assert STORED not in out


def test_a_stored_sign_in_for_another_server_fails_the_check_sending_nothing(
        fake, sdk, monkeypatch, capsys):
    sdk("https://dataerai.example.org")
    _env(monkeypatch, fake.url, **{PAT: None})
    code, out = _check(capsys)
    assert code == 1 and "another server" in out
    assert fake.url in out and "https://dataerai.example.org" in out
    assert fake.seen == []


def test_the_check_says_the_collection_is_the_parent_and_where_samples_go(
        fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url)
    code, out = _check(capsys)
    assert code == 0, out
    line = next(line for line in out.splitlines() if "TEM runs" in line)
    assert "parent" in line
    assert "sample's first deposit" in out
    assert f"from {PAT}" in out


def _family(fake):
    """``COLLECTION`` with two samples' collections under it, one with a child of its own,
    and one more collection of the project at the top level."""
    ids = {name: f"{n}{n}{n}{n}{n}{n}{n}{n}-{n}{n}{n}{n}-4{n}{n}{n}-8{n}{n}{n}-{n * 12}"
           for n, name in zip("5678", ("sample-a", "sample-b", "inner", "calibrations"))}
    fake.add_collection(ids["sample-a"], "fkf-tio2-20260808-01", PROJECT, COLLECTION)
    fake.add_collection(ids["sample-b"], "fkf-sto-20260809-01", PROJECT, COLLECTION)
    fake.add_collection(ids["inner"], "inner-folder", PROJECT, ids["sample-b"])
    fake.add_collection(ids["calibrations"], "Calibrations", PROJECT, None)
    return ids


def test_places_without_a_parent_set_says_where_each_collection_lies(fake, monkeypatch, capsys):
    ids = _family(fake)
    _env(monkeypatch, fake.url, NIMBUS_CATALOG_DATAERAI_COLLECTION=None)
    code, out = _check(capsys, "--places")
    assert code == 0, out
    lines = {key: next(line for line in out.splitlines() if value in line)
             for key, value in [*ids.items(), ("parent", COLLECTION)]}
    assert "under TEM runs" in lines["sample-a"] and "under TEM runs" in lines["sample-b"]
    assert "under fkf-sto-20260809-01" in lines["inner"]
    assert "top level" in lines["parent"] and "top level" in lines["calibrations"]


def test_places_with_the_parent_set_counts_what_lies_under_it_and_lists_none(
        fake, monkeypatch, capsys):
    ids = _family(fake)
    _env(monkeypatch, fake.url)
    code, out = _check(capsys, "--places")
    assert code == 0, out
    line = next(line for line in out.splitlines() if COLLECTION in line)
    assert "the parent in use" in line and "3 collection(s) under it" in line
    for key in ("sample-a", "sample-b", "inner"):
        assert ids[key] not in out
    assert ids["calibrations"] in out


def test_places_says_when_the_parent_set_is_not_the_project_s(fake, monkeypatch, capsys):
    _env(monkeypatch, fake.url,
         NIMBUS_CATALOG_DATAERAI_COLLECTION="99999999-9999-4999-8999-999999999999")
    code, out = _check(capsys, "--places")
    assert code == 0, out
    assert "is not among them" in out


def test_a_circle_of_parents_ends():
    from nimbus.tools.check_catalog import _under

    parents = {"a": "b", "b": "a", "c": "a"}
    assert _under("c", parents, "a")
    assert not _under("a", parents, "z")


# --- S-0001-11: time as a whole, the handshake, a cut answer ------------------------------


def test_a_retry_after_longer_than_the_operation_has_left_fails_at_once(fake, token):
    """AC-0001-76 (d): at a timeout of 1 the operation has 10 s, and 30 s is not waited for."""
    fake.script("GET", "/api/me/", Scripted(503, {"detail": "busy"}, {"Retry-After": "30"}))
    waits = []
    with pytest.raises(DataeraiError, match="longer than the .* this operation has left"):
        _http(fake.url, waits, timeout_s=1).get("/api/me/")
    assert len(fake.seen) == 1 and waits == []


def test_a_retry_after_the_operation_has_time_for_is_waited(fake, token):
    """At the default timeout 30 s is within the operation's 300, and under the 60 s cap."""
    fake.script("GET", "/api/me/",
                Scripted(503, {"detail": "busy"}, {"Retry-After": "30"}),
                Scripted(200, {"id": "u"}))
    waits = []
    assert _http(fake.url, waits, timeout_s=30).get("/api/me/").body == {"id": "u"}
    assert waits == [30.0]


def test_a_backoff_longer_than_the_operation_has_left_fails_rather_than_waits(
        fake, token, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(dataerai_http.time, "monotonic", lambda: clock[0])

    def busy(req):
        clock[0] += 9.6  # the operation has 10 s; the first wait is at least 0.5 s
        return Scripted(503, {"detail": "busy"})

    fake._answer = busy
    waits = []
    with pytest.raises(DataeraiError, match="did not answer in time .* took too long"):
        _http(fake.url, waits, timeout_s=1).get("/api/me/")
    assert len(fake.seen) == 1 and waits == []


def test_an_operation_spent_sends_nothing_more(fake, token, monkeypatch):
    """Inside one operation, a request made after its time is spent is not sent."""
    clock = [0.0]
    monkeypatch.setattr(dataerai_http.time, "monotonic", lambda: clock[0])
    http = _http(fake.url, timeout_s=1)
    with http.operation():
        http.get("/api/me/")
        clock[0] = 10.5
        with pytest.raises(DataeraiError, match="did not answer in time"):
            http.get("/api/me/")
    assert len(fake.seen) == 1


def test_a_handshake_given_a_byte_at_a_time_is_cut_at_the_timeout(token):
    """AC-0001-75: TLS that never finishes is given one timeout per connection, four tries."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()
    connections = []

    def dribble(conn):
        # A handshake record's header announcing 16 KiB, then its bytes one
        # at a time: never an error, and never done.
        with conn:
            try:
                conn.sendall(b"\x16\x03\x03\x40\x00")
                while not stop.is_set():
                    conn.sendall(b"\x00")
                    stop.wait(0.05)
            except OSError:
                return

    def accept():
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            connections.append(conn)
            threading.Thread(target=dribble, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    port = listener.getsockname()[1]
    config = _config(f"https://127.0.0.1:{port}", timeout_s=0.5)
    http = DataeraiHttp(config, sleep=lambda s: None)
    http._tls = dataerai_http._client_context()  # trusts nothing: the handshake never ends anyway
    raised = []

    def ask():
        try:
            http.get("/api/me/")
        except Exception as exc:  # noqa: BLE001 - judged below
            raised.append(exc)

    # In a thread of its own, so that a build which does not bound the
    # handshake fails here rather than holding the suite for ever.
    asking = threading.Thread(target=ask, daemon=True)
    started = time.monotonic()
    try:
        asking.start()
        asking.join(10)
    finally:
        stop.set()
        listener.close()
    assert not asking.is_alive(), "the handshake was not cut"
    assert time.monotonic() - started < 4 * 0.5 + 1.5
    assert len(raised) == 1 and isinstance(raised[0], DataeraiError), raised
    assert "did not answer in time" in str(raised[0])
    assert len(connections) == 4


def test_an_answer_cut_short_of_its_length_is_said_not_to_be_documented(token):
    """AC-0001-79 (f): 25 bytes of whole JSON where 4000 were announced."""
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4000\r\n"
            b"Connection: close\r\n\r\n" + b'{"email":"a@example.org"}')
    with _OneAnswer(head) as server:
        with pytest.raises(DataeraiError, match="cut short .* not what the API documents"):
            _http(server.url).get("/api/me/")
        assert server.connections == 1


# --- a record: created where it belongs, found by its identifier, read back ----------------


IDENT = "fkf-tio2-20260808-01-run-1"
SAMPLE_ID = "fkf-tio2-20260808-01"
ASSET = "5e1f0a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b"
CHILD = "4a3b2c1d-0e9f-4a8b-9c7d-6e5f4a3b2c1d"
#: A second asset: of another record, or a second of one identifier.
OTHER = "6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c"
ASSETS = "/api/assets/"
TREE = f"/api/collections/{COLLECTION}/folder-tree/"


def _record(**changes):
    from nimbus.catalog import CatalogRecord

    fields = dict(identifier=IDENT, title="T", record_type="experiment",
                  extras={"optics.defocus": {"value": 1.5e-07, "unit": "m"}},
                  tags=["nimbus"], sample_id=SAMPLE_ID)
    fields.update(changes)
    return CatalogRecord(**fields)


def _asset(record=None, **fields):
    """An asset as the instance answers it (first live report of 2026-12-08, item 3.1, in part)."""
    record = record or _record()
    asset = {"id": ASSET, "title": record.identifier, "alias": record.identifier,
             "description": record.title, "record_type": record.record_type,
             "tags": list(record.tags), "owner_type": "project", "owner_id": PROJECT,
             "metadata": document(record), "updated_at": "2026-12-08T11:29:06.683603-06:00"}
    asset.update(fields)
    return asset


def _asset_page(*assets, more=False):
    """A page of the asset listing, with the paging headers it always gives (measured)."""
    headers = {"X-Page-Limit": "100", "X-Has-More": "true" if more else "false"}
    if more:
        headers["X-Next-Cursor"] = "ct1:b2Zmc2V0OjEwMA=="
    return Scripted(200, list(assets), headers)


def _tree_answer(path=SAMPLE_ID, collection=CHILD):
    return Scripted(200, {"items": [{"path": path, "collection_id": collection, "created": True}],
                          "created_count": 1, "reused_count": 0})


def _sent(fake):
    return [(s.method, s.path) for s in fake.seen]


def test_a_new_record_is_made_in_its_samples_collection_and_looked_up_again(fake, token):
    """The lookup, the folder-tree call, one create, the lookup again: and no ID of nimbus's."""
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset()))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset()))

    assert DataeraiCatalog(_config(fake.url)).upsert(_record()) == IDENT

    assert _sent(fake) == [("GET", ASSETS), ("POST", TREE), ("POST", ASSETS), ("GET", ASSETS)]
    lookup = fake.seen[0].query
    assert lookup == {"owner_type": ["project"], "owner_id": [PROJECT], "title": [IDENT],
                      "limit": ["100"]}
    assert json.loads(fake.seen[1].body) == {"paths": [SAMPLE_ID]}
    body = json.loads(fake.seen[2].body)
    assert "client_asset_id" not in body
    assert body["collection_id"] == CHILD and body["owner_id"] == PROJECT
    assert (body["title"], body["alias"], body["description"]) == (IDENT, IDENT, "T")
    assert body["metadata"] == document(_record())


def test_a_record_of_no_sample_is_made_in_the_parent_and_places_nothing(fake, token):
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset(_record(sample_id=None))))
    fake.script("POST", ASSETS, Scripted(201, _asset(_record(sample_id=None))))
    DataeraiCatalog(_config(fake.url)).upsert(_record(sample_id=None))
    assert ("POST", TREE) not in _sent(fake)
    assert json.loads(fake.seen[1].body)["collection_id"] == COLLECTION


def test_a_record_the_instance_holds_already_is_not_written_again(fake, token):
    """A tag the instance normalised, a float it gave back as an integer: still the same record."""
    record = _record(tags=["nimbus", "in  situ"], extras={"n.big": {"value": 1e20}})
    held = _asset(record, tags=["nimbus", "in situ", "reviewed"])
    held["metadata"]["n"]["big"]["value"] = 10**20
    fake.script("GET", ASSETS, _asset_page(held))
    assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    assert _sent(fake) == [("GET", ASSETS)]


def test_a_record_whose_title_alone_differs_is_written_by_one_patch_and_no_metadata(
        fake, token):
    """The description is a field, not the metadata: one ``PATCH`` of it, and nothing locked."""
    record = _record()
    fake.script("GET", ASSETS, _asset_page(_asset(record, description="old")))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(record)))
    assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path())]
    assert json.loads(fake.seen[1].body) == {"description": "T"}


def test_an_asset_a_person_made_is_never_written_to(fake, token):
    """Q21: replacing a person's metadata whole, unattended, is the step that cannot be undone."""
    fake.script("GET", ASSETS, _asset_page(_asset(metadata={"note": "keep"})))
    with pytest.raises(ValueError, match=f"{ASSET}.*not written by nimbus"):
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    assert _sent(fake) == [("GET", ASSETS)]


def test_a_create_answered_200_is_the_asset_the_instance_held_and_wrote_nothing_to(fake, token):
    """Measured: 200 with the asset it already held of that title, owner and collection."""
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(200, _asset()))
    assert DataeraiCatalog(_config(fake.url)).upsert(_record()) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("POST", TREE), ("POST", ASSETS)]


@pytest.mark.parametrize("answer, says", [
    (_asset(metadata={**document(_record()), "extra": 1}), "metadata.extra"),
    (_asset(description="other"), "description"),
    (_asset(tags=[]), "tags"),
    (_asset(owner_id="0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02"), "another project"),
])
def test_a_create_whose_answer_does_not_hold_what_was_sent_fails(fake, token, answer, says):
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, answer))
    with pytest.raises(DataeraiError, match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    assert _sent(fake) == [("GET", ASSETS), ("POST", TREE), ("POST", ASSETS)]


@pytest.mark.parametrize("after, says", [
    (_asset_page(), "does not find it"),
    (_asset_page(_asset(id="6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c")), "finds another"),
    (_asset_page(_asset(), _asset(id="6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c")), "several"),
])
def test_the_lookup_after_a_create_must_find_the_asset_made_and_only_it(fake, token, after, says):
    fake.script("GET", ASSETS, _asset_page(), after)
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset()))
    with pytest.raises(DataeraiError, match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    assert [m for m, _ in _sent(fake)].count("POST") == 2


def test_several_assets_of_one_identifier_are_named_and_never_chosen_between(fake, token):
    other = "6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c"
    fake.script("GET", ASSETS, _asset_page(_asset(), _asset(id=other.upper())))
    backend = DataeraiCatalog(_config(fake.url))
    for call in (lambda: backend.get(IDENT), lambda: backend.upsert(_record())):
        with pytest.raises(DataeraiError) as excinfo:
            call()
        assert IDENT in str(excinfo.value) and ASSET in str(excinfo.value)
        assert other in str(excinfo.value) and "rename or remove" in str(excinfo.value)
    assert {m for m, _ in _sent(fake)} == {"GET"}


def test_the_same_asset_listed_twice_is_one_asset(fake, token):
    fake.script("GET", ASSETS, _asset_page(_asset(), _asset(id=ASSET.upper())))
    fake.script("GET", f"/api/assets/{ASSET}/relationships/", Scripted(200, []))
    assert DataeraiCatalog(_config(fake.url)).get(IDENT).identifier == IDENT


def test_an_asset_that_names_another_record_is_neither_read_nor_written(fake, token):
    metadata = dict(document(_record()), nimbus_identifier=f"{SAMPLE_ID}-run-9")
    fake.script("GET", ASSETS, _asset_page(_asset(metadata=metadata)))
    backend = DataeraiCatalog(_config(fake.url))
    for call in (lambda: backend.get(IDENT), lambda: backend.upsert(_record())):
        with pytest.raises(DataeraiError, match="nimbus_identifier"):
            call()
    assert {m for m, _ in _sent(fake)} == {"GET"}


def test_get_reads_the_record_and_its_links_and_says_what_it_could_not_believe(fake, token):
    """An outgoing edge to an asset that is no record is warned of, never dropped unsaid."""
    fake.script("GET", ASSETS, _asset_page(_asset()))
    fake.script("GET", f"/api/assets/{ASSET}/relationships/", Scripted(200, [
        {"id": CHILD, "type": "parent", "direction": "outgoing",
         "related_asset": {"id": OTHER, "title": "TiO2 lamella", "alias": "x"}},
        {"id": CHILD, "type": "parent", "direction": "incoming",
         "related_asset": {"id": OTHER, "title": "y", "alias": "y"}}]))
    with pytest.warns(RuntimeWarning, match="1 outgoing relationship"):
        got = DataeraiCatalog(_config(fake.url)).get(IDENT)
    assert (got.title, got.extras, got.links) == ("T", _record().extras, [])
    assert _sent(fake) == [("GET", ASSETS), ("GET", f"/api/assets/{ASSET}/relationships/")]


@pytest.mark.parametrize("value", [1, None, ASSET.upper(), "a b", "x" * 51, f"{IDENT}\n"])
def test_get_of_what_is_not_an_identifier_is_none_and_sends_nothing(fake, token, value):
    assert DataeraiCatalog(_config(fake.url)).get(value) is None
    assert fake.seen == []


def test_a_refused_token_at_the_lookup_names_where_the_token_comes_from(fake, token):
    fake.token = "another-token"
    with pytest.raises(DataeraiError, match=f"401.*refused or has expired.*{PAT}"):
        DataeraiCatalog(_config(fake.url)).get(IDENT)


@pytest.mark.parametrize("answer, says", [
    (Scripted(403, {"detail": "Token does not have the required scope."}),
     "may not add a collection.*NIMBUS_CATALOG_DATAERAI_COLLECTION.*required scope"),
    (Scripted(404, {"detail": "Not found."}),
     "NIMBUS_CATALOG_DATAERAI_COLLECTION was not found, or is not visible"),
    (_tree_answer(path="fkf-tio2-20260808-99"), "no item for the path"),
    (_tree_answer(collection="../../admin"), "not a UUID"),
    (Scripted(200, {"items": "x"}), "no list of items"),
])
def test_a_sample_collection_that_cannot_be_had_puts_the_run_nowhere(fake, token, answer, says):
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, answer)
    with pytest.raises(DataeraiError, match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    assert ("POST", ASSETS) not in _sent(fake)


def test_a_record_too_large_for_the_instance_is_refused_before_the_lookup(fake, token):
    record = _record(extras={"notes": {"value": "n" * 3_000_000}})
    with pytest.raises(ValueError, match=r"\d+ bytes, over the limit of 2621440 bytes"):
        DataeraiCatalog(_config(fake.url)).upsert(record)
    assert fake.seen == []


# --- the record's type, and text the instance cannot store ------------------------------


def _patch_path(asset=ASSET):
    return f"/api/assets/{asset}/"


def _refused_type(value):
    """How an instance refuses a type outside its list (first live report of 2026-12-08, item 3)."""
    return Scripted(400, {"record_type": [f'"{value}" is not a valid choice.']})


def test_the_asset_type_goes_by_the_rule_and_the_record_keeps_its_own(fake, token):
    record = _record(experiment="eds_map")
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset(record, record_type="eds")))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset(record, record_type="eds")))
    assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    body = json.loads(fake.seen[2].body)
    assert body["record_type"] == "eds"
    assert body["metadata"]["nimbus_record"]["record_type"] == "experiment"


def test_an_instance_without_the_nine_types_takes_the_record_as_measurement(fake, token):
    """Q16: the create is sent once more with ``measurement``, and a warning says why."""
    record = _record(experiment="saed")
    held = _asset(record, record_type="measurement")
    fake.script("GET", ASSETS, _asset_page(), _asset_page(held))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, _refused_type("electron_diffraction"), Scripted(201, held))
    with pytest.warns(RuntimeWarning, match="does not have the electron-microscopy record "
                      "types.*'electron_diffraction'.*'measurement'"):
        assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    creates = [json.loads(s.body) for s in fake.seen if (s.method, s.path) == ("POST", ASSETS)]
    assert [c["record_type"] for c in creates] == ["electron_diffraction", "measurement"]
    assert {k: v for k, v in creates[0].items() if k != "record_type"} == \
        {k: v for k, v in creates[1].items() if k != "record_type"}


@pytest.mark.parametrize("record, refusal", [
    (_record(experiment="saed"), Scripted(400, {"title": ["This field may not be blank."]})),
    (_record(experiment="saed"), Scripted(400, {"detail": "record_type"})),
    (_record(record_type="dataset"), _refused_type("dataset")),
])
def test_only_a_refusal_of_one_of_the_nine_by_record_type_is_sent_again(
        fake, token, record, refusal):
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, refusal)
    with pytest.raises(DataeraiError, match="400"):
        DataeraiCatalog(_config(fake.url)).upsert(record)
    assert _sent(fake).count(("POST", ASSETS)) == 1


def test_the_fallback_refused_too_is_not_sent_a_third_time(fake, token):
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, _refused_type("eds"), _refused_type("measurement"))
    with pytest.warns(RuntimeWarning), pytest.raises(DataeraiError, match="400"):
        DataeraiCatalog(_config(fake.url)).upsert(_record(experiment="point_eds"))
    assert _sent(fake).count(("POST", ASSETS)) == 2


def test_an_asset_held_as_measurement_takes_the_finer_type_by_one_patch(fake, token):
    record = _record(experiment="tilt_series")
    fake.script("GET", ASSETS, _asset_page(_asset(record, record_type="measurement")))
    fake.script("PATCH", _patch_path(),
                Scripted(200, _asset(record, record_type="electron_tomography")))
    assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path())]
    assert json.loads(fake.seen[1].body) == {"record_type": "electron_tomography"}


def test_an_asset_held_as_measurement_stays_so_where_the_instance_still_lacks_the_types(
        fake, token):
    record = _record(experiment="tilt_series")
    fake.script("GET", ASSETS, _asset_page(_asset(record, record_type="measurement")))
    fake.script("PATCH", _patch_path(), _refused_type("electron_tomography"))
    with pytest.warns(RuntimeWarning, match="keeps the type 'measurement'"):
        assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path())]


def test_a_type_a_person_changed_is_written_back_or_as_measurement(fake, token):
    record = _record(experiment="particle_loop")
    fake.script("GET", ASSETS, _asset_page(_asset(record, record_type="imaging")))
    fake.script("PATCH", _patch_path(), _refused_type("electron_microscopy"),
                Scripted(200, _asset(record, record_type="measurement")))
    with pytest.warns(RuntimeWarning, match="written as 'measurement'"):
        assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    patches = [json.loads(s.body) for s in fake.seen if s.method == "PATCH"]
    assert patches == [{"record_type": "electron_microscopy"}, {"record_type": "measurement"}]


@pytest.mark.parametrize("answer, says", [
    (_asset(record_type="imaging"), "differs in record_type"),
    (_asset(id="6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c", record_type="experiment"),
     "another asset"),
])
def test_the_answer_to_the_patch_must_hold_the_type_written(fake, token, answer, says):
    fake.script("GET", ASSETS, _asset_page(_asset(record_type="measurement")))
    fake.script("PATCH", _patch_path(), Scripted(200, answer))
    with pytest.raises(DataeraiError, match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_record())


def test_a_type_that_differs_with_another_field_goes_in_the_same_patch(fake, token):
    record = _record()
    fake.script("GET", ASSETS, _asset_page(_asset(record_type="measurement", description="old")))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(record)))
    assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path())]
    assert json.loads(fake.seen[1].body) == {"description": "T", "record_type": "experiment"}


def test_the_other_fields_are_written_where_the_asset_keeps_measurement(fake, token):
    """An instance still without the nine types: the type is left, the description still written."""
    record = _record(experiment="saed")
    fake.script("GET", ASSETS, _asset_page(_asset(record, record_type="measurement",
                                                  description="old")))
    fake.script("PATCH", _patch_path(), _refused_type("electron_diffraction"),
                Scripted(200, _asset(record, record_type="measurement")))
    with pytest.warns(RuntimeWarning, match="keeps the type 'measurement'"):
        assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    patches = [json.loads(s.body) for s in fake.seen if s.method == "PATCH"]
    assert patches == [{"description": "T", "record_type": "electron_diffraction"},
                       {"description": "T"}]


def test_text_the_instance_cannot_store_is_written_with_ufffd_and_said(fake, token):
    """Q17: the run deposits; the warning names where, ten at most, and counts them all."""
    extras = {f"k{n:02d}": {"value": f"a\x00{n}"} for n in range(12)}
    extras["s"] = {"value": ["p\ud800q", 1]}
    record = _record(title="T\x00", extras=extras)
    written, _ = replaced(record)
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset(written)))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset(written)))
    with pytest.warns(RuntimeWarning) as caught:
        assert DataeraiCatalog(_config(fake.url)).upsert(record) == IDENT
    said = " ".join(str(w.message) for w in caught)
    assert "14 field(s)" in said and "'title'" in said and "'k08'" in said
    assert "'k09'" not in said and "'s'" not in said
    body = json.loads(fake.seen[2].body)
    assert body["description"] == "T�"
    assert body["metadata"]["k00"] == {"value": "a�0"}
    assert body["metadata"]["s"] == {"value": ["p�q", 1]}
    assert b"\\u0000" not in fake.seen[2].body and b"\x00" not in fake.seen[2].body
    assert record.extras["k00"] == {"value": "a\x000"}


def test_a_key_holding_u0000_is_still_refused_and_nothing_is_sent(fake, token):
    with pytest.raises(ValueError, match="U\\+0000"):
        DataeraiCatalog(_config(fake.url)).upsert(
            _record(extras={"x": {"value": {"a\x00": "b\x00"}}}))
    assert fake.seen == []


# --- a record written again, under the metadata lock -------------------------------------

STAMP = "2026-12-08T11:29:06.683603-06:00"
LATER = "2026-12-08T11:29:07.000001-06:00"
MERGE = f"/api/assets/{ASSET}/merge-metadata/"
STALE = Scripted(409, {"detail": "Record changed since review. Reload it and review your "
                                 "metadata again."})


def _revised():
    return _record(title="revised", extras={"instrument.name": {"value": "revised"}})


def test_a_record_written_again_sends_the_metadata_under_the_lock_then_one_patch(fake, token):
    """The stamp as read, character for character; the document whole; the fields after it."""
    old, new = _record(), _revised()
    fake.script("GET", ASSETS, _asset_page(_asset(old)))
    fake.script("POST", MERGE, Scripted(200, _asset(old, metadata=document(new))))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(new)))

    assert DataeraiCatalog(_config(fake.url)).upsert(new) == IDENT

    assert _sent(fake) == [("GET", ASSETS), ("POST", MERGE), ("PATCH", _patch_path())]
    merge = json.loads(fake.seen[1].body)
    assert merge == {"mode": "replace", "expected_updated_at": STAMP, "metadata": document(new)}
    assert json.loads(fake.seen[2].body) == {"description": "revised"}


def test_the_payload_keys_of_the_asset_are_carried_and_a_persons_key_is_not(fake, token):
    """The document is the record's; what was uploaded or referenced is the asset's, and stays."""
    held = _asset(_record())
    held["metadata"]["nimbus_external_payloads"] = [{"uri": "s3://b/x.nxs"}]
    held["metadata"]["nimbus_payloads"] = [{"filename": "a.nxs", "size_bytes": 1}]
    held["metadata"]["note"] = "a person's"
    expected = {**document(_revised()),
                "nimbus_external_payloads": [{"uri": "s3://b/x.nxs"}],
                "nimbus_payloads": [{"filename": "a.nxs", "size_bytes": 1}]}
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("POST", MERGE, Scripted(200, _asset(_record(), metadata=expected)))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(_revised())))
    DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert json.loads(fake.seen[1].body)["metadata"] == expected


def test_a_conflict_reads_the_asset_again_and_writes_over_what_it_holds_now(fake, token):
    """A 409 is news: the asset is read by its ID and the write made with the new stamp."""
    old, new = _record(), _revised()
    now = _asset(old, updated_at=LATER)
    now["metadata"]["nimbus_external_payloads"] = [{"uri": "s3://b/added.nxs"}]
    fake.script("GET", ASSETS, _asset_page(_asset(old)))
    fake.script("GET", _patch_path(), Scripted(200, now))
    fake.script("POST", MERGE, STALE, Scripted(200, _asset(old, metadata={
        **document(new), "nimbus_external_payloads": [{"uri": "s3://b/added.nxs"}]})))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(new)))

    assert DataeraiCatalog(_config(fake.url)).upsert(new) == IDENT

    assert _sent(fake) == [("GET", ASSETS), ("POST", MERGE), ("GET", _patch_path()),
                           ("POST", MERGE), ("PATCH", _patch_path())]
    second = json.loads(fake.seen[3].body)
    assert second["expected_updated_at"] == LATER
    assert second["metadata"]["nimbus_external_payloads"] == [{"uri": "s3://b/added.nxs"}]


def test_an_asset_that_keeps_changing_fails_after_three_writes_and_patches_nothing(
        fake, token):
    fake.script("GET", ASSETS, _asset_page(_asset(_record())))
    fake.script("GET", _patch_path(), Scripted(200, _asset(_record(), updated_at=LATER)))
    fake.script("POST", MERGE, STALE)
    with pytest.raises(DataeraiError, match="keeps changing.*3 writes.*409") as raised:
        DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert raised.value.status == 409
    assert _sent(fake).count(("POST", MERGE)) == 3
    assert _sent(fake).count(("GET", _patch_path())) == 2
    assert ("PATCH", _patch_path()) not in _sent(fake)


@pytest.mark.parametrize("now, says", [
    (Scripted(404, {"detail": "Not found."}), "404.*read again"),
    (Scripted(200, _asset(_record(), metadata={"note": "by hand"})), "not written by nimbus"),
    (Scripted(200, _asset(_record(), metadata=document(_record(identifier="other-run")))),
     "names another record"),
    (Scripted(200, _asset(_record(), title="renamed")), "another asset"),
])
def test_an_asset_read_again_after_a_conflict_is_believed_only_as_the_record(
        fake, token, now, says):
    """Read again, it must still be nimbus's asset of this record; else nothing more is written."""
    fake.script("GET", ASSETS, _asset_page(_asset(_record())))
    fake.script("GET", _patch_path(), now)
    fake.script("POST", MERGE, STALE)
    with pytest.raises((DataeraiError, ValueError), match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert _sent(fake).count(("POST", MERGE)) == 1
    assert ("PATCH", _patch_path()) not in _sent(fake)


@pytest.mark.parametrize("stamp", [None, "", 20261208, "x" * 65, "2026-12-08\n11:29"])
def test_a_stamp_that_cannot_be_sent_back_as_given_writes_nothing(fake, token, stamp):
    fake.script("GET", ASSETS, _asset_page(_asset(_record(), updated_at=stamp)))
    with pytest.raises(DataeraiError, match="updated_at"):
        DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert _sent(fake) == [("GET", ASSETS)]


def test_a_merge_answered_without_metadata_is_checked_by_one_read(fake, token):
    """An answer that does not show what was stored is not believed on its word."""
    altered = document(_revised())
    altered["instrument"]["name"]["value"] = "other"
    answer = _asset(_record())
    del answer["metadata"]
    fake.script("GET", ASSETS, _asset_page(_asset(_record())))
    fake.script("POST", MERGE, Scripted(200, answer))
    fake.script("GET", _patch_path(), Scripted(200, _asset(_record(), metadata=altered)))
    with pytest.raises(DataeraiError, match="does not hold what was sent.*"
                       "metadata.instrument.name"):
        DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert _sent(fake).count(("GET", _patch_path())) == 1
    assert ("PATCH", _patch_path()) not in _sent(fake)


@pytest.mark.parametrize("answer, says", [
    (Scripted(200, _asset(_record(), id="6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c")), "another asset"),
    (Scripted(200, _asset(_record(), metadata=[])), "metadata is not a JSON object"),
    (Scripted(404, {"detail": "Not found."}), "404"),
    (Scripted(202, _asset(_revised())), "202, where 200"),
])
def test_the_answer_to_a_merge_must_be_the_asset_holding_what_was_sent(
        fake, token, answer, says):
    fake.script("GET", ASSETS, _asset_page(_asset(_record())))
    fake.script("POST", MERGE, answer)
    with pytest.raises(DataeraiError, match=says):
        DataeraiCatalog(_config(fake.url)).upsert(_revised())
    assert ("PATCH", _patch_path()) not in _sent(fake)


def test_a_patch_that_fails_after_the_metadata_says_so_and_a_repeat_finishes(fake, token):
    new = _revised()
    fake.script("GET", ASSETS, _asset_page(_asset(_record())))
    fake.script("POST", MERGE, Scripted(200, _asset(_record(), metadata=document(new))))
    fake.script("PATCH", _patch_path(), Scripted(500, b"Internal Server Error",
                                                 {"Content-Type": "text/plain"}))
    with pytest.raises(DataeraiError, match="500.*metadata of .* was written, and not "
                       "its description") as raised:
        DataeraiCatalog(_config(fake.url)).upsert(new)
    assert raised.value.status == 500

    fake.seen.clear()
    fake.script("GET", ASSETS, _asset_page(_asset(_record(), metadata=document(new))))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(new)))
    assert DataeraiCatalog(_config(fake.url)).upsert(new) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path())]


def test_tags_are_patched_whole_keeping_a_persons_and_dropping_what_nimbus_no_longer_writes(
        fake, token):
    first = _record(tags=["nimbus", "incomplete", "in  situ"])
    held = _asset(first, tags=["nimbus", "incomplete", "in situ", "reviewed"])
    again = _record(tags=["nimbus", "in  situ"])
    after = _asset(first, tags=["nimbus", "in situ", "reviewed"], updated_at=LATER)
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("PATCH", _patch_path(), Scripted(200, after))
    fake.script("GET", _patch_path(), Scripted(200, after))
    fake.script("POST", MERGE, Scripted(200, _asset(again, metadata=document(again),
                                                    tags=after["tags"])))
    assert DataeraiCatalog(_config(fake.url)).upsert(again) == IDENT
    # The tag nimbus dropped goes before the metadata forgets it was nimbus's
    # (the review's B1), and the metadata is then written over the asset as
    # read after that PATCH, with the stamp the PATCH left.
    assert _sent(fake) == [("GET", ASSETS), ("PATCH", _patch_path()), ("GET", _patch_path()),
                           ("POST", MERGE)]
    assert json.loads(fake.seen[1].body) == {"tags": ["nimbus", "in situ", "reviewed"]}
    assert json.loads(fake.seen[3].body)["expected_updated_at"] == LATER


def test_the_answer_to_the_patch_must_hold_the_tags_sent(fake, token):
    held = _asset(_record(tags=["nimbus", "old"]))
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("POST", MERGE, Scripted(200, _asset(_record(), metadata=document(_record()))))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(_record(), tags=["other"])))
    with pytest.raises(DataeraiError, match="differs in tags"):
        DataeraiCatalog(_config(fake.url)).upsert(_record())


def test_a_create_answered_200_writes_the_record_over_the_asset_it_names(fake, token):
    """Measured: 200 is an asset of that title in that collection, and nothing was written."""
    new = _revised()
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(200, _asset(_record())))
    fake.script("POST", MERGE, Scripted(200, _asset(_record(), metadata=document(new))))
    fake.script("PATCH", _patch_path(), Scripted(200, _asset(new)))
    assert DataeraiCatalog(_config(fake.url)).upsert(new) == IDENT
    assert _sent(fake) == [("GET", ASSETS), ("POST", TREE), ("POST", ASSETS),
                           ("POST", MERGE), ("PATCH", _patch_path())]


def test_a_create_answered_without_metadata_is_checked_by_one_read(fake, token):
    altered = document(_record())
    altered["optics"]["defocus"]["value"] = "1.5e-07"
    answer = _asset()
    del answer["metadata"]
    fake.script("GET", ASSETS, _asset_page())
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, answer))
    fake.script("GET", _patch_path(), Scripted(200, _asset(metadata=altered)))
    with pytest.raises(DataeraiError, match="metadata.optics.defocus"):
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    assert _sent(fake).count(("GET", _patch_path())) == 1


# --- a payload referenced, not uploaded -----------------------------------------------------


def test_a_local_file_is_referenced_with_its_size_and_checksum_under_the_lock(
        fake, token, tmp_path):
    import hashlib

    payload = tmp_path / "archive.nxs"
    payload.write_bytes(b"x" * 3000)
    entry = {"uri": str(payload), "size_bytes": 3000,
             "sha256": hashlib.sha256(b"x" * 3000).hexdigest()}
    held = _asset(_record())
    written = {**held["metadata"], "nimbus_external_payloads": [entry]}
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("POST", MERGE, Scripted(200, _asset(_record(), metadata=written)))

    DataeraiCatalog(_config(fake.url)).attach(IDENT, str(payload), external=True)

    assert _sent(fake) == [("GET", ASSETS), ("POST", MERGE)]
    assert json.loads(fake.seen[1].body) == {"mode": "replace", "expected_updated_at": STAMP,
                                             "metadata": written}


def test_a_reference_already_held_writes_nothing(fake, token):
    held = _asset(_record())
    held["metadata"]["nimbus_external_payloads"] = [{"uri": "s3://bucket/a.nxs"}]
    fake.script("GET", ASSETS, _asset_page(held))
    with pytest.warns(RuntimeWarning, match="without a size or checksum"):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, "s3://bucket/a.nxs", external=True)
    assert _sent(fake) == [("GET", ASSETS)]


def test_a_file_whose_bytes_changed_replaces_its_entry(fake, token, tmp_path):
    payload = tmp_path / "archive.nxs"
    payload.write_bytes(b"new bytes")
    held = _asset(_record())
    held["metadata"]["nimbus_external_payloads"] = [
        {"uri": str(payload), "size_bytes": 3, "sha256": "ab" * 32}, {"uri": "s3://b/k"}]
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("POST", MERGE, Scripted(409, {"detail": "x"}))
    fake.script("GET", _patch_path(), Scripted(404, {"detail": "Not found."}))
    with pytest.raises(DataeraiError):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, str(payload), external=True)
    entries = json.loads(fake.seen[1].body)["metadata"]["nimbus_external_payloads"]
    assert [e["uri"] for e in entries] == [str(payload), "s3://b/k"]
    assert entries[0]["size_bytes"] == len(b"new bytes")


@pytest.mark.parametrize("found, error, says", [
    (_asset_page(), ValueError, "no such record"),
    (_asset_page(_asset(metadata={"note": "by hand"})), ValueError, "not written by nimbus"),
    (_asset_page(_asset(metadata={**document(_record()), "nimbus_external_payloads": "x"})),
     DataeraiError, "nimbus_external_payloads is not what nimbus writes"),
])
def test_a_reference_is_written_only_to_a_record_nimbus_wrote(fake, token, found, error, says):
    """An attachment does not create the record it names, nor write over what it cannot read."""
    fake.script("GET", ASSETS, found)
    with pytest.warns(RuntimeWarning), pytest.raises(error, match=says):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, "s3://bucket/a.nxs", external=True)
    assert _sent(fake) == [("GET", ASSETS)]


@pytest.mark.parametrize("identifier, path, says", [
    ("Not An Identifier", "s3://b/a", "not an identifier"),
    (IDENT, "", "not a path"),
    (IDENT, "s3://b/a\x00b", "U\\+0000"),
])
def test_a_reference_that_cannot_be_written_is_refused_before_anything_is_sent(
        fake, token, identifier, path, says):
    with pytest.raises(ValueError, match=says):
        DataeraiCatalog(_config(fake.url)).attach(identifier, path, external=True)
    assert fake.seen == []


def test_get_lists_the_references_as_external_and_not_as_extras(fake, token):
    held = _asset(_record())
    held["metadata"]["nimbus_external_payloads"] = [{"uri": "s3://bucket/a.nxs"}]
    fake.script("GET", ASSETS, _asset_page(held))
    fake.script("GET", f"/api/assets/{ASSET}/relationships/", Scripted(200, []))
    got = DataeraiCatalog(_config(fake.url)).get(IDENT)
    assert got.external == [{"uri": "s3://bucket/a.nxs"}]
    assert not [k for k in got.extras if k.startswith("nimbus_")]


# --- one identifier stays one asset; links ---------------------------------------------


J = "fkf-tio2-20260808-01-run-2"
RELS = f"/api/assets/{ASSET}/relationships/"


def _edge(other=OTHER, title=J, kind="parent", direction="outgoing", edge_id=CHILD):
    """An edge as the instance lists it (first live report of 2026-12-08, item 8)."""
    return {"id": edge_id, "type": kind, "direction": direction,
            "related_asset": {"id": other, "title": title, "alias": title},
            "analysis_mode": None, "qualifier_note": ""}


def _of_j(**fields):
    return _asset(_record(identifier=J), id=OTHER, **fields)


def test_several_assets_found_after_a_create_are_named_and_nothing_is_said_unwritten(fake, token):
    """The create was written: the failure says so, names both, and deleted nothing."""
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset(), _asset(id=OTHER)))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset()))
    with pytest.raises(DataeraiError) as excinfo:
        DataeraiCatalog(_config(fake.url)).upsert(_record())
    said = str(excinfo.value)
    assert IDENT in said and ASSET in said and OTHER in said, said
    assert "made the asset" in said and "deleted nothing" in said, said
    assert "Nothing was written" not in said, said
    assert _sent(fake)[-1] == ("GET", ASSETS) and len(fake.seen) == 4


def test_a_link_finds_both_ends_reads_the_edges_and_posts_the_one_edge(fake, token):
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(201, _edge()))
    DataeraiCatalog(_config(fake.url)).link(IDENT, J, "parent")
    assert _sent(fake) == [("GET", ASSETS), ("GET", ASSETS), ("GET", RELS), ("POST", RELS)]
    assert [s.query["title"] for s in fake.seen[:2]] == [[IDENT], [J]]
    assert json.loads(fake.seen[3].body) == {"to_asset_id": OTHER, "type": "parent"}


@pytest.mark.parametrize("listed, posted", [
    ([_edge()], None),
    ([_edge(), _edge()], None),
    ([], Scripted(409, {"detail": "An identical relationship already exists."})),
    ([_edge(kind="Parent")], Scripted(409, {"detail": "An identical relationship already exists."})),
])
def test_an_edge_already_there_is_one_edge(fake, token, listed, posted):
    """Listed already, nothing is sent; a 409 is the edge already there, as measured."""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, listed))
    if posted is not None:
        fake.script("POST", RELS, posted)
    DataeraiCatalog(_config(fake.url)).link(IDENT, J, "parent")
    assert [s.method for s in fake.seen].count("POST") == (0 if posted is None else 1)


@pytest.mark.parametrize("source, target, relation, says", [
    (IDENT, J, "", "empty"),
    (IDENT, J, "   ", "empty"),
    (IDENT, J, " parent", "white space"),
    (IDENT, J, "x" * 256, "255"),
    (IDENT, J, "pa\x00rent", "U\\+0000"),
    (IDENT, J, None, "empty"),
    (IDENT, IDENT, "parent", "itself"),
    ("Not An Identifier", J, "parent", "not an identifier"),
    (IDENT, 1, "parent", "not an identifier"),
])
def test_a_link_that_cannot_be_made_is_refused_before_anything_is_sent(
        fake, token, source, target, relation, says):
    with pytest.raises(ValueError, match=says) as excinfo:
        DataeraiCatalog(_config(fake.url)).link(source, target, relation)
    assert repr(source) in str(excinfo.value)
    assert fake.seen == []


def test_a_relation_of_255_characters_and_any_text_is_sent_verbatim(fake, token):
    """Measured: 255 characters, spaces inside, a slash and an emoji are each taken as written."""
    relation = "derived from / " + "\N{MICROSCOPE}" + "x" * 239
    assert len(relation) == 255
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(201, _edge(kind=relation)))
    DataeraiCatalog(_config(fake.url)).link(IDENT, J, relation)
    assert json.loads(fake.seen[-1].body)["type"] == relation


@pytest.mark.parametrize("lookups", [
    [_asset_page(), _asset_page(_of_j())],
    [_asset_page(_asset()), _asset_page()],
])
def test_a_link_to_or_from_no_record_names_both_and_writes_nothing(fake, token, lookups):
    fake.script("GET", ASSETS, *lookups)
    with pytest.raises(ValueError, match="no record") as excinfo:
        DataeraiCatalog(_config(fake.url)).link(IDENT, J, "parent")
    assert IDENT in str(excinfo.value) and J in str(excinfo.value)
    assert {m for m, _ in _sent(fake)} == {"GET"}


def test_a_link_whose_end_went_to_trash_meanwhile_is_a_value_error(fake, token):
    """Measured: a trashed or unseen target is 404 ``to_asset_id not found.``"""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(404, {"detail": "to_asset_id not found."}))
    with pytest.raises(ValueError, match="404") as excinfo:
        DataeraiCatalog(_config(fake.url)).link(IDENT, J, "parent")
    assert IDENT in str(excinfo.value) and J in str(excinfo.value)


@pytest.mark.parametrize("answer", [
    Scripted(201, _edge(other=ASSET)),
    Scripted(201, _edge(kind="child")),
    Scripted(201, _edge(direction="incoming")),
    Scripted(201, {"id": CHILD}),
    Scripted(201, []),
])
def test_an_edge_answered_is_believed_only_as_the_one_asked_for(fake, token, answer):
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, answer)
    with pytest.raises(DataeraiError, match="not what the API documents"):
        DataeraiCatalog(_config(fake.url)).link(IDENT, J, "parent")


@pytest.mark.parametrize("call, lookups", [
    (lambda b: b.link(IDENT, J, "parent"), []),
    (lambda b: b.link(J, IDENT, "parent"), [_asset_page(_of_j())]),
    (lambda b: b.relations(IDENT), []),
    # An upload reads its file before anything is sent: this module is a file here.
    (lambda b: b.attach(IDENT, __file__), []),
    (lambda b: b.attach(IDENT, "s3://bucket/a.nxs", external=True), []),
])
@pytest.mark.filterwarnings("ignore:the payload:RuntimeWarning")
def test_every_operation_refuses_several_assets_of_one_identifier_and_writes_nothing(
        fake, token, call, lookups):
    """D7: never chosen between; the failure names the identifier and both assets."""
    from nimbus.catalog.backends.dataerai import SeveralAssets

    fake.script("GET", ASSETS, *lookups, _asset_page(_asset(), _asset(id=OTHER)))
    with pytest.raises(SeveralAssets) as excinfo:
        call(DataeraiCatalog(_config(fake.url)))
    said = str(excinfo.value)
    assert IDENT in said and ASSET in said and OTHER in said and "rename or remove" in said
    assert {m for m, _ in _sent(fake)} == {"GET"}


def test_a_link_to_an_asset_a_person_made_writes_only_the_edge(fake, token):
    """Q21: found and linkable; neither asset is written to."""
    fake.script("GET", ASSETS, _asset_page(_of_j()),
                _asset_page(_asset(metadata={"note": "keep"}, description="by hand")))
    fake.script("GET", f"/api/assets/{OTHER}/relationships/", Scripted(200, []))
    fake.script("POST", f"/api/assets/{OTHER}/relationships/",
                Scripted(201, _edge(other=ASSET, title=IDENT)))
    DataeraiCatalog(_config(fake.url)).link(J, IDENT, "parent")
    assert [(m, p) for m, p in _sent(fake) if m != "GET"] == [
        ("POST", f"/api/assets/{OTHER}/relationships/")]


@pytest.mark.parametrize("value", [1, None, ASSET, "a b", "x" * 51])
def test_relations_of_what_is_not_an_identifier_are_none_and_nothing_is_sent(fake, token, value):
    """A UUID in lower case is an identifier by the policy, looked for as a title, never as an ID."""
    fake.script("GET", ASSETS, _asset_page())
    got = DataeraiCatalog(_config(fake.url)).relations(value)
    assert got == []
    assert _sent(fake) == ([("GET", ASSETS)] if value == ASSET else [])


def test_relations_of_no_record_are_none(fake, token):
    fake.script("GET", ASSETS, _asset_page())
    assert DataeraiCatalog(_config(fake.url)).relations(IDENT) == []
    assert _sent(fake) == [("GET", ASSETS)]


def test_relations_give_each_target_the_lookup_proves_once_and_warn_of_the_rest(fake, token):
    third = "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
    fake.script("GET", ASSETS,
                _asset_page(_asset()),          # the record itself
                _asset_page(_of_j()),           # J: proved
                _asset_page(),                  # fkf-tio2-20260808-01-run-4: no such record
                _asset_page(_asset(_record(identifier="fkf-tio2-20260808-01-run-5"), id=third),
                            _asset(_record(identifier="fkf-tio2-20260808-01-run-5"),
                                   id="2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f")))
    fake.script("GET", RELS, Scripted(200, [
        _edge(),
        _edge(edge_id="3d4e5f6a-7b8c-4d9e-8f0a-1b2c3d4e5f6a"),   # the same pair, another edge
        _edge(kind="derived-from", edge_id="4e5f6a7b-8c9d-4e0f-9a1b-2c3d4e5f6a7b"),
        _edge(other=third, title="TiO2 lamella — nice name",
              edge_id="5f6a7b8c-9d0e-4f1a-8b2c-3d4e5f6a7b8c"),
        _edge(other=third, title="fkf-tio2-20260808-01-run-4",
              edge_id="6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d"),
        _edge(other=third, title="fkf-tio2-20260808-01-run-5",
              edge_id="7b8c9d0e-1f2a-4b3c-8d4e-5f6a7b8c9d0e"),
        _edge(title=IDENT, direction="incoming", edge_id="8c9d0e1f-2a3b-4c4d-9e5f-6a7b8c9d0e1f"),
    ]))
    with pytest.warns(RuntimeWarning, match="3 outgoing relationship") as caught:
        got = DataeraiCatalog(_config(fake.url)).relations(IDENT)
    assert got == [("parent", J), ("derived-from", J)]
    assert not [w for w in caught if "cut" in str(w.message)]
    assert [s.query.get("title") for s in fake.seen if s.path == ASSETS] == [
        [IDENT], [J], ["fkf-tio2-20260808-01-run-4"], ["fkf-tio2-20260808-01-run-5"]]


@pytest.mark.parametrize("listed, warns", [
    ([_edge()], True),
    ([_edge(), _edge(direction="incoming", edge_id=OTHER)], False),
])
def test_a_cut_listing_is_said_to_be_cut_where_outgoing_edges_may_lie_past_it(
        fake, token, listed, warns):
    """D9; measured: at most 500 edges, outgoing first, ``X-Truncated: true``, no paging.

    Where an incoming edge is listed the cut fell among the incoming ones,
    and nothing outgoing was lost: no warning.
    """
    import warnings

    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, listed, {"X-Truncated": "true"}))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        got = DataeraiCatalog(_config(fake.url)).relations(IDENT)
    assert got == [("parent", J)]
    cut = [w for w in caught if "cut" in str(w.message) and IDENT in str(w.message)]
    assert len(cut) == (1 if warns else 0), [str(w.message) for w in caught]


@pytest.mark.parametrize("answer", [
    Scripted(200, {"items": []}),
    Scripted(200, [_edge(direction="sideways")]),
    Scripted(200, [_edge(other="not-a-uuid")]),
    Scripted(200, [{**_edge(), "type": None}]),
    Scripted(200, [_edge(kind="x" * 256)]),
    Scripted(200, [{**_edge(), "related_asset": None}]),
    Scripted(200, [_edge()], {"X-Truncated": "maybe"}),
])
def test_a_listing_of_edges_is_believed_only_of_its_documented_shape(fake, token, answer):
    fake.script("GET", ASSETS, _asset_page(_asset()))
    fake.script("GET", RELS, answer)
    with pytest.raises(DataeraiError, match="not what the API documents"):
        DataeraiCatalog(_config(fake.url)).relations(IDENT)


# --- the links an upsert makes ------------------------------------------------------


def _upsert_caught(fake, record):
    """``upsert(record)``'s result and the text of every ``RuntimeWarning`` it gave."""
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        got = DataeraiCatalog(_config(fake.url)).upsert(record)
    return got, [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]


def test_an_upsert_makes_the_records_links_from_the_asset_it_wrote(fake, token):
    """The record held already, so no write; then the target's lookup, the edges once, one POST."""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(201, _edge()))
    got, said = _upsert_caught(fake, _record(links=[("parent", J)]))
    assert got == IDENT and said == []
    assert _sent(fake) == [("GET", ASSETS), ("GET", ASSETS), ("GET", RELS), ("POST", RELS)]
    assert [s.query["title"] for s in fake.seen[:2]] == [[IDENT], [J]]
    assert json.loads(fake.seen[3].body) == {"to_asset_id": OTHER, "type": "parent"}


def test_a_new_records_links_go_from_the_asset_the_create_made(fake, token):
    """The links go from the asset the create answered, after the lookup made again, not before it."""
    record = _record(links=[("parent", J)])
    fake.script("GET", ASSETS, _asset_page(), _asset_page(_asset(record)), _asset_page(_of_j()))
    fake.script("POST", TREE, _tree_answer())
    fake.script("POST", ASSETS, Scripted(201, _asset(record)))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(201, _edge()))
    got, said = _upsert_caught(fake, record)
    assert got == IDENT and said == []
    assert _sent(fake)[-3:] == [("GET", ASSETS), ("GET", RELS), ("POST", RELS)]
    assert fake.seen[-3].query["title"] == [J]


@pytest.mark.parametrize("listed, posted", [
    ([_edge()], None),
    ([_edge(kind="parent ")], None),
    ([], Scripted(409, {"detail": "An identical relationship already exists."})),
])
def test_a_link_an_upsert_finds_made_already_is_one_edge(fake, token, listed, posted):
    """Repeating a deposit sends no second edge: listed (its type compared trimmed), or a 409."""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, listed))
    if posted is not None:
        fake.script("POST", RELS, posted)
    got, said = _upsert_caught(fake, _record(links=[("parent", J)]))
    assert got == IDENT and said == []
    assert [m for m, _ in _sent(fake)].count("POST") == (0 if posted is None else 1)


def test_a_pair_a_record_carries_twice_is_made_once_and_the_edges_are_listed_once(fake, token):
    """A pair given twice is one link, and the record's edges are read once for all its links."""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(200, []))
    fake.script("POST", RELS, Scripted(201, _edge()))
    _upsert_caught(fake, _record(links=[("parent", J), ("parent", J)]))
    assert _sent(fake).count(("GET", RELS)) == 1 and _sent(fake).count(("POST", RELS)) == 1


@pytest.mark.parametrize("target_page, posted, says", [
    (_asset_page(), None, "there is no record"),
    (_asset_page(_of_j(), _asset(_record(identifier=J), id=CHILD)), None, "rename or remove"),
    (_asset_page(_of_j(metadata={"nimbus_identifier": IDENT})), None, "names another record"),
    (_asset_page(_of_j()), Scripted(404, {"detail": "to_asset_id not found."}), "404"),
])
def test_a_link_whose_target_is_not_one_record_warns_and_does_not_cost_the_deposit(
        fake, token, target_page, posted, says):
    """A run's parent may not be registered yet; the record is written whole all the same."""
    fake.script("GET", ASSETS, _asset_page(_asset()), target_page)
    fake.script("GET", RELS, Scripted(200, []))
    if posted is not None:
        fake.script("POST", RELS, posted)
    got, said = _upsert_caught(fake, _record(links=[("parent", J)]))
    assert got == IDENT
    linked = [w for w in said if "did not link" in w and IDENT in w and J in w and says in w]
    assert len(linked) == 1, said
    assert [m for m, _ in _sent(fake)].count("POST") == (0 if posted is None else 1)


def test_a_link_an_upsert_cannot_make_for_the_instance_fails_saying_the_record_was_written(
        fake, token):
    """An instance that answers wrongly is not a link waiting for its target: the upsert fails."""
    fake.script("GET", ASSETS, _asset_page(_asset()), _asset_page(_of_j()))
    fake.script("GET", RELS, Scripted(500, {"detail": "boom"}))
    with pytest.raises(DataeraiError, match="wrote the record .* could not make all of its links") \
            as excinfo:
        DataeraiCatalog(_config(fake.url)).upsert(_record(links=[("parent", J)]))
    assert excinfo.value.status == 500 and "Deposit it again" in str(excinfo.value)
    assert ("POST", RELS) not in _sent(fake)


@pytest.mark.parametrize("links, says", [
    ([("", J)], "empty"),
    ([(" parent", J)], "white space"),
    ([("x" * 256, J)], "255"),
    ([("pa\x00rent", J)], "U\\+0000"),
    ([("parent", IDENT)], "itself"),
    ([("parent", "Not An Identifier")], "not an identifier"),
    ([("parent", None)], "not an identifier"),
    ([("parent", J, "extra")], "pairs"),
    ("parent", "pairs"),
])
def test_a_link_a_record_cannot_carry_refuses_the_upsert_before_anything_is_sent(
        fake, token, links, says):
    """Refused where link would refuse it, before the record is written: nothing is sent."""
    with pytest.raises(ValueError, match=says) as excinfo:
        DataeraiCatalog(_config(fake.url)).upsert(_record(links=links))
    assert IDENT in str(excinfo.value)
    assert fake.seen == []


def test_an_asset_a_person_made_is_read_and_never_written_by_upsert_or_attach(fake, token, tmp_path):
    """Q21: the upsert and both attaches refuse it, naming it, having sent only the lookup."""
    payload = tmp_path / "a.bin"
    payload.write_bytes(b"bytes")
    hand = _asset(metadata={"note": "keep"}, description="by hand", tags=["mine"],
                  record_type="sample")
    fake.script("GET", ASSETS, _asset_page(hand))
    fake.script("GET", RELS, Scripted(200, []))
    backend = DataeraiCatalog(_config(fake.url))
    got = backend.get(IDENT)
    assert (got.title, got.tags, got.extras) == ("by hand", ["mine"], {"note": "keep"})
    for call in (lambda: backend.upsert(_record()),
                 lambda: backend.attach(IDENT, str(payload)),
                 lambda: backend.attach(IDENT, str(payload), external=True)):
        with pytest.raises(ValueError, match="not written by nimbus.*will not write") as excinfo:
            call()
        assert IDENT in str(excinfo.value) and ASSET in str(excinfo.value)
    assert {m for m, _ in _sent(fake)} == {"GET"}


# --- uploading a payload -------------------------------------------------------------
#
# The whole of an upload is tried against the acceptance tests' server and
# storage; these are the refusals of the instance's own steps, each of which
# must stop the upload where it stands, saying why, and leave nothing of
# nimbus's own unfinished that it can end.

CONTENT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
TRANSFER = "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e"
CONTENTS = f"/api/assets/{ASSET}/content/"
TRANSFERS = "/api/transfers/"
ABORT = f"/api/transfers/{TRANSFER}/abort/"


def _payload_file(tmp_path):
    path = tmp_path / "acquisition.nxs"
    path.write_bytes(b"\x89HDF\r\n\x1a\n" * 64)
    return str(path)


def _uploadable(fake):
    fake.script("GET", ASSETS, _asset_page(_asset(current_content=None)))


def test_a_declaration_the_token_may_not_make_says_the_user_may_not_upload(fake, token, tmp_path):
    """Measured: the collection role "Write" makes records and may not upload to one (second report, D)."""
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(
        403, {"detail": "You do not have permission to perform this action."}))
    with pytest.raises(DataeraiError, match="may not upload content") as excinfo:
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    assert "403" in str(excinfo.value)
    assert _sent(fake) == [("GET", ASSETS), ("POST", CONTENTS)]


def test_a_transfer_refused_says_the_version_declared_is_left_and_aborts_nothing(
        fake, token, tmp_path):
    """No transfer was made, so there is none to abort; the version declared is removed at once (B2)."""
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(201, {"id": CONTENT, "status": "uploading"}))
    fake.script("POST", TRANSFERS, Scripted(400, {"file_hashes": "Declared size does not match."}))
    fake.script("DELETE", CONTENTS + CONTENT + "/", Scripted(204))
    with pytest.raises(DataeraiError, match=f"{CONTENT}.*removed at once.*nothing is left unfinished"):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    assert _sent(fake) == [("GET", ASSETS), ("POST", CONTENTS), ("POST", TRANSFERS),
                           ("DELETE", CONTENTS + CONTENT + "/")]


def test_a_version_that_cannot_be_removed_is_said_to_be_left_and_when_it_is_cleared(
        fake, token, tmp_path):
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(201, {"id": CONTENT, "status": "uploading"}))
    fake.script("POST", TRANSFERS, Scripted(400, {"file_hashes": "Declared size does not match."}))
    fake.script("DELETE", CONTENTS + CONTENT + "/", Scripted(403, {"detail": "No."}))
    with pytest.raises(DataeraiError, match=f"{CONTENT}.*could not be removed.*3600 s") as raised:
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    assert raised.value.status == 400 and raised.value.__context__ is None


@pytest.mark.parametrize("files", [
    [],
    [{"filename": "acquisition.nxs"}],
    [{"filename": "acquisition.nxs", "put_url": 7}],
    [{"filename": "acquisition.nxs", "put_url": "http://127.0.0.1:9/a"},
     {"filename": "acquisition.nxs", "put_url": "http://127.0.0.1:9/b"}],
])
def test_a_transfer_that_gives_no_one_address_for_the_file_is_aborted(fake, token, tmp_path, files):
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(201, {"id": CONTENT}))
    fake.script("POST", TRANSFERS, Scripted(201, {"transfer_id": TRANSFER, "files": files}))
    fake.script("POST", ABORT, Scripted(204))
    with pytest.raises(DataeraiError, match="not what the API documents"):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    assert _sent(fake)[-1] == ("POST", ABORT)
    assert not [p for _, p in _sent(fake) if p.endswith("/complete/")]


@pytest.mark.parametrize("answer, said", [
    (Scripted(201, {"transfer_id": "../../admin", "files": []}), "not a transfer"),
    (Scripted(201, {"id": CONTENT}), "not a transfer"),
])
def test_a_transfer_whose_id_is_not_a_uuid_is_believed_in_no_path(fake, token, tmp_path, answer, said):
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(201, {"id": CONTENT}))
    fake.script("POST", TRANSFERS, answer)
    fake.script("DELETE", CONTENTS + CONTENT + "/", Scripted(204))
    with pytest.raises(DataeraiError, match=said):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    # No transfer is held, so none is aborted, and the version is removed.
    assert _sent(fake) == [("GET", ASSETS), ("POST", CONTENTS), ("POST", TRANSFERS),
                           ("DELETE", CONTENTS + CONTENT + "/")]


def test_an_abort_that_fails_is_named_beside_what_failed(fake, token, tmp_path):
    _uploadable(fake)
    fake.script("POST", CONTENTS, Scripted(201, {"id": CONTENT}))
    fake.script("POST", TRANSFERS, Scripted(201, {
        "transfer_id": TRANSFER, "files": [{"filename": "acquisition.nxs",
                                            "put_url": "http://192.0.2.1/b/acquisition.nxs"}]}))
    fake.script("POST", ABORT, Scripted(500, {"detail": "boom"}))
    with pytest.raises(DataeraiError) as excinfo:
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    said = str(excinfo.value)
    assert "plain http to another machine" in said
    assert f"The transfer {TRANSFER} could not be aborted" in said and "192.0.2.1" not in said


@pytest.mark.parametrize("payloads", ["x", [{"size_bytes": 1}]])
def test_an_asset_whose_payloads_are_not_what_nimbus_writes_is_not_uploaded_to(
        fake, token, tmp_path, payloads):
    """An upload that could not be recorded afterwards would be one nimbus cannot tell it made."""
    metadata = dict(document(_record()), nimbus_payloads=payloads)
    fake.script("GET", ASSETS, _asset_page(_asset(current_content=None, metadata=metadata)))
    with pytest.raises(DataeraiError, match="nimbus_payloads"):
        DataeraiCatalog(_config(fake.url)).attach(IDENT, _payload_file(tmp_path))
    assert {m for m, _ in _sent(fake)} == {"GET"}


def test_a_file_whose_name_the_content_cannot_take_is_refused_before_anything_is_sent(
        fake, token, tmp_path):
    """A name with a character that does not print, and a path that is a folder, not a file."""
    path = tmp_path / "a\x1bb.nxs"
    path.write_bytes(b"x")
    for given in (str(path), str(tmp_path), str(tmp_path / ".")):
        with pytest.raises(ValueError):
            DataeraiCatalog(_config(fake.url)).attach(IDENT, given)
    assert fake.seen == []


# --- an unfinished upload (S-0001-15) -------------------------------------------------
#
# Against ``KeepingDataerai``, which keeps content versions as the instance
# was measured to (second live report of 2026-12-08, section E): a version
# left ``uploading`` blocks every declaration that names a base, and
# ``DELETE .../content/<cid>/`` removes it. Its clock is stopped at a whole
# second, so an age set up is the age the backend reads from ``Date``.

from datetime import datetime, timezone  # noqa: E402

from .fake_dataerai import PENDING_DETAIL, FakeStorage, KeepingDataerai  # noqa: E402

HELD = [{"filename": "acquisition.nxs", "size": 64,
         "checksum": "sha256:" + "ab" * 32}]
OURS = [{"filename": "preview.png", "size": 10, "checksum": "sha256:" + "cd" * 32}]
THEIRS = [{"filename": "preview.png", "size": 10, "checksum": "blake3:" + "ef" * 32}]


@pytest.fixture
def keeping():
    storage = FakeStorage().start()
    with KeepingDataerai(storage=storage) as server:
        server.clock = float(int(time.time()))
        yield server
    storage.stop()


def _kept_backend(keeping):
    """A backend in a place of its own on ``keeping``, the record of ``IDENT`` written, and its asset's ID."""
    project, parent = keeping.new_place()
    config = CatalogConfig(host=keeping.url, backend="dataerai", dataerai_project=project,
                           dataerai_collection=parent, timeout_s=5.0)
    backend = DataeraiCatalog(config, http=DataeraiHttp(config, token_for=lambda host: TOKEN))
    with pytest.warns(RuntimeWarning):  # the measured instance lacks the nine types
        backend.upsert(_record(sample_id=None))
    asset = next(a["id"] for a in keeping.assets.values() if a["title"] == IDENT)
    return backend, asset


def _preview(tmp_path):
    path = tmp_path / "preview.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" * 8)
    return str(path)


def _since(keeping, n):
    return [(s.method, s.path) for s in keeping.seen[n:]]


def test_a_version_nimbus_declared_over_an_hour_ago_by_the_instances_clock_is_removed(
        keeping, tmp_path):
    """Q20 (a): ``sha256:`` on every file and older than 3600 s is dead, removed, and the upload goes on."""
    backend, asset = _kept_backend(keeping)
    base = keeping.add_content(asset, HELD)
    pending = keeping.add_content(asset, OURS, status="uploading", age_s=3601)
    before = len(keeping.seen)
    backend.attach(IDENT, _preview(tmp_path))
    sent = _since(keeping, before)
    content = f"{ASSETS}{asset}/content/"
    assert sent.index(("DELETE", f"{content}{pending}/")) < sent.index(("POST", content))
    current = keeping.assets[asset]["current_content"]
    assert current["status"] == "available" and current["id"] != base
    assert sorted(f["filename"] for f in current["files"]) == ["acquisition.nxs",
                                                               "preview.png"]


def test_the_age_is_the_instances_and_not_this_machines(keeping, tmp_path):
    """An instance a day ahead of this machine: 3601 s by its own clock is dead all the same."""
    keeping.clock += 86400
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    pending = keeping.add_content(asset, OURS, status="uploading", age_s=3601)
    backend.attach(IDENT, _preview(tmp_path))
    assert pending not in {c["id"] for c in keeping.contents[asset]}


def test_a_version_younger_than_an_hour_is_left_and_named_with_when_it_can_be_cleared(
        keeping, tmp_path):
    """Q20: 3599 s old may be an upload still sending; nothing is removed and nothing declared."""
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    pending = keeping.add_content(asset, OURS, status="uploading", age_s=3599)
    before = len(keeping.seen)
    with pytest.raises(DataeraiError) as excinfo:
        backend.attach(IDENT, _preview(tmp_path))
    said = str(excinfo.value)
    assert pending in said and "3599 s" in said
    assert "under way" in said and "interrupted" in said
    due = datetime.fromtimestamp(keeping.clock + 1, timezone.utc).isoformat()
    assert f"clears it once it is more than 3600 s old, from {due}" in said
    assert all(method == "GET" for method, _ in _since(keeping, before))
    assert len(keeping.contents[asset]) == 2


def test_a_version_declared_without_sha256_is_never_removed_however_old(keeping, tmp_path):
    """Q20: a version not declared as nimbus declares (the daemon's ``blake3:``, or none) is not shown dead."""
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    for files in (THEIRS, [{"filename": "preview.png", "size": 10}]):
        pending = keeping.add_content(asset, files, status="uploading", age_s=86400)
        before = len(keeping.seen)
        with pytest.raises(DataeraiError, match="24 h") as excinfo:
            backend.attach(IDENT, _preview(tmp_path))
        assert pending in str(excinfo.value) and "86400 s" in str(excinfo.value)
        assert all(method == "GET" for method, _ in _since(keeping, before))
        keeping.contents[asset] = [c for c in keeping.contents[asset] if c["id"] != pending]


def test_a_version_in_a_state_nimbus_does_not_know_is_never_removed(keeping, tmp_path):
    """Only ``uploading`` is cleared: another state may be the instance's own work under way."""
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    pending = keeping.add_content(asset, OURS, status="processing", age_s=86400)
    with pytest.raises(DataeraiError, match="a state nimbus does not clear"):
        backend.attach(IDENT, _preview(tmp_path))
    assert pending in {c["id"] for c in keeping.contents[asset]}


def test_with_no_available_version_the_versions_are_not_listed_and_nothing_is_removed(
        keeping, tmp_path):
    """A declaration that names no base is not blocked (measured), so nothing is cleared for it."""
    backend, asset = _kept_backend(keeping)
    pending = keeping.add_content(asset, OURS, status="uploading", age_s=86400)
    before = len(keeping.seen)
    backend.attach(IDENT, _preview(tmp_path))
    sent = _since(keeping, before)
    assert ("GET", f"{ASSETS}{asset}/content/") not in sent
    assert not [s for s in sent if s[0] == "DELETE"]
    assert pending in {c["id"] for c in keeping.contents[asset]}


def test_a_version_left_unfinished_after_nimbus_looked_is_said_to_be_under_way(
        keeping, tmp_path):
    """The 409 of a declaration that names a base, met after the listing, says an upload is under way."""
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    keeping.script("POST", f"{ASSETS}{asset}/content/",
                   Scripted(409, {"detail": PENDING_DETAIL}))
    with pytest.raises(DataeraiError, match="under way") as excinfo:
        backend.attach(IDENT, _preview(tmp_path))
    assert excinfo.value.status == 409


@pytest.mark.parametrize("listing, why", [
    ({"items": []}, "not a list"),
    ([{"id": "../../admin", "status": "uploading"}], "no UUID"),
    ([{"id": OTHER, "status": 5}], "status"),
])
def test_a_listing_of_versions_is_believed_only_of_its_documented_shape(
        keeping, tmp_path, listing, why):
    """A version's ID goes into a DELETE only when it is a UUID; anything else fails, removing nothing."""
    backend, asset = _kept_backend(keeping)
    keeping.add_content(asset, HELD)
    keeping.script("GET", f"{ASSETS}{asset}/content/", Scripted(200, listing))
    with pytest.raises(DataeraiError, match=why):
        backend.attach(IDENT, _preview(tmp_path))
    assert not [s for s in keeping.seen if s.method == "DELETE"]


@pytest.mark.parametrize("value", [None, "", "soon", "x" * 65, "Wed, 99 Dec 2026 10:00:00 GMT",
                                   "Wed, 09 Dec 2026 10:00:00"])
def test_a_date_the_instance_gives_that_cannot_be_read_gives_no_clock(value):
    """Without the instance's clock no age can be shown, and nothing is removed."""
    from nimbus.catalog.backends.dataerai import _http_date

    assert _http_date(value) is None


@pytest.mark.parametrize("value, utc", [
    ("2026-12-08T11:33:58.280427-06:00", datetime(2026, 12, 8, 17, 33, 58, 280427, timezone.utc)),
    ("2026-12-08T17:33:58Z", datetime(2026, 12, 8, 17, 33, 58, tzinfo=timezone.utc)),
])
def test_a_created_at_with_an_offset_is_read(value, utc):
    """The measured form, with its offset, and the UTC form a later instance may give."""
    from nimbus.catalog.backends.dataerai import _stamp

    assert _stamp(value) == utc


@pytest.mark.parametrize("value", [None, 5, "", "2026-12-08T11:33:58", "yesterday", "9" * 65])
def test_a_created_at_with_no_offset_or_none_is_not_read(value):
    from nimbus.catalog.backends.dataerai import _stamp

    assert _stamp(value) is None


# --- nimbus check-catalog --write (S-0001-7) ------------------------------------------
#
# Against ``KeepingDataerai`` in a place of its own: the probes are the
# backend's own requests, so an instance that behaves as measured holds every
# assumption, and one that departs from a measurement in one way fails the
# finding about it and names what came back. The ``dataerai`` extra is not
# importable in these tests, so finding 9 (the daemon) is not run.

import re  # noqa: E402

from nimbus.catalog.backends import dataerai_check  # noqa: E402
from nimbus.catalog.backends.dataerai_check import FirstContact  # noqa: E402

from .fake_dataerai import DSS_6870_RECORD_TYPES  # noqa: E402

WHEN = datetime(2026, 12, 9, 10, 11, 12, tzinfo=timezone.utc)
FIRST = "nimbus-selfcheck-20261209t101112"


def _write_place(keeping, monkeypatch):
    """The environment of a check in a fresh project and parent collection on ``keeping``."""
    project, parent = keeping.new_place()
    _env(monkeypatch, keeping.url, NIMBUS_CATALOG_DATAERAI_PROJECT=project,
         NIMBUS_CATALOG_DATAERAI_COLLECTION=parent)
    return project, parent


def _contact(keeping, tmp_path):
    """A ``FirstContact`` at ``WHEN`` against a fresh place on ``keeping``, and its parent collection."""
    project, parent = keeping.new_place()
    config = CatalogConfig(host=keeping.url, backend="dataerai", dataerai_project=project,
                           dataerai_collection=parent, timeout_s=5.0)
    backend = DataeraiCatalog(config, http=DataeraiHttp(config, token_for=lambda host: TOKEN))
    return FirstContact(backend, now=WHEN, workdir=str(tmp_path)), parent


def _numbered(out):
    """Each finding of the writing probes by its number, from the last finding 1 on: its block."""
    lines = out.splitlines()
    start = max(i for i, line in enumerate(lines) if re.match(r"\s*\[1\]", line))
    blocks: dict[int, str] = {}
    current = None
    for line in lines[start:]:
        heading = re.match(r"\s*\[(\d+)\]", line)
        if heading:
            current = int(heading.group(1))
            blocks[current] = line
        elif current is not None and line.startswith((" ", "\t")) and line.strip():
            blocks[current] += "\n" + line
        else:
            current = None
    return blocks


def test_an_instance_that_behaves_as_measured_holds_every_assumption(
        keeping, monkeypatch, capsys):
    """AC-0001-47: each of findings 1 to 8 OK, the records to Trash, the collection kept."""
    project, parent = _write_place(keeping, monkeypatch)
    code, out = _check(capsys, "--write")
    assert code == 0, out
    found = _numbered(out)
    assert sorted(found) == list(range(1, 9)), out
    assert all("OK" in block and "FAILED" not in block for block in found.values()), out
    assert "Every assumption held" in "\n".join(out.splitlines()[-6:])
    assert "not installed" in out and "daemon" in out
    assert "Trash" in out and "quota" in out
    ours = [i for i, a in keeping.trashed.items() if a["owner_id"] == project]
    assert len(ours) == 2 and not [a for a in keeping.assets.values()
                                   if a["owner_id"] == project]
    deleted = {s.path for s in keeping.seen if s.method == "DELETE"}
    assert deleted == {f"{ASSETS}{i}/" for i in ours}
    children = [c for c in keeping.collections.values() if c.get("parent_id") == parent]
    assert [c["title"] for c in children] == [dataerai_check.PROBE_COLLECTION]


def test_with_keep_the_records_are_left_and_named(keeping, monkeypatch, capsys):
    project, _ = _write_place(keeping, monkeypatch)
    code, out = _check(capsys, "--write", "--keep")
    assert code == 0, out
    titles = sorted(a["title"] for a in keeping.assets.values() if a["owner_id"] == project)
    assert len(titles) == 2 and titles[1] == titles[0] + "-b"
    assert all(title in out for title in titles)
    assert not [s for s in keeping.seen if s.method == "DELETE"]


def test_the_clean_up_moves_only_what_the_check_made(keeping, tmp_path):
    """An asset of the project that the check did not make is never sent a DELETE."""
    contact, parent = _contact(keeping, tmp_path)
    keeping.storage = None  # no upload is needed here
    findings = list(contact.findings(daemon=False))
    assert findings[0].held, findings[0]
    stranger = next(iter(keeping.assets))
    keeping.assets[stranger]["title"] = "a person's own record"
    contact.made.pop(stranger)
    lines = contact.clean_up(keep=False)
    assert stranger in keeping.assets
    assert all(i in keeping.trashed for i in contact.made)
    assert "Trash" in lines[0] and "left under the parent" in lines[-1]


def test_the_files_the_check_writes_are_removed_from_this_pc(keeping, tmp_path):
    contact, _ = _contact(keeping, tmp_path)
    list(contact.findings(daemon=False))
    assert list(tmp_path.iterdir())
    contact.clean_up(keep=True)
    assert list(tmp_path.iterdir()) == []


class _MakesTwice(KeepingDataerai):
    """An instance whose create is not idempotent: a repeat makes a second asset."""

    def _create(self, body):
        answer = super()._create(body)
        if answer.status == 200 and isinstance(body, dict):
            title = body["title"]
            for held in self.assets.values():
                if held["title"] == title:
                    held["title"] = title + "~"
            answer = super()._create(body)
            for held in self.assets.values():
                if held["title"] == title + "~":
                    held["title"] = title
        return answer


def test_a_repeated_create_that_makes_a_second_asset_is_named(tmp_path):
    """AC-0001-48 (b): the second asset's ID is in the finding, and both are cleaned up."""
    storage = FakeStorage().start()
    with _MakesTwice(storage=storage) as server:
        contact, _ = _contact(server, tmp_path)
        first = next(contact.findings(daemon=False))
        assert not first.held
        ours = [i for i, a in server.assets.items() if a["title"] == FIRST]
        assert len(ours) == 2
        said = first.verdict + " ".join(first.details)
        assert all(i in said for i in ours)
        contact.clean_up(keep=False)
        assert not [a for a in server.assets.values() if a["title"] == FIRST]
    storage.stop()


class _NoLock(KeepingDataerai):
    """An instance whose ``merge-metadata`` ignores ``expected_updated_at``."""

    def _merge(self, asset, body):
        if isinstance(body, dict) and "expected_updated_at" in body:
            body = dict(body, expected_updated_at=asset["updated_at"])
        return super()._merge(asset, body)


def test_a_lock_that_does_not_hold_fails_finding_3_and_no_other(tmp_path):
    storage = FakeStorage().start()
    with _NoLock(storage=storage) as server:
        contact, _ = _contact(server, tmp_path)
        found = {f.number: f for f in contact.findings(daemon=False)}
        assert not found[3].held and "409" in found[3].verdict
        assert "the lock does not hold" in found[3].verdict
        assert all(f.held for n, f in found.items() if n != 3), found
        contact.clean_up(keep=False)
    storage.stop()


class _Merging(KeepingDataerai):
    """An instance whose replace merges into what is held instead of replacing it."""

    def _merge(self, asset, body):
        answer = super()._merge(asset, body)
        if answer.status == 200:
            asset["metadata"]["lock"]["dropped"] = {"value": "goes at the first replace"}
            answer = Scripted(200, self._view(asset))
        return answer


def test_a_replace_that_merges_is_named_by_the_key_it_kept(tmp_path):
    storage = FakeStorage().start()
    with _Merging(storage=storage) as server:
        contact, _ = _contact(server, tmp_path)
        found = {f.number: f for f in contact.findings(daemon=False)}
        assert not found[3].held
        assert "metadata.lock.dropped" in found[3].verdict and "merged" in found[3].verdict
    storage.stop()


class _Bracketed(KeepingDataerai):
    """An instance that parses a text in brackets that is not JSON as a list of its words."""

    def _create(self, body):
        answer = super()._create(body)
        for held in self.assets.values():
            value = held["metadata"].get("altered", {}).get("bracketed")
            if value is not None:
                value["value"] = ["see", "note", "4"]
        return answer


def test_a_value_altered_beyond_what_was_measured_is_shown_sent_and_back(tmp_path):
    storage = FakeStorage().start()
    with _Bracketed(storage=storage) as server:
        contact, _ = _contact(server, tmp_path)
        found = {f.number: f for f in contact.findings(daemon=False)}
        assert not found[5].held
        assert "[see note 4]" in found[5].verdict and '["see", "note", "4"]' in found[5].verdict
        assert found[4].held
    storage.stop()


def test_record_types_the_instance_has_are_written_by_the_technique(keeping, tmp_path):
    keeping.record_types |= DSS_6870_RECORD_TYPES
    contact, _ = _contact(keeping, tmp_path)
    found = {f.number: f for f in contact.findings(daemon=False)}
    assert found[8].held and "has the nine" in found[8].verdict


def test_record_types_the_instance_lacks_are_said_with_the_type_written(keeping, tmp_path):
    contact, _ = _contact(keeping, tmp_path)
    found = {f.number: f for f in contact.findings(daemon=False)}
    assert found[8].held and "does not have" in found[8].verdict
    assert repr(dataerai_check.FALLBACK_TYPE) in found[8].verdict


def test_some_of_the_nine_types_and_not_others_fails_finding_8(keeping, tmp_path):
    keeping.record_types |= {"experiment", "eels"}
    contact, _ = _contact(keeping, tmp_path)
    found = {f.number: f for f in contact.findings(daemon=False)}
    assert not found[8].held and "some of the nine" in found[8].verdict


SCOPE_403 = Scripted(403, {"detail": "Token does not have the required scope."})


def test_a_read_only_token_stops_the_writes_at_the_first_and_says_what_token_is_needed(
        keeping, monkeypatch, capsys):
    """AC-0001-67 (a): one write is refused, nothing more is sent, nothing is left to clean up."""
    _, parent = _write_place(keeping, monkeypatch)
    keeping.script("POST", f"/api/collections/{parent}/folder-tree/", SCOPE_403)
    code, out = _check(capsys, "--write")
    assert code == 1
    found = _numbered(out)
    assert "may read" in found[1] and "read and write" in found[1] and PAT in found[1]
    assert all("not tried" in found[n] for n in range(2, 9)), out
    writes = [s for s in keeping.seen if s.method != "GET"]
    assert [(s.method, s.path) for s in writes] == [
        ("POST", f"/api/collections/{parent}/folder-tree/")]
    assert "nothing to clean up" in out
    assert "did NOT hold" in "\n".join(out.splitlines()[-6:])


def test_a_user_who_may_not_add_a_collection_is_told_which_right_to_ask_for(keeping, tmp_path):
    """AC-0001-67 (e): a 403 not about the token is the user's right on the parent collection."""
    contact, parent = _contact(keeping, tmp_path)
    keeping.script("POST", f"/api/collections/{parent}/folder-tree/",
                   Scripted(403, {"detail": "You do not have permission to perform this action."}))
    first = next(contact.findings(daemon=False))
    assert not first.held
    assert "may not add a collection" in first.verdict and parent in first.verdict
    assert "answered 403" in first.verdict and "required scope" not in first.verdict


def test_a_user_who_may_write_records_and_not_upload_is_told_so(keeping, tmp_path):
    """AC-0001-67 (f): the upload's 403 names the right, and the probes before it held."""
    contact, _ = _contact(keeping, tmp_path)
    keeping.script("POST", "/api/transfers/",
                   Scripted(403, {"detail": "You do not have permission to perform this action."}))
    found = {f.number: f for f in contact.findings(daemon=False)}
    assert all(found[n].held for n in range(1, 7))
    assert not found[7].held
    assert "may write records" in found[7].verdict and "may not upload" in found[7].verdict
    assert found[8].held


def test_a_finding_that_fails_on_an_answer_not_documented_does_not_stop_the_next(keeping, tmp_path):
    contact, _ = _contact(keeping, tmp_path)
    found = []
    for finding in contact.findings(daemon=False):
        if finding.number == 5:
            keeping.script("GET", f"{ASSETS}{contact._first}/relationships/",
                           Scripted(200, {"_count": "many"}))
        found.append(finding)
    by = {f.number: f for f in found}
    assert not by[6].held and by[7].held


def test_the_daemon_probe_without_the_extra_fails_and_names_it(keeping, tmp_path):
    """Q16: finding 9 asks for the daemon whatever the size; with no extra, nothing is sent."""
    contact, _ = _contact(keeping, tmp_path)
    found = {f.number: f for f in contact.findings(daemon=True)}
    assert not found[9].held
    assert "did not go through Dataerai's daemon" in found[9].verdict
    assert "nimbus[dataerai]" in found[9].verdict


# --- refusals about the token or its user --------------------------------------------


def test_a_refusal_for_the_token_or_its_user_is_told_from_one_for_the_object():
    from nimbus.catalog.backends.dataerai_http import refused_for_the_account

    assert refused_for_the_account(DataeraiError(
        "x", status=403, detail="Token does not have the required scope."))
    assert refused_for_the_account(DataeraiError(
        "x", status=403, code="terms_acceptance_required"))
    assert not refused_for_the_account(DataeraiError(
        "x", status=403, detail="You do not have permission to perform this action."))
    assert not refused_for_the_account(DataeraiError(
        "x", status=400, detail="Token does not have the required scope."))
    assert not refused_for_the_account(ValueError("x"))


def test_terms_not_accepted_are_said_with_what_the_user_must_do(fake, token):
    """AC-0001-67 (b): read in Dataerai's code, not measured; the user accepts them in a browser."""
    fake.script("GET", "/api/me/", Scripted(403, {"code": "terms_acceptance_required",
                                                 "pending": []}))
    http = _http(fake.url)
    with pytest.raises(DataeraiError) as excinfo:
        with http.operation():
            http.request("GET", "/api/me/")
    assert "accepted the instance's terms" in str(excinfo.value)
    assert "web app" in str(excinfo.value)


def test_a_missing_allocation_is_said_with_who_can_give_one(keeping, tmp_path):
    """AC-0001-67 (c): a 400 naming the allocation at the declaration."""
    backend, asset = _kept_backend(keeping)
    keeping.script("POST", f"{ASSETS}{asset}/content/",
                   Scripted(400, {"detail": "No default allocation for this project."}))
    with pytest.raises(DataeraiError, match="administrator of the instance must give the "
                                            "project an allocation"):
        backend.attach(IDENT, _preview(tmp_path))


def test_a_file_carried_into_a_new_version_is_listed_verified_as_measured(keeping, tmp_path):
    """First live report, 9.9f to 9.9j: only the new file was declared, and both came back verified."""
    backend, asset = _kept_backend(keeping)
    first = tmp_path / "acquisition.nxs"
    first.write_bytes(b"\x89HDF\r\n" * 4)
    backend.attach(IDENT, str(first))
    backend.attach(IDENT, _preview(tmp_path))
    current = keeping.assets[asset]["current_content"]
    assert sorted(f["filename"] for f in current["files"]) == ["acquisition.nxs", "preview.png"]
    assert all(f["checksum"].startswith("sha256:") and f["checksum_verified_at"]
               for f in current["files"])


def test_the_backend_says_an_asset_exists_from_the_moment_it_does(keeping, monkeypatch):
    """N6 of the fourth review round: an upsert that failed after its asset was made said nothing of the asset."""
    project, parent = keeping.new_place()
    config = CatalogConfig(host=keeping.url, backend="dataerai", dataerai_project=project,
                           dataerai_collection=parent, timeout_s=5.0)
    backend = DataeraiCatalog(config, http=DataeraiHttp(config, token_for=lambda host: TOKEN))
    assert backend.written is None

    def fails(self, *args, **kwargs):
        raise DataeraiError("the lookup made after the create was not answered")

    # The create is answered 201 and the lookup made again fails: the asset is there.
    with monkeypatch.context() as patched:
        patched.setattr(DataeraiCatalog, "_found_alone", fails)
        with pytest.warns(RuntimeWarning), pytest.raises(DataeraiError, match="not answered"):
            backend.upsert(_record(sample_id=None))
        assert backend.written == IDENT
        assert [a for a in keeping.assets.values() if a["title"] == IDENT]

        # An upsert that fails before anything was made says none was, whatever the last made.
        patched.setattr(DataeraiCatalog, "_lookup", fails)
        with pytest.raises(DataeraiError):
            backend.upsert(_record(sample_id=None))
        assert backend.written is None

    # The asset that was found is written again, and a link then fails.
    monkeypatch.setattr(DataeraiCatalog, "_make_links", fails)
    with pytest.raises(DataeraiError):
        backend.upsert(_record(sample_id=None, links=[("parent", J)]))
    assert backend.written == IDENT

    # N5 of the fifth round: a record refused before anything is sent says none was made
    # either; it kept the identifier of the upsert before.
    with pytest.raises(ValueError, match="Nothing was sent"):
        backend.upsert(_record(identifier="NOT AN IDENTIFIER", sample_id=None))
    assert backend.written is None
