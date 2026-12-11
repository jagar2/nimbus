"""How a nimbus record is carried by a Dataerai asset, and read back. Pure data: no HTTP.

Dataerai assigns every asset's ID (the developer's decision D2 of
2026-12-08), so nothing of a record can live in the ID. What nimbus keeps on
its side instead, as REQ-0001 states the conventions:

* ``identifier`` is the asset's ``title`` and ``alias``, and the top-level
  metadata string ``nimbus_identifier``. The title is what the lookup finds;
  ``nimbus_identifier`` is what tells an asset nimbus wrote from one a person
  made by hand with that title.
* ``title`` is the asset's ``description``, which is what a person reads in
  the web app, and ``nimbus_record.title``.
* ``record_type`` is, as it was written, ``nimbus_record.record_type``,
  which ``get`` gives back; the asset's ``record_type``, from Dataerai's
  closed list, is the one ``asset_type`` gives it by the rule.
* ``tags`` are the asset's ``tags`` and, as they were written,
  ``nimbus_record.tags``: the instance collapses white space and drops a
  tag that differs from another only in case (measured), and ``get`` gives
  back what was written.
* ``extras`` are the metadata document, each dotted key nested by its dots,
  each leaf as it is, so the web app shows ``optics.defocus`` as a tree and
  not as a key with dots in it. The keys as written are listed in
  ``nimbus_record.keys``, which is how ``get`` un-nests them.
* a payload uploaded is a file of the asset's content and an entry of
  ``nimbus_payloads``: ``filename``, ``size_bytes``, ``sha256``,
  ``checksum`` as the content lists it, and ``source``, the absolute path
  its bytes were read from.
* a payload referenced and not uploaded is an entry of
  ``nimbus_external_payloads``: ``uri``, and ``size_bytes`` and ``sha256``
  where the bytes could be read. A write of the record carries the entries
  from the asset, since the archive a record is rebuilt from does not hold
  them.

**Top-level keys that begin ``nimbus_`` are the backend's own**, so an extra
whose first part begins so is refused rather than let overwrite them.

**A record the conventions cannot carry is refused before anything is
sent** (``checked``), naming the identifier or the key: one that could not
be read back as it was written is not deposited as something else. The one
exception is text the instance cannot store: ``replaced`` writes U+FFFD in
place of U+0000 and of a lone surrogate in a value, and says where (Q17).
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from typing import Any

from ...metadata.conventions import is_catalog_identifier, validate_sample_id
from ..config import shown
from ..record import CatalogRecord

#: The top-level metadata key that names the record an asset is.
IDENTIFIER_KEY = "nimbus_identifier"

#: The top-level metadata key that holds what the asset's fields cannot.
RECORD_KEY = "nimbus_record"

#: What a top-level key of the backend's own begins with.
OWN_PREFIX = "nimbus_"

#: The top-level metadata key that lists the payloads referenced and not
#: uploaded: each an object with ``uri`` and, where the bytes could be read
#: when it was written, ``size_bytes`` and ``sha256``.
EXTERNAL_KEY = "nimbus_external_payloads"

#: The top-level metadata key that lists the payloads uploaded to the asset's
#: content: each an object with ``filename``, ``size_bytes``, ``sha256``,
#: ``checksum`` (as the content lists the file) and ``source`` (the absolute
#: path the bytes were read from).
PAYLOADS_KEY = "nimbus_payloads"

#: The top-level metadata key that says who deposited the record and who
#: acquired it, where personal sign-in is on (``dataerai_personal``):
#: ``deposited_by`` (``username``, nimbus's, and ``dataerai_user_id``),
#: ``acquired_by`` (``username`` where the run's manifest names one, and
#: ``name`` and ``orcid`` as the archive holds them), ``project``, the name
#: of the site's project the run was deposited into, and ``depositors``:
#: everyone who has deposited the record, oldest first, each with
#: ``username``, ``dataerai_user_id`` and ``utc`` (when they first did, in
#: that turn), the last ``MAX_DEPOSITORS`` of them. ``deposited_by`` is the
#: last depositor. Written with the record's document by a deposit with
#: personal sign-in, which keeps the depositors the asset already names
#: (``carried_deposit``); **a deposit without personal sign-in leaves the
#: key as the asset holds it**, since it knows no person to add. Absent
#: where personal sign-in was never on.
DEPOSIT_KEY = "nimbus_deposit"

#: How many depositors a record names: the last twenty.
MAX_DEPOSITORS = 20

#: Keys of the backend's own that a later write carries from the asset as it
#: holds them: what was uploaded or referenced is not part of the record a
#: run's archive rebuilds, and a write of the record must not drop it.
#: ``DEPOSIT_KEY`` is carried by a rule of its own (``carried_deposit``).
CARRIED_KEYS = (PAYLOADS_KEY, EXTERNAL_KEY)


def _depositor(entry: object) -> dict[str, str] | None:
    """One depositor as an asset names them, held to its shape: text, and short; else ``None``."""
    if not isinstance(entry, dict):
        return None
    kept = {key: entry[key] for key in ("username", "dataerai_user_id", "utc")
            if isinstance(entry.get(key), str) and 0 < len(entry[key]) <= 128}
    return kept if "username" in kept and "dataerai_user_id" in kept else None


def carried_deposit(sent: dict[str, Any] | None, held: object) -> dict[str, Any] | None:
    """What a write of the record puts under ``DEPOSIT_KEY``: ``sent``'s block with the asset's depositors kept.

    ``sent`` is this deposit's block (``dataerai_personal.Person.deposit_block``),
    whose ``depositors`` is the one depositing now; ``None`` for a deposit
    without personal sign-in. ``held`` is the block the asset holds.

    * Without ``sent``, the asset's block is carried as it is (``None``
      where it has none): a deposit with the shared credential names no
      person, and must not erase who deposited before.
    * With it, the depositors the asset names come first, and this one is
      added **only where they are not the last already**, so a second
      deposit by the same person changes nothing and writes nothing. An
      asset from before the list (``deposited_by`` alone) gives that person
      as its first entry, with no time. The last ``MAX_DEPOSITORS`` are
      kept.
    """
    if sent is None:
        return held if isinstance(held, dict) else None
    history: list[dict[str, str]] = []
    if isinstance(held, dict):
        listed = held.get("depositors")
        if isinstance(listed, list):
            history = [d for d in map(_depositor, listed) if d is not None]
        elif (first := _depositor(held.get("deposited_by"))) is not None:
            history = [first]
    now = [d for d in map(_depositor, sent.get("depositors") or []) if d is not None]
    for mine in now:
        last = history[-1] if history else None
        if last is None or (last["username"], last["dataerai_user_id"]) != (
                mine["username"], mine["dataerai_user_id"]):
            history.append(mine)
    return {**sent, "depositors": history[-MAX_DEPOSITORS:]}

#: The deepest a record's metadata may nest, counting the parts of a dotted
#: key and the levels of its value. nimbus's own records nest some six
#: levels. Past this a document is refused rather than sent, since the
#: answer that holds it must be parsed again, by the instance and by nimbus.
MAX_DEPTH = 64

#: Dataerai's record types as its API documents them: a closed list, and a
#: value outside it is answered 400 naming ``record_type`` (first live
#: report of 2026-12-08, item 3).
DOCUMENTED_TYPES = frozenset((
    "instrument", "instrument_part", "supply", "dataset", "figure", "sample_specimen",
    "synthesis", "fabrication", "processing", "assembly", "measurement", "imaging",
    "spectroscopy", "diffraction_scattering", "mechanical_testing", "thermal_analysis",
    "electrical_testing", "chemical_assay", "biological_assay", "environmental_observation",
    "calibration", "quality_control", "simulation", "analysis", "model", "protocol_workflow",
    "software_code", "jupyter_notebook", "log",
))

#: The nine types Dataerai's own requirement DSS-6870 adds (the developer's
#: decision D3 of 2026-12-08). An instance that has not got them yet refuses
#: them as it refuses any value outside its list.
ELECTRON_MICROSCOPY_TYPES = frozenset((
    "experiment", "electron_microscopy", "stem_imaging", "tem_imaging", "eds", "eels",
    "electron_diffraction", "four_d_stem", "electron_tomography",
))

#: What a record of one of the nine is written as, once, where the instance
#: refuses it (Q16): the documented type nearest to all of them.
FALLBACK_TYPE = "measurement"

#: The finest type certain from the name of the experiment that made a run
#: of the type ``experiment`` (Q24). An experiment nimbus gains later is
#: ``experiment`` until this names it: a type once written is seen by people,
#: and a guess is worse than the general word.
EXPERIMENT_TYPES = {
    "single_frame": "stem_imaging",
    "eds_map": "eds",
    "point_eds": "eds",
    "saed": "electron_diffraction",
    "tilt_series": "electron_tomography",
    "tracked_tilt_series": "electron_tomography",
    "particle_loop": "electron_microscopy",
}

#: What the instance cannot store in a text, and what is written in its place.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
REPLACEMENT = "�"


class UnreadableAsset(ValueError):
    """An asset whose fields nimbus wrote are not in the shape nimbus writes them.

    The message is nimbus's own and quotes nothing the instance said.
    """


def _quoted(text: object) -> str:
    """A value of a record, quoted for a message: escaped as Python writes it, then through ``shown``."""
    return shown(repr(text), 120)


def unstorable(text: str) -> str | None:
    """What makes ``text`` one the instance cannot store, named for a message, or ``None``."""
    return _bad_character(text)


def _bad_character(text: str) -> str | None:
    """What makes ``text`` one the instance cannot store, or ``None``.

    Measured: a string or a key that holds U+0000 or a lone surrogate is
    answered 500 on every write path (first live report of 2026-12-08, item
    4), and a lone surrogate cannot be written as UTF-8 at all.
    """
    if "\x00" in text:
        return "U+0000"
    if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        return "a lone surrogate"
    return None


# --- checking a record ------------------------------------------------------------


def checked(record: CatalogRecord) -> None:
    """Raise ``ValueError`` naming the identifier or the key, unless the conventions can carry ``record``.

    Nothing is sent before this has passed. Checked: the identifier against
    nimbus's policy, as a whole; the sample's ID; the title, type and tags
    as text; and every extra, its key and its value at any depth.
    """
    if not isinstance(record, CatalogRecord):
        raise ValueError(f"upsert takes a CatalogRecord, not {type(record).__name__}.")
    identifier = record.identifier
    if not is_catalog_identifier(identifier):
        raise ValueError(shown(
            f"the identifier {_quoted(identifier)} is not one nimbus's identifier "
            "policy allows: 1 to 50 lower case letters, digits, '-' and '_'. "
            "Nothing was sent.", 2000))
    who = f"record {_quoted(identifier)}"
    if record.sample_id is not None:
        why = None
        if not is_catalog_identifier(record.sample_id):
            why = f"its sample_id {_quoted(record.sample_id)} is not a valid sample ID"
        else:
            try:
                validate_sample_id(record.sample_id)
            except ValueError as exc:
                why = str(exc)
        if why is not None:
            raise ValueError(shown(f"{who}: {why}. Nothing was sent.", 2000))
    for name in ("title", "record_type"):
        if not isinstance(getattr(record, name), str):
            raise ValueError(f"{who}: its {name} is not text. Nothing was sent.")
    if record.experiment is not None and not isinstance(record.experiment, str):
        raise ValueError(f"{who}: its experiment is not text. Nothing was sent.")
    for name in ("title", "record_type"):
        bad = _bad_character(getattr(record, name))
        if bad:
            raise ValueError(f"{who}: its {name} holds {bad}, which Dataerai does not "
                             "store. Nothing was sent.")
    if not isinstance(record.tags, (list, tuple)) or not all(
            isinstance(t, str) and not _bad_character(t) for t in record.tags):
        raise ValueError(f"{who}: its tags are not a list of text Dataerai can store. "
                         "Nothing was sent.")
    if not isinstance(record.extras, dict):
        raise ValueError(f"{who}: its extras are not a mapping. Nothing was sent.")
    keys = set()
    for key in record.extras:
        _check_key(who, key)
        keys.add(key)
    for key in record.extras:
        parts = key.split(".")
        for end in range(1, len(parts)):
            above = ".".join(parts[:end])
            if above in keys:
                raise ValueError(shown(
                    f"{who}: the extras keys {_quoted(above)} and {_quoted(key)} cannot "
                    f"both be carried: {_quoted(key)} would nest inside the value of "
                    f"{_quoted(above)}. Nothing was sent.", 2000))
    for key, value in record.extras.items():
        _check_value(who, key, value, len(key.split(".")))


def _check_key(who: str, key: object) -> None:
    if not isinstance(key, str):
        raise ValueError(shown(f"{who}: the extras key {_quoted(key)} is not text. "
                               "Nothing was sent.", 2000))
    bad = _bad_character(key)
    if bad:
        raise ValueError(shown(
            f"{who}: the extras key {_quoted(key)} holds {bad}, which Dataerai does "
            "not store. Nothing was sent.", 2000))
    parts = key.split(".")
    if any(part == "" for part in parts):
        raise ValueError(shown(
            f"{who}: the extras key {_quoted(key)} has an empty part: it begins or "
            "ends with a dot, or has two in a row, and could not be nested by its "
            "dots and read back. Nothing was sent.", 2000))
    if "__proto__" in parts:
        raise ValueError(shown(
            f"{who}: the extras key {_quoted(key)} has a part __proto__, which "
            "Dataerai refuses as a metadata key. Nothing was sent.", 2000))
    if parts[0].startswith(OWN_PREFIX):
        raise ValueError(shown(
            f"{who}: the extras key {_quoted(key)} begins {OWN_PREFIX}, which is "
            "the backend's own. Nothing was sent.", 2000))
    if len(parts) > MAX_DEPTH:
        raise ValueError(shown(
            f"{who}: the extras key {_quoted(key)} nests deeper than the "
            f"{MAX_DEPTH} levels nimbus carries. Nothing was sent.", 2000))


def _check_value(who: str, key: str, value: Any, depth: int) -> None:
    """Raise ``ValueError`` naming ``key`` unless ``value`` is JSON Dataerai stores as sent."""
    where = f"{who}: the value of the extras key {_quoted(key)}"
    if depth > MAX_DEPTH:
        raise ValueError(shown(f"{where} nests deeper than the {MAX_DEPTH} levels "
                               "nimbus carries. Nothing was sent.", 2000))
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(shown(f"{where} holds {value!r}, which JSON cannot "
                                   "carry. Nothing was sent.", 2000))
        return
    if isinstance(value, str):
        bad = _bad_character(value)
        if bad:
            raise ValueError(shown(f"{where} holds a text with {bad}, which Dataerai "
                                   "does not store. Nothing was sent.", 2000))
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _check_value(who, key, item, depth + 1)
        return
    if isinstance(value, dict):
        for inner, item in value.items():
            if not isinstance(inner, str):
                raise ValueError(shown(f"{where} holds a key {_quoted(inner)} that is "
                                       "not text. Nothing was sent.", 2000))
            bad = _bad_character(inner)
            if bad:
                raise ValueError(shown(
                    f"{where} holds a key {_quoted(inner)} with {bad}, which Dataerai "
                    "does not store. Nothing was sent.", 2000))
            if inner == "__proto__":
                raise ValueError(shown(
                    f"{where} holds a key __proto__, which Dataerai refuses as a "
                    "metadata key. Nothing was sent.", 2000))
            _check_value(who, key, item, depth + 1)
        return
    raise ValueError(shown(f"{where} is {type(value).__name__}, which JSON cannot "
                           "carry. Nothing was sent.", 2000))


# --- writing ----------------------------------------------------------------------


def asset_type(record: CatalogRecord) -> str:
    """The asset's ``record_type`` for ``record``, by REQ-0001's rule (D3, Q24).

    A type other than ``experiment`` is itself where it is one of
    Dataerai's values, the documented or the nine of DSS-6870, and
    ``dataset`` otherwise: the list is closed, and a value outside it would
    be refused. The type ``experiment`` goes by the experiment that made the
    run, through ``EXPERIMENT_TYPES``. The record's own type is kept in
    ``nimbus_record.record_type`` whatever this gives, and ``get`` reads
    that. Where the instance refuses one of the nine, the backend sends the
    write once more with ``FALLBACK_TYPE``; that is not this rule's.
    """
    if record.record_type == "experiment":
        return EXPERIMENT_TYPES.get(record.experiment or "", "experiment")
    if record.record_type in DOCUMENTED_TYPES or record.record_type in ELECTRON_MICROSCOPY_TYPES:
        return record.record_type
    return "dataset"


def _replaced_in(value: Any, depth: int) -> tuple[Any, bool]:
    """``value`` with ``REPLACEMENT`` for what the instance cannot store in a text, and whether any was.

    Text values only, at any depth: a key is left as it is, so that
    ``checked`` still refuses one that holds such a character (Q17). Past
    ``MAX_DEPTH`` a value is left for ``checked`` to refuse as well.
    """
    if isinstance(value, str):
        new = _UNSTORABLE.sub(REPLACEMENT, value)
        return new, new != value
    if depth > MAX_DEPTH:
        return value, False
    if isinstance(value, dict):
        out, changed = {}, False
        for key, item in value.items():
            out[key], hit = _replaced_in(item, depth + 1)
            changed = changed or hit
        return (out, True) if changed else (value, False)
    if isinstance(value, (list, tuple)):
        items, changed = [], False
        for item in value:
            new, hit = _replaced_in(item, depth + 1)
            items.append(new)
            changed = changed or hit
        if not changed:
            return value, False
        return (tuple(items) if isinstance(value, tuple) else items), True
    return value, False


def replaced(record: CatalogRecord) -> tuple[CatalogRecord, list[str]]:
    """``record`` with U+FFFD in place of each U+0000 and lone surrogate in its text, and where (Q17).

    Measured: the instance answers 500 to a string that holds either, on
    every write path (first live report of 2026-12-08, item 4; second,
    section C), and a lone surrogate cannot be written as UTF-8 at all. So
    the run deposits with each such character replaced, rather than not at
    all: the change is nimbus's own, the caller warns of it, naming the
    places, and the archive on disk keeps the exact value. What is replaced
    is the title, the type, the tags and every text value of the extras;
    the names returned are ``title``, ``record_type``, ``tags`` and the
    extras keys, in that order. A key that holds such a character is not a
    value and is left, for ``checked`` to refuse: the record could not be
    read back under the key it was written with.

    A record that is not of the shape ``checked`` asks for is returned as it
    is, for ``checked`` to refuse.
    """
    if not isinstance(record, CatalogRecord):
        return record, []
    changes: dict[str, Any] = {}
    names: list[str] = []
    for name in ("title", "record_type", "tags"):
        new, hit = _replaced_in(getattr(record, name), 1)
        if hit:
            changes[name] = new
            names.append(name)
    if isinstance(record.extras, dict):
        extras, any_hit = {}, False
        for key, value in record.extras.items():
            extras[key], hit = _replaced_in(value, 1)
            if hit:
                any_hit = True
                names.append(key if isinstance(key, str) else repr(key))
        if any_hit:
            changes["extras"] = extras
    if not changes:
        return record, []
    return dataclasses.replace(record, **changes), names


def _json_copy(value: Any) -> Any:
    """``value`` as JSON will carry it: a tuple as a list, every mapping and list a copy."""
    if isinstance(value, dict):
        return {key: _json_copy(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_copy(item) for item in value]
    return value


def document(record: CatalogRecord) -> dict[str, Any]:
    """The metadata document of ``record``, by the conventions. ``checked`` first."""
    doc: dict[str, Any] = {}
    for key, value in record.extras.items():
        *parents, leaf = key.split(".")
        place = doc
        for part in parents:
            place = place.setdefault(part, {})
        place[leaf] = _json_copy(value)
    doc[IDENTIFIER_KEY] = record.identifier
    doc[RECORD_KEY] = {
        "title": record.title,
        "record_type": record.record_type,
        "keys": sorted(record.extras),
        "tags": list(record.tags),
    }
    return doc


def normalised_tag(tag: str) -> str:
    """A tag as the instance keeps it: its white space collapsed (measured)."""
    return " ".join(tag.split())


def tags_after(held: list[str], written_before: list[str], now: list[str]) -> list[str]:
    """The asset's tags once ``now`` are written over what nimbus wrote before.

    A tag a person added stays; a tag nimbus wrote before and no longer
    writes goes; each tag written now is there once, compared as the instance
    compares them: white space collapsed, without regard to case.
    """
    now_kept = [normalised_tag(t) for t in now if normalised_tag(t)]
    dropped = ({normalised_tag(t).lower() for t in written_before}
               - {t.lower() for t in now_kept})
    after = [t for t in held if normalised_tag(t).lower() not in dropped]
    present = {normalised_tag(t).lower() for t in after}
    for tag in now_kept:
        if tag.lower() not in present:
            present.add(tag.lower())
            after.append(tag)
    return after


# --- comparing what is held with what was sent -------------------------------------


def _refuse_constant(constant: str) -> Any:
    raise ValueError(f"{constant} is not JSON")


def same_value(held: Any, sent: Any) -> bool:
    """Whether the instance holding ``held`` holds ``sent``, allowing what it was measured to alter.

    Measured at every write path (first and second live reports of
    2026-12-08): a string that, trimmed, is JSON text of an object or an
    array is stored as that structure, recursively; a float of magnitude 1e16
    or more comes back as an integer ``n`` with ``float(n)`` equal to it; and
    −0.0 comes back as 0.0. Nothing else is allowed: a type that changed is a
    difference, and ``True`` is not ``1``.
    """
    if sent is None or isinstance(sent, bool):
        return type(held) is type(sent) and held == sent
    if isinstance(sent, str):
        if isinstance(held, str):
            return held == sent
        if isinstance(held, (dict, list)):
            trimmed = sent.strip()
            if trimmed[:1] not in ("{", "["):
                return False
            try:
                parsed = json.loads(trimmed, parse_constant=_refuse_constant)
            except (ValueError, RecursionError):
                return False
            return isinstance(parsed, (dict, list)) and same_value(held, parsed)
        return False
    if isinstance(sent, int):
        return type(held) is int and held == sent
    if isinstance(sent, float):
        if type(held) is float:
            return held == sent  # -0.0 == 0.0
        if type(held) is int and abs(sent) >= 1e16:
            return float(held) == sent
        return False
    if isinstance(sent, (list, tuple)):
        return (isinstance(held, list) and len(held) == len(sent)
                and all(same_value(h, s) for h, s in zip(held, sent)))
    if isinstance(sent, dict):
        return (isinstance(held, dict) and held.keys() == sent.keys()
                and all(same_value(held[k], sent[k]) for k in sent))
    return False


def differing_paths(held: Any, sent: Any, limit: int = 10) -> list[str]:
    """The dotted paths at which ``held`` does not hold ``sent``, at most ``limit``.

    A key the instance holds that was not sent differs, as does one sent and
    not held: the document is the record's, whole.
    """
    found: list[str] = []
    _differing(held, sent, "", found, limit)
    return found


def _differing(held: Any, sent: Any, path: str, found: list[str], limit: int) -> None:
    if len(found) >= limit:
        return
    if isinstance(sent, dict) and isinstance(held, dict):
        for key in sent:
            here = f"{path}.{key}" if path else str(key)
            if key not in held:
                found.append(here)
            else:
                _differing(held[key], sent[key], here, found, limit)
            if len(found) >= limit:
                return
        for key in held:
            if key not in sent:
                found.append(f"{path}.{key}" if path else str(key))
                if len(found) >= limit:
                    return
    elif not same_value(held, sent):
        found.append(path or "the whole document")


# --- reading back -----------------------------------------------------------------


def nimbus_wrote(metadata: dict[str, Any]) -> bool:
    """Whether an asset's metadata says nimbus wrote it: it holds ``nimbus_identifier``."""
    return IDENTIFIER_KEY in metadata


