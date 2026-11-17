"""The nanobeam alignment as data, run by the engine on the simulated column."""

from __future__ import annotations

from collections import Counter

import pytest

from nimbus.microscopes.mock import MockMicroscope
from nimbus.processing.probe_metrics import locate_spot
from nimbus.workflows.decision_records import DecisionLog
from nimbus.workflows.nanobeam_procedure import (
    AlignmentEngine,
    StepSpec,
    nanobeam_procedure,
)
from nimbus.workflows.observers import CameraObserver


def _misaligned():
    scope = MockMicroscope()
    scope.select_function_mode("Alignment")
    scope.set_deflector("BA1", 0x7800 + 0x200, 0x7EE0 - 0x180)
    scope.set_deflector("BA2", 0x6A90 + 0x180, 0x854C)
    return scope


def _operator(scope, prompts, replies=None):
    """Says 'done'; puts the small aperture in off-centre and centres it when asked."""
    def ask(prompt):
        prompts.append(prompt)
        if replies:
            return replies.pop(0)
        if "smallest condenser aperture" in prompt:
            scope.beam_model.aperture_offset = (6.0, -4.0)
        if "centre the condenser aperture" in prompt:
            scope.beam_model.aperture_offset = (0.0, 0.0)
        return "done"
    return ask


def _camera(scope):
    return CameraObserver(scope, exposure_s={"probe": 0.02, "disc": 0.2})


# --- the procedure as data --------------------------------------------------------


def test_the_procedure_follows_the_sop_and_unrolls_the_cm_ramp():
    steps = nanobeam_procedure(target_cm=0x3000)
    names = [s.name for s in steps]
    assert names[0] == "align_start"
    assert [n for n in names if n.endswith("_raise")] == ["cm_1000_raise", "cm_2000_raise", "cm_3000_raise"]
    assert names.index("copy_to_mag") < names.index("round_trip") < names.index("aperture_check")
    assert not any(n.endswith("_stig") for n in names)
    assert any(n.endswith("_stig") for n in (s.name for s in nanobeam_procedure(target_cm=0x7000)))


def test_operator_steps_need_an_instruction_and_kinds_are_checked():
    with pytest.raises(ValueError):
        StepSpec("x", "6.3", "operator")
    with pytest.raises(ValueError):
        StepSpec("x", "6.3", "teleport")


# --- with the camera ----------------------------------------------------------------


def test_the_full_alignment_completes_and_is_kept():
    scope = _misaligned()
    prompts = []
    result = AlignmentEngine(scope, ask=_operator(scope, prompts), camera=_camera(scope)).run(
        nanobeam_procedure(target_cm=0x4000))
    assert result.completed, result.reason
    assert result.restore_report.kept
    state = scope.get_optics_state()
    assert state["lenses"]["CM"] == {"value": 0x4000, "flc": True}
    probe = locate_spot(scope.acquire_beam_image(0.02)["image"])
    assert abs(probe.x - 127.5) < 1 and abs(probe.y - 127.5) < 1
    # The operator was asked only for what nimbus cannot do.
    assert len(prompts) == 4
    assert any("centre the condenser aperture" in p for p in prompts)
    deciders = Counter(r.decided_by for r in result.log.records)
    assert deciders["controller"] > 0 and deciders["operator"] == 4
    # MAG holds the condenser copied from ALIGN.
    scope.select_function_mode("MAG")
    mag = scope.get_optics_state()["lenses"]
    assert mag["CM"]["value"] == 0x4000 and mag["CL1"]["value"] == 0xE000


def test_an_abort_restores_the_column():
    scope = _misaligned()
    start = scope.get_optics_state()
    replies = ["done", "done", "abort"]
    result = AlignmentEngine(scope, ask=_operator(scope, [], replies), camera=_camera(scope)).run(
        nanobeam_procedure(target_cm=0x2000))
    assert not result.completed
    assert result.reason == "aborted by the operator"
    assert result.restore_report.complete and not result.restore_report.kept
    end = scope.get_optics_state()
    assert end["lenses"] == start["lenses"]
    assert end["deflectors"] == start["deflectors"]


def test_a_step_that_keeps_failing_stops_the_run_and_restores():
    scope = _misaligned()
    scope.beam_model.aperture_offset = (6.0, -4.0)

    def stubborn(prompt):  # never actually centres the aperture
        return "done"

    procedure = [StepSpec("aperture_check", "6.6", "aperture", "Alignment", max_attempts=2)]
    result = AlignmentEngine(scope, ask=stubborn, camera=_camera(scope)).run(procedure)
    assert not result.completed
    assert result.stopped_at == "aperture_check"
    assert "failed 2 times" in result.reason


