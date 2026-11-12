"""The LLM decision record: what the coordinator can vouch for, in the archive.

Every acquisition the agent requests and the operator approves carries one
record of *why that run exists*, written into the run's own ``acquisition.nxs``
under ``entry/nimbus/decisions/<decision_id>`` (an ``NXcollection``: NXem has
no class for a decision). One record per decision, one group per record, at
run level -- a decision produces the run, not one event inside it.

**Who writes it decides what it may say.** The model runs in the agent app,
on the untrusted side of the MCP boundary; the coordinator that writes the
archive never sees the model, its prompt or the operator's message. So the
record holds three kinds of value, and says which is which:

- **observed** by the coordinator: the request, its validated arguments, the
  options offered to that principal, the state that principal last read, the
  registry version, the approval and its time;
- **declared** by the operator in the credential file: model id, endpoint,
  weights hash, prompt version. Declared, not verified -- an MCP server cannot
  tell which model is calling it;
- **unavailable**, with a reason. Absence is recorded, never filled: a missing
  weights hash is ``"unavailable"`` plus why, not a guessed version.

The operator's chat message is not archived, and neither is its hash: the
coordinator never receives it (open decision 2 in the LLM brief stays open).

There is no ``rationale`` field. The MCP tools take no free text, so the model
has nowhere to put one, and replay must never read one anyway.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

#: Bumped when a field changes meaning. Readers check it before trusting a key.
DECISION_SCHEMA = "nimbus.decision/1"

#: Where the records live inside the archive.
DECISIONS_PATH = "entry/nimbus/decisions"

UNAVAILABLE = "unavailable"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def canonical_json(value: Any) -> str:
    """One spelling per value, so equal content hashes equally."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def content_hash(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode()).hexdigest()


def unavailable(reason: str) -> dict[str, str]:
    return {"value": UNAVAILABLE, "reason": reason}


def declared_model(declaration: Mapping[str, Any] | None) -> dict[str, Any]:
    """The operator's statement of which model this principal is.

    Each key is either the declared value or ``unavailable`` with a reason, so
    a reader never has to tell "not declared" from "empty".
    """
    if declaration is None:
        reason = "no model declared for this principal in the credential file"
        return {"source": "operator-declared, not verified",
                **{key: unavailable(reason)
                   for key in ("model_id", "endpoint", "weights_sha256", "prompt_version")}}
    out: dict[str, Any] = {"source": "operator-declared, not verified"}
    for key in ("model_id", "endpoint", "weights_sha256", "prompt_version"):
        value = declaration.get(key)
        if value:
            out[key] = value
        elif key == "weights_sha256":
            out[key] = unavailable("not declared; a hosted model has no weights to hash")
        else:
            out[key] = unavailable("not declared in the credential file")
    return out


def llm_decision_record(
    *,
    decision_id: str,
    requested_at: str,
    principal: str,
    model: Mapping[str, Any] | None,
    nimbus_version: str,
    registry_version: str,
    call: Mapping[str, Any],
    options: list[str],
    state_seen: Mapping[str, Any] | None,
    approved_by: str | None,
    approved_at: str,
    frame_index: int,
    frames: int,
) -> dict[str, Any]:
    """Build the ``llm`` variant of the decision record for one produced run."""
    if state_seen is None:
        state: Any = unavailable("this principal read no state before the request")
    else:
        state = {"sha256": content_hash(dict(state_seen)),
                 "snapshot_json": canonical_json(dict(state_seen))}
    return {
        "schema": DECISION_SCHEMA,
        "decision_id": decision_id,
        "decided_at": requested_at,
        "decider_kind": "llm",
        "decider": {"principal": principal, **declared_model(model)},
        "policy_version": {"nimbus": nimbus_version, "registry": registry_version},
        "inputs": {
            "state_read_by_principal": state,
            "operator_message": unavailable(
                "the coordinator never receives the operator's message"),
        },
        "options": options,
        "output": dict(call),
        "approval": {
            "kind": "operator",
            "by": approved_by or unavailable("no operator identified (nimbus login or NIMBUS_OPERATOR)"),
            "at": approved_at,
        },
        "produced": {"action_id": decision_id, "frame_index": frame_index, "frames": frames},
    }


# --- storage -------------------------------------------------------------------
#
# Zarr has no scalar dataset, so a scalar is stored as a ``_field_<name>``
# attribute -- the convention ``nxem.package`` turns back into a real field.
# A mapping becomes a sub-group; a list is stored as its canonical JSON, since
# NeXus has no field type for a heterogeneous list and these are short.


def write_record(parent: Any, record: Mapping[str, Any]) -> None:
    """Write ``record`` into the Zarr group ``parent``."""
    parent.attrs["NX_class"] = "NXcollection"
    for key, value in record.items():
        if isinstance(value, Mapping):
            write_record(parent.require_group(key), value)
        elif isinstance(value, (list, tuple)):
            parent.attrs[f"_field_{key}"] = canonical_json(list(value))
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"decision field {key!r} is not finite")
        elif value is None or isinstance(value, (str, int, float, bool)):
            if value is None:
                raise ValueError(f"decision field {key!r} is None; record why it is unavailable")
            parent.attrs[f"_field_{key}"] = value
        else:
            raise TypeError(f"decision field {key!r} has unsupported type {type(value).__name__}")


def group_name(decision_id: str) -> str:
    if not decision_id or not all(c.isalnum() or c in "_-" for c in decision_id):
        raise ValueError("decision ids must be letters, digits, '_' or '-'")
    return f"decision_{decision_id}"


def read_decisions(nxs_path: str | Path) -> list[dict[str, Any]]:
    """Every decision record in a packaged archive, as plain dicts.

    Lists come back as lists: the reader undoes the JSON the writer applied, by
    field name, so a string that merely looks like JSON is left alone.
    """
    import h5py

    def read(group: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, item in group.items():
            if isinstance(item, h5py.Group):
                out[key] = read(item)
                continue
            value = item[()]
            if isinstance(value, bytes):
                value = value.decode()
            elif hasattr(value, "item"):
                value = value.item()
            if key in _LIST_FIELDS and isinstance(value, str):
                value = json.loads(value)
            out[key] = value
        return out

    with h5py.File(nxs_path, "r") as handle:
        if DECISIONS_PATH not in handle:
            return []
        return [read(handle[DECISIONS_PATH][name])
                for name in sorted(handle[DECISIONS_PATH])]


_LIST_FIELDS = frozenset({"options"})
