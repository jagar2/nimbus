"""The stand-in SDK: a package named ``dataerai`` a test puts on the import path.

Shared by the acceptance tests of every story of REQ-0001 that reaches
Dataerai's SDK. It offers what the measured SDK (``dataerai-sdk`` 0.3.1,
second live report of 2026-12-08, section D, and transcript items D.5, D.9,
D.12d, D.15) offers, and no more:

* ``dataerai.rest.resolve_token(explicit=None, *, allow_refresh=True,
  http_client=None) -> str`` and ``dataerai.rest.resolve_server_url(explicit=None)
  -> str``. Measured (D.5, and the summary of public SDK functions after D.16):
  each gives a text, or raises ``dataerai.rest.auth.AuthError`` when there is
  no sign-in (D.5a). An explicit argument wins over everything.
* ``dataerai.rest.credentials_path() -> Path``: where the SDK reads a stored
  sign-in from, ``dataerai/credentials`` under ``XDG_CONFIG_HOME`` or else
  ``~/.config`` (measured on Linux, D.5a to D.5n: every run names it).
* ``dataerai.DataeraiClient`` with ``auth_status()``, ``update_content()``,
  ``list_transfers()`` and ``cancel_transfer()``; ``dataerai.DaemonError``
  with its ``code`` (D.15). Without a daemon in the settings none of them
  acts: each call is recorded, ``auth_status()`` answers the sign-in it holds,
  and the others raise ``DaemonError`` with the code ``ERR_SERVER_ERROR``
  (D.15: the code the daemon gives for most failures). With one, they act as
  the daemon was measured to (below).

None of Dataerai's own code or text is in it. It is written into a folder of
pytest's temporary tree by ``install``, with its behaviour in a JSON file
beside it (``stand_in.json``), and records every call, one JSON line each, in
``calls.jsonl`` beside it, so a test in this process or a child sees them.
Each record says when the call was made (``at``, ``time.time()``), which of
the texts the settings name under ``watch`` its arguments hold (``holds``,
without regard to case), and the names of the environment variables that
hold one (``env_holds``); a record of ``DataeraiClient`` also names those of
the environment the daemon it would start would get (``daemon_env_holds``:
the process's, with an ``env`` argument laid over it). No value of the
environment is written down. A call that returns writes an ``answered``
record when it does.

**The daemon (S-0001-12).** With ``daemon`` in the settings, the client acts
as the daemon was measured to act (second live report, section D, and
transcript items D.9 to D.15); without it, as above, so the stories before
S-0001-12 see what they saw. The daemon has a sign-in of its own (``token``,
which the server must accept, and ``server``, where it acts) and never asks
nimbus for one. What it does, and where each comes from:

* ``DataeraiClient(...)`` connects, or raises what ``client_raises`` names:
  ``FileNotFoundError`` or ``ConnectionRefusedError`` with no daemon and no
  binary (D.9a to D.9c), or the ``RuntimeError`` of a daemon that exits as it
  is spawned (the criterion's text; read in the SDK's code, not provoked).
* ``auth_status()`` gives ``user_email``, ``user_id``, ``server_url`` and
  ``expires_at`` (D.9d, D.15c), or raises ``DaemonError`` with the code and
  message given (``ERR_AUTH_REAUTH_REQUIRED`` without a live sign-in: D.15e),
  or, set to ``"hang"``, does not return.
* ``update_content(asset_id, [paths])`` makes a new content version holding
  only that call's files, each listed with a ``blake3:`` checksum, and returns
  ``{transfer_id, asset_id, content_id, total_bytes, chunk_count}`` (D.10,
  D.11e to D.11g, D.12d). It does so over the server's REST API with its own
  token: a declaration with no ``base_content_id``, a transfer, one ``PUT`` a
  file to the address the transfer gives, the completion. (The real daemon
  sends parts with the transfer's storage credentials; the storage keeps the
  same file either way.) BLAKE3 is not in Python's standard library, so the
  stand-in's ``blake3:`` value is a BLAKE2s digest of the file, 64 hex
  digits: nimbus can copy it, as it copies what the content lists, but not
  recompute it. ``on_progress``, where given, is called after each file with
  the fields of a measured progress event (D.11e: ``transfer_id``,
  ``bytes_done``, ``bytes_total``, ``chunk_index``, ``chunk_count``,
  ``rate_bps``, ``file_index``, ``file_name``), as a mapping whose fields are
  also attributes. ``update_content`` set to ``{"raise": code, "message":
  text}`` raises ``DaemonError`` before any byte moves (D.15b, D.15f: the
  quota and permission refusals leave no version; the code of a 403 is
  ``ERR_SERVER_ERROR``); to ``"stall"`` it declares and opens the transfer,
  reports one part of half the bytes, and then nothing; to ``"hang"`` it
  declares, opens the transfer and reports nothing. A stalled or hung call
  is not woken by a cancel: measured, a blocked call was not woken when its
  daemon died and raised only at its own ``transfer_timeout_s`` (D.14j); what
  a cancel does to it was not measured. ``return_content_id`` makes it return
  another ID than the version it made.
* ``list_transfers()`` lists the daemon's transfers with the measured fields
  and no others (D.11b): ``transfer_id``, ``status``, ``direction``,
  ``bytes_done``, ``bytes_total``, ``chunk_count``, ``src_paths``. It names
  no asset and no content version. ``transfers`` in the settings are ones
  the daemon already holds, as a restarted daemon registers an interrupted
  transfer as ``paused`` (D.11a, D.14h). A finished one is ``complete``.
* ``cancel_transfer(id)`` returns the ID; the transfer is ``cancelled`` and
  its unfinished version is removed (D.13c, D.14i'). An unknown one raises
  ``DaemonError`` ``ERR_TRANSFER_NOT_FOUND`` (D.15 table).
* ``stop_answering_after_s``: that many seconds after ``update_content`` was
  called, the daemon stops answering: every call, from then on, blocks and
  never returns (standing for a daemon that hangs; a killed one was measured
  to leave its client's call blocked, D.14j).

A call that blocks ends when the test ends (``StandInSdk.release``), or after
``block_cap_s`` (900 s), raising ``DaemonTimeoutError``, so no thread of the
test outlives it for long.

Two modes:

* ``"given"``: ``token`` (a text, or a list of texts given one per call, the
  last repeated), ``server_url``, and ``signed_in``. Without a sign-in both
  functions raise ``AuthError``, as measured with nothing configured (D.5a).
* ``"environment"``: the SDK's own resolution, as measured (D.5): an explicit
  argument, then ``DATAERAI_TOKEN`` / ``DATAERAI_SERVER``, then
  ``DATAERAI_CREDENTIALS_JSON``, then the file ``dataerai/credentials`` under
  ``XDG_CONFIG_HOME`` (or ``~/.config``). The keyring branch was not measured
  and is not modelled.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

#: The token of the daemon's own stored sign-in: never nimbus's.
DAEMON_TOKEN = "stand-in-daemon-sign-in-3c9e5a71b4"

_INIT = r'''
"""Stand-in for Dataerai's SDK, written by nimbus's acceptance tests."""
from ._stand_in import record as _record, settings as _settings
from ._errors import DaemonError, DaemonTimeoutError
from . import _daemon

__version__ = "0.3.1+stand-in"


class AuthStatus:
    def __init__(self, user_email, user_id, server_url, expires_at):
        self.user_email = user_email
        self.user_id = user_id
        self.server_url = server_url
        self.expires_at = expires_at


class DataeraiClient:
    def __init__(self, *args, **kwargs):
        _record("DataeraiClient", [str(a) for a in args], sorted(kwargs), given=(args, kwargs),
                daemon_env=kwargs.get("env"),
                # The real client starts a daemon itself unless told not to
                # (``auto_start``, True where not given: read in the SDK).
                auto_start=bool(kwargs.get("auto_start", True)))
        if _daemon.conf() is not None:
            _daemon.connect()

    def auth_status(self):
        _record("auth_status", [], [])
        if _daemon.conf() is not None:
            return _daemon.answered("auth_status", _daemon.auth_status(AuthStatus))
        s = _settings()
        if not s.get("signed_in", True):
            raise DaemonError("ERR_AUTH_REAUTH_REQUIRED", "the stand-in holds no sign-in")
        return AuthStatus(s.get("user_email", "operator@example.org"),
                          s.get("user_id", "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01"),
                          s.get("server_url"), None)

    def update_content(self, asset_id, local_path, **kwargs):
        _record("update_content", [str(asset_id), [str(p) for p in local_path]
                                   if isinstance(local_path, (list, tuple)) else str(local_path)],
                sorted(kwargs), given=(asset_id, local_path, kwargs))
        if _daemon.conf() is not None:
            return _daemon.answered("update_content",
                                    _daemon.update_content(asset_id, local_path, **kwargs))
        raise DaemonError("ERR_SERVER_ERROR", "not modelled by the stand-in in this story")

    def list_transfers(self, *args, **kwargs):
        _record("list_transfers", list(args), sorted(kwargs), given=(args, kwargs))
        if _daemon.conf() is not None:
            return _daemon.answered("list_transfers", _daemon.list_transfers())
        raise DaemonError("ERR_SERVER_ERROR", "not modelled by the stand-in in this story")

    def cancel_transfer(self, transfer_id, *args, **kwargs):
        _record("cancel_transfer", [str(transfer_id)], sorted(kwargs),
                given=(transfer_id, args, kwargs))
        if _daemon.conf() is not None:
            return _daemon.answered("cancel_transfer", _daemon.cancel_transfer(str(transfer_id)))
        raise DaemonError("ERR_SERVER_ERROR", "not modelled by the stand-in in this story")

    def close(self):
        _record("close", [], [])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
'''

_ERRORS = r'''
class DaemonError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message)
        self.code = code
        self.message = message


class DaemonTimeoutError(DaemonError):
    pass
'''

_STAND_IN = r'''
import json, os, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
_lock = threading.Lock()
_given = {"n": 0}


def settings():
    return json.loads((HERE / "stand_in.json").read_text(encoding="utf-8"))


def _holding(text, watch):
    lowered = text.lower()
    return [n for n, secret in enumerate(watch) if secret and secret.lower() in lowered]


def _env_holding(env, watch):
    return sorted(k for k, v in env.items() if _holding(f"{k}={v}", watch))


def record(name, args, kwargs, given=None, daemon_env=None, **more):
    watch = settings().get("watch") or []
    entry = {"call": name, "args": args, "kwargs": kwargs, "at": time.time(),
             "holds": _holding(repr(given), watch) if given is not None else [],
             "env_holds": _env_holding(dict(os.environ), watch)}
    if name == "DataeraiClient":
        env = dict(os.environ)
        if isinstance(daemon_env, dict):
            env.update({str(k): str(v) for k, v in daemon_env.items()})
        entry["daemon_env_holds"] = _env_holding(env, watch)
    entry.update(more)
    with _lock:
        with open(HERE / "calls.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


def next_token():
    token = settings().get("token")
    if isinstance(token, list):
        with _lock:
            i = min(_given["n"], len(token) - 1)
            _given["n"] += 1
        return token[i]
    return token
'''

_DAEMON = r'''
"""The stand-in's daemon: how it acts on the server, as measured. See the module that writes it."""
import hashlib, json, os, threading, time, urllib.error, urllib.request
from pathlib import Path

