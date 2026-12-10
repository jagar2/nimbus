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
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from nimbus.catalog import CatalogConfig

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

    def date_time_string(self, timestamp: float | None = None) -> str:
        """An answer's ``Date``, by the double's clock where a test set one."""
        clock = getattr(self.fake, "clock", None)
        return super().date_time_string(clock if timestamp is None and clock is not None
                                        else timestamp)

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
        if headers.get("Connection") == "close":
            self.close_connection = True

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _handle


# === A double that keeps what it is sent ======================================
#
# ``FakeDataerai`` above answers reads, and a test scripts every other answer.
# The contract suite (``tests/test_catalog_contract.py``) needs more: an
# instance that keeps assets, collections, edges and content versions, so that
# a record written can be read back, written again and linked, and a payload
# uploaded, with no test scripting a single answer. ``KeepingDataerai`` is
# that instance, and ``FakeStorage`` the object store a transfer's address
# points at. Each behaviour, and where it comes from (the two live reports of
# 2026-12-08, "first" and "second"; the real instance is the source of truth
# over this file, as over the rest of it):
#
# * **The asset listing** ``GET /api/assets/`` filters by ``owner_type`` and
#   ``owner_id`` across the whole project and by ``title``, exactly and
#   case-sensitively, and by ``collection_id`` to the collection's direct
#   members, an asset of a child collection not among them; it is always paged: ``X-Page-Limit`` (``limit`` held
#   to 1..100), ``X-Has-More``, and ``X-Next-Cursor`` only while there is
#   more. Each item is the whole asset with its metadata. *Measured* (first,
#   items 1 and 11; second, section A, the lookups of direct members).
# * ``DELETE /api/assets/<id>/`` answers 204 and puts the asset in Trash:
#   from then on a read, a write or another ``DELETE`` of it is 404, no
#   listing holds it, an edge to or from it is left out of the other asset's
#   relationships, and a new edge to it is 404 ``to_asset_id not found.``.
#   *Measured* (first, items 7.1 to 7.2d and 8.9). Nothing restores it here.
# * **A create** ``POST /api/assets/`` answers 201 with a new asset at an ID
#   of the double's choosing, and 200, writing nothing, with the asset it
#   holds of that title, owner and collection. A missing title, owner type or
#   owner is 400 naming each; a ``collection_id`` the owner does not hold is
#   400 ``{"collection_id": "Collection not found."}``; a ``record_type``
#   outside ``record_types`` is 400 naming ``record_type``. The answer holds
#   no ``collection_id``. *Measured* (first, items 2, 3 and 3.5c; second,
#   section A). ``record_types`` is the documented list of 29 (Dataerai's
#   OpenAPI description, ``RecordTypeEnum``), as the measured instance had
#   it: the nine of DSS-6870 are added only where a test says so.
# * **What the instance alters**, in every write and in the answer to it: a
#   string that, trimmed, is JSON text of an object or an array becomes that
#   structure, recursively, down to eleven levels of objects; a number sent
#   in a form whose magnitude is 1e16 or more is kept as an integer of its
#   decimal value (``1e+23`` reads back ``100000000000000000000000``); −0.0
#   reads back 0.0; a string or key holding U+0000 or a lone surrogate is
#   answered 500. *Measured* (first, the item on metadata strings; second,
#   sections C and E, ``numbers_v1``, transcript E.3a/E.3b). Tags have their
#   white space collapsed and are kept once without regard to case
#   (*measured*, first, item 4).
# * ``PATCH /api/assets/<id>/`` replaces the fields it is given, ``tags``
#   whole, ignores those it does not know, and moves ``updated_at`` every
#   time; it has no lock. *Measured* (first, item 5).
# * ``POST /api/assets/<id>/merge-metadata/`` in ``replace`` mode replaces
#   the metadata whole and answers 200 with the whole asset; 409
#   ``Record changed since review...`` where ``expected_updated_at`` is not
#   the instant of the asset's ``updated_at`` to the microsecond; 400 where
#   it is missing. The stamp is compared as an instant, not as text: ``Z``,
#   ``+00:00``, another offset for the same instant and a space for the
#   ``T`` are all taken, and only the precision must be exact, a stamp cut
#   to milliseconds or seconds being answered 409. *Measured* (second,
#   section C). nimbus sends the stamp back character for character all the
#   same, which is the one form no reading of it can get wrong. The default
#   merge mode was measured only for U+0000 and is not modelled: it is
#   answered 400 here.
# * ``POST /api/collections/<id>/folder-tree/`` with one path finds or makes
#   the child of that title, once however often it is asked, and answers 200
#   ``{"items": [{"path", "collection_id", "created"}], ...}``. *Measured*
#   (second, B.3).
# * **Relationships**: ``GET .../relationships/`` is one bare array, outgoing
#   edges first, at most 500, a cut one marked ``X-Truncated: true``;
#   ``POST`` with ``to_asset_id`` and ``type`` answers 201 with the edge, and
#   409 ``An identical relationship already exists.`` for the same type
#   (white space at its ends aside; letter case counts); an unknown target
#   is 404. *Measured* (first, item 8).
# * **Content**: ``POST .../content/`` declares a version, 201, ``uploading``,
#   its files as declared, a ``checksum`` kept only where one was declared;
#   with ``base_content_id`` it also holds the base's other files, and is 409
#   ``Base must be the current native content with no pending version.``
#   where the base is not the current ``available`` version or any version is
#   pending. ``GET .../content/`` lists the versions that did not fail,
#   newest first, as a bare array; ``DELETE .../content/<cid>/`` removes one,
#   204. The asset's ``current_content`` is the newest ``available``
#   version, or the newest ``uploading`` one, or ``null``. *Measured* (first,
#   item 9; second, section E, transcript E.1g).
# * **Transfers**: ``POST /api/transfers/`` answers 201 with ``transfer_id``,
#   storage ``credentials`` (which nimbus must not use) and ``files`` of
#   ``{"filename", "put_url"}`` on the storage. ``.../complete/`` answers 200
#   ``completed``, the version ``available`` and each ``sha256:`` file marked
#   verified, where the storage holds each declared file with its size and
#   checksum, and 200 ``failed`` otherwise; a ``sha256:`` file the version
#   carried from its base is marked verified again with the rest; once ended, 409 ``Transfer already
#   <status>.``. ``.../abort/`` answers 204 and fails the transfer and its
#   version. A completed upload moves the asset's ``updated_at``. *Measured*
#   (first, items 9 and 9.9f to 9.9j; second, section C).
# * ``FakeStorage`` takes a ``PUT`` with no token and keeps the length and
#   SHA-256 of what it received; 200 with an ``ETag``. *Measured* (first,
#   item 9.3).
# * Every answer carries ``Date``, by the double's clock (``clock``), as an
#   origin server with a clock does (RFC 9110, 6.6.1); the measured
#   transcripts did not log it.
#
# Nothing else is modelled: no restore from Trash, no other user, no daemon.


