"""A double of a Dataerai instance, standing at the HTTP boundary.

``DataeraiCatalog`` speaks HTTP to Dataerai's REST API, so its double is an
HTTP server on the loopback rather than an object handed in: what is tested is
what goes over the wire, headers and all, and nothing in nimbus is patched to
reach it.

**It models only what the service does, and says where each behaviour comes
from.** Green tests against a wrong double are worse than none, and the Kadi
double learned that at a live instance. Until ``nimbus check-catalog`` has been
run against a real Dataerai, every line here is from its documentation, and
the real instance is the source of truth over this file:

* ``Authorization: Bearer <token>`` is how a client signs in, and a request
  without the right one is answered 401 with ``{"detail": ...}``.
  *Documented* (Dataerai's page on authenticating from code; ``detail`` is the
  shape its error answers take in the API description).
* ``GET /api/me/`` answers the signed-in user, an object with an ``id``.
  *Documented* (schema ``Me``).
* ``GET /api/projects/{id}/`` and ``GET /api/collections/{id}/`` answer the
  item, with ``name`` for a project and ``title`` and ``owner_project_id`` for
  a collection, or 404. *Documented* (``ProjectDetail``, ``CollectionDetail``);
  the 404's ``{"detail": "Not found."}`` body is *inferred*.
* ``GET /api/projects/`` and ``GET /api/collections/`` answer a JSON array;
  with ``limit`` or ``cursor`` the array is one page, and ``X-Has-More`` and
  ``X-Next-Cursor`` lead to the next. ``owner_type`` and ``owner_id`` filter
  collections. *Documented* (the listings' parameters). The cursor's content
  is opaque to a client and invented here.
* A collection has ``parent_id``, ``None`` at the top level, and a child is
  owned by its parent's project. *Measured* (second live report of
  2026-12-08, B.1).
* An instance accepts every live token of its users, so a token from
  Dataerai's stored sign-in is accepted beside the one a person set
  (``accept_token``).

Nothing else is modelled. ``script`` gives canned answers to one path, in
order, for the tests that need an instance to refuse or misbehave.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

TOKEN = "fake-dataerai-token-41c7"
PROJECT = "4d2a9c1e-0b3f-4e6a-8c7d-1e2f3a4b5c6d"
COLLECTION = "7e6d5c4b-3a2f-4e1d-9c8b-7a6f5e4d3c2b"


@dataclass
class Seen:
    """One request as it arrived."""

    method: str
    target: str
    path: str
    query: dict[str, list[str]]
    headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]


@dataclass
class Scripted:
    status: int
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


class FakeDataerai:
    """The double. ``start()`` binds a free loopback port; use as a context manager."""

    def __init__(self, token: str = TOKEN, *, page_size: int = 2):
        self.token = token
        #: Tokens accepted besides ``token``.
        self.also_accepted: set[str] = set()
        self.page_size = page_size
        self.user = {"id": "0c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f", "name": "Test Operator"}
        self.projects: dict[str, dict[str, Any]] = {}
        self.collections: dict[str, dict[str, Any]] = {}
        self.seen: list[Seen] = []
        self._scripts: dict[tuple[str, str], list[Scripted]] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None

    # --- what it holds --------------------------------------------------------

    def add_project(self, project_id: str, name: str) -> None:
        self.projects[project_id] = {"id": project_id, "name": name,
                                     "access_scope": "direct"}

    def add_collection(self, collection_id: str, title: str, project_id: str | None,
                       parent_id: str | None = None) -> None:
        self.collections[collection_id] = {"id": collection_id, "title": title,
                                           "owner_project_id": project_id,
                                           "parent_id": parent_id}

    def accept_token(self, token: str) -> None:
        self.also_accepted.add(token)

    def standard(self) -> "FakeDataerai":
        """The configured project and collection, the second owned by the first."""
        self.add_project(PROJECT, "Microscopy")
        self.add_collection(COLLECTION, "TEM runs", PROJECT)
        return self

    def script(self, method: str, path: str, *answers: Scripted) -> None:
        """Answer ``method path`` with these in turn; the last one repeats."""
        self._scripts[(method, path)] = list(answers)

    # --- running ------------------------------------------------------------------

    @property
    def url(self) -> str:
        assert self._httpd is not None
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def start(self) -> "FakeDataerai":
        owner = self

        class Handler(_Handler):
            fake = owner

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def __enter__(self) -> "FakeDataerai":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- answering ------------------------------------------------------------

    def _answer(self, req: Seen) -> Scripted:
        scripted = self._scripts.get((req.method, req.path))
        if scripted:
            return scripted.pop(0) if len(scripted) > 1 else scripted[0]
        if req.header("Authorization") not in ([f"Bearer {t}"]
                                               for t in (self.token, *self.also_accepted)):
            return Scripted(401, {"detail": "Authentication credentials were not provided."})
        parts = [p for p in req.path.split("/") if p]
        if req.method != "GET":
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        if parts == ["api", "me"]:
            return Scripted(200, dict(self.user))
        if parts == ["api", "projects"]:
            return self._page(list(self.projects.values()), req)
        if parts == ["api", "collections"]:
            items = list(self.collections.values())
            owner = (req.query.get("owner_id") or [None])[0]
            if owner is not None:
                items = [c for c in items if c.get("owner_project_id") == owner]
            return self._page(items, req)
        if len(parts) == 3 and parts[:2] == ["api", "projects"]:
            return self._item(self.projects, parts[2])
        if len(parts) == 3 and parts[:2] == ["api", "collections"]:
            return self._item(self.collections, parts[2])
        return Scripted(404, {"detail": "Not found."})

    @staticmethod
    def _item(store: dict[str, dict[str, Any]], key: str) -> Scripted:
        if key in store:
            return Scripted(200, dict(store[key]))
        return Scripted(404, {"detail": "Not found."})

    def _page(self, items: list[dict[str, Any]], req: Seen) -> Scripted:
        cursor = (req.query.get("cursor") or [""])[0]
        start = int(base64.urlsafe_b64decode(cursor).decode()) if cursor else 0
        limit = int((req.query.get("limit") or [str(self.page_size)])[0])
        size = min(limit, self.page_size)
        more = start + size < len(items)
        headers = {"X-Has-More": "true" if more else "false"}
        if more:
            headers["X-Next-Cursor"] = base64.urlsafe_b64encode(
                str(start + size).encode()).decode()
        return Scripted(200, items[start:start + size], headers)


class _Handler(BaseHTTPRequestHandler):
    fake: FakeDataerai
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _handle(self) -> None:
        split = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        req = Seen(self.command, self.path, split.path,
                   parse_qs(split.query, keep_blank_values=True),
                   list(self.headers.items()),
                   self.rfile.read(length) if length else b"")
        with self.fake._lock:
            self.fake.seen.append(req)
            answer = self.fake._answer(req)
        payload = (answer.body if isinstance(answer.body, bytes)
                   else b"" if answer.body is None
                   else json.dumps(answer.body).encode())
        self.send_response(answer.status)
        headers = {"Content-Type": "application/json"}
        headers.update(answer.headers)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _handle
