"""A local HTTP server that answers as Dataerai's documented REST API says.

Shared by the acceptance tests of every story of REQ-0001. It is written from
Dataerai's OpenAPI description (the snapshot named in the requirement) and from
nothing of nimbus's: it records every request it receives, so a test can judge
what nimbus sent, and it answers only the paths a criterion needs.

What it models, and where each behaviour comes from:

* ``GET /api/me/`` answers the signed-in user (schema ``Me``). Documented.
* ``GET /api/projects/`` and ``GET /api/collections/`` answer a JSON array.
  Measured (live report of 2026-12-08, section 1, "X-Has-More / X-Next-Cursor /
  X-Page-Limit" and "DIFFERS: on /api/projects/ and /api/collections/ the paging
  headers appear ONLY when limit or cursor is sent"): with ``limit`` or
  ``cursor`` the listing is paged, each page carrying ``X-Page-Limit``,
  ``X-Has-More`` and, only while there is more, ``X-Next-Cursor``; ``limit``
  is clamped to 1 to 500 (``limit=0`` gives 1, ``limit=5000`` gives 500); an
  unknown cursor is answered 400 ``{"detail": "Invalid cursor."}``; with
  neither, the whole listing comes back as a bare array with no paging header.
  This server gives at most ``page_size`` items to a page besides, so a
  client that pages is seen to walk every page. (The OpenAPI description
  says an unpaged listing may be cut and flagged; the measurement found it
  whole and unflagged, and the measurement holds.)
* ``GET /api/collections/`` filters by ``owner_type`` and ``owner_id``.
  Documented as query parameters; measured in the same section ("collections
  of a project are ?owner_type=project&owner_id=P"). It filters by
  ``parent_id`` too, to the direct children of that collection: documented,
  and measured (second live report, section B, "List parameters: parent_id
  and q (substring) work"; transcript item B.2b), and ``parent_id`` that is
  not a UUID is answered 500 (same item). Filters given together all hold.
  Any other query parameter, ``project_id`` among them, is ignored: measured
  ("?project_id=P is silently ignored and returns every visible collection").
* A collection has ``parent_id`` and ``parent_ids`` (``None`` and ``[]`` at
  the top level), as measured (second live report, transcript item B.1); a
  child collection is owned by its parent's project.
* ``GET /api/projects/{id}/`` and ``GET /api/collections/{id}/`` answer the
  item (schemas ``ProjectDetail`` and ``CollectionDetail``), or 404 with
  ``{"detail": "Not found."}``.
* A path no route matches is answered 404 with an HTML page, before the token
  is looked at; a UUID in upper case in a path is such a path. Measured (live
  report, section 6: "the UUID in UPPER CASE ... → 404 with an HTML body (no
  route matches)"). A path without its trailing slash whose slashed form is
  routed is answered, for ``GET`` and ``HEAD``, 301 to the slashed form, and
  for any other method 500 with a plain-text body. Measured (section 6, "GET
  without trailing slash → 301", and section 10, "POST without trailing slash
  → 500").
* A request without ``Authorization: Bearer <a token it knows>`` is answered 401 with
  ``{"detail": "Authentication credentials were not provided."}`` and
  ``WWW-Authenticate: Bearer realm="api"``. Measured (live report, section 2).
* Anything under ``/api/v1/`` (Kadi4Mat's API, which nimbus's Kadi backend
  speaks) is answered 404, so a Kadi deployment pointed at this server makes
  requests that can be seen, and none of them succeeds.

``answer(method, path, status, body)`` makes the server give a canned answer to
one path, for the criteria that need the instance to refuse or misbehave.
``respond(fn)`` goes further: ``fn`` sees each request first and may answer it,
for answers that change from one request to the next (a retry that succeeds)
or that depend on what was sent (an error that repeats a header). A canned
answer may be a body that never ends (``Canned.endless``), and the server may
speak TLS (``start(ssl_context=...)``).

Where the answers to hostile or broken behaviour come from:

* 429, 502, 503 and 504 with ``Retry-After``: Dataerai's API reference page on
  errors in long runs tells a client to bound its retries and respect
  ``Retry-After``; the OpenAPI description documents 429 on many paths.
* A 400 whose ``detail`` echoes what was sent, a 3xx, an HTML page, a JSON
  array, a body that is not JSON and one that never ends are not Dataerai's
  documented behaviour: they stand for a hostile or broken instance, or a
  proxy in front of one, which is what S-0001-2's criteria test against.

``SilentServer`` accepts connections and never answers.

For S-0001-11's criteria, which state what nimbus does against an instance
that is hostile or broken, an answer may also be any bytes at all
(``Canned.raw``: a status line that is not HTTP, a header that repeats or
holds what HTTP forbids, an answer cut short), or written by a script, byte by
byte, as slowly as a criterion says (``Canned.script``, with ``dribble`` and
``at_once_then``); ``decorate(fn)`` alters every answer after it is chosen.
``SlowHandshakeServer`` gives its side of a TLS handshake one byte at a time.
None of this is Dataerai's documented behaviour: each stands for what the
requirement says the instance, or something in front of it, may do.
"""

