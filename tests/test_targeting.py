"""The beam↔image verdict, against a synthetic holey-carbon field.

The property under test is not "does it pass on good data" — it is **does a
wrong mapping get named**. A test that only confirms the happy path would have
let a transposed convention through, which is exactly the failure this tool
exists to catch.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.onscope.targeting import (
    MIN_CONTRAST,
    Probe,
    TargetingRefusal,
    candidate_transforms,
    diagnose,
    fast_path_verdict,
    pick_targets,
    total_counts,
    window_means,
)


def holey_field(shape=(256, 256), *, holes=((38, 172), (230, 70)), radius=20):
    """Film at 1000 counts with circular holes at 0. Deliberately asymmetric:
    a field symmetric under transpose could not distinguish the candidates.

    The hole positions are off-diagonal on purpose. Placed near a diagonal they
    are correctly *rejected* by ``_distinct_mask`` — which is the tool behaving
    properly and a useless fixture, since a diagonal target maps to itself under
    transpose.
    """
    rows, cols = shape
    field = np.full(shape, 1000.0)
    rr, cc = np.ogrid[:rows, :cols]
    for r0, c0 in holes:
        field[(rr - r0) ** 2 + (cc - c0) ** 2 <= radius**2] = 0.0
    return field


class _Spectrum:
    def __init__(self, counts):
        self.counts = np.asarray(counts, dtype=np.float64)
        self.dispersion_ev = 0.0     # as PyJEM reports it: absent
        self.offset_ev = 0.0


# --- the window mean ------------------------------------------------------


def test_the_window_mean_smooths_isolated_noise():
    """A single dark pixel in the film must not become a target.

    Parking on one would produce a spectrum arguing the mapping is broken when
    it is not, which is the most expensive possible false positive: it would
    send somebody to edit a coordinate transform that was correct.
    """
    field = np.full((64, 64), 1000.0)
    field[32, 32] = 0.0

    means = window_means(field, 9)
    assert means[32, 32] > 900, "one dead pixel dominated a 9x9 mean"


def test_edges_are_excluded_rather_than_padded():
    """A padded edge mean is a fabricated value, and the beam may not reach there."""
    means = window_means(np.full((64, 64), 5.0), 9)
    assert np.isnan(means[0, 0]) and np.isnan(means[-1, -1])
    assert np.isfinite(means[32, 32])


def test_an_even_window_is_refused():
    with pytest.raises(ValueError, match="odd"):
        window_means(np.zeros((32, 32)), 8)


# --- picking --------------------------------------------------------------


def test_the_targets_land_in_a_hole_and_on_the_film():
    field = holey_field()
    vacuum, film = pick_targets(field)

    assert vacuum.kind == "vacuum" and film.kind == "film"
    assert field[vacuum.pixel] == 0.0, "vacuum target is not in a hole"
    assert field[film.pixel] == 1000.0, "film target is not on the film"


def test_a_field_with_no_holes_is_refused_before_any_spectrum():
    """The refusal that matters most.

    On a uniform film every probe returns signal, so the test cannot tell a
    correct mapping from a broken one — and would report whichever the noise
    favoured. Ten spectra at 50 seconds each is also a real cost to waste.
    """
    with pytest.raises(TargetingRefusal, match="contrast"):
        pick_targets(np.full((128, 128), 1000.0))


def test_a_faintly_contrasted_field_is_refused():
    """Thinner film is not vacuum, however dark it looks."""
    field = np.full((128, 128), 1000.0)
    field[40:60, 40:60] = 900.0        # ~5% Michelson, well under the floor

    with pytest.raises(TargetingRefusal, match="contrast"):
        pick_targets(field)


def test_targets_avoid_the_axes_and_diagonals():
    """Otherwise some candidate transforms coincide and no verdict is possible.

    A target on a diagonal maps to itself under transpose; one on an axis maps
    to itself under a sign flip. Discovering that after ten spectra is the
    avoidable version of this failure.
    """
    field = holey_field()
    vacuum, _film = pick_targets(field, min_offset_frac=0.15)

    rows, cols = field.shape
    x = vacuum.pixel[0] - (rows - 1) / 2.0
    y = vacuum.pixel[1] - (cols - 1) / 2.0
    minimum = 0.15 * min(rows, cols)

    assert abs(x) >= minimum and abs(y) >= minimum, "target sits on an axis"
    assert abs(abs(x) - abs(y)) >= minimum, "target sits on a diagonal"


def test_a_survey_smaller_than_the_window_is_refused():
    with pytest.raises(TargetingRefusal, match="too small"):
        window_means(np.zeros((5, 5)), 9)


# --- candidates -----------------------------------------------------------


def test_identity_comes_first_so_a_correct_instrument_is_confirmed_first():
    assert list(candidate_transforms((1.0, 2.0)))[0] == "identity"


def test_the_five_candidates_are_distinct_off_axis():
    positions = list(candidate_transforms((3e-7, 1e-7)).values())
    assert len(set(positions)) == 5


def test_candidates_collapse_on_a_diagonal():
    """Documents *why* pick_targets refuses diagonal targets."""
    positions = list(candidate_transforms((2e-7, 2e-7)).values())
    assert len(set(positions)) < 5


# --- the metric -----------------------------------------------------------


def test_total_counts_ignores_the_absent_energy_axis():
    """dispersion and offset are 0.0 from PyJEM; nothing may depend on them."""
    assert total_counts(_Spectrum([1, 2, 3, 4])) == 10.0


def test_a_missing_spectrum_names_the_no_touch_rule():
    """The tool must never insert the EDS detector, so it must say so instead."""
    with pytest.raises(TargetingRefusal, match="no-touch"):
        total_counts(None)


# --- the verdict ----------------------------------------------------------


def test_a_quiet_hole_against_a_loud_film_passes():
    verdict = fast_path_verdict(
        vacuum=120.0, film=48000.0, vacuum_level=100.0, film_level=50000.0
    )
    assert verdict.ok and verdict.transform == "identity"


def test_signal_in_the_hole_fails():
    verdict = fast_path_verdict(
        vacuum=47000.0, film=48000.0, vacuum_level=100.0, film_level=50000.0
    )
    assert not verdict.ok and verdict.transform is None


def test_a_detector_offset_does_not_read_as_a_mapping_error():
    """Measured on the F200: survey vacuum 7232, film 19080; probes 9196 and
    16178. Each landed nearer its own level, which is a pass.

    The first version required vacuum under a quarter of film — an EDS notion,
    where no X-rays really is no counts. HAADF carries a large detector offset,
    so that criterion could not be satisfied by ANY correctly mapped instrument
    and this real, correct run was reported as a failure.
    """
    verdict = fast_path_verdict(
        vacuum=9195.7, film=16178.4, vacuum_level=7231.9, film_level=19079.9
    )
    assert verdict.ok, verdict.detail


def test_probes_that_barely_differ_are_inconclusive():
    """A beam that is not moving reads the same everywhere, and that is not a
    mapping verdict."""
    verdict = fast_path_verdict(
        vacuum=12000.0, film=12400.0, vacuum_level=7000.0, film_level=19000.0
    )
    assert not verdict.ok
    assert "not be moving" in verdict.detail


def test_a_dead_detector_is_not_reported_as_a_targeting_fault():
    """One level everywhere is not a mapping verdict.

    Reporting "the beam is mis-aimed" here would send somebody to edit a
    coordinate transform because a detector was not responding.
    """
    verdict = fast_path_verdict(
        vacuum=0.0, film=0.0, vacuum_level=0.0, film_level=0.0
    )
    assert not verdict.ok
    assert "nothing to tell them apart" in verdict.detail


def test_diagnosis_names_the_transform_and_where_to_fix_it():
    """The assertion the whole tool exists for.

    A transposed convention must be *named*. "Something is wrong" would leave
    the operator to guess among five candidates at the instrument.
    """
    probes = [
        Probe("identity", (1e-7, 2e-7), 45000.0),
        Probe("transpose", (2e-7, 1e-7), 90.0),
        Probe("negate_x", (-1e-7, 2e-7), 47000.0),
        Probe("negate_y", (1e-7, -2e-7), 46000.0),
        Probe("negate_both", (-1e-7, -2e-7), 44000.0),
    ]
    verdict = diagnose(probes, film=48000.0)

    assert not verdict.ok
    assert verdict.transform == "transpose"
    assert "_beam_m_to_scan_px" in verdict.detail, "must say where the fix goes"


def test_diagnosis_confirms_identity_when_identity_is_the_quiet_one():
    probes = [
        Probe("identity", (1e-7, 2e-7), 100.0),
        Probe("transpose", (2e-7, 1e-7), 45000.0),
    ]
    verdict = diagnose(probes, film=48000.0)
    assert verdict.ok and verdict.transform == "identity"


def test_no_quiet_candidate_says_so_rather_than_naming_the_least_bad():
    """Naming the nearest of five film-level probes would be a fabricated
    answer. All five sit at the film level, so none is a hole."""
    probes = [Probe(f"c{i}", (0.0, 0.0), 47000.0 + i) for i in range(5)]
    verdict = diagnose(probes, film=48000.0, vacuum_level=1000.0,
                       film_level=48000.0)

    assert verdict.transform is None
    assert "no candidate" in verdict.detail


def test_two_quiet_candidates_are_reported_as_ambiguous():
    """On a lacey specimen a mirrored position often lands on another hole, so
    this is the common case rather than an exotic one."""
    probes = [
        Probe("identity", (1e-7, 1e-7), 90.0),
        Probe("transpose", (1e-7, 1e-7), 95.0),
    ]
    verdict = diagnose(probes, film=48000.0, vacuum_level=100.0,
                       film_level=48000.0)

    assert verdict.transform is None
    assert "2 candidates read as vacuum" in verdict.detail
    assert "lacey" in verdict.detail, "must say why this happens"


# --- end to end on synthetic data ----------------------------------------


def _probe_synthetic(field, beam_m, pixel_size_m, *, transform=lambda r, c: (r, c)):
    """Stand-in for the instrument: convert metres back to a pixel and read the
    field there. ``transform`` injects a broken server convention."""
    rows, cols = field.shape
    row = int(round(beam_m[0] / pixel_size_m + rows / 2.0))
    col = int(round(beam_m[1] / pixel_size_m + cols / 2.0))
    row, col = transform(row, col)
    row = min(max(row, 0), rows - 1)
    col = min(max(col, 0), cols - 1)
    return float(field[row, col]) * 50.0     # counts per unit of film signal


def test_a_correct_mapping_passes_the_fast_path():
    field = holey_field()
    pixel_size = 1e-9
    vacuum, film = pick_targets(field)

    def beam(target):
        r, c = target.pixel
        return ((r - field.shape[0] / 2.0) * pixel_size,
                (c - field.shape[1] / 2.0) * pixel_size)

    verdict = fast_path_verdict(
        _probe_synthetic(field, beam(vacuum), pixel_size),
        _probe_synthetic(field, beam(film), pixel_size),
    )
    assert verdict.ok


def test_a_transposed_server_is_caught_and_named():
    """The mutation this is built to detect, end to end.

    Mutating the *synthetic instrument* rather than the tool is the point: this
    is the same defect a real ``_beam_m_to_scan_px`` transposition would produce.
    """
    field = holey_field()
    pixel_size = 1e-9
    vacuum, film = pick_targets(field)
    broken = lambda r, c: (c, r)   # noqa: E731 - the injected server defect

    def beam(target):
        r, c = target.pixel
        return ((r - field.shape[0] / 2.0) * pixel_size,
                (c - field.shape[1] / 2.0) * pixel_size)

    film_counts = _probe_synthetic(field, beam(film), pixel_size, transform=broken)
    vacuum_counts = _probe_synthetic(field, beam(vacuum), pixel_size, transform=broken)

    assert not fast_path_verdict(vacuum_counts, film_counts).ok

    probes = [
        Probe(label, position,
              _probe_synthetic(field, position, pixel_size, transform=broken))
        for label, position in candidate_transforms(beam(vacuum)).items()
    ]
    verdict = diagnose(probes, film=1000.0 * 50.0)

    assert verdict.transform == "transpose", (
        "a transposed server must be named, not merely failed: "
        + verdict.detail
    )


def test_the_contrast_floor_is_a_named_constant():
    """So the refusal message and the threshold cannot drift apart."""
    assert 0.0 < MIN_CONTRAST < 1.0