def test_a_failed_round_trip_goes_back_to_the_copy():
    scope = _misaligned()
    procedure = [
        StepSpec("copy_to_mag", "6.5", "copy_to_mag", "Alignment"),
        StepSpec("round_trip", "6.5", "round_trip", None, on_fail="copy_to_mag"),
    ]
    engine = AlignmentEngine(scope, ask=lambda p: "done", camera=_camera(scope))
    original = engine._round_trip
    calls = []

    def flaky(optics, spec):
        calls.append(1)
        return ("failed", "simulated disagreement") if len(calls) == 1 else original(optics, spec)

    engine._round_trip = flaky
    result = engine.run(procedure)
    assert result.completed
    assert any(r.decision == "go back to copy_to_mag" for r in result.log.records)


def test_the_loop_guard_ends_a_procedure_that_cannot_make_progress():
    scope = _misaligned()
    procedure = [StepSpec("round_trip", "6.5", "round_trip", None,
                          on_fail="round_trip", max_attempts=100)]
    result = AlignmentEngine(scope, ask=lambda p: "done", camera=_camera(scope),
                             loop_factor=5).run(procedure)
    assert not result.completed
    assert "loop guard" in result.reason


# --- without a camera: the real column today ------------------------------------------


def test_without_a_camera_the_operator_does_the_judged_steps_and_nimbus_the_writes():
    scope = _misaligned()
    prompts = []
    result = AlignmentEngine(scope, ask=_operator(scope, prompts), camera=None).run(
        nanobeam_procedure(target_cm=0x2000))
    assert result.completed
    # nimbus made the deterministic writes: the CM ramp and the copy to MAG.
    assert scope.get_optics_state()["lenses"]["CM"]["value"] == 0x2000
    scope.select_function_mode("MAG")
    assert scope.get_optics_state()["lenses"]["CM"]["value"] == 0x2000
    # Every judged step was asked of the operator, and recorded as theirs.
    assert any("Beam Align 1" in p for p in prompts)
    assert any("Beam Align 2" in p for p in prompts)
    assert any("CL3 (not OLf)" in p for p in prompts)
    assert any("PLA" in p for p in prompts)
    operator = [r for r in result.log.records if r.decided_by == "operator"]
    assert len(operator) == len(prompts)
    assert all(r.state_before is not None and r.state_after is not None for r in operator)


def test_the_log_writes_and_reads_back_as_json_lines(tmp_path):
    scope = _misaligned()
    result = AlignmentEngine(scope, ask=_operator(scope, []), camera=_camera(scope)).run(
        nanobeam_procedure(target_cm=0x1000))
    path = result.log.write_jsonl(tmp_path / "decisions.jsonl")
    rows = DecisionLog.read_jsonl(path)
    assert len(rows) == len(result.log.records)
    assert {"step", "decided_by", "decision", "observation", "action"} <= set(rows[0])



def test_abort_on_an_operator_step_stops_at_once_and_is_not_re_asked():
    scope = _misaligned()
    prompts = []
    result = AlignmentEngine(scope, ask=_operator(scope, prompts, ["abort"]),
                             camera=_camera(scope)).run(nanobeam_procedure(target_cm=0x1000))
    assert not result.completed and result.stopped_at == "align_start"
    assert len(prompts) == 1


def test_copy_to_mag_pins_in_align_and_writes_nothing_in_mag():
    """FLC is global (F200, 2026-11-16): CL3/CM moved through FLC are already in
    MAG; CL1/CL2 still on their presets are pinned at their ALIGN value -- a
    zero-size write -- so MAG needs no writes at all. The old step moved them
    in MAG in capped writes from MAG's own preset: ~3 minutes on the column."""
    scope = _misaligned()
    scope.set_lens_flc("CL3", 0xA119)
    scope.set_lens_flc("CM", 0x4000)
    procedure = [
        StepSpec("copy_to_mag", "6.5", "copy_to_mag", "Alignment"),
        StepSpec("round_trip", "6.5", "round_trip", None),
    ]
    align = scope.get_optics_state()["lenses"]
    engine = AlignmentEngine(scope, ask=lambda p: "done", camera=_camera(scope))
    scope.calls.clear()
    result = engine.run(procedure)
    assert result.completed, result.reason
    writes = [kw["name"] for name, kw in scope.calls if name == "set_lens_flc"]
    assert writes == ["CL1", "CL2"]  # the pins, in ALIGN
    scope.select_function_mode("MAG")
    mag = scope.get_optics_state()["lenses"]
    for name in ("CL1", "CL2", "CL3", "CM"):
        assert mag[name] == {"value": align[name]["value"], "flc": True}
    copy = next(r for r in result.log.records if r.step == "copy_to_mag" and r.decided_by == "engine"
                and r.decision != "step done")
    assert copy.decision == "condenser already shared with MAG"