from __future__ import annotations

import base64
import json
import re
import socket
import ssl
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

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
    #: When it arrived: ``time.monotonic()`` and ``time.time()``.
    at: float = 0.0
    wall: float = 0.0

    def header_values(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]


@dataclass
class Canned:
    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    #: If set, the body is this, then filler for ever (up to ``ENDLESS_CAP``
    #: bytes), with no ``Content-Length``; ``body`` is ignored.
    endless: bytes | None = None
    #: Header lines sent after ``headers`` and ``Content-Length``, as given:
    #: a name may repeat, and a text is sent as UTF-8, so a name or a value
    #: may hold what ``send_header`` refuses.
    extra: list[tuple[str | bytes, str | bytes]] = field(default_factory=list)
    #: If set, these bytes are the whole answer, status line and all, and the
    #: connection is closed after them; every other field is ignored.
    raw: bytes | None = None
    #: If set, the answer is whatever this writes to the connection; it is
    #: called with the connection and an event set when the server stops, and
    #: the connection is closed when it returns. Every other field is ignored.
    script: Callable[[Any, threading.Event], None] | None = None


def project_item(project_id: Any, name: Any, owner_id: Any = None) -> dict[str, Any]:
    """A project as ``GET /api/projects/`` lists it (schema ``ProjectDetail``).

    ``project_id`` and ``name`` are put in as given, whatever their type, so a
    test may hand back what the documented API never would.
    """
    return {
        "id": project_id,
        "name": name,
        "description": "",
        "organization_id": None,
        "owner_id": owner_id or "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01",
        "created_at": "2026-12-01T09:00:00Z",
        "updated_at": "2026-12-01T09:00:00Z",
        "member_count": 1,
        "root_collection_id": None,
        "is_starred": False,
        "access_scope": "direct",
    }


def dribble(data: bytes, every: float = 0.4, *, first: bytes = b"", then: bytes | None = None,
            cap: float = 60.0) -> Callable[[Any, threading.Event], None]:
    """A ``Canned.script`` that writes ``first`` at once, then ``data`` one byte every ``every`` s.

    With ``then``, ``then`` follows, one byte every ``every`` seconds, for ever.
    It stops when the client goes, when the server stops, or after ``cap``
    seconds, so a client that waits for ever cannot hold the test.
    """

    def _script(conn: Any, stopping: threading.Event) -> None:
        give_up = time.monotonic() + cap
        if first:
            conn.sendall(first)
        sent = 0
        while not stopping.is_set() and time.monotonic() < give_up:
            if sent < len(data):
                byte = data[sent:sent + 1]
            elif then:
                byte = then[(sent - len(data)) % len(then):][:1]
            else:
                return
            conn.sendall(byte)
            sent += 1
            stopping.wait(every)

    return _script


