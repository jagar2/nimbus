import numpy as np

from fourdstem_eds.microscopes.mock import MockMicroscope
from fourdstem_eds.workflows.autofocus import bayesian_optimisation


def test_autofocus_converges_on_mock_focus_curve():
    """The mock's HAADF image variance peaks at FOCUS_OPTIMUM. The
    Bayesian-optimisation autofocus should land within a few FOCUS_SIGMA."""
    mic = MockMicroscope(rng=np.random.default_rng(42))
    best = bayesian_optimisation(
        mic,
        dwell=1e-6,
        shape=(64, 64),
        offset=(0.0, 0.0),
        bounds=(-1e-6, 1e-6),
        num_iterations=20,
        rng=np.random.default_rng(42),
    )
    assert abs(best - mic.FOCUS_OPTIMUM) < 5 * mic.FOCUS_SIGMA


def test_autofocus_drives_microscope_through_capability_surface():
    """Sanity: autofocus calls set_defocus and acquire_haadf — nothing else."""
    mic = MockMicroscope(rng=np.random.default_rng(0))
    bayesian_optimisation(
        mic,
        dwell=1e-6,
        shape=(32, 32),
        offset=(0.0, 0.0),
        bounds=(-1e-6, 1e-6),
        num_iterations=4,
        rng=np.random.default_rng(0),
    )
    call_names = {name for name, _ in mic.calls}
    assert call_names <= {"set_defocus", "acquire_haadf"}
    assert "set_defocus" in call_names
    assert "acquire_haadf" in call_names


def test_autofocus_respects_bounds():
    mic = MockMicroscope(rng=np.random.default_rng(1))
    bounds = (-3e-7, 3e-7)
    bayesian_optimisation(
        mic,
        dwell=1e-6,
        shape=(32, 32),
        offset=(0.0, 0.0),
        bounds=bounds,
        num_iterations=8,
        rng=np.random.default_rng(1),
    )
    defocus_values = [
        kw["df_m"] for name, kw in mic.calls if name == "set_defocus"
    ]
    assert all(bounds[0] <= v <= bounds[1] for v in defocus_values)
