"""Tests for the Themis client subclass and ZMQ transport.

These exercise everything that can be tested without a real microscope:
- ThemisMicroscope inherits the full TFSMicroscopeBase surface
- Themis-specific class constants are populated
- ZMQTransport round-trips against a local REP socket that mocks the server

A live-hardware smoke test (connect + acquire_haadf + acquire_eds + acquire_ed
+ move_stage) is documented in the sprintboard but isn't checked in here —
it runs on the Themis PC against the real server.
"""

from __future__ import annotations

import pickle
import threading
import time

import numpy as np
import pytest
import zmq

from nimbus.microscopes.tfs.themis import ThemisMicroscope
from nimbus.microscopes.tfs.transport import ZMQTransport
from nimbus.microscopes.transport import InProcessTransport
from nimbus.microscopes.types import HAADFFrame, StagePosition


# --- ThemisMicroscope basics ----------------------------------------------


def test_themis_has_constants():
    # STEM mags are not enumerated (real range runs to 160 kx+); empty = no
    # client-side validation, values pass through to the scope.
    assert ThemisMicroscope.STEM_MAGNIFICATIONS == ()
    assert ThemisMicroscope.HAADF_DETECTOR_NAME == "HAADF"
    # BM-Ceta on the NCEM Themis; corrected from "Ceta" after first live test.
    assert ThemisMicroscope.DIFFRACTION_CAMERA_NAME == "BM-Ceta"
    assert ThemisMicroscope.HAADF_SIGNAL_NAME == "Analog3"


def test_themis_acquire_ed_sends_camera_name():
    """Server now uses the camera name from the message, not a hardcoded
    'Ceta'. Verify the client passes the class constant through."""
    seen = {}

    def handle_ed(msg):
        seen.update(msg)
        return (np.zeros((128, 128), dtype=np.float32), 0.05, "1/nm")

    mic = ThemisMicroscope(
        InProcessTransport({"point_ed_without_window": handle_ed})
    )
    mic.acquire_ed(exposure=0.1)
    assert seen.get("camera_name") == "BM-Ceta"


def test_themis_move_stage_with_speed_routes_to_message():
    seen = {}

    def handle_move(msg):
        seen.update(msg)
        return (0.0, 0.0, 0.0, 0.0, 0.0)

    mic = ThemisMicroscope(InProcessTransport({"move_stage_delta": handle_move}))
    mic.move_stage_by(dx=1e-7, speed=1e-6)
    assert seen.get("speed") == 1e-6
    seen.clear()
    mic.move_stage_by(dx=1e-7)
    assert seen.get("speed") is None


def test_themis_magnification_passes_arbitrary_value_through():
    """Themis doesn't enumerate its STEM mags, so any positive value (e.g. a real
    160 kx working mag) is sent straight through; only non-positive raises."""
    seen = {}

    def handle(msg):
        seen.update(msg)
        return float(msg["magIndex"])

    mic = ThemisMicroscope(InProcessTransport({"set_stem_magnification": handle}))
    mic.set_stem_magnification(160000.0)
    assert seen.get("magIndex") == 160000.0
    with pytest.raises(ValueError):
        mic.set_stem_magnification(0.0)


def test_themis_acquire_haadf_round_trip_through_in_process_transport():
    image = np.ones((16, 16), dtype=np.float32)
    handlers = {"HAADF": lambda msg: (image, 1e-9, 1e-9, "m")}
    mic = ThemisMicroscope(InProcessTransport(handlers))
    frame = mic.acquire_haadf(dwell=1e-6, shape=(16, 16))
    assert isinstance(frame, HAADFFrame)
    assert frame.image.shape == (16, 16)
    assert frame.pixel_size_m == 1e-9


def test_themis_acquire_haadf_applies_rot90():
    """Themis sets HAADF_ROT90_K=1; the raw 'server' image is rotated 90°
    CCW before being returned to the user.

    Use a non-uniform sentinel image so the rotation is observable."""
    # Server returns this raw image:
    raw = np.array(
        [
            [1, 2, 3],
            [4, 5, 6],
            [7, 8, 9],
        ],
        dtype=np.float32,
    )
    handlers = {"HAADF": lambda msg: (raw, 1e-9, 1e-9, "m")}
    mic = ThemisMicroscope(InProcessTransport(handlers))
    frame = mic.acquire_haadf(dwell=1e-6, shape=(3, 3))
    # np.rot90(raw, k=1) is:
    #   [3, 6, 9]
    #   [2, 5, 8]
    #   [1, 4, 7]
    np.testing.assert_array_equal(
        frame.image,
        np.array([[3, 6, 9], [2, 5, 8], [1, 4, 7]], dtype=np.float32),
    )


