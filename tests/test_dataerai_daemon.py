"""A large file goes through Dataerai's daemon, where it can be used (REQ-0001, S-0001-12).

Run against ``KeepingDataerai`` and its storage, as the presigned uploads
are, with a fake of the SDK's client handed to the backend by replacing
``dataerai_daemon._sdk``: the suite keeps the real ``dataerai`` unimportable
(``tests/conftest.py``). The fake acts as the daemon was measured to act
(second live report of 2026-12-08, section D): an upload makes a new content
version holding only that call's files, each listed with a ``blake3:``
checksum; it reports each finished part to ``on_progress``; it lists its
transfers by ``transfer_id``, ``status``, ``bytes_done`` and ``src_paths``
and names no asset; a cancel removes the version of a transfer left
unfinished; and a blocked call is not woken. No test waits on the bounds
of real time: they are made short here.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
import warnings
from pathlib import Path
from typing import Any

import pytest

from nimbus.catalog import CatalogConfig, DataeraiCatalog
from nimbus.catalog.backends import dataerai_daemon
from nimbus.catalog.backends.dataerai_http import DataeraiError, DataeraiHttp

from .fake_dataerai import TOKEN, FakeStorage, KeepingDataerai
from .test_dataerai import IDENT, _record

USER = "0c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"  # the id KeepingDataerai's /api/me/ gives


class DaemonError(Exception):
    """The SDK's error: a ``code`` and a ``message`` (measured, D.15)."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message


class FakeDaemon:
    """What the fake client acts on, and what it was asked."""

    def __init__(self, keeping: KeepingDataerai, host: str):
        self.keeping = keeping
        self.server_url = host
        self.user_id = USER
        self.client_raises: BaseException | None = None
        self.auth: Any = None  # None: signed in; "hang"; or an exception to raise
        self.update: Any = "upload"  # "upload", "stall", "hang", or an exception
        self.list_hangs = False
        self.return_content: str | None = None
        self.while_uploading = None
        self.transfers: list[dict[str, Any]] = []
        self.calls: list[tuple[str, Any]] = []
        self.release = threading.Event()

    def module(self):
        daemon = self

        class Status:
            def __init__(self):
                self.user_email = "operator@example.org"
                self.user_id = daemon.user_id
                self.server_url = daemon.server_url

        class DataeraiClient:
            def __init__(self, *args, **kwargs):
                daemon.calls.append(("DataeraiClient", kwargs))
                if daemon.client_raises is not None:
                    raise daemon.client_raises

            def auth_status(self):
                daemon.calls.append(("auth_status", None))
                if daemon.auth == "hang":
                    daemon.release.wait(30)
                if isinstance(daemon.auth, BaseException):
                    raise daemon.auth
                return Status()

            def update_content(self, asset_id, paths, **kwargs):
                daemon.calls.append(("update_content", (asset_id, list(paths))))
                return daemon.upload(asset_id, list(paths), kwargs.get("on_progress"))

            def list_transfers(self):
                daemon.calls.append(("list_transfers", None))
                if daemon.list_hangs:
                    daemon.release.wait(30)
                return [{k: t[k] for k in ("transfer_id", "status", "direction", "bytes_done",
                                           "bytes_total", "chunk_count", "src_paths")}
                        for t in daemon.transfers]

            def cancel_transfer(self, transfer_id):
                daemon.calls.append(("cancel_transfer", transfer_id))
                found = [t for t in daemon.transfers if t["transfer_id"] == transfer_id]
                if not found:
                    raise DaemonError("ERR_TRANSFER_NOT_FOUND", "no such transfer")
                if found[0]["status"] not in ("complete", "cancelled") and found[0]["_content"]:
                    versions = daemon.keeping.contents.get(found[0]["_asset"], [])
                    versions[:] = [c for c in versions if c["id"] != found[0]["_content"]]
                    daemon.keeping._refresh(found[0]["_asset"])
                found[0]["status"] = "cancelled"
                return transfer_id

            def close(self):
                daemon.calls.append(("close", None))

        return type("dataerai", (), {"DataeraiClient": DataeraiClient,
                                     "DaemonError": DaemonError})

    def upload(self, asset_id, paths, on_progress):
        if isinstance(self.update, BaseException):
            raise self.update
        files = []
        for p in paths:
            data = Path(p).read_bytes()
            files.append({"filename": Path(p).name, "size": len(data),
                          "checksum": "blake3:" + hashlib.blake2s(data).hexdigest()})
        content = self.keeping.add_content(asset_id, files, status="uploading")
        transfer = {"transfer_id": str(uuid.uuid4()), "status": "active", "direction": "upload",
                    "bytes_done": 0, "bytes_total": sum(f["size"] for f in files),
                    "chunk_count": len(files), "src_paths": paths, "_asset": asset_id,
                    "_content": content}
        self.transfers.append(transfer)
        if self.update in ("stall", "hang"):
            if self.update == "stall":
                transfer["bytes_done"] = 1
                on_progress({"transfer_id": transfer["transfer_id"], "bytes_done": 1})
            self.release.wait(30)
            raise DaemonError("ERR_TIMEOUT", "released")
        if self.while_uploading is not None:
            self.while_uploading()
        for n, f in enumerate(files):
            transfer["bytes_done"] += f["size"]
            on_progress({"transfer_id": transfer["transfer_id"], "bytes_done":
                         transfer["bytes_done"], "file_index": n})
        held = next(c for c in self.keeping.contents[asset_id] if c["id"] == content)
        held["status"] = "available"
        self.keeping._refresh(asset_id)
        transfer["status"] = "complete"
        return {"transfer_id": transfer["transfer_id"], "asset_id": asset_id,
                "content_id": self.return_content or content,
                "total_bytes": transfer["bytes_total"], "chunk_count": len(files)}

    def called(self, name: str) -> list[Any]:
        return [args for call, args in self.calls if call == name]


