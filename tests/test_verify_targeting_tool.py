"""The beam↔image check, without an instrument.

``tests/test_targeting.py`` covers the arithmetic. These cover the sequence and
the verdict, driven by a synthetic holey-carbon field through a *simulated scan
controller* — so a wrong mapping is injected the way a real one would be wrong,
rather than asserted about.

The property under test is not "does it pass on good data". It is **does a
wrong mapping get detected and named**. A check that only confirms the happy
path would have let a transposed convention through, which is the defect this
tool exists to find.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.microscopes.geometry import pixel_to_normalised
from nimbus.onscope.targeting import (
    Probe,
    TargetingRefusal,
    candidate_transforms,
    diagnose,
    fast_path_verdict,
    pick_targets,
)
from nimbus.servers.lutscan import normalised_axis
from nimbus.tools.verify_targeting import _run


class _Args:
    sample_id = "fkf-au-20260821-01"
    survey_controller = "mdp"
    dwell = 3e-5
    shape = 256
    samples = 16
    window = 9
    min_offset = 0.15
    data_root = None


def holey_field(shape=(256, 256), holes=((38, 172), (230, 70)), radius=20):
    """Film at 1000, holes at 0. Off-diagonal on purpose: a target on a
    diagonal maps to itself under transpose and settles nothing."""
    rows, cols = shape
    field = np.full(shape, 1000.0)
    rr, cc = np.ogrid[:rows, :cols]
    for r0, c0 in holes:
        field[(rr - r0) ** 2 + (cc - c0) ** 2 <= radius**2] = 0.0
    return field


class _Frame:
    def __init__(self, image):
        self.image = image
        self.pixel_size_m = 1e-9
        self.rot90_k = 0


class _Survey:
    def __init__(self, image):
        self.haadf = _Frame(image)


class _Scope:
    """A microscope whose scan controller can be given a broken convention.

    ``transform`` is applied to the (row, col) the beam lands on, exactly as a
    wrong server-side mapping would — so the tool has to detect it from the
    readings, with no knowledge that anything is wrong.
    """

    def __init__(self, field, transform=None):
        self.field = field
        self.transform = transform or (lambda r, c: (r, c))
        self.calls: list[list[tuple[float, float]]] = []

    def acquire_signal_at(self, positions, dwell=3e-5, samples_per_point=8):
        self.calls.append(list(positions))
        rows, cols = self.field.shape
        out = []
        for x, y in positions:
            col = int(round((x + 1.0) / 2.0 * cols))
            row = int(round((y + 1.0) / 2.0 * rows))
            row, col = self.transform(row, col)
            row = min(max(row, 0), rows - 1)
            col = min(max(col, 0), cols - 1)
            out.append(float(self.field[row, col]))
        return out


def _deps(field, **overrides):
    base = dict(
        run_single_frame=lambda mic, **kw: _Survey(field),
        pixel_to_normalised=pixel_to_normalised,
        pick_targets=pick_targets,
        candidate_transforms=candidate_transforms,
        fast_path_verdict=fast_path_verdict,
        diagnose=diagnose,
        Probe=Probe,
        TargetingRefusal=TargetingRefusal,
    )
    base.update(overrides)
    return base


# --- the round trip ------------------------------------------------------


def test_a_pixel_maps_to_the_position_the_table_would_visit():
    """The client's conversion and the server's table must agree exactly.

    They are the same function — geometry imports normalised_axis rather than
    reimplementing it — and this asserts the property that import exists for.
    """
    for pixel in [(0, 0), (64, 64), (127, 200), (255, 255)]:
        x, y = pixel_to_normalised(pixel, (256, 256))
        assert x == normalised_axis(pixel[1], 256)
        assert y == normalised_axis(pixel[0], 256)


# --- the verdict ---------------------------------------------------------


def test_a_correct_mapping_passes(capsys):
    field = holey_field()
    assert _run(_Scope(field), _Args(), **_deps(field)) == 0
    assert "PASS" in capsys.readouterr().out


def test_a_transposed_mapping_is_detected_and_named(capsys):
    """The assertion the whole tool exists for.

    "Something is wrong" would leave five candidates to guess between while
    standing at the instrument.
    """
    field = holey_field()
    scope = _Scope(field, transform=lambda r, c: (c, r))

    assert _run(scope, _Args(), **_deps(field)) == 1
    out = capsys.readouterr().out
    assert "transpose" in out
    assert "_beam_m_to_scan_px" in out, "must say where the fix goes"


def test_a_sign_flip_is_named_too(capsys):
    field = holey_field()
    scope = _Scope(field, transform=lambda r, c: (255 - r, c))

    assert _run(scope, _Args(), **_deps(field)) == 1
    assert "negate_y" in capsys.readouterr().out


def test_both_targets_are_probed_in_one_call():
    """Two calls would take the beam through two MDP sessions with the
    specimen drifting between them, and the comparison is between the two
    readings."""
    field = holey_field()
    scope = _Scope(field)
    _run(scope, _Args(), **_deps(field))

    assert len(scope.calls) == 1, "probed across separate sessions"
    assert len(scope.calls[0]) == 2


def test_the_candidates_are_also_probed_together():
    """Sampling them across sessions would let drift decide the verdict."""
    field = holey_field()
    scope = _Scope(field, transform=lambda r, c: (c, r))
    _run(scope, _Args(), **_deps(field))

    assert len(scope.calls) == 2
    assert len(scope.calls[1]) == 4, "four candidates besides identity"


# --- refusals ------------------------------------------------------------


def test_a_field_with_no_holes_refuses_before_probing(capsys):
    """A verdict from a uniform field would be read from noise and acted on."""
    field = np.full((256, 256), 1000.0)
    scope = _Scope(field)

    assert _run(scope, _Args(), **_deps(field)) == 1
    assert not scope.calls, "probed despite refusing the survey"
    assert "REFUSING" in capsys.readouterr().out


def test_a_dead_detector_is_not_diagnosed_as_a_mapping_fault(capsys):
    """Zero everywhere means the detector is not reading, which is a different
    fix. Running four more probes would waste the session and blame the wrong
    component."""
    field = holey_field()
    scope = _Scope(np.zeros((256, 256)))

    assert _run(scope, _Args(), **_deps(field)) == 1
    assert len(scope.calls) == 1, "diagnosed a dead detector"


def test_a_probe_failure_is_reported_not_raised(capsys):
    field = holey_field()

    class _Broken(_Scope):
        def acquire_signal_at(self, positions, dwell=3e-5, samples_per_point=8):
            raise RuntimeError("the MDP scan did not finish")

    assert _run(_Broken(field), _Args(), **_deps(field)) == 1
    assert "probe failed" in capsys.readouterr().out


def test_the_survey_is_archived():
    """It is the evidence for which pixels were chosen."""
    field = holey_field()
    seen = {}

    def survey(mic, **kw):
        seen.update(kw)
        return _Survey(field)

    _run(_Scope(field), _Args(), **_deps(field, run_single_frame=survey))
    assert seen["sample_id"] == _Args.sample_id
    assert "survey" in seen["note"]


def test_the_survey_comes_from_the_controller_that_is_probed():
    """Otherwise the check conflates two questions.

    acquire_signal_at sends the beam through the external controller in *its*
    normalised field. A survey drawn by the TEM raster is a picture of a
    possibly different field, so a mismatch would look like a mapping error
    when it is two rasters disagreeing about where the edges are.
    """
    field = holey_field()
    seen = {}

    def survey(mic, **kw):
        seen.update(kw)
        return _Survey(field)

    _run(_Scope(field), _Args(), **_deps(field, run_single_frame=survey))
    assert seen["controller"] == "mdp"
