"""Guided first session for the nanobeam work on the F200.

Everything built for the alignment and the 4D-STEM capture rests on API
behaviour that has not been seen on the column yet. This walks through those
questions in a safe order -- read-only first, then small writes that are put
back -- and records one answer per step, so a booking produces answers rather
than improvisation.

    nimbus nbd-session --host <microscope-pc> [--out <dir>]

**Run with the operator at the console.** Every write asks first and goes
through ``OpticsSession``, so the step caps apply and the column is restored
(the manual-alignment step is the exception: it keeps a completed alignment,
as it would in use).

Each step appends to ``session.json`` in ``--out``; frames go beside it as
``.npy``. A step can be skipped, the session quit and restarted later: steps
already answered are not asked again.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

#: Every route the steps below use. A server missing any of them is stale.
ROUTES_USED = frozenset({
    "get_optics_state", "set_lens_flc", "release_lens_flc", "set_deflector",
    "get_function_mode", "select_function_mode", "get_screen_position",
    "get_beam_camera_settings", "acquire_beam_image", "get_detector_inserted",
    "insert_detector", "retract_detector", "acquire_haadf", "park_beam", "acquire_ed",
})


class Stop(Exception):
    """The operator, or a precondition, ended the session."""


@dataclass
class Session:
    microscope: Any
    ask: Callable[[str], str]
    out: Path
    results: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        path = self.out / "session.json"
        if path.exists():
            self.results = json.loads(path.read_text())

    # --- talking to the operator ------------------------------------------------

    def say(self, text: str) -> None:
        print(text)

    def yes(self, question: str) -> bool:
        while True:
            reply = str(self.ask(f"{question} [y/n] ")).strip().lower()
            if reply in ("y", "yes"):
                return True
            if reply in ("n", "no"):
                return False
            if reply == "quit":
                raise Stop("quit by the operator")

    def text(self, question: str, default: str = "") -> str:
        reply = str(self.ask(f"{question}{f' [{default}]' if default else ''} ")).strip()
        if reply == "quit":
            raise Stop("quit by the operator")
        return reply or default

    def ready(self, instruction: str) -> None:
        """An operator action, confirmed before going on."""
        while True:
            reply = str(self.ask(f"{instruction}\n  'done' when ready, or 'quit': ")).strip().lower()
            if reply == "done":
                return
            if reply == "quit":
                raise Stop("quit by the operator")

    # --- recording ------------------------------------------------------------------

    def record(self, step: str, entry: dict[str, Any]) -> None:
        entry["recorded_utc"] = datetime.now(timezone.utc).isoformat()
        self.results[step] = entry
        (self.out / "session.json").write_text(
            json.dumps(self.results, indent=2, default=_plain), encoding="utf-8")

    def save_frame(self, name: str, image: Any) -> str:
        path = self.out / f"{name}.npy"
        np.save(path, np.asarray(image))
        return path.name


def _plain(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if hasattr(value, "item"):
        return value.item()
    if hasattr(value, "value"):
        return value.value
    return repr(value)


def _raw_screen(m: Any) -> Any:
    """The raw screen index from the server, not the client's mapping of it."""
    if hasattr(m, "_call"):
        return m._call("get_screen_position")
    position = m.get_screen_position()
    return getattr(position, "value", repr(position))


def _hex_lens(state: dict, name: str) -> dict:
    lens = state["lenses"][name]
    return {"value": hex(lens["value"]), "flc": lens["flc"]}


def _session(m: Any):
    from ..workflows.optics_session import OpticsSession

    return OpticsSession(m)


# --- the steps, in a safe order ---------------------------------------------------------


def s00_server(s: Session) -> dict:
    build = getattr(s.microscope, "server_build", None)
    if build is None:
        return {"server_build": None, "note": "not a remote server (no build reported)"}
    problems = build.problems()
    missing = sorted(ROUTES_USED - build.routes) if build.routes else ["(no route list)"]
    entry = {"server_revision": build.server_revision, "client_revision": build.client_revision,
             "problems": problems, "missing_routes": missing}
    if missing:
        s.record("s00_server", {**entry, "status": "stale"})
        raise Stop(f"the server lacks {missing}: re-stage it from this branch first")
    return entry


