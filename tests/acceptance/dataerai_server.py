"""A local HTTP server that answers as Dataerai's documented REST API says.

Shared by the acceptance tests of every story of REQ-0001. It is written from
Dataerai's OpenAPI description (the snapshot named in the requirement) and from
nothing of nimbus's: it records every request it receives, so a test can judge
what nimbus sent, and it answers only the paths a criterion needs.

What it models, and where each behaviour comes from:

* ``GET /api/me/`` answers the signed-in user (schema ``Me``). Documented.
* ``GET /api/projects/`` and ``GET /api/collections/`` answer a JSON array.
  Documented: with ``limit`` or ``cursor`` the listing is paged, each page
  carrying ``X-Has-More`` and ``X-Next-Cursor``; with neither, a deployment may
  cap the array, and a cut one carries ``X-List-Truncated: true``,
  ``X-Has-More: true`` and an ``X-Next-Cursor`` the same query continues from.
  This server pages every listing at ``page_size`` either way, so a client that
  reads only the first page is caught.
* ``GET /api/collections/`` filters by ``owner_type`` and ``owner_id``.
  Documented as query parameters.
* ``GET /api/projects/{id}/`` and ``GET /api/collections/{id}/`` answer the
  item (schemas ``ProjectDetail`` and ``CollectionDetail``), or 404.
* A request without ``Authorization: Bearer <the token>`` is answered 401 with
  a ``detail``. The bearer token is how Dataerai's pages on authenticating from
  code say a client signs in; the ``{"detail": ...}`` body is the shape its
  error answers take.
* Anything under ``/api/v1/`` (Kadi4Mat's API, which nimbus's Kadi backend
  speaks) is answered 404, so a Kadi deployment pointed at this server makes
  requests that can be seen, and none of them succeeds.

``answer(method, path, status, body)`` makes the server give a canned answer to
one path, for the criteria that need the instance to refuse or misbehave.
"""

from __future__ import annotations

import base64
import json
import threading
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

#: The paths the requirement calls "Dataerai's paths".
DATAERAI_PATH_PREFIXES = (
    "/api/assets/",
    "/api/transfers/",
    "/api/trash/",
    "/api/me/",
    "/api/projects/",
    "/api/collections/",
)


def is_dataerai_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in DATAERAI_PATH_PREFIXES)


@dataclass
class Received:
    """One request as it reached the server."""

    method: str
    #: The request target as sent, path and query.
    target: str
    path: str
    query: dict[str, list[str]]
    #: Every header line, in order, repeats kept.
    headers: list[tuple[str, str]]
    body: bytes

    def header_values(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]


@dataclass
class Canned:
    status: int
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


def _cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"offset:{offset}".encode()).decode()


def _offset(cursor: str) -> int:
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode().split(":")[1])
    except Exception:  # noqa: BLE001 - an unknown cursor starts over
        return 0


