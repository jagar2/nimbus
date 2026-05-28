"""Smoke tests for the experiments layer — they're mostly orchestrators,
so we check that they call the microscope correctly and assemble results,
not the underlying acquisition correctness (that's the microscope's job)."""

from __future__ import annotations

import numpy as np

from fourdstem_eds.experiments.multi_modal_particle import run_particle_loop
from fourdstem_eds.experiments.point_eds import run_point_eds
from fourdstem_eds.microscopes.mock import MockMicroscope


def test_point_eds_returns_haadf_and_eds_by_default():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    result = run_point_eds(
        mic,
        beam_position_m=(0.0, 0.0),
        shape=(32, 32),
        run_ed=False,
    )
    assert result.haadf is not None
    assert result.eds is not None
    assert result.ed is None
    assert result.beam_position_m == (0.0, 0.0)


def test_point_eds_skips_eds_when_disabled():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    result = run_point_eds(
        mic,
        beam_position_m=(1e-7, -1e-7),
        shape=(32, 32),
        run_eds=False,
        run_ed=False,
    )
    assert result.haadf is not None
    assert result.eds is None
    assert result.ed is None


def test_particle_loop_returns_one_acquisition_per_blob():
    """MockMicroscope's synthetic HAADF is noisy and won't have real blobs.
    We patch ParticleFinding to return a known list of (y, x, r) blobs."""
    from fourdstem_eds.processing import particle_finding as pf_module

    fake_blobs = [(10, 20, 3), (40, 50, 2)]

    class _FakeFinder:
        def __init__(self, image):
            pass
        def log_blob_detection(self, **kwargs):
            return fake_blobs

    orig = pf_module.ParticleFinding
    pf_module.ParticleFinding = _FakeFinder  # type: ignore[misc]
    # also patch the import target in the experiment module
    from fourdstem_eds.experiments.multi_modal_particle import particle_loop as pl
    orig_pl = pl.ParticleFinding
    pl.ParticleFinding = _FakeFinder  # type: ignore[misc]
    try:
        mic = MockMicroscope(rng=np.random.default_rng(0))
        result = run_particle_loop(
            mic,
            shape=(64, 64),
            run_eds=True,
            run_ed=False,
        )
        assert len(result.acquisitions) == 2
        assert result.acquisitions[0].pixel_position == (10, 20)
        assert result.acquisitions[1].pixel_position == (40, 50)
    finally:
        pf_module.ParticleFinding = orig
        pl.ParticleFinding = orig_pl


def test_particle_loop_pixel_to_beam_position_centred():
    """Image origin is the centre. Particle at the centre pixel → beam at (0, 0)."""
    from fourdstem_eds.experiments.multi_modal_particle.particle_loop import (
        _pixel_to_beam_position_m,
    )
    bx, by = _pixel_to_beam_position_m((256, 256), (512, 512), pixel_size_m=1e-9)
    assert bx == 0.0
    assert by == 0.0
    # Particle 100 pixels right of centre → beam +100 nm in X.
    bx, by = _pixel_to_beam_position_m((256, 356), (512, 512), pixel_size_m=1e-9)
    assert abs(bx - 100e-9) < 1e-15
    assert by == 0.0
