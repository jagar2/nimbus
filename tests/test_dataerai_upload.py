"""How a payload's bytes reach the storage a Dataerai transfer names, and what of it is believed.

``DataeraiHttp.put_payload`` sends one file by one ``PUT`` to the address a
transfer gave, and ``storage_address`` holds that address to the rules first.
The storage is stood for by a loopback server that does what an object store
was measured to do with a presigned ``PUT`` (first live report of 2026-12-08,
item 9): it takes the body with no ``Authorization``, answers 200 with an
``ETag``, and answers a refusal with an XML error document whose ``<Code>``
names it and whose rest may repeat the address it was asked. No test waits
in real time for a retry: the transport's ``sleep`` records the waits.
"""

from __future__ import annotations

import hashlib
import http.server
import threading
import time
from dataclasses import dataclass, field

import pytest

from nimbus.catalog import CatalogConfig
from nimbus.catalog.backends import dataerai_http
from nimbus.catalog.backends.dataerai_http import (
    DataeraiHttp,
    PayloadChanged,
    StorageAddressRefused,
    StorageFailed,
    storage_address,
)

from .fake_dataerai import COLLECTION, PROJECT, TOKEN

SIGNATURE = "5d41402abc4b2a76b9719d911017c592ae1f2b3c4d5e6f708192a3b4c5d6e7f8"


@dataclass
class Put:
    target: str
    headers: dict[str, list[str]]
    length: int
    sha256: str


@dataclass
class Storage:
    """A loopback object store: what it was sent, and how it answers each ``PUT`` in turn."""

    answers: list[tuple[int, bytes, dict[str, str]]] = field(default_factory=list)
    puts: list[Put] = field(default_factory=list)
    url: str = ""


@pytest.fixture
def storage():
    seen = Storage()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_PUT(self):
            left = int(self.headers.get("Content-Length") or 0)
            digest, length = hashlib.sha256(), 0
            while left:
                piece = self.rfile.read(min(left, 65536))
                if not piece:
                    break
                digest.update(piece)
                length += len(piece)
                left -= len(piece)
            headers: dict[str, list[str]] = {}
            for name, value in self.headers.items():
                headers.setdefault(name.lower(), []).append(value)
            seen.puts.append(Put(self.path, headers, length, digest.hexdigest()))
            status, body, extra = (seen.answers.pop(0) if seen.answers
                                   else (200, b"", {"ETag": '"abc"'}))
            self.send_response(status)
            for name, value in extra.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    seen.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield seen
    finally:
        server.shutdown()
        server.server_close()


def _http(waits: list[float] | None = None) -> DataeraiHttp:
    config = CatalogConfig(host="http://127.0.0.1:9", backend="dataerai",
                           dataerai_project=PROJECT, dataerai_collection=COLLECTION,
                           timeout_s=5.0)
    return DataeraiHttp(config, sleep=(waits if waits is not None else []).append)


def _address(storage: Storage, name: str = "acquisition.nxs"):
    return storage_address(
        f"{storage.url}/bucket/alloc/asset/content/{name}?X-Amz-Expires=3539"
        f"&X-Amz-Signature={SIGNATURE}", instance_is_loopback=True)


def _payload(tmp_path, size: int = 70001, seed: int = 6) -> tuple[str, int, str]:
    data = bytes((seed * 7 + n * 31) % 251 for n in range(size))
    path = tmp_path / "acquisition.nxs"
    path.write_bytes(data)
    return str(path), size, hashlib.sha256(data).hexdigest()


# --- the address ----------------------------------------------------------------------


def test_an_address_is_kept_with_its_path_and_query_exactly_as_given():
    """The query is the signature over path and query: a byte changed would void it."""
    url = "https://store.example.org/b/a%2Fx/acq.nxs?X-Amz-Signature=ab%2Fcd&X-Amz-Expires=3539"
    address = storage_address(url)
    assert (address.scheme, address.hostname, address.port) == ("https", "store.example.org", 443)
    assert address.target == "/b/a%2Fx/acq.nxs?X-Amz-Signature=ab%2Fcd&X-Amz-Expires=3539"
    assert address.shown == "https://store.example.org:443"


