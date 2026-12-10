"""The Dataerai backend.

Dataerai is the second catalogue behind the seam in ``base.py``. It assigns
every asset's ID itself, and nimbus sends none (the developer's decision D2
of 2026-12-08): a record is found by its identifier, which is the asset's
title, and Dataerai's ID is never a record's name in nimbus. nimbus speaks to
it over its documented REST API, through ``dataerai_http``; Dataerai's SDK is
imported only to find a stored sign-in (``dataerai_signin``) and to upload a
large file through Dataerai's daemon (``dataerai_daemon``), where its extra is
installed.

**Where records go is configured, never guessed.** Every asset nimbus writes is
owned by one project and placed under one **parent** collection, each named by
UUID in the environment (``NIMBUS_CATALOG_DATAERAI_PROJECT`` and
``_COLLECTION``). Each sample's runs go in a child collection of the parent,
titled with the sample's ID and made at that sample's first deposit (D5). A
UUID survives a rename and cannot be confused between two collections of one
title. ``DataeraiInstance`` reads what a token can see, so ``nimbus
check-catalog`` can say by name where deposits will land and ``--places`` can
list the IDs to choose from, telling a parent from a sample's collection.

**A record is found by its identifier, across the project.** One lookup,
``GET /api/assets/`` by owner and title, serves every operation; it is
believed only when it is what was asked for, and several assets of one
identifier are refused, never chosen between (D7). How a record is carried
by an asset, and read back, is ``dataerai_record``'s.

**The metadata is written under Dataerai's lock, and nothing else is**
(the developer's decision D14). A record written again replaces the asset's
metadata whole by ``merge-metadata`` in its replace mode, sent with the
``updated_at`` that was read, so a person's edit made meanwhile is answered
409 and read again rather than overwritten unseen; the asset's description,
type and tags then go by one ``PATCH``, which Dataerai does not lock
(measured), and are last-write-wins. A reference to a payload held
elsewhere is written into the metadata the same way.

**One identifier stays one asset.** Dataerai's own same-title upsert holds
inside one collection; nimbus adds the lookup before every create and the
lookup again after every create answered 201, so two creates of one
identifier in two collections are each refused and named, never chosen
between, and nothing is deleted. An asset in Trash is not looked for, and
its identifier is deposited afresh (D7). An asset a person made with an
identifier for its title is found and may be linked, and is never written
to (Q21).

**A record's links go with it.** A link is an outgoing relationship of the
source's asset whose type is the relation, verbatim (D11); one edge is one
edge, however often it is asked for. An upsert makes the links the record
carries, and a target that is not yet one record of the project warns and
does not cost the deposit. ``relations`` believes a target only when the
lookup of its title gives that asset, and says when Dataerai cut the listing
where outgoing edges may lie past the cut (D9).

**A payload is uploaded by a presigned ``PUT``, and believed only once the
asset's content shows it.** The file is hashed before anything is sent,
declared with its size and SHA-256 on the current version (so its other
files are kept), sent by one ``PUT`` to the address a transfer gives, with
none of nimbus's credentials, completed, and then read back: the current
version must be the one declared, ``available``, listing the file with the
size and checksum declared. Only then is it recorded in ``nimbus_payloads``,
under the metadata lock. A file the content lists unchanged is not sent
again, and a transfer of nimbus's own that fails is aborted at once, so no
version it made is left unfinished (``_upload``). The declaration and the
request for a transfer each make something new every time they arrive, so
neither is sent twice: where one may have arrived and its answer did not,
the version it made is removed before the two are tried again
(``_begin_upload``). A version another process
left ``uploading``, which blocks every upload that keeps the record's other
files, is removed only where nimbus can show it is dead: declared as nimbus
declares, and older than an upload's address lives, by the instance's own
clock (Q20). Any other is left alone, and the attach fails naming it
(``_clear_dead_versions``). A file at or above
``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES`` goes through Dataerai's daemon
where it is signed in to this host as the token's user, with the record's
other files sent again with it, since a daemon upload keeps only what it is
given; where it cannot be used, by ``PUT``, with a warning
(``_through_daemon``).

**Built so far: choosing, configuring and reaching the instance; creating a
record where it belongs, of the type the rule gives it; writing it again,
with its links; uploading and referencing a payload, and clearing an upload
left provably dead; uploading a large file through Dataerai's daemon;
reading it back; and linking records and reading their links.** It passes the
contract suite (``tests/test_catalog_contract.py``). ``dataerai_check.py``
tries these same requests against a real instance for ``nimbus check-catalog
--write``, so what a person checks before trusting the backend is the
backend's own code.
``deposit_run`` deposits a finished run through it (``runs/storage.py``),
passing the run's experiment and, where a site set one, referencing a payload
at or above the size threshold; it never falls back to Kadi.
"""

from __future__ import annotations

import email.utils
import hashlib
import os
import re
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ...metadata.conventions import is_catalog_identifier
from ..config import (
    DATAERAI_COLLECTION_ENV_VAR,
    DATAERAI_DAEMON_MIN_BYTES_ENV_VAR,
    DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
    DATAERAI_PROJECT_ENV_VAR,
    PAT_ENV_VAR,
    CatalogConfig,
    CatalogConfigError,
    shown,
)
from ..record import CatalogRecord
from . import dataerai_daemon
from .dataerai_http import (
    MAX_ATTEMPTS,
    Answer,
    DataeraiError,
    DataeraiHttp,
    StorageAddress,
    StorageAddressRefused,
    StorageFailed,
    Unanswered,
    encode_body,
    refuse_large_body,
    refused_for_the_account,
)
from .dataerai_record import (
    CARRIED_KEYS,
    DEPOSIT_KEY,
    ELECTRON_MICROSCOPY_TYPES,
    EXTERNAL_KEY,
    FALLBACK_TYPE,
    IDENTIFIER_KEY,
    PAYLOADS_KEY,
    UnreadableAsset,
    asset_type,
    carried_deposit,
    checked,
    differing_paths,
    document,
    external_entries,
    nimbus_wrote,
    normalised_tag,
    payload_entries,
    record_of,
    replaced,
    tags_after,
    unchanged_checksums,
    unstorable,
    with_payload,
    with_reference,
    written_tags,
)
from .dataerai_signin import sign_in_command

#: Items asked for per page of a listing. Dataerai allows 1 to 500.
PAGE_LIMIT = 100

#: Assets asked for by the lookup. One is the answer; more than one is
#: refused, and a page is enough to name them. Dataerai gives at most 100 to
#: a page of assets (measured).
LOOKUP_LIMIT = 100

#: Pages read of one listing before nimbus stops and says so. A listing that
#: never ends is a broken or hostile instance, not a long list of projects.
MAX_PAGES = 100

#: Items kept of one listing, over all its pages: ``MAX_PAGES`` full pages.
MAX_ITEMS = 10000

#: The most of a name or title kept of an item: Dataerai documents 255
#: characters. A longer name is kept to this, as it is shown, and not
#: refused: a person still needs the item's ID. With the ID, this is what
#: bounds a listing in memory, at some megabytes for ``MAX_ITEMS``, however
#: large the instance makes each page (each is held to ``MAX_ANSWER_BYTES``
#: and let go once its items are kept).
MAX_NAME_CHARS = 255

#: The longest cursor followed. Dataerai's are some tens of characters; a
#: cursor goes into the next request's address.
MAX_CURSOR_CHARS = 2048

#: The longest ``access_scope`` kept. Dataerai documents a few short words.
MAX_LABEL_CHARS = 64

#: The most ``merge-metadata`` writes sent in one operation. Each after the
#: first follows a 409, which says the asset changed since it was read: a
#: person editing it, or another control PC writing it. Past this the asset
#: is changing faster than it can be read and written, and the operation
#: fails, saying so, rather than go on taking the instance's time.
MAX_METADATA_WRITES = 3

#: The longest ``updated_at`` sent back. Dataerai's is an ISO 8601 instant
#: to the microsecond with its offset, 32 characters (measured).
MAX_STAMP_CHARS = 64

#: The longest relation a link carries. Measured: a relationship's ``type``
#: of 255 characters is taken and one of 256 refused (first live report of
#: 2026-12-08, item 8).
MAX_RELATION_CHARS = 255

#: Where the instance cuts a listing of relationships. Measured: of 517
#: edges it listed exactly 500, with ``X-Truncated: true``, outgoing edges
#: first, and no paging (first live report of 2026-12-08, item 8).
EDGES_CUT_AT = 500

#: What a file is read in, to hash it.
_HASH_CHUNK_BYTES = 1024 * 1024

#: An ID as Dataerai documents every one: a UUID, 36 characters.
#: A SHA-256 as nimbus records one: 64 hex digits in lower case.
_SHA256_RE = re.compile(r"[0-9a-f]{64}")

#: A checksum the content lists for a file the daemon sent: its algorithm and
#: its digest in hex (measured as ``blake3:<hex>``, second live report of
#: 2026-12-08, D.11g).
_LISTED_CHECKSUM_RE = re.compile(r"[a-z0-9]{1,16}:[0-9a-fA-F]{16,128}")

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


@dataclass(frozen=True)
class Place:
    """A project, a collection or the signed-in user: its ID and the name a person knows it by.

    ``id`` is a UUID in lower case. ``name`` has been made safe to show while
    the operation that read it still held the token (``DataeraiHttp.shown``),
    since the token is not kept past it. ``owner_project`` is the project
    that owns a collection, and ``parent`` the collection it lies in, ``None``
    at the top level; both lower case. ``access`` is how the token sees a
    project (``direct``, ``organization``, ``public``), when the instance says.
    """

    id: str
    name: str
    owner_project: str | None = None
    access: str | None = None
    parent: str | None = None


def _not_documented(host: str, what: str, why: str) -> DataeraiError:
    return DataeraiError(
        f"the answer of {host} to {what} is not what the API documents: {why}."
    )


class ListingCut(DataeraiError):
    """A listing stopped before its end; ``places`` are what whole pages gave before it did.

    The message says why it stopped. What it holds is **not all the token
    can see**, and is shown, where it is shown, as cut: a person looking
    for a project's ID may find it there, and is told the list is not whole.
    Only pages that were whole and of the documented shape gave items to
    it; nothing of the page that was refused is in it.
    """

    def __init__(self, message: str, places: list[Place], *, status: int | None = None,
                 detail: str | None = None):
        super().__init__(message, status=status, detail=detail)
        self.places = places


class NotOneRecord(DataeraiError):
    """The lookup of an identifier found an asset it cannot take as that record, and says why.

    Raised where the asset titled with the identifier names another record
    in its ``nimbus_identifier``, and, as ``SeveralAssets``, where several
    assets hold the title. Each is a person's to put right in Dataerai, and
    nimbus chooses nothing in their place. It is a class of its own so that
    ``relations`` can tell an edge whose target is not one record (which it
    leaves out, and warns of) from an instance that answered wrongly (which
    fails the call).
    """

    def __init__(self, message: str, *, identifier: str, ids: list[str]):
        super().__init__(message)
        self.identifier = identifier
        self.ids = ids


class SeveralAssets(NotOneRecord):
    """Several assets of the project are titled with one identifier (D7). ``ids`` are theirs, sorted.

    ``more`` is true where the lookup said further pages follow, so that
    ``ids`` is not all of them.
    """

    def __init__(self, message: str, *, identifier: str, ids: list[str], more: bool):
        super().__init__(message, identifier=identifier, ids=ids)
        self.more = more


@dataclass(frozen=True)
class Edge:
    """One relationship of an asset, as the instance lists it, held to its documented shape.

    ``kind`` is the relationship's ``type`` as it is listed, which is the
    relation's text verbatim (D11). ``other`` is the UUID, lower case, of the
    asset at its other end, and ``title`` that asset's title where it is
    text, cut to ``MAX_NAME_CHARS``; a title is only a name, and is believed
    as a record's identifier only once the lookup proves it.
    """

    edge_id: str
    kind: str
    outgoing: bool
    other: str
    title: str | None


class DataeraiInstance:
    """What a token can see of one Dataerai instance. Reads only.

    Each method sends ``GET`` requests and nothing else, checks the answer's
    shape before believing it, and raises ``DataeraiError`` naming what was
    wrong. A 404 is returned as ``None`` where the method says so: the one
    status that means absent. **Each method is one operation**: the token is
    asked for once in it and forgotten at its end, and what it returns to be
    shown has been searched for that token first.
    """

    def __init__(self, config: CatalogConfig, http: DataeraiHttp | None = None):
        self._config = config
        self._http = http if http is not None else DataeraiHttp(config)

    @property
    def host(self) -> str:
        """The instance, as it may be shown."""
        return self._http.host

    def me(self) -> Place:
        """The user the token signs in as, named by their name, email or ID. Raises if refused."""
        what = "GET /api/me/"
        with self._http.operation():
            answer = self._http.get("/api/me/")
            if answer.status == 404:
                raise _not_documented(self.host, what, "404, where the signed-in user was expected")
            body = answer.body
            if not isinstance(body, dict) or not isinstance(body.get("id"), str):
                raise _not_documented(self.host, what, "not a user with an ID")
            # Text only: str() of a list or an object would quote the strings
            # in it, changing them before they are searched for the token.
            who = next((body[key] for key in ("name", "email", "id")
                        if isinstance(body.get(key), str) and body[key]), "")
            return Place(id=self._http.shown(body["id"], 40).lower(),
                         name=self._http.shown(who, 120))

    def account(self) -> Place:
        """The account the token signs in as: its ID, and its display name and nothing else of it.

        For personal sign-in, where the account is compared with the one a
        person is bound to and both are named in a refusal: by ID and
        display name only, never an email (D17). The name is empty where
        the instance gives none.
        """
        what = "GET /api/me/"
        with self._http.operation():
            answer = self._http.get("/api/me/")
            if answer.status == 404:
                raise _not_documented(self.host, what, "404, where the signed-in user was expected")
            body = answer.body
            if not isinstance(body, dict) or not isinstance(body.get("id"), str):
                raise _not_documented(self.host, what, "not a user with an ID")
            name = body.get("name")
            return Place(id=self._http.shown(body["id"], 40).lower(),
                         name=self._http.shown(name if isinstance(name, str) else "", 120))

    def project(self, project_id: str) -> Place | None:
        """The project of this ID, or ``None`` when it is absent or unseen."""
        with self._http.operation():
            return self._item("projects", project_id, "name")

    def collection(self, collection_id: str) -> Place | None:
        """The collection of this ID, or ``None`` when it is absent or unseen."""
        with self._http.operation():
            return self._item("collections", collection_id, "title")

    def projects(self) -> list[Place]:
        """Every project the token can see, over every page.

        Raises ``ListingCut``, holding what whole pages gave, when the
        listing stops before its end.
        """
        what = "GET /api/projects/"
        with self._http.operation():
            return self._listing("/api/projects/", {"access_scope": "home"},
                                 lambda item: self._place(item, "name", what))

    def collections_of(self, project_id: str) -> list[Place]:
        """Every collection the project owns, over every page.

        Each item must name this project as its owner. The listing is asked
        for by owner, and an instance that answers with another project's
        collection, or a user's own, has not done what was asked; listing it
        as this project's would offer a person a place nobody configured.
        Raises ``ListingCut`` as ``projects`` does.
        """
        what = "GET /api/collections/"
        query = {"owner_type": "project", "owner_id": project_id.lower()}

        def owned(item: Any) -> Place:
            place = self._place(item, "title", what)
            if (place.owner_project or "") != project_id.lower():
                raise _not_documented(
                    self.host, what, "a collection another project, or none, owns, "
                    "in a listing asked for by the project that owns it")
            return place

        with self._http.operation():
            return self._listing("/api/collections/", query, owned)

    # --- reading answers ----------------------------------------------------

    def _item(self, kind: str, item_id: str, name_key: str) -> Place | None:
        path = f"/api/{kind}/{item_id}/"
        answer = self._http.get(path)
        if answer.status == 404:
            return None
        place = self._place(answer.body, name_key, f"GET {path}")
        if place.id != item_id.lower():
            raise _not_documented(self.host, f"GET {path}", "it describes another ID")
        return place

    def _place(self, item: Any, name_key: str, what: str) -> Place:
        """One item, **held to what is documented before any of it is kept.**

        The ID and the owner are UUIDs, as Dataerai documents every ID: an
        item whose ID is anything else is refused, and what is kept of it is
        36 characters; an ID is never put into a path otherwise. Of the name
        ``MAX_NAME_CHARS`` are kept, through ``shown``, which looks for the
        token in the whole name before it cuts it; the access is at most
        ``MAX_LABEL_CHARS``, and longer is refused. So a listing of
        ``MAX_ITEMS`` keeps a few megabytes at most, however large its pages
        were. ``parent_id``, where the item has one, is a UUID or null, as
        measured (second live report of 2026-12-08, B.1).

        **What is kept is made safe to show here**, inside the operation and
        while the token it was read with is known, since the token is not
        kept past it; the IDs are kept in lower case.
        """
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise _not_documented(self.host, what, "an item without an ID")
        if not _UUID_RE.fullmatch(item["id"]):
            raise _not_documented(self.host, what, "an item whose ID is not a UUID")
        name = item.get(name_key)
        if not isinstance(name, str):
            raise _not_documented(self.host, what, f"an item without a {name_key}")
        owner = item.get("owner_project_id")
        if owner is not None and not (isinstance(owner, str) and _UUID_RE.fullmatch(owner)):
            raise _not_documented(self.host, what, "an item whose owner is not a UUID")
        access = item.get("access_scope")
        if isinstance(access, str) and len(access) > MAX_LABEL_CHARS:
            raise _not_documented(
                self.host, what, f"an item whose access_scope is longer than the "
                f"{MAX_LABEL_CHARS} characters nimbus keeps")
        parent = item.get("parent_id")
        if parent is not None and not (isinstance(parent, str) and _UUID_RE.fullmatch(parent)):
            raise _not_documented(self.host, what, "an item whose parent is not a UUID")
        return Place(
            id=item["id"].lower(),
            name=self._http.shown(name, MAX_NAME_CHARS),
            owner_project=owner.lower() if owner else None,
            access=self._http.shown(access, MAX_LABEL_CHARS) if isinstance(access, str) else None,
            parent=parent.lower() if parent else None,
        )

    def _listing(self, path: str, query: dict[str, str],
                 keep: Callable[[Any], Place]) -> list[Place]:
        """Every item of a paged listing, following ``X-Next-Cursor``, each made a ``Place`` by ``keep``.

        Always asked for with ``limit``, which is what makes Dataerai page
        rather than answer one array that a deployment may cut (measured, live
        report of 2026-12-08, section 1).

        **A page is believed only whole and of the documented shape**, and
        only then are its items kept: a list of at most ``PAGE_LIMIT``;
        ``X-Has-More`` given once, ``true`` or ``false``; ``X-Next-Cursor``
        given once, exactly when there is more, and never one given before;
        no ``X-List-Truncated`` (the cut array a paged request is never
        given). A header given twice is a failure, so that the second value
        cannot quietly override the first and end a listing short.

        **A listing as a whole is held to ``MAX_PAGES`` and ``MAX_ITEMS``**,
        and to the operation's time (``DataeraiHttp.operation``). An item
        listed twice is kept once; a page that adds nothing new is a failure,
        since an instance that repeats itself under new cursors would
        otherwise be followed to the last page.

        **When it stops before its end, for any reason, it raises
        ``ListingCut``** holding what the whole pages before gave, so that a
        person still sees what was read, told that it is not all the token
        can see.
        """
        what = f"GET {path}"
        kept: list[Place] = []
        seen: set[str] = set()
        cursors: set[str] = set()
        cursor: str | None = None
        stopped: DataeraiError | None = None
        try:
            for _ in range(MAX_PAGES):
                page_query = dict(query, limit=str(PAGE_LIMIT))
                if cursor is not None:
                    page_query["cursor"] = cursor
                answer = self._http.get(path, page_query)
                more, cursor = self._page_shape(answer, what, cursors)
                new = []
                for item in answer.body:
                    place = keep(item)
                    if place.id not in seen:
                        seen.add(place.id)
                        new.append(place)
                if not new and (answer.body or more):
                    raise _not_documented(
                        self.host, what, "a page that adds nothing new: every item "
                        "on it was listed already, or it is empty and says more follow")
                if len(kept) + len(new) > MAX_ITEMS:
                    raise DataeraiError(
                        f"{self.host} listed more than {MAX_ITEMS} items for {what}, "
                        "the most nimbus reads of one listing; nimbus stopped reading.")
                kept.extend(new)
                if not more:
                    return kept
            raise DataeraiError(
                f"{self.host} listed more than {MAX_PAGES} pages for {what}; nimbus "
                "stopped reading.")
        except ListingCut:
            raise
        except DataeraiError as exc:
            stopped = exc
        raise ListingCut(
            f"{stopped} The listing was cut: what it gave before it stopped "
            f"({len(kept)} item(s)) is not all the token can see.",
            kept, status=stopped.status, detail=stopped.detail)

    def _page_shape(self, answer: Any, what: str, cursors: set[str]) -> tuple[bool, str | None]:
        """Whether more pages follow and the cursor to the next, once the page is held to its shape."""
        return _page_shape(self.host, answer, what, cursors)


