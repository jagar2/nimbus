"""The lab's measured reciprocal calibrations for diffraction cameras.

FEMTUS draws a scalebar on a diffraction pattern but does not persist the
number — measured 2026-09-02, its worksheet reports ``{Scale: 216663, Unit:
Nanometer}`` in both MAG and DIFF, which is the sensor's pixels-per-metre and
real space in either mode. So the reciprocal scale is measured by the operator
and typed in, and the interesting behaviour is all about not corrupting it on
the way through.
"""

from __future__ import annotations

import json
import warnings

import numpy as np
import pytest

from nimbus.metadata import ed_calibration as C


@pytest.fixture(autouse=True)
def site_file(tmp_path, monkeypatch):
    monkeypatch.setenv("NIMBUS_ED_CALIBRATION_FILE", str(tmp_path / "ed.json"))
    C.reset_warning_state()
    yield tmp_path / "ed.json"


# --- units ---------------------------------------------------------------


def test_inverse_angstrom_is_ten_inverse_nanometres():
    """1 A = 0.1 nm, so 1/A is TEN times 1/nm.

    Getting this backwards is a factor of 100 in d-spacing and the result still
    looks like a diffraction pattern, which is why the unit is required at
    entry rather than inferred from the magnitude.
    """
    assert C.to_inv_nm(0.000614, "1/A") == pytest.approx(0.00614)
    assert C.to_inv_nm(0.00614, "1/nm") == pytest.approx(0.00614)


def test_unit_is_case_insensitive():
    """`1/A` is how anyone writes it; the store is lower-cased internally."""
    assert C.to_inv_nm(1.0, "1/A") == C.to_inv_nm(1.0, "1/a")
    assert C.to_inv_nm(1.0, "1/NM") == C.to_inv_nm(1.0, "1/nm")


def test_an_unknown_unit_is_refused_not_assumed():
    with pytest.raises(ValueError, match="not a reciprocal unit"):
        C.to_inv_nm(1.0, "nm")  # a length, not a reciprocal length


def test_a_non_positive_scale_is_refused():
    for bad in (0.0, -1.0):
        with pytest.raises(ValueError, match="greater than zero"):
            C.to_inv_nm(bad, "1/nm")


# --- camera length -------------------------------------------------------


def test_operator_input_reads_a_bare_number_as_millimetres():
    """What somebody typing `--camera-length 300` means."""
    assert C.parse_camera_length_mm("300") == 300
    assert C.parse_camera_length_mm("300mm") == 300
    assert C.parse_camera_length_mm("30cm") == 300
    assert C.parse_camera_length_mm("0.3m") == 300
    assert C.parse_camera_length_mm("1500 mm") == 1500


def test_instrument_input_is_metres():
    """``DiffractionFrame.camera_length_m`` says metres, so this side is metres."""
    assert C.metres_to_mm(0.3) == 300
    assert C.metres_to_mm(1.5) == 1500


def test_the_two_conventions_are_separate_functions():
    """One function that guessed by argument type read ``300`` as 300 metres.

    The operator side and the instrument side disagree about what a bare number
    means, and only the combination is ambiguous — so they are not combined.
    """
    assert C.parse_camera_length_mm("300") == 300      # millimetres
    assert C.metres_to_mm(0.3) == 300                  # metres
    with pytest.raises(ValueError, match="not a lens setting"):
        C.metres_to_mm(300)                            # would be 300 m


def test_an_implausible_length_is_refused():
    with pytest.raises(ValueError, match="not a lens setting"):
        C.parse_camera_length_mm("300m")


# --- storage and lookup --------------------------------------------------


def _store(**kw):
    kw.setdefault("scale_inv_nm", 0.00614)
    kw.setdefault("entered_value", 0.000614)
    kw.setdefault("entered_unit", "1/A")
    return C.write_calibration("TVCAM_B", 300, **kw)