@pytest.mark.parametrize("url, why", [
    ("http://192.0.2.1/b/acq.nxs?X-Amz-Signature=" + SIGNATURE, "plain http"),
    ("an address the storage forgot to give", "space"),
    ("storage-forgot-the-address", "not an http"),
    ("https://user:pw@store.example.org/b/acq.nxs", "user or password"),
    ("https://store.example.org/b/acq.nxs#frag", "fragment"),
    ("https://store.example.org/b/../acq.nxs", ". or .."),
    ("https://store.example.org/b/%2e%2e/acq.nxs", ". or .."),
    ("https://[fe80::1%25eth0]/b/acq.nxs", "server"),
    ("https://store..example.org/b/acq.nxs", "server"),
    ("https://störe.example.org/b/acq.nxs", "printable ASCII"),
    ("https://store.example.org/b/acq nxs", "space"),
    ("https://store.example.org:0/b/acq.nxs", "port"),
    ("https://store.example.org:99999/b/acq.nxs", "port"),
    ("https://store.example.org/" + "x" * 9000, "longer"),
    (None, "not text"),
])
def test_an_address_that_breaks_the_hosts_rules_is_refused_without_quoting_it(url, why):
    with pytest.raises(StorageAddressRefused, match=why) as raised:
        storage_address(url)
    assert SIGNATURE not in str(raised.value)
    assert "store" not in str(raised.value)


def test_an_address_that_holds_the_token_is_refused_in_any_case_and_encoding(monkeypatch):
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    for url in (f"http://127.0.0.1:1/b/{TOKEN}", f"http://127.0.0.1:1/b/x?t={TOKEN.upper()}",
                "http://127.0.0.1:1/b/x?t=" + TOKEN.replace("-", "%2D")):
        with pytest.raises(StorageAddressRefused, match="token"):
            storage_address(url)
    with pytest.raises(StorageAddressRefused, match="token"):
        storage_address("http://127.0.0.1:1/b/sign-in-token-0001", token="sign-in-token-0001")


def test_an_address_that_shares_only_a_run_of_the_tokens_characters_is_taken(monkeypatch):
    """A bucket named for the site may begin as its token does; only the token whole is refused."""
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", "fake-dataerai-token-41c7")
    assert storage_address("http://127.0.0.1:1/fake-dataerai-bucket/acq.nxs",
                           instance_is_loopback=True).target == "/fake-dataerai-bucket/acq.nxs"


# --- the PUT ------------------------------------------------------------------------------


def test_the_file_goes_by_one_put_with_its_length_and_nothing_of_nimbuss_credentials(
        storage, tmp_path, monkeypatch):
    monkeypatch.setenv("NIMBUS_CATALOG_PAT", TOKEN)
    path, size, sha = _payload(tmp_path)
    _http().put_payload(_address(storage), path, size, sha)

    (put,) = storage.puts
    assert put.target == f"/bucket/alloc/asset/content/acquisition.nxs?X-Amz-Expires=3539" \
        f"&X-Amz-Signature={SIGNATURE}"
    assert (put.length, put.sha256) == (size, sha)
    assert put.headers["content-length"] == [str(size)]
    assert "authorization" not in put.headers and "cookie" not in put.headers
    assert put.headers["user-agent"][0].startswith("nimbus/")
    assert not [v for values in put.headers.values() for v in values if TOKEN in v]


def test_a_file_larger_than_a_piece_is_sent_whole(storage, tmp_path, monkeypatch):
    """Read, hashed and sent a piece at a time; the pieces are the file."""
    monkeypatch.setattr(dataerai_http, "PAYLOAD_CHUNK_BYTES", 4096)
    path, size, sha = _payload(tmp_path, size=4096 * 5 + 17)
    _http().put_payload(_address(storage), path, size, sha)
    assert [(p.length, p.sha256) for p in storage.puts] == [(size, sha)]


def test_a_file_changed_since_it_was_hashed_is_cut_short_and_said_so(storage, tmp_path):
    """The storage is never given a whole body that is not what was declared.

    The last piece is held back until the bytes before it and it are known
    to be those hashed, so a changed file leaves the body short of its
    length, which an object store does not keep.
    """
    path, size, sha = _payload(tmp_path)
    with pytest.raises(PayloadChanged, match="changed while it was uploaded"):
        _http().put_payload(_address(storage), path, size, "00" * 32)
    with pytest.raises(PayloadChanged, match="changed while it was uploaded"):
        _http().put_payload(_address(storage), path, size + 10, sha)
    with pytest.raises(PayloadChanged, match="changed while it was uploaded"):
        _http().put_payload(_address(storage), path, size - 10, sha)
    # The storage records a PUT once it has read the body to its end, in a
    # thread of its own, which may be after nimbus has raised: waited for,
    # so that the three are judged and not however many had been recorded.
    waited = time.monotonic() + 10.0
    while len(storage.puts) < 3 and time.monotonic() < waited:
        time.sleep(0.01)
    assert len(storage.puts) == 3 and all(
        p.length < int(p.headers["content-length"][0]) for p in storage.puts)


def test_a_redirect_is_not_followed(storage, tmp_path):
    storage.answers.append((307, b"", {"Location": "http://127.0.0.1:9/elsewhere"}))
    path, size, sha = _payload(tmp_path)
    with pytest.raises(StorageFailed, match="redirect") as raised:
        _http().put_payload(_address(storage), path, size, sha)
    assert raised.value.status == 307
    assert len(storage.puts) == 1