def _page_shape(host: str, answer: Any, what: str, cursors: set[str]) -> tuple[bool, str | None]:
    """Whether more pages follow and the cursor to the next, once the page is held to its shape.

    The shape ``DataeraiInstance._listing`` describes: a list of at most
    ``PAGE_LIMIT``; ``X-Has-More`` once, ``true`` or ``false``;
    ``X-Next-Cursor`` once, exactly when there is more, and new.
    """
    if answer.status == 404:
        raise _not_documented(host, what, "404 for a listing")
    if not isinstance(answer.body, list):
        raise _not_documented(host, what, "not a list")
    if len(answer.body) > PAGE_LIMIT:
        raise _not_documented(
            host, what,
            f"a page of {len(answer.body)} items, where at most "
            f"{PAGE_LIMIT} were asked for")
    for name in ("x-has-more", "x-next-cursor", "x-list-truncated"):
        if name in answer.repeated:
            raise _not_documented(
                host, what, f"a page that gives the header "
                f"{_HEADER_NAMES[name]} more than once")
    if answer.header("X-List-Truncated") not in (None, "false"):
        raise _not_documented(
            host, what, "a page marked X-List-Truncated, a cut array, "
            "where a page was asked for")
    more = answer.header("X-Has-More")
    if more not in ("true", "false"):
        raise _not_documented(
            host, what, "a page that does not say, as X-Has-More true "
            "or false, whether more follow")
    cursor = answer.header("X-Next-Cursor")
    if more == "false":
        if cursor is not None:
            raise _not_documented(
                host, what, "X-Has-More false, and an X-Next-Cursor all the same")
        return False, None
    if not cursor:
        raise _not_documented(host, what, "more pages, and no cursor to them "
                              "(X-Has-More true without X-Next-Cursor)")
    if len(cursor) > MAX_CURSOR_CHARS or not cursor.isascii() or not cursor.isprintable():
        raise _not_documented(
            host, what, f"a cursor that is not up to {MAX_CURSOR_CHARS} "
            "printable ASCII characters")
    if cursor in cursors:
        raise _not_documented(host, what, "a cursor that repeats one given before")
    cursors.add(cursor)
    return True, cursor


#: How the headers a page must give once are named in a message.
_HEADER_NAMES = {"x-has-more": "X-Has-More", "x-next-cursor": "X-Next-Cursor",
                 "x-list-truncated": "X-List-Truncated"}