def test_a_calibration_round_trips(site_file):
    _store(sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    scale, source = C.lookup("TVCAM_B", 0.3)
    assert scale == pytest.approx(0.00614)
    assert source == "calibration_file"


def test_what_the_operator_actually_typed_is_kept(site_file):
    """If the conversion here is ever wrong, the measurement must survive it."""
    _store()
    entry = json.loads(site_file.read_text())["TVCAM_B"]["300"]
    assert entry["entered_value"] == pytest.approx(0.000614)
    assert entry["entered_unit"] == "1/A"
    assert entry["unit"] == "1/nm"


def test_an_uncalibrated_length_returns_none_and_warns_once():
    _store()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert C.lookup("TVCAM_B", 1.5) == (None, None)
        assert C.lookup("TVCAM_B", 1.5) == (None, None)
    assert len(caught) == 1, "a tilt series would warn once per pattern"
    assert "1500 mm" in str(caught[0].message)


def test_a_nearby_camera_length_is_never_borrowed():
    """Two lens settings are two settings. Borrowing one for the other puts a
    wrong reciprocal axis on a pattern with nothing to mark it."""
    _store()
    assert C.lookup("TVCAM_B", 0.25, warn=False) == (None, None)
    assert C.lookup("TVCAM_B", 0.301, warn=False) == (None, None)


def test_another_camera_does_not_match():
    """Cameras differ in pixel pitch; a name is part of the key."""
    _store()
    assert C.lookup("DFI_U", 0.3, warn=False) == (None, None)


def test_no_camera_or_no_length_is_simply_absent():
    _store()
    assert C.lookup(None, 0.3, warn=False) == (None, None)
    assert C.lookup("TVCAM_B", None, warn=False) == (None, None)


def test_a_damaged_file_is_refused_not_ignored(site_file):
    """Silently ignoring it would drop axes off every pattern with no sign."""
    site_file.write_text("{not json")
    with pytest.raises(ValueError, match="not readable as JSON"):
        C.read_calibrations()


def test_missing_file_is_not_an_error():
    """A lab that has never calibrated is in a legitimate state."""
    assert C.read_calibrations() == {}


# --- geometry drift ------------------------------------------------------


def test_a_changed_sensor_pitch_warns_but_still_applies():
    """Binning is set but never read back on this instrument, so it cannot be
    part of the key. The pitch it produces can still be checked."""
    _store(sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        scale, source = C.lookup("TVCAM_B", 0.3, sensor_pitch_m=9.231e-6)
    assert scale == pytest.approx(0.00614), "refusing would be worse than warning"
    assert any("pitch" in str(w.message) for w in caught)


def test_a_changed_readout_size_warns():
    _store(sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        C.lookup("TVCAM_B", 0.3, image_shape=(1024, 1024))
    assert any("readout" in str(w.message) for w in caught)


def test_matching_geometry_is_silent():
    _store(sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        C.lookup("TVCAM_B", 0.3, sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    assert not caught


# --- the CLI -------------------------------------------------------------


def test_cli_add_and_list(capsys, site_file):
    from nimbus.tools.ed_calibration import main

    assert main(["add", "--camera", "TVCAM_B", "--camera-length", "300mm",
                 "--scale", "0.000614", "--unit", "1/A"]) == 0
    out = capsys.readouterr().out
    assert "0.00614" in out
    assert "10x" in out, "a factor-of-ten conversion must be visible when made"

    assert main(["list"]) == 0
    listed = capsys.readouterr().out
    assert "TVCAM_B" in listed and "300" in listed


def test_cli_accepts_the_natural_spelling_of_inverse_angstrom(site_file):
    """`1/A` is how it is written. An argparse `choices` list of lower-cased
    keys refused it while appearing to contain it."""
    from nimbus.tools.ed_calibration import main

    assert main(["add", "--camera", "C", "--camera-length", "300mm",
                 "--scale", "1", "--unit", "1/A"]) == 0


def test_cli_refuses_a_bad_unit_helpfully(capsys, site_file):
    from nimbus.tools.ed_calibration import main

    assert main(["add", "--camera", "C", "--camera-length", "300mm",
                 "--scale", "1", "--unit", "nm"]) == 1
    assert "not a reciprocal unit" in capsys.readouterr().out


# --- through the microscope ----------------------------------------------


class _FakeJEOL:
    """Only the reply shape matters here; the transport is not under test."""

    def __init__(self, camera_length_m):
        self._len = camera_length_m

    def _call(self, name, **kw):
        return {"image": np.zeros((2048, 2048), dtype=np.uint16),
                "camera_name": "TVCAM_B", "camera_length_m": self._len,
                "sensor_pitch_m": 4.6155e-6, "high_tension_v": 200000.0,
                "exposure_s": 0.1033, "pixel_to_inv_nm": None,
                "calibration_source": None, "detector_settings": {}}

    def _refuse_unsettable_ed(self, spot_size):
        pass

    def has_capability(self, *a, **k):
        return False


def _microscope(camera_length_m):
    from nimbus.microscopes.jeol.base import JEOLMicroscopeBase

    fake = _FakeJEOL(camera_length_m)
    fake.acquire_ed = JEOLMicroscopeBase.acquire_ed.__get__(fake)
    return fake


def test_acquire_ed_fills_the_calibration_when_one_exists():
    _store(sensor_pitch_m=4.6155e-6, image_shape=(2048, 2048))
    ed = _microscope(0.3).acquire_ed(exposure=0.1)
    assert ed.pixel_to_inv_nm == pytest.approx(0.00614)
    assert ed.unit == "1/nm"
    assert ed.calibration_source == "calibration_file"


def test_acquire_ed_leaves_it_absent_when_none_exists():
    """Bare index axes, exactly as an uncalibrated spectrum gets."""
    _store()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ed = _microscope(1.5).acquire_ed(exposure=0.1)
    assert ed.pixel_to_inv_nm is None
    assert ed.unit is None
    assert ed.calibration_source is None
    # The inputs still travel, so a calibration measured later applies to it.
    assert ed.camera_length_m == 1.5
    assert ed.sensor_pitch_m == pytest.approx(4.6155e-6)
    assert ed.camera_name == "TVCAM_B"
