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
  ``deposit`` says the record was made (a run begun with nobody logged in
  and deposited at its end by whoever logged in meanwhile), **whether or
  not that deposit then failed**: a deposit that made the record and failed
  at the upload left a record there all the same, and this command writes
  the place into the manifest when that happens to it;
* with personal sign-in **off**, a manifest that names a Dataerai place
  other than the PC-wide one (``NIMBUS_CATALOG_DATAERAI_PROJECT`` and
  ``_COLLECTION`` at ``NIMBUS_CATALOG_HOST``) is refused: the run was
  acquired for a person's project, and sending it to the PC's would make a
  second record of it there;
* with personal sign-in **on**, a manifest whose deposit made a record and
  names no place (deposited before the switch, with the PC's credential, or
  into another catalogue) is refused too, since the session's project may
  not be where it lies. The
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
import contextlib
import json
import sys
from pathlib import Path

from ..runs.placement import _manifest_place, _placement, _was_deposited
from ..runs.storage import MANIFEST_NAME, STORE_NAME, deposit_run, replace_manifest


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
    try:
        outcome = deposit_run(
            directory, sample_id=sample_id, run_id=run_id, experiment=experiment,
            **({"placement": placement} if placement is not None else {}),
        )
    except BaseException as exc:
        # Told to end in the middle of it (deposit_run returns every other
        # failure): a record it had made by then is recorded first.
        kept = getattr(exc, "nimbus_deposit", None)
        if isinstance(kept, dict):
            with contextlib.suppress(Exception):
                _record_made(manifest, manifest_path, kept)
        raise

    if outcome is None:
        print(
            "No catalog is configured, so there is nowhere to deposit. Set "
            "NIMBUS_CATALOG_HOST and NIMBUS_CATALOG_PAT."
        )
        return 2

    if outcome["error"]:
        print(f"FAILED: {outcome['error']}")
        _record_made(manifest, manifest_path, outcome)
        return 1

    print(f"deposited as {outcome['identifier']}")

    # The manifest is rewritten so the run stops looking undeposited. Merged
    # rather than regenerated: everything else in it describes the acquisition
    # and is not this command's to restate.
    #
    # A place the manifest names only inside the deposit that is about to be
    # written over is written at the top first: an outcome with personal
    # sign-in off names none, and the run would stop saying where it lies.
    named = _manifest_place(manifest)
    if named is not None:
        manifest.setdefault("dataerai", named)
    manifest["deposit"] = outcome
    if placement is not None and "dataerai" not in manifest and outcome.get("dataerai"):
        # A run from before personal sign-in named no project: it went into
        # the session's, and from now on that is where it belongs.
        manifest["dataerai"] = outcome["dataerai"]
    replace_manifest(manifest_path, manifest)
    return 0


def _record_made(manifest: dict, manifest_path: Path, outcome: dict) -> None:
    """Write into the manifest what a deposit that failed had made by then; nothing where it made no record.

    The place, where the outcome names one the manifest did not (personal
    sign-in): the manifest names it from now on, or the next deposit, by
    someone logged in for another project, would make a second record
    there. And the record itself, where the manifest did not say the run
    was deposited: with the PC's shared credential the outcome names no
    place, and the identifier is all that says a record exists, which is
    what makes a deposit after the site turns personal sign-in on ask
    where it lies before it sends anything.
    """
    if not outcome.get("identifier"):
        return
    made_in = outcome.get("dataerai")
    where = isinstance(made_in, dict) and _manifest_place(manifest) is None
    if where:
        manifest["dataerai"] = made_in
    known = _was_deposited(manifest)
    if not known:
        manifest["deposit"] = outcome
    if where or not known:
        replace_manifest(manifest_path, manifest)
    if where:
        print(f"  The record {outcome['identifier']} was made before that, and the "
              "manifest now records where: the next deposit of this run goes there.")
    elif not known:
        print(f"  The record {outcome['identifier']} was made before that, and the "
              "manifest now records it.")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