def written_tags(metadata: Any) -> list[str]:
    """The tags nimbus last wrote to an asset, as written, or none."""
    if isinstance(metadata, dict):
        kept = metadata.get(RECORD_KEY)
        if isinstance(kept, dict) and isinstance(kept.get("tags"), list):
            return [t for t in kept["tags"] if isinstance(t, str)]
    return []


def external_entries(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """The payloads an asset's metadata references (``EXTERNAL_KEY``), each a copy; none where it lists none.

    Raises ``UnreadableAsset`` where the key is not what nimbus writes, a
    list of objects each with a ``uri`` that is text: a reference whose
    address cannot be read is not one a reader could follow, and writing
    over it would lose what a person put there.
    """
    entries = metadata.get(EXTERNAL_KEY, [])
    if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("uri"), str) for e in entries):
        raise UnreadableAsset(
            f"an asset whose {EXTERNAL_KEY} is not what nimbus writes: a list of "
            "objects, each with a uri")
    return [_json_copy(e) for e in entries]


def with_reference(entries: list[dict[str, Any]],
                   entry: dict[str, Any]) -> list[dict[str, Any]] | None:
    """``entries`` once ``entry`` is referenced, or ``None`` where they reference it already.

    One entry for each address: a reference to an address listed already
    replaces that entry where its size or checksum differ, since the bytes
    there changed and the old ones are no longer what it holds; where they
    are the same, nothing is to be written, which is what lets an attach be
    repeated. Every other entry is kept as it stands, a person's among them.
    """
    facts = ("uri", "size_bytes", "sha256")
    for n, held in enumerate(entries):
        if held.get("uri") != entry["uri"]:
            continue
        if all(held.get(k) == entry.get(k) for k in facts):
            return None
        return [*entries[:n], dict(entry), *entries[n + 1:]]
    return [*entries, dict(entry)]


