"""The first-contact check of a Dataerai instance: what ``nimbus check-catalog --write`` tries.

``DataeraiCatalog`` was built against a double (``tests/fake_dataerai.py``)
written from two measurements of one instance, Dataerai's ``gamma``, in
debug mode and without its workers (REQ-0001, "What it rests on"). A
deployment may differ, and **green tests against a wrong double are worse
than none**: a deposit built on an assumption the instance does not keep
looks right and is not. So before the backend is trusted, each assumption
it rests on is tried against the instance itself, on two records the check
makes for the purpose, and each is reported as a numbered finding, ``OK`` or
``FAILED`` with what was sent and what came back:

1. a create with no ID of nimbus's choosing lands in the child collection
   asked for; the lookup by title finds it, once; a repeated create is the
   same asset and writes nothing (measured: first live report of
   2026-12-08, item 3.5c; second, section A);
2. the child collection is made once: ``folder-tree`` asked for it twice
   answers one collection (second live report, B.3);
3. the metadata lock holds: a replace with the stamp as read is taken and
   replaces the document whole, and a replace with the stamp of before is
   answered 409 (second live report, section C);
4. a value's ``value``, ``unit`` and ``term_iri`` come back unchanged, a null
   keeps its key, and texts that look like a number, a boolean or a date come
   back as texts (first live report, item 4);
5. what the instance alters is what was measured and no more: the text
   ``[1, 2]`` comes back a list, ``1e23`` a number of that value, and
   ``[see note 4]`` unchanged (same item);
6. a relation reads back by its name, once, after linking twice (item 8);
7. a small file uploads through a transfer, the content lists the checksum
   declared and that the instance verified it, a second file keeps the
   first, and attaching the first again uploads nothing (item 9), by
   ``DataeraiCatalog.attach`` itself;
8. tags read back; and whether the instance has the nine record types of
   DSS-6870, which says which type a run will be written with (Q16);
9. where the ``dataerai`` extra is installed: a small file goes through
   Dataerai's daemon whatever the threshold, the content lists it as
   verified, and the record's other files are still listed (second live
   report, section D).

**What it writes, and nothing else.** One collection, ``nimbus-selfcheck``,
under the parent (``NIMBUS_CATALOG_DATAERAI_COLLECTION``), found or made by
``folder-tree`` as a sample's is; two assets in it, titled
``nimbus-selfcheck-<yyyymmdd>t<hhmmss>`` (UTC) and the same with ``-b``;
requests under those two assets' paths; the transfers of their content and
the ``PUT`` of each file to the storage. Every other request is a ``GET``.
At the end the two assets are moved to Dataerai's Trash by ``DELETE
/api/assets/<id>/`` (measured: 204, kept in Trash, first live report, item
7), the one deletion REQ-0001 allows nimbus; only an asset the instance
itself described as titled with one of the two is ever deleted. The
collection is left for the next check. A refusal every write would meet
(a token without the write scope, terms the user has not accepted, a token
refused) stops the probes there, so nothing more is sent in vain.

Each step is one operation of ``DataeraiHttp`` (``10 × T``), and everything
shown of what the instance said has been through ``DataeraiHttp.shown``
within it, so a stored sign-in's token, forgotten at the operation's end, is
looked for while it is known.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ..config import DATAERAI_COLLECTION_ENV_VAR, PAT_ENV_VAR, shown
from .dataerai import (
    _UUID_RE,
    DataeraiCatalog,
    _not_documented,
    _page_shape,
)
from .dataerai_http import Answer, DataeraiError, refused_for_the_account
from .dataerai_record import (
    ELECTRON_MICROSCOPY_TYPES,
    EXPERIMENT_TYPES,
    FALLBACK_TYPE,
    IDENTIFIER_KEY,
    differing_paths,
    normalised_tag,
)
from .dataerai_signin import SignInError, sign_in_command

#: The prefix of what the check makes: the collection's title, and the start
#: of each record's. Deliberately no sample ID: it must never be taken for an
#: acquisition, and it must be easy to find and remove.
PROBE_PREFIX = "nimbus-selfcheck"

#: The child collection of the parent the two records are made in.
PROBE_COLLECTION = PROBE_PREFIX

#: The relation finding 6 links the two by.
PROBE_RELATION = "derived-from"

#: The tags of both records, which finding 8 reads back.
PROBE_TAGS = ("nimbus", "selfcheck")

#: The description of both records, for a person who finds one.
PROBE_DESCRIPTION = ("Made by nimbus check-catalog --write to check this Dataerai instance "
                     "before nimbus deposits into it. Safe to delete.")

#: The value finding 4 reads back with its unit and concept IRI.
DEFOCUS = {"value": 1.5e-07, "unit": "m", "term_iri": "https://example.org/defocus"}

#: Texts finding 4 reads back as texts: a number, a boolean, a number in
#: exponent form and a date, none of which JSON text of an object or array.
TEXTS = {"count": "7054117", "flag": "true", "exponent": "1e5", "date": "2026-09-18"}

#: Finding 5: the text the instance turns into a list, the float it gives
#: back as an integer, and a text that looks like a list and is not one.
LISTED_TEXT = "[1, 2]"
LARGE_FLOAT = 1e23
BRACKETED_TEXT = "[see note 4]"

#: The most of one value shown in a finding.
_SHOWN_VALUE_CHARS = 120


@dataclass
class Finding:
    """One numbered finding: the question, whether it held, the verdict and what supports it."""

    number: int
    question: str
    held: bool
    verdict: str
    details: list[str] = field(default_factory=list)


class _Stop(Exception):
    """A refusal every later write would meet as well; its text says what to do."""


QUESTIONS = {
    1: "does a create with no ID of nimbus's choosing land in the collection asked for, "
       "found once by the lookup, and is a repeated create the same asset, writing nothing?",
    2: f"is the child collection made once ({PROBE_COLLECTION} asked for twice)?",
    3: "does the metadata lock hold, and does a replace replace the document whole?",
    4: "do value, unit and term_iri come back unchanged, does a null keep its key, and do "
       "texts stay texts?",
    5: "does the instance alter what was measured, and no more?",
    6: f"does the relation '{PROBE_RELATION}' read back by its name, once, after linking twice?",
    7: "does a small file upload through a transfer, verified, does a second keep the "
       "first, and is the first not uploaded again?",
    8: "do tags read back, and which record type will a run be written with?",
    9: "does a small file go through Dataerai's daemon, verified, keeping the record's "
       "other files?",
}


class FirstContact:
    """The probes of ``nimbus check-catalog --write`` against one instance, through one backend.

    ``findings`` tries them in order and yields each finding as it is
    reached; ``clean_up`` moves what was made to Trash, or, with ``keep``,
    leaves it. The probes reach into ``DataeraiCatalog`` for its requests,
    its reads and its checks of what the instance answers, so what is tried
    is the backend's own code and not a second copy of it.
    """

    def __init__(self, catalog: DataeraiCatalog, *, now: datetime | None = None,
                 workdir: str | None = None):
        self._catalog = catalog
        self._http = catalog._http
        when = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.identifier = f"{PROBE_PREFIX}-{when.strftime('%Y%m%dt%H%M%S')}"
        self.other = f"{self.identifier}-b"
        #: Each asset the instance described as titled with one of the two,
        #: by ID: what the clean-up moves to Trash, and nothing else.
        self.made: dict[str, str] = {}
        self._workdir = workdir
        self._files: str | None = None
        self._child: str | None = None
        self._first: str | None = None
        self._second: str | None = None
        self._second_why = "it was not made"
        self._first_why = "it was not made"
        self._stopped: str | None = None
        #: The ``updated_at`` each asset was answered with when it was made.
        self._stamps: dict[str, Any] = {}

    # --- the run ------------------------------------------------------------------

    def findings(self, *, daemon: bool) -> Iterator[Finding]:
        """Each finding in turn, 1 to 8, and 9 where ``daemon`` (the ``dataerai`` extra is installed)."""
        steps: list[tuple[int, Callable[[], Finding]]] = [
            (1, self._create), (2, self._collection_once), (3, self._lock),
            (4, self._kept_values), (5, self._altered_values), (6, self._relation),
            (7, self._upload), (8, self._tags_and_types)]
        if daemon:
            steps.append((9, self._daemon))
        for number, step in steps:
            if number == 3:
                self._try_second()
            yield self._tried(number, step)

    def _tried(self, number: int, step: Callable[[], Finding]) -> Finding:
        """The finding of ``step``, or a failure that says why it could not be had."""
        question = QUESTIONS[number]
        if self._stopped is not None:
            return Finding(number, question, False, f"not tried: {self._stopped}")
        failure: str | None = None
        try:
            return step()
        except _Stop as exc:
            failure = str(exc)
        except (DataeraiError, SignInError, ValueError) as exc:
            failure = self._refusal(exc)
        except Exception as exc:  # noqa: BLE001 - a finding, never a traceback
            # What no check above foresaw: an answer of a shape nimbus did
            # not expect where it reads one field. Said by its kind, and
            # what Python said of it through shown, which looks for the token.
            failure = (f"the probe stopped on {type(exc).__name__}: {shown(str(exc), 300)}. "
                       "Send this output back.")
        return Finding(number, question, False, failure)

    def _refusal(self, exc: BaseException) -> str:
        """What a failure says, and, where every later write would fail alike, the stop."""
        text = str(exc)
        if isinstance(exc, SignInError) or getattr(exc, "status", None) == 401:
            self._stopped = "the token was refused, or none could be had (see above)"
            return text
        if refused_for_the_account(exc):
            if "scope" in (getattr(exc, "detail", None) or "").lower():
                self._stopped = ("the token may not write (see above); nothing more was "
                                 "sent")
                return (f"{text} The token may read, as the checks above show, and may not "
                        "write: it was made with the read scope only. A token with read and "
                        f"write is needed: make one in Dataerai's web app and set it in "
                        f"{PAT_ENV_VAR}, or sign in again with "
                        f"`{sign_in_command(self._catalog._config.host)}`.")
            self._stopped = ("the token's user has not accepted the instance's terms (see "
                             "above); nothing more was sent")
        return text

    # --- 1. a create lands where it was asked, once ------------------------------------

    def _create(self) -> Finding:
        problems: list[str] = []
        with self._http.operation():
            self._child = self._catalog._child_collection(
                PROBE_COLLECTION, f"the check's records ({PROBE_COLLECTION})")
            body = self._create_body(self.identifier, self._first_metadata())
            made, said = self._made(self.identifier, body, first=True)
            problems += said
            found = self._titled(self.identifier, problems)
            if made is None and len(found) == 1:
                made = found[0]
                self.made.setdefault(made, self.identifier)
            if made is None:
                self._first_why = "the instance gave no asset of it that nimbus could read"
                return self._failed(1, problems)
            if found != [made]:
                problems.append(self._found_text("the lookup by its title across the project",
                                                 found, made))
            in_child = self._titled(self.identifier, problems, collection=self._child)
            if made not in in_child:
                problems.append(
                    f"the listing of the collection {PROBE_COLLECTION} ({self._child}) by the "
                    f"title does not list it: it is not in the collection asked for")
            again, said = self._made(self.identifier, body, first=False, before=made)
            problems += said
            self._first = made
            if problems:
                return self._failed(1, problems)
            return Finding(1, QUESTIONS[1], True,
                           f"made {made} in the collection {PROBE_COLLECTION} "
                           f"({self._child}), with no ID of nimbus's choosing; the lookup "
                           "finds it once; a repeated create was answered 200 with the "
                           "same asset, and wrote nothing.")

    def _create_body(self, title: str, metadata: dict[str, Any]) -> dict[str, Any]:
        """The body of a create of one of the check's records, in its collection."""
        return {"title": title, "alias": title, "description": PROBE_DESCRIPTION,
                "record_type": FALLBACK_TYPE, "tags": list(PROBE_TAGS),
                "owner_type": "project", "owner_id": self._catalog.project,
                "collection_id": self._child, "metadata": metadata}

    def _first_metadata(self) -> dict[str, Any]:
        return {IDENTIFIER_KEY: self.identifier,
                "lock": {"kept": {"value": "first"},
                         "dropped": {"value": "goes at the first replace"}}}

    def _second_metadata(self) -> dict[str, Any]:
        return {IDENTIFIER_KEY: self.other,
                "optics": {"defocus": dict(DEFOCUS), "absent": {"value": None}},
                "texts": {key: {"value": text} for key, text in TEXTS.items()},
                "altered": {"listed": {"value": LISTED_TEXT},
                            "large": {"value": LARGE_FLOAT},
                            "bracketed": {"value": BRACKETED_TEXT}}}

    def _made(self, title: str, body: dict[str, Any], *, first: bool,
              before: str | None = None) -> tuple[str | None, list[str]]:
        """``POST /api/assets/``: the ID of the asset it answered, where it is the one asked for, and what was wrong.

        The first create of a title is to be answered 201; a repeat, 200
        with the asset ``before``, its ``updated_at`` as it was (measured).
        """
        problems: list[str] = []
        answer = self._catalog._send("POST", "/api/assets/", body=body)
        asset = answer.body if isinstance(answer.body, dict) else None
        if asset is None:
            return None, [f"the create was answered {answer.status} with no asset"]
        asset_id = asset.get("id")
        if not (isinstance(asset_id, str) and _UUID_RE.fullmatch(asset_id)):
            return None, [f"the create was answered {answer.status} with an asset whose ID is "
                          "not a UUID"]
        asset_id = asset_id.lower()
        held_title = asset.get("title")
        if held_title != title:
            problems.append(f"the create of '{title}' was answered with an asset titled "
                            f"'{self._shown(held_title)}', another than the one asked for")
        elif asset.get("owner_type") != "project" or str(asset.get("owner_id", "")).lower() \
                != self._catalog.project:
            problems.append("the create was answered with an asset another project owns")
        else:
            self.made.setdefault(asset_id, title)
        if first:
            self._stamps.setdefault(asset_id, asset.get("updated_at"))
            if answer.status != 201:
                problems.append(f"the create was answered {answer.status}, where 201 and a new "
                                "asset were expected")
            return (asset_id if not problems else None), problems
        if answer.status != 200 or asset_id != before:
            problems.append(
                f"the create sent again was answered {answer.status} with the asset {asset_id}, "
                f"where 200 and the same asset, {before}, were expected: the instance made a "
                "second asset of one title in one collection")
            return asset_id, problems
        held = self._catalog._read_again(title, before) if "updated_at" not in asset else asset
        first_stamp = self._stamps.get(before)
        if first_stamp is not None and held.get("updated_at") != first_stamp:
            problems.append(
                f"the create sent again wrote: the asset's updated_at moved from "
                f"{self._shown(first_stamp)} to {self._shown(held.get('updated_at'))}")
        return asset_id, problems

    def _titled(self, title: str, problems: list[str], *,
                collection: str | None = None) -> list[str]:
        """The IDs the lookup of ``title`` lists, across the project or in ``collection``.

        Held to the shape the backend's lookup holds it to, without its
        refusal of several: here several are a finding, not a failure.
        """
        query = {"owner_type": "project", "owner_id": self._catalog.project,
                 "title": title, "limit": "100"}
        if collection is not None:
            query["collection_id"] = collection
        what = f"the lookup of {title!r} (GET /api/assets/)"
        answer = self._catalog._send("GET", "/api/assets/", query=query)
        if answer.status == 404:
            raise _not_documented(self._catalog.host, what, "404, where a listing was asked for")
        more, _ = _page_shape(self._catalog.host, answer, what, set())
        found: list[str] = []
        for item in answer.body:
            asset = self._catalog._asset_item(item, what)
            if asset["title"] != title:
                problems.append(f"{what} listed an asset titled "
                                f"'{self._shown(asset['title'])}', another than the one asked for")
                continue
            if asset["id"] not in found:
                found.append(asset["id"])
                self.made.setdefault(asset["id"], title)
        if more:
            problems.append(f"{what} says more pages follow")
        return found

    @staticmethod
    def _found_text(where: str, found: list[str], made: str) -> str:
        if not found:
            return f"{where} found nothing, where the asset {made} had just been made"
        return (f"{where} found {len(found)} asset(s), {', '.join(found[:5])}, where the one "
                f"made, {made}, was expected alone")

    def _try_second(self) -> None:
        """Make the second record, which findings 4 to 6 and 8 read; not a finding of its own."""
        if self._stopped is not None or self._child is None:
            if self._child is None:
                self._second_why = "no collection to make it in (finding 1)"
            return
        problems: list[str] = []
        try:
            with self._http.operation():
                made, said = self._made(self.other, self._create_body(
                    self.other, self._second_metadata()), first=True)
                problems += said
                found = self._titled(self.other, problems)
                if made is None and len(found) == 1:
                    made = found[0]
                self._second = made
        except (DataeraiError, SignInError, ValueError) as exc:
            self._second_why = self._refusal(exc)
            return
        except Exception as exc:  # noqa: BLE001 - a reason, never a traceback
            # As a numbered probe's catch-all (``_tried``): an answer of a
            # shape nimbus did not expect where it reads one field. The
            # findings that need this record then say why they were not
            # tried, and the check still ends with its report.
            self._second_why = (f"the probe stopped on {type(exc).__name__}: "
                                f"{shown(str(exc), 300)}. Send this output back")
            return
        if made is None:
            self._second_why = "; ".join(problems) or "the instance gave no asset of it"

    # --- 2. the collection is made once ------------------------------------------------

    def _collection_once(self) -> Finding:
        if self._child is None:
            raise _Stop(f"not tried: the collection {PROBE_COLLECTION} could not be had the "
                        "first time (finding 1)")
        with self._http.operation():
            again = self._catalog._child_collection(
                PROBE_COLLECTION, f"the check's records ({PROBE_COLLECTION})")
        if again != self._child:
            return self._failed(2, [
                f"asked for {PROBE_COLLECTION} under the parent again, the instance answered "
                f"the collection {again}, where it first answered {self._child}: it made a "
                "second collection of the same title, so each deposit of a sample could "
                "make one more"])
        return Finding(2, QUESTIONS[2], True,
                       f"asked for twice, it is the same collection, {self._child}.")

    # --- 3. the metadata lock ----------------------------------------------------------

    def _lock(self) -> Finding:
        first = self._need_first()
        identifier = self.identifier
        path = f"/api/assets/{first}/merge-metadata/"
        problems: list[str] = []
        with self._http.operation():
            held = self._catalog._read_again(identifier, first)
            stamp = self._catalog._stamp_of(identifier, held)
            lock = held["metadata"].get("lock")
            if not (isinstance(lock, dict) and "dropped" in lock):
                problems.append("the asset does not hold the key lock.dropped it was made "
                                "with, so dropping it cannot be shown")
            doc = {IDENTIFIER_KEY: identifier, "lock": {"kept": {"value": "second"}}}
            answer = self._catalog._send("POST", path, body={
                "mode": "replace", "expected_updated_at": stamp, "metadata": doc})
            problems += self._holds(answer, identifier, first, doc,
                                    "after a replace with the stamp as read")
            stale = {IDENTIFIER_KEY: identifier,
                     "lock": {"kept": {"value": "second"}, "stale": {"value": "taken"}}}
            taken: Answer | None = None
            refused: DataeraiError | None = None
            try:
                taken = self._catalog._send("POST", path, body={
                    "mode": "replace", "expected_updated_at": stamp, "metadata": stale})
            except DataeraiError as exc:
                refused = exc
            if taken is not None:
                problems.append(
                    f"a replace sent with the stamp of before, {self._shown(stamp)}, after the "
                    f"asset had been written, was answered {taken.status} and taken, where 409 "
                    "was expected: the lock does not hold, and a person's edit made while "
                    "nimbus writes would be overwritten unseen")
            elif refused is not None and refused.status != 409:
                raise refused
            now = self._catalog._read_again(identifier, first)
            problems += self._differs(now["metadata"], doc, "read back afterwards")
        if problems:
            return self._failed(3, problems)
        return Finding(3, QUESTIONS[3], True,
                       "a replace with the stamp as read was taken and replaced the document "
                       "whole (a changed nested value replaced, a dropped key gone); a replace "
                       "with the stamp of before was answered 409.")

    def _holds(self, answer: Answer, identifier: str, asset_id: str, doc: dict[str, Any],
               when: str) -> list[str]:
        """What the answer to a ``merge-metadata`` shows of the asset holding ``doc``, where it does not."""
        what = f"POST /api/assets/{asset_id}/merge-metadata/"
        if answer.status != 200:
            return [f"{what} was answered {answer.status}, where 200 was expected"]
        held = self._catalog._answered_asset(answer.body, identifier, what)
        metadata = self._catalog._stored_metadata(identifier, held, what)
        return self._differs(metadata, doc, when)

    def _differs(self, held: dict[str, Any], sent: dict[str, Any], when: str) -> list[str]:
        """Each dotted path at which ``held`` is not ``sent``, with what was sent and what came back."""
        found = []
        for path in differing_paths(held, sent):
            was, got = _at(sent, path), _at(held, path)
            if was is _ABSENT:
                found.append(f"{when}, the asset holds metadata.{path}, "
                             f"{self._value(got)}, which was not sent: the replace merged")
            else:
                found.append(f"{when}, metadata.{path}: sent {self._value(was)}, came back "
                             f"{self._value(got)}")
        return found

    # --- 4 and 5. what comes back -------------------------------------------------------

    def _second_held(self) -> dict[str, Any]:
        second = self._need_second()
        held = self._catalog._read_again(self.other, second)
        return held

    def _kept_values(self) -> Finding:
        problems: list[str] = []
        with self._http.operation():
            metadata = self._second_held()["metadata"]
            sent = self._second_metadata()
            for path in ("optics.defocus.value", "optics.defocus.unit",
                         "optics.defocus.term_iri", "optics.absent.value",
                         *(f"texts.{key}.value" for key in TEXTS)):
                was, got = _at(sent, path), _at(metadata, path)
                if got is _ABSENT:
                    problems.append(f"metadata.{path}: sent {self._value(was)}, came back "
                                    "without the key")
                elif type(got) is not type(was) or got != was:
                    problems.append(f"metadata.{path}: sent {self._value(was)}, came back "
                                    f"{self._value(got)}")
        if problems:
            return self._failed(4, problems)
        return Finding(4, QUESTIONS[4], True,
                       "value, unit and term_iri came back unchanged, the null kept its key, "
                       "and the texts " + ", ".join(repr(t) for t in TEXTS.values())
                       + " came back as texts.")

    def _altered_values(self) -> Finding:
        problems: list[str] = []
        with self._http.operation():
            metadata = self._second_held()["metadata"]
            sent = self._second_metadata()
            listed = _at(metadata, "altered.listed.value")
            if listed != [1, 2] or not isinstance(listed, list):
                problems.append(f"metadata.altered.listed.value: sent the text {LISTED_TEXT!r}, "
                                f"came back {self._value(listed)}, where the list [1, 2] was "
                                "measured")
            large = _at(metadata, "altered.large.value")
            if isinstance(large, bool) or not isinstance(large, (int, float)) \
                    or float(large) != LARGE_FLOAT:
                problems.append(f"metadata.altered.large.value: sent {LARGE_FLOAT!r}, came back "
                                f"{self._value(large)}, where a number of that value was "
                                "measured")
            bracketed = _at(metadata, "altered.bracketed.value")
            if bracketed != BRACKETED_TEXT or not isinstance(bracketed, str):
                problems.append(f"metadata.altered.bracketed.value: sent the text "
                                f"{BRACKETED_TEXT!r}, came back {self._value(bracketed)}, where "
                                "it was measured to come back as it was sent")
            # Anything else altered beyond what was measured, outside what
            # finding 4 reads and the three just read.
            for path in differing_paths(metadata, sent, limit=50):
                if path.startswith(("optics.", "texts.", "altered.")):
                    continue
                problems.append(f"metadata.{path}: sent {self._value(_at(sent, path))}, came "
                                f"back {self._value(_at(metadata, path))}")
        if problems:
            return self._failed(5, problems)
        return Finding(5, QUESTIONS[5], True,
                       f"the text {LISTED_TEXT!r} came back as the list [1, 2], the float "
                       f"{LARGE_FLOAT!r} as a number of the same value, and the text "
                       f"{BRACKETED_TEXT!r} as it was sent.")

    # --- 6. a relation ----------------------------------------------------------------

    def _relation(self) -> Finding:
        first, second = self._need_first(), self._need_second()
        path = f"/api/assets/{first}/relationships/"
        problems: list[str] = []
        body = {"to_asset_id": second, "type": PROBE_RELATION}
        with self._http.operation():
            made: list[str] = []
            for attempt in (1, 2):
                answer: Answer | None = None
                refused: DataeraiError | None = None
                try:
                    answer = self._catalog._send("POST", path, body=body)
                except DataeraiError as exc:
                    refused = exc
                if refused is not None:
                    if refused.status == 409 and attempt == 2:
                        continue  # measured: an identical edge is answered 409
                    raise refused
                assert answer is not None
                edge = answer.body if isinstance(answer.body, dict) else {}
                edge_id = edge.get("id")
                if answer.status not in (200, 201) or not isinstance(edge_id, str):
                    raise _not_documented(self._catalog.host, f"POST {path}",
                                          "not the edge asked for")
                if edge_id.lower() not in made:
                    made.append(edge_id.lower())
            if len(made) > 1:
                problems.append(f"linking twice made {len(made)} edges, {', '.join(made)}, "
                                "where the second was expected to be answered 409")
            edges, _ = self._catalog._edges(self.identifier, first)
            kinds = [edge.kind for edge in edges if edge.outgoing and edge.other == second]
            if kinds != [PROBE_RELATION]:
                listed = ", ".join(f"'{self._shown(kind)}'" for kind in kinds) or "none"
                problems.append(f"sent the relation '{PROBE_RELATION}' twice; the listing of "
                                f"{self.identifier}'s relationships came back with "
                                f"{len(kinds)} outgoing edge(s) to {self.other}, typed: {listed}")
        if problems:
            return self._failed(6, problems)
        return Finding(6, QUESTIONS[6], True,
                       f"linked twice, the listing holds one outgoing edge to {self.other}, "
                       f"typed '{PROBE_RELATION}'.")

    # --- 7. an upload --------------------------------------------------------------------

    def _upload(self) -> Finding:
        first = self._need_first()
        one, two = self._file(1), self._file(2)
        problems: list[str] = []
        self._attach(one)
        problems += self._listed_as_verified([one])
        if not problems:
            self._attach(two)
            problems += self._listed_as_verified([one, two], second=two)
        if not problems:
            before = self._current_id(first)
            self._attach(one)
            after = self._current_id(first)
            if after != before:
                problems.append(f"attaching {os.path.basename(one)} again made the version "
                                f"{after}, where the file is listed unchanged in {before} "
                                "and nothing was to be uploaded")
        if problems:
            return self._failed(7, problems)
        return Finding(7, QUESTIONS[7], True,
                       "two files uploaded through transfers, each completion answered "
                       "completed; the content lists each with the sha256: checksum declared "
                       "and the instance's verification of it; the second version keeps the "
                       "first file; attaching the first again uploaded nothing.")

    def _attach(self, path: str) -> None:
        """``DataeraiCatalog.attach`` of ``path`` to the first record, its refusal said for what it is."""
        failure: str | None = None
        try:
            self._catalog.attach(self.identifier, path)
        except DataeraiError as exc:
            if exc.status != 403 or refused_for_the_account(exc):
                raise
            failure = (f"{exc} The token's user may write records, as findings 1 to 6 show, "
                       "and may not upload content to them: an administrator must grant it "
                       "on the parent collection.")
        if failure is not None:
            raise _Stop(failure)

    def _listed_as_verified(self, paths: list[str], *, second: str | None = None) -> list[str]:
        """What the first record's current content lacks of ``paths``, each listed with its sha256: checksum, verified."""
        problems: list[str] = []
        with self._http.operation():
            held = self._catalog._read_again(self.identifier, self._need_first())
            current = self._catalog._content_of(self.identifier, held)
            if current is None or current["status"] != "available":
                return ["the record has no available content after the upload"]
            for path in paths:
                name = os.path.basename(path)
                listed = self._catalog._listed_file(self.identifier, current, name)
                if listed is None:
                    problems.append(
                        f"the version {current['id']} made for {os.path.basename(second)} does "
                        f"not list {name}: a declaration on the current version did not keep "
                        "its other files" if second and path != second else
                        f"the version {current['id']} does not list {name}")
                    continue
                want = f"sha256:{_sha256(path)}"
                if listed.get("checksum") != want:
                    problems.append(f"{name} is listed with the checksum "
                                    f"{self._value(listed.get('checksum'))}, where {want} was "
                                    "declared")
                elif path == (second or paths[-1]) and not listed.get("checksum_verified_at"):
                    # The file just uploaded. One carried from the version
                    # before was verified when it was uploaded; the measured
                    # instance marks it again, and nimbus asks no more of it
                    # than that it is listed with its checksum.
                    problems.append(f"{name} is listed with the checksum declared and no "
                                    "checksum_verified_at: the instance did not say it verified "
                                    "the bytes")
        return problems

    def _current_id(self, asset_id: str) -> str | None:
        with self._http.operation():
            held = self._catalog._read_again(self.identifier, asset_id)
            current = self._catalog._content_of(self.identifier, held)
        return None if current is None else current["id"]

    def _file(self, n: int) -> str:
        """A small file of the check's own, ``nimbus-selfcheck-<n>.txt``, written once."""
        if self._files is None:
            self._files = tempfile.mkdtemp(prefix="nimbus-selfcheck-", dir=self._workdir)
        path = os.path.join(self._files, f"{PROBE_PREFIX}-{n}.txt")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(f"nimbus check-catalog --write: file {n} of {self.identifier}.\n")
        return path

    # --- 8. tags and record types ---------------------------------------------------------

    def _tags_and_types(self) -> Finding:
        second = self._need_second()
        problems: list[str] = []
        has: list[str] = []
        lacks: list[str] = []
        with self._http.operation():
            tags = self._second_held().get("tags")
            want = {normalised_tag(t).lower() for t in PROBE_TAGS}
            if not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)
                    and {normalised_tag(t).lower() for t in tags} == want):
                problems.append(f"sent the tags {list(PROBE_TAGS)}, came back "
                                f"{self._value(tags)}")
            path = f"/api/assets/{second}/"
            for kind in sorted(ELECTRON_MICROSCOPY_TYPES):
                answer: Answer | None = None
                refused: DataeraiError | None = None
                try:
                    answer = self._catalog._send("PATCH", path, body={"record_type": kind})
                except DataeraiError as exc:
                    refused = exc
                if refused is not None:
                    if refused.status == 400 and "record_type" in refused.fields:
                        lacks.append(kind)
                        continue
                    raise refused
                assert answer is not None
                held = answer.body if isinstance(answer.body, dict) else {}
                if held.get("record_type") != kind:
                    problems.append(f"the type {kind!r} was taken (answered {answer.status}) and "
                                    f"came back {self._value(held.get('record_type'))}")
                has.append(kind)
        if has and lacks:
            problems.append(f"the instance took {', '.join(has)} and refused "
                            f"{', '.join(lacks)}: it has some of the nine record types of "
                            "DSS-6870 and not others, which nimbus does not expect")
        if problems:
            return self._failed(8, problems)
        if lacks:
            return Finding(8, QUESTIONS[8], True,
                           "tags read back. The instance does not have the electron-microscopy "
                           "record types of Dataerai's DSS-6870 (it refused each of the nine, "
                           f"400 naming record_type), so runs will be written as "
                           f"{FALLBACK_TYPE!r} until it does, with a warning; a deposit made "
                           "once it has them writes the finer type.")
        by = ", ".join(f"{experiment} as {kind}" for experiment, kind in EXPERIMENT_TYPES.items())
        return Finding(8, QUESTIONS[8], True,
                       "tags read back. The instance has the nine electron-microscopy record "
                       f"types of DSS-6870, so a run is written with its technique's type: {by}, "
                       "and any other experiment as experiment.")

    # --- 9. Dataerai's daemon -----------------------------------------------------------

    def _daemon(self) -> Finding:
        first = self._need_first()
        three = self._file(3)
        with self._http.operation():
            held = self._catalog._read_again(self.identifier, first)
            current = self._catalog._content_of(self.identifier, held)
        others = ([f.get("filename") for f in current["files"]
                   if isinstance(f.get("filename"), str)]
                  if current is not None and current["status"] == "available" else [])
        self._catalog._upload(self.identifier, three, daemon_only=True)
        name = os.path.basename(three)
        problems: list[str] = []
        with self._http.operation():
            held = self._catalog._read_again(self.identifier, first)
            current = self._catalog._content_of(self.identifier, held)
            if current is None or current["status"] != "available":
                return self._failed(9, ["the record has no available content after the "
                                        "daemon's upload"])
            listed = self._catalog._listed_file(self.identifier, current, name)
            if listed is None:
                problems.append(f"the current version {current['id']} does not list {name}")
            elif not (isinstance(listed.get("checksum"), str) and listed["checksum"]
                      and listed.get("checksum_verified_at")):
                problems.append(f"{name} is listed with the checksum "
                                f"{self._value(listed.get('checksum'))} and no "
                                "checksum_verified_at: the instance did not say it verified it")
            gone = [other for other in others if other != name
                    and self._catalog._listed_file(self.identifier, current, other) is None]
            if gone:
                problems.append(f"the version the daemon made, {current['id']}, no longer lists "
                                f"{', '.join(gone)}: the record lost its other files")
            algorithm = str((listed or {}).get("checksum", "")).split(":")[0]
        if problems:
            return self._failed(9, problems)
        kept = ", ".join(o for o in others if o != name) or "none were held"
        return Finding(9, QUESTIONS[9], True,
                       f"{name} went through Dataerai's daemon, whatever the threshold; the "
                       f"content lists it with a {algorithm}: checksum the instance verified, "
                       f"and still lists the record's other files ({kept}).")

    # --- the end -----------------------------------------------------------------------

    def clean_up(self, *, keep: bool) -> list[str]:
        """Move what was made to Trash, or, with ``keep``, leave it; the lines that say which."""
        if self._files is not None:
            shutil.rmtree(self._files, ignore_errors=True)
            self._files = None
        if not self.made:
            return ["Nothing was made, so there is nothing to clean up."]
        titles = sorted(set(self.made.values()))
        if keep:
            return [f"Left behind, as --keep asks: {' and '.join(titles)}, in the collection "
                    f"{PROBE_COLLECTION} under the parent. Move them to Dataerai's Trash when "
                    "you are done with them."]
        lines: list[str] = []
        moved: list[str] = []
        for asset_id, title in self.made.items():
            failure: str | None = None
            try:
                with self._http.operation():
                    answer = self._catalog._send("DELETE", f"/api/assets/{asset_id}/")
                if answer.status not in (200, 204, 404):
                    failure = f"answered {answer.status}, where 204 was expected"
            except (DataeraiError, SignInError, ValueError) as exc:
                failure = str(exc)
            if failure is None:
                moved.append(f"{title} ({asset_id})")
            else:
                lines.append(f"Could not move {title} ({asset_id}) to Trash: {failure} "
                             "Remove it by hand in Dataerai's web app.")
        if moved:
            lines.insert(0, f"Moved the check's records to Dataerai's Trash: {', '.join(moved)}. "
                            "They hold their quota there until they are deleted from Trash.")
        lines.append(f"The collection {PROBE_COLLECTION} is left under the parent "
                     f"({DATAERAI_COLLECTION_ENV_VAR}) for the next check.")
        return lines

    # --- helpers -------------------------------------------------------------------------

    def _need_first(self) -> str:
        if self._first is None:
            raise _Stop(f"not tried: there is no record {self.identifier} to try it on "
                        f"({self._first_why}; finding 1)")
        return self._first

    def _need_second(self) -> str:
        if self._second is None:
            raise _Stop(f"not tried: there is no record {self.other} to try it on: "
                        f"{self._second_why}")
        return self._second

    def _failed(self, number: int, problems: list[str]) -> Finding:
        return Finding(number, QUESTIONS[number], False, problems[0], problems[1:])

    def _shown(self, value: object) -> str:
        """What the instance gave, made safe to show while the operation's token is known."""
        return self._http.shown(value if isinstance(value, str) else repr(value),
                                _SHOWN_VALUE_CHARS)

    def _value(self, value: object) -> str:
        """A value as sent or as it came back, in JSON, safe to show."""
        if value is _ABSENT:
            return "nothing (no such key)"
        try:
            text = json.dumps(value, ensure_ascii=False, allow_nan=True)
        except (TypeError, ValueError):
            text = repr(value)
        return self._http.shown(text, _SHOWN_VALUE_CHARS)


class _Absent:
    def __repr__(self) -> str:
        return "<absent>"


_ABSENT: Any = _Absent()


def _at(document: Any, path: str) -> Any:
    """The value at a dotted ``path`` of a JSON document, or ``_ABSENT``."""
    here = document
    for part in path.split("."):
        if not isinstance(here, dict) or part not in here:
            return _ABSENT
        here = here[part]
    return here


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        digest.update(stream.read())
    return digest.hexdigest()
