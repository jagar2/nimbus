import numpy as np
import pytest

from nimbus.microscopes.tfs.base import TFSMicroscopeBase
from nimbus.microscopes.capabilities import (
    Diffractor,
    EDSSpectrometer,
    FocusControl,
    LiveScannable,
    ScreenControl,
    STEMImager,
    Tiltable,
)
from nimbus.microscopes.mock import MockMicroscope
from nimbus.microscopes.transport import InProcessTransport
from nimbus.microscopes.types import (
    DiffractionFrame,
    EDSSpectrum,
    HAADFFrame,
    ScreenPosition,
    StagePosition,
)


def test_mock_satisfies_all_capabilities():
    mic = MockMicroscope()
    assert isinstance(mic, STEMImager)
    assert isinstance(mic, EDSSpectrometer)
    assert isinstance(mic, Diffractor)
    assert isinstance(mic, Tiltable)
    assert isinstance(mic, LiveScannable)
    assert isinstance(mic, FocusControl)
    assert isinstance(mic, ScreenControl)


def test_stage_moves_accumulate():
    mic = MockMicroscope()
    assert mic.get_stage_position() == StagePosition(0, 0, 0, 0, 0)
    mic.move_stage_by(dx=1e-6, dy=2e-6)
    mic.move_stage_by(dy=-1e-6, dz=3e-6)
    pos = mic.get_stage_position()
    assert pos.x == pytest.approx(1e-6)
    assert pos.y == pytest.approx(1e-6)
    assert pos.z == pytest.approx(3e-6)


def test_mock_haadf_returns_dataclass():
    mic = MockMicroscope()
    frame = mic.acquire_haadf(dwell=1e-6, shape=(64, 64))
    assert isinstance(frame, HAADFFrame)
    assert frame.image.shape == (64, 64)
    assert frame.unit == "m"


def test_mock_eds_returns_dataclass():
    mic = MockMicroscope()
    spectrum = mic.acquire_eds(beam_position=(0.0, 0.0), dwell=1.0)
    assert isinstance(spectrum, EDSSpectrum)
    assert spectrum.counts.shape == (4000,)


def test_mock_ed_returns_dataclass():
    mic = MockMicroscope()
    diffraction = mic.acquire_ed(exposure=0.1)
    assert isinstance(diffraction, DiffractionFrame)
    assert diffraction.unit == "1/nm"


def test_mock_records_calls():
    mic = MockMicroscope()
    mic.get_stage_position()
    mic.move_stage_by(dx=1e-6)
    mic.set_defocus(0.0)
    names = [name for name, _ in mic.calls]
    assert names == ["get_stage_position", "move_stage_by", "set_defocus"]


def test_screen_state_round_trip():
    mic = MockMicroscope()
    mic.screen_down()
    assert mic.get_screen_position() == ScreenPosition.DOWN
    mic.screen_up()
    assert mic.get_screen_position() == ScreenPosition.UP


def test_in_process_transport_dispatches():
    handlers = {"ping": lambda msg: "pong"}
    transport = InProcessTransport(handlers)
    reply = transport.send({"type": "ping"})
    assert reply == {"reply_message": "ok", "reply_data": "pong"}


def test_in_process_transport_unknown_type_raises():
    transport = InProcessTransport({})
    with pytest.raises(KeyError):
        transport.send({"type": "unknown"})


def test_tfs_base_dispatches_via_transport():
    """End-to-end through the transport seam: primitive wire reply parsed
    into a typed StagePosition dataclass by TFSMicroscopeBase."""
    handlers = {
        "get_stage_pos": lambda msg: (1e-6, 2e-6, 3e-6, 0.1, 0.0),
    }
    mic = TFSMicroscopeBase(InProcessTransport(handlers))
    pos = mic.get_stage_position()
    assert pos == StagePosition(1e-6, 2e-6, 3e-6, 0.1, 0.0)


def test_tfs_base_acquire_haadf_parses_into_dataclass():
    image = np.ones((32, 32), dtype=np.float32)
    handlers = {
        "HAADF": lambda msg: (image, 1.5e-9, 1.5e-9, "m"),
    }
    mic = TFSMicroscopeBase(InProcessTransport(handlers))
    frame = mic.acquire_haadf(dwell=1e-6, shape=(32, 32))
    assert isinstance(frame, HAADFFrame)
    assert frame.pixel_size_m == 1.5e-9
    assert frame.unit == "m"
    assert frame.image.shape == (32, 32)


def test_tfs_base_warns_on_out_of_set_magnification():
    """A non-empty known set is advisory: in-set is silent, out-of-set warns but
    still dispatches (the scope snaps to nearest); non-positive raises."""
    import warnings

    class FakeThemis(TFSMicroscopeBase):
        STEM_MAGNIFICATIONS = (2500.0, 5000.0)

    seen = {}

    def handle(msg):
        seen.update(msg)
        return float(msg["magIndex"])

    mic = FakeThemis(InProcessTransport({"set_stem_magnification": handle}))
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # in-set must NOT warn
        mic.set_stem_magnification(2500.0)
    with pytest.warns(UserWarning, match="not in this instrument's known set"):
        mic.set_stem_magnification(1234.0)
    assert seen.get("magIndex") == 1234.0  # dispatched anyway
    with pytest.raises(ValueError):
        mic.set_stem_magnification(-1.0)
