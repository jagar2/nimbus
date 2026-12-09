"""First contact with a real catalogue: test the assumptions, then trust it.

For Dataerai (``NIMBUS_CATALOG_BACKEND=dataerai``)::

    nimbus check-catalog --places         # the projects and collections a token sees
    nimbus check-catalog                  # where deposits will land; reads only

The Dataerai check reads and never writes: it signs in, with the token of
``NIMBUS_CATALOG_PAT`` or else Dataerai's stored sign-in for the host, and says
which; reads the configured project and parent collection by their UUIDs; and
prints their names, so a person sees where deposits will land before the first
one is made: each sample's runs in a collection of the sample's name under the
parent, made at that sample's first deposit. Each fault is named by the
variable, or the command, that fixes it. ``--places`` lists what the token can
see, and works before the project and the collection are set, because it is
how a person finds them; it tells a parent from a sample's collection. The
probes that write are not built for Dataerai in this version.

For Kadi4Mat, the backend when ``NIMBUS_CATALOG_BACKEND`` is unset:

    export NIMBUS_CATALOG_HOST=https://kadi.example.org
    export NIMBUS_CATALOG_PAT=...
    nimbus check-catalog                  # read-only probes
    nimbus check-catalog --write          # the four that need a record

``KadiCatalog`` is developed against a double that models what ``kadi-apy``
exposes. A double encodes assumptions, and **green tests against a wrong double
are worse than no tests** — this package has been bitten by exactly that: two
components agreeing on a contract nothing enforced, and every archive storing
no data.

So four things are assumed and cannot be settled without an instance. Each is a
place a plausible-looking deposit could be quietly wrong:

1. **Is ``record(identifier=..., create=True)`` get-or-create?** Everything
   rests on this. If the second call raises, ``upsert`` breaks; if it creates a
   *second* record, every repackaged run silently duplicates and the catalog
   fills with pairs claiming to describe one acquisition.
2. **Does ``add_metadata(force=True)`` replace or merge?** If it merges, a
   corrected value lands beside the wrong one rather than over it, and the
   record describes a file that no longer exists.
3. **What shape do links read back in?** ``relations`` guesses at
   ``record_to``/``name`` keys. Guessing wrong makes provenance invisible
   without making anything fail.
4. **Do nested extras survive the real service?** The conversion round-trips
   locally; whether the service stores and returns it unchanged is separate.

``--write`` creates one record with a deliberately obvious identifier and
leaves it behind, so you can look at it in the web UI. Nothing else is
touched, and no existing record is read or modified.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from typing import Any

#: Prefix for the record this creates, so it is recognisable in a listing and
#: obviously disposable. Deliberately not a real sample id — it must never
#: collide with an acquisition, and it must be greppable when cleaning up.
PROBE_PREFIX = "nimbus-selfcheck"


def _say(text: str = "") -> None:
    """Print one line of the check, whatever the output can encode.

    Names come from the catalogue, and the output is a terminal or a file
    whose encoding is not nimbus's to choose: Python writes cp1252 to a
    redirected stream on a Windows control PC, where an honest ``TiO₂`` has
    no character, and ``ascii`` where the locale is C. A character the
    stream cannot take is replaced by one it can (``?``), as AC-0001-82
    asks, rather than ending the check in a ``UnicodeEncodeError``, so the
    check's verdict always arrives. Text the stream can encode is printed
    exactly as before.
    """
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    replaced = False
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        text, replaced = text.encode(encoding, "replace").decode(encoding), True
    except LookupError:
        text, replaced = text.encode("ascii", "replace").decode("ascii"), True
    if replaced:
        # Replacing changed the text after it was searched for the token, and
        # could join two parts of one; it is searched again, through
        # config.hidden, for every run of the token in any case.
        from ..catalog.config import hidden

        text = hidden(text)
    print(text, file=stream)


def _report(number: str, question: str, verdict: str) -> None:
    _say(f"\n[{number}] {question}\n    {verdict}")


def _detail(line: str) -> None:
    _say(f"      {line}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the configured catalogue before trusting it. For "
        "Kadi4Mat (NIMBUS_CATALOG_BACKEND unset or kadi): that the instance "
        "behaves the way KadiCatalog assumes. For Dataerai "
        "(NIMBUS_CATALOG_BACKEND=dataerai): that the token is accepted, "
        "whether it came from NIMBUS_CATALOG_PAT or Dataerai's stored "
        "sign-in, and where deposits will land: each sample's runs in a "
        "collection of its name under the parent collection; reads only."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="run the probes that need to create a record (leaves one behind)",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="do not delete the probe record at the end",
    )
    parser.add_argument(
        "--places",
        action="store_true",
        help="Dataerai: list the projects the token can see, and the "
        "collections of NIMBUS_CATALOG_DATAERAI_PROJECT, each with the "
        "collection it lies in; reads only",
    )
    args = parser.parse_args(argv)

    from ..catalog import CatalogConfig, CatalogConfigError, KadiCatalog

    try:
        config = CatalogConfig.from_env()
    except CatalogConfigError as exc:
        # Before anything is sent, and an exit of 2 like every other
        # configuration fault here: the environment is wrong, not the instance.
        _say(f"The catalogue is misconfigured, and nothing was sent.\n  {exc}")
        return 2
    if config is None:
        _say(
            "No catalog configured. Set NIMBUS_CATALOG_HOST to the instance "
            "and NIMBUS_CATALOG_PAT to a personal access token."
        )
        return 2

    if config.backend == "dataerai":
        return _check_dataerai(config, args)
    if args.places:
        _say(
            "--places lists a Dataerai instance's projects and collections; "
            "NIMBUS_CATALOG_BACKEND is kadi."
        )
        return 2

    _say(f"catalog: {config.host}")
    try:
        config.token
    except RuntimeError as exc:
        _say(f"  {exc}")
        return 2

    catalog = KadiCatalog(config)
    try:
        manager = catalog.manager
    except ImportError as exc:
        _say(f"  {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001 - report, do not traceback
        _say(f"  could not reach the instance: {type(exc).__name__}: {exc}")
        return 1

    _report("0", "can a manager be built and the instance reached?",
            "OK — a token was accepted and a client constructed.")
    _detail("This does not prove the token has permission to write.")

    if not args.write:
        _say(
            "\nThe four probes that matter need to create a record. Re-run "
            "with --write when you are ready; it creates one record named "
            f"{PROBE_PREFIX}-<timestamp> and nothing else."
        )
        return 0

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dt%H%M%S")
    identifier = f"{PROBE_PREFIX}-{stamp}"
    other = f"{identifier}-b"
    failures = 0

    # --- 1. get-or-create ------------------------------------------------
    try:
        first = manager.record(identifier=identifier, create=True)
        second = manager.record(identifier=identifier, create=True)
        same = getattr(first, "id", None) == getattr(second, "id", None)
        if same:
            _report("1", "is record(identifier=..., create=True) get-or-create?",
                    "OK — the second call returned the same record.")
        else:
            failures += 1
            _report("1", "is record(identifier=..., create=True) get-or-create?",
                    "FAILED — the second call returned a DIFFERENT record.")
            _detail("upsert is not idempotent on this instance. Every")
            _detail("repackaged run would duplicate. Do not deposit until")
            _detail("this is understood.")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        _report("1", "is record(identifier=..., create=True) get-or-create?",
                f"FAILED — {type(exc).__name__}: {exc}")

    # --- 2. does a second deposit replace a nested value? -----------------
    #
    # Rewritten 2026-09-18 after measuring the original question against a
    # live instance. ``add_metadata(force=True)`` replaces a **flat**
    # metadatum and silently does not replace a **nested** one, which
    # kadi-apy hints at ("Validation supports currently no nested metadata").
    # Every extra nimbus writes is nested — value, unit and term_iri — so the
    # deposit path uses ``edit(extras=...)``, which replaces the block whole.
    #
    # The probe now checks the path nimbus actually takes, and would catch
    # anyone "simplifying" it back to add_metadata.
    try:
        from kadi_apy.lib.conversion import json_to_kadi

        record = manager.record(identifier=identifier, create=True)
        record.edit(extras=json_to_kadi({"probe": {"value": "first"}}))
        record.edit(extras=json_to_kadi({"probe": {"value": "second"}}))

        fresh = manager.record(identifier=identifier, create=False)
        extras = [e for e in (fresh.meta.get("extras") or [])
                  if e.get("key") == "probe"]
        question = "does a second deposit replace a nested value?"
        if len(extras) == 1:
            leaf = extras[0].get("value")
            shown = json.dumps(leaf)[:80] if leaf else "(empty)"
            if "second" in json.dumps(leaf):
                _report("2", question, f"OK — replaced: {shown}")
                _detail("edit(extras=...) replaces the block, nested included.")
            else:
                failures += 1
                _report("2", question, f"FAILED — still the first value: {shown}")
                _detail("A repackaged archive would deposit into a record")
                _detail("still describing the version it replaced.")
        else:
            failures += 1
            _report("2", question,
                    f"FAILED — {len(extras)} 'probe' entries. It appends.")
            _detail("A corrected value lands beside the wrong one, and the")
            _detail("record describes a file that no longer exists.")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        _report("2", "does a second deposit replace a nested value?",
                f"FAILED — {type(exc).__name__}: {exc}")

    # --- 3. how do links read back? ---------------------------------------
    try:
        manager.record(identifier=other, create=True)
        catalog.link(identifier, other, "derived-from")
        edges = catalog.relations(identifier)

        if ("derived-from", other) in edges:
            _report("3", "do links read back the way relations assumes?",
                    f"OK — {edges}")
        else:
            failures += 1
            _report("3", "do links read back the way relations assumes?",
                    f"FAILED — relations() returned {edges}")
            _detail("The edge was written but is not readable in the shape")
            _detail("_raw_links expects. Provenance would be invisible")
            _detail("without anything failing. Send this output back.")
            raw = KadiCatalog._raw_links(
                manager.record(identifier=identifier, create=False)
            )
            _detail(f"raw links: {json.dumps(raw, default=str)[:300]}")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        _report("3", "do links read back the way relations assumes?",
                f"FAILED — {type(exc).__name__}: {exc}")

    # --- 4. do nested extras survive the service? -------------------------
    try:
        from ..catalog import CatalogRecord

        nested = {
            "optics.defocus": {"value": 1.5e-07, "unit": "m",
                               "term_iri": "https://example.org/defocus"},
            "optics.absent": {"value": None},
        }
        catalog.upsert(
            CatalogRecord(
                identifier=identifier,
                title="nimbus self-check",
                record_type="experiment",
                extras=nested,
            )
        )
        back = catalog.get(identifier)

        defocus = back.extras.get("optics.defocus", {})
        ok = (
            defocus.get("value") == 1.5e-07
            and defocus.get("unit") == "m"
            and defocus.get("term_iri") == "https://example.org/defocus"
        )
        if ok:
            _report("4", "do nested extras survive the service?",
                    "OK — value, unit and term_iri all returned unchanged.")
        else:
            failures += 1
            _report("4", "do nested extras survive the service?",
                    f"FAILED — got {json.dumps(defocus, default=str)[:120]}")
            _detail("term_iri is what makes a record readable outside this")
            _detail("instance. Losing it makes the deposit local-only.")

        if "optics.absent" in back.extras:
            _detail("An honest null keeps its key (value dropped) — expected.")
        else:
            failures += 1
            _detail("WARNING: a null-valued field lost its KEY entirely.")
            _detail("'recorded and absent' is then indistinguishable from")
            _detail("'never considered'.")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        _report("4", "do nested extras survive the service?",
                f"FAILED — {type(exc).__name__}: {exc}")

    # --- cleanup ----------------------------------------------------------
    _say()
    if args.keep:
        _say(f"left behind: {identifier} and {other}")
    else:
        for name in (identifier, other):
            try:
                record = manager.record(identifier=name, create=False)
                if record is not None and hasattr(record, "delete"):
                    record.delete()
                    _say(f"deleted {name}")
                else:
                    _say(f"could not delete {name} — remove it by hand")
            except Exception as exc:  # noqa: BLE001
                _say(f"could not delete {name}: {exc} — remove it by hand")

    _say("\n" + "=" * 62)
    if failures:
        _say(f"{failures} assumption(s) did NOT hold. Send this output back "
             "before depositing anything real — a deposit built on a wrong "
             "assumption looks correct and is not.")
        return 1
    _say("Every assumption held. KadiCatalog's double matches this instance.")
    return 0


# --- Dataerai -------------------------------------------------------------------


def _check_dataerai(config: Any, args: argparse.Namespace) -> int:
    """The read-only Dataerai check, or ``--places``. 0 good, 1 found a fault, 2 misconfigured.

    No token is read here. Each step is one operation of ``DataeraiInstance``,
    which asks for the token itself and forgets it at the step's end, and
    hands back what it read already made safe to show; so a stored sign-in's
    token, which may change between steps, is never held by the check.
    """
    from ..catalog.backends.dataerai import DataeraiInstance
    from ..catalog.backends.dataerai_http import DataeraiError
    from ..catalog.backends.dataerai_signin import (
        FROM_VARIABLE,
        SIGN_IN_COMMAND,
        SignInError,
        describe_source,
        token_source,
    )
    from ..catalog.config import (
        DATAERAI_COLLECTION_ENV_VAR,
        DATAERAI_PROJECT_ENV_VAR,
        PAT_ENV_VAR,
        CatalogConfigError,
        shown,
    )

    if args.write or args.keep:
        _say(
            "The probes that write (--write) are not built for Dataerai in this "
            "version of nimbus, and nothing was sent. Run nimbus check-catalog "
            "without --write to check the instance and see where deposits will "
            "land."
        )
        return 2

    _say(f"catalog: {shown(config.host, 200)} (Dataerai)")
    if not args.places:
        try:
            project_id, collection_id = config.require_dataerai_place()
        except CatalogConfigError as exc:
            _say(f"  {exc}")
            return 2

    source = token_source()
    _say(f"token: from {describe_source(source)}")
    instance = DataeraiInstance(config)

    def refused(exc: Exception, what: str) -> str:
        """Why a read failed, in the words that fix it."""
        if isinstance(exc, SignInError):
            return str(exc)
        if getattr(exc, "status", None) == 401:
            if source == FROM_VARIABLE:
                return (
                    f"the token was refused or has expired (401). Make a new one "
                    f"in Dataerai's web app and set it in {PAT_ENV_VAR}."
                )
            return (
                f"the token of the stored sign-in was refused or has expired "
                f"(401). Sign in again on this PC with `{SIGN_IN_COMMAND}`, or "
                f"set a token in {PAT_ENV_VAR}."
            )
        if getattr(exc, "status", None) == 403:
            return (
                f"the instance refused {what} (403): "
                f"{getattr(exc, 'detail', None) or 'it gave no reason'}"
            )
        return str(exc)

    if args.places:
        return _dataerai_places(config, instance, refused)

    # Everything shown below came from DataeraiInstance already made safe to
    # show, or from the environment; it is shown through shown once more,
    # which looks for the variable's token, and cut to fit a line.
    # 0. the token
    try:
        me = instance.me()
    except (DataeraiError, SignInError) as exc:
        _report("0", "is the token accepted?", f"FAILED — {refused(exc, 'the token')}")
        return 1
    _report("0", "is the token accepted?",
            f"OK — the token was accepted (from {describe_source(source)}); "
            f"signed in as {shown(me.name, 120)}.")
    _detail("This does not prove the token may write: a token without the write")
    _detail("scope is refused at the first deposit.")

    failures = 0

    # 1. the project
    project = None
    question = f"can the token see the project ({DATAERAI_PROJECT_ENV_VAR})?"
    try:
        project = instance.project(project_id)
    except (DataeraiError, SignInError) as exc:
        failures += 1
        _report("1", question, f"FAILED — {refused(exc, 'the project')}")
    else:
        if project is None:
            failures += 1
            _report("1", question,
                    f"FAILED — {DATAERAI_PROJECT_ENV_VAR} {shown(project_id, 40)} was not "
                    "found, or is not visible to this token (404).")
            _detail("nimbus check-catalog --places lists the projects it can see.")
        else:
            _report("1", question,
                    f"OK — {shown(project.id, 40)}: {shown(project.name, 120)}")

    # 2. the parent collection, and that the project owns it
    collection = None
    question = f"can the token see the parent collection ({DATAERAI_COLLECTION_ENV_VAR})?"
    try:
        collection = instance.collection(collection_id)
    except (DataeraiError, SignInError) as exc:
        failures += 1
        _report("2", question, f"FAILED — {refused(exc, 'the collection')}")
    else:
        if collection is None:
            failures += 1
            _report("2", question,
                    f"FAILED — {DATAERAI_COLLECTION_ENV_VAR} {shown(collection_id, 40)} was "
                    "not found, or is not visible to this token (404).")
            _detail("nimbus check-catalog --places lists the project's collections.")
        elif collection.owner_project != project_id:
            # Assets are owned by the project and placed under the parent; a
            # collection of another project is a deposit landing somewhere
            # nobody configured, so it is a fault and not a detail.
            failures += 1
            owner = shown(collection.owner_project or "no project", 60)
            _report("2", question,
                    f"FAILED — {shown(collection.name, 120)} belongs to "
                    f"{owner}, not to {DATAERAI_PROJECT_ENV_VAR} {shown(project_id, 40)}.")
            _detail(f"{DATAERAI_COLLECTION_ENV_VAR} must name a collection that")
            _detail(f"the project of {DATAERAI_PROJECT_ENV_VAR} owns.")
        else:
            _report("2", question,
                    f"OK — {shown(collection.id, 40)}: {shown(collection.name, 120)}, "
                    "owned by that project, is the parent collection.")
            _detail("Each sample's runs go in a collection of the sample's name")
            _detail("under it, made at that sample's first deposit; a record with")
            _detail("no sample goes in the parent itself.")

    _say("\n" + "=" * 62)
    if failures:
        _say(f"{failures} check(s) did NOT hold. Nothing was written; fix the "
             "variable named above and run nimbus check-catalog again.")
        return 1
    _say(
        f"Deposits will land at {shown(config.host, 200)}, in project "
        f"{shown(project.name, 120)} ({shown(project.id, 40)}): each sample's runs "
        f"in a collection of its name under the parent collection "
        f"{shown(collection.name, 120)} ({shown(collection.id, 40)})."
    )
    _say(
        "Only reads were sent. The probes that write were not run: "
        "nimbus check-catalog --write is not built for Dataerai in this version."
    )
    return 0


def _under(collection_id: str, parents: dict[str, str | None], ancestor: str) -> bool:
    """Whether the collection lies, at any depth, under ``ancestor``, by the parents listed.

    Walked by ``parent_id`` within one project's listing, which holds every
    collection of the chain (a child is owned by its parent's project), and
    for no more steps than the listing has collections, so a listing whose
    parents run in a circle ends.
    """
    seen = collection_id
    for _ in range(len(parents)):
        seen = parents.get(seen)
        if seen is None:
            return False
        if seen == ancestor:
            return True
    return False


def _dataerai_places(config: Any, instance: Any, refused: Any) -> int:
    """``--places``: every project the token sees, and the configured project's collections.

    Each collection is printed with the collection it lies in, or as at the
    top level. With the parent collection set, it is marked as the one in
    use, and the collections under it, one for each sample, are counted and
    not listed: there may be thousands, and none is a place to configure.

    **A listing that stopped before its end is printed as far as it was
    read, and said to be cut**: a person looking for an ID may find it
    there, and is told it is not all the token can see; the check then
    exits 1. Each item is one line, at most 40 characters of its ID and 120
    of its name.
    """
    from ..catalog.backends.dataerai import ListingCut
    from ..catalog.backends.dataerai_http import DataeraiError
    from ..catalog.backends.dataerai_signin import SignInError
    from ..catalog.config import DATAERAI_COLLECTION_ENV_VAR, shown

    def _cut(exc: ListingCut, what: str) -> None:
        if exc.places:
            _say(f"\n{what} read before the listing stopped ({len(exc.places)}). "
                 "The list is cut: it is not all this token can see.")
            for place in exc.places:
                _say(f"  {shown(place.id, 40)}  {shown(place.name, 120)}")

    try:
        projects = instance.projects()
    except ListingCut as exc:
        _cut(exc, "Projects")
        _say(f"  could not list every project: {refused(exc, 'the listing')}")
        return 1
    except (DataeraiError, SignInError) as exc:
        _say(f"  could not list the projects: {refused(exc, 'the listing')}")
        return 1
    _say(f"\nProjects this token can see ({len(projects)}), for "
         "NIMBUS_CATALOG_DATAERAI_PROJECT:")
    for place in projects:
        access = f"  [{shown(place.access, 20)}]" if place.access else ""
        _say(f"  {shown(place.id, 40)}  {shown(place.name, 120)}{access}")
    if not projects:
        _say("  (none)")

    if not config.dataerai_project:
        _say("\nSet NIMBUS_CATALOG_DATAERAI_PROJECT to one of these, and run "
             "--places again to list its collections.")
        return 0
    try:
        collections = instance.collections_of(config.dataerai_project)
    except ListingCut as exc:
        _cut(exc, f"Collections of project {shown(config.dataerai_project, 40)}")
        _say(f"  could not list every collection: {refused(exc, 'the listing')}")
        return 1
    except (DataeraiError, SignInError) as exc:
        _say(f"  could not list the collections: {refused(exc, 'the listing')}")
        return 1

    parents = {place.id: place.parent for place in collections}
    titles = {place.id: place.name for place in collections}
    in_use = (config.dataerai_collection or "").lower() or None
    under = ([p for p in collections if _under(p.id, parents, in_use)] if in_use else [])
    hidden = {p.id for p in under}
    _say(f"\nCollections of project {shown(config.dataerai_project, 40)} ({len(collections)}), "
         f"for {DATAERAI_COLLECTION_ENV_VAR}, the parent of each sample's collection:")
    for place in collections:
        if place.id in hidden:
            continue
        if place.parent is None:
            where = "top level"
        elif place.parent in titles:
            where = f"under {shown(titles[place.parent], 60)}"
        else:
            where = f"under {shown(place.parent, 40)}"
        line = f"  {shown(place.id, 40)}  {shown(place.name, 120)}  ({where})"
        if place.id == in_use:
            line += (f"  <- the parent in use ({DATAERAI_COLLECTION_ENV_VAR}), "
                     f"with {len(under)} collection(s) under it, one for each "
                     "sample, not listed")
        _say(line)
    if not collections:
        _say("  (none)")
    if in_use and in_use not in titles:
        _say(f"\n{DATAERAI_COLLECTION_ENV_VAR} {shown(in_use, 40)} is not among them; "
             "nimbus check-catalog says why.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
