"""Which selector index gives which camera length, per instrument.

    nimbus camera-lengths discover --model f200     # walks the lens, once
    nimbus camera-lengths list

**Discovered once and stored, not worked out per run.** PyJEM's
``EOS3.SetSelector`` takes an *index*, and nothing reports the index-to-length
table: ``GetCurrentMagSelectorID()`` gives only the position you are at. The
mapping therefore has to be walked — ``DownSelector`` to the bottom, then
``UpSelector`` one stop at a time reading ``GetMagValue()`` — which drives the
lens through every setting it has.

Doing that at the start of every session would be absurd, so it is a
one-time-per-instrument measurement kept in a file, like the material list and
the ED calibration. The alternative was to make callers pass raw indices, which
puts a number with no physical meaning into every acquisition script.

Keyed by model, because the table is a property of the column.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: Where the tables live. Defaults beside the material list, the same
#: derivation ``ed_calibration`` and ``operator`` use.
CAMERA_LENGTHS_FILE_ENV_VAR = "NIMBUS_CAMERA_LENGTHS_FILE"

#: Two camera lengths are the same setting if they agree this closely, in
#: millimetres. The instrument reports integers, so this only absorbs a float
#: round trip -- it is not a tolerance for "near enough".
_MATCH_TOLERANCE_MM = 0.5


def table_path() -> Path | None:
    """Where the tables live, or ``None`` when no site is configured."""
    explicit = (os.environ.get(CAMERA_LENGTHS_FILE_ENV_VAR) or "").strip()
    if explicit:
        return Path(explicit).expanduser()

    from .conventions import MATERIALS_FILE_ENV_VAR

    materials = (os.environ.get(MATERIALS_FILE_ENV_VAR) or "").strip()
    if materials:
        return Path(materials).expanduser().parent / "camera_lengths.json"
    return None


def read_tables() -> dict[str, Any]:
    """Everything on file, ``{model: {"entries": [...], "measured_utc": ...}}``."""
    path = table_path()
    if path is None or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path} is not readable as JSON ({exc}). Fix or remove it — a "
            "damaged table would silently send the wrong selector index."
        ) from exc


def write_table(model: str, entries: list[dict], *, note: str | None = None) -> Path:
    """Store one instrument's discovered table, returning where it was written.

    Entries are kept **exactly as the instrument reported them** — index, value,
    unit and label — rather than reduced to a mapping. If the unit is ever
    something other than millimetres, or a label disagrees with a value, the
    evidence is still on file.
    """
    path = table_path()
    if path is None:
        raise RuntimeError(
            f"No camera-length file configured. Set "
            f"{CAMERA_LENGTHS_FILE_ENV_VAR}, or set NIMBUS_MATERIALS_FILE so it "
            "can sit beside that."
        )
    tables = read_tables()
    tables[str(model)] = {
        "entries": entries,
        "measured_utc": datetime.now(timezone.utc).isoformat(),
        **({"note": note} if note else {}),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tables, indent=2, sort_keys=True), encoding="utf-8")
    return path


def entries_for(model: str) -> list[dict]:
    """This model's table, or an empty list."""
    return list((read_tables().get(str(model)) or {}).get("entries") or [])


def index_for_mm(model: str, millimetres: float) -> int:
    """The selector index giving this camera length, or raise saying what exists.

    **Never returns a nearby setting.** Camera lengths are discrete lens
    configurations; substituting 400 mm for a requested 300 would produce a
    pattern at the wrong scale with nothing in the file to say so. The error
    lists what the instrument actually offers, because that is the question the
    caller is really asking.
    """
    entries = entries_for(model)
    if not entries:
        raise RuntimeError(
            f"No camera-length table for model {model!r}. It has to be measured "
            "once on the instrument, because nothing reports the index-to-"
            "length mapping:\n\n    nimbus camera-lengths discover --model "
            f"{model}\n\nThat walks the lens through its range, so run it "
            "deliberately, in a diffraction mode."
        )

    wanted = float(millimetres)
    for entry in entries:
        value = entry.get("value")
        if value is None:
            continue
        if abs(float(value) - wanted) <= _MATCH_TOLERANCE_MM:
            return int(entry["index"])

    available = ", ".join(
        f"{e.get('value')}{e.get('unit') or ''}" for e in entries
        if e.get("value") is not None
    )
    raise ValueError(
        f"{model} has no camera length of {wanted:g} mm. It offers: {available}. "
        "A nearby setting is not substituted: they are discrete lens "
        "configurations and the pattern would be at the wrong scale."
    )


def describe(model: str) -> str:
    """The table as a readable block, for the CLI and for error messages."""
    entries = entries_for(model)
    if not entries:
        return f"  {model}: nothing measured"
    lines = [f"  {model}: {len(entries)} camera lengths"]
    for entry in entries:
        value, unit = entry.get("value"), entry.get("unit") or ""
        label = entry.get("label")
        lines.append(
            f"    index {entry['index']:>3}   {value}{unit}"
            + (f"   ({label})" if label and str(label) != f"{value}{unit}" else "")
        )
    return "\n".join(lines)
