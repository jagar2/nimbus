from __future__ import annotations

import pickle
from typing import Any

import zmq


class ZMQTransport:
    """ZMQ REQ-socket transport, paired with a per-instrument TFS server
    (``themis_server.py`` etc.) on the microscope PC.

    Wire format: pickled dict ``{"type": str, ...kwargs}`` request,
    pickled dict ``{"reply_message": str, "reply_data": Any}`` reply.

    Pickle is retained for now to match the existing server protocol; a
    schema-based replacement (msgpack + versioned envelope) is on the
    sprintboard as deferred work.
    """

    def __init__(
        self,
        host: str,
        port: int,
        connect_timeout_ms: int = 2_000,
        send_timeout_ms: int = -1,
    ):
        self.host = host
        self.port = port
        self._context = zmq.Context.instance()
        self._socket = self._context.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.connect(f"tcp://{host}:{port}")
        self._connect_timeout_ms = connect_timeout_ms
        self._send_timeout_ms = send_timeout_ms
        self._ping()
        self._socket.setsockopt(zmq.RCVTIMEO, send_timeout_ms)

    def _ping(self) -> None:
        """Verify the server is reachable. Raises ConnectionError on timeout."""
        self._socket.setsockopt(zmq.RCVTIMEO, self._connect_timeout_ms)
        self._socket.send(pickle.dumps({"type": "ping"}))
        try:
            reply = pickle.loads(self._socket.recv())
        except zmq.error.Again as exc:
            raise ConnectionError(
                f"No reply from server at {self.host}:{self.port} within "
                f"{self._connect_timeout_ms} ms — is the server running?"
            ) from exc
        if reply.get("reply_message") != "pinged":
            raise ConnectionError(
                f"Unexpected ping reply from {self.host}:{self.port}: {reply!r}"
            )

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        self._socket.send(pickle.dumps(message))
        return pickle.loads(self._socket.recv())

    def close(self) -> None:
        self._socket.close(linger=0)

    def __enter__(self) -> "ZMQTransport":
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