@pytest.fixture
def keeping():
    storage = FakeStorage().start()
    with KeepingDataerai(storage=storage) as server:
        server.clock = float(int(time.time()))
        yield server
    storage.stop()


@pytest.fixture
def quick(monkeypatch):
    """The daemon's bounds made short, so a stall or a silence is seen in a moment."""
    monkeypatch.setattr(dataerai_daemon, "CALL_TIMEOUT_S", 0.5)
    monkeypatch.setattr(dataerai_daemon, "POLL_S", 0.05)
    monkeypatch.setattr(dataerai_daemon, "NO_PART_S", 0.4)
    monkeypatch.setattr(dataerai_daemon, "CLOSE_TIMEOUT_S", 0.2)


def _backend(keeping, monkeypatch, *, threshold=1000, sdk=True):
    """A backend over ``keeping`` with the record of ``IDENT`` written, its asset's ID, and the fake daemon."""
    project, parent = keeping.new_place()
    config = CatalogConfig(host=keeping.url, backend="dataerai", dataerai_project=project,
                           dataerai_collection=parent, timeout_s=5.0,
                           daemon_min_bytes=threshold)
    backend = DataeraiCatalog(config, http=DataeraiHttp(config, token_for=lambda host: TOKEN))
    with pytest.warns(RuntimeWarning):  # the measured instance lacks the nine types
        backend.upsert(_record(sample_id=None))
    asset = next(a["id"] for a in keeping.assets.values() if a["title"] == IDENT)
    daemon = FakeDaemon(keeping, keeping.url)
    if sdk:
        monkeypatch.setattr(dataerai_daemon, "_sdk", daemon.module)
    else:
        def no_sdk():
            raise ImportError("no dataerai here")
        monkeypatch.setattr(dataerai_daemon, "_sdk", no_sdk)
    monkeypatch.setattr(dataerai_daemon.shutil, "which", lambda name: None)
    return backend, asset, daemon


def _file(folder: Path, name: str, size: int, seed: int) -> Path:
    path = folder / name
    path.write_bytes(bytes((seed * 13 + n * 7) % 256 for n in range(size)))
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _writes(keeping, since: int = 0) -> list[tuple[str, str]]:
    """What nimbus wrote: every request but a GET."""
    return [(s.method, s.path) for s in keeping.seen[since:] if s.method != "GET"]


def _current(keeping, asset) -> dict[str, Any]:
    return keeping.assets[asset]["current_content"]


