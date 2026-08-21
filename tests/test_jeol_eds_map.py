"""The spectrum image, rastered by the external controller.

Point-by-point mapping on this instrument costs about 0.45 s per sweep and
needs many sweeps for usable counts — over five hours for a 32x32. Handing
FEMTUS a rectangle and letting it raster the grid is a different mechanism and
the only one likely to make mapping practical.

**This path has never run on hardware.** So the tests are about what happens
when the instrument does something unexpected, not about the happy case: a
plausible reshape of the wrong data is the failure that would reach an archive
looking like a map.
"""

from __future__ import annotations

import numpy as np
import pytest

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402


# --- shaping the cube ----------------------------------------------------


def test_a_cube_is_shaped_rows_cols_channels():
    values = np.arange(4 * 5 * 8)
    cube = JEOLControl._reshape_cube(
        values, {"Dimensions": [4, 5, 8], "ElementCount": 160}, 4, 5
    )
    assert cube.shape == (4, 5, 8)


def test_the_channel_count_comes_from_the_data_not_the_request():
    """FEMTUS decides how many channels a spectrum has; the caller asks for a
    grid. Assuming 2048 and reshaping would fail loudly on a good day and
    silently on a bad one."""
    cube = JEOLControl._reshape_cube(np.arange(2 * 2 * 512), {}, 2, 2)
    assert cube.shape == (2, 2, 512)


def test_samples_that_do_not_divide_are_refused():
    """A cube built from the wrong layout looks like data and is not.

    The MDP survey already made this mistake once: a 512x512 request came back
    as 200 samples, and reshaping to what was asked for rather than what
    arrived is what the refusal exists to prevent.
    """
    # 97 into a 4x5 grid: 20 pixels, 4 channels each, 17 left over. 100 would
    # have divided cleanly into 5 channels and proved nothing.
    with pytest.raises(RuntimeError, match="do not divide"):
        JEOLControl._reshape_cube(np.arange(97), {"Dimensions": [97]}, 4, 5)


def test_an_empty_grid_is_refused():
    with pytest.raises(RuntimeError, match="non-empty grid"):
        JEOLControl._reshape_cube(np.arange(10), {}, 0, 5)


def test_a_descriptor_that_disagrees_warns_but_still_returns(capsys):
    """Warned, not refused. The descriptor's own naming is unknown on this
    path, so treating a mismatch as fatal would block a map that is fine — but
    an unremarked one would let a transposed cube reach an archive.
    """
    cube = JEOLControl._reshape_cube(
        np.arange(3 * 3 * 4), {"Dimensions": [36]}, 3, 3
    )
    assert cube.shape == (3, 3, 4)
    assert "do not obviously match" in capsys.readouterr().out


# --- choosing the right product ------------------------------------------


class _Femtus:
    def __init__(self, counts):
        self._counts = counts
        self.asked = None

    def get_data_set(self, entity_id):
        self.asked = entity_id
        return {"Clump": {"Id": "clump-" + entity_id}}

    def get_clump_num_array(self, clump_id):
        return {"ElementType": "Single", "ElementSize": 4,
                "ElementCount": len(self._counts), "Dimensions": [2, 2, 3]}

    def get_clump_num_array_accessor(self, clump_id):
        return np.asarray(self._counts, dtype="<f4").tobytes()


def _control():
    control = JEOLControl.__new__(JEOLControl)
    return control


def test_a_cube_is_chosen_over_an_integrated_image():
    """A DataCube acquisition returns several products. Taking the first would
    return a picture where a spectrum image was asked for — and a 2D image
    integrated along energy is exactly what EnableCubeExport=False produces.
    """
    femtus = _Femtus(list(range(12)))
    result = {"Results": [
        {"Id": "image", "DataType": "EDS_Map_Image"},
        {"Id": "cube", "DataType": "EDS_DataCube"},
    ]}

    counts, _descriptor = _control()._spectrum_from_result(
        femtus, result, want_cube=True
    )
    assert femtus.asked == "cube", "took the integrated image"
    assert len(counts) == 12


def test_a_point_acquisition_still_takes_the_spectrum():
    femtus = _Femtus(list(range(12)))
    result = {"Results": [
        {"Id": "line", "DataType": "EDS_CountLine"},
        {"Id": "spec", "DataType": "EDS_Point_WholeSpectrum"},
    ]}

    _control()._spectrum_from_result(femtus, result, want_cube=False)
    assert femtus.asked == "spec"


def test_a_cube_request_falls_back_to_a_spectrum_product():
    """FEMTUS may name a cube something this does not anticipate. The
    descriptor will say what it really is, so a fallback beats refusing."""
    femtus = _Femtus(list(range(12)))
    result = {"Results": [{"Id": "x", "DataType": "EDS_Line_WholeSpectrum"}]}

    _control()._spectrum_from_result(femtus, result, want_cube=True)
    assert femtus.asked == "x"


def test_a_result_with_nothing_usable_names_what_it_had():
    femtus = _Femtus([])
    result = {"Results": [{"Id": "x", "DataType": "EDS_CountLine"}]}

    with pytest.raises(RuntimeError, match="EDS_CountLine"):
        _control()._spectrum_from_result(femtus, result, want_cube=True)
