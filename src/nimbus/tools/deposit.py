"""Deposit an already-archived run into the catalog.

    export NIMBUS_CATALOG_HOST=https://kadi.example.org
    export NIMBUS_CATALOG_PAT=...
    nimbus deposit /data/nimbus/fkf-c-20260826-01/run-20260826T141500-a1b2c3

or, into Dataerai, with ``NIMBUS_CATALOG_BACKEND=dataerai`` and the project
and parent collection set as well (``nimbus check-catalog --places`` lists
them); without ``NIMBUS_CATALOG_PAT`` the token is Dataerai's stored sign-in.

**This is what makes a swallowed deposit failure acceptable.** A run deposits
itself on completion, and if the catalog is unreachable the acquisition is
kept and the failure recorded rather than raised — because the archive is
already on disk and losing it to a network blip would be absurd. That trade is
only defensible if the deposit can be redone, which is this.

With personal sign-in on (``NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1``) the
deposit is the logged-in person's, with their own Dataerai sign-in, **into the
project the run's manifest records** (``dataerai``, written when the run was
acquired), never silently into whatever project the session names now: a
difference is said, and the manifest's is used. A manifest that names no
project, from before the switch, goes into the session's, and the manifest
then records where it went. Where the person depositing is not the one who
acquired, the record says both.

**A run already deposited somewhere is never deposited somewhere else by
this command** (the rule, in every mode):

* the place is the manifest's ``dataerai``, or else where the manifest's own
  ``deposit`` says the run went (a run begun with nobody logged in and
  deposited at its end by whoever logged in meanwhile);
* with personal sign-in **off**, a manifest that names a Dataerai place
  other than the PC-wide one (``NIMBUS_CATALOG_DATAERAI_PROJECT`` and
  ``_COLLECTION`` at ``NIMBUS_CATALOG_HOST``) is refused: the run was
  acquired for a person's project, and sending it to the PC's would make a
  second record of it there;
* with personal sign-in **on**, a manifest whose deposit succeeded and
  names no place (deposited before the switch, with the PC's credential) is
  refused too, since the session's project may not be where it lies. The
  person says where it belongs, once, by name: ``nimbus deposit <run>
  --project <name of the site's list>``, and the manifest records it from
  then on. ``--project`` never moves a run whose manifest names a place:
  that is refused, and moving a record is done in Dataerai.

Safe to run repeatedly. The record identifier derives from the sample and run,
so ``upsert`` updates in place rather than making a second record claiming to
describe the same acquisition.

Also the way to deposit runs acquired before a catalog existed: the record is
rebuilt from the store on disk, not from anything held in memory at
acquisition time, so a run from months ago deposits exactly as a fresh one
does.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..runs.storage import MANIFEST_NAME, STORE_NAME, deposit_run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deposit an archived run into the configured catalog."
    )
    parser.add_argument(
        "run_directory",
        help="the run directory, holding the store and the .nxs",
    )
    parser.add_argument(
        "--project", metavar="NAME",
        help="with personal sign-in to Dataerai: the project of the site's list this run "
        "belongs in, for a run whose manifest names none (one deposited before personal "
        "sign-in was turned on must be given it). Refused where the manifest names "
        "another place",
    )
    args = parser.parse_args(argv)

    directory = Path(args.run_directory).expanduser().resolve()
    if not (directory / STORE_NAME).exists():
        print(
            f"{directory} does not look like a run directory: no {STORE_NAME}. "
            "Point this at one run, not at the data root."
        )
        return 2

    # The sample and run come from the manifest rather than from the path, so a
    # directory that has been moved or renamed still deposits under the identity
    # it was acquired with. A run's identity belongs to the run.
    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.exists():
        print(
            f"{directory} has no {MANIFEST_NAME}, so the sample and run it "
            "belongs to cannot be established. This run predates the manifest "
            "or did not complete."
        )
        return 2

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sample_id, run_id = manifest.get("sample_id"), manifest.get("run_id")
    if not sample_id or not run_id:
        print(f"{MANIFEST_NAME} names no sample_id/run_id; cannot deposit.")
        return 2

    if not manifest.get("complete", False):
        # Refused rather than warned. A partial acquisition deposited as though
        # complete is a catalog entry that misrepresents what happened, and
        # nothing downstream could tell.
        print(
            f"{run_id} did not complete, so it is not deposited. The archive "
            "is a partial acquisition and a catalog record would claim "
            "otherwise."
        )
        return 1

    # The experiment the run was made by, as the run itself wrote it, so a
    # deposit redone weeks later is typed as the run's own deposit was. A
    # manifest that names none, or names it as anything but text, deposits
    # with none: a guess would type the record as a technique it may not be.
    experiment = manifest.get("experiment")
    if not isinstance(experiment, str) or not experiment:
        experiment = None

    print(f"depositing {run_id} ({sample_id}) from {directory} ...")
    placement, refusal = _placement(manifest, args.project)
    if refusal is not None:
        print(f"FAILED: {refusal}")
        return 1
    outcome = deposit_run(
        directory, sample_id=sample_id, run_id=run_id, experiment=experiment,
        **({"placement": placement} if placement is not None else {}),
    )

    if outcome is None:
        print(
            "No catalog is configured, so there is nowhere to deposit. Set "
            "NIMBUS_CATALOG_HOST and NIMBUS_CATALOG_PAT."
        )
        return 2

    if outcome["error"]:
        print(f"FAILED: {outcome['error']}")
        return 1

    print(f"deposited as {outcome['identifier']}")

    # The manifest is rewritten so the run stops looking undeposited. Merged
    # rather than regenerated: everything else in it describes the acquisition
    # and is not this command's to restate.
    manifest["deposit"] = outcome
    if placement is not None and "dataerai" not in manifest and outcome.get("dataerai"):
        # A run from before personal sign-in named no project: it went into
        # the session's, and from now on that is where it belongs.
        manifest["dataerai"] = outcome["dataerai"]
    manifest_path.write_text(
        json.dumps(manifest, indent=2, default=str), encoding="utf-8"
    )
    return 0


def _manifest_place(manifest: dict) -> object:
    """The Dataerai place a manifest names: its ``dataerai``, or else where its own deposit says the run went."""
    place = manifest.get("dataerai")
    if place is None:
        deposit = manifest.get("deposit")
        if isinstance(deposit, dict) and deposit.get("identifier") and not deposit.get("error"):
            place = deposit.get("dataerai")
    return place


def _was_deposited(manifest: dict) -> bool:
    deposit = manifest.get("deposit")
    return bool(isinstance(deposit, dict) and deposit.get("identifier")
                and not deposit.get("error"))


def _placement(manifest: dict, project: str | None = None) -> tuple[dict | None, str | None]:
    """Whom the manifest says the run belongs to and where, and why it is not deposited, where it is not.

    The first is what ``deposit_run`` is given with personal sign-in on
    (``acquired_by``, ``dataerai``), and ``None`` with it off. The second is
    a refusal made here, before anything is sent, by the rule of this
    module's docstring: **a run already deposited somewhere is not deposited
    somewhere else.**

    Says, before anything is sent, how the place was chosen where that is
    not the obvious way: a session whose project is another, a run someone
    else acquired, a manifest that names no project. What else stops the
    deposit is not said here; ``deposit_run`` reports it as the failure it
    is.
    """
    import os

    place = _manifest_place(manifest)
    if os.environ.get("NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN", "") in ("", "0"):
        if project is not None:
            return None, ("--project names a project of the site's list, for a deposit with "
                          "personal sign-in to Dataerai, which is not on "
                          "(NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN). Nothing was sent.")
        return None, _refusal_of_another_place(place)
    placement = {key: manifest[key] for key in ("acquired_by",) if key in manifest}
    if place is not None:
        placement["dataerai"] = place
    try:
        from ..catalog import CatalogConfig
        from ..catalog.backends import dataerai_personal
        from ..catalog.config import read_dataerai_projects, shown

        config = CatalogConfig.from_env()
        if config is None or not config.dataerai_personal:
            if project is not None:
                return None, ("--project is for a deposit into Dataerai with personal "
                              "sign-in, which this configuration is not. Nothing was sent.")
            return None, _refusal_of_another_place(place)
        if project is not None:
            named = read_dataerai_projects().get(project)
            if named is None:
                return placement, (
                    f"--project {shown(project, 64)} is not in the site's list of Dataerai "
                    "projects. Nothing was sent.")
            asked = {"host": dataerai_personal.host_origin(config.host),
                     "project_name": named.name, "project": named.project,
                     "collection": named.collection}
            if place is None:
                placement["dataerai"] = asked
                print(f"  into the project {named.name}, as --project says; the manifest "
                      "named none, and records it from now on")
            elif not (isinstance(place, dict)
                      and str(place.get("project", "")).lower() == named.project
                      and str(place.get("collection", "")).lower() == named.collection):
                return placement, (
                    "the run's manifest already names the Dataerai place it belongs in, and "
                    f"it is not the project {named.name} that --project names. nimbus does "
                    "not deposit a run a second time somewhere else; a record is moved in "
                    "Dataerai itself. Nothing was sent.")
        elif place is None and _was_deposited(manifest):
            return placement, (
                "this run was deposited before (as "
                f"{shown(str(manifest['deposit']['identifier']), 120)}) and its manifest "
                "does not say into which Dataerai project: it was deposited with personal "
                "sign-in off. The session's project may not be where it lies, and nimbus "
                "does not deposit a run a second time somewhere else. Say where it belongs, "
                "by a name of the site's list: nimbus deposit <run> --project <name>. "
                "Nothing was sent.")
        ended = dataerai_personal.end_expired_session()
        if ended is not None:
            print(f"  The session had ended. {ended.said()}")
        person = dataerai_personal.person_for(config, placement)
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return placement, None
    print(f"  as {person.username}, into the project {person.project.name} (project "
          f"{person.project.project}, parent collection {person.project.collection})")
    for note in person.notes:
        print(f"  note: {note}")
    return placement, None


def _refusal_of_another_place(place: object) -> str | None:
    """With personal sign-in off: why a run whose manifest names another Dataerai place is not deposited; else ``None``.

    The manifest's place was recorded with personal sign-in on. With it off
    a deposit goes to the PC-wide place, and where that is not the
    manifest's the run would be deposited a second time, there, with the
    manifest still naming the first. A configuration that is not Dataerai's,
    or is wrong, is not judged here: ``deposit_run`` says what it does.
    """
    if not isinstance(place, dict):
        return None
    try:
        from ..catalog import CatalogConfig
        from ..catalog.backends.dataerai_signin import origin, origin_text
        from ..catalog.config import dataerai_server, shown

        config = CatalogConfig.from_env()
        if config is None or config.backend != "dataerai" or config.dataerai_personal:
            return None
        server = dataerai_server(config.host)
        here = (server.scheme, server.hostname.lower(), server.port)
        there = origin(place["host"]) if isinstance(place.get("host"), str) else None
        same_host = place.get("host") is None or here == there
        same_place = (
            str(place.get("project", "")).lower() == (config.dataerai_project or "").lower()
            and str(place.get("collection", "")).lower()
            == (config.dataerai_collection or "").lower())
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return None
    if same_host and same_place:
        return None
    name = place.get("project_name")
    named = f" {shown(name, 64)!r}" if isinstance(name, str) and name else ""
    where = shown(origin_text(*here), 200)
    return (
        f"the run's manifest says it belongs in the Dataerai project{named} "
        f"({shown(str(place.get('project')), 40)}, parent collection "
        f"{shown(str(place.get('collection')), 40)}), recorded with personal sign-in on, "
        f"and this PC now deposits into another place ({where}, "
        "NIMBUS_CATALOG_DATAERAI_PROJECT and NIMBUS_CATALOG_DATAERAI_COLLECTION). Depositing "
        "it there would make a second record of the run. Deposit it with personal sign-in "
        "on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1 and nimbus login), or point the two "
        "variables at the manifest's place. Nothing was sent.")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