def render(status: int, body: Any = None, headers: list[tuple[Any, Any]] | None = None, *,
           reason: bytes | str | None = None, version: bytes = b"HTTP/1.1") -> bytes:
    """A whole answer as bytes, for ``Canned.raw``: status line, headers, body.

    ``body`` is bytes as given, or JSON. ``headers`` are sent in order, a text
    as UTF-8, so a name or a value may hold what HTTP forbids;
    ``Content-Type: application/json`` and ``Content-Length`` are added unless
    ``headers`` name them, and ``Connection: close`` always is.
    """
    payload = b"" if body is None else (
        body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
    given = [((k if isinstance(k, bytes) else k.encode("utf-8")),
              (v if isinstance(v, bytes) else v.encode("utf-8"))) for k, v in headers or []]
    names = {k.lower() for k, _ in given}
    if b"content-type" not in names:
        given.insert(0, (b"Content-Type", b"application/json"))
    if b"content-length" not in names:
        given.append((b"Content-Length", str(len(payload)).encode()))
    given.append((b"Connection", b"close"))
    phrase = {200: b"OK", 301: b"Moved Permanently", 302: b"Found", 400: b"Bad Request",
              401: b"Unauthorized", 403: b"Forbidden", 404: b"Not Found", 409: b"Conflict",
              429: b"Too Many Requests", 500: b"Internal Server Error",
              503: b"Service Unavailable"}.get(status, b"Unknown")
    if reason is not None:
        phrase = reason if isinstance(reason, bytes) else reason.encode("utf-8")
    head = version + b" " + str(status).encode() + b" " + phrase + b"\r\n"
    head += b"".join(k + b": " + v + b"\r\n" for k, v in given)
    return head + b"\r\n" + payload


def at_once_then(head: bytes, piece: Callable[[int], bytes], every: float = 0.4,
                 cap: float = 60.0) -> Callable[[Any, threading.Event], None]:
    """A ``Canned.script`` that writes ``head`` at once, then ``piece(n)`` every ``every`` s."""

    def _script(conn: Any, stopping: threading.Event) -> None:
        give_up = time.monotonic() + cap
        conn.sendall(head)
        n = 0
        while not stopping.is_set() and time.monotonic() < give_up:
            stopping.wait(every)
            conn.sendall(piece(n))
            n += 1

    return _script


#: Where an endless body stops, so a client that reads it all cannot hold the
#: test for ever. A client that reads this far has failed its criterion.
ENDLESS_CAP = 512 * 1024 * 1024

#: ``respond``'s function: an answer to a request, or ``None`` to route it.
Responder = Callable[[Received], "Canned | None"]


def sequence(*answers: Canned | None) -> Callable[[], Canned | None]:
    """The answers in turn, the last repeated once they run out. ``None`` routes as usual."""
    remaining = list(answers)
    lock = threading.Lock()

    def _next() -> Canned | None:
        with lock:
            return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    return _next


#: Dataerai's largest page, measured: ``limit=5000`` gives ``X-Page-Limit: 500``.
MAX_PAGE_LIMIT = 500

#: A UUID in its text form, in either case.
UUID_TEXT = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")

#: The paths this server routes, each a pattern of the whole path. A UUID in a
#: path is routed in lower case only.
_LOWER_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ROUTED_PATHS = [re.compile(p.replace("{uuid}", _LOWER_UUID)) for p in (
    r"/api/me/",
    r"/api/projects/",
    r"/api/projects/{uuid}/",
    r"/api/collections/",
    r"/api/collections/{uuid}/",
    r"/api/assets/",
    r"/api/assets/{uuid}/",
    r"/api/assets/{uuid}/[a-z_-]+/",
    r"/api/assets/{uuid}/[a-z_-]+/{uuid}/",
    r"/api/transfers/",
    r"/api/transfers/{uuid}/",
    r"/api/transfers/{uuid}/[a-z_-]+/",
    r"/api/trash/",
    r"/api/trash/{uuid}/",
    r"/api/trash/{uuid}/[a-z_-]+/",
)]


def is_routed(path: str) -> bool:
    return any(p.fullmatch(path) for p in ROUTED_PATHS)


#: The page Dataerai gives for a path no route matches (measured: HTML).
NOT_ROUTED_PAGE = (b"<!DOCTYPE html><html><head><title>Page not found</title></head>"
                   b"<body><h1>Not Found</h1><p>The requested resource was not found "
                   b"on this server.</p></body></html>")

#: Body fields that carry a UUID, which AC-0001-69 holds to lower case.
UUID_BODY_FIELDS = ("owner_id", "collection_id", "base_content_id", "content_id", "to_asset_id")
#: A body field no request may hold: Dataerai chooses every ID (AC-0001-69, D2).
CLIENT_CHOSEN_ID = "client_asset_id"


def _cursor(offset: int) -> str:
    return "ct1:" + base64.urlsafe_b64encode(f"offset:{offset}".encode()).decode()


def _offset(cursor: str) -> int | None:
    """The offset a cursor of this server's stands for; ``None`` for any other text."""
    if not cursor.startswith("ct1:"):
        return None
    try:
        return int(base64.urlsafe_b64decode(cursor[4:].encode()).decode().split(":")[1])
    except Exception:  # noqa: BLE001 - not a cursor of this server's
        return None


class DataeraiServer:
    """The server. ``start()`` binds a free port on the loopback."""

    def __init__(self, token: str, *, page_size: int = 2):
        self.token = token
        #: Every token the server accepts; ``accept_token`` adds one.
        self.tokens: set[str] = {token}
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
        #: Connections whose TLS handshake failed, so no handler saw them.
        self.handshake_failures = 0
        #: Bytes of endless bodies the server got into the socket.
        self.endless_bytes_sent = 0
        self._canned: dict[tuple[str, str], Canned] = {}
        self._responder: Responder | None = None
        self._decorator: Callable[[Received, Canned], Canned] | None = None
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._tls = False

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

    def accept_token(self, token: str) -> None:
        """Accept ``token`` as well, as an instance accepts every live token of its users."""
        self.tokens.add(token)

    def add_collection(self, collection_id: str, title: str, project_id: str,
                       parent_id: str | None = None) -> None:
        """A collection ``project_id`` owns, at the top level or under ``parent_id``."""
        parent = self.collections.get(parent_id) if parent_id else None
        self.collections[collection_id] = {
            "id": collection_id,
            "title": title,
            "description": "",
            "alias": "",
            "tags": [],
            "parent_id": parent_id,
            "parent_ids": [parent_id] if parent_id else [],
            "owner_user_id": None,
            "owner_project_id": project_id,
            "owner_organization_id": None,
            "owner_project_name": self.projects.get(project_id, {}).get("name"),
            "is_root": False,
            "created_at": "2026-12-01T09:00:00Z",
            "updated_at": "2026-12-01T09:00:00Z",
        }
        if parent is not None:
            assert parent["owner_project_id"] == project_id, "a child is its parent's project's"

    def answer(self, method: str, path: str, status: int, body: Any = None,
               headers: dict[str, str] | None = None) -> None:
        """Answer every ``method path`` with this, whatever the instance holds."""
        self._canned[(method.upper(), path)] = Canned(status, body, headers or {})

    def respond(self, responder: Responder | None) -> None:
        """Let ``responder`` see every request first; ``None`` routes it as usual."""
        self._responder = responder

    def decorate(self, decorator: Callable[[Received, Canned], Canned] | None) -> None:
        """Let ``decorator`` alter every answer, however it was chosen, before it is sent."""
        self._decorator = decorator

    def answer_in_turn(self, method: str, path: str, *answers: Canned | None) -> None:
        """Answer ``method path`` with each of ``answers`` in turn, the last repeated."""
        following = sequence(*answers)
        self.respond(lambda r: following() if (r.method, r.path) == (method, path) else None)

    # --- running ------------------------------------------------------------

    @property
    def port(self) -> int:
        assert self._httpd is not None
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"{'https' if self._tls else 'http'}://127.0.0.1:{self.port}"

    def start(self, ssl_context: ssl.SSLContext | None = None) -> "DataeraiServer":
        """Bind a free loopback port and serve; over TLS with ``ssl_context``."""
        server = self

        class Handler(_Handler):
            owner = server

        class Httpd(ThreadingHTTPServer):
            daemon_threads = True

            def finish_request(self, request: Any, client_address: Any) -> None:
                if ssl_context is not None:
                    request.settimeout(10)
                    try:
                        request = ssl_context.wrap_socket(request, server_side=True)
                    except (ssl.SSLError, OSError):
                        with server._lock:
                            server.handshake_failures += 1
                        return
                super().finish_request(request, client_address)

            def handle_error(self, request: Any, client_address: Any) -> None:
                pass  # a client that goes away mid-answer is not the test's failure

        self._tls = ssl_context is not None
        self._httpd = Httpd(("127.0.0.1", 0), Handler)
        # A short poll, so stopping takes a twentieth of a second and not half of one.
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stopping.set()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    # --- what was received ----------------------------------------------------

    def requests(self) -> list[Received]:
        with self._lock:
            return list(self.received)

    def settled_handshake_failures(self, at_least: int = 1, within: float = 2.0) -> int:
        """``handshake_failures``, once it reaches ``at_least`` or ``within`` seconds pass.

        The server's thread counts a refused handshake when the client's alert
        reaches it, which may be after the client has already returned.
        """
        deadline = time.monotonic() + within
        while self.handshake_failures < at_least and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.handshake_failures

    def methods(self) -> set[str]:
        return {r.method for r in self.requests()}

    def paths(self) -> list[str]:
        return [r.path for r in self.requests()]

    # --- answering ---------------------------------------------------------

    def requests_to(self, method: str, path: str) -> list[Received]:
        return [r for r in self.requests() if r.method == method and r.path == path]

    def _route(self, req: Received) -> Canned:
        canned = self._choose(req)
        if self._decorator is not None:
            canned = self._decorator(req, canned)
        return canned

    def _choose(self, req: Received) -> Canned:
        if self._responder is not None:
            given = self._responder(req)
            if given is not None:
                return given
        canned = self._canned.get((req.method, req.path))
        if canned is not None:
            return canned
        if req.path.startswith("/api/v1/"):
            return Canned(404, {"code": 404, "description": "The requested URL was not found."})
        if not is_routed(req.path):
            if not req.path.endswith("/") and is_routed(req.path + "/"):
                if req.method in ("GET", "HEAD"):
                    location = req.path + "/" + (req.target[len(req.path):] or "")
                    return Canned(301, b"", {"Location": location,
                                             "Content-Type": "text/html; charset=utf-8"})
                return Canned(500, b"RuntimeError: You called this URL via "
                                   + req.method.encode("ascii", "replace")
                                   + b", but the URL doesn't end in a slash.",
                              {"Content-Type": "text/plain; charset=utf-8"})
            return Canned(404, NOT_ROUTED_PAGE, {"Content-Type": "text/html; charset=utf-8"})
        if req.header_values("Authorization") not in ([f"Bearer {t}"] for t in self.tokens):
            return Canned(401, {"detail": "Authentication credentials were not provided."},
                          {"WWW-Authenticate": 'Bearer realm="api"'})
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
            parent_id = (req.query.get("parent_id") or [None])[0]
            if parent_id is not None:
                if not UUID_TEXT.fullmatch(parent_id):
                    return Canned(500, b"<h1>Server Error (500)</h1>",
                                  {"Content-Type": "text/html; charset=utf-8"})
                items = [c for c in items if c.get("parent_id") == parent_id]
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
        if cursor is None and limit_text is None:
            # Measured: unpaged, the whole listing as a bare array, no paging header.
            return Canned(200, items)
        start = 0
        if cursor is not None:
            offset = _offset(cursor)
            if offset is None:
                return Canned(400, {"detail": "Invalid cursor."})
            start = offset
        limit = MAX_PAGE_LIMIT
        if limit_text is not None:
            try:
                limit = max(1, min(int(limit_text), MAX_PAGE_LIMIT))
            except ValueError:
                return Canned(400, {"detail": "limit must be an integer from 1 to 500."})
        size = min(limit, self.page_size)
        page = items[start:start + size]
        more = start + size < len(items)
        headers = {"X-Page-Limit": str(size), "X-Has-More": "true" if more else "false"}
        if more:
            headers["X-Next-Cursor"] = _cursor(start + size)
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
            at=time.monotonic(),
            wall=time.time(),
        )
        with self.owner._lock:
            self.owner.received.append(req)
        canned = self.owner._route(req)
        if canned.raw is not None or canned.script is not None:
            self.close_connection = True
            try:
                if canned.raw is not None:
                    self.connection.sendall(canned.raw)
                else:
                    assert canned.script is not None
                    canned.script(self.connection, self.owner._stopping)
            except OSError:
                pass  # the client went away, which is what a script waits for
            return
        if canned.endless is not None:
            self._send_endless(canned)
            return
        payload = b"" if canned.body is None else (
            canned.body if isinstance(canned.body, bytes)
            else json.dumps(canned.body).encode("utf-8"))
        self.send_response(canned.status)
        headers = {"Content-Type": "application/json"}
        headers.update(canned.headers)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in canned.extra:
            line = (name if isinstance(name, bytes) else name.encode("utf-8")) + b": " + (
                value if isinstance(value, bytes) else value.encode("utf-8")) + b"\r\n"
            self._headers_buffer.append(line)  # type: ignore[attr-defined]
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_endless(self, canned: Canned) -> None:
        """A body with no length that does not end, until the client gives up."""
        self.close_connection = True
        self.send_response(canned.status)
        headers = {"Content-Type": "application/json", "Connection": "close"}
        headers.update(canned.headers)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.flush()
        self.connection.settimeout(30)
        chunk = b"a" * 65536
        sent = 0
        try:
            self.connection.sendall(canned.endless or b"")
            while sent < ENDLESS_CAP and not self.owner._stopping.is_set():
                self.connection.sendall(chunk)
                sent += len(chunk)
                with self.owner._lock:
                    self.owner.endless_bytes_sent += len(chunk)
        except OSError:
            pass

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = _handle