def s01_snapshot(s: Session) -> dict:
    m = s.microscope
    entry = {"optics": m.get_optics_state(), "function_mode": m.get_function_mode(),
             "screen_raw": _raw_screen(m),
             "capabilities": getattr(m, "declared_capabilities", None),
             "undetermined": getattr(m, "undetermined_capabilities", None)}
    if hasattr(m, "get_detector_inserted"):
        entry["haadf_inserted"] = m.get_detector_inserted()
    return entry


def s02_screen_index(s: Session) -> dict:
    """Which raw GetScreen value means down? The client assumes 0 = down, 2 = up."""
    s.ready("Lower the large screen fully (intercepting the beam).")
    down = _raw_screen(s.microscope)
    s.ready("Raise the large screen fully.")
    up = _raw_screen(s.microscope)
    mapping = getattr(type(s.microscope), "SCREEN_POSITIONS", None)
    return {"raw_when_down": down, "raw_when_up": up,
            "client_assumes": {str(k): getattr(v, "value", repr(v)) for k, v in (mapping or {}).items()},
            "client_mapping_correct": (mapping is not None and down == 0 and up == 2)}


def s03_camera_settings(s: Session) -> dict:
    m = s.microscope
    from ..microscopes.capabilities import has_capability

    if has_capability(m, "beam_camera") is False:
        return {"status": "not configured",
                "next": "restart the server with --beam-camera \"Screen Camera\" "
                        "--beam-camera-package detector, then rerun this step"}
    return m.get_beam_camera_settings()


def s04_camera_frame(s: Session) -> dict:
    m = s.microscope
    s.ready("STEM ALIGN, lowest beam intensity, the probe on the LOWERED screen.")
    exposure = float(s.text("Exposure in seconds?", "0.01"))
    reply = m.acquire_beam_image(exposure)
    image = np.asarray(reply["image"])
    from ..processing.probe_metrics import locate_spot

    spot = locate_spot(image)
    full = np.iinfo(image.dtype).max if image.dtype.kind in "ui" else None
    return {
        "frame": s.save_frame("screen_camera_frame", image),
        "shape": list(image.shape), "dtype": str(image.dtype),
        "min": float(image.min()), "max": float(image.max()),
        "saturated_fraction": float(np.mean(image >= full)) if full else None,
        "exposure_readback_s": reply.get("exposure_s"),
        "screen_before": reply.get("screen_position_before"),
        "screen_after": reply.get("screen_position"),
        "probe_found": {"x": spot.x, "y": spot.y, "sigma": spot.sigma_major,
                        "confidence": spot.confidence},
        "operator_frame_shows_screen": s.yes("Does the saved frame show the screen and the probe?"),
        "operator_screen_moved": s.yes("Did the screen move when the camera started?"),
    }


def _mode_readouts(m: Any) -> dict:
    """What the archive would record for the mode-dependent fields, and why.

    Answers two open questions per mode: whether ALIGN's magnification and
    camera length are kept out of the record, and what GetProbeMode reads in
    STEM (quoted in the probe_mode reason, since it is not archived there).
    """
    if not hasattr(m, "get_instrument_state"):
        return {"status": "no instrument state"}
    state = m.get_instrument_state()
    why = state.get("_unavailable") or {}
    fields = ("imaging_mode", "function_mode", "probe_mode", "magnification", "camera_length")
    return {f: {"value": state.get(f), "unavailable": why.get(f)} for f in fields}


def s05_mode_switch(s: Session) -> dict:
    m = s.microscope
    trips = []
    for name in ("Alignment", "MAG", "Alignment"):
        t0 = time.monotonic()
        reply = m.select_function_mode(name, settle_s=0.0)
        seconds = round(time.monotonic() - t0, 3)
        trips.append({"to": name, "reply": reply, "seconds": seconds,
                      "readouts": _mode_readouts(m)})
    settle = s.text("By eye, how many seconds until the probe/image stopped changing after a switch?", "")
    return {"switches": trips, "operator_settle_s": settle}