class DataeraiServer:
    """The server. ``start()`` binds a free port on the loopback."""

    def __init__(self, token: str, *, page_size: int = 2):
        self.token = token
        self.page_size = page_size
        self.user = {
            "id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01",
            "email": "operator@example.org",
            "name": "Acceptance Operator",
        }
        #: id -> project, as ``ProjectDetail``.
        self.projects: dict[str, dict[str, Any]] = {}
        #: id -> collection, as ``CollectionDetail``.
        self.collections: dict[str, dict[str, Any]] = {}
        self.received: list[Received] = []
        self.connections = 0
        self._canned: dict[tuple[str, str], Canned] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # --- what the instance holds -------------------------------------------

    def add_project(self, project_id: str, name: str) -> None:
        self.projects[project_id] = {
            "id": project_id,
            "name": name,
            "description": "",
            "organization_id": None,
            "owner_id": self.user["id"],
            "created_at": "2026-12-01T09:00:00Z",
            "updated_at": "2026-12-01T09:00:00Z",
            "member_count": 1,
            "root_collection_id": str(uuid.uuid5(uuid.NAMESPACE_URL, project_id)),
            "is_starred": False,
            "access_scope": "direct",
        }

    def add_collection(self, collection_id: str, title: str, project_id: str) -> None:
        self.collections[collection_id] = {
            "id": collection_id,
            "title": title,
            "description": "",
            "alias": "",
            "tags": [],
            "parent_id": None,
            "owner_user_id": None,
            "owner_project_id": project_id,
            "owner_organization_id": None,
            "owner_project_name": self.projects.get(project_id, {}).get("name"),
            "is_root": False,
            "created_at": "2026-12-01T09:00:00Z",
            "updated_at": "2026-12-01T09:00:00Z",
        }

    def answer(self, method: str, path: str, status: int, body: Any = None,
               headers: dict[str, str] | None = None) -> None:
        """Answer every ``method path`` with this, whatever the instance holds."""
        self._canned[(method.upper(), path)] = Canned(status, body, headers or {})

    # --- running ------------------------------------------------------------

    @property
    def port(self) -> int:
        assert self._httpd is not None
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "DataeraiServer":
        server = self

        class Handler(_Handler):
            owner = server

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    # --- what was received ----------------------------------------------------

    def requests(self) -> list[Received]:
        with self._lock:
            return list(self.received)

    def methods(self) -> set[str]:
        return {r.method for r in self.requests()}

    def paths(self) -> list[str]:
        return [r.path for r in self.requests()]

    # --- answering ---------------------------------------------------------

    def _route(self, req: Received) -> Canned:
        canned = self._canned.get((req.method, req.path))
        if canned is not None:
            return canned
        if req.path.startswith("/api/v1/"):
            return Canned(404, {"code": 404, "description": "The requested URL was not found."})
        if req.header_values("Authorization") != [f"Bearer {self.token}"]:
            return Canned(401, {"detail": "Authentication credentials were not provided."})
        parts = [p for p in req.path.split("/") if p]
        if req.method != "GET":
            return Canned(405, {"detail": f'Method "{req.method}" not allowed.'})
        if parts == ["api", "me"]:
            return Canned(200, dict(self.user))
        if parts == ["api", "projects"]:
            return self._page(list(self.projects.values()), req)
        if len(parts) == 3 and parts[:2] == ["api", "projects"]:
            return self._item(self.projects, parts[2])
        if parts == ["api", "collections"]:
            items = list(self.collections.values())
            owner_type = (req.query.get("owner_type") or [None])[0]
            owner_id = (req.query.get("owner_id") or [None])[0]
            if owner_id is not None:
                field_name = {
                    "project": "owner_project_id",
                    "user": "owner_user_id",
                    "organization": "owner_organization_id",
                }.get(owner_type or "")
                fields = [field_name] if field_name else [
                    "owner_project_id", "owner_user_id", "owner_organization_id"]
                items = [c for c in items if any(c.get(f) == owner_id for f in fields)]
            return self._page(items, req)
        if len(parts) == 3 and parts[:2] == ["api", "collections"]:
            return self._item(self.collections, parts[2])
        return Canned(404, {"detail": "Not found."})

    @staticmethod
    def _item(store: dict[str, dict[str, Any]], key: str) -> Canned:
        if key in store:
            return Canned(200, dict(store[key]))
        return Canned(404, {"detail": "Not found."})

    def _page(self, items: list[dict[str, Any]], req: Received) -> Canned:
        cursor = (req.query.get("cursor") or [None])[0]
        limit_text = (req.query.get("limit") or [None])[0]
        paged = cursor is not None or limit_text is not None
        start = _offset(cursor) if cursor else 0
        size = self.page_size
        if limit_text is not None:
            try:
                size = max(1, min(int(limit_text), self.page_size))
            except ValueError:
                return Canned(400, {"detail": "limit must be an integer from 1 to 500."})
        page = items[start:start + size]
        more = start + size < len(items)
        headers: dict[str, str] = {}
        if paged or more:
            headers["X-Has-More"] = "true" if more else "false"
            if more:
                headers["X-Next-Cursor"] = _cursor(start + size)
        if not paged and more:
            headers["X-List-Truncated"] = "true"
        return Canned(200, page, headers)


class _Handler(BaseHTTPRequestHandler):
    owner: DataeraiServer
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        with self.owner._lock:
            self.owner.connections += 1

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            chunks = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _handle(self) -> None:
        split = urlsplit(self.path)
        req = Received(
            method=self.command,
            target=self.path,
            path=split.path,
            query=parse_qs(split.query, keep_blank_values=True),
            headers=list(self.headers.items()),
            body=self._read_body(),
        )
        with self.owner._lock:
            self.owner.received.append(req)
        canned = self.owner._route(req)
        payload = b"" if canned.body is None else (
            canned.body if isinstance(canned.body, bytes)
            else json.dumps(canned.body).encode("utf-8"))
        self.send_response(canned.status)
        headers = {"Content-Type": "application/json"}
        headers.update(canned.headers)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = _handle


def shape_problems(req: Received, token: str) -> list[str]:
    """What is wrong with one request, by AC-0001-08. Empty when nothing is."""
    problems = []
    auth = req.header_values("Authorization")
    if auth != [f"Bearer {token}"]:
        problems.append(f"Authorization is {len(auth)} header(s), not one 'Bearer <the token>'")
    accept = req.header_values("Accept")
    if [a.strip() for a in accept] != ["application/json"]:
        problems.append(f"Accept is {accept!r}, not application/json")
    agent = req.header_values("User-Agent")
    if len(agent) != 1 or not agent[0].startswith("nimbus/"):
        problems.append(f"User-Agent is {agent!r}, not one beginning nimbus/")
    if req.header_values("Cookie"):
        problems.append("a Cookie header was sent")
    if token in req.target:
        problems.append("the token is in the URL")
    if token.encode() in req.body:
        problems.append("the token is in the body")
    if req.body:
        ctype = req.header_values("Content-Type")
        if len(ctype) != 1 or ctype[0].split(";")[0].strip().lower() != "application/json":
            problems.append(f"Content-Type is {ctype!r}, not application/json")
        try:
            text = req.body.decode("utf-8")

            def _refuse(constant: str) -> Any:
                raise ValueError(f"{constant} is not strict JSON")

            json.loads(text, parse_constant=_refuse)
        except ValueError as exc:
            problems.append(f"the body is not strict JSON in UTF-8: {exc}")
    return problems