#: Dataerai's record types as its API documents them (``RecordTypeEnum``).
DOCUMENTED_RECORD_TYPES = frozenset((
    "instrument", "instrument_part", "supply", "dataset", "figure", "sample_specimen",
    "synthesis", "fabrication", "processing", "assembly", "measurement", "imaging",
    "spectroscopy", "diffraction_scattering", "mechanical_testing", "thermal_analysis",
    "electrical_testing", "chemical_assay", "biological_assay", "environmental_observation",
    "calibration", "quality_control", "simulation", "analysis", "model", "protocol_workflow",
    "software_code", "jupyter_notebook", "log",
))
#: The nine of DSS-6870, which the measured instance did not have.
DSS_6870_RECORD_TYPES = frozenset((
    "experiment", "electron_microscopy", "stem_imaging", "tem_imaging", "eds", "eels",
    "electron_diffraction", "four_d_stem", "electron_tomography",
))
#: The largest body the instance takes, measured (first, item 10).
MAX_BODY_BYTES = 2621440
#: The most edges one listing of relationships holds, measured (first, item 8).
EDGES_LISTED = 500
#: How deep a JSON text in a string is turned into structure, in objects (measured).
JSON_TEXT_DEPTH = 11
PENDING_DETAIL = "Base must be the current native content with no pending version."
CHANGED_DETAIL = "Record changed since review. Reload it and review your metadata again."
_STAMP_ZONE = timezone(timedelta(hours=-6))  # the measured instance's offset
BUCKET = "dataerai-test"