def s06_flc_writes(s: Session) -> dict:
    m = s.microscope
    out = {}
    with _session(m) as optics:
        optics.select_function_mode("Alignment", why="nbd-session FLC writes")
        for lens in ("CL1", "CL2", "CL3"):
            if not s.yes(f"Write {lens} +0x10 through FLC (then Reset)?"):
                continue
            before = _hex_lens(optics.state(), lens)
            optics.nudge_lens(lens, 0x10, why="nbd-session")
            written = _hex_lens(optics.state(), lens)
            panel = s.yes(f"Does the FLC dialogue show {lens} = {written['value']}?")
            optics.release_lens(lens, why="nbd-session")
            released = _hex_lens(optics.state(), lens)
            out[lens] = {"before": before, "written": written, "panel_agrees": panel,
                         "released": released, "back_to_start": released == before}
        if s.yes("Rock OLf +0x10 through FLC and release it?"):
            before = _hex_lens(optics.state(), "OLf")
            with optics.olf_rocked(+0x10, why="nbd-session"):
                rocked = _hex_lens(optics.state(), "OLf")
            released = _hex_lens(optics.state(), "OLf")
            out["OLf"] = {"before": before, "rocked": rocked, "released": released,
                          "release_returns_to_panel_value": released == before}
    out["restore_complete"] = optics.restore_report.complete
    return out


def s07_flc_per_mode(s: Session) -> dict:
    """Is a lens's FLC value shared by ALIGN and MAG, or kept per mode?

    Answered on the F200 on 2026-11-16: **shared** (one register per lens).
    Kept so the question can be re-asked on another instrument; the step
    reports the model it observes rather than passing or failing on one.
    """
    if not s.yes("Test whether FLC values are per mode (CM +0x10 in ALIGN, +0x20 in MAG)?"):
        return {"status": "skipped by operator"}
    with _session(s.microscope) as optics:
        optics.select_function_mode("Alignment")
        start = optics.state()["lenses"]["CM"]["value"]
        optics.nudge_lens("CM", 0x10)
        optics.select_function_mode("MAG")
        mag_after_align_write = _hex_lens(optics.state(), "CM")
        optics.nudge_lens("CM", 0x20)
        optics.select_function_mode("Alignment")
        align_after_mag_write = _hex_lens(optics.state(), "CM")
        optics.release_lens("CM")
        optics.select_function_mode("MAG")
        mag_after_align_release = _hex_lens(optics.state(), "CM")
    shared = (mag_after_align_write == {"value": hex(start + 0x10), "flc": True}
              and align_after_mag_write == {"value": hex(start + 0x30), "flc": True}
              and not mag_after_align_release["flc"])
    per_mode = (not mag_after_align_write["flc"]
                and align_after_mag_write == {"value": hex(start + 0x10), "flc": True}
                and mag_after_align_release["flc"])
    return {"mag_after_align_write": mag_after_align_write,
            "align_after_mag_write": align_after_mag_write,
            "mag_after_align_release": mag_after_align_release,
            "model": "shared" if shared else "per_mode" if per_mode else "neither",
            "restore_complete": optics.restore_report.complete}


def s08_deflectors(s: Session) -> dict:
    out = {}
    with _session(s.microscope) as optics:
        for mode, knob in (("Alignment", "BA2"), ("Alignment", "CL_STIG"), ("MAG", "PLA")):
            if not s.yes(f"Write {knob} X +1 in {mode} (then back)?"):
                continue
            optics.select_function_mode(mode)
            before = optics.state()["deflectors"][knob]
            optics.nudge_deflector(knob, dx=1, why="nbd-session")
            after = optics.state()["deflectors"][knob]
            panel = s.yes(f"Does the panel show {knob} = {after[0]:04X}/{after[1]:04X}?")
            optics.nudge_deflector(knob, dx=-1, why="nbd-session")
            out[knob] = {"before": [hex(v) for v in before], "after": [hex(v) for v in after],
                         "panel_agrees": panel}
    out["restore_complete"] = optics.restore_report.complete
    return out


