"""Round-trip tests for the datasave save/load helpers.

The loaders (``load_quantem`` / ``load_hyperspy``) are symmetric with the
savers and back the ported analysis scripts in ``legacy/analysis/``. Each
backend is skipped if its optional dependency isn't installed.
"""

from __future__ import annotations

import numpy as np
import pytest

from fourdstem_eds.datasave import save as ds


def _synthetic():
    rng = np.random.default_rng(0)
    haadf = rng.random((16, 16))
    eds = rng.random(256)
    return haadf, eds


def test_quantem_round_trip(tmp_path):
    pytest.importorskip("quantem")
    haadf, eds = _synthetic()
    path = tmp_path / "acq.zip"

    ds.save_quantem(
        str(path),
        haadf_image=haadf,
        pixel_to_m=1e-9,
        eds_spectrum=eds,
        dispersion_ev=10.0,
        metadata={"note": "round-trip"},
        mode="w",
    )

    acq = ds.load_quantem(str(path))
    assert np.allclose(np.asarray(acq.haadf.array), haadf)
    assert np.allclose(np.asarray(acq.eds.array), eds)


def test_hyperspy_round_trip(tmp_path):
    pytest.importorskip("hyperspy")
    haadf, eds = _synthetic()
    base = tmp_path / "acq"

    ds.save_hyperspy(
        str(base),
        haadf_image=haadf,
        pixel_to_m=1e-9,
        eds_spectrum=eds,
        dispersion_ev=10.0,
    )

    signals = ds.load_hyperspy(str(base))
    assert set(signals) == {"haadf", "eds"}
    assert np.allclose(np.asarray(signals["haadf"].data), haadf)
    assert np.allclose(np.asarray(signals["eds"].data), eds)
