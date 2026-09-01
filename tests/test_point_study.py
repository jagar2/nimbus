"""point_study: who it refuses, and what an aborted queue leaves behind.

The queue is unattended by design, so the two things it must never do are aim
somewhere other than where it says and take an operator's abort as a
suggestion. Both are checked against the archive, not only the return value.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from nimbus.experiments.point_study import run_point_study
from nimbus.microscopes.mock import MockMicroscope
from nimbus.microscopes.types import EDSSpectrum, HAADFFrame
from nimbus.runs.storage import ARCHIVE_NAME, MANIFEST_NAME

pytest.importorskip("zarr", reason="the working store needs zarr>=3")
pytest.importorskip("h5py")

SAMPLE = "fkf-au-20260820-01"

POINTS = [(4, 20), (20, 4), (8, 12)]


class _ExternalScanMicroscope(MockMicroscope):
    """A mock whose EDS positions through a separate controller."""

    def acquire_eds_with_survey(self, beam_fraction, dwell, dispersion_index=None,
                                spot_size=None, survey_shape=(512, 512),
                                survey_dwell=7e-6, collection_mode="Sweep",
                                sweep_count=1, dwell_time_raw=None):
        rows, cols = survey_shape
        return (
            EDSSpectrum(counts=np.arange(64.0), dispersion_ev=0.0, offset_ev=0.0),
            HAADFFrame(
                image=np.zeros((rows, cols), dtype=np.int16),
                pixel_size_m=None,
                unit="m",
                rot90_k=0,
            ),
        )


def _mic():
    return MockMicroscope(rng=np.random.default_rng(0))


def _survey(microscope):
    return microscope.acquire_haadf(1e-6, (32, 32))


def test_an_external_scan_controller_is_refused_rather_than_aimed_in_metres(
    tmp_path,
):
    """1e-7 metres is a valid fraction meaning "centre", so every point would
    land within a pixel of the field centre and archive as if it had not."""
    with pytest.raises(ValueError) as excinfo:
        run_point_study(
            _ExternalScanMicroscope(rng=np.random.default_rng(0)),
            sample_id=SAMPLE, points_pixel=POINTS, shape=(32, 32),
            data_root=tmp_path,
        )

    message = str(excinfo.value)
    assert "beam_fraction" in message, "must name the representation in use"
    assert "field centre" in message, "must say what would have gone wrong"
    assert list(tmp_path.iterdir()) == [], "refused before the run directory"


def test_an_ordinary_instrument_still_takes_metres(tmp_path):
    microscope = _mic()
    result = run_point_study(
        microscope, sample_id=SAMPLE, points_pixel=POINTS,
        survey=_survey(microscope), eds_dwell=0.001, data_root=tmp_path,
    )

    assert [p.point_index for p in result.points] == [0, 1, 2]
    assert result.aborted is False


def test_a_stop_between_points_keeps_what_was_collected(tmp_path):
    microscope = _mic()
    calls = {"n": 0}

    def should_stop() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    result = run_point_study(
        microscope, sample_id=SAMPLE, points_pixel=POINTS,
        survey=_survey(microscope), eds_dwell=0.001, data_root=tmp_path,
        should_stop=should_stop,
    )

    assert result.aborted is True
    assert [p.pixel_position for p in result.points] == POINTS[:1]

    run = next((tmp_path / SAMPLE).iterdir())
    assert (run / ARCHIVE_NAME).is_file()
    manifest = json.loads((run / MANIFEST_NAME).read_text())
    assert manifest["complete"] is False


def test_a_stop_before_the_first_point_still_archives_the_survey(tmp_path):
    microscope = _mic()
    result = run_point_study(
        microscope, sample_id=SAMPLE, points_pixel=POINTS,
        survey=_survey(microscope), eds_dwell=0.001, data_root=tmp_path,
        should_stop=lambda: True,
    )

    assert result.aborted is True and result.points == []
    run = next((tmp_path / SAMPLE).iterdir())
    assert (run / ARCHIVE_NAME).is_file()
    assert json.loads((run / MANIFEST_NAME).read_text())["complete"] is False


def test_the_survey_dwell_is_recorded_only_when_the_survey_was_taken_here(
    tmp_path,
):
    microscope = _mic()
    supplied = run_point_study(
        microscope, sample_id=SAMPLE, points_pixel=POINTS[:1],
        survey=_survey(microscope), eds_dwell=0.001, data_root=tmp_path,
    )
    acquired = run_point_study(
        microscope, sample_id=SAMPLE, points_pixel=POINTS[:1],
        haadf_dwell=2e-5, shape=(32, 32), eds_dwell=0.001, data_root=tmp_path,
    )

    assert supplied.metadata["parameters"]["haadf_dwell_s"] is None
    assert acquired.metadata["parameters"]["haadf_dwell_s"] == 2e-5
