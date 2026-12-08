"""The Dataerai backend.

Dataerai is the second catalogue behind the seam in ``base.py``, and it passes
that module's one-line test: an asset can be created at an ID the client
chooses (``client_asset_id``), with nested metadata, and fetched back by that
ID. nimbus speaks to it over its documented REST API only, through
``dataerai_http``; nothing of Dataerai's is installed or imported.

**Where records go is configured, never guessed.** Every asset nimbus writes is
owned by one project and placed in one collection, each named by UUID in the
environment (``NIMBUS_CATALOG_DATAERAI_PROJECT`` and ``_COLLECTION``). A UUID
survives a rename and cannot be confused between two collections of one title.
``DataeraiInstance`` reads what a token can see, so ``nimbus check-catalog``
can say by name where deposits will land and ``--places`` can list the IDs to
choose from.

**Built so far: choosing, configuring and reaching the instance.** The five
record operations are not built in this version. Each reads the token first,
so a missing one is named before anything else, and then refuses, sending
nothing; ``deposit_run`` refuses a Dataerai deposit before it starts. Neither
ever falls back to Kadi.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..config import CatalogConfig, shown
from ..record import CatalogRecord
from .dataerai_http import MAX_ANSWER_BYTES, DataeraiError, DataeraiHttp

#: Items asked for per page of a listing. Dataerai allows 1 to 500.
PAGE_LIMIT = 100

#: Pages read of one listing before nimbus stops and says so. A listing that
#: never ends is a broken or hostile instance, not a long list of projects.
MAX_PAGES = 100

#: The bytes of one listing, over all its pages, read before nimbus stops and
#: says so. Each page may be ``MAX_ANSWER_BYTES``; a listing of ``MAX_PAGES``
#: such pages would be 3 GiB. An honest listing of ``MAX_PAGES`` full pages
#: is some megabytes; this is ten times that and more.
MAX_LISTING_BYTES = 2 * MAX_ANSWER_BYTES

#: The longest name or title kept of an item. Dataerai documents 255
#: characters; this allows four times that for an instance that counts
#: otherwise, and refuses the rest rather than keeping, at any length, what
#: is shown as 120 characters.
MAX_NAME_CHARS = 1024

#: The longest ``access_scope`` kept. Dataerai documents a few short words.
MAX_LABEL_CHARS = 64

#: An ID as Dataerai documents every one: a UUID, 36 characters.
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


@dataclass(frozen=True)
class Place:
    """A project or a collection: its ID and the name a person knows it by.

    ``owner_project`` is the project that owns a collection, when it is one.
    ``access`` is how the token sees a project (``direct``, ``organization``,
    ``public``), when the instance says.
    """

    id: str
    name: str
    owner_project: str | None = None
    access: str | None = None


def _not_documented(host: str, what: str, why: str) -> DataeraiError:
    return DataeraiError(
        f"the answer of {host} to {what} is not what the API documents: {why}."
    )


class DataeraiInstance:
    """What a token can see of one Dataerai instance. Reads only.

    Each method sends ``GET`` requests and nothing else, checks the answer's
    shape before believing it, and raises ``DataeraiError`` naming what was
    wrong. A 404 is returned as ``None`` where the method says so: the one
    status that means absent.
    """

    def __init__(self, config: CatalogConfig, http: DataeraiHttp | None = None):
        self._config = config
        self._http = http if http is not None else DataeraiHttp(config)

    @property
    def host(self) -> str:
        """The instance, as it may be shown."""
        return self._http.host

    def me(self) -> dict[str, Any]:
        """The user the token signs in as. Raises if the token is refused."""
        answer = self._http.get("/api/me/")
        if answer.status == 404:
            raise _not_documented(self.host, "GET /api/me/", "404, where the signed-in user was expected")
        body = answer.body
        if not isinstance(body, dict) or not isinstance(body.get("id"), str):
            raise _not_documented(self.host, "GET /api/me/", "not a user with an ID")
        return body

    def project(self, project_id: str) -> Place | None:
        """The project of this ID, or ``None`` when it is absent or unseen."""
        return self._item("projects", project_id, "name")

    def collection(self, collection_id: str) -> Place | None:
        """The collection of this ID, or ``None`` when it is absent or unseen."""
        return self._item("collections", collection_id, "title")

    def projects(self) -> list[Place]:
        """Every project the token can see, over every page."""
        what = "GET /api/projects/"
        return self._places(
            (self._place(item, "name", what)
             for item in self._listing("/api/projects/", {"access_scope": "home"})),
            what)

    def collections_of(self, project_id: str) -> list[Place]:
        """Every collection the project owns, over every page.

        Each item must name this project as its owner. The listing is asked
        for by owner, and an instance that answers with another project's
        collection, or a user's own, has not done what was asked; listing it
        as this project's would offer a person a place nobody configured.
        """
        what = "GET /api/collections/"
        query = {"owner_type": "project", "owner_id": project_id}

        def owned() -> Iterator[Place]:
            for item in self._listing("/api/collections/", query):
                place = self._place(item, "title", what)
                if (place.owner_project or "").lower() != project_id.lower():
                    raise _not_documented(
                        self.host, what, "a collection another project, or none, owns")
                yield place

        return self._places(owned(), what)

    # --- reading answers ----------------------------------------------------

    def _item(self, kind: str, item_id: str, name_key: str) -> Place | None:
        path = f"/api/{kind}/{item_id}/"
        answer = self._http.get(path)
        if answer.status == 404:
            return None
        place = self._place(answer.body, name_key, f"GET {path}")
        if place.id.lower() != item_id.lower():
            raise _not_documented(self.host, f"GET {path}", "it describes another ID")
        return place

    def _places(self, places: Iterator[Place], what: str) -> list[Place]:
        """Every place of a listing, refused if one ID is listed twice.

        A listing that repeats an item under a new cursor is not what the API
        documents, and printing one project a hundred times as a hundred
        would tell a person their token sees what it does not.
        """
        seen: set[str] = set()
        kept = []
        for place in places:
            key = place.id.lower()
            if key in seen:
                raise _not_documented(self.host, what, f"the item {place.id} listed twice")
            seen.add(key)
            kept.append(place)
        return kept

    def _place(self, item: Any, name_key: str, what: str) -> Place:
        """One item, **held to what is documented before any of it is kept.**

        The ID and the owner are UUIDs, as Dataerai documents every ID: an
        item whose ID is anything else is refused, and what is kept of it is
        36 characters. The name is at most ``MAX_NAME_CHARS`` and the access
        at most ``MAX_LABEL_CHARS``; longer is refused, saying which bound,
        rather than cut, since cutting is a change made before the text is
        shown, and ``shown`` looks for the token before any change. So a
        listing of ``MAX_PAGES`` pages keeps a few megabytes at most, however
        large its pages were.
        """
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise _not_documented(self.host, what, "an item without an ID")
        if not _UUID_RE.fullmatch(item["id"]):
            raise _not_documented(self.host, what, "an item whose ID is not a UUID")
        name = item.get(name_key)
        if not isinstance(name, str):
            raise _not_documented(self.host, what, f"an item without a {name_key}")
        if len(name) > MAX_NAME_CHARS:
            raise _not_documented(
                self.host, what, f"an item whose {name_key} is longer than the "
                f"{MAX_NAME_CHARS} characters nimbus keeps")
        owner = item.get("owner_project_id")
        if owner is not None and not (isinstance(owner, str) and _UUID_RE.fullmatch(owner)):
            raise _not_documented(self.host, what, "an item whose owner is not a UUID")
        access = item.get("access_scope")
        if isinstance(access, str) and len(access) > MAX_LABEL_CHARS:
            raise _not_documented(
                self.host, what, f"an item whose access_scope is longer than the "
                f"{MAX_LABEL_CHARS} characters nimbus keeps")
        return Place(
            id=item["id"],
            name=name,
            owner_project=owner,
            access=access if isinstance(access, str) else None,
        )

    def _listing(self, path: str, query: dict[str, str]) -> Iterator[Any]:
        """Every item of a paged listing, following ``X-Next-Cursor``.

        Always asked for with ``limit``, which is what makes Dataerai page
        rather than answer one array that a deployment may cut. A page that
        says there is more and gives no cursor, a cursor that repeats, and more
        than ``MAX_PAGES`` pages are each a failure, never a short list.

        **A page is held to what was asked, and a listing as a whole.**
        ``PAGE_LIMIT`` items at most a page, ``MAX_PAGES`` pages, and
        ``MAX_LISTING_BYTES`` over all of them; ``_place`` bounds what is kept
        of each item. Bounding only the count would let pages of the items
        asked for, each as large as an answer may be, cost gigabytes.
        ``X-Has-More`` is required and is ``true`` or ``false``; a page
        without it, with anything else (two values given as two headers
        among them), or marked ``X-List-Truncated`` (the cut array a paged
        request is never given) is a failure, so that a header the instance
        bent cannot end a listing short in silence.
        """
        cursor: str | None = None
        seen: set[str] = set()
        what = f"GET {path}"
        read = 0
        for _ in range(MAX_PAGES):
            page_query = dict(query, limit=str(PAGE_LIMIT))
            if cursor is not None:
                page_query["cursor"] = cursor
            answer = self._http.get(path, page_query)
            if answer.status == 404:
                raise _not_documented(self.host, what, "404 for a listing")
            read += answer.size
            if read > MAX_LISTING_BYTES:
                raise DataeraiError(
                    f"{self.host} listed more than {MAX_LISTING_BYTES} bytes for "
                    f"{what}, the most nimbus reads of one listing; nimbus "
                    "stopped reading.")
            if not isinstance(answer.body, list):
                raise _not_documented(self.host, what, "not a list")
            if len(answer.body) > PAGE_LIMIT:
                raise _not_documented(
                    self.host, what,
                    f"a page of {len(answer.body)} items, where at most "
                    f"{PAGE_LIMIT} were asked for")
            if (answer.header("X-List-Truncated") or "").strip().lower() == "true":
                raise _not_documented(self.host, what, "a cut array, where a page was asked for")
            more = (answer.header("X-Has-More") or "").strip().lower()
            if more not in ("true", "false"):
                raise _not_documented(
                    self.host, what, "a page that does not say, as X-Has-More "
                    "true or false, whether more follow")
            yield from answer.body
            if more == "false":
                return
            cursor = answer.header("X-Next-Cursor")
            if not cursor:
                raise _not_documented(self.host, what, "more pages, and no cursor to them")
            if cursor in seen:
                raise _not_documented(self.host, what, "a cursor that repeats")
            seen.add(cursor)
        raise DataeraiError(
            f"{self.host} listed more than {MAX_PAGES} pages for {what}; nimbus "
            "stopped reading."
        )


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
        """The UUID of ``NIMBUS_CATALOG_DATAERAI_COLLECTION``."""
        return self._collection

    def instance(self) -> DataeraiInstance:
        """Read access to the instance, sharing this backend's connection policy."""
        return DataeraiInstance(self._config, self._http)

    def _not_built(self, operation: str) -> NotImplementedError:
        # The token first, so a deployment with none is told so before it is
        # told anything else, exactly as it will be once these are built.
        self._config.token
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