def test_a_refusal_is_shown_by_its_status_and_code_and_never_by_the_address_it_repeats(
        storage, tmp_path):
    """An S3 error repeats the address asked, signature and all; only the ``<Code>`` is kept."""
    address = _address(storage)
    document = (f"<Error><Code>AccessDenied</Code><Message>Request has expired</Message>"
                f"<Resource>{address.target}</Resource></Error>").encode()
    storage.answers.append((403, document, {"Content-Type": "application/xml"}))
    path, size, sha = _payload(tmp_path)
    with pytest.raises(StorageFailed) as raised:
        _http().put_payload(address, path, size, sha)
    said = str(raised.value)
    assert "403" in said and "AccessDenied" in said
    assert SIGNATURE not in said and "X-Amz" not in said and "/bucket/" not in said
    assert (raised.value.status, raised.value.code, raised.value.too_large) == (
        403, "AccessDenied", False)


def test_a_file_too_large_for_the_store_is_said_to_be(storage, tmp_path):
    storage.answers.append((400, b"<Error><Code>EntityTooLarge</Code></Error>", {}))
    path, size, sha = _payload(tmp_path)
    with pytest.raises(StorageFailed) as raised:
        _http().put_payload(_address(storage), path, size, sha)
    assert raised.value.too_large and raised.value.status == 400


def test_a_busy_storage_is_asked_again_after_the_backoff(storage, tmp_path):
    storage.answers.extend([(503, b"", {}), (503, b"", {"Retry-After": "2"})])
    path, size, sha = _payload(tmp_path)
    waits: list[float] = []
    _http(waits).put_payload(_address(storage), path, size, sha)
    assert len(storage.puts) == 3
    assert 0.5 <= waits[0] <= 0.625 and waits[1] == 2.0
    assert (storage.puts[-1].length, storage.puts[-1].sha256) == (size, sha)


def test_a_large_file_is_not_sent_again_and_again_to_a_storage_that_fails(
        storage, tmp_path, monkeypatch):
    """What failed tries have sent is counted, and past ``MAX_RESENT_BYTES`` the file is not sent again.

    Four tries of a 100 GB file to a storage that reads it and answers 503
    would be 400 GB sent for nothing; a small file is still tried four times.
    """
    path, size, sha = _payload(tmp_path)
    storage.answers.extend([(503, b"", {})] * 4)
    waits: list[float] = []
    with pytest.raises(StorageFailed):
        _http(waits).put_payload(_address(storage), path, size, sha)
    assert len(waits) == 3 and len(storage.puts) == 4, "under the cap: tried as before"

    storage.puts.clear()
    storage.answers[:] = [(503, b"", {})] * 4
    monkeypatch.setattr(dataerai_http, "MAX_RESENT_BYTES", size - 1)
    waits.clear()
    with pytest.raises(StorageFailed, match=f"after {size} bytes of the file had been sent") as raised:
        _http(waits).put_payload(_address(storage), path, size, sha)
    assert len(storage.puts) == 1 and waits == []
    assert raised.value.status == 503 and raised.value.__context__ is None

    # At the cap itself the file is sent once more, and no further.
    storage.puts.clear()
    storage.answers[:] = [(503, b"", {})] * 4
    monkeypatch.setattr(dataerai_http, "MAX_RESENT_BYTES", size)
    with pytest.raises(StorageFailed, match=f"after {2 * size} bytes"):
        _http().put_payload(_address(storage), path, size, sha)
    assert len(storage.puts) == 2


def test_a_storage_that_cannot_be_reached_is_tried_four_times_and_named(tmp_path):
    path, size, sha = _payload(tmp_path)
    waits: list[float] = []
    with pytest.raises(StorageFailed, match="after 4 tries") as raised:
        _http(waits).put_payload(
            storage_address("http://127.0.0.1:9/b/acq.nxs?s=1", instance_is_loopback=True),
            path, size, sha)
    assert len(waits) == 3
    assert "http://127.0.0.1:9" in str(raised.value) and "s=1" not in str(raised.value)


# --- a refusal's code ---------------------------------------------------------------------


@pytest.mark.parametrize("raw, code", [
    (b'{"detail": "Storage quota exceeded.", "code": "ERR_QUOTA_EXCEEDED"}', "ERR_QUOTA_EXCEEDED"),
    (b'{"detail": "x", "code": "statement_timeout"}', "statement_timeout"),
    (b'{"detail": "x", "code": "not a word"}', None),
    (b'{"detail": "x", "code": 7}', None),
    (b'["ERR_QUOTA_EXCEEDED"]', None),
    (b"<html>ERR_QUOTA_EXCEEDED</html>", None),
])
def test_a_refusals_code_is_kept_only_as_a_short_word(raw, code):
    """It decides what nimbus says (quota), and is never shown as the instance wrote it."""
    assert dataerai_http._code_of(raw) == code