class SlowHandshakeServer:
    """Speaks TLS on a free loopback port, giving its side of the handshake one byte at a time.

    Each connection is answered by a real TLS server (``ssl_context``), whose
    bytes are sent one every ``every`` seconds: a client that waits for each
    byte no longer than its timeout is never refused, and never finishes.
    """

    def __init__(self, ssl_context: ssl.SSLContext, every: float = 0.4, cap: float = 60.0):
        self.ssl_context = ssl_context
        self.every = every
        self.cap = cap
        self.connections = 0
        self.handshakes_done = 0
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._sock: socket.socket | None = None

    @property
    def port(self) -> int:
        assert self._sock is not None
        return self._sock.getsockname()[1]

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    def start(self) -> "SlowHandshakeServer":
        self._sock = socket.create_server(("127.0.0.1", 0), backlog=16)
        threading.Thread(target=self._accept, args=(self._sock,), daemon=True).start()
        return self

    def _accept(self, sock: socket.socket) -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with self._lock:
                self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = self.ssl_context.wrap_bio(incoming, outgoing, server_side=True)
        conn.settimeout(0.05)
        pending = b""
        give_up = time.monotonic() + self.cap
        try:
            while not self._stopping.is_set() and time.monotonic() < give_up:
                try:
                    data = conn.recv(65536)
                    if not data:
                        return
                    incoming.write(data)
                except (socket.timeout, BlockingIOError):
                    pass
                try:
                    tls.do_handshake()
                    with self._lock:
                        self.handshakes_done += 1
                    return
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLError:
                    return
                pending += outgoing.read()
                if pending:
                    conn.sendall(pending[:1])
                    pending = pending[1:]
                    self._stopping.wait(self.every)
        except OSError:
            return
        finally:
            conn.close()

    def stop(self) -> None:
        self._stopping.set()
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._sock.close()
            self._sock = None