def payload_entries(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """The payloads an asset's metadata records as uploaded (``PAYLOADS_KEY``), each a copy; none where it lists none.

    Raises ``UnreadableAsset`` where the key is not what nimbus writes, a
    list of objects each with a ``filename`` that is text, for the reason
    ``external_entries`` gives.
    """
    entries = metadata.get(PAYLOADS_KEY, [])
    if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("filename"), str) for e in entries):
        raise UnreadableAsset(
            f"an asset whose {PAYLOADS_KEY} is not what nimbus writes: a list of "
            "objects, each with a filename")
    return [_json_copy(e) for e in entries]


def with_payload(entries: list[dict[str, Any]],
                 entry: dict[str, Any]) -> list[dict[str, Any]] | None:
    """``entries`` once ``entry`` records its file, or ``None`` where they record it so already.

    One entry for each file name, as the asset's content holds one file of
    each name: an entry of that name is replaced where anything in it
    differs, since the file now listed is the one just uploaded or found
    unchanged; every other entry is kept as it stands.
    """
    for n, held in enumerate(entries):
        if held.get("filename") != entry["filename"]:
            continue
        if held == entry:
            return None
        return [*entries[:n], dict(entry), *entries[n + 1:]]
    return [*entries, dict(entry)]


def unchanged_checksums(entries: list[dict[str, Any]], filename: str, sha256: str) -> set[str]:
    """The checksums by which the content listing ``filename`` shows the file of ``sha256`` is the one held.

    ``sha256:<hex>``, as nimbus declares one, and the ``checksum`` recorded
    in the entry of that name and that SHA-256, which is how the content
    listed the file when it was uploaded or found: a file the daemon sent is
    listed by a ``blake3:`` checksum, which nimbus does not compute, and its
    entry is what ties that checksum to the bytes nimbus hashed.
    """
    found = {f"sha256:{sha256}"}
    for held in entries:
        if (held.get("filename") == filename and held.get("sha256") == sha256
                and isinstance(held.get("checksum"), str) and held["checksum"]):
            found.add(held["checksum"])
    return found