class Unstorable(Exception):
    """A text the instance answers 500: U+0000 or a lone surrogate."""


def _bad_text(text: str) -> bool:
    return "\x00" in text or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _depth(value: Any) -> int:
    """How many objects deep ``value`` nests."""
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return max((_depth(v) for v in value), default=0)
    return 0


def stored(value: Any) -> Any:
    """``value`` as the instance keeps it, from JSON parsed with ``parse_float=Decimal``."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _bad_text(key):
                raise Unstorable(key)
            out[key] = stored(item)
        return out
    if isinstance(value, list):
        return [stored(item) for item in value]
    if isinstance(value, str):
        if _bad_text(value):
            raise Unstorable(value)
        text = value.strip()
        if text[:1] in ("[", "{"):
            try:
                parsed = json.loads(text, parse_float=Decimal)
            except ValueError:
                return value
            if isinstance(parsed, (dict, list)) and _depth(parsed) <= JSON_TEXT_DEPTH:
                return stored(parsed)
        return value
    if isinstance(value, Decimal):
        if value.is_zero():
            return 0.0
        if abs(value) >= Decimal("1e16"):
            return int(value)
        return float(value)
    return value


def _instant(stamp: Any) -> datetime | None:
    """A stamp as the instant it names: ``Z`` or an offset, ``T`` or a space; ``None`` where it names none."""
    if not isinstance(stamp, str):
        return None
    text = stamp[:-1] + "+00:00" if stamp.endswith(("Z", "z")) else stamp
    try:
        when = datetime.fromisoformat(text.replace(" ", "T", 1))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def _same_instant(given: Any, held: str) -> bool:
    """Whether ``given`` names the instant of ``held`` to the microsecond, however it writes it (measured)."""
    return _instant(given) is not None and _instant(given) == _instant(held)


def _tags(given: Any) -> list[str]:
    kept: list[str] = []
    for tag in given if isinstance(given, list) else []:
        if not isinstance(tag, str):
            continue
        tag = " ".join(tag.split())
        if tag and tag.lower() not in {t.lower() for t in kept}:
            kept.append(tag)
    return kept


class FakeStorage:
    """The object store a transfer's address points at: what it holds, by path, as (length, sha256)."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[int, str]] = {}
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._httpd is not None
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def start(self) -> "FakeStorage":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_PUT(self) -> None:  # noqa: N802
                left = int(self.headers.get("Content-Length") or 0)
                digest, length = hashlib.sha256(), 0
                while left:
                    piece = self.rfile.read(min(left, 65536))
                    if not piece:
                        break
                    digest.update(piece)
                    length += len(piece)
                    left -= len(piece)
                owner.objects[urlsplit(self.path).path] = (length, digest.hexdigest())
                self.send_response(200)
                self.send_header("ETag", f'"{digest.hexdigest()[:32]}"')
                self.send_header("Content-Length", "0")
                self.end_headers()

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