class DataeraiCatalog:
    """Records in a Dataerai instance.

    Satisfies ``CatalogBackend``; see that module for the invariants a backend
    must hold. Constructing one opens no connection and reads no token, but
    does need the project and the collection: a backend that writes must know
    where, and is refused at once, naming the variable, rather than at its
    first write.
    """

    def __init__(self, config: CatalogConfig, http: DataeraiHttp | None = None, *,
                 person: Any = None):
        if config.backend != "dataerai":
            raise ValueError(
                f"DataeraiCatalog was given a configuration for '{shown(str(config.backend), 40)}'."
            )
        if config.dataerai_personal and (person is None or http is None):
            # With personal sign-in a backend is a person's: its token source
            # is their store and its place their session's or the run's
            # (dataerai_personal.backend). One made without them would ask
            # for the token the old way, the OS account's.
            raise CatalogConfigError(
                DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
                "is 1, so a Dataerai backend is made for the logged-in person, by "
                "nimbus.catalog.backend_for. Nothing was sent.")
        self._project, self._collection = config.require_dataerai_place()
        self._config = config
        self._http = http if http is not None else DataeraiHttp(config)
        #: With personal sign-in, who deposits (``dataerai_personal.Person``);
        #: ``None`` otherwise, and then nothing here differs from before.
        self._person = person
        #: The identifier of the record the ``upsert`` under way, or the
        #: last one, is known to have an asset for in this place, from the
        #: moment it is known: the create was answered 201, or the asset
        #: that was found was written again. ``None`` until then. An
        #: ``upsert`` can still fail after that (the comparison, the lookup
        #: made again, a link), and whoever records the deposit must know
        #: the asset exists all the same (``runs.storage.deposit_run``).
        self.written: str | None = None

    @property
    def project(self) -> str:
        """The UUID of ``NIMBUS_CATALOG_DATAERAI_PROJECT``."""
        return self._project

    @property
    def collection(self) -> str:
        """The UUID of ``NIMBUS_CATALOG_DATAERAI_COLLECTION``: the parent of each sample's collection."""
        return self._collection

    @property
    def host(self) -> str:
        """The instance, as it may be shown."""
        return self._http.host

    def instance(self) -> DataeraiInstance:
        """Read access to the instance, sharing this backend's connection policy."""
        return DataeraiInstance(self._config, self._http)

    # --- records ------------------------------------------------------------

    def upsert(self, record: CatalogRecord) -> str:
        """Create the record's asset where it belongs, or write it again where it differs.

        In order, as REQ-0001 states it: the record and the size of the body
        are checked before anything is sent; the lookup; where there is no
        asset, the sample's collection is found or made and one
        ``POST /api/assets/`` carries everything, its answer is compared
        with what was sent and the lookup is made again. **Where there is an
        asset**, it is written again where it differs, and only there
        (``_write_again``): the metadata under the lock first, then one
        ``PATCH`` of the fields that differ. An upsert of a record the
        instance holds already sends no write at all, so one repeated writes
        nothing. The asset is never moved: it stays in the collection it was
        made in, whatever the record's sample now says.

        **Then the record's links** (``_make_links``), each checked with the
        rest of the record before anything was sent: a link to a target that
        is not one record of the project warns and does not cost the
        deposit; any other failure fails the upsert, saying the record was
        written.

        **The asset's type goes by the rule** (``dataerai_record.asset_type``),
        and an instance that has not got the nine types of DSS-6870 takes
        the record as ``measurement``, with a warning (Q16); a later upsert,
        once it has them, writes the finer type. **Text the
        instance cannot store** is written with U+FFFD in its place, with a
        warning naming where (Q17). An asset nimbus did not write is never
        written to (Q21).
        """
        record, changed = replaced(record)
        checked(record)
        _check_links(record)
        if changed:
            warnings.warn(
                "Dataerai does not store U+0000 or a lone surrogate in a text, so "
                f"nimbus writes U+FFFD in place of each in {len(changed)} field(s) of "
                f"the record {record.identifier!r}: "
                + ", ".join(shown(repr(name), 120) for name in changed[:10])
                + (", ..." if len(changed) > 10 else "")
                + ". The run's archive on disk keeps the exact values; what get "
                "reads back is what was written.",
                RuntimeWarning, stacklevel=2,
            )
        sent = document(record)
        if self._person is not None:
            # Who deposited and who acquired, in a key of the backend's own
            # (D15, D17): written with the record, so it is compared and
            # replaced with it, and a second deposit by the same person
            # writes nothing.
            sent[DEPOSIT_KEY] = self._person.deposit_block(record.extras)
        body = self._create_body(record, sent, self._collection)
        try:
            size = len(encode_body(body))
        except (ValueError, TypeError, RecursionError):
            size = None
        if size is None:
            raise ValueError(f"the record {record.identifier!r} cannot be written as "
                             "strict JSON. Nothing was sent.")
        refuse_large_body(size, f"POST /api/assets/ for the record {record.identifier!r}")
        self.written = None
        with self._http.operation():
            asset = self._lookup(record.identifier)
            if asset is None:
                source_id = self._create(record, sent, body)
            else:
                self._write_again(record, sent, asset)
                source_id = asset["id"]
            self.written = record.identifier
            if record.links:
                self._make_links(record, source_id)
        return record.identifier

    def get(self, identifier: str) -> CatalogRecord | None:
        """The record of ``identifier``, or ``None``. Never by Dataerai's ID.

        Anything that is not an identifier by nimbus's policy is ``None``
        with nothing sent: an ``int``, a ``UUID`` object, a text in upper
        case. A text that is (a UUID in lower case is) is looked for as a
        title, and so never reaches an asset by its ID. ``get`` sends only
        ``GET`` requests: the lookup, the asset's relationships, and the
        lookup of each target they name (``_links_of``).

        An asset a person made by hand with the identifier for its title,
        with no ``nimbus_identifier``, is read as it stands (Q21): found,
        never written to.
        """
        if not is_catalog_identifier(identifier):
            return None
        with self._http.operation():
            asset = self._lookup(identifier)
            if asset is None:
                return None
            links = self._links_of(identifier, asset["id"])
            why = None
            try:
                return record_of(identifier, asset, links)
            except UnreadableAsset as exc:
                why = str(exc)
            raise _not_documented(self.host, f"the lookup of {identifier!r}", why)

    # --- the parts of an upsert and a get -------------------------------------------

    def _send(self, method: str, path: str, *, query: dict[str, str] | None = None,
              body: Any = None, resend: bool = True) -> Answer:
        """One request; a refused token is named as one, with what to do about it.

        ``resend`` is ``DataeraiHttp.request``'s: false for a request that
        makes something new each time it arrives.
        """
        failure: DataeraiError | None = None
        try:
            return self._http.request(method, path, query=query, body=body, resend=resend)
        except DataeraiError as exc:
            if exc.status != 401:
                raise
            failure = DataeraiError(
                f"{exc} The token was refused or has expired: set a valid one in "
                f"{PAT_ENV_VAR}, or sign in again with "
                f"`{sign_in_command(self._config.host)}`.",
                status=401, detail=exc.detail)
        raise failure

    def _lookup(self, identifier: str) -> dict[str, Any] | None:
        """The one asset of the project titled ``identifier``, or ``None``. **The lookup.**

        Across the whole project (Q23): a record may lie in any sample's
        collection, and ``get`` is told only the identifier. Measured: the
        listing by ``title`` is exact and case-sensitive, finds an asset
        wherever it lies in the project, and does not list one in Trash
        (second live report of 2026-12-08, section B).

        **Believed only when it is what was asked for**: a page of the
        documented shape, each item an asset of this project, with a UUID
        for its ID and exactly this title, and, where it says which record
        it is, this one. **Several are refused** and named, and nimbus never
        chooses between them (D7); a page that says more follow is several.
        An asset with no ``nimbus_identifier`` is returned: a person made it
        by hand, and it is found (Q21).
        """
        what = f"the lookup of {identifier!r} (GET /api/assets/)"
        answer = self._send("GET", "/api/assets/", query={
            "owner_type": "project", "owner_id": self._project,
            "title": identifier, "limit": str(LOOKUP_LIMIT)})
        if answer.status == 404:
            raise _not_documented(self.host, what, "404, where a listing was asked for")
        more, _ = _page_shape(self.host, answer, what, set())
        found: dict[str, dict[str, Any]] = {}
        for item in answer.body:
            asset = self._asset_item(item, what)
            if asset["title"] != identifier:
                raise _not_documented(
                    self.host, what, f"an asset whose title is not {identifier!r}, "
                    "in a listing asked for by that title")
            found.setdefault(asset["id"], asset)
        if more or len(found) > 1:
            ids = sorted(found)
            raise SeveralAssets(
                _several(identifier, ids, more) + " Nothing was written.",
                identifier=identifier, ids=ids, more=more)
        if not found:
            return None
        asset = next(iter(found.values()))
        metadata = asset.get("metadata")
        if not isinstance(metadata, dict):
            raise _not_documented(self.host, what, "an asset whose metadata is not a JSON object")
        if nimbus_wrote(metadata) and metadata[IDENTIFIER_KEY] != identifier:
            raise NotOneRecord(
                f"the asset {asset['id']} titled {identifier!r} names another record "
                f"in its {IDENTIFIER_KEY}: its title was changed, or the metadata "
                "was. nimbus will neither read it as this record nor write to it; "
                "a person must put it right in Dataerai.",
                identifier=identifier, ids=[asset["id"]])
        return asset

    def _asset_item(self, item: Any, what: str) -> dict[str, Any]:
        """An asset of the configured project, its ID a UUID made lower case, or a failure."""
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise _not_documented(self.host, what, "an item that is not an asset with an ID")
        if not _UUID_RE.fullmatch(item["id"]):
            raise _not_documented(self.host, what, "an asset whose ID is not a UUID")
        owner = item.get("owner_id")
        if item.get("owner_type") != "project" or not isinstance(owner, str) \
                or owner.lower() != self._project:
            raise _not_documented(
                self.host, what, "an asset another project, or no project, owns, "
                f"where the assets of {DATAERAI_PROJECT_ENV_VAR} were asked for")
        if not isinstance(item.get("title"), str):
            raise _not_documented(self.host, what, "an asset whose title is not text")
        return dict(item, id=item["id"].lower())

    def _edges(self, identifier: str, asset_id: str) -> tuple[list[Edge], bool]:
        """The asset's relationships as listed, each held to its shape, and whether the listing is cut.

        ``GET /api/assets/<id>/relationships/`` answers one bare array of
        edges, outgoing and incoming, and pages nothing: measured, it lists
        at most ``EDGES_CUT_AT``, outgoing edges first, and says it cut the
        rest only by ``X-Truncated: true`` (first live report of 2026-12-08,
        item 8). An edge whose other end is in Trash is not listed (same
        item). **Believed only whole and of that shape**: a list of at most
        ``MAX_ITEMS``; ``X-Truncated`` once, and ``true`` or ``false`` where
        it is given; each edge an object with a UUID for its ID and for its
        other end, a direction of the two, and a type of text no longer than
        ``MAX_RELATION_CHARS``. An edge listed twice is kept once.
        """
        path = f"/api/assets/{asset_id}/relationships/"
        what = f"GET {path} for {identifier!r}"
        answer = self._send("GET", path)
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} listed the asset {asset_id} of {identifier!r} and then "
                "answered 404 for its relationships: it was moved to Trash or made "
                "invisible meanwhile. Try again.", status=404)
        if not isinstance(answer.body, list):
            raise _not_documented(self.host, what, "not a list")
        if len(answer.body) > MAX_ITEMS:
            raise _not_documented(
                self.host, what, f"a listing of {len(answer.body)} edges, more than the "
                f"{MAX_ITEMS} nimbus reads of one listing")
        if "x-truncated" in answer.repeated:
            raise _not_documented(self.host, what, "the header X-Truncated more than once")
        cut = answer.header("X-Truncated")
        if cut not in (None, "true", "false"):
            raise _not_documented(self.host, what, "an X-Truncated that is neither true nor false")
        edges: list[Edge] = []
        seen: set[str] = set()
        for item in answer.body:
            edge = self._edge(item, what)
            if edge.edge_id + (">" if edge.outgoing else "<") not in seen:
                seen.add(edge.edge_id + (">" if edge.outgoing else "<"))
                edges.append(edge)
        return edges, cut == "true"

    def _edge(self, item: Any, what: str) -> Edge:
        """One listed relationship as an ``Edge``, or a failure naming what is not documented."""
        other = item.get("related_asset") if isinstance(item, dict) else None
        if not isinstance(other, dict):
            raise _not_documented(self.host, what, "an edge with no related asset")
        edge_id, other_id = item.get("id"), other.get("id")
        if not (isinstance(edge_id, str) and _UUID_RE.fullmatch(edge_id)
                and isinstance(other_id, str) and _UUID_RE.fullmatch(other_id)):
            raise _not_documented(self.host, what, "an edge whose ID, or its asset's, is not a UUID")
        direction = item.get("direction")
        if direction not in ("outgoing", "incoming"):
            raise _not_documented(self.host, what, "an edge neither outgoing nor incoming")
        kind = item.get("type")
        if not isinstance(kind, str) or len(kind) > MAX_RELATION_CHARS:
            raise _not_documented(
                self.host, what, f"an edge whose type is not text of at most "
                f"{MAX_RELATION_CHARS} characters")
        title = other.get("title")
        return Edge(edge_id=edge_id.lower(), kind=kind, outgoing=direction == "outgoing",
                    other=other_id.lower(),
                    title=title[:MAX_NAME_CHARS] if isinstance(title, str) else None)

    def _links_of(self, identifier: str, asset_id: str) -> list[tuple[str, str]]:
        """The record's links: its outgoing edges whose target the lookup proves a record, as ``(relation, target)``.

        **A target is believed only when the lookup proves it**: the asset
        at the edge's other end is titled with an identifier by nimbus's
        policy, and the lookup of that identifier gives that one asset. An
        edge to an asset that is no record (a title that is no identifier),
        to one the lookup does not give (another project's), or to an
        identifier several assets hold, is left out, and a warning says how
        many were: a target is never given as Dataerai's ID, which would
        name nothing in nimbus. Each target is looked up once. A pair listed
        twice is given once.

        **A cut listing is never read as a whole one** (D9). Where the
        instance says it cut the listing and every edge it listed is
        outgoing, outgoing edges may lie past the cut, which no request can
        read; the edges listed are returned, and a warning says so. Where
        an incoming edge was listed the cut fell among the incoming edges,
        which are listed after every outgoing one (measured), and nothing
        outgoing was lost.
        """
        edges, cut = self._edges(identifier, asset_id)
        outgoing = [edge for edge in edges if edge.outgoing]
        proved: dict[str, str | None] = {}
        links: list[tuple[str, str]] = []
        unproved = 0
        for edge in outgoing:
            title = edge.title
            if title is not None and is_catalog_identifier(title) and title not in proved:
                found: dict[str, Any] | None = None
                try:
                    found = self._lookup(title)
                except NotOneRecord:
                    found = None
                proved[title] = found["id"] if found is not None else None
            if title is None or proved.get(title) != edge.other:
                unproved += 1
                continue
            if (edge.kind, title) not in links:
                links.append((edge.kind, title))
        if unproved:
            warnings.warn(
                f"{unproved} outgoing relationship(s) of {identifier!r} in Dataerai point "
                "at assets that are not single records of this project (no identifier "
                "for a title, another project's asset, or an identifier several assets "
                "hold), and are not returned as its links.",
                RuntimeWarning, stacklevel=3,
            )
        if cut and len(outgoing) == len(edges):
            warnings.warn(
                f"the relationships of {identifier!r} were listed cut by {self.host}, "
                f"at {len(edges)} edges (Dataerai lists at most {EDGES_CUT_AT}, outgoing "
                "first, with no paging), all of them outgoing: outgoing edges beyond the "
                "cut cannot be read, and the links returned may not be all of them.",
                RuntimeWarning, stacklevel=3,
            )
        return links

    def _create_body(self, record: CatalogRecord, sent: dict[str, Any],
                     collection_id: str) -> dict[str, Any]:
        """The body of the one ``POST /api/assets/`` that makes the record's asset.

        No ``client_asset_id``: Dataerai chooses the ID (D2).
        """
        return {
            "title": record.identifier,
            "alias": record.identifier,
            "description": record.title,
            "record_type": asset_type(record),
            "tags": list(record.tags),
            "owner_type": "project",
            "owner_id": self._project,
            "collection_id": collection_id,
            "metadata": sent,
        }

    def _place_of(self, record: CatalogRecord) -> str:
        """The collection a new asset of ``record`` is made in: its sample's, under the parent.

        Found or made by ``POST /api/collections/<parent>/folder-tree/``,
        which was measured to be an atomic find-or-create: eight calls at
        once made one collection, where eight plain ``POST
        /api/collections/`` made eight, and nimbus never sends that (second
        live report of 2026-12-08, B.3 and B.4). Where two of the title
        already exist, Dataerai reuses the first made, and nimbus takes what
        it answers. A record of no sample goes in the parent itself.

        **A parent the token may not add to is said so**, naming the
        variable, and the run is put nowhere else.
        """
        if record.sample_id is None:
            return self._collection
        return self._child_collection(record.sample_id, f"the sample {record.sample_id!r}")

    def _child_collection(self, title: str, whose: str) -> str:
        """The ID of the child of the parent collection titled ``title``, found or made; see ``_place_of``.

        ``whose`` names what the collection is for, in a message. A 403 for
        the token's scope, or for terms its user has not accepted, says so
        and not that the user lacks a right on the parent, which would send
        a person to the wrong setting (``refused_for_the_account``).
        """
        what = f"POST /api/collections/{self._collection}/folder-tree/"
        failure: DataeraiError | None = None
        try:
            answer = self._send("POST", f"/api/collections/{self._collection}/folder-tree/",
                                body={"paths": [title]})
        except DataeraiError as exc:
            if exc.status != 403:
                raise
            where = (f"under the parent collection {self._collection} "
                     f"({DATAERAI_COLLECTION_ENV_VAR}), where the collection of {whose} "
                     "would go")
            if refused_for_the_account(exc):
                failure = DataeraiError(
                    f"the token may not add a collection {where}: {exc} Nothing was "
                    "written.", status=403, detail=exc.detail, code=exc.code)
            else:
                failure = DataeraiError(
                    f"the token's user may not add a collection {where}: {self.host} "
                    "answered 403." + (f" It said: {exc.detail}" if exc.detail else "")
                    + " Give the token's user the right to add collections and records "
                    f"there, or name another parent in {DATAERAI_COLLECTION_ENV_VAR}. "
                    "Nothing was written.", status=403, detail=exc.detail, code=exc.code)
        if failure is not None:
            raise failure
        if answer.status == 404:
            raise DataeraiError(
                f"the parent collection {self._collection} of "
                f"{DATAERAI_COLLECTION_ENV_VAR} was not found, or is not visible to "
                f"this token ({self.host} answered 404 to {what}). nimbus check-catalog "
                "--places lists the collections the token can see. Nothing was "
                "written.", status=404)
        body = answer.body
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise _not_documented(self.host, what, "no list of items")
        mine = [i for i in items if isinstance(i, dict) and i.get("path") == title]
        if len(mine) != 1:
            raise _not_documented(
                self.host, what, f"{'no item' if not mine else 'more than one item'} "
                f"for the path {title!r} asked for")
        collection = mine[0].get("collection_id")
        if not isinstance(collection, str) or not _UUID_RE.fullmatch(collection):
            raise _not_documented(self.host, what, "a collection_id that is not a UUID")
        return collection.lower()

    def _create(self, record: CatalogRecord, sent: dict[str, Any],
                body: dict[str, Any]) -> str:
        """Make the record's asset, believe the answer only as the asset asked for, look it up again.

        Returns the asset's ID, which the record's links go from.
        """
        identifier = record.identifier
        body = dict(body, collection_id=self._place_of(record))
        what = "POST /api/assets/"
        answer, written_type = self._typed_write("POST", "/api/assets/", body, record)
        asset = self._answered_asset(answer.body, identifier, what)
        if answer.status == 200:
            # Measured: the instance already held an asset of this title,
            # owner and collection, and wrote nothing (first live report of
            # 2026-12-08, item 3.5c; second, section A). It is that asset
            # that is to hold the record, and it is written again where it
            # differs, as one the lookup had found would be.
            if not isinstance(asset.get("metadata"), dict):
                asset = self._read_again(identifier, asset["id"])
            self._write_again(record, sent, asset)
            return asset["id"]
        if answer.status != 201:
            raise _not_documented(self.host, what, f"{answer.status}, where 201 or 200 was expected")
        self.written = identifier  # made, whatever the comparison and the lookup then find
        metadata = self._stored_metadata(identifier, asset, what)
        differ = self._differences(record, sent, dict(asset, metadata=metadata), written_type)
        if differ:
            raise DataeraiError(
                f"{self.host} does not hold what was sent for {identifier!r}: the asset "
                f"{asset['id']} it made differs in "
                + ", ".join(self._http.shown(p, 120) for p in differ) + ".")
        self._found_alone(identifier, asset["id"])
        return asset["id"]

    def _found_alone(self, identifier: str, made: str) -> None:
        """The lookup again, after a create answered 201: the asset ``made`` must be the one it finds.

        **What keeps one identifier one asset across collections.**
        Dataerai's same-title upsert holds inside one collection only
        (measured: eight creates at once in one collection gave one asset,
        and it does not look in any other; second live report of 2026-12-08,
        section A), so two control PCs that create one identifier at once in
        two collections each get a 201. Each then finds two here, and each
        fails and says so, naming both. **Nothing is deleted**: nimbus cannot
        tell which a person means to keep, and deleting is not nimbus's to do
        (REQ-0001, "Writes"). Nothing more is written to the new asset, its
        links included; a person removes or renames one, and a deposit made
        then finds the one left.
        """
        failure: SeveralAssets | None = None
        try:
            again = self._lookup(identifier)
        except SeveralAssets as exc:
            failure = SeveralAssets(
                f"{self.host} made the asset {made} for {identifier!r}, and the lookup "
                "made after it finds several: "
                + _several(identifier, exc.ids, exc.more)
                + " Another control PC, or a person, made one of this identifier in "
                "another collection at the same moment. nimbus deleted nothing and "
                "wrote nothing more; deposit again once one is left.",
                identifier=identifier, ids=exc.ids, more=exc.more)
        if failure is not None:
            raise failure
        if again is None or again["id"] != made:
            raise DataeraiError(
                f"{self.host} made the asset {made} for {identifier!r}, and the "
                "lookup made after it "
                + ("does not find it" if again is None else f"finds another, {again['id']}")
                + ". It is not what the API documents. Nothing more was written.")

    def _answered_asset(self, body: Any, identifier: str, what: str) -> dict[str, Any]:
        """The asset an answer to a create holds, **if it is the one asked for**, or a failure."""
        if not isinstance(body, dict):
            raise _not_documented(self.host, what, "not an asset")
        title = body.get("title")
        if isinstance(title, str) and title != identifier:
            raise DataeraiError(
                f"{self.host} answered {what} with another asset than the one asked "
                f"for: one titled '{self._http.shown(title, 120)}', where "
                f"{identifier!r} was asked for. Nothing more was sent.")
        return self._asset_item(body, what)

    def _differences(self, record: CatalogRecord, sent: dict[str, Any],
                     asset: dict[str, Any], record_type: str) -> list[str]:
        """What of the record ``asset`` does not hold: field names, and dotted metadata paths.

        ``record_type`` is the asset's type the record is to have: the
        rule's, or the one that was written in its place.

        The metadata is compared whole, allowing exactly what the instance
        was measured to alter (``dataerai_record.same_value``: a string
        that is JSON text of an object or an array held as that structure; a
        float of magnitude 1e16 or more held as an integer of its value;
        −0.0 as 0.0), with the keys of the backend's own that a write
        carries taken from the asset. Any other difference is named. The
        tags are compared as the instance keeps them, a tag a person added
        kept.
        """
        found = [name for name, want in (("alias", record.identifier),
                                         ("description", record.title),
                                         ("record_type", record_type))
                 if asset.get(name) != want]
        metadata = asset.get("metadata")
        held_tags = asset.get("tags")
        if not (isinstance(held_tags, list) and all(isinstance(t, str) for t in held_tags)
                and held_tags == tags_after(held_tags, written_tags(metadata), record.tags)):
            found.append("tags")
        if not isinstance(metadata, dict):
            return [*found, "metadata"]
        return found + [f"metadata.{path}"
                        for path in differing_paths(metadata, _whole(sent, metadata))]

    def _typed_write(self, method: str, path: str, body: dict[str, Any],
                     record: CatalogRecord, *,
                     again: bool = True) -> tuple[Answer | None, str]:
        """Send a write that carries ``record_type``, and the type the asset was written with.

        **Where the instance refuses one of the nine types of DSS-6870** with
        a 400 that names ``record_type``, as an instance without them refuses
        any value outside its list (measured, first live report of
        2026-12-08, item 3), the write is sent once more with
        ``FALLBACK_TYPE`` and a warning says so (Q16): no deposit is lost to
        the instance's version, and the record's own type is kept in its
        metadata all the same. Once more and no more; any other refusal is
        raised as it came. With ``again`` false the write is not sent once
        more, the asset holding the fallback already: the answer is
        ``None``, and the warning says the asset keeps that type.
        """
        wanted = body["record_type"]
        failure: DataeraiError | None = None
        try:
            return self._send(method, path, body=body), wanted
        except DataeraiError as exc:
            if not (exc.status == 400 and "record_type" in exc.fields
                    and wanted in ELECTRON_MICROSCOPY_TYPES):
                failure = exc
        if failure is not None:
            raise failure
        warnings.warn(
            f"the Dataerai instance does not have the electron-microscopy record types "
            f"(Dataerai's DSS-6870): it refused the type {wanted!r} for the record "
            f"{record.identifier!r}, "
            + (f"so it was written as {FALLBACK_TYPE!r} instead"
               if again else f"whose asset keeps the type {FALLBACK_TYPE!r}")
            + f". The record's own type, {record.record_type!r}, is kept in its "
            f"metadata, and a later deposit writes {wanted!r} once the instance "
            f"has those types. Instance: {self.host}",
            RuntimeWarning, stacklevel=4,
        )
        if not again:
            return None, FALLBACK_TYPE
        return self._send(method, path, body=dict(body, record_type=FALLBACK_TYPE)), FALLBACK_TYPE

    # --- writing a record again, under the lock ---------------------------------

    def _write_again(self, record: CatalogRecord, sent: dict[str, Any],
                     asset: dict[str, Any]) -> None:
        """Write ``record`` over the asset that holds it, where it differs, and only there.

        REQ-0001's step 4. Where the record lost a tag nimbus wrote, that
        tag is taken off the asset before anything else (``_drop_tags``),
        so that no failure after it can leave the tag looking like a
        person's. **Then the metadata, under Dataerai's lock**
        (``_write_metadata``): the record's document, with the keys of the
        backend's own that a write carries (``CARRIED_KEYS``) taken from the
        asset as read, so what was uploaded or referenced is kept. Any other
        key the asset holds goes, a person's among them: the document is the
        record's, and a second upsert replaces, it does not accumulate. Then
        **one ``PATCH`` of those of ``alias``, ``description``,
        ``record_type`` and ``tags`` that differ** (``_write_fields``). The
        title is never changed: it is what finds the record.

        A failure between the two leaves the new metadata and the old
        fields; the upsert fails, saying so, and repeating it finishes the
        work with the ``PATCH`` alone, the metadata then being what it
        would write. An asset nimbus did not write, or that names another
        record, is never written to (Q21).
        """

        def composed(held: dict[str, Any]) -> dict[str, Any] | None:
            whole = _whole(sent, held["metadata"])
            return whole if differing_paths(held["metadata"], whole, limit=1) else None

        asset, dropped = self._drop_tags(record, asset)
        failure: DataeraiError | None = None
        read: dict[str, Any] = asset
        wrote = False
        try:
            read, wrote = self._write_metadata(record.identifier, asset, composed)
        except DataeraiError as exc:
            if not dropped:
                raise
            failure = self._after_tags_went(exc, record.identifier, dropped)
        if failure is not None:
            raise failure
        self._write_fields(record, read, wrote)

    def _after_tags_went(self, exc: DataeraiError, identifier: str,
                         dropped: list[str]) -> DataeraiError:
        """``exc``, saying as well that tags were taken off the asset before it: that much was written."""
        return DataeraiError(
            f"{exc} Before that, {len(dropped)} tag(s) the record no longer carries ("
            + ", ".join(f"'{self._http.shown(t, 60)}'" for t in dropped[:10])
            + f") were taken off the asset of {identifier!r}, and that is all "
            "that was written of it. Deposit again to finish.",
            status=exc.status, detail=exc.detail, fields=exc.fields, code=exc.code)

    def _drop_tags(self, record: CatalogRecord,
                   asset: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Take off the asset the tags nimbus wrote before and the record no longer carries, **before the metadata is written**.

        Returns the asset as it then is, read again, and the tags taken
        off; the asset as given and none, where there are none to take off,
        which is every upsert but one whose record lost a tag.

        **Why first.** The metadata names the tags nimbus wrote
        (``written_tags``), and that list is all that tells a tag nimbus
        wrote from one a person added. Written first, it would say the
        record's new tags while the asset still held the old: a ``PATCH``
        that then failed, or a write whose answer was lost and which was
        read again after its 409, left a tag nimbus had dropped looking
        like a person's, and no later deposit ever removed it. So at every
        moment the tags nimbus wrote and the asset holds are among those
        the metadata names: one that goes is taken off the asset before the
        metadata forgets it, and one that comes is named by the metadata
        before the asset is given it (``_write_fields``). Whichever step
        fails, the next deposit still knows what is nimbus's.

        One ``PATCH`` of the tags alone, a person's kept, and then the asset
        is read again: a ``PATCH`` moves ``updated_at`` (measured), and the
        metadata is written under the lock over the asset as it was last
        read, so a person's edit made meanwhile is still answered 409 and
        not written over. An asset nimbus did not write is never written to
        (``_refuse_unowned``).
        """
        identifier = record.identifier
        self._refuse_unowned(identifier, asset)
        held_tags = asset.get("tags")
        if not (isinstance(held_tags, list) and all(isinstance(t, str) for t in held_tags)):
            raise _not_documented(self.host, f"the asset {asset['id']} of {identifier!r}",
                                  "tags that are not a list of text")
        now = {normalised_tag(t).lower() for t in record.tags if normalised_tag(t)}
        gone = {normalised_tag(t).lower() for t in written_tags(asset["metadata"])} - now
        kept = [t for t in held_tags if normalised_tag(t).lower() not in gone]
        if kept == held_tags:
            return asset, []
        dropped = [t for t in held_tags if normalised_tag(t).lower() in gone]
        answer = self._send("PATCH", f"/api/assets/{asset['id']}/", body={"tags": kept})
        self._held_fields(identifier, asset["id"], answer, {"tags": kept})
        # The tags are off the asset from here on. Whatever fails after
        # this, here or in the caller, says so: a person who reads only
        # the failure must not believe nothing was written.
        failure: DataeraiError | None = None
        again: dict[str, Any] = asset
        try:
            again = self._read_again(identifier, asset["id"])
        except DataeraiError as exc:
            failure = self._after_tags_went(exc, identifier, dropped)
        if failure is not None:
            raise failure
        return again, dropped

    def _refuse_unowned(self, identifier: str, asset: dict[str, Any]) -> None:
        """Raise unless nimbus wrote ``asset`` as the record ``identifier``: nothing is written otherwise.

        An asset with no ``nimbus_identifier`` was made by a person, with the
        record's title; it is found and may be linked, and replacing its
        metadata whole, unattended, is the one step that cannot be undone
        (Q21). One that names another record had its title or its metadata
        changed by hand, and which of the two is right is a person's to say.
        """
        metadata = asset.get("metadata")
        if not isinstance(metadata, dict) or not nimbus_wrote(metadata):
            raise ValueError(
                f"the asset {asset['id']} titled {identifier!r} was not written by "
                f"nimbus (its metadata has no {IDENTIFIER_KEY}), and nimbus will not "
                "write to it. A person who wants nimbus to own it renames or removes "
                "it in Dataerai. Nothing was written.")
        if metadata[IDENTIFIER_KEY] != identifier:
            raise DataeraiError(
                f"the asset {asset['id']} titled {identifier!r} names another record "
                f"in its {IDENTIFIER_KEY}. nimbus will not write to it. Nothing was "
                "written.")

    def _write_metadata(self, identifier: str, asset: dict[str, Any],
                        compose: Callable[[dict[str, Any]], dict[str, Any] | None],
                        ) -> tuple[dict[str, Any], bool]:
        """Write the document ``compose`` makes of the asset as read, over that document and no other.

        ``POST /api/assets/<id>/merge-metadata/`` in its replace mode, with
        ``expected_updated_at`` the asset's ``updated_at`` as the instance
        gave it, character for character (D14). Measured: the instance
        compares the stamp to the microsecond, answers 409 where the asset
        was written since it was read, by a person or another process, and
        400 where no stamp is sent (second live report of 2026-12-08,
        section C). **A 409 is news, not a failure**: the asset is read
        again (``_read_again``) and the document made again of what it holds
        now, so an entry another process added to a key a write carries is
        kept, and nothing is written over a document nimbus has not read. At
        most ``MAX_METADATA_WRITES`` are sent; past that it raises, having
        written nothing.

        ``compose`` returns ``None`` where the asset as read needs no write,
        and then none is sent. Every asset read must be one nimbus wrote as
        this record (``_refuse_unowned``), the one read again included.
        What the instance answers is held to what was sent
        (``_held_as_sent``).

        Returns the asset as last read, the one whose document the write
        replaced, and whether a write was made.
        """
        asset_id = asset["id"]
        path = f"/api/assets/{asset_id}/merge-metadata/"
        what = f"POST {path}"
        said: str | None = None
        for attempt in range(1, MAX_METADATA_WRITES + 1):
            self._refuse_unowned(identifier, asset)
            doc = compose(asset)
            if doc is None:
                return asset, False
            stamp = self._stamp_of(identifier, asset)
            answer: Answer | None = None
            try:
                answer = self._send("POST", path, body={
                    "mode": "replace", "expected_updated_at": stamp, "metadata": doc})
            except DataeraiError as exc:
                if exc.status != 409:
                    raise
                said = exc.detail
            if answer is not None:
                self._held_as_sent(identifier, asset_id, answer, doc, what)
                return asset, True
            if attempt < MAX_METADATA_WRITES:
                asset = self._read_again(identifier, asset_id)
        raise DataeraiError(
            f"the asset {asset_id} of {identifier!r} keeps changing under nimbus: "
            f"{MAX_METADATA_WRITES} writes of its metadata were each answered 409 "
            "by "
            f"{self.host}, the asset having changed since it was read"
            + (f" (it said: {said})" if said else "")
            + ". A person or another process is writing it. Nothing of this record "
            "was written; deposit again once it is still.",
            status=409, detail=said)

    def _stamp_of(self, identifier: str, asset: dict[str, Any]) -> str:
        """The asset's ``updated_at``, to be sent back exactly as the instance gave it.

        Not parsed and not made UTC: the lock compares the instant, and a
        stamp rewritten by nimbus could differ from the instance's in a way
        nobody would see until a person's edit was overwritten.
        """
        stamp = asset.get("updated_at")
        if not (isinstance(stamp, str) and stamp and len(stamp) <= MAX_STAMP_CHARS
                and stamp.isascii() and stamp.isprintable()):
            raise _not_documented(
                self.host, f"the asset {asset['id']} of {identifier!r}",
                f"no updated_at that can be sent back as it was given (up to "
                f"{MAX_STAMP_CHARS} printable ASCII characters), so its metadata "
                "cannot be written under the lock. Nothing was written")
        return stamp

    def _read_again(self, identifier: str, asset_id: str) -> dict[str, Any]:
        """The asset ``asset_id`` as the instance holds it now: ``GET /api/assets/<id>/``.

        Believed only as the asset of ``identifier`` in the configured
        project, with metadata, and not naming another record. A 404 means
        it went to Trash, or out of the token's sight, since it was found.
        """
        what = f"GET /api/assets/{asset_id}/ for {identifier!r}"
        answer = self._send("GET", f"/api/assets/{asset_id}/")
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 for the asset {asset_id} of {identifier!r} "
                "when it was read again: it was moved to Trash, or out of this "
                "token's sight, meanwhile. Nothing more was written; deposit again.",
                status=404)
        held = self._answered_asset(answer.body, identifier, what)
        if held["id"] != asset_id:
            raise _not_documented(self.host, what, "another asset than the one asked for")
        metadata = held.get("metadata")
        if not isinstance(metadata, dict):
            raise _not_documented(self.host, what, "an asset whose metadata is not a JSON object")
        if nimbus_wrote(metadata) and metadata[IDENTIFIER_KEY] != identifier:
            raise DataeraiError(
                f"the asset {asset_id} titled {identifier!r} now names another record "
                f"in its {IDENTIFIER_KEY}. nimbus will not write to it. Nothing more "
                "was written.")
        return held

    def _stored_metadata(self, identifier: str, asset: dict[str, Any], what: str) -> dict[str, Any]:
        """The metadata the instance holds after a write: the answer's, or, where it gave none, read once.

        Measured, an answer to a write is the whole asset, metadata and all
        (first live report of 2026-12-08, item 3; second, section C). One
        that leaves the metadata out says nothing of what was stored, and
        believing the write on its word would be trusting what was never
        shown: so the asset is read once, and that is what is compared.
        """
        if "metadata" not in asset:
            return self._read_again(identifier, asset["id"])["metadata"]
        metadata = asset["metadata"]
        if not isinstance(metadata, dict):
            raise _not_documented(self.host, what, "an asset whose metadata is not a JSON object")
        return metadata

    def _held_as_sent(self, identifier: str, asset_id: str, answer: Answer,
                      doc: dict[str, Any], what: str) -> None:
        """Raise unless the answer to a ``merge-metadata`` shows the asset holding ``doc``.

        Compared whole, by ``differing_paths``, allowing exactly what the
        instance was measured to alter; a key of the earlier document still
        there, a key missing, a value of another type or value, are each
        named by its dotted path, ten at most.
        """
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 to {what} for {identifier!r}: the asset was "
                "moved to Trash, or out of this token's sight, since it was read. "
                "Nothing was written; deposit again.", status=404)
        if answer.status != 200:
            raise _not_documented(self.host, what, f"{answer.status}, where 200 was expected")
        held = self._answered_asset(answer.body, identifier, what)
        if held["id"] != asset_id:
            raise _not_documented(self.host, what, "another asset than the one written to")
        differ = differing_paths(self._stored_metadata(identifier, held, what), doc)
        if differ:
            raise DataeraiError(
                f"{self.host} does not hold what was sent for {identifier!r}: after "
                f"{what} the asset {asset_id} differs in "
                + ", ".join(self._http.shown(f"metadata.{p}", 120) for p in differ) + ".")

    def _write_fields(self, record: CatalogRecord, asset: dict[str, Any], wrote: bool) -> None:
        """One ``PATCH`` of those of ``alias``, ``description``, ``record_type`` and ``tags`` that differ.

        ``asset`` is as it was read before the metadata was written, so the
        tags nimbus wrote last are those its metadata named then; those of
        them the record no longer carries were taken off before the
        metadata was written (``_drop_tags``), and a tag added here is one
        the metadata, written by now, already names. **Tags**
        are sent whole, since a ``PATCH`` replaces them whole (measured):
        those of the record, those a person added kept, those nimbus wrote
        before and no longer writes gone (``tags_after``); a tag the
        instance normalised is no difference. ``PATCH`` has no lock
        (measured, second live report of 2026-12-08, section C), so these
        fields are last-write-wins, as REQ-0001 states; the metadata is never
        in a ``PATCH``.

        **The type** goes by ``_typed_write``: where the instance has not
        the nine types of DSS-6870 it is written as ``measurement``, or,
        where the asset holds that already, left so, the other fields still
        written. Where ``wrote`` and the ``PATCH`` fails, the failure says
        the metadata was written and the rest was not.
        """
        identifier = record.identifier
        held_tags = asset.get("tags")
        if not (isinstance(held_tags, list) and all(isinstance(t, str) for t in held_tags)):
            raise _not_documented(self.host, f"the asset {asset['id']} of {identifier!r}",
                                  "tags that are not a list of text")
        tags = tags_after(held_tags, written_tags(asset["metadata"]), record.tags)
        wanted = asset_type(record)
        body: dict[str, Any] = {}
        for name, value in (("alias", identifier), ("description", record.title),
                            ("record_type", wanted)):
            if asset.get(name) != value:
                body[name] = value
        if tags != held_tags:
            body["tags"] = tags
        if not body:
            return
        failure: DataeraiError | None = None
        try:
            answer, written = self._patch(record, asset, body)
        except DataeraiError as exc:
            if not wrote:
                raise
            failure = DataeraiError(
                f"{exc} The metadata of {identifier!r} was written, and not its "
                + ", ".join(sorted(body)) + ". Deposit again to finish: the "
                "metadata is not written twice.",
                status=exc.status, detail=exc.detail, fields=exc.fields)
        if failure is not None:
            raise failure
        if answer is not None:
            self._held_fields(identifier, asset["id"], answer, written)

    def _patch(self, record: CatalogRecord, asset: dict[str, Any],
               body: dict[str, Any]) -> tuple[Answer | None, dict[str, Any]]:
        """Send the ``PATCH`` of ``body``; the answer, ``None`` where none was sent, and what was written."""
        path = f"/api/assets/{asset['id']}/"
        if "record_type" not in body:
            return self._send("PATCH", path, body=body), body
        answer, written_type = self._typed_write(
            "PATCH", path, body, record, again=asset.get("record_type") != FALLBACK_TYPE)
        if answer is not None:
            return answer, dict(body, record_type=written_type)
        rest = {name: value for name, value in body.items() if name != "record_type"}
        if not rest:
            return None, {}
        return self._send("PATCH", path, body=rest), rest

    def _held_fields(self, identifier: str, asset_id: str, answer: Answer,
                     sent: dict[str, Any]) -> None:
        """Raise unless the answer to a ``PATCH`` is the asset, holding what was sent.

        Tags are compared as the instance keeps them: white space collapsed,
        without regard to case (measured).
        """
        what = f"PATCH /api/assets/{asset_id}/"
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 to {what} for {identifier!r}: the asset was "
                "moved to Trash, or out of this token's sight, since it was read.",
                status=404)
        held = self._asset_item(answer.body, what)
        if held["id"] != asset_id:
            raise _not_documented(self.host, what, "another asset than the one written to")
        differ = [name for name in ("alias", "description", "record_type")
                  if name in sent and held.get(name) != sent[name]]
        if "tags" in sent:
            got = held.get("tags")
            if not (isinstance(got, list) and all(isinstance(t, str) for t in got)
                    and {normalised_tag(t).lower() for t in got}
                    == {normalised_tag(t).lower() for t in sent["tags"] if normalised_tag(t)}):
                differ.append("tags")
        if differ:
            raise DataeraiError(
                f"{self.host} does not hold what was sent for {identifier!r}: the asset "
                f"{asset_id} differs in {', '.join(differ)} after {what}.")

    # --- links and payloads ----------------------------------------------------------

    def link(self, source: str, target: str, relation: str) -> None:
        """Make ``source`` point at ``target`` by an outgoing relationship whose type is ``relation``.

        The relation is written verbatim (D11). It is refused before
        anything is sent where Dataerai would refuse it or read it as
        another (measured, first live report of 2026-12-08, item 8): empty,
        over ``MAX_RELATION_CHARS``, with white space at either end (the
        instance trims a type before it compares one), or holding a
        character it cannot store; and so is a link of a record to itself,
        which it refuses.

        **Both ends are found by the lookup**, so each must be one record
        of the project: several assets of either are refused before
        anything is written (D7). Either end may be an asset a person made
        by hand (Q21): a link writes to neither asset, only an edge between
        them. **One edge is one edge**: an edge of this relation already
        listed is not sent again, and a 409, which Dataerai gives to an
        identical edge (measured), is the edge already there, as it is for
        a create whose answer was lost and was sent again. A listing cut
        before the edge would be is no matter, for the same reason.
        """
        who = f"{source!r} to {target!r}"
        _check_link(source, target, relation)
        with self._http.operation():
            ends: list[str] = []
            for name in (source, target):
                asset = self._lookup(name)
                if asset is None:
                    raise ValueError(
                        f"cannot link {who}: there is no record {name!r} in {self.host}. "
                        "A link does not create the record it names. Nothing was written.")
                ends.append(asset["id"])
            source_id, target_id = ends
            edges, _ = self._edges(source, source_id)
            if not _listed(edges, target_id, relation):
                self._relate(who, source_id, target_id, relation)

    def _make_links(self, record: CatalogRecord, source_id: str) -> None:
        """Make the record's links from the asset ``source_id`` it was just written to.

        A record's links are part of the record, so depositing it deposits
        them, as the Kadi backend does: a caller need not make a second call
        to build the provenance chain it already described. Each pair is
        made as ``link`` makes one (each was checked by ``_check_link``
        before anything was sent), within the upsert's operation, the
        record's own lookup not made again: **one edge is one edge**, the
        record's edges listed once and an edge listed already not sent, and
        a 409 the edge already there.

        **A target that is not one record of the project warns, and does
        not cost the deposit**: one not there (the parent of a run is a
        sample's record a person registers, which may not be there yet),
        one several assets hold (D7: a person's to put right), and one gone
        to Trash, or out of the token's sight, between its lookup and the
        link (404). The record is written whole; the warning names it and
        each link not made, and a later deposit makes them, an upsert being
        safe to repeat. **Any other failure fails the upsert**, saying the
        record was written and its links not all made: an instance that
        answers wrongly is not a link that is waiting for its target.
        """
        identifier = record.identifier
        wanted = list(dict.fromkeys((relation, target) for relation, target in record.links))
        edges: list[Edge] | None = None
        missed: list[str] = []
        failure: DataeraiError | None = None
        try:
            for relation, target in wanted:
                why: str | None = None
                found: dict[str, Any] | None = None
                try:
                    found = self._lookup(target)
                except SeveralAssets as exc:
                    why = _several(target, exc.ids, exc.more)
                except NotOneRecord as exc:
                    why = (f"the asset {', '.join(exc.ids)} titled {target!r} names another "
                           "record in its metadata")
                if found is None:
                    missed.append(f"{target!r} as {relation!r} ("
                                  + (why or f"there is no record {target!r}") + ")")
                    continue
                if edges is None:
                    edges, _ = self._edges(identifier, source_id)
                if _listed(edges, found["id"], relation):
                    continue
                try:
                    self._relate(f"{identifier!r} to {target!r}", source_id, found["id"],
                                 relation)
                except ValueError:
                    missed.append(f"{target!r} as {relation!r} (it went to Trash, or out of "
                                  "this token's sight, after it was found: the instance "
                                  "answered 404)")
        except DataeraiError as exc:
            failure = DataeraiError(
                f"wrote the record {identifier!r}, and then could not make all of its "
                f"links: {exc} Deposit it again to finish; what is made already is not "
                "made twice.", status=exc.status, detail=exc.detail, fields=exc.fields)
        if failure is not None:
            raise failure
        if missed:
            warnings.warn(
                shown(f"deposited {identifier!r} but did not link it to "
                      + "; ".join(missed[:10]) + ("; ..." if len(missed) > 10 else "")
                      + f" in {self.host}. The record is written; deposit it again once "
                      "each target is one record of the project, and the link is made "
                      "then.", 4000),
                RuntimeWarning, stacklevel=3,
            )

    def _relate(self, who: str, source_id: str, target_id: str, relation: str) -> None:
        """``POST /api/assets/<source>/relationships/``: the edge, believed only as the one asked for."""
        path = f"/api/assets/{source_id}/relationships/"
        what = f"POST {path} for the link of {who}"
        answer: Answer | None = None
        try:
            answer = self._send("POST", path, body={"to_asset_id": target_id, "type": relation})
        except DataeraiError as exc:
            if exc.status != 409:
                raise
        if answer is None:
            # Measured: 409 "An identical relationship already exists." The
            # edge is there, which is what was asked for.
            return
        if answer.status == 404:
            raise ValueError(
                f"cannot link {who}: {self.host} answered 404 to {what}, one end having "
                "gone to Trash, or out of this token's sight, since it was found. "
                "Nothing was written.")
        body = answer.body
        other = body.get("related_asset") if isinstance(body, dict) else None
        if not (answer.status in (200, 201) and isinstance(other, dict)
                and isinstance(other.get("id"), str) and other["id"].lower() == target_id
                and body.get("direction") == "outgoing" and body.get("type") == relation):
            raise _not_documented(
                self.host, what, "not the outgoing edge asked for, of that type to that asset")

    def relations(self, identifier: str) -> list[tuple[str, str]]:
        """The record's outgoing links as ``(relation, target)``, each target a record's identifier.

        ``[]`` with nothing sent for what is not an identifier by nimbus's
        policy, as ``get`` gives ``None``; ``[]`` where the lookup finds no
        record. Several assets of the identifier are refused (D7). Each
        target is believed only when the lookup proves it, and a cut
        listing is said to be cut (``_links_of``). Incoming edges are not
        returned: ``relations`` is the read path of ``link``, which writes
        outgoing ones.
        """
        if not is_catalog_identifier(identifier):
            return []
        with self._http.operation():
            asset = self._lookup(identifier)
            if asset is None:
                return []
            return self._links_of(identifier, asset["id"])

    def attach(self, identifier: str, path: str, *, external: bool = False) -> None:
        """Upload the file at ``path`` to the record's content, or reference a payload held elsewhere.

        **Uploading** (``external=False``) is ``_upload``'s: a presigned
        ``PUT`` through a transfer, believed only once the asset's content
        shows the file, then recorded in ``nimbus_payloads`` under the lock.

        ``external=True`` writes an entry of ``nimbus_external_payloads``:
        ``uri``, the path as it was given, and, where it is a file here,
        ``size_bytes`` and ``sha256`` of its bytes. Those are computed here,
        before anything is sent, rather than trusted from a caller: Dataerai
        holds none of the bytes, so that checksum is the only thing that can
        tell later whether the object referenced is still the one recorded.
        Where the path is not a file here (an ``s3://`` address, say) the
        entry is the ``uri`` alone and a warning says no size or checksum
        could be recorded: omitted, never faked. Nothing is fetched, and
        nothing is sent to a content path, a transfer or any storage.

        **Written under the lock** (``_write_metadata``), into the asset's
        metadata as it is: every other key stays as it was. An address
        referenced already, with the same size and checksum, is written
        nothing; one whose bytes changed has its entry replaced. The record
        must exist and be nimbus's (Q21): an attachment does not create the
        record it names.
        """
        if not is_catalog_identifier(identifier):
            raise ValueError(shown(
                f"cannot attach to {identifier!r}: it is not an identifier by nimbus's "
                "policy. Nothing was sent.", 2000))
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"cannot attach to {identifier!r}: the reference is not a "
                             "path or an address. Nothing was sent.")
        if not external:
            self._upload(identifier, path)
            return
        bad = unstorable(path)
        if bad:
            raise ValueError(shown(
                f"cannot attach {path!r} to {identifier!r}: it holds {bad}, which "
                "Dataerai does not store. Nothing was sent.", 2000))
        entry: dict[str, Any] = {"uri": path}
        if os.path.isfile(path):
            entry["size_bytes"], entry["sha256"] = _file_facts(identifier, path)
        else:
            warnings.warn(
                shown(f"the payload {path!r} referenced by {identifier!r} is not a file "
                      "here, so its entry carries the address without a size or "
                      "checksum: none could be recorded, and nothing will be able to "
                      "verify that object later.", 2000),
                RuntimeWarning, stacklevel=2,
            )

        def composed(held: dict[str, Any]) -> dict[str, Any] | None:
            why = None
            try:
                entries = external_entries(held["metadata"])
            except UnreadableAsset as exc:
                why = str(exc)
            if why is not None:
                raise DataeraiError(
                    f"the asset {held['id']} of {identifier!r} is {why}. nimbus will not "
                    "write over it; a person must put it right in Dataerai. Nothing "
                    "was written.")
            new = with_reference(entries, entry)
            return None if new is None else dict(held["metadata"], **{EXTERNAL_KEY: new})

        with self._http.operation():
            asset = self._lookup(identifier)
            if asset is None:
                raise ValueError(
                    f"cannot attach to {identifier!r}: no such record in {self.host}. An "
                    "attachment does not create the record it names. Nothing was written.")
            self._write_metadata(identifier, asset, composed)

    # --- uploading a payload ------------------------------------------------------

    def _upload(self, identifier: str, path: str, *, daemon_only: bool = False) -> None:
        """Upload the file at ``path`` to the record's content by a presigned ``PUT``, and record it.

        ``daemon_only`` is the first-contact check's (``dataerai_check``): the
        file goes through Dataerai's daemon whatever its size, and where the
        daemon cannot be used the upload fails, saying why, rather than going
        by ``PUT``. It is how the check shows that the way a large file will
        go works, with a file small enough to cost nothing.

        REQ-0001's "How an upload goes", in its steps:

        1. **Before anything is sent**, the file is read once and hashed:
           its name, its size and its SHA-256 are what is declared, and
           what the bytes sent are held to.
        2. **The record is found** by the lookup, and must be nimbus's
           (Q21): an attachment does not create the record it names, and is
           never made to an asset a person made.
        3. **An unchanged file is not uploaded again**: where the current
           version is ``available`` and lists the file with its size and
           ``sha256:<hex>``, or the checksum its ``nimbus_payloads`` entry
           ties to that SHA-256, nothing is sent but its entry, where that
           is not as it should be.
        4. **A file at or above ``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES``
           goes through Dataerai's daemon where it can be used**
           (``_through_daemon``), and the steps below are not taken. Where
           it cannot, a warning says why, and the file goes on by them,
           whatever its size (Q18).
        5. **An unfinished version is cleared only where it is provably
           dead** (``_clear_dead_versions``): before a declaration that
           names a base, which any version left ``uploading`` blocks.
        6. **Declared** at ``POST /api/assets/<id>/content/`` with its size
           and ``checksum`` ``sha256:<hex>``, which is what makes the
           instance check the bytes it receives and list the checksum
           (measured: a declaration without it is never verified, first
           live report of 2026-12-08, item 9), and with ``base_content_id``
           the current version where it is ``available``, which keeps that
           version's other files (measured, same item).
        7. **A transfer** at ``POST /api/transfers/``, asking for
           ``s3-presigned``. Of its answer nimbus keeps the transfer's ID
           and the file's address; the storage credentials it also carries
           are never read (REQ-0001, "Uploads"). A file the instance marks
           ``already_present`` is not sent.
        8. **One ``PUT``** to that address (``DataeraiHttp.put_payload``),
           outside the operation's time: the bytes of a payload on their way
           are not the instance's delay.
        9. **Completed**, with ``{}``. Measured, a completion the instance
           refuses is a 200 whose transfer is ``failed``; one answered 409
           was completed already (its answer lost and sent again) or ended
           otherwise, and which is for the content to say.
        10. **Believed only when the asset's content shows it**: its current
            version is the one declared, ``available``, and lists the file
            with the size and the checksum declared (``_verify``).
        11. **Recorded**: the file's entry in ``nimbus_payloads``, written
            under the metadata lock over the asset as read after the upload,
            which moved its ``updated_at`` (measured, second live report,
            section C).

        **A transfer of nimbus's own that fails is aborted at once**, so no
        version it made is left ``uploading`` to block the next declaration
        that names a base (``_abort_and_raise``); and nothing is ever sent to
        an address once its transfer is completed, aborted or failed, since
        the storage would still take it and overwrite a finished file
        (measured).
        """
        name, source = _payload_name(identifier, path)
        size, sha = _file_facts(identifier, path)
        entry = {"filename": name, "size_bytes": size, "sha256": sha, "source": source}
        with self._http.operation():
            asset = self._lookup(identifier)
            if asset is None:
                raise ValueError(
                    f"cannot attach to {identifier!r}: no such record in {self.host}. An "
                    "attachment does not create the record it names. Nothing was written.")
            self._refuse_unowned(identifier, asset)
            if "current_content" not in asset:
                asset = self._read_again(identifier, asset["id"])
            asset_id = asset["id"]
            entries = self._payloads_of(identifier, asset)
            current = self._content_of(identifier, asset)
            available = current is not None and current["status"] == "available"
            listed = self._listed_file(identifier, current, name) if available else None
            if (listed is not None and listed.get("size") == size
                    and listed.get("checksum") in unchanged_checksums(entries, name, sha)):
                self._record_payload(identifier, asset, dict(entry, checksum=listed["checksum"]),
                                     uploaded=False)
                return
            base = current["id"] if available else None
        if (daemon_only or size >= self._config.daemon_min_bytes) and self._through_daemon(
                identifier, asset_id, current if available else None, entries, entry,
                required=daemon_only):
            return
        declared_at = time.monotonic()
        content_id, transfer_id, address = self._begin_upload(
            identifier, asset_id, name, size, sha, base)
        if address is not None:
            failure: Exception | None = None
            try:
                self._http.put_payload(address, path, size, sha)
            except StorageFailed as exc:
                failure = _storage_refusal(exc, identifier, name)
            except (DataeraiError, ValueError) as exc:
                failure = exc
            if failure is not None:
                self._abort_and_raise(transfer_id, failure)
        outlived = time.monotonic() - declared_at > DEAD_AFTER_S
        failure = None
        try:
            with self._http.operation():
                settled = self._complete(identifier, transfer_id, name)
                held = self._read_again(identifier, asset_id)
                checksum: str | None = None
                unshown: DataeraiError | None = None
                try:
                    checksum = self._verify(identifier, held, content_id, name, size, sha)
                except DataeraiError as exc:
                    unshown = exc
                if unshown is not None:
                    if settled:
                        raise unshown
                    self._abort_and_raise(transfer_id, unshown)
                self._record_payload(identifier, held, dict(entry, checksum=checksum),
                                     uploaded=True)
        except DataeraiError as exc:
            if not outlived:
                raise
            failure = DataeraiError(
                f"{exc} The upload of {name!r} took longer than {DEAD_AFTER_S} s from its "
                "declaration, and a version that old is one another deposit of this record "
                "may clear as dead, which would explain this. A file this slow to send by "
                "one PUT is better sent through Dataerai's daemon (pip install "
                "nimbus[dataerai]).", status=exc.status, detail=exc.detail, code=exc.code)
        if failure is not None:
            raise failure

    def _begin_upload(self, identifier: str, asset_id: str, name: str, size: int, sha: str,
                      base: str | None) -> tuple[str, str, StorageAddress | None]:
        """Declare the file's version and ask for its transfer: the version's ID, the transfer's, and the address.

        Steps 5 to 7 of ``_upload``, in one operation, and **nothing they
        make is left behind where they do not both succeed.** A declaration
        makes a version each time the instance takes it, and a version left
        ``uploading`` blocks every later upload that keeps the record's
        other files, for the hour until nimbus may clear it as dead. So:

        * the declaration and the transfer request are each sent **once**
          (``resend=False``): where no answer comes they are not sent again
          as they are, which would make a second version beside the first;
        * **a version nimbus holds the ID of and cannot finish is removed at
          once** (``DELETE .../content/<cid>/``): the transfer request was
          refused, went unanswered, or was answered with no transfer;
        * **a declaration whose answer never came is looked for and
          removed** (``_remove_unanswered``), since its ID was never read.
          **It is looked for after a wait, and again later**: a request
          whose answer was lost may still be on its way, and the instance
          then makes its version after nimbus has looked and found none
          (reproduced in review, 2026-12-10). So nimbus waits as before any
          second try and then looks; and once a later declaration has
          succeeded, or the upload is given up, it looks once more and
          removes a version of this file that is not the one just declared;
        * **a version that may be this declaration's and cannot be shown to
          be** (the instance gave no ``Date``, or the version no
          ``created_at`` nimbus can read) is left alone, and then nothing is
          tried again: the failure says a version may be left;
        * and only then, where the request went unanswered and what it may
          have made is known to be gone, the two are tried again from the
          start, ``MAX_ATTEMPTS`` times at most, with the waits of any
          request between. Any other failure is raised, saying what was
          removed or what may be left.

        The removal is an operation of its own, since the one that failed
        may have spent its time. A transfer that was made and then failed is
        aborted by whatever found it so (``_abort_and_raise``), which fails
        its version, and nothing more is removed here.
        """
        #: When the first declaration whose answer never came was sent: every
        #: version one of them may have made is no older than this.
        lost_since: float | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            left: _VersionLeft | None = None
            refusal: DataeraiError | None = None
            begun: tuple[str, str, StorageAddress | None] | None = None
            try:
                with self._http.operation():
                    if base is not None and attempt == 1:
                        self._clear_dead_versions(identifier, asset_id, name)
                    content_id = self._declare(identifier, asset_id, name, size, sha, base)
                    transfer_id, address = self._transfer(identifier, content_id, name, size, sha)
                    begun = (content_id, transfer_id, address)
            except _VersionLeft as exc:
                left = exc
            except DataeraiError as exc:
                refusal = exc
            if begun is not None:
                if lost_since is not None:
                    # An earlier declaration went unanswered and was not
                    # found: it may have arrived since. Looked for again
                    # now that this one is made, and removed where found.
                    clean, note = self._remove_left(identifier, asset_id, name, size, sha, None,
                                                    lost_since, keep=begun[0])
                    if not clean:
                        warnings.warn(
                            f"uploading {name!r} to {identifier!r}: an earlier declaration "
                            f"of it went unanswered.{note}", RuntimeWarning, stacklevel=4)
                return begun
            if refusal is not None:
                # Refused outright, with nothing made by this try. Where an
                # earlier declaration went unanswered, the refusal may be of
                # the version that one made after nimbus looked (a 409: a
                # pending version): it is looked for once more.
                if lost_since is None:
                    raise refusal
                clean, late = self._remove_left(identifier, asset_id, name, size, sha, None,
                                                lost_since)
                if (clean and late != _NONE_LISTED and refusal.status == 409
                        and attempt < MAX_ATTEMPTS):
                    # It was that version which was in the way, and it is
                    # gone: the declaration is made again.
                    self._http.pause(attempt)
                    continue
                raise DataeraiError(
                    f"{refusal}{'' if late == _NONE_LISTED else late}", status=refusal.status,
                    detail=refusal.detail, fields=refusal.fields, code=refusal.code)
            assert left is not None
            failure = left.failure
            unanswered = left.content_id is None
            if unanswered:
                if lost_since is None:
                    lost_since = left.sent_at
                # Before looking: what was sent may still be arriving.
                self._http.pause(attempt)
            removed, note = self._remove_left(
                identifier, asset_id, name, size, sha, left.content_id,
                lost_since if lost_since is not None else left.sent_at)
            if isinstance(failure, Unanswered) and removed and attempt < MAX_ATTEMPTS:
                if not unanswered:
                    self._http.pause(attempt)
                continue
            if lost_since is not None and not unanswered and removed:
                # Given up for another reason, after a declaration went
                # unanswered earlier: that one is looked for once more.
                _, late = self._remove_left(identifier, asset_id, name, size, sha, None,
                                            lost_since)
                if late != _NONE_LISTED:
                    note += late
            raise DataeraiError(f"{failure}{note}", status=failure.status,
                                detail=failure.detail, code=failure.code)
        raise AssertionError("unreachable")  # pragma: no cover

    def _remove_left(self, identifier: str, asset_id: str, name: str, size: int, sha: str,
                     content_id: str | None, since: float, *,
                     keep: str | None = None) -> tuple[bool, str]:
        """Remove the version a failed declaration or transfer request left; whether nothing is left, and what to say of it.

        ``content_id`` is the version declared, where its ID was read;
        ``None`` where the declaration itself went unanswered, and the
        version is then looked for among those made since ``since``, the
        moment that declaration was sent (``_remove_unanswered``), ``keep``
        left out of it. In an operation of its own. Never raises: where the
        removal fails, that is said, with when nimbus will clear the version
        otherwise. **``False`` too where a version that may be the
        declaration's is listed and cannot be shown to be**: nothing is
        then tried again.
        """
        refused: Exception | None = None
        removed: list[str] = []
        unknown: list[str] = []
        try:
            with self._http.operation():
                if content_id is not None:
                    self._remove_dead_version(identifier, asset_id, content_id)
                    removed = [content_id]
                else:
                    removed, unknown = self._remove_unanswered(
                        identifier, asset_id, name, size, sha, since, keep)
        except RuntimeError as exc:  # a DataeraiError, or no token to be had
            refused = exc
        if refused is not None:
            which = (f"The content version {content_id} declared for {name!r}"
                     if content_id is not None else
                     f"A content version that request may have made for {name!r}")
            return False, (
                f" {which} could not be removed ({refused}) and {_MAY_BE_LEFT_WORDS}: "
                "it blocks an upload to this record that keeps its other files until it "
                f"is removed, which nimbus does once it is more than {DEAD_AFTER_S} s old.")
        if content_id is not None:
            return True, (f" The content version {content_id} declared for {name!r} was "
                          "removed at once, so nothing is left unfinished.")
        said = ""
        if removed:
            said = (f" The instance had made the content version {', '.join(removed)} "
                    "of it all the same, which nimbus removed")
        if unknown:
            return False, (
                (said + "." if said else "")
                + f"{_MAY_BE_LEFT} the instance lists the unfinished content version "
                f"{', '.join(unknown)} of {name!r}, with the size and checksum declared, and "
                "gave nimbus no time to tell whether this request made it (no Date on its "
                "answer, or no created_at nimbus can read on the version). nimbus left it "
                "alone and did not try again: it blocks an upload to this record that keeps "
                "its other files until it is finished or removed, which nimbus does once it "
                f"can show it is more than {DEAD_AFTER_S} s old.")
        if removed:
            return True, said + ", so nothing is left unfinished."
        return True, _NONE_LISTED

    def _remove_unanswered(self, identifier: str, asset_id: str, name: str, size: int,
                           sha: str, since: float,
                           keep: str | None = None) -> tuple[list[str], list[str]]:
        """Remove each version a declaration whose answer never came made; their IDs, and those it may have made.

        The declaration's ID was never read, so the version is known by what
        was declared: ``uploading``, listing ``name`` with the size and the
        ``sha256:`` checksum declared, **and created no earlier than the
        declaration was sent** (``since``, on this PC's monotonic clock),
        reckoned on the instance's own clock: its ``Date`` against the
        version's ``created_at``, as ``_clear_dead_versions`` reads an age.
        ``Date`` is the instance's time cut to its whole second, so the
        version's age by it is at most the time since the send, and more
        than minus one second (``DATE_GRAIN_S``): nothing is allowed on
        the old side beyond that. A version declared **a second or more**
        before nimbus sent its own, were it of the very same file, is another
        process's and is left. ``keep``, a version nimbus has declared since
        and holds the ID of, is never taken.

        What cannot be told apart is this: another process that declared
        the same bytes under the same name for the same record **after**
        nimbus sent its declaration and before it looked, or **less than a
        second before** it sent it, which the grain of ``Date`` does not
        tell from after. That one is taken for nimbus's; its upload then
        fails and is made again, which costs less than a record blocked for
        an hour.

        **A matching version whose age cannot be read** (no ``Date``, or a
        ``created_at`` that is no time) is neither: it is left alone and
        returned in the second list, so the caller does not say nothing is
        left.
        """
        path = f"/api/assets/{asset_id}/content/"
        what = f"GET {path} for {identifier!r}"
        answer = self._send("GET", path)
        if answer.status == 404:
            return [], []
        if not isinstance(answer.body, list) or len(answer.body) > MAX_ITEMS:
            raise _not_documented(self.host, what, "not a list of at most "
                                  f"{MAX_ITEMS} content versions")
        now = _http_date(answer.header("Date"))
        elapsed = time.monotonic() - since
        declared = f"sha256:{sha}"
        mine: list[str] = []
        unknown: list[str] = []
        for item in answer.body:
            if not (isinstance(item, dict) and isinstance(item.get("id"), str)
                    and _UUID_RE.fullmatch(item["id"]) and item.get("status") == "uploading"):
                continue
            if keep is not None and item["id"].lower() == keep.lower():
                continue
            files = item.get("files")
            if not (isinstance(files, list) and any(
                    isinstance(f, dict) and f.get("filename") == name
                    and f.get("size") == size and f.get("checksum") == declared
                    for f in files)):
                continue
            created = _stamp(item.get("created_at"))
            if now is None or created is None:
                unknown.append(item["id"].lower())
                continue
            age = (now - created).total_seconds()
            if -DATE_GRAIN_S < age <= elapsed:
                mine.append(item["id"].lower())
        for version in mine:
            self._remove_dead_version(identifier, asset_id, version)
        return mine, unknown

    # --- uploading through Dataerai's daemon ----------------------------------------

    def _through_daemon(self, identifier: str, asset_id: str, current: dict[str, Any] | None,
                        entries: list[dict[str, Any]], entry: dict[str, Any], *,
                        required: bool = False) -> bool:
        """Upload the file of ``entry`` through Dataerai's daemon, and record it; ``False`` where the daemon is not used.

        REQ-0001's "Through the daemon" (D10, Q18 to Q20). Measured, a
        daemon upload makes a new content version that holds only the files
        of that call, each listed with a ``blake3:`` checksum the
        repository agent verified (second live report of 2026-12-08,
        D.11e to D.12d). So:

        * **The daemon must be usable** (``dataerai_daemon.reach``): the
          SDK imports, the daemon is reached or started, and it is signed
          in to this host as the user of nimbus's token. nimbus gives it
          nothing of its own.
        * **The call carries every other file of the current version**,
          each read again from the ``source`` its ``nimbus_payloads`` entry
          records, once its size and SHA-256 are shown to be the entry's
          (``_resendable``), so the record keeps its other files. Where one
          cannot be sent again, the daemon is not used for this file (Q19).
        * **A ``paused`` or ``failed`` transfer of one of these files** that
          the daemon holds is cancelled first, which removes its version
          (Q20).

        Where the daemon is not used, a warning says why, and ``False``
        sends the file by presigned ``PUT``, whatever its size; without the
        ``dataerai`` extra there is nothing to warn of. With ``required``
        (the first-contact check) it raises instead, saying why, and nothing
        of the file is sent.

        **Once the daemon is asked to upload, the file is never sent
        another way**: a refusal, a stall or a daemon that stops answering
        fails the attach (``dataerai_daemon.Daemon.upload``). An upload is
        believed only when the asset's content shows it, as a presigned one
        is: its current version is the one the daemon names, ``available``,
        listing each file with its size (``_verify``); and each file is
        hashed again, so bytes that changed on disk while the daemon read
        them are not recorded as the ones hashed before. Then every file's
        entry is written in ``nimbus_payloads`` by one write under the lock,
        each with the checksum the content lists for it.
        """
        name = entry["filename"]

        def not_used(why: str) -> bool:
            if required:
                raise DataeraiError(
                    f"{name!r} of {identifier!r} did not go through Dataerai's daemon: {why}. "
                    "Nothing of it was sent.")
            warnings.warn(shown(
                f"{name!r} of {identifier!r}, {entry['size_bytes']} bytes, is at or above "
                f"{DATAERAI_DAEMON_MIN_BYTES_ENV_VAR} and did not go through Dataerai's daemon: "
                f"{why}. It goes by one presigned PUT instead, which the storage may refuse "
                "for its size.", 2000), RuntimeWarning, stacklevel=4)
            return False

        if self._person is not None:
            # The person's own daemon: started with their store, on a socket
            # in it, and used only where it says it is the bound account.
            person = self._person
            reached = dataerai_daemon.reach(self._config.host, lambda: person.user_id,
                                            personal=person)
        else:
            reached = dataerai_daemon.reach(self._config.host, lambda: self.instance().me().id)
        if reached.daemon is None:
            if reached.why_not is None and not required:
                return False
            return not_used(reached.why_not or (
                f"the dataerai extra is not installed (pip install 'nimbus[dataerai]'), "
                f"which brings {dataerai_daemon.DAEMON_DISTRIBUTION} and Dataerai's SDK"))
        daemon = reached.daemon
        failure: DataeraiError | None = None
        try:
            others, why = self._resendable(identifier, current, entries, name)
            if why is not None:
                return not_used(why)
            files = [dict(entry), *others]
            paths = [f["source"] for f in files]
            held, why = daemon.clear_stuck(paths)
            if why is not None:
                return not_used(why)
            before = self._versions_before(identifier, asset_id, current, name)
            content_id = ""
            try:
                content_id = daemon.upload(asset_id, paths, held)
            except dataerai_daemon.DaemonFailed as exc:
                failure = DataeraiError(
                    f"could not upload {name!r} to {identifier!r} through Dataerai's daemon: "
                    f"{exc} The upload is not recorded.", code=exc.code)
        finally:
            daemon.close()
        if failure is not None:
            raise failure
        with self._http.operation():
            asset = self._read_again(identifier, asset_id)
            for f in files:
                f["checksum"] = self._verify(identifier, asset, content_id, f["filename"],
                                             f["size_bytes"], f["sha256"], any_checksum=True)
            self._warn_of_versions_between(identifier, asset_id, before, content_id, name)
        for f in files:
            if _file_facts(identifier, f["source"]) != (f["size_bytes"], f["sha256"]):
                raise DataeraiError(
                    f"the file {f['filename']!r} at {f['source']!r} changed on disk while "
                    f"Dataerai's daemon uploaded it to {identifier!r}, so which bytes the "
                    "content now holds is not known. nimbus records nothing of the upload; "
                    "attach it again once the file is still.")
        with self._http.operation():
            self._record_payloads(identifier, asset, files, uploaded=True)
        return True

    def _version_ids(self, identifier: str, asset_id: str) -> set[str]:
        """The IDs of the asset's content versions as listed now (``GET .../content/``), lower case."""
        path = f"/api/assets/{asset_id}/content/"
        what = f"GET {path} for {identifier!r}"
        answer = self._send("GET", path)
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 to {what}: the asset was moved to Trash, or out "
                "of this token's sight, since it was found.", status=404)
        if not isinstance(answer.body, list) or len(answer.body) > MAX_ITEMS:
            raise _not_documented(self.host, what, "not a list of at most "
                                  f"{MAX_ITEMS} content versions")
        return {item["id"].lower() for item in answer.body
                if isinstance(item, dict) and isinstance(item.get("id"), str)
                and _UUID_RE.fullmatch(item["id"])}

    def _versions_before(self, identifier: str, asset_id: str,
                         current: dict[str, Any] | None, name: str) -> set[str]:
        """The asset's content versions just before the daemon is given the files; refused where the current one moved.

        A daemon upload makes a version of the files it is given and no
        others (measured), and those were chosen from the current version
        as it was read. Where another process has made another version
        current since, the files chosen are not that version's, and the
        upload would drop what it added without a word: so the upload is
        not begun, and the attach says to make it again, which reads the
        record afresh. Nothing has been sent.
        """
        with self._http.operation():
            asset = self._read_again(identifier, asset_id)
            now = self._content_of(identifier, asset)
            was = current["id"] if current is not None else None
            is_now = now["id"] if now is not None and now["status"] == "available" else None
            if is_now != was:
                raise DataeraiError(
                    f"the content of {identifier!r} changed while nimbus prepared the upload "
                    f"of {name!r} through Dataerai's daemon: its current version was "
                    f"{was or 'none'} and is now {is_now or 'none'}, so another process "
                    "uploaded to this record meanwhile. A daemon upload keeps only the files "
                    "it is given, and those were chosen from the earlier version. Nothing of "
                    "the file was sent; attach it again.")
            return self._version_ids(identifier, asset_id)

    def _warn_of_versions_between(self, identifier: str, asset_id: str, before: set[str],
                                  content_id: str, name: str) -> None:
        """Warn where a content version other than the daemon's appeared while it uploaded.

        The daemon's version holds the files nimbus gave it and no others,
        so a file another process added in a version of its own meanwhile
        is no longer in the record's current content. The upload is done
        and is recorded; what nimbus can do is say so, naming the version,
        rather than let the file go unseen. Where the versions cannot be
        listed, the warning says that instead: the upload is not failed for
        a check that could not be made.
        """
        unread: str | None = None
        after: set[str] = set()
        try:
            after = self._version_ids(identifier, asset_id)
        except DataeraiError as exc:
            unread = str(exc)
        between = sorted(after - before - {content_id})
        if unread is None and not between:
            return
        warnings.warn(shown(
            f"{name!r} was uploaded to {identifier!r} through Dataerai's daemon, and "
            + (f"whether another process uploaded to the record meanwhile could not be "
               f"read ({unread})" if unread is not None else
               f"{len(between)} other content version(s) appeared on the record while it "
               f"did ({', '.join(between[:5])}{', ...' if len(between) > 5 else ''}): "
               "another process uploaded to it meanwhile")
            + ". A daemon upload keeps only the files it is given, so a file that process "
            "added is not in the record's current content: check the record, and attach "
            "that file again.", 2000), RuntimeWarning, stacklevel=5)

    def _resendable(self, identifier: str, current: dict[str, Any] | None,
                    entries: list[dict[str, Any]],
                    name: str) -> tuple[list[dict[str, Any]], str | None]:
        """The current version's other files, as entries to send again with ``name``; or why one cannot be.

        Each must be one nimbus uploaded: its ``nimbus_payloads`` entry gives
        the ``source`` it was read from, its size and its SHA-256, and the
        content lists it as the entry records it. It is then read again from
        that source, and must still be those bytes: a file that is gone, or
        changed, would leave the record or replace a file with other bytes.
        The source is the absolute path nimbus recorded, its name the
        file's; nothing else is read.
        """
        if current is None:
            return [], None
        out: list[dict[str, Any]] = []
        for listed in current["files"]:
            fname = listed.get("filename")
            if fname == name:
                continue
            label = (self._http.shown(fname, 255) if isinstance(fname, str)
                     else "a file with no name")
            mine = [e for e in entries if e.get("filename") == fname]
            held = mine[0] if len(mine) == 1 else {}
            source, size, sha = held.get("source"), held.get("size_bytes"), held.get("sha256")
            keep = (f"a daemon upload keeps only the files it is given, so '{label}' of the "
                    "record's current version would leave it")
            if not (isinstance(source, str) and os.path.isabs(source)
                    and os.path.basename(source) == fname
                    and isinstance(size, int) and not isinstance(size, bool)
                    and isinstance(sha, str) and _SHA256_RE.fullmatch(sha)):
                return [], (f"nimbus has no entry of '{label}' in {PAYLOADS_KEY} that says "
                            f"where it was read from, with its size and SHA-256, so it cannot "
                            f"be sent again with this file; {keep}")
            if listed.get("size") != size or listed.get("checksum") not in (
                    unchanged_checksums(entries, fname, sha)):
                return [], (f"the record's current version lists '{label}' otherwise than its "
                            f"entry in {PAYLOADS_KEY} records it, so the file at its source is "
                            f"not shown to be the one it holds; {keep}")
            if not os.path.isfile(source):
                return [], (f"'{label}' is no longer at {self._http.shown(source, 300)}, where its entry "
                            f"says it was read from (not found), so it cannot be sent again "
                            f"with this file; {keep}")
            facts: tuple[int, str] | None = None
            try:
                facts = _file_facts(identifier, source)
            except ValueError:
                facts = None
            if facts is None:
                return [], (f"'{label}' at {self._http.shown(source, 300)} could not be read, so it cannot "
                            f"be sent again with this file; {keep}")
            if facts != (size, sha):
                return [], (f"'{label}' at {self._http.shown(source, 300)} has changed since it was "
                            "uploaded: its bytes differ from the size and SHA-256 its entry "
                            f"records, so it is not the file the record holds; {keep}")
            out.append({"filename": fname, "size_bytes": size, "sha256": sha,
                        "source": source})
        return out, None

    def _payloads_of(self, identifier: str, asset: dict[str, Any]) -> list[dict[str, Any]]:
        """The asset's ``nimbus_payloads``, or a failure where they are not what nimbus writes."""
        why = None
        try:
            return payload_entries(asset["metadata"])
        except UnreadableAsset as exc:
            why = str(exc)
        raise DataeraiError(
            f"the asset {asset['id']} of {identifier!r} is {why}. nimbus will not upload "
            "to it and then write over that; a person must put it right in Dataerai. "
            "Nothing was written.")

    def _content_of(self, identifier: str, asset: dict[str, Any]) -> dict[str, Any] | None:
        """The asset's ``current_content``, held to its documented shape, its ID made lower case; ``None`` where it has none.

        Measured, the current content is the newest ``available`` version,
        or, where there is none, the newest ``uploading`` one, or ``null``
        (first live report of 2026-12-08, item 9; second, section E).
        """
        what = f"the asset {asset['id']} of {identifier!r}"
        current = asset.get("current_content")
        if current is None:
            return None
        if not (isinstance(current, dict) and isinstance(current.get("id"), str)
                and _UUID_RE.fullmatch(current["id"])):
            raise _not_documented(self.host, what, "a current_content that is not a content "
                                  "version with a UUID for its ID")
        status = current.get("status")
        if not isinstance(status, str) or len(status) > MAX_LABEL_CHARS:
            raise _not_documented(self.host, what, "a current_content whose status is not "
                                  f"text of at most {MAX_LABEL_CHARS} characters")
        files = current.get("files")
        if not (isinstance(files, list) and len(files) <= MAX_ITEMS
                and all(isinstance(f, dict) for f in files)):
            raise _not_documented(self.host, what, "a current_content whose files are not a "
                                  f"list of at most {MAX_ITEMS} objects")
        return dict(current, id=current["id"].lower())

    def _listed_file(self, identifier: str, content: dict[str, Any] | None,
                     name: str) -> dict[str, Any] | None:
        """The entry of ``name`` in a content version's files, or ``None``; one version holds one file of a name."""
        if content is None:
            return None
        mine = [f for f in content["files"] if f.get("filename") == name]
        if len(mine) > 1:
            raise _not_documented(
                self.host, f"the content {content['id']} of {identifier!r}",
                f"a version that lists {name!r} more than once")
        return mine[0] if mine else None

    def _clear_dead_versions(self, identifier: str, asset_id: str, name: str) -> None:
        """Remove each unfinished version of the asset's content that is provably dead; fail, naming the rest.

        Measured: a version left ``uploading`` blocks every declaration that
        names a base, with 409 ``Base must be the current native content
        with no pending version.``, and is removed by
        ``DELETE /api/assets/<id>/content/<cid>/``, 204 (second live report
        of 2026-12-08, section E; transcript E.1g). A declaration that names
        no base is not blocked, so this is asked only before one that does.
        The versions are read from ``GET /api/assets/<id>/content/``, a bare
        array of every version that did not fail (first live report, items
        9.5b and 9.9k).

        **Only what nimbus can show is dead is removed** (Q20): a version
        ``uploading`` whose every file was declared with a ``sha256:``
        checksum, as nimbus declares and Dataerai's daemon does not, and
        created more than ``DEAD_AFTER_S`` before the ``Date`` of the
        answer that listed it. The age is the instance's own: its
        ``created_at`` against its clock, so a control PC whose clock is
        wrong by a day clears nothing early and nothing late. An upload's
        address lives under an hour (measured: ``X-Amz-Expires`` 3539 s,
        first live report, item 9.2), so no ``PUT`` can still reach a
        version that old, and no upload of anyone's can complete it.

        **Any other unfinished version is left alone**, and the attach
        fails, naming each with its age: it may be an upload under way from
        another control PC or from Dataerai's daemon, and removing it would
        break that upload. Where the instance gives no ``Date``, or a
        ``created_at`` nimbus cannot read, the age cannot be shown and
        nothing is removed. A version ``available`` is never removed.
        """
        path = f"/api/assets/{asset_id}/content/"
        what = f"GET {path} for {identifier!r}"
        answer = self._send("GET", path)
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 to {what}: the asset was moved to Trash, or out "
                "of this token's sight, since it was found. Nothing was uploaded.", status=404)
        if not isinstance(answer.body, list) or len(answer.body) > MAX_ITEMS:
            raise _not_documented(self.host, what, "not a list of at most "
                                  f"{MAX_ITEMS} content versions")
        now = _http_date(answer.header("Date"))
        dead: list[str] = []
        alive: list[str] = []
        for item in answer.body:
            if not (isinstance(item, dict) and isinstance(item.get("id"), str)
                    and _UUID_RE.fullmatch(item["id"])):
                raise _not_documented(self.host, what, "a content version that has no UUID "
                                      "for its ID")
            status = item.get("status")
            if not isinstance(status, str) or len(status) > MAX_LABEL_CHARS:
                raise _not_documented(self.host, what, "a content version whose status is "
                                      f"not text of at most {MAX_LABEL_CHARS} characters")
            if status in ("available", "failed"):
                continue
            version = item["id"].lower()
            created = _stamp(item.get("created_at"))
            age = (now - created).total_seconds() if now and created else None
            files = item.get("files")
            ours = (isinstance(files, list) and bool(files) and all(
                isinstance(f, dict) and isinstance(f.get("checksum"), str)
                and f["checksum"].startswith("sha256:") for f in files))
            if status == "uploading" and ours and age is not None and age > DEAD_AFTER_S:
                dead.append(version)
                continue
            said = f"the version {version}, '{self._http.shown(status, MAX_LABEL_CHARS)}', "
            if age is None:
                said += ("of an age nimbus cannot read: the instance gave no Date it could "
                         "read, or no created_at")
            else:
                said += f"created {_age_text(age)} ago by the instance's clock"
            if status != "uploading":
                said += ", in a state nimbus does not clear"
            elif not ours:
                said += (", not declared with a sha256: checksum on every file as nimbus "
                         "declares one (Dataerai's daemon declares otherwise), so nimbus "
                         "cannot show that it is dead: Dataerai's own sweep removes it "
                         "after 24 h where the instance runs it, or a person may cancel "
                         "its transfer or remove it")
            elif age is not None and created is not None:
                due = created + timedelta(seconds=DEAD_AFTER_S)
                said += (f"; nimbus clears it once it is more than {DEAD_AFTER_S} s old, "
                         f"from {due.astimezone(timezone.utc).isoformat()} by the "
                         f"instance's clock, in {_age_text(DEAD_AFTER_S - age)}")
            alive.append(said)
        if alive:
            listed = "; ".join(alive[:3]) + (f"; and {len(alive) - 3} more" if len(alive) > 3
                                              else "")
            raise DataeraiError(
                f"cannot upload {name!r} to {identifier!r}: the asset {asset_id} has "
                f"{len(alive)} unfinished version(s) of its content that nimbus cannot show "
                f"are dead, and Dataerai takes no upload that keeps the record's other "
                f"files while one is: {listed}. An upload to this record is under way, from "
                "another control PC or Dataerai's daemon, or was interrupted and left "
                "unfinished. nimbus removed nothing and uploaded nothing; attach it again "
                "once it is finished or cleared.")
        for version in dead:
            self._remove_dead_version(identifier, asset_id, version)

    def _remove_dead_version(self, identifier: str, asset_id: str, version: str) -> None:
        """``DELETE /api/assets/<id>/content/<cid>/`` of one version shown to be dead; a 404 is one gone already."""
        path = f"/api/assets/{asset_id}/content/{version}/"
        answer = self._send("DELETE", path)
        if answer.status not in (200, 204, 404):
            raise _not_documented(self.host, f"DELETE {path} for {identifier!r}",
                                  f"{answer.status}, where 204 was expected")

    def _declare(self, identifier: str, asset_id: str, name: str, size: int, sha: str,
                 base: str | None) -> str:
        """``POST /api/assets/<id>/content/``: a new version holding the file, on ``base`` where there is one. Its ID.

        Sent once (``resend=False``): each declaration the instance takes is
        one more version. Raises ``_VersionLeft`` where it may have made one
        whose ID was not read, for ``_begin_upload`` to find and remove.
        """
        path = f"/api/assets/{asset_id}/content/"
        what = f"POST {path} for {identifier!r}"
        body: dict[str, Any] = {
            "files": [{"filename": name, "size": size, "checksum": f"sha256:{sha}"}]}
        if base is not None:
            body["base_content_id"] = base
        answer: Answer | None = None
        failure: DataeraiError | None = None
        refused = False
        sent_at = time.monotonic()
        try:
            answer = self._send("POST", path, body=body, resend=False)
        except DataeraiError as exc:
            # A 4xx is the instance saying it made nothing. Anything else (no
            # answer, a 5xx, a 2xx nimbus could not read) may have made a
            # version whose ID was never read.
            refused = exc.status is not None and 400 <= exc.status < 500
            failure = self._content_refusal(exc, identifier, name)
            if exc.status == 409 and base is not None and exc.code != QUOTA_CODE:
                failure = DataeraiError(
                    f"{exc} A version of the content of {identifier!r} was left unfinished "
                    "after nimbus looked, or the current version changed: an upload to "
                    "this record is under way from elsewhere, or was interrupted. Nothing "
                    f"of {name!r} was uploaded; attach it again.", status=409,
                    detail=exc.detail, code=exc.code)
        if failure is not None:
            if refused:
                raise failure
            raise _VersionLeft(failure, None, sent_at)
        assert answer is not None
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} answered 404 to {what}: the asset was moved to Trash, or out "
                "of this token's sight, since it was found. Nothing was uploaded.", status=404)
        content = answer.body
        if not (answer.status in (200, 201) and isinstance(content, dict)
                and isinstance(content.get("id"), str) and _UUID_RE.fullmatch(content["id"])):
            raise _VersionLeft(_not_documented(
                self.host, what, "not a content version with a UUID for its ID"), None, sent_at)
        return content["id"].lower()

    def _transfer(self, identifier: str, content_id: str, name: str, size: int,
                  sha: str) -> tuple[str, StorageAddress | None]:
        """``POST /api/transfers/``: the transfer's ID, and the address to ``PUT`` the file to, ``None`` where the instance holds it already.

        Of the answer nothing else is kept: it also carries the storage's
        credentials (measured), which nimbus does not use, keep or show.
        The address is held to the rules a storage address must meet before
        any of the file is read for it; one that fails them, or an answer
        that gives none, aborts the transfer. Sent once (``resend=False``).
        Where no transfer is had at all (refused, unanswered, or an answer
        that names none) it raises ``_VersionLeft`` with the version
        declared, which ``_begin_upload`` removes at once.
        """
        what = f"POST /api/transfers/ for {identifier!r}"
        answer: Answer | None = None
        failure: DataeraiError | None = None
        try:
            answer = self._send("POST", "/api/transfers/", resend=False, body={
                "content_id": content_id, "type": "upload", "files": [name],
                "file_hashes": [{"path": name, "size": size, "sha256": sha}],
                "supported_protocols": ["s3-presigned"]})
        except DataeraiError as exc:
            failure = self._content_refusal(exc, identifier, name)
        if failure is not None:
            raise _VersionLeft(failure, content_id)
        assert answer is not None
        body = answer.body
        transfer_id = body.get("transfer_id") if isinstance(body, dict) else None
        if not (answer.status in (200, 201) and isinstance(transfer_id, str)
                and _UUID_RE.fullmatch(transfer_id)):
            raise _VersionLeft(_not_documented(
                self.host, what, "not a transfer with a UUID for its ID"), content_id)
        transfer_id = transfer_id.lower()
        files = body.get("files")
        mine = ([f for f in files if isinstance(f, dict) and f.get("filename") == name]
                if isinstance(files, list) else [])
        why: str | None = None
        if len(mine) != 1:
            why = f"{'no entry' if not mine else 'more than one entry'} for {name!r}"
        elif mine[0].get("already_present") is True:
            return transfer_id, None
        elif not isinstance(mine[0].get("put_url"), str):
            why = f"no address to PUT {name!r} to"
        if why is not None:
            self._abort_and_raise(transfer_id, _not_documented(
                self.host, what, f"a transfer with {why}"))
        refused: str | None = None
        try:
            return transfer_id, self._http.storage_address(mine[0]["put_url"])
        except StorageAddressRefused as exc:
            refused = str(exc)
        self._abort_and_raise(transfer_id, DataeraiError(
            f"{self.host} gave an address to upload {name!r} of {identifier!r} to that "
            f"nimbus does not send a file to: {refused}. Nothing of the file was sent."))
        raise AssertionError("unreachable")  # pragma: no cover

    def _content_refusal(self, exc: DataeraiError, identifier: str, name: str) -> DataeraiError:
        """A refusal of a declaration or a transfer, said for what it is where that is known."""
        if exc.code == QUOTA_CODE:
            return DataeraiError(
                f"{exc} The project's storage quota in Dataerai has no room for {name!r} "
                f"({QUOTA_CODE}); an administrator must free or grant quota. Nothing of "
                f"{identifier!r} was uploaded.", status=exc.status, detail=exc.detail,
                code=exc.code)
        if exc.status == 403 and not refused_for_the_account(exc):
            return DataeraiError(
                f"{exc} The token's user may not upload content to {identifier!r}: the "
                "collection role that lets a user make records does not let them upload "
                "to one; an administrator must grant it. Nothing was uploaded.",
                status=exc.status, detail=exc.detail, code=exc.code)
        if exc.status == 400 and "allocation" in (exc.detail or "").lower():
            # Read in Dataerai's code, not measured: content is stored on the
            # repository its owner's default allocation names, and a project
            # without one is refused at the declaration.
            return DataeraiError(
                f"{exc} The project has no allocation on a repository to store "
                f"{name!r} in; an administrator of the instance must give the project "
                "an allocation. Nothing was uploaded.", status=exc.status,
                detail=exc.detail, code=exc.code)
        return exc

    def _complete(self, identifier: str, transfer_id: str, name: str) -> bool:
        """``POST /api/transfers/<id>/complete/`` with ``{}``. Whether the transfer is settled, completed by this call.

        Returns ``True`` where the instance answered it completed, and
        ``False`` where it answered 409 other than for quota: completed
        already, as a completion whose answer was lost and was sent again
        is (measured, first live report of 2026-12-08, item 9), or ended
        otherwise; the content then says which. Raises where the instance
        refused it, as a 200 whose transfer is ``failed`` (measured), and
        sends nothing more to it; any other failure aborts it.
        """
        path = f"/api/transfers/{transfer_id}/complete/"
        what = f"POST {path} for {identifier!r}"
        answer: Answer | None = None
        failure: DataeraiError | None = None
        try:
            answer = self._send("POST", path, body={})
        except DataeraiError as exc:
            failure = exc
        if failure is not None:
            if failure.code == QUOTA_CODE:
                self._abort_and_raise(transfer_id, DataeraiError(
                    f"{failure} The project's storage quota in Dataerai has no room for "
                    f"{name!r} ({QUOTA_CODE}): quota is charged when an upload is "
                    "completed. An administrator must free or grant quota. The upload is "
                    "not recorded.", status=failure.status, detail=failure.detail,
                    code=failure.code))
            if failure.status == 409:
                return False
            self._abort_and_raise(transfer_id, failure)
        assert answer is not None
        status = answer.body.get("status") if isinstance(answer.body, dict) else None
        if answer.status == 200 and status == "completed":
            return True
        if answer.status == 200 and status == "failed":
            raise DataeraiError(
                f"{self.host} refused the completion of the upload of {name!r} to "
                f"{identifier!r}: it answered 200 to {what} with the transfer failed, "
                "which is how it refuses one: the bytes it received are not those "
                "declared, or none were. Nothing more was sent to that transfer, and "
                "the upload is not recorded; attach it again.", status=200)
        self._abort_and_raise(transfer_id, _not_documented(
            self.host, what, f"{answer.status} with a transfer neither completed nor failed"))
        raise AssertionError("unreachable")  # pragma: no cover

    def _verify(self, identifier: str, held: dict[str, Any], content_id: str, name: str,
                size: int, sha: str, *, any_checksum: bool = False) -> str:
        """The checksum the content lists for the file, **once the asset's content shows the upload**; a failure saying what it shows otherwise.

        A completion answered ``completed`` is the instance's word for the
        transfer; what holds the record is its current content (measured
        as ``current_content``, first live report of 2026-12-08, item 9):
        the version declared, ``available``, listing the file with the size
        declared and the checksum ``sha256:<hex>``, which the instance
        checked against the bytes it received.

        ``any_checksum`` is for a version Dataerai's daemon made: it declares
        its own checksum, ``blake3:``, which nimbus does not compute, and the
        repository agent verified (measured). The file must then be listed
        with the size and with a checksum of that shape, which is returned.
        """
        declared = f"sha256:{sha}"
        current = self._content_of(identifier, held)
        shown_ = self._http.shown
        if current is None:
            found = f"no current content, where the version {content_id} was declared"
        elif current["id"] != content_id:
            found = (f"the version {current['id']} as current, where the version "
                     f"{content_id} was declared")
        elif current["status"] != "available":
            found = (f"the version {content_id} as '{shown_(current['status'], 64)}', "
                     "where 'available' was expected")
        else:
            listed = self._listed_file(identifier, current, name)
            checksum = listed.get("checksum") if listed is not None else None
            if listed is None:
                found = f"no file {name!r} in the version {content_id}"
            elif listed.get("size") != size:
                found = (f"{name!r} of '{shown_(str(listed.get('size')), 40)}' bytes, "
                         f"where {size} were declared")
            elif not isinstance(checksum, str) or not checksum:
                found = (f"{name!r} with no checksum, where "
                         f"{'one' if any_checksum else declared} was declared")
            elif any_checksum:
                if _LISTED_CHECKSUM_RE.fullmatch(checksum):
                    return checksum
                found = (f"{name!r} with the checksum '{shown_(checksum, 120)}', which is not "
                         "an algorithm and a digest in hex")
            elif checksum != declared:
                found = (f"{name!r} with the checksum '{shown_(checksum, 120)}', where "
                         f"{declared} was declared")
            else:
                return checksum
        raise DataeraiError(
            f"the upload of {name!r} to {identifier!r} is not shown by {self.host}: the "
            f"asset {held['id']}'s content shows {found}. nimbus does not believe the "
            "upload and records nothing of it; attach it again.")

    def _record_payload(self, identifier: str, asset: dict[str, Any], entry: dict[str, Any],
                        *, uploaded: bool) -> None:
        """Write the file's entry in ``nimbus_payloads``; see ``_record_payloads``."""
        self._record_payloads(identifier, asset, [entry], uploaded=uploaded)

    def _record_payloads(self, identifier: str, asset: dict[str, Any],
                         new_entries: list[dict[str, Any]], *, uploaded: bool) -> None:
        """Write each file's entry in ``nimbus_payloads`` by one write under the lock, over ``asset`` as read; nothing where they are there already.

        Every other key of the metadata stays as the asset holds it: the
        entry of the file's name is replaced, or added (``with_payload``).
        Where the upload was made and its entry could not be written, the
        failure says so: attaching the file again writes the entry and
        uploads nothing, the content showing the file unchanged.
        """

        def composed(held: dict[str, Any]) -> dict[str, Any] | None:
            entries = self._payloads_of(identifier, held)
            changed = False
            for entry in new_entries:
                new = with_payload(entries, entry)
                if new is not None:
                    entries, changed = new, True
            return dict(held["metadata"], **{PAYLOADS_KEY: entries}) if changed else None

        failure: DataeraiError | None = None
        try:
            self._write_metadata(identifier, asset, composed)
        except DataeraiError as exc:
            if not uploaded:
                raise
            names = ", ".join(repr(e["filename"]) for e in new_entries)
            failure = DataeraiError(
                f"{exc} The file(s) {names} were uploaded to {identifier!r} and the content "
                "shows them; their entries in the record were not written. Attach the file "
                "again to write them: it is not uploaded twice.",
                status=exc.status, detail=exc.detail, code=exc.code)
        if failure is not None:
            raise failure

    def _abort_and_raise(self, transfer_id: str, failure: Exception) -> None:
        """Abort the transfer ``transfer_id`` of nimbus's own, which failed in this process, and raise ``failure``.

        ``POST /api/transfers/<id>/abort/`` fails the transfer and its
        version (measured, first live report of 2026-12-08, item 9), so no
        version nimbus made is left ``uploading``: one left so blocks every
        later declaration that names a base (second live report, section
        E). A 409 is a transfer ended already. Where the abort itself fails,
        ``failure`` says so as well.
        """
        note: str | None = None
        refused: Exception | None = None
        try:
            with self._http.operation():
                self._send("POST", f"/api/transfers/{transfer_id}/abort/")
        except RuntimeError as exc:  # a DataeraiError, or no token to be had
            refused = exc
        if refused is not None and getattr(refused, "status", None) != 409:
            note = (f"The transfer {transfer_id} could not be aborted ({refused}); its "
                    "content version may be left unfinished.")
        if note is None:
            raise failure
        if isinstance(failure, DataeraiError):
            raise DataeraiError(f"{failure} {note}", status=failure.status,
                                detail=failure.detail, code=failure.code)
        raise ValueError(f"{failure} {note}")


class _VersionLeft(Exception):
    """A declaration or a transfer request failed where a version nimbus declared may be left ``uploading``.

    ``failure`` is what to raise of it; ``content_id`` the version, where
    its ID was read, and ``None`` where the declaration itself went
    unanswered. Carried, not raised from, so that what is raised keeps no
    context; ``_begin_upload`` removes the version and raises ``failure``.
    """

    def __init__(self, failure: DataeraiError, content_id: str | None,
                 sent_at: float | None = None):
        super().__init__(type(failure).__name__)
        self.failure = failure
        self.content_id = content_id
        #: When the declaration was sent, on this PC's monotonic clock: no
        #: version it made is older.
        self.sent_at = time.monotonic() if sent_at is None else sent_at


#: The grain of an answer's ``Date``: the instance's time cut to its whole
#: second. A version made in the second the answer was written is, by that
#: ``Date``, up to this long in the future, and no more.
DATE_GRAIN_S = 1.0

#: What ``_remove_left`` says where it found no version to remove, and how a
#: note begins that says one may be left.
_NONE_LISTED = " The instance lists no content version made by it."
_MAY_BE_LEFT_WORDS = "may be left unfinished"
_MAY_BE_LEFT = " A content version may be left unfinished:"

#: The ``code`` of Dataerai's refusal of a write its quota has no room for
#: (measured at a declaration, first live report of 2026-12-08, item 9; read
#: in code at a completion).
QUOTA_CODE = "ERR_QUOTA_EXCEEDED"

#: The longest file name uploaded. Dataerai's names are those of a file
#: system's, which allow 255.
MAX_FILENAME_CHARS = 255


def _payload_name(identifier: str, path: str) -> tuple[str, str]:
    """The file's name, as its content will list it, and its absolute path; or ``ValueError`` before anything is sent.

    The name is the path's last part. It must be one a content version
    takes (measured: no empty part, no ``.`` or ``..``, first live report
    of 2026-12-08, item 9), of at most ``MAX_FILENAME_CHARS``, with no
    character that does not print and none the instance cannot store; and
    the path must be a file here. The absolute path is what the entry
    records as ``source``.
    """
    if not os.path.isfile(path):
        raise ValueError(shown(
            f"cannot attach {path!r} to {identifier!r}: it is not a file here. Nothing "
            "was sent.", 2000))
    name = os.path.basename(path)
    source = os.path.abspath(path)
    if (not name or name in (".", "..") or len(name) > MAX_FILENAME_CHARS
            or not name.isprintable() or unstorable(name) or unstorable(source)):
        raise ValueError(shown(
            f"cannot attach {path!r} to {identifier!r}: its name is not one Dataerai's "
            f"content takes as written (1 to {MAX_FILENAME_CHARS} printable characters "
            "it can store, not . or ..), or its path holds a character Dataerai cannot "
            "store. Nothing was sent.", 2000))
    return name, source


def _storage_refusal(exc: StorageFailed, identifier: str, name: str) -> DataeraiError:
    """The storage's refusal of a file, said for what it is: too large, where it said so."""
    if exc.too_large:
        return DataeraiError(
            f"could not upload {name!r} to {identifier!r}: {exc} The storage refused the "
            "file for its size: one upload is limited by the object store (5 GiB on AWS "
            "S3). The dataerai extra (pip install nimbus[dataerai]) allows larger files, "
            "through Dataerai's daemon.", status=exc.status, code=exc.code)
    return DataeraiError(f"could not upload {name!r} to {identifier!r}: {exc}",
                         status=exc.status, code=exc.code)


#: How old, by the instance's clock, an unfinished version nimbus declared
#: must be before nimbus clears it: an upload's address lives under an hour
#: (measured, ``X-Amz-Expires`` 3539 s), so nothing can still be sending to it.
DEAD_AFTER_S = 3600

#: The longest text of a time nimbus reads from the instance.
_MAX_TIME_CHARS = 64


def _http_date(value: str | None) -> datetime | None:
    """The instance's clock, from an answer's ``Date``; ``None`` where there is none it can read."""
    if not isinstance(value, str) or len(value) > _MAX_TIME_CHARS:
        return None
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    return when if when is not None and when.tzinfo is not None else None


def _stamp(value: object) -> datetime | None:
    """A ``created_at`` the instance gave, with its offset; ``None`` where it is not one."""
    if not isinstance(value, str) or len(value) > _MAX_TIME_CHARS:
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def _age_text(seconds: float) -> str:
    """``seconds`` as a person reads an age: whole seconds, and hours and minutes beside them."""
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes else []) \
        + ([f"{secs} s"] if secs or not (hours or minutes) else [])
    return f"{whole} s ({' '.join(parts)})" if whole >= 60 else f"{whole} s"


