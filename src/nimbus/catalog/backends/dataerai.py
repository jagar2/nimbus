"""The Dataerai backend.

Dataerai is the second catalogue behind the seam in ``base.py``. It assigns
every asset's ID itself, and nimbus sends none (the developer's decision D2
of 2026-12-08): a record is found by its identifier, which is the asset's
title, and Dataerai's ID is never a record's name in nimbus. nimbus speaks to
it over its documented REST API, through ``dataerai_http``; Dataerai's SDK is
imported only to find a stored sign-in (``dataerai_signin``), where its extra
is installed.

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

**Built so far: choosing, configuring and reaching the instance; creating a
record where it belongs, of the type the rule gives it, and reading it
back.** ``upsert`` makes a new record's asset in its sample's collection,
writes nothing where the asset already holds the record, and writes the
asset's type where that is all that differs; writing a record again where
anything else differs, linking, reading links and attaching are not built in
this version. Each of
those asks for the token first, so a missing one is named before anything
else, and then refuses, sending nothing; ``deposit_run`` refuses a Dataerai
deposit before it starts. Neither ever falls back to Kadi.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ...metadata.conventions import is_catalog_identifier
from ..config import (
    DATAERAI_COLLECTION_ENV_VAR,
    DATAERAI_PROJECT_ENV_VAR,
    PAT_ENV_VAR,
    CatalogConfig,
    shown,
)
from ..record import CatalogRecord
from .dataerai_http import (
    Answer,
    DataeraiError,
    DataeraiHttp,
    encode_body,
    refuse_large_body,
)
from .dataerai_record import (
    CARRIED_KEYS,
    ELECTRON_MICROSCOPY_TYPES,
    FALLBACK_TYPE,
    IDENTIFIER_KEY,
    UnreadableAsset,
    asset_type,
    checked,
    differing_paths,
    document,
    nimbus_wrote,
    record_of,
    replaced,
    tags_after,
    written_tags,
)
from .dataerai_signin import bearer_token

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

#: An ID as Dataerai documents every one: a UUID, 36 characters.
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

    def __init__(self, config: CatalogConfig, http: DataeraiHttp | None = None):
        if config.backend != "dataerai":
            raise ValueError(
                f"DataeraiCatalog was given a configuration for '{shown(str(config.backend), 40)}'."
            )
        self._project, self._collection = config.require_dataerai_place()
        self._config = config
        self._http = http if http is not None else DataeraiHttp(config)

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

    def _not_built(self, operation: str) -> NotImplementedError:
        # The token first, so a deployment with none is told so before it is
        # told anything else, exactly as it will be once these are built.
        bearer_token(self._config.host)
        return NotImplementedError(
            f"{operation} in Dataerai is not built in this version of nimbus; "
            f"nothing was sent to {shown(self._config.host, 200)}. This version chooses, "
            "configures and checks the instance (nimbus check-catalog), creates "
            "and reads records, and the run's archive stays on disk for a "
            "later nimbus deposit."
        )

    # --- records ------------------------------------------------------------

    def upsert(self, record: CatalogRecord) -> str:
        """Create the record's asset, where it belongs, or find that the instance holds it already.

        In order, as REQ-0001 states it: the record and the size of the body
        are checked before anything is sent; the lookup; where there is no
        asset, the sample's collection is found or made and one
        ``POST /api/assets/`` carries everything, its answer is compared
        with what was sent and the lookup is made again. Where there is an
        asset that already holds the record, nothing is written: an upsert
        repeated writes nothing.

        **The asset's type goes by the rule** (``dataerai_record.asset_type``),
        and an instance that has not got the nine types of DSS-6870 takes
        the record as ``measurement``, with a warning (Q16); a later upsert,
        once it has them, writes the finer type, which is the one difference
        from what the asset holds that this version writes. **Text the
        instance cannot store** is written with U+FFFD in its place, with a
        warning naming where (Q17).

        **Writing a record again, where the asset holds anything else that
        differs, is not built in this version**: it raises
        ``NotImplementedError``, having written nothing, and the asset is as
        it was. An asset nimbus did not write is never written to (Q21).
        """
        record, changed = replaced(record)
        checked(record)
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
        body = self._create_body(record, sent, self._collection)
        try:
            size = len(encode_body(body))
        except (ValueError, TypeError, RecursionError):
            size = None
        if size is None:
            raise ValueError(f"the record {record.identifier!r} cannot be written as "
                             "strict JSON. Nothing was sent.")
        refuse_large_body(size, f"POST /api/assets/ for the record {record.identifier!r}")
        with self._http.operation():
            asset = self._lookup(record.identifier)
            if asset is None:
                self._create(record, sent, body)
            else:
                self._already_held(record, sent, asset)
        if record.links:
            warnings.warn(
                f"deposited {record.identifier!r} but did not link it to "
                + ", ".join(f"{target!r} ({relation!r})" for relation, target in record.links[:10])
                + ": linking records in Dataerai is not built in this version of nimbus. "
                "Deposit it again once it is.",
                RuntimeWarning, stacklevel=2,
            )
        return record.identifier

    def get(self, identifier: str) -> CatalogRecord | None:
        """The record of ``identifier``, or ``None``. Never by Dataerai's ID.

        Anything that is not an identifier by nimbus's policy is ``None``
        with nothing sent: an ``int``, a ``UUID`` object, a text in upper
        case. A text that is (a UUID in lower case is) is looked for as a
        title, and so never reaches an asset by its ID. ``get`` sends only
        ``GET`` requests: the lookup, and the asset's relationships.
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
              body: Any = None) -> Answer:
        """One request; a refused token is named as one, with what to do about it."""
        failure: DataeraiError | None = None
        try:
            return self._http.request(method, path, query=query, body=body)
        except DataeraiError as exc:
            if exc.status != 401:
                raise
            failure = DataeraiError(
                f"{exc} The token was refused or has expired: set a valid one in "
                f"{PAT_ENV_VAR}, or sign in again with dataerai auth login.",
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
            ids = ", ".join(sorted(found)[:10])
            many = f"more than {LOOKUP_LIMIT}" if more else str(len(found))
            raise DataeraiError(
                f"several assets of the project are titled {identifier!r} ({many}: "
                f"{ids}{', ...' if more or len(found) > 10 else ''}"
                f"{'; the listing says more pages follow' if more else ''}). nimbus "
                "never chooses between them: a person must rename or remove all but "
                "one in Dataerai. Nothing was written.")
        if not found:
            return None
        asset = next(iter(found.values()))
        metadata = asset.get("metadata")
        if not isinstance(metadata, dict):
            raise _not_documented(self.host, what, "an asset whose metadata is not a JSON object")
        if nimbus_wrote(metadata) and metadata[IDENTIFIER_KEY] != identifier:
            raise DataeraiError(
                f"the asset {asset['id']} titled {identifier!r} names another record "
                f"in its {IDENTIFIER_KEY}: its title was changed, or the metadata "
                "was. nimbus will neither read it as this record nor write to it; "
                "a person must put it right in Dataerai.")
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

    def _links_of(self, identifier: str, asset_id: str) -> list[tuple[str, str]]:
        """The record's links, read from the asset's relationships.

        **Reading links is not built in this version**: the listing is
        read and held to its shape, and a warning says how many outgoing
        relationships were not read, so a record is never reported as having
        no provenance without saying so. ``link`` and ``relations`` come
        with it.
        """
        what = f"GET /api/assets/{asset_id}/relationships/ for {identifier!r}"
        answer = self._send("GET", f"/api/assets/{asset_id}/relationships/")
        if answer.status == 404:
            raise DataeraiError(
                f"{self.host} listed the asset {asset_id} of {identifier!r} and then "
                "answered 404 for its relationships: it was moved to Trash or made "
                "invisible meanwhile. Try again.", status=404)
        if not isinstance(answer.body, list):
            raise _not_documented(self.host, what, "not a list")
        outgoing = sum(1 for edge in answer.body
                       if isinstance(edge, dict) and edge.get("direction") == "outgoing")
        if outgoing:
            warnings.warn(
                f"{identifier!r} has {outgoing} outgoing relationship(s) in Dataerai that "
                "were not read: reading a record's links is not built in this version "
                "of nimbus, so the record returned lists none.",
                RuntimeWarning, stacklevel=3,
            )
        return []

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
        sample = record.sample_id
        what = f"POST /api/collections/{self._collection}/folder-tree/"
        failure: DataeraiError | None = None
        try:
            answer = self._send("POST", f"/api/collections/{self._collection}/folder-tree/",
                                body={"paths": [sample]})
        except DataeraiError as exc:
            if exc.status != 403:
                raise
            failure = DataeraiError(
                f"the token may not add a collection under the parent collection "
                f"{self._collection} ({DATAERAI_COLLECTION_ENV_VAR}), where the "
                f"collection of the sample {sample!r} would go: {self.host} answered "
                f"403." + (f" It said: {exc.detail}" if exc.detail else "")
                + " Give the token's user the right to add collections and records "
                f"there, or name another parent in {DATAERAI_COLLECTION_ENV_VAR}. "
                "Nothing was written.", status=403, detail=exc.detail)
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
        mine = [i for i in items if isinstance(i, dict) and i.get("path") == sample]
        if len(mine) != 1:
            raise _not_documented(
                self.host, what, f"{'no item' if not mine else 'more than one item'} "
                f"for the path {sample!r} asked for")
        collection = mine[0].get("collection_id")
        if not isinstance(collection, str) or not _UUID_RE.fullmatch(collection):
            raise _not_documented(self.host, what, "a collection_id that is not a UUID")
        return collection.lower()

    def _create(self, record: CatalogRecord, sent: dict[str, Any],
                body: dict[str, Any]) -> None:
        """Make the record's asset, believe the answer only as the asset asked for, look it up again."""
        identifier = record.identifier
        body = dict(body, collection_id=self._place_of(record))
        what = "POST /api/assets/"
        answer, written_type = self._typed_write("POST", "/api/assets/", body, record)
        asset = self._answered_asset(answer.body, identifier, what)
        if answer.status == 200:
            # Measured: the instance already held an asset of this title,
            # owner and collection, and wrote nothing (first live report of
            # 2026-12-08, item 3.5c). It is that asset that is to hold the
            # record.
            self._already_held(record, sent, asset)
            return
        if answer.status != 201:
            raise _not_documented(self.host, what, f"{answer.status}, where 201 or 200 was expected")
        differ = self._differences(record, sent, asset, written_type)
        if differ:
            raise DataeraiError(
                f"{self.host} does not hold what was sent for {identifier!r}: the asset "
                f"{asset['id']} it made differs in "
                + ", ".join(self._http.shown(p, 120) for p in differ) + ".")
        again = self._lookup(identifier)
        if again is None or again["id"] != asset["id"]:
            raise DataeraiError(
                f"{self.host} made the asset {asset['id']} for {identifier!r}, and the "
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
        whole = dict(sent)
        for key in CARRIED_KEYS:
            if key in metadata:
                whole[key] = metadata[key]
        return found + [f"metadata.{path}" for path in differing_paths(metadata, whole)]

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

    def _retype(self, record: CatalogRecord, asset: dict[str, Any], wanted: str) -> None:
        """Write the asset's type where it is the one thing that differs: one ``PATCH``.

        This is how an asset written as ``FALLBACK_TYPE``, by an instance
        that had not got the nine types, takes the finer type once the
        instance has them (Q16). ``PATCH`` holds no lock (measured, second
        live report of 2026-12-08), and the type is last-write-wins, as
        REQ-0001 states. Where the asset holds the fallback and the instance
        still refuses the finer type, it is left as it is and a warning says
        so. What the answer holds must be that asset, of that type.
        """
        what = f"PATCH /api/assets/{asset['id']}/"
        answer, written = self._typed_write(
            "PATCH", f"/api/assets/{asset['id']}/", {"record_type": wanted}, record,
            again=asset.get("record_type") != FALLBACK_TYPE)
        if answer is None:
            return
        held = self._asset_item(answer.body, what)
        if held["id"] != asset["id"]:
            raise _not_documented(self.host, what, "another asset than the one written to")
        if held.get("record_type") != written:
            raise DataeraiError(
                f"{self.host} does not hold what was sent for {record.identifier!r}: "
                f"the asset {asset['id']} differs in record_type after {what}.")

    def _already_held(self, record: CatalogRecord, sent: dict[str, Any],
                      asset: dict[str, Any]) -> None:
        """Return where ``asset`` holds the record already, or differs only in its type; else raise.

        Where the type is all that differs, it is written (``_retype``).
        Otherwise, where anything differs, it raises having written nothing.
        """
        identifier = record.identifier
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
        wanted = asset_type(record)
        differ = self._differences(record, sent, asset, wanted)
        if differ == ["record_type"]:
            self._retype(record, asset, wanted)
            return
        if differ:
            raise NotImplementedError(
                f"{identifier!r} is held by the asset {asset['id']}, which differs from "
                "this record in "
                + ", ".join(self._http.shown(p, 120) for p in differ)
                + ". Writing a record again is not built in this version of nimbus, "
                "and nothing was written.")

    def link(self, source: str, target: str, relation: str) -> None:
        raise self._not_built("Linking records")

    def relations(self, identifier: str) -> list[tuple[str, str]]:
        raise self._not_built("Reading a record's links")

    def attach(self, identifier: str, path: str, *, external: bool = False) -> None:
        raise self._not_built("Attaching a payload")
