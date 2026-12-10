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
    placement = _placement(manifest)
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


def _placement(manifest: dict) -> dict | None:
    """With personal sign-in on: whom the manifest says the run belongs to and where; else ``None``.

    Says, before anything is sent, how the place was chosen where that is
    not the obvious way: a session whose project is another, a run someone
    else acquired, a manifest that names no project. What stops the deposit
    is not said here; ``deposit_run`` reports it as the failure it is.
    """
    import os

    if os.environ.get("NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN", "") in ("", "0"):
        return None
    placement = {key: manifest[key] for key in ("acquired_by", "dataerai") if key in manifest}
    try:
        from ..catalog import CatalogConfig
        from ..catalog.backends import dataerai_personal

        config = CatalogConfig.from_env()
        if config is None or not config.dataerai_personal:
            return None
        ended = dataerai_personal.end_expired_session()
        if ended is not None:
            print(f"  The session had ended. {ended.said()}")
        person = dataerai_personal.person_for(config, placement)
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return placement
    print(f"  as {person.username}, into the project {person.project.name} (project "
          f"{person.project.project}, parent collection {person.project.collection})")
    for note in person.notes:
        print(f"  note: {note}")
    return placement


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