def test_themis_pixel_to_beam_round_trips_to_server_coords():
    """Round-trip: pick a pixel in the displayed (post-rotation) image,
    convert to beam coordinates, and verify the resulting (beam_x_m, beam_y_m)
    matches the equivalent point in the un-rotated server frame.

    Sentinel: image content is a marker placed at one un-rotated row/col;
    after k=1 rotation, the marker ends up at a known post-rotation row/col;
    the beam coords derived from the post-rotation position should equal
    the un-rotated position (in metres, relative to centre)."""
    mic = ThemisMicroscope(InProcessTransport({}))
    # Un-rotated convention: beam_x = row direction, beam_y = col direction.
    # Pick un-rotated pixel (row=1, col=2) in a 4x4 frame, pixel size 1 nm.
    # un-rotated beam_x = (1 - 2) * 1e-9 = -1e-9 m
    # un-rotated beam_y = (2 - 2) * 1e-9 =  0.0 m
    # After np.rot90(k=1): the same physical point appears at post-rotation
    # row = N-1-col_orig = 4-1-2 = 1, post-rotation col = row_orig = 1.
    beam_x, beam_y = mic.pixel_to_beam_position_m(
        pixel=(1, 1), shape=(4, 4), pixel_size_m=1e-9
    )
    assert beam_x == pytest.approx(-1e-9)
    assert beam_y == pytest.approx(0.0)

    # Centre of a 4x4 image rounds to (2, 2) → beam (0, 0).
    beam_x, beam_y = mic.pixel_to_beam_position_m(
        pixel=(2, 2), shape=(4, 4), pixel_size_m=1e-9
    )
    # post-rotation (2,2) corresponds to un-rotated (2, 4-1-2) = (2, 1)
    # un-rotated beam_x = (2 - 2)*1e-9 = 0, beam_y = (1 - 2)*1e-9 = -1e-9
    assert beam_x == pytest.approx(0.0)
    assert beam_y == pytest.approx(-1e-9)


def test_no_rotation_when_k_zero():
    """A microscope with HAADF_ROT90_K=0 (the TFSMicroscopeBase default)
    must NOT rotate the image."""
    from nimbus.microscopes.tfs.base import TFSMicroscopeBase

    raw = np.array([[1, 2], [3, 4]], dtype=np.float32)
    handlers = {"HAADF": lambda msg: (raw, 1e-9, 1e-9, "m")}
    mic = TFSMicroscopeBase(InProcessTransport(handlers))
    assert mic.HAADF_ROT90_K == 0
    frame = mic.acquire_haadf(dwell=1e-6, shape=(2, 2))
    np.testing.assert_array_equal(frame.image, raw)


def test_themis_move_stage_returns_typed_position():
    handlers = {
        "move_stage_delta": lambda msg: (
            float(msg["dX"]),
            float(msg["dY"]),
            float(msg["dZ"]),
            float(msg["dA"]),
            float(msg["dB"]),
        ),
    }
    mic = ThemisMicroscope(InProcessTransport(handlers))
    pos = mic.move_stage_by(dx=1e-6, dy=-2e-6, da=0.05)
    assert isinstance(pos, StagePosition)
    assert pos.x == pytest.approx(1e-6)
    assert pos.y == pytest.approx(-2e-6)
    assert pos.alpha == pytest.approx(0.05)


# --- ZMQTransport: round-trip via a real but local REP socket -------------


def _fake_server_loop(port: int, handlers: dict, stop_event: threading.Event) -> None:
    """Minimal REP server matching the wire format the real Themis server uses.
    Handlers map message-type → reply_data."""
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.REP)
    sock.setsockopt(zmq.LINGER, 0)
    sock.bind(f"tcp://127.0.0.1:{port}")
    poller = zmq.Poller()
    poller.register(sock, zmq.POLLIN)
    try:
        while not stop_event.is_set():
            events = dict(poller.poll(timeout=100))
            if sock in events:
                msg = pickle.loads(sock.recv())
                kind = msg.get("type")
                if kind == "ping":
                    reply = {"reply_message": "pinged", "reply_data": None}
                elif kind in handlers:
                    reply = {"reply_message": "ok", "reply_data": handlers[kind](msg)}
                else:
                    reply = {"reply_message": "unknown", "reply_data": None}
                sock.send(pickle.dumps(reply))
    finally:
        sock.close(0)


def _free_port() -> int:
    """Bind a transient REP socket to port 0 to get an OS-assigned free port."""
    ctx = zmq.Context.instance()
    s = ctx.socket(zmq.REP)
    s.bind("tcp://127.0.0.1:*")
    endpoint = s.getsockopt(zmq.LAST_ENDPOINT).decode()
    s.close(0)
    return int(endpoint.rsplit(":", 1)[-1])


