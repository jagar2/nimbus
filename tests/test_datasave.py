"""Round-trip tests for the datasave save/load helpers.

The loader (``load_quantem``) is symmetric with the saver. Skipped if
quantem isn't installed.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.datasave import save as ds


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
