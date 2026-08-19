"""The tool's sequencing, without an instrument.

``tests/test_targeting.py`` covers the arithmetic. These cover the order things
happen in, which is where the cost lives: a refusal that arrives *after* ten
50-second spectra is not a refusal, and a lock that outlives a failure refuses
the operator's next run naming a process that is already gone.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.onscope.targeting import (
    Probe,
    TargetingRefusal,
    Target,
    Verdict,
    candidate_transforms,
    diagnose,
    fast_path_verdict,
    total_counts,
)
from nimbus.tools.verify_targeting import _run


class _Args:
    sample_id = "fkf-au-20260819-05"
    dwell = 7e-6
    shape = 256
    eds_dwell = 5.0
    dispersion_index = 13
    spot_size = 3
    window = 9
    min_offset = 0.15
    data_root = None


class _Frame:
    def __init__(self, pixel_size_m=1e-9, shape=(256, 256)):
        self.image = np.zeros(shape)
        self.pixel_size_m = pixel_size_m
        self.rot90_k = 0


class _Survey:
    def __init__(self, frame):
        self.haadf = frame


def _deps(**overrides):
    """Real logic, fake instrument. The verdict functions are the genuine ones
    so the tool cannot pass by disagreeing with what was tested elsewhere."""
    base = dict(
        run_single_frame=lambda mic, **kw: _Survey(_Frame()),
        run_point_eds=None,
        pixel_to_beam_position_m=lambda pixel, shape, size, k: (
            (pixel[0] - shape[0] / 2) * size,
            (pixel[1] - shape[1] / 2) * size,
        ),
        pick_targets=lambda image, **kw: (
            Target((38, 172), "vacuum", 0.0),
            Target((120, 40), "film", 1000.0),
        ),
        candidate_transforms=candidate_transforms,
        fast_path_verdict=fast_path_verdict,
        diagnose=diagnose,
        total_counts=total_counts,
        Probe=Probe,
        TargetingRefusal=TargetingRefusal,
    )
    base.update(overrides)
    return base


class _Spectrum:
    def __init__(self, total):
        self.counts = np.full(64, total / 64.0)


class _Result:
    def __init__(self, spectrum):
        self.eds = spectrum


def test_a_good_mapping_passes_on_two_spectra(capsys):
    """The fast path must not pay for the diagnosis path."""
    calls = []

    def point_eds(mic, **kw):
        calls.append(kw["note"])
        # The hole is quiet, the film is not.
        return _Result(_Spectrum(80.0 if "identity" in kw["note"] else 50000.0))

    assert _run(object(), _Args(), **_deps(run_point_eds=point_eds)) == 0
    assert len(calls) == 2, f"took {len(calls)} spectra, expected 2: {calls}"
    assert "PASS" in capsys.readouterr().out


def test_a_transposed_mapping_is_named(capsys):
    """The whole point. "Something is wrong" would leave five candidates to guess."""
    def point_eds(mic, **kw):
        note = kw["note"]
        # Only the transposed position finds the hole.
        quiet = "transpose" in note
        return _Result(_Spectrum(70.0 if quiet else 50000.0))

    assert _run(object(), _Args(), **_deps(run_point_eds=point_eds)) == 1
    out = capsys.readouterr().out
    assert "transpose" in out
    assert "_beam_m_to_scan_px" in out, "must say where to fix it"


def test_no_spectra_are_taken_when_the_survey_is_unusable(capsys):
    """The refusal that saves the session.

    Ten spectra is minutes of instrument time. Discovering afterwards that the
    field had no holes in it wastes all of it and produces no verdict.
    """
    taken = []

    def refuse(image, **kw):
        raise TargetingRefusal("survey contrast is 0.010, below 0.2")

    deps = _deps(
        pick_targets=refuse,
        run_point_eds=lambda mic, **kw: taken.append(kw) or _Result(_Spectrum(1.0)),
    )
    assert _run(object(), _Args(), **deps) == 1
    assert not taken, "acquired a spectrum despite refusing the survey"
    assert "REFUSING" in capsys.readouterr().out


def test_an_uncalibrated_survey_refuses_before_probing(capsys):
    """No pixel size means a pixel cannot become a beam position at all.

    The server makes the same refusal when asked to park; reaching it after a
    survey rather than before a spectrum is the point.
    """
    taken = []
    deps = _deps(
        run_single_frame=lambda mic, **kw: _Survey(_Frame(pixel_size_m=None)),
        run_point_eds=lambda mic, **kw: taken.append(kw) or _Result(_Spectrum(1.0)),
    )
    assert _run(object(), _Args(), **deps) == 1
    assert not taken
    assert "no pixel size" in capsys.readouterr().out


def test_a_missing_spectrum_stops_rather_than_inserting_the_detector(capsys):
    """EDS insertion is on the no-touch list and stays there."""
    deps = _deps(run_point_eds=lambda mic, **kw: _Result(None))

    assert _run(object(), _Args(), **deps) == 1
    assert "no-touch" in capsys.readouterr().out


def test_a_dead_detector_does_not_trigger_the_diagnosis_path(capsys):
    """Zero everywhere is an EDS fault, not a coordinate fault.

    Running eight more spectra to diagnose a retracted detector would waste the
    session and then blame the wrong component.
    """
    calls = []

    def point_eds(mic, **kw):
        calls.append(kw["note"])
        return _Result(_Spectrum(0.0))

    assert _run(object(), _Args(), **_deps(run_point_eds=point_eds)) == 1
    assert len(calls) == 2, f"diagnosed a dead detector with {len(calls)} spectra"
    assert "EDS problem" in capsys.readouterr().out


def test_the_identity_probe_is_not_repeated_during_diagnosis():
    """It was already measured on the fast path. Repeating it costs a spectrum
    and invites the two readings to disagree."""
    notes = []

    def point_eds(mic, **kw):
        notes.append(kw["note"])
        return _Result(_Spectrum(50000.0))

    _run(object(), _Args(), **_deps(run_point_eds=point_eds))
    assert notes.count("targeting check: identity") == 1


def test_every_probe_is_archived_with_its_candidate_in_the_note():
    """So the verdict is reconstructable from the archive, not just the console."""
    notes = []

    def point_eds(mic, **kw):
        notes.append(kw["note"])
        assert kw["data_root"] is None or kw["data_root"] == _Args.data_root
        return _Result(_Spectrum(50000.0))

    _run(object(), _Args(), **_deps(run_point_eds=point_eds))

    for label in candidate_transforms((1.0, 2.0)):
        assert any(label in note for note in notes), f"{label} was not archived"


def test_the_survey_is_archived_too():
    """It is the evidence for which pixels were chosen."""
    seen = {}

    def survey(mic, **kw):
        seen.update(kw)
        return _Survey(_Frame())

    _run(object(), _Args(), **_deps(
        run_single_frame=survey,
        run_point_eds=lambda mic, **kw: _Result(_Spectrum(50000.0)),
    ))
    assert seen["sample_id"] == _Args.sample_id
    assert "survey" in seen["note"]


@pytest.mark.parametrize("counts,expected_code", [(80.0, 0), (50000.0, 1)])
def test_the_exit_code_reports_the_verdict(counts, expected_code):
    """A shell script checking $? must be able to act on it."""
    def point_eds(mic, **kw):
        quiet = "identity" in kw["note"]
        return _Result(_Spectrum(counts if quiet else 50000.0))

    assert _run(object(), _Args(), **_deps(run_point_eds=point_eds)) == expected_code
