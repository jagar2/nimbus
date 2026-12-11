"""First contact with a real catalogue: test the assumptions, then trust it.

For Dataerai (``NIMBUS_CATALOG_BACKEND=dataerai``)::

    nimbus check-catalog --places         # the projects and collections a token sees
    nimbus check-catalog --places --project <ID>   # with personal sign-in: one project's collections
    nimbus check-catalog                  # where deposits will land; reads only
    nimbus check-catalog --write          # every assumption, on two records of its own
    nimbus check-catalog --write --keep   # the same, leaving the two records

Without ``--write`` the Dataerai check reads and never writes: it signs in,
with the token of ``NIMBUS_CATALOG_PAT`` or else Dataerai's stored sign-in for
the host, and says which; reads the configured project and parent collection
by their UUIDs; and prints their names, so a person sees where deposits will
land before the first one is made: each sample's runs in a collection of the
sample's name under the parent, made at that sample's first deposit. It also
says which way a large file will go from this control PC: through Dataerai's
daemon, from the size ``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES`` names,
where the ``dataerai`` extra is installed and its daemon is signed in to this
host as the token's user; otherwise by one upload, whatever its size. Each
fault is named by the variable, or the command, that fixes it. ``--places``
lists what the token can see, and works before the project and the collection
are set, because it is how a person finds them; it tells a parent from a
sample's collection.

``--write`` then tries, against the instance itself, each assumption the
backend and its test double rest on, on two records it makes in a collection
``nimbus-selfcheck`` under the parent, and prints a numbered finding for each,
``OK`` or ``FAILED`` with what was sent and what came back
(``catalog/backends/dataerai_check.py`` says what each tries, and why). Only
``--write`` shows whether the token may write and upload. At its end the two
records are moved to Dataerai's Trash, where they hold their quota until
deleted there, and the collection is left for the next check; ``--keep``
leaves the records too.

With personal sign-in on (``NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1``) the
check is of the logged-in person's own sign-in: it says who is logged in,
which project and parent collection their session names, where their sign-in
store is, and whose Dataerai account the store holds, and fails unless that
is the account the registry binds them to. ``--places`` and ``--write`` then
run with that person's sign-in, and ``--places --project <project ID>`` lists
the collections of the project named, not of the session's: what an
administrator who logged in without a project, before the site's list of
projects exists, reads the IDs for that list with. Such a session deposits
nothing. No token is printed in any of it.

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
        "sign-in, where deposits will land (each sample's runs in a "
        "collection of its name under the parent collection) and which way "
        "a large file will go; reads only, unless --write."
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="run the probes that need to create a record. Kadi: leaves one "
        "behind. Dataerai: two records in a collection nimbus-selfcheck under "
        "the parent, moved to Dataerai's Trash at the end",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="with --write, do not delete the probe records at the end",
    )
    parser.add_argument(
        "--places",
        action="store_true",
        help="Dataerai: list the projects the token can see, and the "
        "collections of NIMBUS_CATALOG_DATAERAI_PROJECT, each with the "
        "collection it lies in; reads only",
    )
    parser.add_argument(
        "--project", metavar="ID",
        help="Dataerai with personal sign-in, with --places: list the collections of "
        "this project (its ID, as --places lists it) and not of the session's; for "
        "whoever writes the site's list of projects",
    )
    args = parser.parse_args(argv)
    if args.places and args.write:
        # Refused, not read as one of the two: --places lists and writes
        # nothing, so a person who gave both would see a listing and believe
        # the instance had been tried.
        _say(
            "--places and --write were given together, and nothing was sent. "
            "--places only lists the projects and collections a token sees; "
            "--write tries the instance on two records of its own. Run "
            "nimbus check-catalog --places, and then nimbus check-catalog --write."
        )
        return 2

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
    if args.places or args.project is not None:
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
    from ..catalog.backends.dataerai_http import DataeraiError, refused_for_the_account
    from ..catalog.backends.dataerai_signin import (
        FROM_VARIABLE,
        SignInError,
        describe_source,
        sign_in_command,
        token_source,
    )
    from ..catalog.config import (
        DATAERAI_COLLECTION_ENV_VAR,
        DATAERAI_PROJECT_ENV_VAR,
        PAT_ENV_VAR,
        CatalogConfigError,
        shown,
    )

    _say(f"catalog: {shown(config.host, 200)} (Dataerai)")
    person = None
    of_project = getattr(args, "project", None)
    if of_project is not None:
        from ..catalog.config import _UUID_RE

        if not (args.places and config.dataerai_personal):
            _say("--project names the project whose collections --places lists, with "
                 "personal sign-in on; without it the project is "
                 f"{DATAERAI_PROJECT_ENV_VAR}. Nothing was sent.")
            return 2
        if not _UUID_RE.fullmatch(of_project):
            _say("--project takes a project's ID, a UUID, as `nimbus check-catalog "
                 "--places` lists them. Nothing was sent.")
            return 2
    if config.dataerai_personal:
        person, code = _dataerai_person(config, places=args.places)
        if person is None:
            return code
        from ..catalog.backends import dataerai_personal

        config = dataerai_personal.placed(config, person)
        if of_project is not None:
            # Listed for whoever writes the site's list: any project the
            # person can see, and no parent collection marked as in use.
            import dataclasses

            config = dataclasses.replace(config, dataerai_project=of_project.lower(),
                                         dataerai_collection=None)
    if not args.places:
        try:
            project_id, collection_id = config.require_dataerai_place()
        except CatalogConfigError as exc:
            _say(f"  {exc}")
            return 2

    source = token_source()
    if person is not None:
        whose = f"{person.username}'s own Dataerai sign-in, in their store on this PC"
        _say(f"token: from {whose}")
        instance = dataerai_personal.instance(config, person)
        session_project = person.project.name if person.project is not None else None
        project_named = f"the session's project {session_project!r}"
        collection_named = f"the parent collection of {session_project!r}"
    else:
        whose = describe_source(source, config.host)
        _say(f"token: from {whose}")
        instance = DataeraiInstance(config)
        project_named = DATAERAI_PROJECT_ENV_VAR
        collection_named = DATAERAI_COLLECTION_ENV_VAR

    def refused(exc: Exception, what: str) -> str:
        """Why a read failed, in the words that fix it."""
        if isinstance(exc, SignInError):
            return str(exc)
        if getattr(exc, "status", None) == 401 and person is not None:
            return (
                f"the sign-in of {person.username} was refused or has expired (401). "
                f"Log in again with `{dataerai_personal.login_command(person.username, person.project.name)}`, "
                f"which runs Dataerai's own `{sign_in_command(config.host)}` into their store."
            )
        if getattr(exc, "status", None) == 401:
            if source == FROM_VARIABLE:
                return (
                    f"the token was refused or has expired (401). Make a new one "
                    f"in Dataerai's web app and set it in {PAT_ENV_VAR}."
                )
            return (
                f"the token of the stored sign-in was refused or has expired "
                f"(401). Sign in again on this PC with `{sign_in_command(config.host)}`, or "
                f"set a token in {PAT_ENV_VAR}."
            )
        if getattr(exc, "status", None) == 403:
            if refused_for_the_account(exc):
                # The token's scope or its user's terms, not this object:
                # the message says which, and what to do.
                return str(exc)
            return (
                f"the instance refused {what} (403): "
                f"{getattr(exc, 'detail', None) or 'it gave no reason'}"
            )
        return str(exc)

    if args.places:
        return _dataerai_places(config, instance, refused, person=person)

    # Everything shown below came from DataeraiInstance already made safe to
    # show, or from the environment; it is shown through shown once more,
    # which looks for the variable's token, and cut to fit a line.
    # 0. the token
    try:
        me = instance.account() if person is not None else instance.me()
    except (DataeraiError, SignInError) as exc:
        _report("0", "is the token accepted?", f"FAILED — {refused(exc, 'the token')}")
        return 1
    if person is not None:
        # instance.account() was answered, so the sign-in was shown to be
        # the bound account's before this request was sent with it.
        _report("0", "is the token accepted?",
                f"OK — the token was accepted (from {whose}); it is the Dataerai account "
                f"{shown(me.name or '(no display name)', 120)} ({shown(me.id, 40)}), the one "
                f"{person.username} is bound to: the binding holds.")
    else:
        _report("0", "is the token accepted?",
                f"OK — the token was accepted (from {whose}); "
                f"signed in as {shown(me.name, 120)}.")
    _detail("This does not prove the token may write: a token without the write")
    _detail("scope is refused at the first deposit.")

    failures = 0

    # 1. the project
    project = None
    question = f"can the token see the project ({project_named})?"
    try:
        project = instance.project(project_id)
    except (DataeraiError, SignInError) as exc:
        failures += 1
        _report("1", question, f"FAILED — {refused(exc, 'the project')}")
    else:
        if project is None:
            failures += 1
            _report("1", question,
                    f"FAILED — {project_named} {shown(project_id, 40)} was not "
                    "found, or is not visible to this token (404).")
            _detail("nimbus check-catalog --places lists the projects it can see.")
        else:
            _report("1", question,
                    f"OK — {shown(project.id, 40)}: {shown(project.name, 120)}")

    # 2. the parent collection, and that the project owns it
    collection = None
    question = f"can the token see the parent collection ({collection_named})?"
    try:
        collection = instance.collection(collection_id)
    except (DataeraiError, SignInError) as exc:
        failures += 1
        _report("2", question, f"FAILED — {refused(exc, 'the collection')}")
    else:
        if collection is None:
            failures += 1
            _report("2", question,
                    f"FAILED — {collection_named} {shown(collection_id, 40)} was "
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
                    f"{owner}, not to {project_named} {shown(project_id, 40)}.")
            _detail(f"{collection_named} must name a collection that")
            _detail(f"the project of {project_named} owns.")
        else:
            _report("2", question,
                    f"OK — {shown(collection.id, 40)}: {shown(collection.name, 120)}, "
                    "owned by that project, is the parent collection.")
            _detail("Each sample's runs go in a collection of the sample's name")
            _detail("under it, made at that sample's first deposit; a record with")
            _detail("no sample goes in the parent itself.")

    if failures:
        _say("\n" + "=" * 62)
        _say(f"{failures} check(s) did NOT hold. Nothing was written; fix the "
             "variable named above and run nimbus check-catalog again.")
        if args.write:
            _say("The probes that write were not run: what is above must hold first.")
        return 1

    daemon = _dataerai_uploads(config, instance, person=person)

    _say("\n" + "=" * 62)
    _say(
        f"Deposits will land at {shown(config.host, 200)}, in project "
        f"{shown(project.name, 120)} ({shown(project.id, 40)}): each sample's runs "
        f"in a collection of its name under the parent collection "
        f"{shown(collection.name, 120)} ({shown(collection.id, 40)})."
    )
    if not args.write:
        _say(
            "Only reads were sent. The probes that write were not run: "
            "nimbus check-catalog --write runs them. It makes two records, "
            f"{PROBE_PREFIX}-<time>, in a collection {PROBE_PREFIX} under the parent, "
            "and moves the records to Dataerai's Trash at its end."
        )
        return 0
    return _dataerai_write(config, keep=args.keep, daemon=daemon, person=person)


def _dataerai_person(config: Any, *, places: bool = False) -> tuple[Any, int]:
    """With personal sign-in on: say who is logged in, their project, their store and their binding.

    The person (``dataerai_personal.Person``) and 0, or ``None`` and the
    exit code where there is nobody a deposit could go with: 2 for a
    configuration that is wrong (the projects file), 1 for anything a login
    mends. An ended session is signed out of Dataerai first. Nothing is
    sent from here; whose account the store's sign-in is, is asked by the
    check's first request.

    ``places`` is ``--places``, which lists what the person can see and
    needs no project: an administrator runs it to write the site's list of
    projects, before there is one to pick from.
    """
    from ..catalog.backends import dataerai_personal
    from ..catalog.backends.dataerai_signin import SignInError
    from ..catalog.config import (
        DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
        DATAERAI_PROJECTS_FILE_ENV_VAR,
        CatalogConfigError,
        dataerai_projects_path,
        shown,
    )
    from ..metadata.operator import read_session as operator_session
    from ..metadata.operator import read_users

    _say(f"personal sign-in: on ({DATAERAI_PERSONAL_SIGN_IN_ENV_VAR}=1): each deposit goes "
         "with the logged-in person's own Dataerai sign-in.")
    ended = dataerai_personal.end_expired_session()
    if ended is not None:
        _say(f"  The session had ended. {ended.said()}")
    try:
        person = dataerai_personal.person_for(config, need_project=not places)
    except CatalogConfigError as exc:
        _say(f"  {exc}")
        return None, 2
    except SignInError as exc:
        _say(f"  {shown(str(exc), 2000)}")
        if places and operator_session() is None:
            _say("  An administrator who is writing the site's list of projects, before "
                 "it exists, logs in without a project: nimbus login username=<you> "
                 "walltime=30m")
        return None, 1
    entry = read_users().get(person.username) or {}
    _say(f"logged in: {person.username} — {shown(entry.get('name', '(no name)'), 120)}")
    if person.project is None:
        _say("project: none (the session names no project of the site's list, "
             f"{DATAERAI_PROJECTS_FILE_ENV_VAR}: {shown(dataerai_projects_path(), 300)}); "
             "nothing can be deposited with this session")
    else:
        _say(f"project: {person.project.name} (project {person.project.project}, parent "
             f"collection {person.project.collection}), from the site's list "
             f"({DATAERAI_PROJECTS_FILE_ENV_VAR}: {shown(dataerai_projects_path(), 300)})")
    _say(f"bound to: the Dataerai account "
         f"{shown(person.account_name or '(no display name)', 120)} ({person.user_id}) at "
         f"{person.origin}")
    _say(f"sign-in store: {shown(str(person.store.path), 300)}")
    return person, 0


def _dataerai_uploads(config: Any, instance: Any, *, person: Any = None) -> bool:
    """Say how a large file will go from this control PC; whether Dataerai's daemon can be used.

    Asks the daemon whom it is signed in as, as an upload would
    (``dataerai_daemon.reach``), and starts no upload. Without the
    ``dataerai`` extra every file goes by one presigned ``PUT``, whatever its
    size, which the storage may refuse for its size (Q18); with it, a file at
    or above the threshold goes through the daemon where it is signed in to
    this host as the token's user, and otherwise by ``PUT``, with a warning.
    Neither is a fault of the instance, so neither fails the read-only check;
    ``--write`` tries the daemon where the extra is installed.
    """
    from ..catalog.backends import dataerai_daemon
    from ..catalog.config import DATAERAI_DAEMON_MIN_BYTES_ENV_VAR

    threshold = config.daemon_min_bytes
    if person is not None:
        reached = dataerai_daemon.reach(config.host, lambda: person.user_id, personal=person)
    else:
        reached = dataerai_daemon.reach(config.host, lambda: instance.me().id)
    _say("\nLarge files from this control PC:")
    if reached.daemon is None and reached.why_not is None:
        _detail("The dataerai extra is not installed (pip install 'nimbus[dataerai]'), so")
        _detail("Dataerai's daemon is not used: every file will go by a single upload")
        _detail("(one presigned PUT), whatever its size. The storage may refuse a file")
        _detail("for its size; the extra allows larger files, through the daemon.")
        return False
    if reached.daemon is None:
        _detail(f"Dataerai's daemon will not be used: {reached.why_not}.")
        _detail("Every file will go by a single upload (one presigned PUT), whatever")
        _detail("its size, and each large one with a warning saying why.")
        return True
    reached.daemon.close()
    _detail(f"Files at or above {threshold} bytes ({DATAERAI_DAEMON_MIN_BYTES_ENV_VAR})")
    _detail("will go through Dataerai's daemon, which is signed in to this host as")
    _detail("the token's user; smaller ones by a single upload (one presigned PUT).")
    return True


def _dataerai_write(config: Any, *, keep: bool, daemon: bool, person: Any = None) -> int:
    """``--write``: each assumption tried on two records of the check's own, then cleaned up.

    The findings are numbered 1 to 8, and 9 where the ``dataerai`` extra is
    installed (``dataerai_check``); each says ``OK``, or ``FAILED`` with
    what was sent and what came back. Every probe is tried, whatever failed
    before it, unless a refusal every write would meet stopped them; the
    clean-up is tried in any case. 0 when every finding held, 1 otherwise.
    """
    from ..catalog.backends.dataerai import DataeraiCatalog
    from ..catalog.backends.dataerai_check import PROBE_COLLECTION, FirstContact

    if person is not None:
        from ..catalog.backends import dataerai_personal

        probe = FirstContact(dataerai_personal.backend(config, person=person))
    else:
        probe = FirstContact(DataeraiCatalog(config))
    _say(f"\nThe probes that write, on two records, {probe.identifier} and {probe.other},")
    _say(f"in a collection {PROBE_COLLECTION} under the parent collection:")
    failures = 0
    try:
        for finding in probe.findings(daemon=daemon):
            verdict = ("OK — " if finding.held else "FAILED — ") + finding.verdict
            _report(str(finding.number), finding.question, verdict)
            for line in finding.details:
                _detail(line)
            failures += 0 if finding.held else 1
        if not daemon:
            _say("\nThe dataerai extra is not installed, so Dataerai's daemon was not tried.")
    finally:
        _say()
        for line in probe.clean_up(keep=keep):
            _say(line)

    _say("\n" + "=" * 62)
    if failures:
        _say(f"{failures} assumption(s) did NOT hold. Send this output back before "
             "depositing anything real: a deposit built on a wrong assumption looks "
             "correct and is not.")
        return 1
    _say("Every assumption held. This instance behaves as nimbus's Dataerai backend "
         "and its test double assume.")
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


def _dataerai_places(config: Any, instance: Any, refused: Any, *, person: Any = None) -> int:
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

    # With personal sign-in the place is an entry of the site's list, and
    # the one in use is the session's.
    named = ("the session's parent collection" if person is not None
             else DATAERAI_COLLECTION_ENV_VAR)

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
         + ("'project' in an entry of the site's list:" if person is not None
            else "NIMBUS_CATALOG_DATAERAI_PROJECT:"))
    for place in projects:
        access = f"  [{shown(place.access, 20)}]" if place.access else ""
        _say(f"  {shown(place.id, 40)}  {shown(place.name, 120)}{access}")
    if not projects:
        _say("  (none)")

    if not config.dataerai_project:
        if person is not None:
            _say("\nnimbus check-catalog --places --project <ID> lists the collections "
                 "of one of these: an entry of the site's list is a project's ID and the "
                 "ID of the collection its runs go under.")
        else:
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
    # The check's own collection lies under the parent too (--write makes it),
    # and is no sample's: counted apart, so the number said to be samples is.
    own = [p for p in under if p.parent == in_use and p.name == PROBE_PREFIX]
    samples = len(under) - len(own)
    _say(f"\nCollections of project {shown(config.dataerai_project, 40)} ({len(collections)}), "
         f"for {named}, the parent of each sample's collection:")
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
            line += (f"  <- the parent in use ({named}), "
                     f"with {samples} collection(s) under it, one for each "
                     "sample, not listed"
                     + (f", and the check's own {PROBE_PREFIX}" if own else ""))
        _say(line)
    if not collections:
        _say("  (none)")
    if in_use and in_use not in titles:
        _say(f"\n{named} {shown(in_use, 40)} is not among them; "
             "nimbus check-catalog says why.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
