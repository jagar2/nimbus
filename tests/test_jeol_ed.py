"""Electron diffraction on JEOL: the camera, the exposure, the honest null.

Every fact pinned here was measured on the F200 on 2026-08-31, and each one is
a failure that archives *exactly like a success*:

* the camera is on the SightX detector surface, not FEMTUS — which answered
  ``['EDS', 'Image']`` and refused ``'Image'`` with "No STEM detectors
  assigned";
* ``livestart()`` is the activation gate, and without it ``snapshot_rawdata()``
  returns a status dict rather than raising;
* the exposure setter's reply reports an *index* under a key named
  ``ExposureTimeValue``, while the getter's key of the same name is
  microseconds — believing the reply archives 12 us for a 206,656 us exposure;
* exposure is quantised to ~17.221 ms rungs, so the requested value is not a
  record of the experiment;
* the frame is unsigned 16-bit, and a dark frame cannot prove that — only a
  saturating beam can, by wrapping negative under ``<i2``.

None of these raises on the instrument. That is why they are tested here.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.microscopes.capabilities import Diffractor
from nimbus.microscopes.jeol import F200Microscope
from nimbus.microscopes.transport import InProcessTransport
from nimbus.microscopes.types import DiffractionFrame

zmq = pytest.importorskip("zmq", reason="the server module imports pyzmq")

from nimbus.servers.jeol.server import JEOLControl  # noqa: E402

#: As reported by the instrument, with SightX running.
ATTACHED = [
    "HAADF",
    "stem_DF",
    "Scan External 1",
    "Scan External 2",
    "HR Camera1",
    "bottomCCD",
]


def _settings(exposure_us=103327.87586206899, index=6, width=2048, height=2048):
    """``get_detectorsetting()`` as the F200 camera actually answers it."""
    return {
        "CanBinning": True,
        "CanGain": False,
        "CanOffset": False,
        "ExposureTimeIndex": index,
        "ExposureTimeValue": exposure_us,
        "ExposureTimeString": "103.328 msec",
        "GainIndexMaximum": 0,
        "OutputImageInformation": {
            "DataBits": 16,
            "ImageSize": {"Width": width, "Height": height},
            "PixelsPerMeter": {"Horizontal": 216663.0, "Vertical": 216663.0},
        },
        "ImagingArea": {"X": 1820, "Y": 644, "Width": width, "Height": height},
    }


class _FakeCamera:
    def __init__(self, raw=None, settings=None, snapshot_raises=False):
        self.raw = raw
        self.settings = settings if settings is not None else _settings()
        self.snapshot_raises = snapshot_raises
        self.events: list[str] = []
        self.exposure_sent: float | None = None
        self.binning_sent: int | None = None

    def livestart(self):
        self.events.append("livestart")
        return {"status": "OK"}

    def livestop(self):
        self.events.append("livestop")
        return {"status": "OK"}

    def set_exposuretime_value(self, value):
        self.exposure_sent = value
        # The real reply, and the trap: this integer is the INDEX, under a key
        # named ExposureTimeValue.
        return {"ExposureTimeValue": 6}

    def set_binningindex(self, value):
        self.binning_sent = value
        return {"status": "OK"}

    def set_imaging_area(self, Width=None, Height=None):
        return {"status": "OK"}

    def get_detectorsetting(self):
        return self.settings

    def snapshot_rawdata(self):
        self.events.append("snapshot")
        if self.snapshot_raises:
            raise RuntimeError("camera fell over mid-acquisition")
        return self.raw


class _FakeDetectorMod:
    def __init__(self, camera, names=None):
        self.camera = camera
        self.names = ATTACHED if names is None else names

    def get_attached_detector(self):
        return list(self.names)

    def Detector(self, name):  # noqa: N802 - vendor's capitalisation
        return self.camera


def _control(camera, names=None, mode=("DIFF", 4), mag=(1500, "mm", "1500 mm")):
    control = JEOLControl.__new__(JEOLControl)
    control._detector_mod = _FakeDetectorMod(camera, names)

    class _EOS:
        def GetFunctionMode(self):  # noqa: N802
            return [mode[1], mode[0]]

        def GetMagValue(self):  # noqa: N802
            return list(mag)

        def GetStemCamValue(self):  # noqa: N802
            return [200, "mm", "200 mm"]

    class _HT:
        def GetHtValue(self):  # noqa: N802
            return 200000.0

    control._eos = _EOS()
    control._ht = _HT()
    return control


# --- decoding -------------------------------------------------------------


def test_the_frame_decodes_as_unsigned_16_bit():
    """``<u2``, not ``<i2``.

    ``_decode_frame`` — the HAADF one — is int16 and shapes from the STEM
    imaging area. Both are wrong for a camera, and a dark frame cannot tell
    the dtypes apart: the beam-off measurement maxed at 598. Only a value
    above 32767 distinguishes them, which is why one is put here.
    """
    values = np.array([0, 40, 598, 40000, 65535, 12], dtype="<u2")
    raw = values.tobytes()

    out = JEOLControl._decode_camera_frame(raw, 3, 2)

    assert out.dtype == np.dtype("<u2")
    assert out.shape == (2, 3)
    assert out.max() == 65535, "a saturating pixel wrapped negative — int16"
    assert (out >= 0).all()


def test_a_status_dict_is_refused_before_numpy_sees_it():
    """The in-band failure: no exception, just a dict where bytes should be.

    Reaching numpy it raises a TypeError naming nothing relevant. The message
    has to name livestart, because that is the cause.
    """
    with pytest.raises(RuntimeError, match="status instead of image data"):
        JEOLControl._decode_camera_frame(
            {"status": "Select Detector is not Active!"}, 2048, 2048
        )


def test_a_byte_count_that_does_not_match_the_reported_geometry_is_refused():
    """Reshaping anyway would archive a frame with invented geometry."""
    raw = np.zeros(100, dtype="<u2").tobytes()
    with pytest.raises(RuntimeError, match="Refusing to reshape"):
        JEOLControl._decode_camera_frame(raw, 2048, 2048)


def test_a_real_sized_frame_round_trips():
    """8,388,608 bytes -> 2048x2048, the measured acquisition."""
    image = np.arange(2048 * 2048, dtype="<u2").reshape(2048, 2048)
    out = JEOLControl._decode_camera_frame(image.tobytes(), 2048, 2048)
    assert out.shape == (2048, 2048)
    assert np.array_equal(out, image)


# --- the live gate --------------------------------------------------------


def test_livestop_runs_when_the_acquisition_raises():
    """A camera left live is left exposed, and held against the next user.

    ``livestart()`` also starts the camera in FEMTUS, so this is not private
    tidiness — it is shared instrument state.
    """
    camera = _FakeCamera(raw=b"", snapshot_raises=True)
    control = _control(camera)

    with pytest.raises(RuntimeError, match="fell over"):
        control.acquire_ed(0.1)

    assert camera.events[0] == "livestart"
    assert camera.events[-1] == "livestop"


def test_livestart_precedes_the_snapshot():
    image = np.zeros((2048, 2048), dtype="<u2")
    camera = _FakeCamera(raw=image.tobytes())
    control = _control(camera)

    control.acquire_ed(0.1)

    assert camera.events == ["livestart", "snapshot", "livestop"]


# --- camera selection -----------------------------------------------------


def test_the_camera_is_chosen_by_name_from_what_is_attached():
    camera = _FakeCamera(raw=np.zeros((2048, 2048), dtype="<u2").tobytes())
    control = _control(camera)
    _det, name, _mod = control._ed_camera()
    assert name == "bottomCCD"


def test_no_camera_refuses_by_naming_what_is_attached():
    """A camera missing because SightX is not running looks identical to one
    that does not exist. The list is the only thing that tells them apart."""
    camera = _FakeCamera()
    control = _control(camera, names=["HAADF", "stem_DF"])

    with pytest.raises(RuntimeError, match="SightX") as excinfo:
        control._ed_camera()
    assert "HAADF" in str(excinfo.value), "the refusal must show what WAS there"


# --- exposure -------------------------------------------------------------


def test_the_readback_exposure_is_archived_not_the_request():
    """The sharpest trap on this camera.

    ``set_exposuretime_value(200000.0)`` replies ``{'ExposureTimeValue': 12}``
    where 12 is the *index*; the getter's key of the same name is microseconds.
    Believing the reply archives 12 us for a 206,656 us exposure — a 17,000x
    error in a field that is present, correctly typed and plausible.
    """
    image = np.zeros((2048, 2048), dtype="<u2")
    camera = _FakeCamera(
        raw=image.tobytes(),
        settings=_settings(exposure_us=206655.75172413798, index=12),
    )
    control = _control(camera)

    out = control.acquire_ed(0.2)

    assert camera.exposure_sent == pytest.approx(200000.0), "sent microseconds"
    assert out["exposure_s"] == pytest.approx(0.20665575172413797)
    assert out["exposure_s"] != pytest.approx(0.2), "archived the request"
    assert out["exposure_s"] != pytest.approx(12e-6), "archived the index"


def test_a_missing_readback_is_refused_rather_than_falling_back():
    """Without it the archive could only claim the request, which this camera
    does not honour."""
    settings = _settings()
    del settings["ExposureTimeValue"]
    camera = _FakeCamera(raw=b"", settings=settings)

    with pytest.raises(RuntimeError, match="ExposureTimeValue absent"):
        _control(camera).acquire_ed(0.1)


def test_a_missing_image_size_is_refused():
    """The STEM imaging area describes a different detector."""
    settings = _settings()
    del settings["OutputImageInformation"]["ImageSize"]
    camera = _FakeCamera(raw=b"", settings=settings)

    with pytest.raises(RuntimeError, match="ImageSize absent"):
        _control(camera).acquire_ed(0.1)


# --- calibration inputs ---------------------------------------------------


def test_the_reciprocal_axis_is_absent_and_the_inputs_are_recorded():
    """The honest null.

    Deriving 1/nm from a *nominal* camera length would put a plausible, wrong
    reciprocal axis on every pattern, and nothing downstream could detect it.
    The inputs are archived instead, so a calibration measured later applies
    to patterns taken today.
    """
    image = np.zeros((2048, 2048), dtype="<u2")
    control = _control(_FakeCamera(raw=image.tobytes()))

    out = control.acquire_ed(0.1)

    assert out["pixel_to_inv_nm"] is None
    assert out["calibration_source"] is None
    # 1 / 216663 -> the measured sensor pitch
    assert out["sensor_pitch_m"] == pytest.approx(4.6155e-6, rel=1e-3)
    assert out["camera_length_m"] == pytest.approx(1.5)
    assert out["high_tension_v"] == pytest.approx(200000.0)


def test_camera_length_comes_from_getmagvalue_in_diff_mode():
    """Measured: mode [4, 'DIFF'] with GetMagValue [1500, 'mm', '1500 mm'].
    In DIFF that call returns a camera length, not a magnification."""
    control = _control(_FakeCamera(), mode=("DIFF", 4), mag=(1500, "mm", "1500 mm"))
    assert control._nominal_camera_length_m() == pytest.approx(1.5)


def test_a_magnification_is_never_archived_as_a_camera_length():
    """The unit guard.

    Measured in TEM MAG: ``GetMagValue`` -> ``[600000, '', 'x600k']`` — no
    length unit. If the mode were ever misread, the number would still be a
    magnification, and 600 km is not a camera length. Absent beats that.
    """
    control = _control(_FakeCamera(), mode=("DIFF", 4), mag=(600000, "", "x600k"))
    assert control._nominal_camera_length_m() is None


# --- client side ----------------------------------------------------------


def _f200_with_ed(**extra):
    handlers = {
        "identify": lambda msg: {"model": "f200", "gun_type": 12, "offline": False},
    }
    handlers.update(extra)
    return F200Microscope(InProcessTransport(handlers))


def test_the_client_satisfies_diffractor():
    assert isinstance(_f200_with_ed(), Diffractor)


def test_the_client_returns_a_frame_with_an_absent_calibration():
    image = np.zeros((8, 8), dtype="<u2")
    mic = _f200_with_ed(
        acquire_ed=lambda msg: {
            "image": image,
            "exposure_s": 0.10332787586206899,
            "sensor_pitch_m": 4.6155e-6,
            "camera_length_m": 1.5,
            "high_tension_v": 200000.0,
            "pixel_to_inv_nm": None,
            "calibration_source": None,
        }
    )

    frame = mic.acquire_ed(0.1)

    assert isinstance(frame, DiffractionFrame)
    assert frame.pixel_to_inv_nm is None
    assert frame.unit is None, "no unit where there is no scale"
    assert frame.exposure_s == pytest.approx(0.10332787586206899)
    assert frame.camera_length_m == pytest.approx(1.5)


def test_a_spot_size_the_server_cannot_set_is_refused():
    """Accepted-and-dropped means the archive claims a spot size the
    acquisition did not use. Same rule as EDS."""
    mic = _f200_with_ed()
    with pytest.raises(ValueError, match="spot_size"):
        mic.acquire_ed(0.1, spot_size=9)


def test_the_configured_spot_size_is_accepted():
    image = np.zeros((4, 4), dtype="<u2")
    mic = _f200_with_ed(
        acquire_ed=lambda msg: {"image": image, "exposure_s": 0.1},
    )
    frame = mic.acquire_ed(0.1, spot_size=mic.DEFAULT_ED_SPOT_SIZE)
    assert frame.image.shape == (4, 4)


def test_an_inserted_haadf_refuses_rather_than_retracting():
    """The camera cannot see past it, and this call does not move hardware —
    a physical motion buried inside an acquire stops being visible."""
    mic = _f200_with_ed(
        identify=lambda msg: {
            "model": "f200",
            "gun_type": 12,
            "offline": False,
            "capabilities": {"present": {"detector_mechanics": True}},
        },
        get_detector_inserted=lambda msg: True,
        acquire_ed=lambda msg: {"image": np.zeros((4, 4)), "exposure_s": 0.1},
    )

    with pytest.raises(RuntimeError, match="HAADF is inserted"):
        mic.acquire_ed(0.1)
