"""Trusted simulator coordinator, independent of the MCP transport."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, NoReturn
from uuid import uuid4


from .. import __version__ as NIMBUS_VERSION
from ..experiments.single_frame import run_single_frame
from ..metadata.operator import current_operator
from .decision import content_hash, llm_decision_record, utc_now
from ..metadata.conventions import canonical_sample_id
from ..microscopes.mock import MockMicroscope

logger = logging.getLogger(__name__)

Permission = Literal["read", "acquire", "workflow"]
Status = Literal["pending", "running", "completed", "rejected", "expired", "failed"]


class AgentError(RuntimeError):
    """A deterministic refusal suitable for a tool response."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ModelDeclaration:
    """Which model the operator says is behind a principal. Declared, not verified:
    an MCP server cannot see who is calling it. Recorded in every decision."""

    model_id: str | None = None
    endpoint: str | None = None
    weights_sha256: str | None = None
    prompt_version: str | None = None

    def public(self) -> dict[str, str]:
        return {k: v for k, v in vars(self).items() if v}


@dataclass(frozen=True)
class Principal:
    name: str
    permissions: frozenset[Permission]
    model: ModelDeclaration | None = None

    def __post_init__(self) -> None:
        if (not self.name or len(self.name) > 64 or not self.name.isascii()
                or not all(c.isalnum() or c in "_-" for c in self.name)):
            raise ValueError("principal names must be 1-64 ASCII letters, digits, '_' or '-'")
        if self.name == "operator":
            raise ValueError("operator is a reserved principal name")
        if not self.permissions <= {"read", "acquire", "workflow"}:
            raise ValueError("unknown agent permission")


@dataclass(frozen=True)
class FrameParameters:
    sample_id: str
    size: int = 128
    dwell_s: float = 1e-6

    def __post_init__(self) -> None:
        if type(self.sample_id) is not str:
            raise ValueError("sample_id must be a string")
        object.__setattr__(self, "sample_id", canonical_sample_id(self.sample_id))
        if type(self.size) is not int or self.size not in (64, 128, 256):
            raise ValueError("size must be 64, 128 or 256")
        if type(self.dwell_s) not in (int, float):
            raise ValueError("dwell_s must be a finite number")
        if not math.isfinite(self.dwell_s) or not 1e-7 <= self.dwell_s <= 1e-5:
            raise ValueError("dwell_s must be between 1e-7 and 1e-5 seconds")

    def public(self) -> dict[str, object]:
        return {"sample_id": self.sample_id, "size": self.size, "dwell_s": self.dwell_s}


@dataclass
class _Action:
    action_id: str
    principal: Principal
    parameters: FrameParameters
    workflow: str
    frames: int
    epoch: int
    deadline: float
    status: Status = "pending"
    artifacts: tuple[str, ...] = ()
    error: str | None = None
    # The decision record's inputs, captured when the request is made.
    requested_at: str = ""
    tool: str = "acquire_single_frame"
    options: tuple[str, ...] = ()
    state_seen: dict[str, object] | None = None
    approved_at: str = ""
    approved_by: str | None = None

    def public(self) -> dict[str, object]:
        return {
            "action_id": self.action_id,
            "status": self.status,
            "simulation": True,
            "principal": self.principal.name,
            "workflow": self.workflow,
            "parameters": self.parameters.public(),
            "frames": self.frames,
            "ownership_epoch": self.epoch,
            "artifacts": list(self.artifacts),
            "error": self.error,
        }


