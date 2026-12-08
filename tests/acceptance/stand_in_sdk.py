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
* ``dataerai.DataeraiClient`` with ``auth_status()``, ``update_content()``,
  ``list_transfers()`` and ``cancel_transfer()``; ``dataerai.DaemonError``
  with its ``code`` (D.15). This story needs none of them to act: each call is
  recorded, ``auth_status()`` answers the sign-in it holds, and the others
  raise ``DaemonError`` with the code ``ERR_SERVER_ERROR`` (D.15: the code the
  daemon gives for most failures) until a later story models what the daemon
  was measured to do.

None of Dataerai's own code or text is in it. It is written into a folder of
pytest's temporary tree by ``install``, with its behaviour in a JSON file
beside it (``stand_in.json``), and records every call, one JSON line each, in
``calls.jsonl`` beside it, so a test in this process or a child sees them.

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

_INIT = r'''
"""Stand-in for Dataerai's SDK, written by nimbus's acceptance tests."""
from ._stand_in import record as _record, settings as _settings
from ._errors import DaemonError, DaemonTimeoutError

__version__ = "0.3.1+stand-in"


class AuthStatus:
    def __init__(self, user_email, user_id, server_url, expires_at):
        self.user_email = user_email
        self.user_id = user_id
        self.server_url = server_url
        self.expires_at = expires_at


class DataeraiClient:
    def __init__(self, *args, **kwargs):
        _record("DataeraiClient", list(args), sorted(kwargs))

    def auth_status(self):
        _record("auth_status", [], [])
        s = _settings()
        if not s.get("signed_in", True):
            raise DaemonError("ERR_AUTH_REAUTH_REQUIRED", "the stand-in holds no sign-in")
        return AuthStatus(s.get("user_email", "operator@example.org"),
                          s.get("user_id", "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01"),
                          s.get("server_url"), None)

    def update_content(self, asset_id, local_path, **kwargs):
        _record("update_content", [str(asset_id), [str(p) for p in local_path]
                                   if isinstance(local_path, (list, tuple)) else str(local_path)],
                sorted(kwargs))
        raise DaemonError("ERR_SERVER_ERROR", "not modelled by the stand-in in this story")

    def list_transfers(self, *args, **kwargs):
        _record("list_transfers", list(args), sorted(kwargs))
        raise DaemonError("ERR_SERVER_ERROR", "not modelled by the stand-in in this story")

    def cancel_transfer(self, transfer_id, *args, **kwargs):
        _record("cancel_transfer", [str(transfer_id)], sorted(kwargs))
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
import json, os, threading
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
_lock = threading.Lock()
_given = {"n": 0}


def settings():
    return json.loads((HERE / "stand_in.json").read_text(encoding="utf-8"))


def record(name, args, kwargs):
    with _lock:
        with open(HERE / "calls.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"call": name, "args": args, "kwargs": kwargs}) + "\n")


def next_token():
    token = settings().get("token")
    if isinstance(token, list):
        with _lock:
            i = min(_given["n"], len(token) - 1)
            _given["n"] += 1
        return token[i]
    return token
'''

_REST_INIT = r'''
"""Stand-in for ``dataerai.rest``: how the SDK finds a server and a token."""
import json, os
from pathlib import Path

from .._stand_in import next_token, record, settings
from .auth import AuthError

__all__ = ["AuthError", "resolve_token", "resolve_server_url"]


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
    record("resolve_token", ["<explicit>" if explicit else None], [])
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


def install(root: Path, **settings: Any) -> StandInSdk:
    """Write the package ``dataerai`` under ``root``, configured with ``settings``."""
    package = root / "dataerai"
    (package / "rest").mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(_INIT, encoding="utf-8")
    (package / "_errors.py").write_text(_ERRORS, encoding="utf-8")
    (package / "_stand_in.py").write_text(_STAND_IN, encoding="utf-8")
    (package / "rest" / "__init__.py").write_text(_REST_INIT, encoding="utf-8")
    (package / "rest" / "auth.py").write_text(_REST_AUTH, encoding="utf-8")
    return StandInSdk(root).configure(**settings)


def forget_dataerai_modules() -> None:
    """Drop every ``dataerai`` module this process imported, so the next import looks again."""
    for name in [m for m in sys.modules if m == "dataerai" or m.startswith("dataerai.")]:
        del sys.modules[name]