class KeepingDataerai(FakeDataerai):
    """A Dataerai instance that keeps what it is sent, as the section above says.

    Reads of the user, projects and collections are ``FakeDataerai``'s; a
    script given with ``script`` still answers first.
    """

    def __init__(self, token: str = TOKEN, *, storage: FakeStorage | None = None):
        super().__init__(token, page_size=100)
        self.storage = storage
        self.record_types: set[str] = set(DOCUMENTED_RECORD_TYPES)
        #: The double's clock, seconds since the epoch; ``None`` is the machine's.
        self.clock: float | None = None
        self.assets: dict[str, dict[str, Any]] = {}
        #: asset id -> the asset, for those in Trash.
        self.trashed: dict[str, dict[str, Any]] = {}
        #: asset id -> the collection it lies in (the answer does not say).
        self.placed: dict[str, str] = {}
        #: edge id -> {"id", "from", "to", "type"}.
        self.edges: dict[str, dict[str, Any]] = {}
        #: asset id -> its content versions, oldest first.
        self.contents: dict[str, list[dict[str, Any]]] = {}
        #: content id -> the names its own declaration named.
        self.declared: dict[str, list[str]] = {}
        self.transfers: dict[str, dict[str, Any]] = {}
        self._last = datetime(2026, 12, 8, 11, 30, tzinfo=_STAMP_ZONE)

    # --- what a test sets up ------------------------------------------------------

    def new_place(self) -> tuple[str, str]:
        """A fresh project and a parent collection it owns: their IDs."""
        project, parent = str(uuid.uuid4()), str(uuid.uuid4())
        with self._lock:
            self.add_project(project, f"Project {project[:8]}")
            self.add_collection(parent, "TEM runs", project)
        return project, parent

    def now(self) -> datetime:
        return datetime.fromtimestamp(time.time() if self.clock is None else self.clock,
                                      _STAMP_ZONE)

    def add_content(self, asset_id: str, files: list[dict[str, Any]], *,
                    status: str = "available", age_s: float = 0.0) -> str:
        """A version of a held asset made ``age_s`` before the double's clock, as if uploaded earlier; its ID."""
        with self._lock:
            content = self._new_content(asset_id, json.loads(json.dumps(files)), status)
            made = (self.now() - timedelta(seconds=age_s)).isoformat(timespec="microseconds")
            content["created_at"] = content["updated_at"] = made
            self.declared[content["id"]] = [f["filename"] for f in files]
            self._refresh(asset_id)
            return content["id"]

    # --- answering ------------------------------------------------------------

    def _answer(self, req: Seen) -> Scripted:
        scripted = self._scripts.get((req.method, req.path))
        if scripted:
            return scripted.pop(0) if len(scripted) > 1 else scripted[0]
        if len(req.body) > MAX_BODY_BYTES:
            return Scripted(400, b"<html><body><h1>Bad Request (400)</h1></body></html>",
                            {"Content-Type": "text/html", "Connection": "close"})
        if req.header("Authorization") not in ([f"Bearer {t}"]
                                               for t in (self.token, *self.also_accepted)):
            return Scripted(401, {"detail": "Authentication credentials were not provided."},
                            {"WWW-Authenticate": 'Bearer realm="api"'})
        parts = [p for p in req.path.split("/") if p]
        body: Any = None
        if req.body:
            try:
                body = json.loads(req.body.decode("utf-8"), parse_float=Decimal)
            except ValueError:
                return Scripted(400, {"detail": "JSON parse error - Expecting value"})
        try:
            if parts[:2] == ["api", "assets"]:
                return self._assets(req, parts, body)
            if parts[:2] == ["api", "transfers"]:
                return self._transfer(req, parts, body)
            if parts[:2] == ["api", "collections"] and parts[3:] == ["folder-tree"]:
                return self._folder_tree(req, parts[2], body)
        except Unstorable:
            return Scripted(500, b"DataError: unsupported Unicode escape sequence",
                            {"Content-Type": "text/plain"})
        return super()._answer(req)

    def _stamp(self) -> str:
        self._last = max(self.now(), self._last + timedelta(microseconds=1))
        return self._last.isoformat(timespec="microseconds")

    def _view(self, asset: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(asset))

    def _assets(self, req: Seen, parts: list[str], body: Any) -> Scripted:
        if len(parts) == 2:
            if req.method == "GET":
                return self._listing(req)
            if req.method == "POST":
                return self._create(body)
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        asset = self.assets.get(parts[2])
        if asset is None:
            return Scripted(404, {"detail": "Not found."})
        rest = parts[3:]
        if not rest:
            if req.method == "GET":
                return Scripted(200, self._view(asset))
            if req.method == "PATCH":
                return self._patch(asset, body)
            if req.method == "DELETE":
                self.trashed[asset["id"]] = self.assets.pop(asset["id"])
                return Scripted(204, b"", {"Content-Type": "text/plain"})
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        if rest == ["merge-metadata"] and req.method == "POST":
            return self._merge(asset, body)
        if rest == ["relationships"]:
            return self._relationships(req, asset, body)
        if rest[:1] == ["content"]:
            return self._content(req, asset, rest[1:], body)
        return Scripted(404, b"<html><body>Not Found</body></html>", {"Content-Type": "text/html"})

    def _listing(self, req: Seen) -> Scripted:
        query = req.query
        items = list(self.assets.values())
        if "owner_id" in query:
            items = [a for a in items if a["owner_id"] == query["owner_id"][0]
                     and a["owner_type"] == (query.get("owner_type") or ["project"])[0]]
        if "title" in query:
            items = [a for a in items if a["title"] in query["title"]]
        if "collection_id" in query:
            items = [a for a in items if self.placed.get(a["id"]) == query["collection_id"][0]]
        limit = max(1, min(100, int((query.get("limit") or ["100"])[0])))
        start = int(base64.urlsafe_b64decode((query.get("cursor") or [""])[0]).decode() or 0)
        page = items[start:start + limit]
        more = start + limit < len(items)
        headers = {"X-Page-Limit": str(limit), "X-Has-More": "true" if more else "false"}
        if more:
            headers["X-Next-Cursor"] = base64.urlsafe_b64encode(
                str(start + limit).encode()).decode()
        return Scripted(200, [self._view(a) for a in page], headers)

    def _create(self, body: Any) -> Scripted:
        if not isinstance(body, dict):
            return Scripted(400, {"non_field_errors": [
                "Invalid data. Expected a dictionary, but got list."]})
        missing = {k: ["This field is required."] for k in ("title", "owner_type", "owner_id")
                   if not body.get(k)}
        if missing:
            return Scripted(400, missing)
        owner = body["owner_id"]
        collection = body.get("collection_id")
        if collection is not None and self.collections.get(collection, {}).get(
                "owner_project_id") != owner:
            return Scripted(400, {"collection_id": "Collection not found."})
        kind = body.get("record_type", "dataset")
        if kind not in self.record_types:
            return Scripted(400, {"record_type": [f'"{kind}" is not a valid choice.']})
        for held_id, held in self.assets.items():
            if (held["title"] == body["title"] and held["owner_id"] == owner
                    and self.placed.get(held_id) == collection):
                return Scripted(200, self._view(held))
        metadata = stored(body.get("metadata") or {})
        stamp = self._stamp()
        asset = {
            "id": str(uuid.uuid4()), "title": body["title"],
            "description": stored(body.get("description", "")),
            "alias": stored(body.get("alias", "")), "record_type": kind,
            "tags": _tags(body.get("tags")), "metadata": metadata,
            "owner_type": body["owner_type"], "owner_id": owner,
            "created_at": stamp, "updated_at": stamp, "current_content": None,
        }
        self.assets[asset["id"]] = asset
        self.placed[asset["id"]] = collection
        return Scripted(201, self._view(asset))

    def _patch(self, asset: dict[str, Any], body: Any) -> Scripted:
        if not isinstance(body, dict):
            return Scripted(400, {"non_field_errors": ["Invalid data."]})
        if "record_type" in body and body["record_type"] not in self.record_types:
            return Scripted(400, {"record_type": [
                f'"{body["record_type"]}" is not a valid choice.']})
        for name in ("title", "alias", "description", "record_type"):
            if name in body:
                asset[name] = stored(body[name])
        if "tags" in body:
            asset["tags"] = _tags(body["tags"])
        if "metadata" in body:
            asset["metadata"] = stored(body["metadata"])
        asset["updated_at"] = self._stamp()
        return Scripted(200, self._view(asset))

    def _merge(self, asset: dict[str, Any], body: Any) -> Scripted:
        if not isinstance(body, dict) or not isinstance(body.get("metadata"), dict):
            return Scripted(400, {"metadata": ["This field is required."]})
        if body.get("mode") != "replace":
            return Scripted(400, {"mode": ["Only replace is modelled by this double."]})
        if "expected_updated_at" not in body:
            return Scripted(400, {"expected_updated_at": ["This field is required."]})
        if not _same_instant(body["expected_updated_at"], asset["updated_at"]):
            return Scripted(409, {"detail": CHANGED_DETAIL})
        asset["metadata"] = stored(body["metadata"])
        asset["updated_at"] = self._stamp()
        return Scripted(200, self._view(asset))

    def _folder_tree(self, req: Seen, parent: str, body: Any) -> Scripted:
        if req.method != "POST":
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        held = self.collections.get(parent)
        if held is None:
            return Scripted(404, {"detail": "Not found."})
        paths = body.get("paths") if isinstance(body, dict) else None
        if not isinstance(paths, list) or not paths:
            return Scripted(400, {"paths": ["This field is required."]})
        items, made = [], 0
        for path in paths:
            child = next((c for c in self.collections.values()
                          if c.get("parent_id") == parent and c["title"] == path), None)
            created = child is None
            if created:
                child_id = str(uuid.uuid4())
                self.add_collection(child_id, path, held["owner_project_id"], parent)
                child = self.collections[child_id]
                made += 1
            items.append({"path": path, "collection_id": child["id"], "created": created})
        return Scripted(200, {"items": items, "created_count": made,
                              "reused_count": len(items) - made})

    def _edge_view(self, edge: dict[str, Any], outgoing: bool) -> dict[str, Any]:
        other = self.assets[edge["to"] if outgoing else edge["from"]]
        return {"id": edge["id"], "type": edge["type"],
                "direction": "outgoing" if outgoing else "incoming",
                "related_asset": {"id": other["id"], "title": other["title"],
                                  "alias": other["alias"]},
                "analysis_mode": None, "qualifier_note": ""}

    def _relationships(self, req: Seen, asset: dict[str, Any], body: Any) -> Scripted:
        if req.method == "GET":
            mine = sorted((e for e in self.edges.values()
                           if e["from"] in self.assets and e["to"] in self.assets),
                          key=lambda e: e["id"])
            listed = ([self._edge_view(e, True) for e in mine if e["from"] == asset["id"]]
                      + [self._edge_view(e, False) for e in mine if e["to"] == asset["id"]])
            headers = {"X-Truncated": "true"} if len(listed) > EDGES_LISTED else {}
            return Scripted(200, listed[:EDGES_LISTED], headers)
        if req.method != "POST":
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        if not isinstance(body, dict):
            return Scripted(400, {"non_field_errors": ["Invalid data."]})
        kind = body.get("type")
        if not isinstance(kind, str) or not kind.strip() or len(kind.strip()) > 255:
            return Scripted(400, {"type": ["Ensure this field is valid."]})
        target = body.get("to_asset_id")
        if target in self.trashed:
            return Scripted(404, {"detail": "to_asset_id not found."})
        if target not in self.assets:
            return Scripted(404, {"detail": "Not found."})
        kind = kind.strip()
        for edge in self.edges.values():
            if (edge["from"], edge["to"], edge["type"]) == (asset["id"], target, kind):
                return Scripted(409, {"detail": "An identical relationship already exists."})
        edge = {"id": str(uuid.uuid4()), "from": asset["id"], "to": target, "type": kind}
        self.edges[edge["id"]] = edge
        return Scripted(201, self._edge_view(edge, True))

    # --- content and transfers ---------------------------------------------------

    def _new_content(self, asset_id: str, files: list[dict[str, Any]],
                     status: str) -> dict[str, Any]:
        content_id = str(uuid.uuid4())
        stamp = self._stamp()
        content = {"id": content_id, "asset_id": asset_id, "status": status,
                   "storage_path": f"{asset_id}/{content_id}/", "files": files,
                   "file_count": len(files), "version_action": "new_version",
                   "created_at": stamp, "updated_at": stamp}
        self.contents.setdefault(asset_id, []).append(content)
        return content

    def _refresh(self, asset_id: str) -> None:
        versions = self.contents.get(asset_id, [])
        current = (next((c for c in reversed(versions) if c["status"] == "available"), None)
                   or next((c for c in reversed(versions) if c["status"] == "uploading"), None))
        if asset_id not in self.assets:
            return
        self.assets[asset_id]["current_content"] = (
            None if current is None else json.loads(json.dumps(current)))

    def _content(self, req: Seen, asset: dict[str, Any], rest: list[str], body: Any) -> Scripted:
        versions = self.contents.setdefault(asset["id"], [])
        if rest:
            held = next((c for c in versions if c["id"] == rest[0]), None)
            if held is None:
                return Scripted(404, {"detail": "Not found."})
            if req.method == "GET":
                return Scripted(200, json.loads(json.dumps(held)))
            if req.method == "DELETE":
                versions.remove(held)
                self._refresh(asset["id"])
                return Scripted(204, b"", {"Content-Type": "text/plain"})
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        if req.method == "GET":
            return Scripted(200, [json.loads(json.dumps(c)) for c in reversed(versions)
                                  if c["status"] != "failed"])
        if req.method != "POST":
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        files = body.get("files") if isinstance(body, dict) else None
        if not isinstance(files, list) or not files or not all(
                isinstance(f, dict) and isinstance(f.get("filename"), str) and f["filename"]
                for f in files):
            return Scripted(400, {"files": ["Each file needs a filename."]})
        declared = [{k: v for k, v in f.items() if k in ("filename", "size", "checksum")}
                    for f in files]
        carried: list[dict[str, Any]] = []
        base = body.get("base_content_id")
        if base is not None:
            available = [c for c in versions if c["status"] == "available"]
            pending = [c for c in versions if c["status"] == "uploading"]
            if not available or available[-1]["id"] != base or pending:
                return Scripted(409, {"detail": PENDING_DETAIL})
            names = {f["filename"] for f in declared}
            carried = [{k: v for k, v in f.items() if k in ("filename", "size", "checksum")}
                       for f in available[-1]["files"] if f["filename"] not in names]
        content = self._new_content(asset["id"], carried + declared, "uploading")
        self.declared[content["id"]] = [f["filename"] for f in declared]
        self._refresh(asset["id"])
        return Scripted(201, json.loads(json.dumps(content)))

    def _content_by_id(self, content_id: Any) -> dict[str, Any] | None:
        for versions in self.contents.values():
            for content in versions:
                if content["id"] == content_id:
                    return content
        return None

    def _transfer(self, req: Seen, parts: list[str], body: Any) -> Scripted:
        if req.method != "POST":
            return Scripted(405, {"detail": f'Method "{req.method}" not allowed.'})
        if len(parts) == 2:
            content = self._content_by_id((body or {}).get("content_id"))
            if content is None:
                return Scripted(404, {"detail": "Not found."})
            if content["status"] != "uploading":
                return Scripted(409, {"detail": "Content is not awaiting an upload."})
            transfer = {"id": str(uuid.uuid4()), "content": content["id"],
                        "asset": content["asset_id"], "status": "pending"}
            self.transfers[transfer["id"]] = transfer
            base = self.storage.url if self.storage is not None else "http://127.0.0.1:9"
            return Scripted(201, {
                "transfer_id": transfer["id"],
                "credentials": {"access_key_id": "FAKEACCESSKEY", "secret_access_key":
                                "fake-secret", "session_token": "fake-session"},
                "endpoint": base, "prefix": content["storage_path"],
                "files": [{"filename": name, "put_url":
                           f"{base}/{BUCKET}/{content['storage_path']}{name}"
                           "?X-Amz-Expires=3539&X-Amz-Signature=fakesignature"}
                          for name in self.declared.get(content["id"], [])]})
        transfer = self.transfers.get(parts[2])
        if transfer is None or len(parts) != 4 or parts[3] not in ("complete", "abort"):
            return Scripted(404, {"detail": "Not found."})
        if transfer["status"] != "pending":
            return Scripted(409, {"detail": f"Transfer already {transfer['status']}."})
        content = self._content_by_id(transfer["content"])
        if parts[3] == "abort":
            transfer["status"] = "failed"
            if content is not None and content["status"] == "uploading":
                content["status"] = "failed"
            self._refresh(transfer["asset"])
            return Scripted(204, b"", {"Content-Type": "text/plain"})
        good = content is not None and self._received(content)
        transfer["status"] = "completed" if good else "failed"
        if content is not None:
            content["status"] = "available" if good else "failed"
            content["updated_at"] = self._stamp()
            if good:
                verified = datetime.now(timezone.utc).isoformat()
                for entry in content["files"]:
                    if str(entry.get("checksum", "")).startswith("sha256:"):
                        entry["checksum_verified_at"] = verified
                        entry["checksum_verification"] = "repository_agent"
                if transfer["asset"] in self.assets:
                    self.assets[transfer["asset"]]["updated_at"] = self._stamp()
        self._refresh(transfer["asset"])
        return Scripted(200, {"id": transfer["id"], "status": transfer["status"]})

    def _received(self, content: dict[str, Any]) -> bool:
        """Whether the storage holds each file the version's declaration named, as declared."""
        by_name = {f["filename"]: f for f in content["files"]}
        for name in self.declared.get(content["id"], []):
            held = (self.storage.objects.get(f"/{BUCKET}/{content['storage_path']}{name}")
                    if self.storage is not None else None)
            entry = by_name.get(name, {})
            if held is None or held[0] != entry.get("size"):
                return False
            checksum = str(entry.get("checksum") or "")
            if checksum.startswith("sha256:") and checksum != f"sha256:{held[1]}":
                return False
        return True