def _payloads(keeping, asset) -> dict[str, dict[str, Any]]:
    return {e["filename"]: e for e in keeping.assets[asset]["metadata"].get("nimbus_payloads", [])}


def _attach(backend, path) -> list[str]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        backend.attach(IDENT, str(path))
    return [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]


def _two_files_by_put(backend, keeping, tmp_path):
    """The archive and a preview uploaded by presigned PUT, below the threshold: both recorded."""
    archive = _file(tmp_path, "acquisition.nxs", 600, 1)
    preview = _file(tmp_path, "preview.png", 50, 2)
    assert _attach(backend, archive) == []
    assert _attach(backend, preview) == []
    return archive, preview


# --- which way a file goes ------------------------------------------------------------


def test_a_file_at_the_threshold_goes_through_the_daemon_with_the_records_other_files(
        keeping, tmp_path, monkeypatch):
    """Q19 (a): one call carries the new archive and the preview read again; both are recorded with what the content lists."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    archive, preview = _two_files_by_put(backend, keeping, tmp_path)
    _file(tmp_path, "acquisition.nxs", 1000, 3)
    before = len(keeping.seen)

    assert _attach(backend, archive) == []

    assert daemon.called("update_content") == [(asset, [str(archive), str(preview)])]
    writes = _writes(keeping, before)
    assert writes == [("POST", f"/api/assets/{asset}/merge-metadata/")], writes
    listed = {f["filename"]: f for f in _current(keeping, asset)["files"]}
    assert sorted(listed) == ["acquisition.nxs", "preview.png"]
    entries = _payloads(keeping, asset)
    for name, path in (("acquisition.nxs", archive), ("preview.png", preview)):
        assert entries[name]["checksum"] == listed[name]["checksum"]
        assert entries[name]["checksum"].startswith("blake3:")
        assert entries[name]["sha256"] == _sha(path)
        assert entries[name]["source"] == str(path)
    assert daemon.called("close"), "the client was left open"


def test_a_file_the_daemon_sent_is_found_unchanged_by_its_recorded_checksum(
        keeping, tmp_path, monkeypatch):
    """The ``blake3:`` checksum is tied to the file's SHA-256 by its entry, so attaching again sends nothing."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    archive, preview = _two_files_by_put(backend, keeping, tmp_path)
    _file(tmp_path, "acquisition.nxs", 1000, 3)
    _attach(backend, archive)
    before, uploads = len(keeping.seen), len(daemon.called("update_content"))

    assert _attach(backend, preview) == []
    assert _attach(backend, archive) == []

    assert _writes(keeping, before) == []
    assert len(daemon.called("update_content")) == uploads


def test_a_record_another_process_uploaded_to_first_is_not_given_to_the_daemon(
        keeping, tmp_path, monkeypatch):
    """A daemon upload has no base to be refused on: nimbus looks again before it, and stops.

    The other files to send again were chosen from the version that was
    current; where another process made a newer one meanwhile, a daemon
    upload would drop what that process added, with nothing to say so.
    """
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    _two_files_by_put(backend, keeping, tmp_path)
    archive = _file(tmp_path, "acquisition.nxs", 1000, 3)
    reach = dataerai_daemon.reach

    def reach_while_another_uploads(*args, **kwargs):
        reached = reach(*args, **kwargs)
        keeping.add_content(asset, [{"filename": "theirs.bin", "size": 3,
                                     "checksum": "sha256:" + "ab" * 32}])
        return reached

    monkeypatch.setattr(dataerai_daemon, "reach", reach_while_another_uploads)
    was = _current(keeping, asset)["id"]
    before = len(keeping.seen)
    with pytest.raises(DataeraiError, match="changed while nimbus prepared the upload") as raised:
        _attach(backend, archive)
    assert was in str(raised.value) and "Nothing of the file was sent" in str(raised.value)
    assert raised.value.__context__ is None
    assert daemon.called("update_content") == [] and _writes(keeping, before) == []
    assert [f["filename"] for f in _current(keeping, asset)["files"]] == ["theirs.bin"]
    assert daemon.called("close"), "the client was left open"


