"""OpticsSession: step caps, per-mode baselines, and putting the column back.

Run against ``MockMicroscope``, whose optics reproduce the F200 on 2026-11-09:
BA1/BA2 shared between MAG and ALIGN; CL stigmator, PLA and FLC lens values
per mode; release from FLC returns a lens to its preset.
"""

from __future__ import annotations

import warnings

import pytest

from nimbus.microscopes.capabilities import OpticsControl
from nimbus.microscopes.mock import MockMicroscope
from nimbus.workflows.optics_session import (
    OLF_ROCK_WINDOW,
    STEP_CAPS,
    OpticsSession,
    OpticsStepError,
)


def _scope(mode="MAG"):
    scope = MockMicroscope()
    scope.select_function_mode(mode)
    return scope


def test_the_mock_satisfies_the_protocol():
    assert isinstance(MockMicroscope(), OpticsControl)


def test_a_write_within_the_cap_lands_and_is_recorded():
    scope = _scope()
    with OpticsSession(scope) as optics:
        optics.nudge_deflector("BA1", dx=0x10, why="centre the probe")
        assert scope.get_optics_state()["deflectors"]["BA1"] == [0x7810, 0x7EE0]
    assert optics.events[0]["why"] == "centre the probe"
    assert optics.events[0]["before"] == [0x7800, 0x7EE0]


def test_a_write_over_the_cap_is_refused_before_it_reaches_the_microscope():
    scope = _scope()
    with OpticsSession(scope) as optics:
        with pytest.raises(OpticsStepError, match="over the cap"):
            optics.set_lens("CM", STEP_CAPS["CM"] + 0x10)
    assert not any(call[0] == "set_lens_flc" for call in scope.calls)


def test_a_large_move_is_several_capped_writes():
    scope = _scope()
    with OpticsSession(scope) as optics:
        for _ in range(4):
            optics.nudge_lens("CM", STEP_CAPS["CM"], why="CM ramp")
        assert scope.get_optics_state()["lenses"]["CM"]["value"] == 4 * STEP_CAPS["CM"]


def test_lenses_are_released_and_deflectors_written_back_on_exit():
    scope = _scope()
    start = scope.get_optics_state()
    with OpticsSession(scope) as optics:
        optics.nudge_lens("CL3", -0x100)
        optics.nudge_lens("CM", 0x100)
        optics.nudge_deflector("BA2", dy=0x40)
        optics.nudge_deflector("PLA", dx=0x20)
    end = scope.get_optics_state()
    assert optics.restore_report.complete, optics.restore_report
    assert end["lenses"]["CL3"] == start["lenses"]["CL3"] == {"value": 0xAC00, "flc": False}
    assert end["lenses"]["CM"]["flc"] is False
    assert end["deflectors"] == start["deflectors"]


def test_restore_runs_when_the_workflow_raises_and_the_error_still_propagates():
    scope = _scope()
    with pytest.raises(ZeroDivisionError):
        with OpticsSession(scope) as optics:
            optics.nudge_lens("CM", 0x100)
            1 / 0
    assert scope.get_optics_state()["lenses"]["CM"] == {"value": 0, "flc": False}
    assert optics.restore_report.complete


def test_every_mode_the_run_touched_is_restored_from_its_own_baseline():
    """The ALIGN -> MAG copy of the SOP: per-mode values in both modes."""
    scope = _scope("Alignment")
    align_start = scope.get_optics_state()
    with OpticsSession(scope) as optics:
        optics.nudge_lens("CM", 0x100, why="CM ramp in ALIGN")
        optics.nudge_deflector("CL_STIG", dx=0x20)
        optics.nudge_deflector("BA1", dy=-0x40)  # shared
        optics.select_function_mode("MAG", why="copy to MAG")
        mag_start = optics._baselines[("STEM", 2)]
        optics.nudge_lens("CM", 0x100, why="copy CM into MAG")
        optics.nudge_deflector("PLA", dx=0x30, why="centre the pattern")
    # Ends in the mode it started in.
    assert scope.get_function_mode()["index"] == 0
    assert scope.get_optics_state()["lenses"] == align_start["lenses"]
    assert scope.get_optics_state()["deflectors"] == align_start["deflectors"]
    scope.select_function_mode("MAG")
    mag_now = scope.get_optics_state()
    assert mag_now["lenses"]["CM"] == {"value": 0, "flc": False}
    assert mag_now["deflectors"]["PLA"] == mag_start["deflectors"]["PLA"]
    assert optics.restore_report.complete, optics.restore_report


def test_shared_deflectors_come_from_the_first_snapshot_not_a_later_mode():
    """MAG's baseline was taken after BA1 had already moved in ALIGN."""
    scope = _scope("Alignment")
    with OpticsSession(scope) as optics:
        optics.nudge_deflector("BA1", dx=0x100)
        optics.select_function_mode("MAG")
        assert optics._baselines[("STEM", 2)]["deflectors"]["BA1"] == [0x7900, 0x7EE0]
    assert scope.get_optics_state()["deflectors"]["BA1"] == [0x7800, 0x7EE0]


def test_a_write_that_does_not_land_raises_and_restore_reports_what_it_could_not_fix():
    scope = _scope()
    with pytest.warns(RuntimeWarning, match="NOT fully restored"):
        with OpticsSession(scope) as optics:
            optics.nudge_deflector("BA1", dx=0x10)
            scope.optics_drop_writes.add("BA1")
            with pytest.raises(RuntimeError, match="did not take"):
                optics.nudge_deflector("BA1", dx=0x10)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                report = optics.restore()
    assert not report.complete
    assert "deflector:BA1" in report.mismatches
    assert any("BA1" in e for e in report.errors)
    assert caught == []  # restore() itself reports, __exit__ is what warns