from ._errors import DaemonError, DaemonTimeoutError
from ._stand_in import HERE, record, settings

_lock = threading.RLock()
_STATE = HERE / "daemon_state.json"
_PUBLIC = ("transfer_id", "status", "direction", "bytes_done", "bytes_total", "chunk_count",
           "src_paths")
_RAISABLE = {"FileNotFoundError": FileNotFoundError,
             "ConnectionRefusedError": ConnectionRefusedError,
             "RuntimeError": RuntimeError}


def conf():
    return settings().get("daemon")


def _released():
    return (HERE / "released").exists()


def _block(why):
    end = time.time() + float(conf().get("block_cap_s", 900))
    while not _released() and time.time() < end:
        time.sleep(0.05)
    raise DaemonTimeoutError("ERR_TIMEOUT", f"the stand-in daemon gave no answer: {why}")


def _state():
    with _lock:
        try:
            return json.loads(_STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"transfers": [dict(t) for t in conf().get("transfers", [])],
                    "update_started": None}


def _save(state):
    with _lock:
        _STATE.write_text(json.dumps(state), encoding="utf-8")


def _gate(name):
    """Once the daemon has stopped answering, no call is answered again."""
    after = conf().get("stop_answering_after_s")
    started = _state().get("update_started")
    if after is not None and started is not None and time.time() >= started + float(after):
        _block(f"{name}: it stopped answering")