def test_a_version_that_appears_while_the_daemon_uploads_is_warned_of(
        keeping, tmp_path, monkeypatch):
    """What cannot be prevented is said: the other process's file is not in the current content."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    _two_files_by_put(backend, keeping, tmp_path)
    archive = _file(tmp_path, "acquisition.nxs", 1000, 3)
    theirs: list[str] = []

    def another_upload_finishes_first():
        theirs.append(keeping.add_content(
            asset, [{"filename": "theirs.bin", "size": 3, "checksum": "sha256:" + "ab" * 32}]))
        # Made before the daemon's version became available, so the daemon's
        # is the later one and the current: the case nothing else catches.
        versions = keeping.contents[asset]
        versions.insert(len(versions) - 2, versions.pop())

    daemon.while_uploading = another_upload_finishes_first

    said = _attach(backend, archive)

    assert len(said) == 1 and "1 other content version(s) appeared" in said[0], said
    assert theirs[0] in said[0] and "attach that file again" in said[0]
    assert sorted(f["filename"] for f in _current(keeping, asset)["files"]) == [
        "acquisition.nxs", "preview.png"]


def test_a_file_below_the_threshold_never_asks_for_the_daemon(keeping, tmp_path, monkeypatch):
    """Under ``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES`` the client is not even made."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    path = _file(tmp_path, "acquisition.nxs", 999, 4)

    assert _attach(backend, path) == []

    assert daemon.calls == []
    assert _current(keeping, asset)["files"][0]["checksum"] == f"sha256:{_sha(path)}"


def test_without_the_extra_a_large_file_goes_by_put_and_nothing_is_said(
        keeping, tmp_path, monkeypatch):
    """Q18 (a): a control PC without ``dataerai`` deposits as before; that is a configuration, not a fault."""
    backend, asset, _ = _backend(keeping, monkeypatch, threshold=0, sdk=False)
    path = _file(tmp_path, "acquisition.nxs", 10, 5)

    assert _attach(backend, path) == []

    assert _current(keeping, asset)["files"][0]["checksum"] == f"sha256:{_sha(path)}"


@pytest.mark.parametrize("setup, said", [
    (lambda d: setattr(d, "client_raises", FileNotFoundError("no socket")), "dataerai-cli"),
    (lambda d: setattr(d, "client_raises", RuntimeError("Spawned daemon exited")),
     "could not be started or reached"),
    (lambda d: setattr(d, "auth", DaemonError("ERR_AUTH_REAUTH_REQUIRED", "x")),
     "dataerai auth login"),
    (lambda d: setattr(d, "server_url", "https://dataerai.example.org"),
     "https://dataerai.example.org"),
    (lambda d: setattr(d, "user_id", "0b7c2d4e-5f6a-4b8c-9d0e-1f2a3b4c5d6e"), "another user"),
    (lambda d: setattr(d, "user_id", "not-a-uuid"), "does not name by an ID"),
    (lambda d: setattr(d, "auth", "hang"), "did not answer"),
], ids=["no-daemon", "exited", "not-signed-in", "other-server", "other-user", "no-user-id",
        "auth-hangs"])
