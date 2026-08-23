"""The client must raise (not silently return None) when the server reports an
error — otherwise the None surfaces far from the cause, e.g. StagePosition(*None)."""
from __future__ import annotations

import pytest

from nimbus.microscopes.tfs.base import TFSMicroscopeBase


class _FakeTransport:
    def __init__(self, reply):
        self._reply = reply
        self.sent = None

    def send(self, message):
        self.sent = message
        return self._reply


def test_call_raises_on_server_error():
    mic = TFSMicroscopeBase(_FakeTransport(
        {"reply_message": "error: RuntimeError('Axis A is not idle')", "reply_data": None}
    ))
    with pytest.raises(RuntimeError, match="instrument server rejected 'get_stage_pos'"):
        mic.get_stage_position()


def test_call_raises_on_unknown_instruction():
    mic = TFSMicroscopeBase(_FakeTransport(
        {"reply_message": "Unknown instruction: BeamShift", "reply_data": None}
    ))
    with pytest.raises(RuntimeError, match="Unknown instruction"):
        mic._call("BeamShift", new_shift=None)


def test_call_passes_through_ok():
    mic = TFSMicroscopeBase(_FakeTransport(
        {"reply_message": "ok", "reply_data": (1.0, 2.0, 3.0, 0.1, 0.0)}
    ))
    pos = mic.get_stage_position()
    assert pos.x == 1.0 and pos.alpha == 0.1
