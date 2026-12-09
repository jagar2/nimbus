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

For the stories that write (S-0001-3 on), the server also keeps assets and
makes collections, as the requirement's terms "as measured" and "stores what
it is sent" say. Each behaviour, and where it comes from:

* ``GET /api/assets/`` lists the assets in no Trash, each the whole asset with
  its metadata, filtered by ``owner_type`` and ``owner_id`` across the whole
  project, by ``collection_id`` to direct members, and by ``title`` (exact,
  case-sensitive, repeatable). It is always paged: ``X-Page-Limit`` (``limit``
  clamped to 1 to 100) and ``X-Has-More``, ``X-Next-Cursor`` only while there
  is more. Measured (first live report, items 1 and 11; second live report,
  section A, "project-wide owner_type=project&owner_id=P works").
* ``GET /api/assets/{id}/`` answers the asset; ``GET
  /api/assets/{id}/relationships/`` a bare array of its edges (documented as
  an array of ``AssetRelationship``; measured, first live report, item 8). An
  unknown asset is 404 ``{"detail": "Not found."}``. ``POST
  /api/assets/{id}/relationships/`` makes an outgoing edge, which the target
  lists as incoming (documented as ``AssetRelationshipWrite``; answers as
  measured, item 8: see ``_relate``). An edge to an asset in Trash is in no
  listing (same item). The listing gives outgoing edges first, then incoming,
  each ordered by edge ID, and at most ``RELATIONSHIP_LISTING_LIMIT`` (500) of
  them; a cut listing carries ``X-Truncated: true`` and no paging header, a
  whole one no such header (first live report, item 8, "Cut"; transcript items
  8.6, 8.7a and 8.7b). ``add_edge`` makes an edge as the instance's own
  service would, without a request.
* ``trash_asset`` puts an asset in Trash as a person would; it is kept as it
  was, and its title is free (first live report, item 7). Trash's own paths
  are not modelled (a ``GET`` there is 404, any other method 405), since no
  criterion lets nimbus send there.
* Every request keeps the status it was answered with (``Received.status``),
  and ``rendezvous`` holds requests until several have arrived, for the
  criteria about what happens when two clients write at once.