# --- the contract suite's entry ----------------------------------------------------

_SHARED: dict[str, Any] = {}
_SHARED_LOCK = threading.Lock()


def shared_double() -> KeepingDataerai:
    """One ``KeepingDataerai`` and its storage for the whole test process, started at first use.

    The contract suite's fixture makes a backend with no teardown, so a
    double per backend would be a server per test left running. Each backend
    is given a project and a parent collection of its own instead
    (``new_place``), so no test sees another's records.
    """
    with _SHARED_LOCK:
        if "double" not in _SHARED:
            storage = FakeStorage().start()
            _SHARED["double"] = KeepingDataerai(storage=storage).start()
        return _SHARED["double"]


@dataclass(frozen=True, slots=True, repr=False)
class _ContractConfig(CatalogConfig):  # type: ignore[misc]
    """A configuration whose token is the double's, so the environment is never written.

    ``CatalogConfig.token`` reads ``NIMBUS_CATALOG_PAT``; a factory that set
    it would leave it set past its test, since the contract suite's fixture
    has no teardown. The token here is the double's, and the backend is
    handed it by ``DataeraiHttp``'s ``token_for``.
    """

    @property
    def token(self) -> str:
        return TOKEN


def contract_backend():
    """``DataeraiCatalog`` against ``shared_double``, in a project and parent collection of its own."""
    from nimbus.catalog import DataeraiCatalog
    from nimbus.catalog.backends.dataerai_http import DataeraiHttp

    double = shared_double()
    project, parent = double.new_place()
    config = _ContractConfig(host=double.url, backend="dataerai", dataerai_project=project,
                             dataerai_collection=parent)
    return DataeraiCatalog(config, http=DataeraiHttp(config, token_for=lambda host: TOKEN))