def record_of(identifier: str, asset: dict[str, Any],
              links: list[tuple[str, str]]) -> CatalogRecord:
    """The record ``asset`` holds, as it was written where nimbus wrote it.

    An asset nimbus wrote gives back its title, type, tags and extras as they
    were written, from ``nimbus_record``; its extras un-nested by the keys
    listed there, each as the instance holds it, and its referenced
    payloads as ``external``. A key a person has since
    removed is not given; a tag a person added is. An asset a person made
    by hand, with no ``nimbus_identifier``, is read as it stands: its
    description as the title, its type and tags, and its top-level metadata
    as the extras. No key of the backend's own is given as an extra.

    Raises ``UnreadableAsset`` where the fields nimbus wrote are not in the
    shape it writes them.
    """
    metadata = asset.get("metadata")
    if not isinstance(metadata, dict):
        raise UnreadableAsset("an asset whose metadata is not a JSON object")
    held_tags = asset.get("tags")
    if not isinstance(held_tags, list) or not all(isinstance(t, str) for t in held_tags):
        raise UnreadableAsset("an asset whose tags are not a list of text")
    if not nimbus_wrote(metadata):
        description = asset.get("description")
        record_type = asset.get("record_type")
        return CatalogRecord(
            identifier=identifier,
            title=description if isinstance(description, str) else "",
            record_type=record_type if isinstance(record_type, str) else "",
            extras={k: v for k, v in metadata.items() if not k.startswith(OWN_PREFIX)},
            links=links,
            tags=list(held_tags),
        )
    kept = metadata.get(RECORD_KEY)
    if not (isinstance(kept, dict) and isinstance(kept.get("title"), str)
            and isinstance(kept.get("record_type"), str)
            and isinstance(kept.get("keys"), list)
            and all(isinstance(k, str) for k in kept["keys"])
            and isinstance(kept.get("tags"), list)
            and all(isinstance(t, str) for t in kept["tags"])):
        raise UnreadableAsset(f"an asset whose {RECORD_KEY} is not what nimbus writes")
    extras: dict[str, Any] = {}
    for key in kept["keys"]:
        parts = key.split(".")
        if not key or parts[0].startswith(OWN_PREFIX):
            continue
        place: Any = metadata
        for part in parts:
            if not isinstance(place, dict) or part not in place:
                break
            place = place[part]
        else:
            extras[key] = place
    spelled = {normalised_tag(t).lower(): t for t in reversed(kept["tags"])}
    tags = [spelled.get(normalised_tag(t).lower(), t) for t in held_tags]
    return CatalogRecord(
        identifier=identifier,
        title=kept["title"],
        record_type=kept["record_type"],
        extras=extras,
        links=links,
        external=external_entries(metadata),
        tags=tags,
    )
