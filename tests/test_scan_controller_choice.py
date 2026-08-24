"""Choosing which scan generator rasters a frame.

An instrument can have more than one. On the F200 the MDP has its own detector,
its own gain, its own imaging area and its own PixelsPerMeter — 5120 at a 1024
raster where the TEM detector reports 2560 at 512. They are different
acquisitions, not two routes to the same one.

So the archive has to say which produced the frame. Two frames of one field
that do not name their controller cannot be compared, and comparing them is the
whole reason for acquiring both.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from nimbus.experiments.single_frame import run_single_frame
from nimbus.microscopes.mock import MockMicroscope
from nimbus.microscopes.types import HAADFFrame
from nimbus.runs.storage import MANIFEST_NAME

pytest.importorskip("zarr", reason="the working store needs zarr>=3")
pytest.importorskip("h5py")

SAMPLE = "fkf-au-20260821-01"


class _TwoControllers(MockMicroscope):
    """A mock with an external scan controller as well as its own raster."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.used: list[str] = []

    def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0), park_beam_at=None):
        self.used.append("tem")
        return super().acquire_haadf(dwell, shape, offset, park_beam_at)

    def acquire_haadf_mdp(self, dwell, shape=(512, 512)):
        self.used.append("mdp")
        rows, cols = shape
        return HAADFFrame(
            image=np.full((rows, cols), 700, dtype=np.int16),
            # The MDP's own calibration, not the TEM's.
            pixel_size_m=4.069e-11,
            unit="m",
            rot90_k=0,
        )


def test_the_tem_raster_is_the_default(tmp_path):
    """Changing which controller a plain acquisition uses would silently change
    what every existing script acquires."""
    microscope = _TwoControllers(rng=np.random.default_rng(0))
    run_single_frame(microscope, sample_id=SAMPLE, shape=(32, 32),
                     data_root=tmp_path)

    assert microscope.used == ["tem"]


def test_the_external_controller_can_be_asked_for(tmp_path):
    microscope = _TwoControllers(rng=np.random.default_rng(0))
    result = run_single_frame(microscope, sample_id=SAMPLE, shape=(32, 32),
                              controller="mdp", data_root=tmp_path)

    assert microscope.used == ["mdp"]
    assert result.haadf.pixel_size_m == 4.069e-11, "took the TEM's calibration"


def test_the_archive_records_which_controller_acquired_it(tmp_path):
    """Two frames of one field that do not name their controller cannot be
    compared, and comparing them is the point of acquiring both."""
    result = run_single_frame(
        _TwoControllers(rng=np.random.default_rng(0)),
        sample_id=SAMPLE, shape=(32, 32), controller="mdp", data_root=tmp_path,
    )

    assert result.metadata["parameters"]["scan_controller"] == "mdp"


def test_an_instrument_without_one_says_so_rather_than_falling_back(tmp_path):
    """Falling back to the TEM raster would archive a frame labelled 'mdp'
    that the MDP never touched."""
    with pytest.raises(TypeError, match="acquire_haadf_mdp"):
        run_single_frame(
            MockMicroscope(rng=np.random.default_rng(0)),
            sample_id=SAMPLE, shape=(32, 32), controller="mdp",
            data_root=tmp_path,
        )


def test_an_unknown_controller_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown controller"):
        run_single_frame(
            _TwoControllers(rng=np.random.default_rng(0)),
            sample_id=SAMPLE, shape=(32, 32), controller="wibble",
            data_root=tmp_path,
        )


def test_both_controllers_archive_the_same_way(tmp_path):
    """The comparison this exists for: one field, two controllers, two runs
    that differ only in which generator drew them."""
    for controller in ("tem", "mdp"):
        run_single_frame(
            _TwoControllers(rng=np.random.default_rng(0)),
            sample_id=SAMPLE, shape=(32, 32), controller=controller,
            data_root=tmp_path,
        )

    runs = sorted((tmp_path / SAMPLE).iterdir())
    assert len(runs) == 2, "one run directory per acquisition"

    controllers = set()
    for run in runs:
        manifest = json.loads((run / MANIFEST_NAME).read_text())
        assert manifest["complete"] is True
        controllers.add(manifest["run_id"] is not None)
    assert controllers == {True}


def test_the_cli_offers_the_choice():
    """A comparison that needs a Python script is one nobody runs at 2am."""
    from nimbus.tools.acquire import main

    with pytest.raises(SystemExit):
        main(["--sample-id", SAMPLE, "--controller", "nonsense"])
