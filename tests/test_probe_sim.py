"""The simulated beam behaves the way the F200 did on 2026-11-05 and -09.

Each test is one logged behaviour, checked by *measuring* the simulated camera
frame with ``probe_metrics`` -- the way a controller will -- rather than by
reading the model's internals.
"""

from __future__ import annotations

import math

import pytest

from nimbus.microscopes.mock import MockMicroscope
from nimbus.processing.probe_metrics import locate_spot, measure_disc


def _align():
    scope = MockMicroscope()
    scope.select_function_mode("Alignment")
    return scope


def _probe(scope, exposure=0.01):
    return locate_spot(scope.acquire_beam_image(exposure)["image"])


def _ramp_lens(scope, name, target, step=0x0800):
    """Set a lens through FLC in steps, as the session would."""
    current = scope.get_optics_state()["lenses"][name]["value"]
    while current != target:
        current = current + max(-step, min(step, target - current))
        scope.set_lens_flc(name, current)


def _recentre(scope):
    """What the operator does after every CM step: BA1 back onto the axis."""
    want = scope.beam_model.centring_ba1(scope.get_optics_state())
    scope.set_deflector("BA1", round(want[0]), round(want[1]))


def test_at_the_presets_the_probe_is_centred_and_sharp():
    m = _probe(_align())
    assert m.confidence == pytest.approx(1.0)
    assert (m.x, m.y) == pytest.approx((127.5, 127.5), abs=0.1)
    assert m.sigma_major == pytest.approx(2.0, rel=0.1)


def test_beam_align_1_moves_the_probe_rotated_into_the_camera_frame():
    scope = _align()
    scope.set_deflector("BA1", 0x7800 + 0x100, 0x7EE0)
    m = _probe(scope)
    # 0x100 counts at 1/16 px per count = 16 px, rotated by 12 degrees.
    assert m.x - 127.5 == pytest.approx(16 * math.cos(math.radians(12)), abs=0.2)
    assert m.y - 127.5 == pytest.approx(16 * math.sin(math.radians(12)), abs=0.2)


def test_raising_cm_walks_the_probe_off_centre_and_ba1_brings_it_back():
    """2026-11-05: BA1 Y had to fall ~0x3A0 per 0x1000 of CM."""
    scope = _align()
    _ramp_lens(scope, "CM", 0x2000)
    _ramp_lens(scope, "CL3", round(scope.beam_model.cl3_focus(0x2000)))
    off = _probe(scope)
    assert math.hypot(off.x - 127.5, off.y - 127.5) > 20
    want = scope.beam_model.centring_ba1(scope.get_optics_state())
    scope.set_deflector("BA1", round(want[0]), round(want[1]))
    back = _probe(scope)
    assert (back.x, back.y) == pytest.approx((127.5, 127.5), abs=0.3)


@pytest.mark.parametrize("cm, logged_cl3", [(0x0000, 0xB6C0), (0x3000, 0xA410), (0x8000, 0xA210)])
def test_best_focus_cl3_follows_cm_as_logged(cm, logged_cl3):
    scope = _align()
    _ramp_lens(scope, "CM", cm)
    _recentre(scope)
    sizes = {}
    for cl3 in range(logged_cl3 - 0x400, logged_cl3 + 0x401, 0x100):
        _ramp_lens(scope, "CL3", cl3)
        sizes[cl3] = _probe(scope, exposure=0.02).sigma_major
    assert min(sizes, key=sizes.get) == logged_cl3


def test_high_cm_gives_a_larger_probe_that_barely_grows_through_focus():
    """Lower convergence: the 10 um aperture at CM 8000 'barely grows'."""
    def size_and_growth(cm):
        scope = _align()
        _ramp_lens(scope, "CM", cm)
        _recentre(scope)
        focus = round(scope.beam_model.cl3_focus(cm))
        _ramp_lens(scope, "CL3", focus)
        focused = _probe(scope, 0.02).sigma_major
        _ramp_lens(scope, "CL3", focus + 0x400)
        return focused, _probe(scope, 0.02).sigma_major / focused

    low_size, low_growth = size_and_growth(0x0000)
    high_size, high_growth = size_and_growth(0x8000)
    assert high_size > 2 * low_size
    assert high_growth < low_growth


