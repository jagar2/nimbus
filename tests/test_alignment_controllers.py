"""Each alignment controller, on the simulated column."""

from __future__ import annotations

import pytest

from nimbus.microscopes.mock import MockMicroscope
from nimbus.workflows import alignment_controllers as C
from nimbus.workflows.decision_records import DecisionLog
from nimbus.workflows.observers import CameraObserver, OperatorObserver
from nimbus.workflows.optics_session import OpticsSession


def _scope(mode="Alignment"):
    scope = MockMicroscope()
    scope.select_function_mode(mode)
    return scope


def _run(scope, controller, camera=None, **kwargs):
    log = DecisionLog()
    with OpticsSession(scope) as optics:
        result = controller(optics, camera or CameraObserver(scope), log, **kwargs)
        optics.keep()
    return result, log


def test_centring_puts_the_probe_on_target_and_records_every_decision():
    scope = _scope()
    scope.set_deflector("BA1", 0x7800 + 0x300, 0x7EE0 - 0x200)
    result, log = _run(scope, C.centre)
    assert result.converged
    assert abs(result.final.values["dx_px"]) < 1 and abs(result.final.values["dy_px"]) < 1
    decisions = [r.decision for r in log.records]
    assert "measured the BA1 response" in decisions and "correct BA1" in decisions
    correction = next(r for r in log.records if r.decision == "correct BA1")
    assert correction.action["knob"] == "BA1"
    assert correction.state_before != correction.state_after


def test_every_centring_write_respects_the_step_cap():
    scope = _scope()
    scope.set_deflector("BA1", 0x7800 + 0x700, 0x7EE0)  # ~110 px, still on screen
    result, log = _run(scope, C.centre, max_iter=12)
    assert result.converged
    for record in log.records:
        if record.action and record.action.get("knob") == "BA1":
            assert all(abs(d) <= 0x480 for d in record.action["delta"])


def test_a_probe_off_the_screen_is_handed_over_not_hunted_for():
    scope = _scope()
    scope.set_deflector("BA1", 0x7800 + 0x1800, 0x7EE0)
    result, _ = _run(scope, C.centre)
    assert not result.converged
    assert "not visible" in result.handover


def test_the_disc_is_centred_with_pla_in_mag():
    scope = _scope("MAG")
    scope.set_deflector("PLA", 0x8010 + 0x60, 0x7FB0 - 0x40)
    camera = CameraObserver(scope, exposure_s={"disc": 0.2})
    result, _ = _run(scope, C.centre, camera, knob="PLA", quantity="disc")
    assert result.converged


def test_the_tilt_controller_removes_the_through_focus_shift():
    scope = _scope()
    scope.set_deflector("BA2", 0x6A90 + 0x200, 0x854C - 0x100)
    result, _ = _run(scope, C.correct_tilt)
    assert result.converged
    x, y = scope.get_optics_state()["deflectors"]["BA2"]
    assert abs(x - 0x6A90) < 0x20 and abs(y - 0x854C) < 0x20
    # OLf is back where it was: the rocks always release it.
    assert scope.get_optics_state()["lenses"]["OLf"] == {"value": 0x8017, "flc": False}


def test_focus_finds_the_cl3_best_focus_without_touching_olf():
    scope = _scope()
    scope.set_lens_flc("CL3", 0xB6C0 + 0x500)
    result, _ = _run(scope, C.focus)
    assert result.converged
    assert abs(scope.get_optics_state()["lenses"]["CL3"]["value"] - 0xB6C0) < 0x20
    assert not any(c[0] == "set_lens_flc" and c[1]["name"] == "OLf" for c in scope.calls)


def test_focus_out_of_range_is_handed_over():
    scope = _scope()
    scope.set_lens_flc("CL3", 0xB6C0 + 0x1800)
    result, _ = _run(scope, C.focus, span=0x300, recentre_window=0)
    assert not result.converged
    assert "beyond" in result.handover or "too few" in result.handover


def test_stigmation_makes_an_elliptical_probe_round():
    scope = _scope()
    with OpticsSession(scope) as optics:
        optics.move_lens("CM", 0x7000)
        want = scope.beam_model.centring_ba1(scope.get_optics_state())
        optics.move_deflector("BA1", round(want[0]), round(want[1]))
        optics.move_lens("CL3", round(scope.beam_model.cl3_focus(0x7000)))
        camera = CameraObserver(scope, exposure_s={"probe": 0.03})
        assert camera.observe("probe").values["ellipticity"] > 0.3
        result = C.correct_stigmation(optics, camera, DecisionLog())
        optics.keep()
    assert result.converged
    assert result.final.values["ellipticity"] <= 0.06


def test_an_off_centre_aperture_is_detected_and_handed_to_the_operator():
    scope = _scope()
    scope.beam_model.aperture_offset = (6.0, -4.0)
    olf = scope.get_optics_state()["lenses"]["OLf"]["value"]
    result, log = _run(scope, C.check_aperture)
    assert not result.converged
    assert "centre the condenser aperture" in result.handover and "OLf" in result.handover
    state = scope.get_optics_state()["lenses"]
    assert state["CL3"]["value"] == 0xB6C0      # CL3 is no longer rocked
    assert state["OLf"]["value"] == olf         # the OLf rock is undone
    assert any(r.decision == "aperture off-centre" for r in log.records)


def test_a_declined_proposal_writes_nothing_and_hands_over():
    scope = _scope()
    scope.set_deflector("BA1", 0x7800 + 0x300, 0x7EE0 - 0x200)
    before = scope.get_optics_state()["deflectors"]["BA1"]
    proposals = []

    def approve(step, action):
        proposals.append(action)
        return False

    result, _ = _run(scope, C.centre, approve=approve)
    assert not result.converged and "declined" in result.handover
    assert proposals[0]["knob"] == "BA1" and len(proposals[0]["delta"]) == 2
    assert "expected_offset_px" in proposals[0]
    assert scope.get_optics_state()["deflectors"]["BA1"] == before


def test_approved_proposals_converge_as_unsupervised():
    scope = _scope()
    scope.set_deflector("BA1", 0x7800 + 0x300, 0x7EE0 - 0x200)
    result, _ = _run(scope, C.centre, approve=lambda step, action: True)
    assert result.converged


def test_a_centred_aperture_passes():
    result, _ = _run(_scope(), C.check_aperture)
    assert result.converged


def test_controllers_refuse_an_operator_observer():
    scope = _scope()
    with OpticsSession(scope) as optics:
        with pytest.raises(TypeError, match="measuring observer"):
            C.centre(optics, OperatorObserver(lambda p: "y"), DecisionLog())