def s09_probe_size(s: Session) -> dict:
    if not s.yes("Put CL1 and CL2 under FLC (+0x10), then you press probe size?"):
        return {"status": "skipped by operator"}
    with _session(s.microscope) as optics:
        optics.select_function_mode("Alignment")
        optics.nudge_lens("CL1", 0x10)
        optics.nudge_lens("CL2", 0x10)
        before = {n: _hex_lens(optics.state(), n) for n in ("CL1", "CL2")}
        s.ready("Press probe size once (any step), then set it back to where it was.")
        after = {n: _hex_lens(optics.state(), n) for n in ("CL1", "CL2")}
    return {"under_flc_before": before, "after_probe_size": after,
            "probe_size_releases_flc": all(not v["flc"] for v in after.values()),
            "restore_complete": optics.restore_report.complete}


def s10_haadf(s: Session) -> dict:
    m = s.microscope
    if not hasattr(m, "retract_detector"):
        return {"status": "no detector mechanics on this instrument"}
    if not s.yes("Retract and re-insert the HAADF, timing each move? (path below the specimen clear)"):
        return {"status": "skipped by operator"}
    start = bool(m.get_detector_inserted())
    moves = []
    for action in (("retract_detector", "insert_detector") if start
                   else ("insert_detector", "retract_detector")):
        t0 = time.monotonic()
        state = getattr(m, action)()
        moves.append({"call": action, "readback": state, "seconds": round(time.monotonic() - t0, 3)})
    settle = s.text("By eye/sound, how long after each call was the detector settled (s)?", "")
    return {"started_inserted": start, "moves": moves, "operator_settle_s": settle,
            "ended_as_started": bool(m.get_detector_inserted()) == start}


def s11_park_beam(s: Session) -> dict:
    m = s.microscope
    if not s.yes("Take a 128x128 survey, retract the HAADF, and park the beam at 3 points?"):
        return {"status": "skipped by operator"}
    start = bool(m.get_detector_inserted()) if hasattr(m, "get_detector_inserted") else None
    if start is False:
        m.insert_detector()
    survey = m.acquire_haadf(dwell=float(s.text("Survey dwell (s)?", "2e-6")), shape=(128, 128))
    if hasattr(m, "retract_detector"):
        m.retract_detector()
    half = 128 * survey.pixel_size_m / 2
    parks = []
    try:
        for fx, fy in ((0.0, 0.0), (0.5, 0.0), (0.0, -0.5)):
            t0 = time.monotonic()
            reply = m.park_beam((fx * half, fy * half))
            parks.append({"fraction": [fx, fy], "reply": reply,
                          "seconds": round(time.monotonic() - t0, 3)})
        moved = s.yes("Did the parked probe visibly move between the three points?")
    finally:
        if start and hasattr(m, "insert_detector"):
            m.insert_detector()
    return {"survey_pixel_size_m": survey.pixel_size_m, "parks": parks,
            "operator_saw_it_move": moved}


def s12_manual_alignment(s: Session) -> dict:
    if not s.yes("Run the recorded manual alignment now (you judge, nimbus writes and records)?"):
        return {"status": "skipped by operator"}
    from ..workflows.nanobeam_procedure import AlignmentEngine, nanobeam_procedure

    target = int(s.text("Target CM (hex)?", "4000"), 16)
    result = AlignmentEngine(s.microscope, ask=s.ask, camera=None).run(
        nanobeam_procedure(target_cm=target))
    path = result.log.write_jsonl(s.out / "alignment_decisions.jsonl")
    return {"completed": result.completed, "reason": result.reason,
            "stopped_at": result.stopped_at, "decisions": path.name,
            "kept": bool(result.restore_report and result.restore_report.kept)}