def _several(identifier: str, ids: list[str], more: bool) -> str:
    """What a person is told of several assets of one identifier: how many, their IDs, what to do.

    Ten IDs at most are named; a lookup that said more pages follow is
    named as more than a page. **nimbus never chooses between them** (D7):
    which is the record is a person's to say, by renaming or removing the
    others.
    """
    many = f"more than {LOOKUP_LIMIT}" if more else str(len(ids))
    return (f"several assets of the project are titled {identifier!r} ({many}: "
            f"{', '.join(ids[:10])}{', ...' if more or len(ids) > 10 else ''}"
            f"{'; the listing says more pages follow' if more else ''}). nimbus "
            "never chooses between them: a person must rename or remove all but "
            "one in Dataerai.")


def _check_link(source: object, target: object, relation: object) -> None:
    """Raise ``ValueError`` naming both ends, unless Dataerai can carry this link as written.

    Both ends identifiers by nimbus's policy; the relation text, not empty,
    with no white space at either end (the instance trims a type before it
    compares one), at most ``MAX_RELATION_CHARS`` and with no character the
    instance cannot store; and the ends two records, the instance refusing
    an edge of an asset to itself (measured, first live report of
    2026-12-08, item 8). One check for ``link`` and for the links an upsert
    makes, so a record's link is refused before anything is sent exactly
    where ``link`` would refuse it.
    """
    who = f"{source!r} to {target!r}"
    for name in (source, target):
        if not is_catalog_identifier(name):
            raise ValueError(shown(
                f"cannot link {who}: {name!r} is not an identifier by nimbus's "
                "policy. Nothing was sent.", 2000))
    if not isinstance(relation, str) or not relation.strip():
        raise ValueError(shown(f"cannot link {who}: the relation is empty. Nothing was sent.",
                               2000))
    if relation != relation.strip() or len(relation) > MAX_RELATION_CHARS:
        raise ValueError(shown(
            f"cannot link {who} as {relation!r}: a relation has no white space at "
            f"either end and is at most {MAX_RELATION_CHARS} characters, which "
            "Dataerai takes as written. Nothing was sent.", 2000))
    bad = unstorable(relation)
    if bad:
        raise ValueError(shown(
            f"cannot link {who}: the relation holds {bad}, which Dataerai does not "
            "store. Nothing was sent.", 2000))
    if source == target:
        raise ValueError(shown(f"cannot link {who}: a record is not linked to itself. "
                               "Nothing was sent.", 2000))


