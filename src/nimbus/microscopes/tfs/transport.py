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
        recover_timeout_ms: int = 1_000,
    ):
        self.host = host
        self.port = port
        self._context = zmq.Context.instance()
        self._socket = self._context.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.connect(f"tcp://{host}:{port}")
        self._connect_timeout_ms = connect_timeout_ms
        self._send_timeout_ms = send_timeout_ms
        self._recover_timeout_ms = recover_timeout_ms
        self._awaiting_reply = False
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
        if self._awaiting_reply:
            self._recover()
        self._awaiting_reply = True
        self._socket.send(pickle.dumps(message))
        reply = pickle.loads(self._socket.recv())
        self._awaiting_reply = False
        return reply

    def _recover(self) -> None:
        """Restore the strict REQ send→recv sequence after an aborted call.

        A KeyboardInterrupt landing inside the blocking ``recv()`` (the
        documented way to stop ``live_view``) leaves the REQ state machine
        owing a recv; without recovery every later call raises EFSM
        ("Operation cannot be accomplished in current state"). Drain the
        orphaned reply if it has already arrived; otherwise rebuild the
        socket — the REP server drops replies to vanished peers and keeps
        serving, so a fresh socket can simply send the next request.
        """
        self._socket.setsockopt(zmq.RCVTIMEO, self._recover_timeout_ms)
        try:
            self._socket.recv()  # discard the orphaned reply
        except zmq.error.ZMQError:
            # Again: reply not ready (server still processing) — or EFSM:
            # the abort landed before the request went out. Rebuild either way.
            self._reset_socket()
        else:
            self._socket.setsockopt(zmq.RCVTIMEO, self._send_timeout_ms)
        self._awaiting_reply = False

    def _reset_socket(self) -> None:
        self._socket.close(linger=0)
        self._socket = self._context.socket(zmq.REQ)
        self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.RCVTIMEO, self._send_timeout_ms)
        self._socket.connect(f"tcp://{self.host}:{self.port}")

    def close(self) -> None:
        self._socket.close(linger=0)

    def __enter__(self) -> "ZMQTransport":
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
