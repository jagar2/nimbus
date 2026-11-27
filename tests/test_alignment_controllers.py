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
    assert "trusted frames" in result.handover or "beyond" in result.handover
    assert scope.get_optics_state()["lenses"]["CL3"]["value"] == 0xB6C0 + 0x1800  # put back


def _twelve_bit(scope, flux_per_s=4.0e8):
    """The F200 Screen Camera: 12-bit, and bright enough that the focused probe
    clips (n02, 2026-11-20/26), while the defocused probe does not."""
    scope.beam_model.full_scale = 4095
    scope.beam_model.flux_per_s = flux_per_s
    return CameraObserver(scope, exposure_s={"probe": 0.001})


def test_focus_fits_the_v_curve_and_skips_clipped_frames():
    scope = _scope()
    camera = _twelve_bit(scope)
    at_focus = camera.observe("probe")
    assert at_focus.values["saturated_fraction"] > 0 and not at_focus.values["size_valid"]
    scope.set_lens_flc("CL3", 0xB6C0 + 0x380)
    result, log = _run(scope, C.focus, camera)
    assert result.converged, result.reason
    assert abs(scope.get_optics_state()["lenses"]["CL3"]["value"] - 0xB6C0) <= 0x20
    assert result.details["double_area_distance"] > 0
    scan = next(r for r in log.records if r.decision == "V-curve scan")
    assert scan.reasoning["rejected"]["size not trusted"] > 0   # the clipped core
    fit = scan.reasoning["fit"]
    assert fit["ok"] and fit["left"] >= 2 and fit["right"] >= 2 and fit["r2"] > 0.9
    done = next(r for r in log.records if r.decision == "converged")
    assert done.reasoning["sides"]["asymmetry"] < 0.2


def test_focus_follows_one_arm_to_a_focus_outside_the_first_scan():
    """The first CM step drops the best CL3 by ~0x1600 (B6C0 -> A0C0, 11-16/20/26)."""
    scope = _scope()
    camera = _twelve_bit(scope)
    scope.set_lens_flc("CL3", 0xB6C0 + 0xC00)
    result, log = _run(scope, C.focus, camera)
    assert result.converged, result.reason
    assert abs(scope.get_optics_state()["lenses"]["CL3"]["value"] - 0xB6C0) <= 0x20
    scans = [r for r in log.records if r.decision == "V-curve scan"]
    assert len(scans) >= 2 and not scans[0].reasoning["fit"]["ok"]


def test_focus_refuses_to_travel_beyond_its_limit_and_puts_cl3_back():
    scope = _scope()
    camera = _twelve_bit(scope)
    scope.set_lens_flc("CL3", 0xB6C0 + 0xC00)
    result, _ = _run(scope, C.focus, camera, max_travel=0x400)
    assert not result.converged and "limit" in result.handover
    assert scope.get_optics_state()["lenses"]["CL3"]["value"] == 0xB6C0 + 0xC00


def _astigmatic(scope):
    """CM 7000, centred, at best focus: round there, astigmatic either side."""
    with OpticsSession(scope) as optics:
        optics.move_lens("CM", 0x7000)
        want = scope.beam_model.centring_ba1(scope.get_optics_state())
        optics.move_deflector("BA1", round(want[0]), round(want[1]))
        optics.move_lens("CL3", round(scope.beam_model.cl3_focus(0x7000)))
        optics.keep()


def test_stigmation_is_judged_either_side_of_focus_and_ends_at_focus():
    scope = _scope()
    _astigmatic(scope)
    camera = CameraObserver(scope, exposure_s={"probe": 0.03})
    focus = scope.get_optics_state()["lenses"]["CL3"]["value"]
    assert camera.observe("probe").values["ellipticity"] < 0.06   # nothing to see AT focus
    result, log = _run(scope, C.correct_stigmation, camera)
    assert result.converged, result.reason
    assert scope.get_optics_state()["lenses"]["CL3"]["value"] == focus
    assert _focused_size_excess(scope) < 0.01     # was 4 defocus units of astigmatism
    measured = next(r for r in log.records if r.decision == "measured the CL stig response")
    assert len(measured.reasoning["sides"]) == 2
    assert measured.reasoning["defocus"] == 0x400  # no focus fit given: the default


def _focused_size_excess(scope):
    """How much larger than stigmated the probe is at best focus (fraction)."""
    truth = scope.beam_model.truth(scope.get_optics_state())
    model = scope.beam_model
    sigma0 = model.sigma0_px * (1 + 0x7000 * model.sigma0_growth_per_cm)
    return truth["sigma_major"] / sigma0 - 1


def test_stigmation_judges_where_the_focus_fit_says_the_area_doubles():
    scope = _scope()
    _astigmatic(scope)
    camera = CameraObserver(scope, exposure_s={"probe": 0.03})
    fit = {"double_area_distance": 0x11C0}       # crossover / convergence at CM 7000
    assert C.stig_defocus(fit) == 0x1000         # clamped
    assert C.stig_defocus(None) == C.STIG_DEFOCUS_DEFAULT
    result, log = _run(scope, C.correct_stigmation, camera, focus_fit=fit)
    assert result.converged, result.reason
    assert scope.beam_model.truth(scope.get_optics_state())["astigmatism"] < 0.6
    assert _focused_size_excess(scope) < 0.01


def test_stigmation_works_on_the_clipping_camera():
    scope = _scope()
    _astigmatic(scope)
    camera = _twelve_bit(scope, flux_per_s=4.0e7)
    result, _ = _run(scope, C.correct_stigmation, camera)
    assert result.converged, result.reason
    assert _focused_size_excess(scope) < 0.01


def test_stigmation_hands_over_when_the_off_focus_shape_is_not_trusted():
    scope = _scope()
    _astigmatic(scope)
    focus = scope.get_optics_state()["lenses"]["CL3"]["value"]
    camera = _twelve_bit(scope, flux_per_s=4.0e10)      # clips even off focus
    result, _ = _run(scope, C.correct_stigmation, camera)
    assert not result.converged and "not trusted" in result.handover
    assert scope.get_optics_state()["lenses"]["CL3"]["value"] == focus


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