def test_exit_warns_loudly_when_the_column_is_not_back():
    scope = _scope()
    with pytest.warns(RuntimeWarning, match="NOT fully restored"):
        with OpticsSession(scope) as optics:
            optics.nudge_lens("CM", 0x100)
            scope.optics_drop_writes.add("CM")


def test_a_session_will_not_start_if_it_cannot_read_what_it_might_change():
    scope = _scope()
    scope.optics_fail_reads.add("CL3")
    with pytest.raises(RuntimeError, match="cannot be restored"):
        with OpticsSession(scope):
            pass


def test_headroom_warning_near_the_end_of_the_deflector_range():
    scope = _scope()
    scope._shared_deflectors["BA1"] = [0x4100, 0x7EE0]
    with OpticsSession(scope) as optics:
        with pytest.warns(RuntimeWarning, match="end of its range"):
            optics.nudge_deflector("BA1", dx=-0x200)


def test_a_knob_without_a_cap_is_refused():
    scope = _scope()
    caps = dict(STEP_CAPS)
    del caps["PLA"]
    with OpticsSession(scope, step_caps=caps) as optics:
        with pytest.raises(OpticsStepError, match="no step cap"):
            optics.nudge_deflector("PLA", dx=1)


def test_writes_outside_a_session_are_refused():
    optics = OpticsSession(_scope())
    with pytest.raises(RuntimeError, match="context manager"):
        optics.nudge_lens("CM", 0x10)


# --- OLf: rocked for the tilt check, never used to focus -------------------


def test_olf_rocks_within_the_window_and_is_put_back():
    scope = _scope("Alignment")
    with OpticsSession(scope) as optics:
        with optics.olf_rocked(+0x200, why="tilt check"):
            assert scope.get_optics_state()["lenses"]["OLf"] == {"value": 0x8217, "flc": True}
        assert scope.get_optics_state()["lenses"]["OLf"] == {"value": 0x8017, "flc": False}
    assert optics.restore_report.complete


def test_olf_beyond_the_window_is_refused_before_it_is_written():
    scope = _scope("Alignment")
    with OpticsSession(scope) as optics:
        with pytest.raises(OpticsStepError, match="Focus with CL3"):
            with optics.olf_rocked(OLF_ROCK_WINDOW + 0x10):
                pass
    assert not any(c[0] == "set_lens_flc" and c[1]["name"] == "OLf" for c in scope.calls)


def test_olf_cannot_walk_off_in_small_steps():
    """The window is around the session's starting value, not the last write."""
    scope = _scope("Alignment")
    with OpticsSession(scope) as optics:
        optics.nudge_lens("OLf", 0x200)
        with pytest.raises(OpticsStepError, match="only be rocked"):
            optics.nudge_lens("OLf", 0x200)


def test_olf_is_put_back_even_when_the_observation_fails():
    scope = _scope("Alignment")
    with OpticsSession(scope) as optics:
        with pytest.raises(ZeroDivisionError):
            with optics.olf_rocked(-0x100):
                1 / 0
        assert scope.get_optics_state()["lenses"]["OLf"]["flc"] is False


def test_the_tilt_check_sees_a_tilt_error_through_the_session():
    """SOP 6.2 end to end on the simulator: rock OLf, watch the probe move."""
    from nimbus.workflows.observers import CameraObserver

    def rock_shift(scope):
        camera = CameraObserver(scope)
        with OpticsSession(scope) as optics:
            with optics.olf_rocked(+0x300):
                a = camera.observe("probe")
            with optics.olf_rocked(-0x300):
                b = camera.observe("probe")
        assert a.usable and b.usable
        return ((a.values["dx_px"] - b.values["dx_px"]) ** 2
                + (a.values["dy_px"] - b.values["dy_px"]) ** 2) ** 0.5

    aligned = _scope("Alignment")
    tilted = _scope("Alignment")
    tilted.set_deflector("BA2", 0x6A90 + 0x200, 0x854C)
    # A defocused probe is ~18 px across at this rock, so its centroid
    # wanders ~0.6 px on noise alone; the controller's tolerance must allow
    # for that. The tilted beam moves ten times further.
    assert rock_shift(aligned) < 1.5
    assert rock_shift(tilted) > 5


# --- keep(): a finished alignment is left on the column ----------------------


def test_keep_leaves_the_changes_when_the_session_ends_normally():
    scope = _scope()
    with OpticsSession(scope) as optics:
        optics.nudge_lens("CM", 0x100)
        optics.keep()
    assert optics.restore_report.kept
    assert scope.get_optics_state()["lenses"]["CM"] == {"value": 0x100, "flc": True}


def test_keep_does_not_survive_an_exception():
    scope = _scope()
    with pytest.raises(ZeroDivisionError):
        with OpticsSession(scope) as optics:
            optics.nudge_lens("CM", 0x100)
            optics.keep()
            1 / 0
    assert not optics.restore_report.kept
    assert scope.get_optics_state()["lenses"]["CM"] == {"value": 0, "flc": False}


def test_moves_to_a_target_are_split_into_capped_writes():
    scope = _scope()
    with OpticsSession(scope) as optics:
        optics.move_lens("CM", 0x1000)
        writes = [c for c in scope.calls if c[0] == "set_lens_flc" and c[1]["name"] == "CM"]
        assert len(writes) == -(-0x1000 // STEP_CAPS["CM"])
        assert scope.get_optics_state()["lenses"]["CM"]["value"] == 0x1000