def test_above_cm_6000_the_probe_is_elliptical_and_the_cl_stigmator_fixes_it():
    scope = _align()
    _ramp_lens(scope, "CM", 0x7000)
    _recentre(scope)
    _ramp_lens(scope, "CL3", round(scope.beam_model.cl3_focus(0x7000)))
    assert _probe(scope, 0.02).ellipticity > 0.2

    model = scope.beam_model
    amount = (0x7000 - model.astig_onset_cm) * model.astig_per_cm
    theta = math.radians(2 * model.astig_angle_deg)
    fix = (
        round(model.ideal_cls[0] + amount * math.cos(theta) / model.astig_per_cls_count),
        round(model.ideal_cls[1] + amount * math.sin(theta) / model.astig_per_cls_count),
    )
    x, y = scope.get_optics_state()["deflectors"]["CL_STIG"]
    while (x, y) != fix:  # in steps, as the session would
        x += max(-0x200, min(0x200, fix[0] - x))
        y += max(-0x200, min(0x200, fix[1] - y))
        scope.set_deflector("CL_STIG", x, y)
    assert _probe(scope, 0.02).ellipticity < 0.06


def _shift_on_rocking(scope, lens, delta):
    base = scope.get_optics_state()["lenses"][lens]["value"]
    if lens == "OLf":
        scope.set_lens_for_test("OLf", base + delta)
    else:
        scope.set_lens_flc(lens, base + delta)
    a = _probe(scope, 0.02)
    if lens == "OLf":
        scope.set_lens_for_test("OLf", base - delta)
    else:
        scope.set_lens_flc(lens, base - delta)
    b = _probe(scope, 0.02)
    return math.hypot(a.x - b.x, a.y - b.y)


def test_a_tilt_error_moves_the_probe_through_olf_focus_but_not_cl3():
    """SOP 6.2 vs 6.6: tilt shows when OLf is rocked."""
    scope = _align()
    scope.set_deflector("BA2", 0x6A90 + 0x200, 0x854C)
    assert _shift_on_rocking(scope, "OLf", 0x100) > 5
    assert _shift_on_rocking(scope, "CL3", 0x100) < 0.5


def test_an_off_centre_aperture_moves_the_probe_through_cl3_focus_but_not_olf():
    """SOP 6.6: 'rock CL3: if the spot moves, centre the aperture'."""
    scope = _align()
    scope.beam_model.aperture_offset = (6.0, -4.0)
    assert _shift_on_rocking(scope, "CL3", 0x100) > 5
    assert _shift_on_rocking(scope, "OLf", 0x100) < 0.5


def test_aligned_and_centred_nothing_moves_through_focus():
    scope = _align()
    assert _shift_on_rocking(scope, "OLf", 0x100) < 0.5
    assert _shift_on_rocking(scope, "CL3", 0x100) < 0.5


def test_in_mag_pla_moves_the_disc_and_cm_shrinks_it():
    scope = MockMicroscope()
    scope.select_function_mode("MAG")
    d0 = measure_disc(scope.acquire_beam_image(0.1)["image"])
    assert (d0.x, d0.y) == pytest.approx((127.5, 127.5), abs=0.2)
    scope.set_deflector("PLA", 0x8010 + 0x40, 0x7FB0)
    moved = measure_disc(scope.acquire_beam_image(0.1)["image"])
    assert moved.x - d0.x == pytest.approx(8.0, abs=0.3)  # 0x40 at 1/8 px per count
    _ramp_lens(scope, "CM", 0x4000)
    smaller = measure_disc(scope.acquire_beam_image(0.5)["image"])
    assert smaller.diameter_px < 0.5 * d0.diameter_px