class SimulatorCoordinator:
    """One client and execution thread shared by all adapters in this process.

    This class constructs its own exact MockMicroscope. It cannot accept a
    hardware client or workflow callback. Limits are simulated scan-time
    limits, NOT calibrated specimen-dose limits.
    """

    APPROVAL_TTL_S = 60.0
    MAX_PENDING = 32
    MAX_ACTIONS = 256
    MAX_FRAMES = 20
    MAX_SCAN_SECONDS = 5.0
    WORKFLOWS = {"single_frame": 1, "preview_pair": 2}

    @classmethod
    def registry(cls) -> dict[str, object]:
        """Everything that bounds what a request can do. Its hash is the
        registry version in each decision record, so a changed limit or
        workflow is visible in the archive without reading the code."""
        return {
            "workflows": dict(cls.WORKFLOWS),
            "parameters": {"size": [64, 128, 256], "dwell_s": [1e-7, 1e-5]},
            "limits": {"max_frames": cls.MAX_FRAMES,
                       "max_scan_seconds": cls.MAX_SCAN_SECONDS,
                       "approval_ttl_s": cls.APPROVAL_TTL_S},
        }

    def _options(self, principal: Principal) -> tuple[str, ...]:
        options = []
        if "acquire" in principal.permissions:
            options.append("acquire_single_frame")
        if "workflow" in principal.permissions:
            options += [f"request_workflow:{name}" for name in self.WORKFLOWS]
        return tuple(options)

    def __init__(
        self,
        directory: Path,
        principals: tuple[Principal, ...],
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        if len({p.name for p in principals}) != len(principals) or not principals:
            raise ValueError("configure at least one uniquely named principal")
        self._principals = {p.name: p for p in principals}
        self.directory = Path(directory).resolve()
        # A fresh directory prevents accidental overwrite or budget reuse.
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self._audit = (self.directory / "audit.jsonl").open("x", encoding="utf-8")
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nimbus-simulator")
        self._clock = clock
        self._actions: dict[str, _Action] = {}
        self._epoch = 0
        self._frames_used = 0
        self._scan_seconds_used = 0.0
        self._faulted = False
        self._closed = False
        self.registry_version = content_hash(self.registry())
        # The last state each principal read: what the agent had in front of it
        # when it asked. Captured into the request, not re-read at approval.
        self._last_state: dict[str, dict[str, object]] = {}
        self._capabilities = {"haadf": True, "beam_blank": True}
        self._scope = self._executor.submit(MockMicroscope).result()
        self._executor.submit(self._scope.set_beam_blanked, True).result()
        try:
            self._record("started", "operator", simulation=True)
        except OSError:
            self._executor.shutdown()
            self._audit.close()
            raise

    def _record(self, event: str, actor: str, **fields: object) -> None:
        try:
            self._audit.write(json.dumps({
                "time_ns": time.time_ns(), "event": event, "actor": actor,
                "ownership_epoch": self._epoch, **fields,
            }, allow_nan=False) + "\n")
            self._audit.flush()
            os.fsync(self._audit.fileno())
        except OSError:
            self._faulted = True
            logger.exception("Agent audit failed; coordinator is disabled")
            raise

    def _deny(self, actor: str, code: str, message: str) -> NoReturn:
        self._record("denied", actor, code=code)
        raise AgentError(code, message)

    def _authorize(self, principal: Principal, permission: Permission) -> None:
        if self._closed:
            raise AgentError("closed", "coordinator is shut down")
        if self._faulted:
            raise AgentError("faulted", "operator intervention is required")
        if self._principals.get(principal.name) != principal:
            self._deny("unknown", "unauthorized", "principal is not configured")
        if permission not in principal.permissions:
            self._deny(principal.name, "forbidden", f"{permission} permission is required")

    def _state(self) -> dict[str, object]:
        state = self._scope.get_instrument_state()
        return {
            "instrument": "mock", "simulation": True, "hardware_enabled": False,
            "observed_at_ns": time.time_ns(), "ownership_epoch": self._epoch,
            "beam_blanked": self._scope.get_beam_blanked(),
            "imaging_mode": state["imaging_mode"],
            "capabilities": dict(self._capabilities),
            "frames_remaining": self.MAX_FRAMES - self._frames_used,
            "scan_seconds_remaining": self.MAX_SCAN_SECONDS - self._scan_seconds_used,
        }

    def get_state(self, principal: Principal) -> dict[str, object]:
        with self._lock:
            self._authorize(principal, "read")
            state = self._executor.submit(self._state).result()
            self._record("state_read", principal.name)
            self._last_state[principal.name] = dict(state)
            return state

    def list_workflows(self, principal: Principal) -> list[dict[str, object]]:
        with self._lock:
            self._authorize(principal, "read")
            return [
                {"id": name, "frames": frames, "simulation": True,
                 "effects": ["simulated HAADF scan",
                             "one archived NXem run per frame (acquisition.nxs)"]}
                for name, frames in self.WORKFLOWS.items()
            ]

    def request(
        self, principal: Principal, parameters: FrameParameters,
        *, workflow: str = "single_frame", as_workflow: bool = False,
    ) -> dict[str, object]:
        with self._lock:
            self._authorize(principal, "workflow" if as_workflow else "acquire")
            if type(parameters) is not FrameParameters:
                self._deny(principal.name, "invalid_parameters", "use validated frame parameters")
            if workflow not in self.WORKFLOWS or not as_workflow and workflow != "single_frame":
                self._deny(principal.name, "unknown_workflow", "workflow is not approved")
            self._expire()
            if len(self._actions) >= self.MAX_ACTIONS:
                self._deny(principal.name, "session_limit", "start a new simulator session")
            if sum(a.status == "pending" for a in self._actions.values()) >= self.MAX_PENDING:
                self._deny(principal.name, "queue_full", "pending action limit reached")
            action = _Action(
                uuid4().hex, principal, parameters, workflow,
                self.WORKFLOWS[workflow], self._epoch,
                self._clock() + self.APPROVAL_TTL_S,
                requested_at=utc_now(),
                tool="request_workflow" if as_workflow else "acquire_single_frame",
                options=self._options(principal),
                state_seen=self._last_state.get(principal.name),
            )
            self._record("requested", principal.name, **action.public())
            self._actions[action.action_id] = action
            return action.public()

    def _expire(self) -> None:
        for action in self._actions.values():
            if action.status == "pending" and self._clock() >= action.deadline:
                self._record("expired", action.principal.name, action_id=action.action_id)
                action.status = "expired"

    def _owned_action(self, principal: Principal, action_id: str) -> _Action:
        self._authorize(principal, "read")
        action = self._actions.get(action_id)
        if action is None or action.principal != principal:
            self._deny(principal.name, "not_found", "no action belonging to this principal")
        return action

    def get_action(self, principal: Principal, action_id: str) -> dict[str, object]:
        with self._lock:
            action = self._owned_action(principal, action_id)
            self._expire()
            return action.public()

    def cancel(self, principal: Principal, action_id: str) -> dict[str, object]:
        with self._lock:
            action = self._owned_action(principal, action_id)
            if action.status != "pending":
                self._deny(principal.name, "not_pending", "only unstarted work can be cancelled")
            self._record("cancelled", principal.name, action_id=action_id)
            action.status = "rejected"
            return action.public()

    # These methods are trusted in-process operator APIs, never MCP tools.
    def pending(self) -> list[dict[str, object]]:
        with self._lock:
            self._expire()
            return [a.public() for a in self._actions.values() if a.status == "pending"]

    def invalidate(self) -> None:
        with self._lock:
            self._record("ownership_invalidated", "operator")
            self._epoch += 1
            for action in self._actions.values():
                if action.status == "pending":
                    action.status = "rejected"
                    action.error = "ownership_changed"

    def approve(self, action_id: str) -> dict[str, object]:
        with self._lock:
            if self._closed or self._faulted:
                raise AgentError("unavailable", "coordinator is disabled")
            self._expire()
            action = self._actions.get(action_id)
            if action is None:
                self._deny("operator", "not_found", "unknown action")
            if action.status != "pending" or action.epoch != self._epoch:
                self._deny("operator", "not_pending", "action is expired, invalidated or already consumed")
            # Approval binds the entire immutable request; no replacement
            # parameters or caller-supplied approval token can be submitted.
            action.approved_at = utc_now()
            action.approved_by = (current_operator() or {}).get("name")
            self._record("approved", "operator", decision_id=action.action_id,
                         approved_by=action.approved_by, **action.public())
            action.status = "running"
            try:
                artifacts = self._executor.submit(self._execute, action).result()
                self._record("completed", action.principal.name,
                             action_id=action_id, artifacts=list(artifacts))
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                action.status = "failed"
                action.error = str(exc)
                logger.exception("Simulator action %s failed", action_id)
                if not self._faulted:
                    self._record("failed", action.principal.name,
                                 action_id=action_id, error=action.error)
                raise
            action.artifacts = artifacts
            action.status = "completed"
            return action.public()

    def _execute(self, action: _Action) -> tuple[str, ...]:
        if action.epoch != self._epoch or self._clock() >= action.deadline:
            raise AgentError("stale_approval", "request is no longer current")
        if any(self._capabilities.get(name) is not True for name in ("haadf", "beam_blank")):
            raise AgentError("capability_unavailable", "positive capability declarations are required")
        state = self._state()
        if state["imaging_mode"] != "STEM" or state["beam_blanked"] is not True:
            raise AgentError("not_prepared", "simulator must be in STEM with beam blanked")
        parameters = action.parameters
        scan_seconds = parameters.size ** 2 * parameters.dwell_s * action.frames
        if (self._frames_used + action.frames > self.MAX_FRAMES
                or self._scan_seconds_used + scan_seconds > self.MAX_SCAN_SECONDS):
            raise AgentError("exposure_limit", "session frame or simulated scan-time budget exceeded")
        # Charge the whole workflow before starting and never refund failures:
        # an uncertain acquisition must not free budget for an automatic retry.
        self._record("execution_started", action.principal.name, action_id=action.action_id,
                     frames=action.frames, scan_seconds=scan_seconds)
        self._frames_used += action.frames
        self._scan_seconds_used += scan_seconds
        artifacts: list[str] = []
        try:
            self._scope.set_beam_blanked(False)
            for index in range(action.frames):
                # The real experiment, not a bare array: snapshot, NXem working
                # store, a packaged and validated acquisition.nxs, preview and
                # manifest -- the same record a script would produce. Its
                # run directory lives inside this session's directory, and a
                # simulated run is never deposited into a configured catalog
                # (``runs.storage.deposit_run``).
                result = run_single_frame(
                    self._scope, sample_id=parameters.sample_id,
                    dwell=parameters.dwell_s, shape=(parameters.size, parameters.size),
                    data_root=self.directory / "runs",
                    decisions=[self._decision(action, index)],
                )
                if result.archive is None or not Path(result.archive).is_file():
                    raise RuntimeError("the run finished without an archive")
                artifacts.append(Path(result.archive).as_uri())
        finally:
            try:
                self._scope.set_beam_blanked(True)
                if self._scope.get_beam_blanked() is not True:
                    raise AgentError("blanking_unconfirmed", "simulator blanking could not be verified")
            except (RuntimeError, OSError, TypeError, ValueError):
                self._faulted = True
                logger.exception("Blanking failed; simulator coordinator is disabled")
                raise
        return tuple(artifacts)

    def _decision(self, action: _Action, index: int) -> dict[str, object]:
        """The ``llm`` decision record for frame ``index`` of an approved action."""
        principal = action.principal
        return llm_decision_record(
            decision_id=action.action_id,
            requested_at=action.requested_at,
            principal=principal.name,
            model=principal.model.public() if principal.model else None,
            nimbus_version=NIMBUS_VERSION,
            registry_version=self.registry_version,
            call={"tool": action.tool, "workflow": action.workflow,
                  "arguments": action.parameters.public()},
            options=list(action.options),
            state_seen=action.state_seen,
            approved_by=action.approved_by,
            approved_at=action.approved_at,
            frame_index=index,
            frames=action.frames,
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._executor.submit(self._scope.set_beam_blanked, True).result()
                if self._executor.submit(self._scope.get_beam_blanked).result() is not True:
                    raise AgentError("blanking_unconfirmed", "shutdown blanking could not be verified")
                self.invalidate()
                self._record("closed", "operator")
            finally:
                self._closed = True
                self._executor.shutdown(wait=True)
                self._audit.close()

    def __enter__(self) -> SimulatorCoordinator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
