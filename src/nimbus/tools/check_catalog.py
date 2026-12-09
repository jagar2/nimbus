"""First contact with a real catalogue: test the assumptions, then trust it.

For Dataerai (``NIMBUS_CATALOG_BACKEND=dataerai``)::

    nimbus check-catalog --places         # the projects and collections a token sees
    nimbus check-catalog                  # where deposits will land; reads only

The Dataerai check reads and never writes: it signs in with the token, reads
the configured project and collection by their UUIDs, and prints their names,
so a person sees where deposits will land before the first one is made. Each
fault is named by the variable that fixes it. ``--places`` lists what the
token can see, and works before the project and the collection are set,
because it is how a person finds them. The probes that write are not built for
Dataerai in this version.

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
    no character. A character the stream cannot take is written as its
    escape (``\\u2082``) rather than ending the check in a traceback, so the
    check's verdict always arrives and nothing is silently dropped. Text the
    stream can encode is printed exactly as before.
    """
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    escaped = False
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        text, escaped = text.encode(encoding, "backslashreplace").decode(encoding), True
    except LookupError:
        text, escaped = text.encode("ascii", "backslashreplace").decode("ascii"), True
    if escaped:
        # Escaping changed the text after it was searched for the token, and
        # an escape is itself text a token could be made of.
        # Through config.hidden, as everything shown goes through config:
        # every run of the token in any case, not the token whole only.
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
        "(NIMBUS_CATALOG_BACKEND=dataerai): that the token is accepted and "
        "where deposits will land; reads only."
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
        "collections of NIMBUS_CATALOG_DATAERAI_PROJECT; reads only",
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
    """The read-only Dataerai check, or ``--places``. 0 good, 1 found a fault, 2 misconfigured."""
    from ..catalog.backends.dataerai import DataeraiInstance
    from ..catalog.backends.dataerai_http import DataeraiError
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
    try:
        token = config.token
    except RuntimeError as exc:
        _say(f"  {exc}")
        return 2

    def show(text: object, limit: int) -> str:
        # Every word the instance says, and every value a person set, goes
        # through this: a name in a 2xx answer as much as an error's detail.
        # The instance holds the token and may repeat it anywhere, and this
        # output is pasted into reports.
        return shown(text, limit, token=token)
    if not args.places:
        try:
            project_id, collection_id = config.require_dataerai_place()
        except CatalogConfigError as exc:
            _say(f"  {exc}")
            return 2

    instance = DataeraiInstance(config)

    def refused(exc: DataeraiError, what: str) -> str:
        """Why a read failed, in the words that fix it."""
        if exc.status == 401:
            return (
                f"the token was refused or has expired (401). Make a new one "
                f"in Dataerai's web app and set it in {PAT_ENV_VAR}."
            )
        if exc.status == 403:
            return (
                f"the instance refused {what} (403): "
                f"{exc.detail or 'it gave no reason'}"
            )
        return str(exc)

    if args.places:
        return _dataerai_places(config, instance, refused, show)

    # 0. the token
    try:
        me = instance.me()
    except DataeraiError as exc:
        _report("0", "is the token accepted?", f"FAILED — {refused(exc, 'the token')}")
        return 1
    # Text only: str() of a list or an object would quote the strings in it,
    # changing them before they are searched for the token.
    who = next((show(me[key], 120) for key in ("name", "email", "id")
                if isinstance(me.get(key), str) and me[key]), "")
    _report("0", "is the token accepted?", f"OK — the token was accepted; signed in as {who}.")
    _detail("This does not prove the token may write: a token without the write")
    _detail("scope is refused at the first deposit.")

    failures = 0

    # 1. the project
    project = None
    question = f"can the token see the project ({DATAERAI_PROJECT_ENV_VAR})?"
    try:
        project = instance.project(project_id)
    except DataeraiError as exc:
        failures += 1
        _report("1", question, f"FAILED — {refused(exc, 'the project')}")
    else:
        if project is None:
            failures += 1
            _report("1", question,
                    f"FAILED — {DATAERAI_PROJECT_ENV_VAR} {show(project_id, 40)} was not "
                    "found, or is not visible to this token (404).")
            _detail("nimbus check-catalog --places lists the projects it can see.")
        else:
            _report("1", question,
                    f"OK — {show(project.id, 40)}: {show(project.name, 120)}")

    # 2. the collection, and that the project owns it
    collection = None
    question = f"can the token see the collection ({DATAERAI_COLLECTION_ENV_VAR})?"
    try:
        collection = instance.collection(collection_id)
    except DataeraiError as exc:
        failures += 1
        _report("2", question, f"FAILED — {refused(exc, 'the collection')}")
    else:
        if collection is None:
            failures += 1
            _report("2", question,
                    f"FAILED — {DATAERAI_COLLECTION_ENV_VAR} {show(collection_id, 40)} was "
                    "not found, or is not visible to this token (404).")
            _detail("nimbus check-catalog --places lists the project's collections.")
        elif (collection.owner_project or "").lower() != project_id:
            # Assets are owned by the project and placed in the collection; a
            # collection of another project is a deposit landing somewhere
            # nobody configured, so it is a fault and not a detail.
            failures += 1
            owner = show(collection.owner_project or "no project", 60)
            _report("2", question,
                    f"FAILED — {show(collection.name, 120)} belongs to "
                    f"{owner}, not to {DATAERAI_PROJECT_ENV_VAR} {show(project_id, 40)}.")
        else:
            _report("2", question,
                    f"OK — {show(collection.id, 40)}: {show(collection.name, 120)}, "
                    "owned by that project.")

    _say("\n" + "=" * 62)
    if failures:
        _say(f"{failures} check(s) did NOT hold. Nothing was written; fix the "
             "variable named above and run nimbus check-catalog again.")
        return 1
    _say(
        f"Deposits will land at {show(config.host, 200)}, in project "
        f"{show(project.name, 120)} ({show(project.id, 40)}), collection "
        f"{show(collection.name, 120)} ({show(collection.id, 40)})."
    )
    _say(
        "Only reads were sent. The probes that write were not run: "
        "nimbus check-catalog --write is not built for Dataerai in this version."
    )
    return 0


def _dataerai_places(config: Any, instance: Any, refused: Any, show: Any) -> int:
    """``--places``: every project the token sees, and the configured project's collections."""
    from ..catalog.backends.dataerai_http import DataeraiError

    try:
        projects = instance.projects()
    except DataeraiError as exc:
        _say(f"  could not list the projects: {refused(exc, 'the listing')}")
        return 1
    _say(f"\nProjects this token can see ({len(projects)}), for "
         "NIMBUS_CATALOG_DATAERAI_PROJECT:")
    for place in projects:
        access = f"  [{show(place.access, 20)}]" if place.access else ""
        _say(f"  {show(place.id, 40)}  {show(place.name, 120)}{access}")
    if not projects:
        _say("  (none)")

    if not config.dataerai_project:
        _say("\nSet NIMBUS_CATALOG_DATAERAI_PROJECT to one of these, and run "
             "--places again to list its collections.")
        return 0
    try:
        collections = instance.collections_of(config.dataerai_project)
    except DataeraiError as exc:
        _say(f"  could not list the collections: {refused(exc, 'the listing')}")
        return 1
    _say(f"\nCollections of project {show(config.dataerai_project, 40)} ({len(collections)}), "
         "for NIMBUS_CATALOG_DATAERAI_COLLECTION:")
    for place in collections:
        _say(f"  {show(place.id, 40)}  {show(place.name, 120)}")
    if not collections:
        _say("  (none)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
