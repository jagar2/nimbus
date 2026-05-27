from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """The wire between a microscope client and its server.

    Implementations send a primitive message dict and return a primitive reply
    dict of shape ``{"reply_message": str, "reply_data": Any}``. The reply is
    parsed into typed dataclasses by ``TFSMicroscopeBase``.
    """

    def send(self, message: dict[str, Any]) -> dict[str, Any]: ...


class InProcessTransport:
    """In-process transport. Dispatches each message type to a Python callable.

    Used by ``MockMicroscope`` tests and by anything that wants to drive a
    ``TFSMicroscopeBase`` without standing up a real server.
    """

    def __init__(self, handlers: dict[str, Callable[[dict[str, Any]], Any]]):
        self._handlers = handlers

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        msg_type = message.get("type")
        if msg_type not in self._handlers:
            raise KeyError(f"No handler for message type {msg_type!r}")
        reply_data = self._handlers[msg_type](message)
        return {"reply_message": "ok", "reply_data": reply_data}


class ZMQTransport:
    """Placeholder for the real ZMQ transport. Wiring lands in PR 2."""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("ZMQTransport implementation lands in PR 2")