* ``POST /api/assets/`` with no ``client_asset_id`` answers 201 with a new
  asset at an ID of the server's choosing; where an asset of that title, owner
  and collection is held (in no Trash), 200 with it, writing nothing
  (measured: first live report, item 3.5c; second live report, section A).
  The answer has no ``collection_id`` (measured, item 3.1): where an asset
  lies is kept by the server, for a test to read (``collection_of``).
  ``record_type`` outside ``record_types`` is 400 ``{"record_type": ["\"x\" is
  not a valid choice."]}``; the default list is the documented one plus the
  nine of DSS-6870, so an instance that has them is the default (Q16). A
  ``collection_id`` the server does not hold for that owner is 400
  ``{"collection_id": "Collection not found."}`` (measured, item 2). A missing
  title, owner type or owner is 400 naming each (measured, item 3.9).
* ``PATCH /api/assets/{id}/`` replaces the fields it is given (``tags`` whole),
  ignores what it does not know, and moves ``updated_at`` every time
  (measured, item 5).
* ``POST /api/assets/{id}/merge-metadata/`` in ``replace`` mode replaces the
  metadata whole and answers 200 with the asset; 400 without
  ``expected_updated_at``; 409 with the measured text where it is not the
  asset's ``updated_at`` to the microsecond (second live report, section C).
  Other modes are not modelled. ``edit_asset`` changes a held asset as a
  person in the web app, or another process, would, moving ``updated_at``
  (S-0001-4's criteria write under nimbus this way).
* Every metadata write alters what it keeps as measured (first live report,
  item 4): a string that, trimmed, is a JSON object or array becomes that
  structure, recursively; a float of magnitude 1e16 or more becomes the
  integer its shortest decimal text names (transcript item 4.10); -0.0
  becomes 0.0. A string or key holding U+0000 or a lone
  surrogate is answered 500 with a plain-text page; a ``__proto__`` key 400.
  Tags have white space collapsed and are de-duplicated without regard to
  case (item 5).
* ``POST /api/collections/{parent}/folder-tree/`` is an atomic find-or-create
  of each path's child under the parent, reusing the first-made where several
  share the title, and answers 200 ``{"items": [{"path", "collection_id",
  "created"}], "created_count", "reused_count"}`` (second live report, section
  B; transcript items B.3a to B.3k). An unknown parent is 404.
  ``POST /api/collections/`` makes a new collection every time (section B,
  "8 parallel gave 8").
* A request body above ``BODY_LIMIT`` (2621440 bytes) is answered 400 with an
  HTML page, before it is read, and the connection is closed (first live
  report, item 10; second live report, section C). Such a request is kept
  with ``oversize`` set and the body unread.

``kadi_records(server)`` answers Kadi's record paths instead, enough for
``KadiCatalog.upsert`` to go through: it stands for no part of Dataerai.

For S-0001-11's criteria, which state what nimbus does against an instance
that is hostile or broken, an answer may also be any bytes at all
(``Canned.raw``: a status line that is not HTTP, a header that repeats or
holds what HTTP forbids, an answer cut short), or written by a script, byte by
byte, as slowly as a criterion says (``Canned.script``, with ``dribble`` and
``at_once_then``); ``decorate(fn)`` alters every answer after it is chosen.
``SlowHandshakeServer`` gives its side of a TLS handshake one byte at a time.
None of this is Dataerai's documented behaviour: each stands for what the
requirement says the instance, or something in front of it, may do.

For S-0001-6 (an upload by presigned ``PUT``) the server keeps each asset's
content versions and the transfers made for them, and ``StorageServer`` stands
for the object store a transfer's address points at. Each behaviour, and where
it comes from (first live report, item 9, with transcript items 9.0 to 9.13;
second live report, sections C and E):

* ``POST /api/assets/{id}/content/`` declares a version: 201 with it, status
  ``uploading``, its ``files`` as declared (an entry keeps ``checksum`` only
  where it was declared: item 9, "DIFFERS (AC-0001-39)"). With
  ``base_content_id`` the version also holds the base's files, a file of the
  same name replaced (9.6a, 9.9f; the replacing is documented, not measured);
  a base that is not the current ``available`` version, or any version
  pending, is 409 (9.9l, 9.9m; second report, E). ``files`` missing, empty or
  an entry with no ``filename`` is 400 (9.1a to 9.1d).
* ``GET /api/assets/{id}/content/`` lists the versions that did not fail,
  newest first, as a bare array (9.5b, 9.9k; failed ones are absent: item 9,
  "Failed versions are absent"); ``GET .../content/{cid}/`` answers any
  version, a failed one too (9.8e); ``DELETE .../content/{cid}/`` removes it,
  204 (second report, E).
* The asset's ``current_content`` is the newest ``available`` version, or,
  where none is, the newest ``uploading`` one (second report, E), or ``null``
  (9.12i). ``pin_current`` overrides this for a test.
* ``POST /api/transfers/`` with ``content_id``, ``type``, ``files``,
  ``file_hashes`` and ``supported_protocols`` ``["s3-presigned"]`` answers
  201 with ``transfer_id``, ``credentials`` (``access_key_id``,
  ``secret_access_key``, ``session_token`` and the rest: 9.2), ``endpoint``,
  ``prefix`` and ``files`` of ``{"filename", "put_url"}``, the address on the
  storage (9.2). A ``sha256`` that is not 64 hex digits, a ``path`` not in the
  version and a ``size`` other than the version's are 400 (9.2b to 9.2e); an
  unknown content is 404 (9.2g); a version no longer ``uploading`` 409 (9.5e).
  With ``already_present_sha256`` holding a file's hash, its entry is
  ``{"filename", "already_present": true}`` with no address: documented
  (``TransferInitiateFile``) and read in Dataerai's code, never measured,
  since the measured instance had the skip off (9.7b).
* ``POST /api/transfers/{t}/complete/`` checks each file of the declaration
  against what the storage holds at its address: its size, and the
  ``sha256:`` checksum where the entry has one (9.8i, 9.10d; the
  ``file_hashes`` are not compared: 9.8p). Answered 200 either way: with the
  transfer ``completed``, the version ``available`` and the asset's
  ``updated_at`` moved (second report, C, "content uploads" move it); or with
  the transfer ``failed`` and the version ``failed``, which is how a refusal
  was measured (9.8c, 9.10d). Again after either, 409 ``Transfer already
  <status>.`` (9.4b, 9.8l). ``refuse_completion`` makes every completion a
  refusal. ``.../abort/`` answers 204 and fails the transfer and its version
  (9.12l to 9.12n); ``.../cancel/`` 200 ``canceled`` (9.12d).

For S-0001-7 (the first-contact check):

* ``DELETE /api/assets/{id}/`` answers 204 with no body and puts the asset in
  Trash (first live report, item 7; transcript 7.1, 7.2).
* A completion marks a ``blake3:`` checksum verified, as it marks a
  ``sha256:`` one: the daemon's uploads were measured to be listed so
  (second live report, transcript D.11e).
* ``same_title_upsert``, ``folder_tree_reuses``, ``metadata_lock``,
  ``replace_merges``, ``keeps_base_files`` and ``alter_metadata`` are the
  measured behaviour by default; a test changes one to stand for an instance
  that breaks that one assumption (AC-0001-48). None of those changes is
  Dataerai's behaviour.

``StorageServer`` takes a ``PUT`` to any path with no token, reads its body as
it comes without keeping it (so a test of memory counts none of it), and
keeps the length and SHA-256 of what it received; it answers 200 with an
``ETag`` (9.3). ``respond`` lets a test make it answer otherwise.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import socket
import ssl
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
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
    #: True when the body was above ``BODY_LIMIT`` and was refused unread.
    oversize: bool = False
    #: The status the server chose to answer with, once it chose one. An
    #: answer of raw bytes or a script is given its ``Canned.status`` all the
    #: same, which says nothing of what reached the client.
    status: int | None = None
    #: For a body the storage read as it came and did not keep (``StorageServer``):
    #: its length in bytes and its SHA-256 in lower-case hex. ``body`` is then empty.
    body_length: int | None = None
    body_sha256: str | None = None

    def header_values(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    @property
    def body_size(self) -> int:
        """The body's size in bytes, as read or, refused unread, as announced."""
        if self.oversize:
            given = self.header_values("Content-Length")
            return int(given[0]) if given and given[0].strip().isdigit() else BODY_LIMIT + 1
        return len(self.body)

    def json(self) -> Any:
        """The body as JSON, or ``None`` when it is not."""
        try:
            return json.loads(self.body.decode("utf-8"))
        except ValueError:
            return None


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


#: The offset the measured instance gave its asset stamps in (first live report, item (d)).
_STAMP_ZONE = timezone(timedelta(hours=-6))


def asset_item(asset_id: Any, title: Any, owner_id: Any, metadata: Any = None, *,
               description: str = "", alias: str | None = None,
               record_type: str = "dataset", tags: list[str] | None = None,
               updated_at: str = "2026-12-08T11:29:06.683603-06:00") -> dict[str, Any]:
    """An asset as the instance answers it: the 42 fields of the measured answer.

    First live report, item 3.1, which lists them; there is no ``collection_id``.
    Values are put in as given, whatever their type, so a test may hand back
    what the documented API never would.
    """
    return {
        "id": asset_id,
        "title": title,
        "description": description,
        "alias": title if alias is None else alias,
        "record_type": record_type,
        "tags": list(tags or []),
        "metadata": {} if metadata is None else metadata,
        "is_locked": False,
        "owner_type": "project",
        "owner_id": owner_id,
        "owner_name": "Microscopy",
        "owner_organization_id": "44ed51e9-a653-4451-9530-8cf7a4a4fddb",
        "materials_project_enabled": True,
        "notes_enabled": True,
        "interaction_policy": {"comments": True, "notes": True, "reactions": True},
        "creator_id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01",
        "created_at": "2026-12-08T11:29:06.683526-06:00",
        "updated_at": updated_at,
        "current_content": None,
        "creator_name": "Acceptance Operator",
        "effective_flags": 4095,
        "preferred_repository_id": "4d8713dc-4f61-4bf2-9636-ede423942a1a",
        "is_migrating": False,
        "is_starred": False,
        "provenance_token": "AEAACANCK2Z3EKLRJ2226PGG56WTU4CCKQOZBI7KKXVYIWR5L64HNFD3",
        "authors": [],
        "image_url": None,
        "preview_image_available": False,
        "did": f"did:dataerai:dev:asset:{str(asset_id).replace('-', '')[:32]}",
        "cited_work": None,
        "cited_works": [],
        "access_scope": "personal",
        "embargo_until": None,
        "embargo_mode": "metadata",
        "embargo_policy": None,
        "flatten_imported_metadata": True,
        "record_created_at": "2026-12-08T11:29:06.683526-06:00",
        "source_created_at": None,
        "source_created_at_key": "",
        "effective_created_at": "2026-12-08T11:29:06.683526-06:00",
        "license_spdx": None,
        "containing_collections_count": 1,
    }


def asset_page(items: list[Any], *, more: bool = False, cursor: str | None = None) -> Canned:
    """A page of the asset listing as the instance gives it: always with its paging headers."""
    headers = {"X-Page-Limit": str(ASSET_PAGE_LIMIT), "X-Has-More": "true" if more else "false"}
    if cursor is not None:
        headers["X-Next-Cursor"] = cursor
    return Canned(200, items, headers)


def is_lookup(req: Received, identifier: str | None = None) -> bool:
    """Whether ``req`` is the requirement's lookup (of ``identifier``, where given)."""
    if req.method != "GET" or req.path != "/api/assets/":
        return False
    return identifier is None or req.query.get("title") == [identifier]


def is_lookup_of(req: Received, identifier: str, project: str) -> bool:
    """Whether ``req`` is "the lookup of I" exactly as the requirement's terms say."""
    if not is_lookup(req, identifier):
        return False
    limit = req.query.get("limit") or []
    return (req.query.get("owner_type") == ["project"]
            and req.query.get("owner_id") == [project]
            and len(limit) == 1 and limit[0].isdigit() and 1 <= int(limit[0]) <= 100)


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


def rendezvous(key: Callable[[Received], "str | None"], count: int,
               within: float = 5.0) -> Callable[[Received], None]:
    """A ``respond`` function that holds requests until ``count`` of one key have arrived.

    ``key`` gives a request's key, or ``None`` for a request that is not held.
    The first ``count`` requests of each key wait for one another, at most
    ``within`` seconds, and are then routed as usual; later ones are not held.
    It answers nothing itself, so it puts no request ahead of another: it
    makes "at the same moment" certain where threads alone would make it
    likely. ``rendezvous.timed_out`` lists the keys whose wait ran out.
    """
    lock = threading.Lock()
    arrived: dict[str, int] = {}
    events: dict[str, threading.Event] = {}
    timed_out: list[str] = []

    def _hold(req: Received) -> None:
        name = key(req)
        if name is None:
            return None
        with lock:
            seen = arrived.get(name, 0)
            if seen >= count:
                return None
            arrived[name] = seen + 1
            event = events.setdefault(name, threading.Event())
            if seen + 1 == count:
                event.set()
        if not event.wait(within):
            with lock:
                timed_out.append(name)
        return None

    _hold.timed_out = timed_out  # type: ignore[attr-defined]
    return _hold


#: Dataerai's largest page, measured: ``limit=5000`` gives ``X-Page-Limit: 500``.
MAX_PAGE_LIMIT = 500
#: The largest page of assets: the asset listing always sends ``X-Page-Limit: 100`` (measured).
ASSET_PAGE_LIMIT = 100
#: The most edges ``GET /api/assets/{id}/relationships/`` lists (first live report, item 8).
RELATIONSHIP_LISTING_LIMIT = 500
#: The largest request body the instance takes with a bearer token (measured; D12).
BODY_LIMIT = 2621440

#: The page Dataerai gives for a body above ``BODY_LIMIT`` (measured: HTML, 400).
TOO_LARGE_PAGE = (b"<!DOCTYPE html><html><head><title>Bad Request (400)</title></head>"
                  b"<body><h1>Bad Request (400)</h1></body></html>")

#: Dataerai's record types, as documented (``RecordTypeEnum``).
DOCUMENTED_RECORD_TYPES = frozenset((
    "instrument", "instrument_part", "supply", "dataset", "figure", "sample_specimen",
    "synthesis", "fabrication", "processing", "assembly", "measurement", "imaging",
    "spectroscopy", "diffraction_scattering", "mechanical_testing", "thermal_analysis",
    "electrical_testing", "chemical_assay", "biological_assay", "environmental_observation",
    "calibration", "quality_control", "simulation", "analysis", "model", "protocol_workflow",
    "software_code", "jupyter_notebook", "log",
))
#: The nine record types DSS-6870 adds (D3), as the requirement names them.
DSS_6870_RECORD_TYPES = frozenset((
    "experiment", "electron_microscopy", "stem_imaging", "tem_imaging", "eds", "eels",
    "electron_diffraction", "four_d_stem", "electron_tomography",
))

#: The text of the 409 ``merge-metadata`` gives on a stale stamp (measured).
#: The 409 to an edge the source already has (first live report, item 8).
DUPLICATE_EDGE = "An identical relationship already exists."
STALE_STAMP ="Record changed since review. Reload it and review your metadata again."

#: The allocation and bucket of the measured instance's addresses (9.2), as this server names them.
ALLOCATION = "d8f592f6-f49c-4cdf-9958-c5db062177c9"
BUCKET = "nimbus-acceptance"
#: The storage credentials a transfer's answer carries unless a test chooses others.
DEFAULT_CREDENTIALS = {
    "access_key_id": "NIMBUSACCEPTKEY0000001",
    "secret_access_key": "nimbus-acceptance-secret-access-key-0000000001",
    "session_token": "nimbus-acceptance-session-token-0000000000000000000001",
}
#: The signature an address's query carries unless a test chooses another.
DEFAULT_SIGNATURE = "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0"
#: What the address's own ``X-Amz-Credential`` and ``X-Amz-Security-Token`` hold:
#: texts of the URL's, not the three of ``credentials`` (see AC-0001-66's test).
URL_ACCESS_KEY = "NIMBUSURLKEY000000002"
URL_SESSION_TOKEN = "nimbus-url-session-token-0002"
_SHA256_HEX = re.compile(r"[0-9A-Fa-f]{64}")


def quota_refusal(incoming: int) -> dict[str, Any]:
    """The body of a 409 for a write the allocation has no room for (first live report, 9.13a).

    Its shape and ``code`` are as measured; the words of ``detail`` are this server's.
    """
    return {"detail": "Storage quota exceeded: the write needs more bytes than are left.",
            "code": "ERR_QUOTA_EXCEEDED",
            "quota": {"resource": "bytes", "scope": "allocation",
                      "selected_allocation_id": ALLOCATION,
                      "blocking_allocation_id": ALLOCATION, "limit": 10737418240,
                      "used": 10737418000, "reserved": 0, "remaining": 240,
                      "incoming": incoming}}


class _ServerError(Exception):
    """A write the measured instance answers 500 (U+0000, a lone surrogate)."""


def _has_bad_character(text: str) -> bool:
    return "\x00" in text or any(0xD800 <= ord(c) <= 0xDFFF for c in text)


def _object_depth(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + max((_object_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return max((_object_depth(v) for v in value), default=0)
    return 0


def stored_as_measured(value: Any) -> Any:
    """``value`` as the measured instance keeps it; raises for what it answers 500 or 400.

    A string that, trimmed, is a JSON object or array becomes that structure,
    recursively, unless it holds 12 or more levels of objects; a float of
    magnitude 1e16 or more becomes an integer (``measured_integer``); -0.0
    becomes 0.0. A string or
    key holding U+0000 or a lone surrogate raises ``_ServerError``; a key
    ``__proto__`` raises ``ValueError``.
    """
    if isinstance(value, dict):
        kept = {}
        for key, item in value.items():
            if _has_bad_character(key):
                raise _ServerError(key)
            if key == "__proto__":
                raise ValueError("metadata contains a reserved key: __proto__")
            kept[key] = stored_as_measured(item)
        return kept
    if isinstance(value, list):
        return [stored_as_measured(item) for item in value]
    if isinstance(value, str):
        if _has_bad_character(value):
            raise _ServerError(value[:20])
        trimmed = value.strip()
        if trimmed[:1] in ("{", "[") and trimmed[-1:] in ("}", "]"):
            try:
                parsed = json.loads(trimmed)
            except ValueError:
                return value
            if isinstance(parsed, (dict, list)) and _object_depth(parsed) < 12:
                return stored_as_measured(parsed)
        return value
    if isinstance(value, float):
        if value == 0.0:
            return 0.0
        if math.isfinite(value) and abs(value) >= 1e16:
            return measured_integer(value)
    return value


def measured_integer(value: float) -> int:
    """The integer literal the measured instance gives back for a float of magnitude 1e16 or more.

    It is the integer the float's shortest decimal text names, not the float's
    exact binary value: ``1e+23`` comes back as ``100000000000000000000000``,
    which Python does not count equal to ``1e23`` though ``float`` of it is
    (first live report, transcript item 4.10, "f_1e23", "f_avogadro",
    "f_1p5e300").
    """
    return int(Decimal(repr(value)))


def _deep_merge(held: Any, given: Any) -> Any:
    """``given`` laid over ``held``, object by object, every key of ``held`` kept."""
    if not (isinstance(held, dict) and isinstance(given, dict)):
        return given
    merged = dict(held)
    for key, value in given.items():
        merged[key] = _deep_merge(held.get(key), value) if key in held else value
    return merged


def normalised_tags(tags: list[Any]) -> list[str]:
    """Tags as the instance keeps them: white space collapsed, de-duplicated by case."""
    kept: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        text = " ".join(str(tag).split())
        if text and text.lower() not in seen:
            seen.add(text.lower())
            kept.append(text)
    return kept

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
    r"/api/collections/{uuid}/[a-z_-]+/",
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


def _json_body(req: Received) -> "dict[str, Any] | Canned":
    """A write's body as a JSON object, or the answer the instance gives when it is not one.

    Measured (first live report, item 10): a body that is not JSON, or holds
    ``NaN``, is 400 ``{"detail": "JSON parse error - ..."}``; one that is JSON
    but not an object is 400 ``{"non_field_errors": [...]}``.
    """

    def _refuse(constant: str) -> Any:
        raise ValueError(constant)

    try:
        body = json.loads(req.body.decode("utf-8"), parse_constant=_refuse)
    except (ValueError, UnicodeDecodeError):
        return Canned(400, {"detail": "JSON parse error - Expecting value"})
    if not isinstance(body, dict):
        return Canned(400, {"non_field_errors": [
            f"Invalid data. Expected a dictionary, but got {type(body).__name__}."]})
    return body


def _instant(stamp: Any) -> datetime | None:
    """The instant a stamp names; ``Z``, an offset and a space for ``T`` are all taken (measured)."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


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
        #: id -> asset, as ``asset_item`` gives it.
        self.assets: dict[str, dict[str, Any]] = {}
        #: asset id -> the collection it lies in, or ``None``.
        self.placement: dict[str, str | None] = {}
        #: asset ids in Trash: in no listing, and 404 on their own paths.
        self.trashed: set[str] = set()
        #: asset id -> its edges, as the relationships listing gives them.
        self.edges: dict[str, list[dict[str, Any]]] = {}
        #: The record types ``POST`` and ``PATCH`` take.
        self.record_types: set[str] = set(DOCUMENTED_RECORD_TYPES | DSS_6870_RECORD_TYPES)
        #: asset id -> its content versions, oldest first.
        self.contents: dict[str, list[dict[str, Any]]] = {}
        #: content id -> the names of the files its own declaration named.
        self._declared: dict[str, list[str]] = {}
        #: asset id -> the content a test made current whatever its status.
        self._pinned: dict[str, str] = {}
        #: transfer id -> the transfer, as this server keeps it.
        self.transfers: dict[str, dict[str, Any]] = {}
        #: The object store a transfer's address points at; set by the test.
        self.storage: "StorageServer | None" = None
        #: The storage credentials a transfer's answer carries.
        self.credentials: dict[str, str] = dict(DEFAULT_CREDENTIALS)
        #: The signature in each address's query.
        self.signature = DEFAULT_SIGNATURE
        #: Given a file's name and the address this server made for it, the
        #: address the transfer's answer gives instead.
        self.put_url_rewrite: Callable[[str, str], str] | None = None
        #: Hashes (lower-case hex) the instance already holds, so a transfer
        #: marks such a file ``already_present`` (the skip read in code).
        self.already_present_sha256: set[str] = set()
        #: When true, every completion is refused, as measured: 200, ``failed``.
        self.refuse_completion = False
        # For the criteria about an instance that does not behave as measured
        # (S-0001-7's AC-0001-48). Each default is the measured behaviour; a
        # test changes one to stand for an instance that breaks one assumption.
        #: A create of a title the collection holds answers it, writing nothing.
        self.same_title_upsert = True
        #: ``folder-tree`` reuses a child of the title asked for.
        self.folder_tree_reuses = True
        #: ``merge-metadata`` in replace mode refuses a stamp that is not the asset's.
        self.metadata_lock = True
        #: ``merge-metadata`` in replace mode merges instead (not measured: a broken instance).
        self.replace_merges = False
        #: A declaration with ``base_content_id`` keeps the base's other files.
        self.keeps_base_files = True
        #: Given the metadata as the instance keeps it, what it keeps instead.
        self.alter_metadata: Callable[[Any], Any] | None = None
        #: The instance's own clock, in seconds since the epoch, when a test
        #: fixed it (``fix_clock``); ``None`` is the machine's clock. It gives
        #: the ``Date`` of every answer and every stamp the server makes.
        self.clock: float | None = None
        self._stamp = datetime(2026, 12, 8, 11, 30, 0, tzinfo=_STAMP_ZONE)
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

    def add_asset(self, title: str, project_id: str, collection_id: str | None,
                  metadata: dict[str, Any] | None = None, *, asset_id: str | None = None,
                  **fields: Any) -> str:
        """An asset the instance holds, as if made earlier; its ID, chosen here unless given."""
        new_id = asset_id or str(uuid.uuid4())
        with self._lock:
            self.assets[new_id] = asset_item(new_id, title, project_id, metadata or {},
                                             updated_at=self._next_stamp(), **fields)
            self.placement[new_id] = collection_id
            self.edges.setdefault(new_id, [])
        return new_id

    def edit_asset(self, asset_id: str, change: Callable[[dict[str, Any]], None], *,
                   moves_stamp: bool = True) -> str:
        """Change a held asset in place, as a person or another process would; its ``updated_at``.

        ``change`` is given the asset as the server keeps it. A write moves
        ``updated_at`` (measured: second live report, section C, "What moves
        updated_at"); ``moves_stamp=False`` is for a test that alters what the
        instance stored as part of a write nimbus made, which moved it already.
        """
        with self._lock:
            asset = self.assets[asset_id]
            change(asset)
            if moves_stamp:
                asset["updated_at"] = self._next_stamp()
            return asset["updated_at"]

    def collection_of(self, asset_id: str) -> str | None:
        """The collection an asset lies in, which the asset's own answer does not say."""
        with self._lock:
            return self.placement.get(asset_id)

    def children_of(self, parent_id: str) -> list[dict[str, Any]]:
        """The collections directly under ``parent_id``, first-made first."""
        with self._lock:
            return [dict(c) for c in self.collections.values() if c.get("parent_id") == parent_id]

    def assets_titled(self, title: str) -> list[str]:
        """The IDs of the assets in no Trash titled ``title``."""
        with self._lock:
            return [i for i, a in self.assets.items()
                    if a.get("title") == title and i not in self.trashed]

    def trash_asset(self, asset_id: str) -> None:
        """Put a held asset in Trash, as a person does in the web app; it is kept unchanged.

        Measured (first live report, item 7; second live report, "Trashed gives
        201 fresh"): it is in no listing, 404 on its own paths, its edges are
        in no listing, and its title is free for a new asset.
        """
        with self._lock:
            assert asset_id in self.assets, asset_id
            self.trashed.add(asset_id)

    # --- content versions and transfers (S-0001-6) ------------------------------

    def fix_clock(self, at: float) -> None:
        """Stop the instance's clock at ``at`` (seconds since the epoch), whatever the machine's says.

        Every answer's ``Date`` then names that second, and every stamp the
        server makes is at or after it.
        """
        with self._lock:
            self.clock = float(at)

    def now(self) -> datetime:
        """The instance's own time, in the zone of its stamps."""
        return datetime.fromtimestamp(time.time() if self.clock is None else self.clock,
                                      _STAMP_ZONE)

    def add_content(self, asset_id: str, files: list[dict[str, Any]], *,
                    status: str = "available", content_id: str | None = None,
                    created_at: datetime | None = None) -> str:
        """A content version of a held asset, as if uploaded earlier, newest of its versions; its ID.

        ``files`` are the entries as the version lists them. The asset's
        ``updated_at`` is left as it is. ``created_at``, when given, is the
        version's ``created_at`` and ``updated_at``, in the zone of the stamps.
        """
        with self._lock:
            content = self._new_content_held(asset_id, json.loads(json.dumps(files)), status,
                                             content_id)
            if created_at is not None:
                made = created_at.astimezone(_STAMP_ZONE).isoformat(timespec="microseconds")
                content["created_at"] = content["updated_at"] = made
            self._declared[content["id"]] = [f.get("filename") for f in files]
            self._refresh_current(asset_id)
            return content["id"]

    def contents_of(self, asset_id: str) -> list[dict[str, Any]]:
        """The asset's content versions as the server keeps them, oldest first."""
        with self._lock:
            return json.loads(json.dumps(self.contents.get(asset_id, [])))

    def alter_content(self, asset_id: str, content_id: str,
                      change: Callable[[dict[str, Any]], None]) -> None:
        """Change a held content version in place, as the instance might report it."""
        with self._lock:
            change(self._content_held(asset_id, content_id))
            self._refresh_current(asset_id)

    def pin_current(self, asset_id: str, content_id: str | None) -> None:
        """Make ``content_id`` the asset's ``current_content`` whatever its status; ``None`` undoes it."""
        with self._lock:
            if content_id is None:
                self._pinned.pop(asset_id, None)
            else:
                self._pinned[asset_id] = content_id
            self._refresh_current(asset_id)

    def current_content(self, asset_id: str) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self.assets[asset_id].get("current_content")))

    def _content_held(self, asset_id: str, content_id: str) -> dict[str, Any]:
        for content in self.contents.get(asset_id, []):
            if content["id"] == content_id:
                return content
        raise KeyError(content_id)

    def _new_content_held(self, asset_id: str, files: list[dict[str, Any]], status: str,
                          content_id: str | None = None) -> dict[str, Any]:
        new_id = content_id or str(uuid.uuid4())
        stamp = self._next_stamp()
        content = {
            "id": new_id, "asset_id": asset_id, "allocation_id": ALLOCATION,
            "storage_path": f"{ALLOCATION}/{asset_id}/{new_id}/",
            "size_bytes": sum(f["size"] for f in files if isinstance(f.get("size"), int)),
            "files": files, "file_count": len(files), "status": status,
            "fixity_status": "baselined" if status == "available" else None,
            "source": "native", "version_action": "new_version",
            "created_at": stamp, "updated_at": stamp,
        }
        self.contents.setdefault(asset_id, []).append(content)
        return content

    def _refresh_current(self, asset_id: str) -> None:
        """Set the asset's ``current_content`` as measured, or as a test pinned it."""
        versions = self.contents.get(asset_id, [])
        pinned = self._pinned.get(asset_id)
        current = next((c for c in versions if c["id"] == pinned), None) if pinned else None
        if current is None:
            current = next((c for c in reversed(versions) if c["status"] == "available"),
                           None) or next((c for c in reversed(versions)
                                          if c["status"] == "uploading"), None)
        if asset_id in self.assets:
            self.assets[asset_id]["current_content"] = (
                None if current is None else json.loads(json.dumps(current)))

    def _content_routes(self, req: Received, asset_id: str, parts: list[str]) -> Canned:
        method = req.method
        if len(parts) == 5:
            try:
                content = self._content_held(asset_id, parts[4])
            except KeyError:
                return Canned(404, {"detail": "Not found."})
            if method == "GET":
                return Canned(200, json.loads(json.dumps(content)))
            if method == "DELETE":
                self.contents[asset_id].remove(content)
                self._refresh_current(asset_id)
                return Canned(204, b"", {"Content-Type": "text/plain"})
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        if method == "GET":
            listed = [c for c in reversed(self.contents.get(asset_id, []))
                      if c["status"] != "failed"]
            return Canned(200, json.loads(json.dumps(listed)))
        if method != "POST":
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        body = _json_body(req)
        if isinstance(body, Canned):
            return body
        files = body.get("files")
        if files is None:
            return Canned(400, {"files": ["This field is required."]})
        if not isinstance(files, list) or not files:
            return Canned(400, {"files": ["The list of files may not be empty."]})
        for entry in files:
            if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str) \
                    or not entry["filename"]:
                return Canned(400, {"files": ["Each file needs a filename."]})
            if any(part in ("", ".", "..") for part in entry["filename"].split("/")):
                return Canned(400, {"files": ["A filename may not hold empty or relative parts."]})
        declared = [{k: v for k, v in e.items() if k in ("filename", "size", "checksum")}
                    for e in files]
        versions = self.contents.get(asset_id, [])
        base_id = body.get("base_content_id")
        carried: list[dict[str, Any]] = []
        if base_id is not None:
            available = [c for c in versions if c["status"] == "available"]
            current = available[-1] if available else None
            pending = [c for c in versions if c["status"] == "uploading"]
            if current is None or current["id"] != base_id or pending:
                # Measured: second live report, section E ("uploading" version);
                # transcript E.1g (3).
                return Canned(409, {"detail": "Base must be the current native content "
                                              "with no pending version."})
            names = {e["filename"] for e in declared}
            carried = [{k: v for k, v in f.items() if k in ("filename", "size", "checksum")}
                       for f in current["files"] if f.get("filename") not in names]
            if not self.keeps_base_files:
                carried = []
        content =self._new_content_held(asset_id, carried + declared, "uploading")
        self._declared[content["id"]] = [e["filename"] for e in declared]
        self._refresh_current(asset_id)
        return Canned(201, json.loads(json.dumps(content)))

    def _content_by_id(self, content_id: Any) -> dict[str, Any] | None:
        for versions in self.contents.values():
            for content in versions:
                if content["id"] == content_id:
                    return content
        return None

    def _put_url(self, content: dict[str, Any], filename: str) -> str:
        from urllib.parse import quote

        base = self.storage.url if self.storage is not None else "http://127.0.0.1:9"
        query = "&".join([
            "X-Amz-Algorithm=AWS4-HMAC-SHA256",
            f"X-Amz-Credential={URL_ACCESS_KEY}%2F20261208%2Fus-east-1%2Fs3%2Faws4_request",
            "X-Amz-Date=20261208T173413Z", "X-Amz-Expires=3539",
            "X-Amz-SignedHeaders=host",
            f"X-Amz-Security-Token={quote(URL_SESSION_TOKEN, safe='')}",
            f"X-Amz-Signature={self.signature}",
        ])
        made = f"{base}/{BUCKET}/{content['storage_path']}{quote(filename)}?{query}"
        return self.put_url_rewrite(filename, made) if self.put_url_rewrite else made

    def _transfer_view(self, transfer: dict[str, Any]) -> dict[str, Any]:
        return {"id": transfer["id"], "asset_content_id": transfer["content_id"],
                "type": "upload", "status": transfer["status"], "origin": "user",
                "bytes_transferred": 0, "total_bytes": transfer["total_bytes"],
                "available_actions": ["cancel"] if transfer["status"] == "pending" else [],
                "created_at": transfer["created_at"], "updated_at": self._next_stamp()}

    def _transfer_routes(self, req: Received, parts: list[str]) -> Canned:
        method = req.method
        if len(parts) == 2:
            if method == "GET":
                return Canned(200, [self._transfer_view(t) for t in self.transfers.values()])
            if method != "POST":
                return Canned(405, {"detail": f'Method "{method}" not allowed.'})
            body = _json_body(req)
            return body if isinstance(body, Canned) else self._new_transfer(body)
        transfer = self.transfers.get(parts[2])
        if transfer is None:
            return Canned(404, {"detail": "Not found."})
        if len(parts) == 3:
            if method == "GET":
                return Canned(200, self._transfer_view(transfer))
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        if method != "POST":
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        action = parts[3]
        if action not in ("complete", "abort", "cancel"):
            return Canned(404, {"detail": "Not found."})
        body = _json_body(req) if req.body else {}
        if isinstance(body, Canned):
            return body
        if transfer["status"] != "pending":
            return Canned(409, {"detail": f"Transfer already {transfer['status']}."})
        content = self._content_by_id(transfer["content_id"])
        asset_id = transfer["asset_id"]
        if action in ("abort", "cancel"):
            transfer["status"] = "failed" if action == "abort" else "canceled"
            if content is not None and content["status"] == "uploading":
                content["status"] = "failed"
            self._refresh_current(asset_id)
            if action == "abort":
                return Canned(204, b"", {"Content-Type": "text/plain"})
            return Canned(200, self._transfer_view(transfer))
        good = content is not None and not self.refuse_completion \
            and self._all_received(transfer, content)
        if good:
            transfer["status"] = "completed"
            content["status"] = "available"
            content["fixity_status"] = "baselined"
            verified = datetime.now(timezone.utc).isoformat()
            for entry in content["files"]:
                # ``blake3:`` as the daemon declares it is verified too (second live
                # report, transcript D.11e); the stand-in's value cannot be recomputed
                # here, so it is marked as the repository agent marked the real one.
                # A file carried from the base version is verified again with the
                # declared ones (first live report, items 9.9f to 9.9j).
                if str(entry.get("checksum", "")).startswith(("sha256:", "blake3:")):
                    entry["checksum_verified_at"] = verified
                    entry["checksum_verification"] = "repository_agent"
            if asset_id in self.assets:
                self.assets[asset_id]["updated_at"] = self._next_stamp()
        else:
            transfer["status"] = "failed"
            if content is not None:
                content["status"] = "failed"
        if content is not None:
            content["updated_at"] = self._next_stamp()
        self._refresh_current(asset_id)
        return Canned(200, self._transfer_view(transfer))

    def _all_received(self, transfer: dict[str, Any], content: dict[str, Any]) -> bool:
        """Whether the storage holds each file the version's declaration named, as it lists it."""
        by_name = {f.get("filename"): f for f in content["files"]}
        for name in self._declared.get(content["id"], []):
            if name in transfer["present"]:
                continue
            entry = by_name.get(name) or {}
            held = (self.storage.object_at(f"/{BUCKET}/{content['storage_path']}{name}")
                    if self.storage is not None else None)
            if held is None or held[0] != entry.get("size"):
                return False
            checksum = str(entry.get("checksum") or "")
            if checksum.startswith("sha256:") and checksum[7:].lower() != held[1]:
                return False
        return True

    def _new_transfer(self, body: dict[str, Any]) -> Canned:
        missing = {name: ["This field is required."] for name in ("content_id", "type")
                   if name not in body}
        if missing:
            return Canned(400, missing)
        content = self._content_by_id(body["content_id"])
        if content is None:
            return Canned(404, {"content_id": "Not found."})
        if content["status"] != "uploading":
            return Canned(409, {"detail": "This content is no longer being uploaded; "
                                          "declare a new version."})
        by_name = {f.get("filename"): f for f in content["files"]}
        names = body.get("files", self._declared.get(content["id"], []))
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return Canned(400, {"files": ["Each file is named by a string."]})
        hashes = body.get("file_hashes") or []
        sha_of: dict[str, str] = {}
        for n, entry in enumerate(hashes if isinstance(hashes, list) else []):
            if not isinstance(entry, dict) or "path" not in entry:
                return Canned(400, {"file_hashes": {str(n): {"path": ["This field is required."]}}})
            if not isinstance(entry.get("sha256"), str) or not _SHA256_HEX.fullmatch(entry["sha256"]):
                return Canned(400, {"file_hashes": {str(n): {"sha256": ["Not 64 hex digits."]}}})
            if entry["path"] not in by_name:
                return Canned(400, {"file_hashes": f"No such file in the version: {entry['path']!r}."})
            if entry.get("size") != by_name[entry["path"]].get("size"):
                return Canned(400, {"file_hashes": f"The size of {entry['path']!r} is not "
                                                   "the version's."})
            sha_of[entry["path"]] = entry["sha256"].lower()
        presigned = "s3-presigned" in (body.get("supported_protocols") or [])
        transfer_id = str(uuid.uuid4())
        present: set[str] = set()
        answered = []
        for name in names:
            if name not in by_name:
                return Canned(400, {"files": [f"No such file in the version: {name!r}."]})
            if sha_of.get(name) in self.already_present_sha256:
                present.add(name)
                answered.append({"filename": name, "already_present": True})
            elif presigned:
                answered.append({"filename": name, "put_url": self._put_url(content, name)})
            else:
                answered.append({"filename": name})
        stamp = self._next_stamp()
        self.transfers[transfer_id] = {
            "id": transfer_id, "content_id": content["id"], "asset_id": content["asset_id"],
            "status": "pending", "files": list(names), "present": present,
            "total_bytes": content["size_bytes"], "created_at": stamp,
            "answered": json.loads(json.dumps(answered)),
        }
        return Canned(201, {
            "transfer_id": transfer_id,
            "credentials": {"type": "s3", **self.credentials, "region": "us-east-1",
                            "bucket": BUCKET, "managed_by": "platform"},
            "endpoint": self.storage.url if self.storage is not None else "",
            "prefix": content["storage_path"], "files": answered,
            "expires_at": "2026-12-09T17:34:13Z", "restore_generation": 0,
            "issued_at": datetime.now(timezone.utc).isoformat(),
        })

    def _next_stamp(self) -> str:
        """A new ``updated_at``, later than every earlier one, to the microsecond."""
        now = self.now()
        self._stamp = max(now, self._stamp + timedelta(microseconds=1))
        return self._stamp.isoformat(timespec="microseconds")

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
        req.status = canned.status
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
        if (parts[:2] in (["api", "assets"], ["api", "transfers"])
                or (len(parts) == 4 and parts[:2] == ["api", "collections"]
                    and parts[3] == "folder-tree")
                or (parts == ["api", "collections"] and req.method == "POST")):
            with self._lock:
                return self._assets_and_places(req, parts)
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

    # --- assets and the places they lie in (called holding ``_lock``) --------

    def _assets_and_places(self, req: Received, parts: list[str]) -> Canned:
        method = req.method
        if parts[:2] == ["api", "transfers"]:
            return self._transfer_routes(req, parts)
        if parts[:2] == ["api", "collections"]:
            if method != "POST":
                return Canned(405, {"detail": f'Method "{method}" not allowed.'})
            body = _json_body(req)
            if isinstance(body, Canned):
                return body
            if len(parts) == 2:
                return self._new_collection(body)
            return self._folder_tree(parts[2], body)
        if len(parts) == 2:
            if method == "GET":
                return self._asset_listing(req)
            if method == "POST":
                body = _json_body(req)
                return body if isinstance(body, Canned) else self._create_asset(body)
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        asset_id = parts[2]
        if asset_id not in self.assets or asset_id in self.trashed:
            return Canned(404, {"detail": "Not found."})
        if len(parts) == 3:
            if method == "GET":
                return Canned(200, json.loads(json.dumps(self.assets[asset_id])))
            if method == "PATCH":
                body = _json_body(req)
                return body if isinstance(body, Canned) else self._patch_asset(asset_id, body)
            if method == "DELETE":
                # Measured (first live report, item 7; transcript 7.1, 7.2): 204 with
                # no body, and the asset is in Trash, kept as it was.
                self.trashed.add(asset_id)
                return Canned(204, b"", {"Content-Type": "text/plain"})
            return Canned(405, {"detail": f'Method "{method}" not allowed.'})
        if parts[3] == "relationships" and len(parts) == 4 and method == "GET":
            listed, cut = self._relationship_listing(asset_id)
            return Canned(200, listed, {"X-Truncated": "true"} if cut else {})
        if parts[3] == "relationships" and len(parts) == 4 and method == "POST":
            body = _json_body(req)
            return body if isinstance(body, Canned) else self._relate(asset_id, body)
        if parts[3] == "content":
            return self._content_routes(req, asset_id, parts)
        if parts[3] == "merge-metadata" and len(parts) == 4:
            if method != "POST":
                return Canned(405, {"detail": f'Method "{method}" not allowed.'})
            body = _json_body(req)
            return body if isinstance(body, Canned) else self._merge_metadata(asset_id, body)
        return Canned(404, {"detail": "Not found."})

    def _asset_listing(self, req: Received) -> Canned:
        held = [(i, a) for i, a in self.assets.items() if i not in self.trashed]
        owner_id = (req.query.get("owner_id") or [None])[0]
        if owner_id is not None:
            held = [(i, a) for i, a in held if a.get("owner_id") == owner_id]
        collection_id = (req.query.get("collection_id") or [None])[0]
        if collection_id is not None:
            if not UUID_TEXT.fullmatch(collection_id):
                return Canned(400, {"collection_id": "Must be a valid UUID."})
            held = [(i, a) for i, a in held if self.placement.get(i) == collection_id]
        titles = req.query.get("title")
        if titles:
            held = [(i, a) for i, a in held if a.get("title") in titles]
        items = [json.loads(json.dumps(a)) for _, a in held]
        start = 0
        cursor = (req.query.get("cursor") or [None])[0]
        if cursor is not None:
            offset = _offset(cursor)
            if offset is None:
                return Canned(400, {"detail": "Invalid cursor."})
            start = offset
        limit = ASSET_PAGE_LIMIT
        limit_text = (req.query.get("limit") or [None])[0]
        if limit_text is not None:
            try:
                limit = max(1, min(int(limit_text), ASSET_PAGE_LIMIT))
            except ValueError:
                return Canned(400, {"limit": "A valid integer is required."})
        page = items[start:start + limit]
        more = start + limit < len(items)
        return asset_page(page, more=more, cursor=_cursor(start + limit) if more else None)

    def _checked_fields(self, body: dict[str, Any]) -> Canned | dict[str, Any]:
        """The asset fields of a body as the instance keeps them, or its refusal."""
        kept: dict[str, Any] = {}
        try:
            for name in ("title", "alias", "description"):
                if name in body:
                    value = body[name]
                    if isinstance(value, str) and _has_bad_character(value):
                        raise _ServerError(name)
                    kept[name] = value
            if "record_type" in body:
                if body["record_type"] not in self.record_types:
                    return Canned(400, {"record_type": [
                        f'"{body["record_type"]}" is not a valid choice.']})
                kept["record_type"] = body["record_type"]
            if "tags" in body:
                if not isinstance(body["tags"], list):
                    return Canned(400, {"tags": ['Expected a list of items but got type "str".']})
                kept["tags"] = normalised_tags(body["tags"])
            if "metadata" in body:
                if not isinstance(body["metadata"], dict):
                    return Canned(400, {"metadata": ["metadata must be a JSON object."]})
                kept["metadata"] = stored_as_measured(body["metadata"])
                if self.alter_metadata is not None:
                    kept["metadata"] = self.alter_metadata(kept["metadata"])
        except _ServerError:
            return Canned(500, b"DataError: invalid byte sequence or character in the text",
                          {"Content-Type": "text/plain; charset=utf-8"})
        except ValueError as exc:
            return Canned(400, {"metadata": [str(exc)]})
        return kept

    def _create_asset(self, body: dict[str, Any]) -> Canned:
        missing = {name: ["This field is required."]
                   for name in ("title", "owner_type", "owner_id") if name not in body}
        if missing:
            return Canned(400, missing)
        if body["title"] == "":
            return Canned(400, {"title": ["This field may not be blank."]})
        kept = self._checked_fields(body)
        if isinstance(kept, Canned):
            return kept
        owner_id = body["owner_id"]
        collection_id = body.get("collection_id")
        if collection_id is not None:
            held = self.collections.get(str(collection_id))
            if held is None or held.get("owner_project_id") != owner_id:
                return Canned(400, {"collection_id": "Collection not found."})
        same = [i for i, a in self.assets.items()
                if i not in self.trashed and a.get("title") == body["title"]
                and a.get("owner_id") == owner_id and self.placement.get(i) == collection_id]
        if same and self.same_title_upsert:
            # Measured: 200 with the asset held, writing nothing (the newest, after a restore).
            return Canned(200, json.loads(json.dumps(self.assets[same[-1]])))
        new_id = str(uuid.uuid4())
        asset = asset_item(new_id, body["title"], owner_id, kept.get("metadata", {}),
                           description=kept.get("description", ""),
                           alias=kept.get("alias", ""),
                           record_type=kept.get("record_type", "dataset"),
                           tags=kept.get("tags", []), updated_at=self._next_stamp())
        asset["created_at"] = asset["record_created_at"] = asset["updated_at"]
        self.assets[new_id] = asset
        self.placement[new_id] = collection_id
        self.edges[new_id] = []
        return Canned(201, json.loads(json.dumps(asset)))

    def _patch_asset(self, asset_id: str, body: dict[str, Any]) -> Canned:
        kept = self._checked_fields(body)
        if isinstance(kept, Canned):
            return kept
        asset = self.assets[asset_id]
        asset.update(kept)
        asset["updated_at"] = self._next_stamp()
        return Canned(200, json.loads(json.dumps(asset)))

    def _merge_metadata(self, asset_id: str, body: dict[str, Any]) -> Canned:
        asset = self.assets[asset_id]
        if not isinstance(body.get("metadata"), dict):
            return Canned(400, {"metadata": ["metadata must be a JSON object."]})
        mode = body.get("mode", "merge")
        if mode == "replace":
            stamp = body.get("expected_updated_at")
            if stamp is None:
                return Canned(400, {"expected_updated_at": [
                    "This field is required in replace mode."]})
            if self.metadata_lock and (_instant(stamp) is None
                                       or _instant(stamp) != _instant(asset["updated_at"])):
                return Canned(409, {"detail": STALE_STAMP})
        kept = self._checked_fields({"metadata": body["metadata"]})
        if isinstance(kept, Canned):
            return kept
        if mode == "replace" and not self.replace_merges:
            asset["metadata"] = kept["metadata"]
        elif mode == "replace":
            # A broken instance: replace mode merges, at every depth, so no key is dropped.
            asset["metadata"] = _deep_merge(asset["metadata"], kept["metadata"])
        else:
            # Documented default: a shallow merge of the top-level keys.
            asset["metadata"] = {**asset["metadata"], **kept["metadata"]}
        asset["updated_at"] = self._next_stamp()
        return Canned(200, json.loads(json.dumps(asset)))

    def _relate(self, source: str, body: dict[str, Any]) -> Canned:
        """``POST /api/assets/{source}/relationships/``, as the first live report's item 8 measured.

        201 with the outgoing edge; the target lists it as incoming. A type is
        kept verbatim and compared trimmed and case-sensitive; an identical
        edge is 409; an unknown or trashed target 404 ``to_asset_id not
        found.``; a self-link 400; a blank or missing type 400, one over 255
        characters 400.
        """
        target = body.get("to_asset_id")
        kind = body.get("type")
        if not isinstance(kind, str):
            return Canned(400, {"type": ["This field is required."]})
        if not kind.strip():
            return Canned(400, {"type": ["This field may not be blank."]})
        if len(kind) > 255:
            return Canned(400, {"type": ["Ensure this field has no more than 255 characters."]})
        if not isinstance(target, str) or target not in self.assets or target in self.trashed:
            return Canned(404, {"detail": "to_asset_id not found."})
        if target == source:
            return Canned(400, {"detail": "An asset cannot be related to itself."})
        if any(e["direction"] == "outgoing" and e["related_asset"]["id"] == target
               and e["type"].strip() == kind.strip() for e in self.edges.get(source, [])):
            return Canned(409, {"detail": DUPLICATE_EDGE})
        return Canned(201, json.loads(json.dumps(self._add_edge_held(source, target, kind))))

    def _add_edge_held(self, source: str, target: str, kind: str,
                       edge_id: str | None = None) -> dict[str, Any]:
        """Keep an edge ``source`` -> ``target``: outgoing at the source, incoming at the target."""
        edge_id = edge_id or str(uuid.uuid4())

        def _edge(direction: str, other: str) -> dict[str, Any]:
            held = self.assets[other]
            return {"id": edge_id, "type": kind, "direction": direction,
                    "related_asset": {"id": other, "title": held.get("title"),
                                      "alias": held.get("alias")},
                    "analysis_mode": None, "qualifier_note": ""}

        outgoing = _edge("outgoing", target)
        self.edges.setdefault(source, []).append(outgoing)
        self.edges.setdefault(target, []).append(_edge("incoming", source))
        return outgoing

    def add_edge(self, source: str, target: str, kind: str, *, edge_id: str | None = None) -> str:
        """An edge the instance holds, as if made earlier by its own service; its ID.

        As the measurement made its 510 edges in the Django shell (first live
        report, transcript item 8.7): no request, and no duplicate check.
        """
        with self._lock:
            assert source in self.assets and target in self.assets, (source, target)
            return self._add_edge_held(source, target, kind, edge_id)["id"]

    def relationship_listing(self, asset_id: str) -> tuple[list[dict[str, Any]], bool]:
        """What ``GET /api/assets/{asset_id}/relationships/`` lists now, and whether it is cut."""
        with self._lock:
            return self._relationship_listing(asset_id)

    def _relationship_listing(self, asset_id: str) -> tuple[list[dict[str, Any]], bool]:
        """Outgoing edges first, then incoming, each by edge ID; cut at 500 (measured, item 8)."""
        live = [e for e in self.edges.get(asset_id, [])
                if e["related_asset"]["id"] not in self.trashed]
        ordered = sorted(live, key=lambda e: (e["direction"] != "outgoing", e["id"]))
        listed = ordered[:RELATIONSHIP_LISTING_LIMIT]
        return json.loads(json.dumps(listed)), len(ordered) > len(listed)

    def _folder_tree(self, parent_id: str, body: dict[str, Any]) -> Canned:
        parent = self.collections.get(parent_id)
        if parent is None:
            return Canned(404, {"detail": "Not found."})
        paths = body.get("paths")
        if not isinstance(paths, list) or not paths:
            return Canned(400, {"paths": ["This list may not be empty."]})
        items, created_count, reused_count = [], 0, 0
        for path in paths:
            if not isinstance(path, str) or not path:
                return Canned(400, {"paths": ["Not a valid string."]})
            segments = path.split("/")
            if any(s in (".", "..") for s in segments):
                return Canned(400, {"paths": [
                    'Folder paths may not contain "." or ".." segments.']})
            if any(len(s) > 255 for s in segments):
                return Canned(400, {"paths": ["Each folder name may contain at most 255 characters."]})
            current = parent_id
            for depth in range(1, len(segments) + 1):
                title = segments[depth - 1]
                found = [c for c in self.collections.values()
                         if c.get("parent_id") == current and c.get("title") == title]
                if found and self.folder_tree_reuses:
                    child, created = found[0]["id"], False
                else:
                    child, created = str(uuid.uuid4()), True
                    self._add_collection_held(child, title, parent["owner_project_id"], current)
                prefix = "/".join(segments[:depth])
                if not any(i["path"] == prefix for i in items):
                    items.append({"path": prefix, "collection_id": child, "created": created})
                    created_count += created
                    reused_count += not created
                current = child
        return Canned(200, {"items": items, "created_count": created_count,
                            "reused_count": reused_count})

    def _add_collection_held(self, collection_id: str, title: str, project_id: str,
                             parent_id: str | None) -> None:
        parent = self.collections.get(parent_id) if parent_id else None
        self.collections[collection_id] = {
            "id": collection_id, "title": title, "description": "", "alias": "", "tags": [],
            "parent_id": parent_id,
            "parent_ids": ([*parent.get("parent_ids", []), parent_id] if parent else []),
            "owner_user_id": None, "owner_project_id": project_id,
            "owner_organization_id": None,
            "owner_project_name": self.projects.get(project_id, {}).get("name"),
            "is_root": False, "created_at": self._next_stamp(), "updated_at": self._next_stamp(),
        }

    def _new_collection(self, body: dict[str, Any]) -> Canned:
        # Measured: a plain create is not a find-or-create; eight at once made eight.
        if not body.get("title"):
            return Canned(400, {"title": ["This field is required."]})
        project_id = body.get("owner_id")
        new_id = str(uuid.uuid4())
        self._add_collection_held(new_id, body["title"], project_id, body.get("parent_id"))
        return Canned(201, dict(self.collections[new_id]))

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

    def date_time_string(self, timestamp: float | None = None) -> str:
        """The ``Date`` of an answer, by the instance's own clock (``DataeraiServer.clock``)."""
        if timestamp is None and self.owner.clock is not None:
            timestamp = self.owner.clock
        return super().date_time_string(timestamp)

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

    def _refuse_oversize(self) -> bool:
        """Answer a body above ``BODY_LIMIT`` as measured, unread; True when it was."""
        announced = self.headers.get("Content-Length") or ""
        if not (announced.strip().isdigit() and int(announced) > BODY_LIMIT):
            return False
        split = urlsplit(self.path)
        with self.owner._lock:
            self.owner.received.append(Received(
                method=self.command, target=self.path, path=split.path,
                query=parse_qs(split.query, keep_blank_values=True),
                headers=list(self.headers.items()), body=b"", at=time.monotonic(),
                wall=time.time(), oversize=True))
        self.close_connection = True
        try:
            self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(TOO_LARGE_PAGE)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(TOO_LARGE_PAGE)
            self.wfile.flush()
        except OSError:
            pass
        return True

    def _handle(self) -> None:
        if self._refuse_oversize():
            return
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


class StorageServer:
    """The object store a transfer's address points at, on a free loopback port.

    It takes a ``PUT`` to any path, with no token, and reads the body as it
    comes, 64 KiB at a time, keeping its length and SHA-256 and not its bytes;
    it answers 200 with an ``ETag``, as the measured store did (first live
    report, 9.3). Every request is kept, its body empty and its
    ``body_length`` and ``body_sha256`` set. ``respond(fn)`` lets ``fn`` answer
    a request, after its body is read, instead; what it answers is not
    stored. Any other method is answered 405.
    """

    def __init__(self) -> None:
        self.received: list[Received] = []
        #: path -> (length, sha256) of what a ``PUT`` answered 2xx stored there.
        self.objects: dict[str, tuple[int, str]] = {}
        self._responder: Responder | None = None
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def port(self) -> int:
        assert self._httpd is not None
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def respond(self, responder: Responder | None) -> None:
        self._responder = responder

    def requests(self) -> list[Received]:
        with self._lock:
            return list(self.received)

    def object_at(self, path: str) -> tuple[int, str] | None:
        with self._lock:
            return self.objects.get(path)

    def start(self) -> "StorageServer":
        storage = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _stream_body(self) -> tuple[int, str]:
                digest, length = hashlib.sha256(), 0
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    while True:
                        size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                        if size == 0:
                            self.rfile.readline()
                            break
                        while size:
                            piece = self.rfile.read(min(size, 65536))
                            if not piece:
                                break
                            digest.update(piece)
                            length += len(piece)
                            size -= len(piece)
                        self.rfile.readline()
                else:
                    left = int(self.headers.get("Content-Length") or 0)
                    while left:
                        piece = self.rfile.read(min(left, 65536))
                        if not piece:
                            break
                        digest.update(piece)
                        length += len(piece)
                        left -= len(piece)
                return length, digest.hexdigest()

            def _handle(self) -> None:
                split = urlsplit(self.path)
                arrived, wall = time.monotonic(), time.time()
                length, sha = self._stream_body()
                req = Received(method=self.command, target=self.path, path=split.path,
                               query=parse_qs(split.query, keep_blank_values=True),
                               headers=list(self.headers.items()), body=b"", at=arrived,
                               wall=wall, body_length=length, body_sha256=sha)
                with storage._lock:
                    storage.received.append(req)
                canned = storage._responder(req) if storage._responder is not None else None
                if canned is None:
                    if self.command != "PUT":
                        canned = Canned(405, b"", {"Content-Type": "application/xml"})
                    else:
                        with storage._lock:
                            storage.objects[split.path] = (length, sha)
                        canned = Canned(200, b"", {"ETag": f'"{sha[:32]}"',
                                                   "Content-Type": "application/xml"})
                req.status = canned.status
                payload = canned.body if isinstance(canned.body, bytes) else (
                    b"" if canned.body is None else json.dumps(canned.body).encode())
                self.send_response(canned.status)
                for name, value in canned.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _handle

        class Httpd(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                pass

        self._httpd = Httpd(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def kadi_records(server: DataeraiServer, record_id: int = 7) -> None:
    """Make ``server`` answer Kadi's record paths, so ``KadiCatalog.upsert`` goes through.

    Every request under ``/api/v1/`` is answered 200 with one record whose
    ``_actions`` and ``_links`` point back at the server, which is how
    kadi-apy finds where to edit a record. This stands for no behaviour of
    Kadi's beyond letting an upsert send all its requests, so that the requests
    two deposits send can be compared; it judges nothing.
    """
    base = f"{server.url}/api/v1/records/{record_id}"

    def _answer(req: Received) -> Canned | None:
        if not req.path.startswith("/api/v1/"):
            return None
        identifier = req.path.rsplit("/", 1)[-1] if "/identifier/" in req.path else "record"
        return Canned(200, {
            "id": record_id, "identifier": identifier, "title": "", "type": None,
            "extras": [], "tags": [],
            "_links": {"self": base},
            "_actions": {"edit": base, "delete": base, "link_record": f"{base}/records",
                         "new_upload": f"{base}/uploads"},
        })

    server.respond(_answer)


def size_problems(req: Received) -> list[str]:
    """What is wrong with one request by AC-0001-62: a body above ``BODY_LIMIT``."""
    if req.body_size > BODY_LIMIT:
        return [f"the body is {req.body_size} bytes, above {BODY_LIMIT}"]
    return []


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
