"""``nimbus plot-4d``: the average pattern of a 4D-STEM archive."""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.microscopes.mock import DetectorMockMicroscope
from nimbus.microscopes.specimen_sim import SpecimenPhantom
from nimbus.tools import plot_4d


@pytest.fixture
def run_dir(tmp_path_factory):
    """Function-scoped ON PURPOSE: conftest's catalogue isolation is per test, and
    a module-scoped fixture runs before it -- this one deposited into the real
    Kadi on 2026-11-22 (blocked by the sandbox)."""
    from nimbus.experiments.lut_4dstem import run_lut_4dstem

    scope = DetectorMockMicroscope()
    scope.specimen = SpecimenPhantom()
    result = run_lut_4dstem(
        scope, sample_id="fkf-au-20261120-01", scan_shape=(4, 4), ed_exposure=0.05,
        survey_dwell=1e-6, survey_shape=(200, 200), ed_image_size=3, ed_binning=2,
        data_root=tmp_path_factory.mktemp("data"), detector_settle_s=0.0)
    return result.directory


def test_the_command_is_registered():
    from nimbus.tools.__main__ import COMMANDS

    assert COMMANDS["plot-4d"][0] == "nimbus.tools.plot_4d"


def test_the_average_is_the_mean_of_the_taken_patterns(run_dir):
    import h5py

    d = plot_4d.average_pattern(run_dir)
    with h5py.File(run_dir / "acquisition.nxs", "r") as h:
        cube = h[f"{plot_4d.CUBE}/image_4d/real"][()]
    assert d["n"] == 16 and d["frame_shape"] == cube.shape[2:]
    assert np.allclose(d["mean"], cube.reshape(16, *cube.shape[2:]).mean(axis=0))
    assert d["survey"] is not None and d["vdf"].shape == (4, 4)


def test_an_unfinished_scan_averages_only_what_was_taken(run_dir, tmp_path):
    import shutil

    import h5py

    copy = tmp_path / "acquisition.nxs"
    shutil.copy(run_dir / "acquisition.nxs", copy)
    with h5py.File(copy, "r+") as h:
        done = h[f"{plot_4d.CUBE}/acquisition/points_done"]
        mask = np.array(done[()], dtype=bool)
        mask[2:, :] = False
        done[...] = mask
    assert plot_4d.average_pattern(copy)["n"] == 8


def test_the_colour_scale_is_capped_and_the_centre_can_be_masked():
    mean = np.ones((64, 64))
    mean[30:34, 30:34] = 1e6                  # the transmitted disc
    shown, vmin, vmax = plot_4d.display_range(mean, vmax_percentile=99.0)
    assert vmax < 1e6
    masked, _, _ = plot_4d.display_range(mean, mask_centre=5)
    assert np.isnan(masked[32, 32]) and not np.isnan(masked[0, 0])


def test_a_file_without_a_cube_is_refused(tmp_path):
    import h5py

    path = tmp_path / "acquisition.nxs"
    with h5py.File(path, "w") as h:
        h.create_group("entry")
    with pytest.raises(ValueError, match="no 4D-STEM cube"):
        plot_4d.average_pattern(path)


def test_the_plot_is_saved_beside_the_archive(run_dir):
    pytest.importorskip("matplotlib.pyplot")
    assert plot_4d.main([str(run_dir), "--no-show", "--mask-centre", "6"]) == 0
    assert (run_dir / "average_pattern.png").exists()
    assert (run_dir / "average_pattern.npy").exists()
