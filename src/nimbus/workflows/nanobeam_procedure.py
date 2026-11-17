"""The nanobeam (quasi-parallel STEM) alignment as data, and the engine that runs it.

:func:`nanobeam_procedure` writes SOP 6.2–6.6 (F200 NBD SOP v0.2) as a list of
:class:`StepSpec`. :class:`AlignmentEngine` runs the list step by step inside
one :class:`~.optics_session.OpticsSession`:

- **Controller steps** (centre, tilt, focus, stigmation, aperture) run their
  controller when a camera observer is available. Without one -- the real
  column today -- the engine asks the operator to do the step by hand and
  confirm, and records the values they set. The deterministic writes (the CM
  ramp, copying the condenser into MAG, mode switches) are made by nimbus
  either way.
- **Operator steps** (probe size, apertures, PLA neutral) are never done by
  nimbus: the engine says what is needed, waits for "done", and records it.
- **A handover** (a controller could not finish, or needs the aperture
  centred) asks the operator to fix it and retries the step. Each step has a
  fixed number of attempts; the whole run has a loop guard.
- **A failed check with an edge** goes back to the named step (the MAG ↔ ALIGN
  round trip failing goes back to the copy).

On success the column is **kept** aligned (``OpticsSession.keep``). On abort,
or any exception, the session restores the starting state. Every step,
answer and correction is a :class:`~.decision_records.DecisionRecord`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from . import alignment_controllers as controllers
from .decision_records import DecisionLog, DecisionRecord, optics_digest
from .optics_session import OpticsSession, RestoreReport

#: STEM function-mode indices on the F200, by the names the steps use.
MODE_INDEX = {"Alignment": 0, "MAG": 2}

#: Lenses copied from ALIGN into MAG (SOP 6.5). Each mode keeps its own value
#: for a lens under FLC, so nothing carries over by itself.
COPIED_LENSES = ("CL1", "CL2", "CL3", "CM")

CONTROLLER_KINDS = ("centre", "tilt", "focus", "stigmation", "aperture")
KINDS = CONTROLLER_KINDS + ("operator", "set_lens", "copy_to_mag", "round_trip")

#: What the operator is asked to do when a controller step runs without a camera.
_BY_HAND = {
    "centre": "Centre the {quantity} on the screen with {knob}.",
    "tilt": "Rock OLf through focus and correct with Beam Align 2 until the probe stays in place.",
    "focus": "Focus the probe with CL3 (not OLf).",
    "stigmation": "Make the probe round with the CL stigmator.",
    "aperture": "Rock CL3: if the probe moves sideways, centre the condenser aperture with its knobs.",
}


@dataclass(frozen=True)
class StepSpec:
    name: str
    sop: str
    kind: str
    #: Function mode the step runs in ("Alignment", "MAG"), or None for any.
    mode: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    #: For operator steps: what to do.
    instruction: str | None = None
    #: Step to go back to when this one fails (not a handover).
    on_fail: str | None = None
    max_attempts: int = 3

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown step kind {self.kind!r}")
        if self.kind == "operator" and not self.instruction:
            raise ValueError(f"operator step {self.name!r} needs an instruction")


def nanobeam_procedure(*, target_cm: int = 0x4000, cm_step: int = 0x1000,
                       stig_from_cm: int = 0x6000) -> list[StepSpec]:
    """SOP 6.2–6.6 as data.

    ``target_cm``: CM 0x4000 worked on 2026-11-05 and 0x8000 was too blurry,
    so 0x4000 is the default until the trade-off is measured (SOP 6.9).
    The CM ramp is unrolled into one block per ``cm_step``, re-focusing and
    re-centring after each, as was done by hand.
    """
    steps = [
        StepSpec("align_start", "6.2", "operator", "Alignment",
                 instruction="Stop the scan and press PLA neutral."),
        StepSpec("centre_dot", "6.2", "centre", "Alignment"),
        StepSpec("tilt", "6.2", "tilt", "Alignment"),
        StepSpec("centre_after_tilt", "6.2", "centre", "Alignment"),
        StepSpec("spot1_ca_out", "6.3", "operator", "Alignment",
                 instruction="Set probe size 1, then remove the condenser aperture."),
        StepSpec("centre_spot1", "6.3", "centre", "Alignment"),
    ]
    for cm in range(cm_step, int(target_cm) + 1, cm_step):
        tag = f"cm_{cm:04x}"
        steps += [
            StepSpec(f"{tag}_raise", "6.4", "set_lens", "Alignment",
                     params={"lens": "CM", "value": cm}),
            StepSpec(f"{tag}_focus", "6.4", "focus", "Alignment"),
            StepSpec(f"{tag}_centre", "6.4", "centre", "Alignment"),
            StepSpec(f"{tag}_tilt", "6.4", "tilt", "Alignment"),
        ]
        if cm >= stig_from_cm:
            steps.append(StepSpec(f"{tag}_stig", "6.4", "stigmation", "Alignment"))
        steps.append(StepSpec(f"{tag}_recentre", "6.4", "centre", "Alignment"))
    steps += [
        StepSpec("copy_to_mag", "6.5", "copy_to_mag", "Alignment"),
        StepSpec("centre_disc", "6.5", "centre", "MAG",
                 params={"knob": "PLA", "quantity": "disc"}),
        StepSpec("round_trip", "6.5", "round_trip", None, on_fail="copy_to_mag"),
        StepSpec("check_align_centred", "6.5", "centre", "Alignment"),
        StepSpec("insert_small_ca", "6.6", "operator", "MAG",
                 instruction="Insert the smallest condenser aperture (e.g. 10 µm)."),
        StepSpec("focus_small_ca", "6.6", "focus", "Alignment"),
        StepSpec("aperture_check", "6.6", "aperture", "Alignment", max_attempts=4),
        StepSpec("final_centre", "6.6", "centre", "Alignment"),
    ]
    names = [s.name for s in steps]
    if len(set(names)) != len(names):
        raise AssertionError("step names must be unique")
    return steps


@dataclass
class EngineResult:
    completed: bool
    #: Name of the step the run stopped at, when it did not complete.
    stopped_at: str | None
    reason: str
    log: DecisionLog
    restore_report: RestoreReport | None
    #: The optics of every mode as first entered: the way back to normal STEM.
    baselines: dict[tuple, dict] = field(default_factory=dict)


class AlignmentEngine:
    """Runs a procedure. ``ask`` is how the operator is reached: a prompt in,
    a reply out (``input`` at the console, a GUI, or a script in tests)."""

    def __init__(self, microscope: Any, *, ask: Callable[[str], str],
                 camera: Any = None, log: DecisionLog | None = None,
                 step_caps: dict[str, int] | None = None, loop_factor: int = 3):
        self.microscope = microscope
        self.ask = ask
        self.camera = camera
        self.log = log if log is not None else DecisionLog()
        self.step_caps = step_caps
        self.loop_factor = int(loop_factor)

    # --- the run ---------------------------------------------------------------

    def run(self, procedure: list[StepSpec]) -> EngineResult:
        index = {spec.name: i for i, spec in enumerate(procedure)}
        attempts: Counter[str] = Counter()
        executions = 0
        limit = self.loop_factor * len(procedure)
        stopped_at, reason, completed = None, "", False
        with OpticsSession(self.microscope, step_caps=self.step_caps) as optics:
            self._engine(optics, "start", "run started",
                         camera=getattr(self.camera, "name", None),
                         steps=[s.name for s in procedure])
            i = 0
            while i < len(procedure):
                spec = procedure[i]
                executions += 1
                if executions > limit:
                    stopped_at, reason = spec.name, f"loop guard: more than {limit} step runs"
                    break
                self._ensure_mode(optics, spec)
                status, message = self._execute(spec, optics)
                if status == "ok":
                    self._engine(optics, spec.name, "step done", sop=spec.sop)
                    i += 1
                    continue
                if status == "abort":
                    # The operator said stop. Never re-asked, never retried.
                    stopped_at, reason = spec.name, "aborted by the operator"
                    break
                attempts[spec.name] += 1
                if attempts[spec.name] >= spec.max_attempts:
                    stopped_at = spec.name
                    reason = f"{spec.name} failed {attempts[spec.name]} times: {message}"
                    break
                if status == "failed" and spec.on_fail:
                    self._engine(optics, spec.name, f"go back to {spec.on_fail}", why=message)
                    i = index[spec.on_fail]
                    continue
                if not self._operator_fixes(optics, spec, message):
                    stopped_at, reason = spec.name, "aborted by the operator"
                    break
            else:
                completed, reason = True, "procedure complete"
                optics.keep()
            self._engine(optics, stopped_at or "end", reason, completed=completed)
            baselines = optics.baselines
        return EngineResult(completed, stopped_at, reason, self.log,
                            optics.restore_report, baselines)

    # --- one step ------------------------------------------------------------------

    def _execute(self, spec: StepSpec, optics: OpticsSession) -> tuple[str, str]:
        if spec.kind == "operator":
            return ("ok", "") if self._operator_does(optics, spec, spec.instruction) \
                else ("abort", "aborted")
        if spec.kind == "set_lens":
            optics.move_lens(spec.params["lens"], int(spec.params["value"]),
                             why=f"{spec.name} (SOP {spec.sop})")
            return "ok", ""
        if spec.kind == "copy_to_mag":
            return self._copy_to_mag(optics, spec)
        if spec.kind == "round_trip":
            return self._round_trip(optics, spec)
        # Controller kinds.
        if self.camera is None:
            text = _BY_HAND[spec.kind].format(
                quantity=spec.params.get("quantity", "probe"),
                knob={"PLA": "PLA"}.get(spec.params.get("knob", "BA1"), "Beam Align 1"))
            return ("ok", "") if self._operator_does(optics, spec, text) else ("abort", "aborted")
        result = self._controller(spec, optics)
        if result.converged:
            return "ok", ""
        return "handover", result.handover or result.reason

    def _controller(self, spec: StepSpec, optics: OpticsSession) -> controllers.ControllerResult:
        kwargs = dict(spec.params)
        kwargs["step"] = spec.name
        run = {
            "centre": controllers.centre,
            "tilt": controllers.correct_tilt,
            "focus": controllers.focus,
            "stigmation": controllers.correct_stigmation,
            "aperture": controllers.check_aperture,
        }[spec.kind]
        return run(optics, self.camera, self.log, **kwargs)

    def _ensure_mode(self, optics: OpticsSession, spec: StepSpec) -> None:
        if spec.mode is None:
            return
        here = (self.microscope.get_function_mode() or {}).get("index")
        if here != MODE_INDEX[spec.mode]:
            optics.select_function_mode(spec.mode, why=f"{spec.name} runs in {spec.mode}")

    # --- deterministic steps -----------------------------------------------------------

    def _copy_to_mag(self, optics: OpticsSession, spec: StepSpec) -> tuple[str, str]:
        """SOP 6.5: MAG gets the condenser reached in ALIGN.

        **FLC is global on the F200** (measured 2026-11-16): a lens under FLC
        has one value in every mode, so CL3 and CM -- moved through FLC in the
        CM ramp -- are already in MAG. A lens still off FLC (CL1, CL2 when only
        the probe size set them) reads its *own* preset in each mode, so it is
        **pinned** first: put under FLC at the value it already has in ALIGN.
        That is a zero-size write -- nothing on the beam changes -- and it makes
        the ALIGN value the MAG value too. Then MAG is read back.

        If MAG still disagrees -- an instrument where FLC is per mode after
        all -- the lens is moved in MAG in capped writes, as this step used to
        do, and the record says so.
        """
        align = optics.state()
        values = {n: align["lenses"][n]["value"] for n in COPIED_LENSES}
        pinned = [n for n in COPIED_LENSES if not align["lenses"][n]["flc"]]
        for name in pinned:
            optics.set_lens(name, values[name], why=f"{spec.name}: pin {name} under FLC in ALIGN")
        optics.select_function_mode("MAG", why="check the condenser in MAG")
        mag = optics.state()["lenses"]
        moved = []
        for name, value in values.items():
            if mag[name] != {"value": value, "flc": True}:
                moved.append(name)
                optics.move_lens(name, value, why=f"{spec.name}: MAG disagreed; copy {name} from ALIGN")
        self._copied = values
        decision = ("condenser already shared with MAG" if not moved
                    else "MAG disagreed; copied the condenser into MAG")
        self._engine(optics, spec.name, decision,
                     values={k: hex(v) for k, v in values.items()},
                     pinned_in_align=pinned, moved_in_mag=moved)
        return "ok", ""

    def _round_trip(self, optics: OpticsSession, spec: StepSpec) -> tuple[str, str]:
        """SOP 6.5 step 4: the values must survive MAG -> ALIGN -> MAG."""
        copied = getattr(self, "_copied", None)
        if not copied:
            return "failed", "nothing has been copied into MAG yet"
        optics.select_function_mode("Alignment", why="round-trip check")
        align = {n: optics.state()["lenses"][n]["value"] for n in COPIED_LENSES}
        optics.select_function_mode("MAG", why="round-trip check")
        mag = {n: optics.state()["lenses"][n]["value"] for n in COPIED_LENSES}
        bad = {n: (hex(align[n]), hex(mag[n])) for n in COPIED_LENSES
               if not (align[n] == mag[n] == copied[n])}
        self._engine(optics, spec.name, "round trip " + ("failed" if bad else "held"),
                     differences=bad)
        return ("failed", f"MAG and ALIGN disagree after a round trip: {bad}") if bad \
            else ("ok", "")

    # --- the operator ---------------------------------------------------------------------

    def _reply(self, prompt: str, accepted: tuple[str, ...]) -> str:
        for _ in range(5):
            reply = str(self.ask(prompt)).strip().lower()
            if reply in accepted:
                return reply
        return "abort"

    def _operator_does(self, optics: OpticsSession, spec: StepSpec, text: str) -> bool:
        before = optics.state()
        reply = self._reply(f"[SOP {spec.sop}] {text}\nType 'done' when finished, "
                            "or 'abort': ", ("done", "abort"))
        self.log.add(DecisionRecord(
            step=spec.name, decided_by="operator",
            decision="done by hand" if reply == "done" else "aborted",
            state_before=optics_digest(before), state_after=optics_digest(optics.state()),
            reasoning={"instruction": text}))
        return reply == "done"

    def _operator_fixes(self, optics: OpticsSession, spec: StepSpec, message: str) -> bool:
        before = optics.state()
        reply = self._reply(f"[SOP {spec.sop}] {spec.name}: {message}\nFix it and type "
                            "'done' to retry the step, or 'abort': ", ("done", "abort"))
        self.log.add(DecisionRecord(
            step=spec.name, decided_by="operator",
            decision="fixed, retry" if reply == "done" else "aborted",
            state_before=optics_digest(before), state_after=optics_digest(optics.state()),
            reasoning={"handover": message}))
        return reply == "done"

    def _engine(self, optics: OpticsSession, step: str, decision: str, **reasoning: Any) -> None:
        self.log.add(DecisionRecord(step=step, decided_by="engine", decision=decision,
                                    state_before=optics_digest(optics.state()),
                                    reasoning=reasoning))
