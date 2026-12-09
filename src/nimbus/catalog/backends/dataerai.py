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

**Built so far: choosing, configuring and reaching the instance.** The five
record operations are not built in this version. Each asks for the token
first, so a missing one is named before anything else, and then refuses,
sending nothing; ``deposit_run`` refuses a Dataerai deposit before it starts.
Neither ever falls back to Kadi.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import CatalogConfig, shown
from ..record import CatalogRecord
from .dataerai_http import DataeraiError, DataeraiHttp
from .dataerai_signin import bearer_token

#: Items asked for per page of a listing. Dataerai allows 1 to 500.
PAGE_LIMIT = 100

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
        if answer.status == 404:
            raise _not_documented(self.host, what, "404 for a listing")
        if not isinstance(answer.body, list):
            raise _not_documented(self.host, what, "not a list")
        if len(answer.body) > PAGE_LIMIT:
            raise _not_documented(
                self.host, what,
                f"a page of {len(answer.body)} items, where at most "
                f"{PAGE_LIMIT} were asked for")
        for name in ("x-has-more", "x-next-cursor", "x-list-truncated"):
            if name in answer.repeated:
                raise _not_documented(
                    self.host, what, f"a page that gives the header "
                    f"{_HEADER_NAMES[name]} more than once")
        if answer.header("X-List-Truncated") not in (None, "false"):
            raise _not_documented(
                self.host, what, "a page marked X-List-Truncated, a cut array, "
                "where a page was asked for")
        more = answer.header("X-Has-More")
        if more not in ("true", "false"):
            raise _not_documented(
                self.host, what, "a page that does not say, as X-Has-More true "
                "or false, whether more follow")
        cursor = answer.header("X-Next-Cursor")
        if more == "false":
            if cursor is not None:
                raise _not_documented(
                    self.host, what, "X-Has-More false, and an X-Next-Cursor all the same")
            return False, None
        if not cursor:
            raise _not_documented(self.host, what, "more pages, and no cursor to them "
                                  "(X-Has-More true without X-Next-Cursor)")
        if len(cursor) > MAX_CURSOR_CHARS or not cursor.isascii() or not cursor.isprintable():
            raise _not_documented(
                self.host, what, f"a cursor that is not up to {MAX_CURSOR_CHARS} "
                "printable ASCII characters")
        if cursor in cursors:
            raise _not_documented(self.host, what, "a cursor that repeats one given before")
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
            "configures and checks the instance (nimbus check-catalog), and "
            "the run's archive stays on disk for a later nimbus deposit."
        )

    def upsert(self, record: CatalogRecord) -> str:
        raise self._not_built("Writing a record")

    def get(self, identifier: str) -> CatalogRecord | None:
        raise self._not_built("Reading a record")

    def link(self, source: str, target: str, relation: str) -> None:
        raise self._not_built("Linking records")

    def relations(self, identifier: str) -> list[tuple[str, str]]:
        raise self._not_built("Reading a record's links")

    def attach(self, identifier: str, path: str, *, external: bool = False) -> None:
        raise self._not_built("Attaching a payload")