@pytest.fixture
def fake_server():
    handlers = {
        "get_stage_pos": lambda msg: (1e-6, 2e-6, 3e-6, 0.1, -0.1),
        "set_defocus": lambda msg: float(msg["df"]),
        "HAADF": lambda msg: (
            np.zeros(tuple(msg["shape"]), dtype=np.float32),
            5e-10,
            5e-10,
            "m",
        ),
    }
    port = _free_port()
    stop = threading.Event()
    thread = threading.Thread(
        target=_fake_server_loop, args=(port, handlers, stop), daemon=True
    )
    thread.start()
    time.sleep(0.05)  # let the bind settle before the client tries to ping
    yield port
    stop.set()
    thread.join(timeout=2.0)


def test_zmq_transport_ping_succeeds(fake_server):
    transport = ZMQTransport("127.0.0.1", fake_server)
    try:
        reply = transport.send({"type": "get_stage_pos"})
        assert reply["reply_data"] == (1e-6, 2e-6, 3e-6, 0.1, -0.1)
    finally:
        transport.close()


def test_themis_over_zmq_acquires_haadf(fake_server):
    transport = ZMQTransport("127.0.0.1", fake_server)
    try:
        mic = ThemisMicroscope(transport)
        frame = mic.acquire_haadf(dwell=1e-6, shape=(32, 32))
        assert isinstance(frame, HAADFFrame)
        assert frame.image.shape == (32, 32)
        assert frame.pixel_size_m == 5e-10
    finally:
        transport.close()


def test_themis_set_defocus_routes_to_server(fake_server):
    """Verifies the new ``set_defocus`` route added in the server port."""
    transport = ZMQTransport("127.0.0.1", fake_server)
    try:
        mic = ThemisMicroscope(transport)
        result = mic.set_defocus(1.5e-7)
        assert result == pytest.approx(1.5e-7)
    finally:
        transport.close()


def test_zmq_transport_recovers_from_interrupt_during_recv(fake_server):
    """A KeyboardInterrupt inside the blocking recv (live_view's stop path)
    must not wedge the REQ socket: the next send() drains the orphaned reply
    and proceeds."""
    transport = ZMQTransport("127.0.0.1", fake_server)
    try:
        # Simulate the interrupt: request sent, reply never collected.
        transport._awaiting_reply = True
        transport._socket.send(pickle.dumps({"type": "get_stage_pos"}))
        time.sleep(0.1)  # let the orphaned reply arrive
        reply = transport.send({"type": "get_stage_pos"})
        assert reply["reply_data"] == (1e-6, 2e-6, 3e-6, 0.1, -0.1)
    finally:
        transport.close()


def test_zmq_transport_recovers_from_interrupt_before_send(fake_server):
    """If the abort landed before the request went out, recovery rebuilds the
    socket instead of dying on EFSM."""
    transport = ZMQTransport("127.0.0.1", fake_server)
    try:
        transport._awaiting_reply = True  # flag set, nothing actually sent
        reply = transport.send({"type": "get_stage_pos"})
        assert reply["reply_data"] == (1e-6, 2e-6, 3e-6, 0.1, -0.1)
    finally:
        transport.close()


def test_zmq_transport_recovers_when_server_still_busy():
    """If the server is still processing the aborted request when the next
    send() happens, the drain times out, the socket is rebuilt, and the new
    request is served after the server finishes."""
    handlers = {
        "slow": lambda msg: time.sleep(0.6) or "done",
        "get_stage_pos": lambda msg: (1e-6, 2e-6, 3e-6, 0.1, -0.1),
    }
    port = _free_port()
    stop = threading.Event()
    thread = threading.Thread(
        target=_fake_server_loop, args=(port, handlers, stop), daemon=True
    )
    thread.start()
    time.sleep(0.05)
    transport = ZMQTransport("127.0.0.1", port, recover_timeout_ms=100)
    try:
        transport._awaiting_reply = True
        transport._socket.send(pickle.dumps({"type": "slow"}))
        # Server sleeps 0.6 s; drain (100 ms) must give up and rebuild.
        reply = transport.send({"type": "get_stage_pos"})
        assert reply["reply_data"] == (1e-6, 2e-6, 3e-6, 0.1, -0.1)
    finally:
        transport.close()
        stop.set()
        thread.join(timeout=2.0)


def test_zmq_transport_times_out_with_no_server():
    """Connecting to a port nobody is listening on must raise ConnectionError
    instead of hanging."""
    port = _free_port()  # bound + freed; nobody is listening now
    with pytest.raises(ConnectionError):
        ZMQTransport("127.0.0.1", port, connect_timeout_ms=200)
