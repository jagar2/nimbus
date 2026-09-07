"""Is this archive fit to publish?

    nimbus check-archive run-20260903T101500-ab12cd/acquisition.nxs
    nimbus check-archive /data/lbl-au-20260903-01          # a whole session
    nimbus check-archive /data/session --strict            # no known findings either

Three questions, in the order they bite:

1. **Does it validate against NXem?** Via ``pynx``, whose exit code is unusable
   -- it returns 0 while printing "is NOT valid" -- so the output is parsed.
2. **Which findings are already understood?** One is a defect in the validator
   rather than in the file — present in every released version, fixed only on
   master — and reporting it identically to a real problem trains the reader to
   ignore both.
3. **What does the file itself say is missing?** ``unavailable_fields`` is the
   archive's own record of what the instrument could not supply. A file can be
   valid and still be thin, and that is invisible to a validator.

**Written for the moment a session's output stops being provisional** — before
it is deposited, shared, analysed or relied on — where "I think they were all
fine" is not good enough and opening thirty files by hand is not either.

Nothing here knows what the archives are *for*. It reports what the file
declares about itself and what the validator says, and any new modality gets
checked by the same command without changing it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

#: Findings that are understood: a one-line reason for the report, and the
#: evidence for anyone who wants it.
#:
#: **Deliberately short**, in both senses. The list holds one entry because
#: every addition is a finding a reader will stop looking at, so each has to be
#: a decision somebody made rather than a nuisance somebody silenced. And each
#: REASON is one line, because this prints once per archive: a four-line
#: explanation repeated across a thirty-run session buries the findings that
#: matter, which is what it was written to prevent.
KNOWN_FINDINGS: dict[str, str] = {
    "AXISNAME_indices": "a defect in the validator, not in the file",
}

#: Why we are confident of that, printed once per run rather than per archive.
KNOWN_FINDING_DETAIL: dict[str, str] = {
    "AXISNAME_indices": (
        "FAIRmat-NFDI/pynxtools #813, fixed by #814. Measured 2026-09-06: the "
        "same archive is reported invalid by 0.15.0 and by 0.15.1 — the latest "
        "release — and validates with no findings against master, so the fix "
        "is merged but unreleased and changing the pin does not help. "
        "Confirmed independently: an attribute literally named "
        "`AXISNAME_indices` makes the entry validate, which nimbus "
        "deliberately does not write."
    ),
}


#: The validator's closing verdict. A consequence of the findings above it, not
#: a finding of its own -- counting it as one reports every problem twice and
#: makes a single defect look like two.
_VERDICT_MARKER = "is NOT valid according to"


def classify(findings: list[str]) -> tuple[list[str], dict[str, int]]:
    """Split into ``(new, {known_marker: count})``.

    Known findings are COUNTED rather than listed. The pynxtools bug fires once
    per axis per event, so a three-event run reports it six times with six
    identical explanations -- which buries the one line that matters.
    """
    new: list[str] = []
    known: dict[str, int] = {}
    for finding in findings:
        if _VERDICT_MARKER in finding:
            continue
        for marker in KNOWN_FINDINGS:
            if marker in finding:
                known[marker] = known.get(marker, 0) + 1
                break
        else:
            new.append(finding)
    return new, known


def describe_file(path: Path) -> dict:
    """What the archive says about itself. Never raises on a readable file."""
    import h5py

    facts: dict = {"program": None, "version": None, "revision": None,
                   "unavailable": [], "sample": None, "events": 0}
    with h5py.File(path, "r") as handle:
        entry = handle.get("entry")
        if entry is None:
            return facts

        def text(node, key):
            value = node.get(key)
            if value is None:
                return None
            raw = value[()]
            return raw.decode() if isinstance(raw, bytes) else str(raw)

        facts["program"] = text(entry, "program_name")
        program = entry.get("program_name")
        if program is not None:
            version = program.attrs.get("version")
            facts["version"] = (
                version.decode() if isinstance(version, bytes) else version
            )
        collection = entry.get("nimbus")
        if collection is not None:
            facts["revision"] = text(collection, "source_revision")
            missing = collection.get("unavailable_fields")
            if missing is not None:
                facts["unavailable"] = [
                    m.decode() if isinstance(m, bytes) else str(m)
                    for m in missing[()]
                ]
        sample = entry.get("sample")
        if sample is not None:
            facts["sample"] = text(sample, "identifier_sample")
        measurement = entry.get("measurement")
        if measurement is not None:
            facts["events"] = sum(
                1 for k in measurement if k.startswith("event")
            )
    return facts


#: Markers reported during this run, so the detail can be printed once at the
#: end rather than against every archive.
seen_known: set[str] = set()


def check_one(path: Path, *, strict: bool, verbose: bool) -> int:
    from ..nxem import validate, validation_findings

    print(f"\n{path}")

    try:
        facts = describe_file(path)
    except OSError as exc:
        print(f"  UNREADABLE: {exc}")
        return 1

    # Provenance first: a file that does not say which nimbus wrote it cannot
    # be tied to a version of the code, whatever else is true of it.
    if facts["version"]:
        revision = facts["revision"] or "revision unrecorded"
        print(f"  {facts['program']} {facts['version']} ({revision})")
        if facts["revision"] and facts["revision"].endswith("-dirty"):
            print("    NOTE: written from a MODIFIED source tree. The named "
                  "commit is not exactly what ran.")
    else:
        print("  no program_name: predates provenance recording, and cannot "
              "be tied to a version of the code")

    print(f"  sample {facts['sample']}, {facts['events']} event(s)")

    try:
        valid, report = validate(path)
    except FileNotFoundError as exc:
        print(f"  NOT CHECKED: {exc}")
        return 1

    new, known = classify(validation_findings(report))

    for marker, count in sorted(known.items()):
        times = f" ({count}\u00d7)" if count > 1 else ""
        print(f"  known: {marker}{times} — {KNOWN_FINDINGS[marker]}")
        seen_known.add(marker)
    for finding in new:
        print(f"  FINDING: {finding}")

    if facts["unavailable"]:
        # A count by default. The full list is the interesting thing only when
        # it CHANGES between runs, and thirty lines per file hides everything
        # else on the screen.
        print(f"  {len(facts['unavailable'])} field(s) declared unavailable"
              + (":" if verbose else " (--verbose to list)"))
        if verbose:
            for name in facts["unavailable"]:
                print(f"    {name}")

    if new:
        return 1
    if strict and known:
        return 1
    if not valid and not new:
        # Invalid with only understood findings. True today because of the
        # pynxtools bug, and it must not read as a clean pass.
        print("  invalid, but only from findings listed above as understood")
    else:
        print("  OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check archives against NXem before they become evidence."
    )
    parser.add_argument("paths", nargs="+", type=Path,
                        help=".nxs files, or directories to search")
    parser.add_argument(
        "--strict", action="store_true",
        help="fail on understood findings too — for a final dataset, where "
             "even a known validator bug is worth restating deliberately",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="list every unavailable field, not just how many",
    )
    args = parser.parse_args(argv)

    targets: list[Path] = []
    for path in args.paths:
        if path.is_dir():
            targets.extend(sorted(path.rglob("*.nxs")))
        elif path.exists():
            targets.append(path)
        else:
            # Said plainly. A path that does not exist used to fall through to
            # the file branch and be handed to h5py, which reported it as
            # "unable to synchronously open file" -- an HDF5 error for what is
            # a typo or a wrong directory, and it sent the reader looking at
            # the archive rather than at the path.
            print(f"\n{path}\n  NO SUCH PATH")
            if path.parent.is_dir():
                siblings = sorted(
                    child.name for child in path.parent.iterdir()
                    if child.is_dir()
                )[:8]
                if siblings:
                    print(f"  {path.parent} contains: {', '.join(siblings)}")
            return 2

    if not targets:
        print("No .nxs files found.")
        return 2

    worst = 0
    for target in targets:
        worst = max(worst, check_one(target, strict=args.strict,
                                     verbose=args.verbose))

    for marker in sorted(seen_known):
        print(f"\n{marker} — {KNOWN_FINDING_DETAIL[marker]}")

    print(f"\n{len(targets)} archive(s) checked.")
    if worst:
        print("Not all are clean — see FINDING lines above.")
    return worst


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
