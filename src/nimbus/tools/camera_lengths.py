"""Measure and inspect the instrument's camera-length table.

    nimbus camera-lengths discover --model f200 --port 7002
    nimbus camera-lengths list

**Discovery drives the lens through every setting it has**, so it is a
deliberate one-time act per instrument rather than something an acquisition
script does. ``EOS3.SetSelector`` takes an index and nothing on the API reports
the index-to-length mapping — ``GetCurrentMagSelectorID()`` gives only the
position you are already at — so the table has to be walked and kept.

Requires a **diffraction mode**. ``SetSelector`` is documented as "Mag or camera
length or rocking angle number value": in DIFF it moves the camera length, in
MAG the magnification. The server refuses outside DIFF rather than stepping the
wrong quantity, and this is why.

Measured on the JEM-F200, 2026-09-07: **16 camera lengths, 60 mm to 2000 mm**,
selector indices 0-15. Both ends announce themselves by raising rather than by
declining to move, which is what the walk keys on -- it compares the index
before and after each step, because PyJEM reports every EOS fault with one
identical string and the message cannot be used.
"""

from __future__ import annotations

import argparse
import sys

from ..metadata.camera_lengths import (
    CAMERA_LENGTHS_FILE_ENV_VAR,
    describe,
    read_tables,
    table_path,
    write_table,
)
from ..microscopes.transport import HOST_ENV_VAR

MODELS = ("f200", "arm200f")


def _cmd_list(model: str | None) -> int:
    path = table_path()
    if path is None:
        print(
            "No camera-length file configured.\n"
            f"  export {CAMERA_LENGTHS_FILE_ENV_VAR}=/path/to/camera_lengths.json\n\n"
            "Or set NIMBUS_MATERIALS_FILE and it will sit beside that."
        )
        return 2

    tables = read_tables()
    if model:
        tables = {k: v for k, v in tables.items() if k == model}
    if not tables:
        print(f"Nothing measured yet, in {path}.\n")
        print("  nimbus camera-lengths discover --model f200")
        print("\nRun it in a diffraction mode, with the instrument free: it")
        print("steps the lens through its whole range.")
        return 0

    print(f"{path}")
    for name in sorted(tables):
        print()
        print(describe(name))
        measured = tables[name].get("measured_utc")
        if measured:
            print(f"    measured {measured}")
    return 0


def _cmd_discover(args) -> int:
    if table_path() is None:
        print(
            "No camera-length file configured, so there is nowhere to store "
            f"the result.\n  export {CAMERA_LENGTHS_FILE_ENV_VAR}=..."
        )
        return 2

    from ..microscopes.jeol import ARM200FMicroscope, F200Microscope

    client = {"f200": F200Microscope, "arm200f": ARM200FMicroscope}[args.model]
    try:
        microscope = client.connect(args.host, port=args.port)
    except RuntimeError as exc:
        print(exc)
        return 2

    try:
        if getattr(microscope, "offline", False):
            print(
                "REFUSING: the server is running with --offline. The stub's "
                "selector is not the instrument's, and a table measured from "
                "it would send real acquisitions to the wrong camera length."
            )
            return 3

        print("Walking the selector. This moves the lens through every camera")
        print("length it has; leave the instrument alone until it finishes.\n")
        try:
            result = microscope.discover_camera_lengths()
        except RuntimeError as exc:
            # The mode guard is the likely one, and it is actionable.
            print(f"refused: {exc}")
            return 1

        entries = result["table"]
        for note in result["notes"]:
            print(f"  selector: {note}")

        if not entries:
            print(
                "\nThe walk found no camera lengths. Either the selector did "
                "not move, or GetCurrentMagSelectorID reported no index — "
                "neither is something to guess past."
            )
            return 1

        if len(entries) == 1:
            # The important failure to name. The end of the range is only
            # visible as a step that raises without moving, and PyJEM gives
            # every EOS fault the same message — so "already at the only
            # setting" and "stepping does not work here" are indistinguishable
            # except by the fact that a real instrument has more than one
            # camera length.
            print(
                "\nOnly ONE camera length was found, which no instrument has. "
                "Stepping the selector is not working: both directions refused "
                "to move from index "
                f"{result['started_at_index']}.\n\n"
                "The messages above are all PyJEM passes through — the detail "
                "(Kind, MethodName) appears only in TEM Center's own error "
                "display, so check there and send what it says.\n\n"
                "Not written to file: a one-entry table would make every "
                "camera length except this one unreachable."
            )
            return 1

        where = write_table(args.model, entries, note=args.note)
        print(describe(args.model))
        print(f"\nwritten to {where}")

        units = {e.get("unit") for e in entries if e.get("unit")}
        if units - {"mm"}:
            print(
                f"\nNOTE: the instrument reported units {sorted(units)}, not "
                "only 'mm'. `set_camera_length_mm` assumes millimetres, so "
                "check before relying on it."
            )
        return 0
    finally:
        microscope.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure or show the instrument's camera-length table."
    )
    sub = parser.add_subparsers(dest="action", required=True)

    listing = sub.add_parser("list", help="show measured tables")
    listing.add_argument("--model", default=None, help="filter to one model")

    discovering = sub.add_parser(
        "discover",
        help="walk the selector and store the table (moves the lens)",
    )
    discovering.add_argument("--model", default="f200", choices=MODELS)
    discovering.add_argument("--host", default=None,
                             help=f"defaults to ${HOST_ENV_VAR}")
    discovering.add_argument("--port", type=int, default=7002)
    discovering.add_argument("--note", default=None,
                             help="what the instrument was set to, e.g. "
                                  "'TEM DIFF, 200 kV'")

    args = parser.parse_args(argv)
    if args.action == "list":
        return _cmd_list(args.model)
    return _cmd_discover(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