def _check_links(record: CatalogRecord) -> None:
    """Raise ``ValueError`` naming the record, unless every link it carries can be made as written.

    Before anything is sent, as every other part of a record is checked
    (``dataerai_record.checked``): a link that can never be made is the
    caller's to put right, and finding so after the record was written
    would leave a deposit that looks whole and is not.
    """
    links = record.links
    if not isinstance(links, (list, tuple)) or not all(
            isinstance(pair, (list, tuple)) and len(pair) == 2 for pair in links):
        raise ValueError(f"the record {record.identifier!r}: its links are not a list of "
                         "(relation, target) pairs. Nothing was sent.")
    for relation, target in links:
        _check_link(record.identifier, target, relation)


def _listed(edges: list[Edge], target_id: str, relation: str) -> bool:
    """Whether ``edges`` hold the outgoing edge of ``relation`` to the asset ``target_id``.

    A listed type is compared trimmed, as the instance compares one.
    """
    return any(edge.outgoing and edge.other == target_id and edge.kind.strip() == relation
               for edge in edges)


def _whole(sent: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """The document a write of the record sends: ``sent``, with the keys a write carries taken from ``metadata``."""
    whole = dict(sent)
    for key in CARRIED_KEYS:
        if key in metadata:
            whole[key] = metadata[key]
    # Who deposited: this deposit's block with the asset's depositors kept,
    # or, without personal sign-in, the asset's block as it is.
    deposit = carried_deposit(sent.get(DEPOSIT_KEY), metadata.get(DEPOSIT_KEY))
    if deposit is not None:
        whole[DEPOSIT_KEY] = deposit
    return whole


def _file_facts(identifier: str, path: str) -> tuple[int, str]:
    """The size and SHA-256 of the file at ``path``, from one read of its bytes.

    The size is of the bytes hashed, not the file's size as listed, so the
    two describe the same bytes even where the file is being written. A
    file that is here and cannot be read is refused rather than referenced
    without them: it would be recorded as unverifiable when it is not.
    """
    digest = hashlib.sha256()
    size = 0
    failure: str | None = None
    try:
        with open(path, "rb") as stream:
            while chunk := stream.read(_HASH_CHUNK_BYTES):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        failure = exc.strerror or type(exc).__name__
    if failure is not None:
        raise ValueError(shown(
            f"cannot attach {path!r} to {identifier!r}: it is a file here and could "
            f"not be read ({failure}). Nothing was sent.", 2000))
    return size, digest.hexdigest()
