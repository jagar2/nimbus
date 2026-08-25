"""Tests for EDS mapping (spectrum imaging).

Covers both acquisition mechanisms against the same ``EDSMap`` contract:
  - A (software-rastered) ``eds_map_scan`` workflow on MockMicroscope.
  - B (native) ``acquire_eds_map`` on MockMicroscope + client wire-parse.
Plus map↔HAADF beam-grid registration via the shared geometry helper.

The COM server method ``TIAControl.acquire_eds_map`` is not unit-testable
off-hardware (Windows/TIA only), same as every other server method.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.experiments.eds_map import run_eds_map
from nimbus.microscopes.capabilities import EDSMapper
from nimbus.microscopes.geometry import pixel_to_beam_position_m
from nimbus.microscopes.mock import MockMicroscope
from nimbus.microscopes.tfs.base import TFSMicroscopeBase
from nimbus.microscopes.transport import InProcessTransport
from nimbus.microscopes.types import EDSMap
from nimbus.workflows import eds_map_scan


# --- Mechanism A: software-rastered loop ---------------------------------


def test_rastered_scan_shapes_and_call_counts():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    m = eds_map_scan(
        mic,
        scan_shape=(4, 5),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(32, 32),
    )
    assert isinstance(m, EDSMap)
    assert m.cube.shape == (4, 5, 4000)
    assert m.beam_positions_m.shape == (4, 5, 2)
    assert m.scan_shape == (4, 5)
    assert m.haadf is not None
    # Exactly one spectrum per grid position + one companion HAADF.
    eds_calls = sum(1 for n, _ in mic.calls if n == "acquire_eds")
    haadf_calls = sum(1 for n, _ in mic.calls if n == "acquire_haadf")
    assert eds_calls == 4 * 5
    assert haadf_calls == 1


def test_rastered_scan_requires_eds_spectrometer():
    class _HaadfOnly:
        HAADF_ROT90_K = 0

        def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0), park_beam_at=None):
            raise AssertionError("should not be reached")

    import pytest

    with pytest.raises(TypeError):
        eds_map_scan(
            _HaadfOnly(),
            scan_shape=(2, 2),
            eds_dwell=1.0,
            haadf_dwell=1e-5,
            haadf_shape=(8, 8),
        )


# --- Mechanism B: native capability --------------------------------------


def test_mock_satisfies_eds_mapper_protocol():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    assert isinstance(mic, EDSMapper)


def test_native_acquire_eds_map_on_mock():
    mic = MockMicroscope(rng=np.random.default_rng(0))
    m = mic.acquire_eds_map(
        scan_shape=(3, 3),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(16, 16),
    )
    assert isinstance(m, EDSMap)
    assert m.cube.shape == (3, 3, 4000)
    assert m.beam_positions_m.shape == (3, 3, 2)
    assert m.haadf.image.shape == (16, 16)
    # One native call, no per-pixel acquire_eds.
    assert sum(1 for n, _ in mic.calls if n == "acquire_eds_map") == 1
    assert sum(1 for n, _ in mic.calls if n == "acquire_eds") == 0


def test_native_client_parses_wire_tuple_and_applies_rotation():
    """``TFSMicroscopeBase.acquire_eds_map`` must parse the server's primitive
    tuple into an EDSMap and rotate the companion HAADF per HAADF_ROT90_K."""

    class _ThemisLike(TFSMicroscopeBase):
        HAADF_ROT90_K = 1

    rows, cols, channels = 2, 3, 10
    fake_cube = np.arange(rows * cols * channels, dtype=float).reshape(
        rows, cols, channels
    )
    fake_haadf = np.arange(20 * 24, dtype=float).reshape(20, 24)  # non-square
    fake_beam = np.zeros((rows, cols, 2))

    def handler(msg):
        assert msg["scan_shape"] == (rows, cols)
        assert msg["dispersion_number"] == _ThemisLike.DEFAULT_DISPERSION_INDEX
        return (fake_cube, 5.0, fake_haadf, 1e-9, "m", fake_beam)

    client = _ThemisLike(InProcessTransport({"eds_map": handler}))
    m = client.acquire_eds_map(
        scan_shape=(rows, cols),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(20, 24),
    )
    assert m.cube.shape == (rows, cols, channels)
    assert m.dispersion_ev == 5.0
    # rot90(k=1) on a (20,24) image → (24,20).
    assert m.haadf.image.shape == (24, 20)
    assert m.haadf.pixel_size_m == 1e-9


# --- Map ↔ HAADF registration --------------------------------------------


def test_rastered_grid_registers_to_haadf_corners():
    """The first/last grid positions must map to the HAADF corners via the
    same convention the client/particle-loop use (centre-origin metres)."""
    mic = MockMicroscope(rng=np.random.default_rng(0))
    m = eds_map_scan(
        mic,
        scan_shape=(2, 2),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(32, 32),
    )
    px = m.haadf.pixel_size_m
    # Mock HAADF is 32×32 with pixel_size 1e-9 and rot90_k=0.
    expected_tl = pixel_to_beam_position_m((0, 0), (32, 32), px, rot90_k=0)
    expected_br = pixel_to_beam_position_m((31, 31), (32, 32), px, rot90_k=0)
    assert np.allclose(m.beam_positions_m[0, 0], expected_tl)
    assert np.allclose(m.beam_positions_m[-1, -1], expected_br)


# --- Experiment wrapper ---------------------------------------------------


def test_run_eds_map_dispatches_to_both_mechanisms():
    rastered_mic = MockMicroscope(rng=np.random.default_rng(0))
    m_a = run_eds_map(
        rastered_mic,
        sample_id="fkf-test-20260808-01",
        method="rastered",
        scan_shape=(3, 4),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(16, 16),
    )
    assert m_a.cube.shape == (3, 4, 4000)
    assert sum(1 for n, _ in rastered_mic.calls if n == "acquire_eds") == 12

    native_mic = MockMicroscope(rng=np.random.default_rng(0))
    m_b = run_eds_map(
        native_mic,
        sample_id="fkf-test-20260808-01",
        method="native",
        scan_shape=(3, 4),
        # A map takes a dwell and a pass count, not a budget.
        eds_dwell_per_pixel=5e-3,
        sweeps=10,
        haadf_dwell=1e-5,
        haadf_shape=(16, 16),
    )
    assert m_b.cube.shape == (3, 4, 4000)
    assert sum(1 for n, _ in native_mic.calls if n == "acquire_eds_map") == 1


def test_run_eds_map_rejects_bad_method():
    import pytest

    mic = MockMicroscope(rng=np.random.default_rng(0))
    with pytest.raises(ValueError):
        run_eds_map(mic, sample_id="fkf-test-20260808-01", method="bogus")


def test_tfs_refuses_multiple_sweeps_rather_than_dropping_them():
    """TIA makes one pass; asking for more must fail, not quietly under-collect.

    A cube with a tenth of the requested statistics looks exactly like a
    correct one, which is why this refuses at the point of asking.
    """

    class _ThemisLike(TFSMicroscopeBase):
        HAADF_ROT90_K = 0

    client = _ThemisLike(InProcessTransport({}))
    with pytest.raises(NotImplementedError, match="one pass"):
        client.acquire_eds_map(
            scan_shape=(2, 2),
            eds_dwell=1.0,
            haadf_dwell=1e-5,
            haadf_shape=(8, 8),
            sweep_count=10,
        )


def test_tfs_takes_dwell_per_pixel_as_its_own_dwell():
    """The two names mean the same thing on TIA, so the explicit one wins."""

    class _ThemisLike(TFSMicroscopeBase):
        HAADF_ROT90_K = 0

    seen = {}

    def handler(msg):
        seen.update(msg)
        return (
            np.zeros((2, 2, 4)), 5.0, np.zeros((8, 8)), 1e-9, "m",
            np.zeros((2, 2, 2)),
        )

    client = _ThemisLike(InProcessTransport({"eds_map": handler}))
    client.acquire_eds_map(
        scan_shape=(2, 2),
        eds_dwell=1.0,
        haadf_dwell=1e-5,
        haadf_shape=(8, 8),
        dwell_per_pixel=3e-3,
    )
    assert seen["eds_dwell"] == 3e-3


def test_a_native_map_refuses_a_time_budget():
    """Rejected, not ignored.

    ``eds_dwell`` sized a native map by being divided into sweeps, and that
    arithmetic is gone. Silently dropping it would leave a caller asking for
    30 seconds and getting whatever the defaults imply — the same shape of
    failure as a parameter that is accepted and never sent.
    """
    import pytest

    mic = MockMicroscope(rng=np.random.default_rng(0))
    with pytest.raises(TypeError, match="eds_dwell_per_pixel"):
        run_eds_map(
            mic,
            sample_id="fkf-test-20260808-01",
            method="native",
            scan_shape=(3, 4),
            eds_dwell=30.0,
        )


def test_a_native_map_sends_the_operators_dwell_and_sweeps():
    """The two numbers reach the microscope unmodified.

    The point of the change: no budget conversion stands between what the
    operator asked for and what the instrument is told.
    """
    mic = MockMicroscope(rng=np.random.default_rng(0))
    run_eds_map(
        mic,
        sample_id="fkf-test-20260808-01",
        method="native",
        scan_shape=(4, 4),
        eds_dwell_per_pixel=2e-3,
        sweeps=7,
        haadf_dwell=1e-5,
        haadf_shape=(16, 16),
    )
    kwargs = next(kw for name, kw in mic.calls if name == "acquire_eds_map")
    assert kwargs["dwell_per_pixel"] == 2e-3
    assert kwargs["sweep_count"] == 7
    assert kwargs["collection_mode"] == "Sweep"
    # Total collection, recorded rather than obeyed: 7 x 16 x 2 ms.
    assert kwargs["eds_dwell"] == pytest.approx(0.224)