def s13_tiny_scan(s: Session) -> dict:
    if not s.yes("Run a 4x4 point-by-point 4D-STEM scan (fires TVCAM_B, moves the HAADF)?"):
        return {"status": "skipped by operator"}
    from ..experiments.pointwise_4dstem import run_pointwise_4dstem

    result = run_pointwise_4dstem(
        s.microscope,
        sample_id=s.text("Sample id?", ""),
        scan_shape=(4, 4),
        step_m=float(s.text("Step (m)?", "10e-9")),
        ed_exposure=float(s.text("Pattern exposure (s)? Start at the shortest.", "0.0172")),
        survey_dwell=float(s.text("Survey dwell (s)?", "2e-6")),
        survey_shape=(256, 256),
        ed_binning=int(s.text("Camera binning?", "2")),
        drift_every=8,
    )
    seconds = result.seconds_per_point[np.isfinite(result.seconds_per_point)]
    return {"done": int(result.done.sum()), "cube_shape": list(result.cube_shape),
            "seconds_per_point": {"median": float(np.median(seconds)), "max": float(seconds.max())},
            "run_directory": str(result.directory), "drift_log": result.drift_log}


STEPS: list[tuple[str, str, Callable[[Session], dict]]] = [
    ("s00_server", "Is the server the build this session expects?", s00_server),
    ("s01_snapshot", "Read everything, write nothing", s01_snapshot),
    ("s02_screen_index", "Which raw screen value means down?", s02_screen_index),
    ("s03_camera_settings", "Screen Camera settings, without starting it", s03_camera_settings),
    ("s04_camera_frame", "One Screen Camera frame, and whether the screen moves", s04_camera_frame),
    ("s05_mode_switch", "STEM ALIGN <-> MAG by name, and settle time", s05_mode_switch),
    ("s06_flc_writes", "FLC writes on CL1/CL2/CL3, and the OLf rock", s06_flc_writes),
    ("s07_flc_per_mode", "Are FLC values per mode?", s07_flc_per_mode),
    ("s08_deflectors", "BA2, CL stig, PLA +1 writes", s08_deflectors),
    ("s09_probe_size", "Does pressing probe size release CL1/CL2 from FLC?", s09_probe_size),
    ("s10_haadf", "HAADF retract/insert timing", s10_haadf),
    ("s11_park_beam", "park_beam with the HAADF retracted", s11_park_beam),
    ("s12_manual_alignment", "The recorded manual alignment", s12_manual_alignment),
    ("s13_tiny_scan", "A 4x4 point-by-point 4D-STEM scan", s13_tiny_scan),
]


def run_session(microscope: Any, *, ask: Callable[[str], str], out: str | Path,
                steps: list[tuple[str, str, Callable[[Session], dict]]] | None = None) -> Session:
    """Walk the steps; record each answer; never ask a finished step again."""
    session = Session(microscope, ask, Path(out))
    for step_id, title, run in steps or STEPS:
        if session.results.get(step_id, {}).get("status") == "done":
            session.say(f"[{step_id}] already answered; skipping")
            continue
        choice = ""
        while choice not in ("run", "skip", "quit"):
            choice = str(ask(f"\n[{step_id}] {title}\n  run / skip / quit? ")).strip().lower()
        if choice == "quit":
            break
        if choice == "skip":
            session.record(step_id, {"status": "skipped"})
            continue
        try:
            entry = run(session)
        except Stop as stop:
            if step_id not in session.results or session.results[step_id].get("status") != "stale":
                session.record(step_id, {"status": "stopped", "why": str(stop)})
            session.say(f"stopped: {stop}")
            break
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            session.record(step_id, {"status": "error", "error": f"{type(exc).__name__}: {exc}"})
            session.say(f"[{step_id}] failed: {type(exc).__name__}: {exc}")
            continue
        session.record(step_id, {"status": "done", **entry})
    return session


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nimbus nbd-session", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=7002)
    parser.add_argument("--out", default=f"nbd_session_{datetime.now():%Y%m%d_%H%M%S}")
    args = parser.parse_args(argv)

    from ..microscopes.jeol import F200Microscope

    microscope = F200Microscope.connect(host=args.host, port=args.port)
    try:
        run_session(microscope, ask=input, out=args.out)
    finally:
        microscope.close()
    print(f"\nanswers in {Path(args.out) / 'session.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