def test_a_daemon_that_cannot_be_used_costs_a_warning_and_the_file_goes_by_put(
        setup, said, keeping, tmp_path, monkeypatch, quick):
    """Before the upload is asked for, nothing about the daemon costs the upload (Q18)."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    setup(daemon)
    path = _file(tmp_path, "acquisition.nxs", 10, 6)

    told = _attach(backend, path)
    daemon.release.set()

    assert daemon.called("update_content") == []
    assert len(told) == 1 and "daemon" in told[0] and said in told[0], told
    assert "presigned PUT" in told[0]
    assert _current(keeping, asset)["files"][0]["checksum"] == f"sha256:{_sha(path)}"


@pytest.mark.parametrize("change, said", [
    ("gone", "not found"),
    ("changed", "changed since it was uploaded"),
    ("no-entry", "no entry"),
], ids=["gone", "changed", "no-entry"])
def test_where_another_file_cannot_be_sent_again_the_daemon_is_not_used(
        change, said, keeping, tmp_path, monkeypatch):
    """Q19 (a): the archive goes by PUT on the current version, which keeps the preview, and the warning names it."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=1000)
    archive, preview = _two_files_by_put(backend, keeping, tmp_path)
    base = _current(keeping, asset)["id"]
    if change == "gone":
        preview.unlink()
    elif change == "changed":
        _file(tmp_path, "preview.png", 50, 9)
    else:
        keeping.assets[asset]["metadata"]["nimbus_payloads"] = [
            e for e in keeping.assets[asset]["metadata"]["nimbus_payloads"]
            if e["filename"] != "preview.png"]
    _file(tmp_path, "acquisition.nxs", 1000, 3)
    before = len(keeping.seen)

    told = _attach(backend, archive)

    assert daemon.called("update_content") == []
    assert len(told) == 1 and "'preview.png'" in told[0] and said in told[0], told
    declared = [s for s in keeping.seen[before:]
                if s.method == "POST" and s.path == f"/api/assets/{asset}/content/"]
    assert json.loads(declared[0].body)["base_content_id"] == base
    assert sorted(f["filename"] for f in _current(keeping, asset)["files"]) == [
        "acquisition.nxs", "preview.png"]


def test_a_paused_transfer_of_the_file_is_cancelled_before_the_upload(
        keeping, tmp_path, monkeypatch):
    """Q20: what a restarted daemon lists ``paused`` for this file is cancelled, which removes its version; another file's is left."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    path = _file(tmp_path, "acquisition.nxs", 10, 7)
    stuck = keeping.add_content(asset, [{"filename": "acquisition.nxs", "size": 10}],
                                status="uploading")
    daemon.transfers = [
        {"transfer_id": "t-paused", "status": "paused", "direction": "upload", "bytes_done": 0,
         "bytes_total": 10, "chunk_count": 1, "src_paths": [str(path)], "_asset": asset,
         "_content": stuck},
        {"transfer_id": "t-other", "status": "paused", "direction": "upload", "bytes_done": 0,
         "bytes_total": 10, "chunk_count": 1, "src_paths": [str(tmp_path / "other.nxs")],
         "_asset": asset, "_content": None}]

    assert _attach(backend, path) == []

    assert daemon.called("cancel_transfer") == ["t-paused"]
    names = [c for c, _ in daemon.calls]
    assert names.index("cancel_transfer") < names.index("update_content")
    assert [c for c in keeping.contents[asset] if c["status"] == "uploading"] == []
    assert _current(keeping, asset)["status"] == "available"


# --- an upload the daemon took ------------------------------------------------------


@pytest.mark.parametrize("error, said", [
    (DaemonError("ERR_QUOTA_EXCEEDED", "quota"), "quota"),
    (DaemonError("ERR_SERVER_ERROR", "create asset content: POST asset content: HTTP 403: "
                 "You do not have permission to perform this action."), "may not upload"),
    (DaemonError("storage_error", "A storage operation failed."), "storage refused"),
    (ConnectionResetError("gone"), "ConnectionResetError"),
], ids=["quota", "permission", "storage", "connection"])
def test_a_refusal_of_the_daemon_fails_the_attach_and_nothing_is_sent_another_way(
        error, said, keeping, tmp_path, monkeypatch):
    """Bytes may have moved: no PUT of nimbus's own follows, and nothing is recorded."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    daemon.update = error
    path = _file(tmp_path, "acquisition.nxs", 10, 8)
    before = len(keeping.seen)

    with pytest.raises(DataeraiError) as raised:
        backend.attach(IDENT, str(path))

    assert said in str(raised.value), str(raised.value)
    assert "acquisition.nxs" in str(raised.value)
    assert _writes(keeping, before) == []
    assert keeping.storage.objects == {}


