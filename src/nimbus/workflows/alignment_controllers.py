"""The controllers of the nanobeam alignment: measure, correct, measure again.

Each controller does one SOP step with a quantitative observer (the screen
camera, or HAADF for 6.7) through an :class:`OpticsSession`:

==========================  ======================  ============================
controller                  knob                    SOP
==========================  ======================  ============================
:func:`centre`              BA1 (probe) / PLA       6.2, 6.4 re-centre; 6.5 PLA
:func:`correct_tilt`        BA2, via the OLf rock   6.2 tilt
:func:`focus`               CL3                     6.4 focus the dot; 6.7 MAG
:func:`correct_stigmation`  CL stigmator            6.4 above CM ~6000
:func:`check_aperture`      none -- the operator    6.6 off-centre aperture
==========================  ======================  ============================

**Supervised corrections.** Every controller takes ``approve``: when given,
each *correction* is proposed to it before it is written (knob, delta, and
what it is expected to do) and is written only on True. A refusal ends the
step with a handover, so the operator makes that correction by hand and the
step re-measures. The small response-measuring nudges and the OLf rock are
not proposed: they are capped, undone at once, and part of measuring.

The rules every controller follows:

- **Act only on a usable observation** (confidence >= 0.5). Anything less ends
  the step with a handover that says what the operator should do.
- **Never guess a response.** Corrections come from a response matrix measured
  on the spot by known nudges, because the response changes with CM (the
  centring BA1 walked as CM rose on 2026-11-05).
- **Every write is clipped to the step cap**, so a large correction takes
  several iterations, each measured.
- **A fixed number of tries**, then a handover. A controller never loops
  forever and never widens its own limits.
- **Every iteration is a decision record**: observation, action, and the
  numbers the decision used.

The operator observer is not accepted here: a yes/no cannot be turned into a
correction. Operator-judged steps are run by the procedure engine instead.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from .decision_records import DecisionLog, DecisionRecord, optics_digest
from .observers import Observation
from .optics_session import OpticsSession


@dataclass
class ControllerResult:
    step: str
    converged: bool
    iterations: int
    reason: str
    #: What the operator must do before the step can be retried, if anything.
    handover: str | None = None
    final: Observation | None = None


def _require_quantitative(observer: Any) -> None:
    if getattr(observer, "name", None) == "operator":
        raise TypeError(
            "controllers need a measuring observer; an operator's yes/no cannot "
            "be turned into a correction. Run operator-judged steps through the "
            "procedure engine."
        )


def _log(log: DecisionLog, step: str, decision: str, *, iteration: int = 0,
         obs: Observation | None = None, action: dict | None = None,
         before: dict | None = None, after: dict | None = None,
         **reasoning: Any) -> None:
    log.add(DecisionRecord(
        step=step, decided_by="controller", decision=decision, iteration=iteration,
        observation=obs.record() if obs is not None else None, action=action,
        state_before=optics_digest(before), state_after=optics_digest(after),
        reasoning={k: _plain(v) for k, v in reasoning.items()},
    ))


def _plain(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    return value


def _handover(step: str, iterations: int, message: str, obs: Observation | None,
              log: DecisionLog, optics: OpticsSession) -> ControllerResult:
    _log(log, step, "hand over: " + message, iteration=iterations, obs=obs,
         before=optics.state())
    return ControllerResult(step, False, iterations, message, handover=message, final=obs)


def _proposed(approve: Any, step: str, action: dict) -> bool:
    """True if the correction may be written (always, when nobody supervises)."""
    return True if approve is None else bool(approve(step, action))


def _declined(step: str, iteration: int, action: dict, obs: Observation | None,
              log: DecisionLog, optics: OpticsSession) -> ControllerResult:
    what = action.get("knob", "the move")
    return _handover(step, iteration, f"the operator declined the {what} correction "
                     f"{_plain(action.get('delta', action.get('to')))}: make it by hand, then confirm",
                     obs, log, optics)


def _xy(obs: Observation) -> np.ndarray:
    return np.array([obs.values["dx_px"], obs.values["dy_px"]], dtype=float)


def _clip(vector: np.ndarray, cap: int) -> np.ndarray:
    return np.clip(np.round(vector), -cap, cap)


def _solve(matrix: np.ndarray, rhs: np.ndarray) -> np.ndarray | None:
    """``matrix^-1 @ rhs``, or None if the response is too weak or degenerate."""
    if abs(np.linalg.det(matrix)) < 1e-6 or not np.all(np.isfinite(matrix)):
        return None
    return np.linalg.solve(matrix, rhs)


# --- centring: BA1 (probe, ALIGN) or PLA (disc, MAG) ------------------------------


def centre(optics: OpticsSession, observer: Any, log: DecisionLog, *,
           step: str = "centre", knob: str = "BA1", quantity: str = "probe",
           tol_px: float = 1.0, nudge: int = 0x100, max_iter: int = 8,
           approve: Any = None) -> ControllerResult:
    """Put the probe (or disc) on the target with ``knob``.

    The response matrix is measured first, by nudging each axis of the knob a
    known amount and putting it back. ``nudge`` must move the probe clearly
    (well above the centroid noise) and stay within the step cap.
    """
    _require_quantitative(observer)
    nudge = min(int(nudge), optics.step_caps[knob])
    obs = observer.observe(quantity)
    if not obs.usable:
        return _handover(step, 0, f"the {quantity} is not visible on the screen: bring it into "
                         f"view with {knob} and confirm", obs, log, optics)
    if np.hypot(*_xy(obs)) <= tol_px:
        _log(log, step, "already centred", obs=obs, before=optics.state(), tol_px=tol_px)
        return ControllerResult(step, True, 0, "already centred", final=obs)

    # Response matrix: pixels per count, one column per knob axis. Each nudge
    # goes TOWARDS the centre (by the sign of the offset on the matching
    # image axis): a probe already near the edge would otherwise be pushed
    # off the screen by the measurement itself. The knob axes are only
    # roughly aligned with the image (12 degrees on the simulator), which is
    # enough for choosing a sign.
    offset0 = _xy(obs)
    columns = []
    for axis in (0, 1):
        sign = -1 if offset0[axis] > 0 else 1
        delta = [0, 0]
        delta[axis] = sign * nudge
        optics.nudge_deflector(knob, *delta, why=f"{step}: measure response")
        moved = observer.observe(quantity)
        optics.nudge_deflector(knob, *(-d for d in delta), why=f"{step}: undo response nudge")
        if not moved.usable:
            return _handover(step, 0, f"lost the {quantity} while measuring how {knob} moves it",
                             moved, log, optics)
        columns.append((_xy(moved) - offset0) / delta[axis])
    response = np.column_stack(columns)
    _log(log, step, f"measured the {knob} response", obs=obs, before=optics.state(),
         response_px_per_count=response, nudge=nudge)

    for iteration in range(1, max_iter + 1):
        offset = _xy(obs)
        if np.hypot(*offset) <= tol_px:
            _log(log, step, "converged", iteration=iteration, obs=obs, before=optics.state(),
                 tol_px=tol_px)
            return ControllerResult(step, True, iteration - 1, "converged", final=obs)
        correction = _solve(response, -offset)
        if correction is None:
            return _handover(step, iteration, f"{knob} hardly moves the {quantity}; check it "
                             "by hand", obs, log, optics)
        move = _clip(correction, optics.step_caps[knob])
        proposal = {"knob": knob, "delta": [int(move[0]), int(move[1])],
                    "offset_px": [round(float(v), 2) for v in offset],
                    "expected_offset_px": [round(float(v), 2) for v in offset + response @ move]}
        if not _proposed(approve, step, proposal):
            return _declined(step, iteration, proposal, obs, log, optics)
        before = optics.state()
        optics.nudge_deflector(knob, int(move[0]), int(move[1]), why=f"{step}: centre")
        obs = observer.observe(quantity)
        _log(log, step, f"correct {knob}", iteration=iteration, obs=obs,
             action={"knob": knob, "delta": move.tolist()}, before=before,
             after=optics.state(), offset_px=offset, wanted=correction)
        if not obs.usable:
            return _handover(step, iteration, f"lost the {quantity} after a {knob} correction",
                             obs, log, optics)
    if np.hypot(*_xy(obs)) <= tol_px:
        return ControllerResult(step, True, max_iter, "converged", final=obs)
    return _handover(step, max_iter, f"centring with {knob} did not converge in {max_iter} "
                     "tries", obs, log, optics)


# --- tilt: BA2, judged by rocking OLf ------------------------------------------------


def _rock_shift(optics: OpticsSession, observer: Any, rock: int
                ) -> tuple[np.ndarray | None, Observation]:
    with optics.olf_rocked(+rock, why="tilt check: rock OLf +"):
        a = observer.observe("probe")
    with optics.olf_rocked(-rock, why="tilt check: rock OLf -"):
        b = observer.observe("probe")
    if not (a.usable and b.usable):
        return None, a if not a.usable else b
    return _xy(a) - _xy(b), a


def correct_tilt(optics: OpticsSession, observer: Any, log: DecisionLog, *,
                 step: str = "tilt", rock: int = 0x300, tol_px: float = 1.5,
                 nudge: int | None = None, max_iter: int = 10,
                 approve: Any = None) -> ControllerResult:
    """Make the probe stay put through focus (SOP 6.2), using BA2.

    The tilt shows as the probe moving sideways when OLf is rocked either way.
    ``tol_px`` must sit above the centroid noise of the defocused probe (~0.6
    px at a 0x300 rock on the simulator).
    """
    _require_quantitative(observer)
    cap = optics.step_caps["BA2"]
    nudge = min(int(nudge or cap), cap)
    shift, obs = _rock_shift(optics, observer, rock)
    if shift is None:
        return _handover(step, 0, "the probe leaves the screen when OLf is rocked: centre it "
                         "and confirm", obs, log, optics)
    if np.hypot(*shift) <= tol_px:
        _log(log, step, "no tilt", obs=obs, before=optics.state(), shift_px=shift, tol_px=tol_px)
        return ControllerResult(step, True, 0, "no tilt", final=obs)

    columns = []
    for axis in (0, 1):
        delta = [0, 0]
        delta[axis] = nudge
        optics.nudge_deflector("BA2", *delta, why=f"{step}: measure response")
        moved, _ = _rock_shift(optics, observer, rock)
        optics.nudge_deflector("BA2", *(-d for d in delta), why=f"{step}: undo response nudge")
        if moved is None:
            return _handover(step, 0, "lost the probe while measuring the BA2 response",
                             obs, log, optics)
        columns.append((moved - shift) / nudge)
    response = np.column_stack(columns)
    _log(log, step, "measured the BA2 response", obs=obs, before=optics.state(),
         response_px_per_count=response, shift_px=shift, rock=rock)

    for iteration in range(1, max_iter + 1):
        correction = _solve(response, -shift)
        if correction is None:
            return _handover(step, iteration, "BA2 hardly changes the through-focus shift; "
                             "check the tilt by hand", obs, log, optics)
        move = _clip(correction, cap)
        proposal = {"knob": "BA2", "delta": [int(move[0]), int(move[1])],
                    "through_focus_shift_px": [round(float(v), 2) for v in shift],
                    "expected_shift_px": [round(float(v), 2) for v in shift + response @ move]}
        if not _proposed(approve, step, proposal):
            return _declined(step, iteration, proposal, obs, log, optics)
        before = optics.state()
        optics.nudge_deflector("BA2", int(move[0]), int(move[1]), why=f"{step}: correct tilt")
        new_shift, obs = _rock_shift(optics, observer, rock)
        _log(log, step, "correct BA2", iteration=iteration, obs=obs,
             action={"knob": "BA2", "delta": move.tolist()}, before=before,
             after=optics.state(), shift_px=shift, wanted=correction)
        if new_shift is None:
            return _handover(step, iteration, "lost the probe after a BA2 correction",
                             obs, log, optics)
        shift = new_shift
        if np.hypot(*shift) <= tol_px:
            _log(log, step, "converged", iteration=iteration, obs=obs, before=optics.state(),
                 shift_px=shift, tol_px=tol_px)
            return ControllerResult(step, True, iteration, "converged", final=obs)
    return _handover(step, max_iter, f"the tilt did not converge in {max_iter} tries",
                     obs, log, optics)


# --- focus: CL3 ------------------------------------------------------------------------


def focus(optics: OpticsSession, observer: Any, log: DecisionLog, *,
          step: str = "focus", lens: str = "CL3", quantity: str = "probe",
          span: int = 0x800, spacing: int = 0x100, recentre_window: int = 1,
          approve: Any = None) -> ControllerResult:
    """Best focus with CL3, OLf untouched (in this mode OLf barely focuses).

    Scans ``lens`` over ``±span`` around its current value and fits a parabola
    near the best point. For the probe the metric is its size squared, which is
    quadratic in defocus; for HAADF (6.7) it is the gradient energy, maximised.
    If the best point is at the edge of the scan, the window moves once.

    Supervised, the scan is proposed once per window (it is many writes, all
    within ``±span``) and the final move to best focus once.
    """
    _require_quantitative(observer)

    def metric(o: Observation) -> float:
        if quantity == "sharpness":
            return -float(o.values["gradient_energy"])
        return float(o.values["sigma_major_px"]) ** 2

    centre_value = optics.state()["lenses"][lens]["value"]
    for window in range(recentre_window + 1):
        points: list[tuple[int, float]] = []
        last: Observation | None = None
        scan = {"knob": lens, "scan": [hex(centre_value - span), hex(centre_value + span)],
                "spacing": hex(spacing), "then": "back to the best point"}
        if not _proposed(approve, step, scan):
            return _declined(step, window, scan, last, log, optics)
        for value in range(centre_value - span, centre_value + span + 1, spacing):
            optics.move_lens(lens, value, why=f"{step}: scan")
            o = observer.observe(quantity)
            last = o
            if o.usable:
                points.append((value, metric(o)))
        if len(points) < 3:
            optics.move_lens(lens, centre_value, why=f"{step}: back to start")
            return _handover(step, window, f"too few usable frames while scanning {lens}; "
                             "focus by hand", last, log, optics)
        values = np.array([p[0] for p in points], dtype=float)
        scores = np.array([p[1] for p in points])
        best = int(np.argmin(scores))
        _log(log, step, f"scanned {lens}", iteration=window, obs=last, before=optics.state(),
             scan=[[int(v), float(m)] for v, m in points])
        at_edge = best in (0, len(points) - 1)
        if at_edge and window < recentre_window:
            centre_value = int(values[best])
            continue
        if at_edge:
            optics.move_lens(lens, int(values[best]), why=f"{step}: best of scan")
            return _handover(step, window, f"best focus lies beyond the {lens} scan; focus by "
                             "hand", last, log, optics)
        lo, hi = max(0, best - 2), min(len(points), best + 3)
        a, b, _c = np.polyfit(values[lo:hi], scores[lo:hi], 2)
        target = values[best] if a <= 0 else -b / (2 * a)
        target = int(round(min(max(target, values[lo]), values[hi - 1])))
        proposal = {"knob": lens, "to": hex(target), "from": hex(optics.state()["lenses"][lens]["value"])}
        if not _proposed(approve, step, proposal):
            optics.move_lens(lens, centre_value, why=f"{step}: declined, back to start")
            return _declined(step, window, proposal, last, log, optics)
        before = optics.state()
        optics.move_lens(lens, target, why=f"{step}: best focus")
        final = observer.observe(quantity)
        _log(log, step, "converged", iteration=window, obs=final,
             action={"knob": lens, "to": target}, before=before, after=optics.state(),
             fit=[a, b])
        return ControllerResult(step, True, window, "converged", final=final)
    raise AssertionError("unreachable")


# --- stigmation: CL stig ---------------------------------------------------------------


def _astig(obs: Observation) -> np.ndarray:
    e = float(obs.values["ellipticity"])
    angle = float(obs.values["angle_rad"])
    return e * np.array([math.cos(2 * angle), math.sin(2 * angle)])


def correct_stigmation(optics: OpticsSession, observer: Any, log: DecisionLog, *,
                       step: str = "stigmation", tol: float = 0.06,
                       nudge: int | None = None, max_iter: int = 8,
                       approve: Any = None) -> ControllerResult:
    """Make the probe round with the CL stigmator (needed above CM ~6000).

    Works on the astigmatism vector ``e (cos 2θ, sin 2θ)``, because the
    ellipticity alone says how much, not which way. ``tol`` sits above what
    noise gives a round probe.
    """
    _require_quantitative(observer)
    cap = optics.step_caps["CL_STIG"]
    nudge = min(int(nudge or cap), cap)
    obs = observer.observe("probe")
    if not obs.usable:
        return _handover(step, 0, "the probe is not visible: centre and focus it first",
                         obs, log, optics)
    if obs.values["ellipticity"] <= tol:
        _log(log, step, "already round", obs=obs, before=optics.state(), tol=tol)
        return ControllerResult(step, True, 0, "already round", final=obs)

    v0 = _astig(obs)
    columns = []
    for axis in (0, 1):
        delta = [0, 0]
        delta[axis] = nudge
        optics.nudge_deflector("CL_STIG", *delta, why=f"{step}: measure response")
        moved = observer.observe("probe")
        optics.nudge_deflector("CL_STIG", *(-d for d in delta), why=f"{step}: undo nudge")
        if not moved.usable:
            return _handover(step, 0, "lost the probe while measuring the stigmator",
                             moved, log, optics)
        columns.append((_astig(moved) - v0) / nudge)
    response = np.column_stack(columns)
    _log(log, step, "measured the CL stig response", obs=obs, before=optics.state(),
         response=response, astig=v0)

    for iteration in range(1, max_iter + 1):
        correction = _solve(response, -_astig(obs))
        if correction is None:
            return _handover(step, iteration, "the CL stigmator hardly changes the shape; "
                             "check by hand", obs, log, optics)
        move = _clip(correction, cap)
        proposal = {"knob": "CL_STIG", "delta": [int(move[0]), int(move[1])],
                    "ellipticity": round(float(obs.values["ellipticity"]), 3)}
        if not _proposed(approve, step, proposal):
            return _declined(step, iteration, proposal, obs, log, optics)
        before = optics.state()
        optics.nudge_deflector("CL_STIG", int(move[0]), int(move[1]), why=f"{step}: correct")
        obs = observer.observe("probe")
        _log(log, step, "correct CL stig", iteration=iteration, obs=obs,
             action={"knob": "CL_STIG", "delta": move.tolist()}, before=before,
             after=optics.state())
        if not obs.usable:
            return _handover(step, iteration, "lost the probe after a stigmator correction",
                             obs, log, optics)
        if obs.values["ellipticity"] <= tol:
            return ControllerResult(step, True, iteration, "converged", final=obs)
    return _handover(step, max_iter, f"stigmation did not converge in {max_iter} tries",
                     obs, log, optics)


# --- the condenser aperture: detected here, fixed by the operator ---------------------------


def check_aperture(optics: OpticsSession, observer: Any, log: DecisionLog, *,
                   step: str = "aperture", rock: int = 0x300, tol_px: float = 1.5,
                   approve: Any = None) -> ControllerResult:
    """Does the probe move when OLf is rocked? Then the aperture is off-centre (SOP 6.6).

    The operator's check on the F200 (2026-11-26): "rock OLf, centre the
    condenser aperture". It replaces the 2026-11-05 reading, "rock CL3: if the
    spot moves, centre the aperture". The measurement is the tilt check's; what
    makes it an aperture check is **when** it runs: after the small aperture
    goes in, with BA2 already corrected with the aperture out. So a
    through-focus shift now is the aperture's, and the fix is the aperture --
    never BA2.

    Nimbus never moves an aperture; it measures, hands over, and the procedure
    re-checks after the operator confirms. ``approve`` is accepted for a uniform
    signature; there is no correction to propose.
    """
    _require_quantitative(observer)
    shift, obs = _rock_shift(optics, observer, rock)
    if shift is None:
        return _handover(step, 0, "the probe leaves the screen when OLf is rocked: centre it "
                         "and confirm", obs, log, optics)
    if np.hypot(*shift) <= tol_px:
        _log(log, step, "aperture centred", obs=obs, before=optics.state(), shift_px=shift,
             tol_px=tol_px, rock=rock)
        return ControllerResult(step, True, 0, "aperture centred", final=obs)
    _log(log, step, "aperture off-centre", obs=obs, before=optics.state(), shift_px=shift,
         tol_px=tol_px, rock=rock)
    return _handover(step, 0, f"the probe moves {np.hypot(*shift):.1f} px when OLf is "
                     "rocked with the small aperture in: centre the condenser aperture with "
                     "its knobs (not BA2), then confirm", obs, log, optics)
