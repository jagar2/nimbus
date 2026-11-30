"""``nimbus check-points``: stalled and stale patterns of a 4D-STEM run (2026-11-30)."""

from __future__ import annotations

import shutil

import numpy as np

from nimbus.microscopes.mock import DetectorMockMicroscope
from nimbus.microscopes.specimen_sim import SpecimenPhantom
from nimbus.tools import check_points


def _run(tmp_path, stall=None, stale=None):
    from nimbus.experiments.lut_4dstem import run_lut_4dstem

    scope = DetectorMockMicroscope()
    scope.specimen = SpecimenPhantom()
    scope.camera_stall_at = dict(stall or {})
    scope.stale_frame_at = set(stale or ())
    result = run_lut_4dstem(
        scope, sample_id="fkf-au-20261130-01", scan_shape=(4, 4), ed_exposure=0.05,
        survey_dwell=1e-6, survey_shape=(200, 200), ed_image_size=3, ed_binning=2,
        data_root=tmp_path, detector_settle_s=0.0)
    return result.directory


def test_the_command_is_registered():
    from nimbus.tools.__main__ import COMMANDS

    assert COMMANDS["check-points"][0] == "nimbus.tools.check_points"


def test_a_clean_run_has_nothing_to_report(tmp_path):
    rep = check_points.point_report(_run(tmp_path))
    assert rep["stalled"] == [] and rep["identical_patterns"] == []
    assert rep["stall_source"] == "camera_stalled"
    assert "no stalled points" in check_points.format_report(rep)


def test_a_stalled_stale_point_is_called_stale(tmp_path):
    run = _run(tmp_path, stall={6: 30.0}, stale={6})
    rep = check_points.point_report(run)
    (p,) = rep["stalled"]
    assert p["seconds"] == 30.0 and p["verdict"].startswith("stale: identical to")
    assert len(rep["identical_patterns"]) == 1
    text = check_points.format_report(rep)
    assert "30.0 s" in text and "byte-identical patterns" in text


def test_a_stalled_fresh_point_is_called_consistent(tmp_path):
    rep = check_points.point_report(_run(tmp_path, stall={9: 30.0}))
    (p,) = rep["stalled"]
    assert "stale" not in p["verdict"] and "empty" not in p["verdict"]


def test_an_older_archive_falls_back_to_the_server_time(tmp_path):
    """Before 2026-11-30 there is no camera_stalled; seconds_server shows the stall."""
    import h5py

    from nimbus.tools.plot_4d import CUBE

    old = tmp_path / "old.nxs"
    shutil.copy(_run(tmp_path) / "acquisition.nxs", old)
    with h5py.File(old, "r+") as h:
        acq = h[f"{CUBE}/acquisition"]
        for name in ("camera_stalled", "seconds_camera"):
            del acq[name]
        server = np.asarray(acq["seconds_server"][()])
        server[2, 1] = 30.3
        del acq["seconds_server"]
        acq["seconds_server"] = server
    rep = check_points.point_report(old)
    assert rep["stall_source"].startswith("seconds_server >= 5.0")
    assert [p["point"] for p in rep["stalled"]] == [[2, 1]]


def test_main_prints_each_run(tmp_path, capsys):
    run = _run(tmp_path, stall={3: 30.0})
    assert check_points.main([str(run)]) == 0
    assert "scan index" in capsys.readouterr().out