def answered(name, result):
    record("answered", [name], [])
    return result


def connect():
    _gate("connect")
    raised = conf().get("client_raises")
    if raised:
        raise _RAISABLE[raised["type"]](raised["message"])


def auth_status(make):
    _gate("auth_status")
    c = conf()
    mode = c.get("auth_status", "ok")
    if mode == "hang":
        _block("auth_status")
    if isinstance(mode, dict):
        raise DaemonError(mode["raise"], mode.get("message", ""))
    return make(c.get("user_email", "operator@example.org"),
                c.get("user_id", "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01"),
                c.get("server_url", c["server"]), "0001-01-01 00:00:00+00:00")


def _http(method, url, body=None, data=None, token=True):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {conf()['token']}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as answer:
            raw = answer.read()
    except urllib.error.HTTPError as exc:
        raise DaemonError("ERR_SERVER_ERROR", f"{method} {url.split('?')[0]}: HTTP {exc.code}")
    except OSError as exc:
        raise DaemonError("ERR_SERVER_ERROR", f"{method}: {exc}")
    return json.loads(raw) if raw else None


class Progress(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


def _progress(callback, event):
    record("progress", [event["bytes_done"], event["bytes_total"]], [])
    if callback is not None:
        callback(Progress(event))


def _set(transfer_id, **changes):
    with _lock:
        state = _state()
        for t in state["transfers"]:
            if t["transfer_id"] == transfer_id:
                t.update(changes)
        _save(state)


def update_content(asset_id, local_path, **kwargs):
    _gate("update_content")
    c = conf()
    mode = c.get("update_content", "upload")
    if isinstance(mode, dict):
        raise DaemonError(mode["raise"], mode.get("message", ""))
    paths = [str(p) for p in local_path] if isinstance(local_path, (list, tuple)) \
        else [str(local_path)]
    server = c["server"].rstrip("/")
    files, blobs = [], []
    for p in paths:
        data = Path(p).read_bytes()
        blobs.append(data)
        files.append({"filename": os.path.basename(p), "size": len(data),
                      "checksum": "blake3:" + hashlib.blake2s(data).hexdigest()})
    total = sum(f["size"] for f in files)
    content = _http("POST", f"{server}/api/assets/{asset_id}/content/", {"files": files})
    transfer = _http("POST", f"{server}/api/transfers/", {
        "content_id": content["id"], "type": "upload",
        "files": [f["filename"] for f in files], "supported_protocols": ["s3-presigned"]})
    tid = transfer["transfer_id"]
    with _lock:
        state = _state()
        state["transfers"].append({
            "transfer_id": tid, "status": "active", "direction": "upload", "bytes_done": 0,
            "bytes_total": total, "chunk_count": len(files), "src_paths": paths,
            "_asset": str(asset_id), "_content": content["id"]})
        state["update_started"] = time.time()
        _save(state)
    callback = kwargs.get("on_progress")

    def _event(done, n):
        return {"transfer_id": tid, "bytes_done": done, "bytes_total": total, "chunk_index": n,
                "chunk_count": len(files), "rate_bps": 1048576.0, "file_index": n,
                "file_name": files[n]["filename"]}

    if mode == "stall":
        half = total // 2
        _set(tid, bytes_done=half)
        _progress(callback, _event(half, 0))
        _block("update_content: no part finishes")
    if mode == "hang":
        _block("update_content: the daemon hangs")
    addresses = {f.get("filename"): f.get("put_url") for f in transfer.get("files", [])}
    done = 0
    for n, (entry, data) in enumerate(zip(files, blobs)):
        _http("PUT", addresses[entry["filename"]], data=data, token=False)
        done += entry["size"]
        _set(tid, bytes_done=done)
        _progress(callback, _event(done, n))
    finished = _http("POST", f"{server}/api/transfers/{tid}/complete/", {})
    if (finished or {}).get("status") != "completed":
        _set(tid, status="failed")
        raise DaemonError("storage_error", "the stand-in's completion was refused")
    _set(tid, status="complete")
    return {"transfer_id": tid, "asset_id": str(asset_id),
            "content_id": c.get("return_content_id") or content["id"],
            "total_bytes": total, "chunk_count": len(files)}


def list_transfers():
    _gate("list_transfers")
    return [{k: t.get(k) for k in _PUBLIC} for t in _state()["transfers"]]


def cancel_transfer(transfer_id):
    _gate("cancel_transfer")
    with _lock:
        state = _state()
        found = [t for t in state["transfers"] if t["transfer_id"] == transfer_id]
        if not found:
            raise DaemonError("ERR_TRANSFER_NOT_FOUND", f"no transfer {transfer_id}")
        transfer = found[0]
        unfinished = transfer["status"] not in ("complete", "cancelled", "failed")
        transfer["status"] = "cancelled"
        _save(state)
    if unfinished and transfer.get("_content"):
        try:
            _http("DELETE", f"{conf()['server'].rstrip('/')}/api/assets/{transfer['_asset']}"
                            f"/content/{transfer['_content']}/")
        except DaemonError:
            pass
    return transfer_id
'''

_REST_INIT = r'''
"""Stand-in for ``dataerai.rest``: how the SDK finds a server and a token."""
import json, os
from pathlib import Path

from .._stand_in import next_token, record, settings
from .auth import AuthError

__all__ = ["AuthError", "credentials_path", "resolve_token", "resolve_server_url"]


def credentials_path():
    record("credentials_path", [], [])
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "dataerai" / "credentials"


def _stored():
    raw = os.environ.get("DATAERAI_CREDENTIALS_JSON")
    if raw:
        try:
            return json.loads(raw)
        except ValueError:
            return None
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    path = Path(base) / "dataerai" / "credentials"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def resolve_token(explicit=None, *, allow_refresh=True, http_client=None):
    record("resolve_token", ["<explicit>" if explicit else None], [],
           given=(explicit, allow_refresh, http_client))
    if explicit:
        return explicit
    s = settings()
    if s.get("mode") == "environment":
        token = os.environ.get("DATAERAI_TOKEN") or (_stored() or {}).get("access_token")
        if token:
            return token
        raise AuthError("the stand-in finds no sign-in in this environment")
    if not s.get("signed_in", True):
        raise AuthError("the stand-in holds no sign-in")
    return next_token()


def resolve_server_url(explicit=None):
    record("resolve_server_url", [explicit], [])
    if explicit:
        return explicit
    s = settings()
    if s.get("mode") == "environment":
        url = os.environ.get("DATAERAI_SERVER") or (_stored() or {}).get("server_url")
        if url:
            return url
        raise AuthError("the stand-in finds no server in this environment")
    if not s.get("signed_in", True):
        raise AuthError("the stand-in holds no sign-in")
    return s["server_url"]
'''

_REST_AUTH = r'''
class AuthError(Exception):
    pass
'''


class StandInSdk:
    """A stand-in SDK written to ``root``: ``root`` goes on the import path."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def configure(self, **settings: Any) -> "StandInSdk":
        (self.root / "stand_in.json").write_text(json.dumps(settings), encoding="utf-8")
        return self

    def calls(self, name: str | None = None) -> list[dict[str, Any]]:
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        seen = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        return [c for c in seen if name is None or c["call"] == name]

    def answers(self, name: str | None = None) -> list[float]:
        """When each call (of ``name``, where given) returned, by ``time.time()``."""
        return [c["at"] for c in self.calls("answered") if name is None or c["args"] == [name]]

    def daemon(self, server_url: str, /, **behaviour: Any) -> "StandInSdk":
        """Give the stand-in a daemon signed in to ``server_url`` as the server's user, with
        its own token (``DAEMON_TOKEN``), behaving as ``behaviour`` says (see the module).

        The server must accept ``DAEMON_TOKEN``. Other settings are kept.
        """
        path = self.root / "stand_in.json"
        settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        settings["daemon"] = {"server": server_url, "token": DAEMON_TOKEN, **behaviour}
        (self.root / "daemon_state.json").unlink(missing_ok=True)
        return self.configure(**settings)

    def transfers(self) -> list[dict[str, Any]]:
        """The daemon's transfers as it keeps them, with the asset and version of each."""
        path = self.root / "daemon_state.json"
        if not path.exists():
            return []
        return list(json.loads(path.read_text(encoding="utf-8")).get("transfers", []))

    def release(self) -> None:
        """End every call of the stand-in that blocks; it raises ``DaemonTimeoutError``."""
        (self.root / "released").write_text("released\n", encoding="utf-8")


def install(root: Path, **settings: Any) -> StandInSdk:
    """Write the package ``dataerai`` under ``root``, configured with ``settings``."""
    package = root / "dataerai"
    (package / "rest").mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(_INIT, encoding="utf-8")
    (package / "_errors.py").write_text(_ERRORS, encoding="utf-8")
    (package / "_stand_in.py").write_text(_STAND_IN, encoding="utf-8")
    (package / "_daemon.py").write_text(_DAEMON, encoding="utf-8")
    (package / "rest" / "__init__.py").write_text(_REST_INIT, encoding="utf-8")
    (package / "rest" / "auth.py").write_text(_REST_AUTH, encoding="utf-8")
    return StandInSdk(root).configure(**settings)


def forget_dataerai_modules() -> None:
    """Drop every ``dataerai`` module this process imported, so the next import looks again."""
    for name in [m for m in sys.modules if m == "dataerai" or m.startswith("dataerai.")]:
        del sys.modules[name]