class SilentServer:
    """Accepts every connection on a free loopback port and never answers."""

    def __init__(self) -> None:
        self.connections = 0
        self._held: list[socket.socket] = []
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None

    @property
    def port(self) -> int:
        assert self._sock is not None
        return self._sock.getsockname()[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "SilentServer":
        self._sock = socket.create_server(("127.0.0.1", 0), backlog=16)
        threading.Thread(target=self._accept, args=(self._sock,), daemon=True).start()
        return self

    def _accept(self, sock: socket.socket) -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with self._lock:
                self.connections += 1
                self._held.append(conn)

    def stop(self) -> None:
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)  # wakes the blocked accept
            except OSError:
                pass
            self._sock.close()
            self._sock = None
        with self._lock:
            for conn in self._held:
                conn.close()
            self._held.clear()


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


def _uuid_fields(value: Any, found: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """Every ``UUID_BODY_FIELDS`` or ``CLIENT_CHOSEN_ID`` key in a JSON document, with its value."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in UUID_BODY_FIELDS or key == CLIENT_CHOSEN_ID:
                found.append((key, item))
            _uuid_fields(item, found)
    elif isinstance(value, list):
        for item in value:
            _uuid_fields(item, found)
    return found


def route_problems(req: Received) -> list[str]:
    """What is wrong with one request, by AC-0001-69. Empty when nothing is.

    Its path ends in ``/``; every UUID in its path or its query is in lower
    case; every ``owner_id``, ``collection_id``, ``base_content_id``,
    ``content_id`` and ``to_asset_id`` in a JSON body, at any depth, is in
    lower case; and no body holds ``client_asset_id``. The stories that write
    call this on every request they make, as this story's test does on its own.
    """
    problems = []
    if not req.path.endswith("/"):
        problems.append(f"the path {req.path!r} does not end in /")
    upper = [u for u in UUID_TEXT.findall(req.path) if u != u.lower()]
    if upper:
        problems.append(f"the path holds UUIDs not in lower case: {upper}")
    query = urlsplit(req.target).query
    upper = [u for u in UUID_TEXT.findall(unquote(query)) if u != u.lower()]
    if upper:
        problems.append(f"the query holds UUIDs not in lower case: {upper}")
    if req.body:
        try:
            document = json.loads(req.body.decode("utf-8"))
        except ValueError:
            document = None
        for key, value in _uuid_fields(document, []):
            if key == CLIENT_CHOSEN_ID:
                problems.append(f"the body holds {CLIENT_CHOSEN_ID}: the client chose an ID")
            elif isinstance(value, str) and value != value.lower():
                problems.append(f"{key} in the body is not in lower case: {value!r}")
    return problems