def test_an_upload_that_finishes_no_part_is_cancelled_and_fails(keeping, tmp_path, monkeypatch,
                                                                quick):
    """AC-0001-97 (d), in short: the stalled transfer is cancelled, which removes its version."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    daemon.update = "stall"
    path = _file(tmp_path, "acquisition.nxs", 10, 9)

    try:
        with pytest.raises(DataeraiError, match="finished no part"):
            backend.attach(IDENT, str(path))
    finally:
        daemon.release.set()

    assert daemon.called("cancel_transfer") == [daemon.transfers[0]["transfer_id"]]
    assert keeping.contents.get(asset, []) == []


def test_a_daemon_that_stops_answering_fails_the_attach_within_its_bound(
        keeping, tmp_path, monkeypatch, quick):
    """AC-0001-97 (e), in short: a question it does not answer ends the wait; nothing is cancelled, nothing sent."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    daemon.update = "hang"
    path = _file(tmp_path, "acquisition.nxs", 10, 10)
    real = daemon.module

    def module():
        made = real()
        listing = made.DataeraiClient.list_transfers

        def list_transfers(self):
            if daemon.called("update_content"):
                daemon.list_hangs = True
            return listing(self)

        made.DataeraiClient.list_transfers = list_transfers
        return made

    monkeypatch.setattr(dataerai_daemon, "_sdk", module)
    started = time.monotonic()
    try:
        with pytest.raises(DataeraiError, match="stopped answering"):
            backend.attach(IDENT, str(path))
    finally:
        daemon.release.set()

    assert time.monotonic() - started < 5
    assert daemon.called("cancel_transfer") == []
    assert keeping.storage.objects == {}


@pytest.mark.parametrize("case", ["another-content", "file-changed-meanwhile"])
def test_an_upload_the_content_does_not_show_as_sent_is_not_recorded(
        case, keeping, tmp_path, monkeypatch):
    """Believed only when the version named is current and lists the file, and the bytes did not move under it."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    path = _file(tmp_path, "acquisition.nxs", 10, 11)
    if case == "another-content":
        daemon.return_content = str(uuid.uuid4())
        match = "is not shown"
    else:
        daemon.while_uploading = lambda: _file(tmp_path, "acquisition.nxs", 10, 12)
        match = "changed on disk"

    with pytest.raises(DataeraiError, match=match):
        backend.attach(IDENT, str(path))

    assert "acquisition.nxs" not in _payloads(keeping, asset)


# --- what is shown of what the daemon says --------------------------------------------


def test_a_message_of_the_daemon_is_shown_without_any_long_run_that_could_be_a_secret():
    """A refresh token nimbus does not know is hidden by its shape, however the text splits it."""
    secret = "stand-in-refresh-token-9d2f4b6a81c3e7"
    for text in (f"Authorization: Bearer {secret}; refused",
                 f"Bearer {secret[:15]}\x1b[31m{secret[15:]}",
                 f"Bearer {secret[:15]}​{secret[15:]}",
                 f"Bearer {secret[:11]}\n{secret[11:22]}\n{secret[22:]}"):
        said = dataerai_daemon.said_by_daemon(text)
        squeezed = said.replace(" ", "").lower()
        assert not any(secret[n:n + 12].lower() in squeezed for n in range(len(secret) - 11)), \
            said
    assert dataerai_daemon.said_by_daemon("HTTP 403: You do not have permission.") == \
        "HTTP 403: You do not have permission."
    assert len(dataerai_daemon.said_by_daemon("word " * 200)) <= 300


@pytest.mark.parametrize("code, shown", [
    ("ERR_SERVER_ERROR", "ERR_SERVER_ERROR"), ("storage_error", "storage_error"),
    ("ERR_AUTH_REAUTH_REQUIRED", "ERR_AUTH_REAUTH_REQUIRED"),
    ("stand-in-refresh-token", None), ("abcdefghijklmnopqrst", None), (5, None), (None, None),
])
def test_a_code_is_shown_only_where_it_has_the_shape_of_the_daemons_codes(code, shown):
    assert dataerai_daemon.code_of(DaemonError(code)) == shown


def test_nimbus_gives_the_daemon_nothing_of_its_own(keeping, tmp_path, monkeypatch):
    """The client is made with no token, and no call is given one: the daemon uses its own sign-in."""
    backend, asset, daemon = _backend(keeping, monkeypatch, threshold=0)
    path = _file(tmp_path, "acquisition.nxs", 10, 13)

    _attach(backend, path)

    assert TOKEN not in repr(daemon.calls)
    assert daemon.called("DataeraiClient") == [{}]
