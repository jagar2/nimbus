"""Manage the lab's material vocabulary.

    export NIMBUS_MATERIALS_FILE=/scratch/nimbus/materials.txt
    nimbus materials list                 # everything
    nimbus materials list ti              # filtered — the list is large
    nimbus materials add tio2anatase      # one, or several at once

**This is what makes refusing an unregistered material defensible.** A sample
id carrying an unknown material stops the run, which is only reasonable if
registering one is a single command. It used to mean editing a git-tracked
Python file, which on an editable install left a dirty tree that conflicted on
every ``git pull`` — so in practice people would have worked around the check
rather than with it.

The list is deliberately *not* under ``NIMBUS_DATA_ROOT``: that may be
per-user, and materials are an institute-level vocabulary that must not
fragment per person.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..metadata.conventions import (
    MATERIALS_FILE_ENV_VAR,
    materials,
    read_materials_file,
    reload_materials,
)


def _target() -> Path | None:
    path = os.environ.get(MATERIALS_FILE_ENV_VAR)
    return Path(path).expanduser() if path else None


def _cmd_list(pattern: str | None) -> int:
    known = sorted(materials())
    if pattern:
        known = [m for m in known if pattern.lower() in m]

    target = _target()
    where = str(target) if target else "the built-in list (no file configured)"
    print(f"{len(known)} material(s) from {where}")
    for name in known:
        print(f"  {name}")
    if pattern and not known:
        print(f"  (nothing matching {pattern!r})")
    return 0


def _check_elements(symbols: list[str]) -> list[str]:
    """Validate element symbols, or raise saying what is wrong.

    A shape check, not a periodic table: the point is to reject "gold" and
    "AuTe alloy", not to adjudicate whether Uus exists.
    """
    from ..metadata.conventions import _ELEMENT_SYMBOL_RE

    cleaned = []
    for raw in symbols:
        for symbol in raw.replace(",", " ").split():
            if not _ELEMENT_SYMBOL_RE.match(symbol):
                raise ValueError(
                    f"{symbol!r} is not an element symbol. Expected one "
                    "capital and up to two lower case letters, e.g. Au Te. "
                    "Chemical symbols, not names: 'Au', not 'gold'."
                )
            cleaned.append(symbol)
    if not cleaned:
        raise ValueError("--elements was given nothing")
    return cleaned


def _cmd_add(
    names: list[str],
    elements: list[str] | None,
    no_elements: bool,
) -> int:
    target = _target()
    if target is None:
        print(
            f"No material file configured, so there is nowhere to add to.\n"
            f"  export {MATERIALS_FILE_ENV_VAR}=/path/to/materials.txt\n\n"
            "Use a path the whole lab shares: the vocabulary is institute-wide "
            "and one list per person defeats the purpose of having one."
        )
        return 2

    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "# nimbus material vocabulary, one material per line, as\n"
            "#     <token>: <element symbols>\n"
            "#\n"
            "# e.g.  autetorpedos: Au Te\n"
            "#\n"
            "# The elements become sample/atom_types, which NXem requires. A\n"
            "# trailing colon with nothing after it means the material has no\n"
            "# honest formula (an alloy of varying grade, a test specimen) and\n"
            "# records that as a decision. A bare token with no colon is an\n"
            "# older entry from before elements were declared.\n"
            "#\n"
            "# Tokens are lower case alphanumeric, no hyphen — a hyphen would\n"
            "# be ambiguous with the separator in\n"
            "# <institute>-<material>-<yyyymmdd>-<nn>.\n",
            encoding="utf-8",
        )
        print(f"created {target}")

    existing = read_materials_file(target)

    # Validated BEFORE anything is written, and all of them, so a batch with
    # one bad entry does not half-apply and leave the caller guessing which
    # went in.
    cleaned: list[str] = []
    for raw in names:
        name = raw.strip().lower()
        if name != raw.strip():
            # NORMALISED, AND SAID SO. Lower-casing is the right behaviour —
            # registering TiO2 alongside tio2 would create exactly the drift
            # the vocabulary exists to prevent, and a sample id is lower case
            # anyway — but doing it silently would leave the caller believing
            # they registered something they did not.
            print(f"normalised {raw.strip()!r} -> {name!r}")
        try:
            _check_token(name)
        except ValueError as exc:
            print(f"refused: {exc}")
            return 1
        cleaned.append(name)

    if len(names) > 1 and elements:
        # One --elements cannot describe two materials, and quietly applying
        # the same formula to both would put a wrong composition in an archive.
        print(
            "refused: --elements applies to ONE material, and "
            f"{len(names)} were given. Add them one at a time."
        )
        return 1

    if not elements and not no_elements:
        # THE POINT OF THIS COMMAND'S EXISTENCE, as of 2026-09-03. NXem
        # requires sample/atom_types and the material token is the only thing
        # that can supply it. A material registered without elements produces
        # archives that fail validation days later, three files deep -- which
        # is exactly what happened to the LBL run of 2026-09-02.
        print(
            "refused: NXem requires sample/atom_types, and nothing else can "
            "supply it for a new material.\n\n"
            f"    nimbus materials add {names[0]} --elements Au Te\n\n"
            "If it has no honest formula -- an alloy of varying grade, a test "
            "specimen -- say so explicitly:\n\n"
            f"    nimbus materials add {names[0]} --no-elements\n\n"
            "A wrong composition in an archive is worse than an absent one, "
            "because nothing downstream can tell it is wrong."
        )
        return 1

    try:
        symbols = _check_elements(elements) if elements else []
    except ValueError as exc:
        print(f"refused: {exc}")
        return 1

    added = [n for n in cleaned if n not in existing]
    already = [n for n in cleaned if n in existing]

    for name in already:
        print(f"already registered: {name}")

    if added:
        with target.open("a", encoding="utf-8") as handle:
            for name in added:
                # The colon is the record that elements were CONSIDERED. A bare
                # token means undeclared -- from before this was required -- and
                # the two must stay distinguishable.
                handle.write(f"{name}: {' '.join(symbols)}\n".replace(": \n", ":\n"))
        shown = ", ".join(added)
        if symbols:
            print(f"added to {target}: {shown} ({', '.join(symbols)})")
        else:
            print(f"added to {target}: {shown}, with NO elements declared. "
                  "Archives of it will have an empty sample/atom_types.")

    # The file was just appended to in this process, so the cached list is
    # stale — a caller that adds and then validates in one session would
    # otherwise still be refused.
    reload_materials()
    return 0


def _check_token(name: str) -> None:
    """The rule the sample id enforces, applied before it reaches the file.

    **The same expression, not a copy of it.** ``MATERIAL_TOKEN`` is what
    ``_SAMPLE_ID_RE`` is built from, so the vocabulary cannot accept a token
    the archive will refuse. It used to reconstruct the rule as "the catalog
    identifier policy, minus hyphens", and the two drifted: ``au_te``
    registered and then failed at the instrument.

    **This is the gate.** Anything `nimbus materials add` accepts must work in
    an acquisition — a refusal here costs a moment at a keyboard, and a
    refusal there costs a session.
    """
    from ..metadata.conventions import MATERIAL_TOKEN_RE

    if not name:
        raise ValueError("empty material")
    if not MATERIAL_TOKEN_RE.match(name):
        raise ValueError(
            f"{name!r} must be lower case alphanumeric, with underscores but "
            "no hyphen. A hyphen would be ambiguous with the field separator "
            "in <institute>-<material>-<yyyymmdd>-<nn>."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="List or extend the lab's material vocabulary."
    )
    sub = parser.add_subparsers(dest="action", required=True)

    listing = sub.add_parser("list", help="show registered materials")
    listing.add_argument(
        "pattern", nargs="?", help="substring filter; the list may be large"
    )

    adding = sub.add_parser("add", help="register one or more materials")
    adding.add_argument("names", nargs="+")
    adding.add_argument(
        "--elements", nargs="+", default=None, metavar="SYM",
        help="element symbols, e.g. --elements Au Te. Required, because NXem "
             "requires sample/atom_types and the material token is the only "
             "thing that can supply it.",
    )
    adding.add_argument(
        "--no-elements", action="store_true",
        help="register with no formula, deliberately: an alloy of varying "
             "grade, a test specimen. Recorded as a decision rather than an "
             "omission.",
    )

    args = parser.parse_args(argv)
    if args.action == "list":
        return _cmd_list(args.pattern)
    return _cmd_add(args.names, args.elements, args.no_elements)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
