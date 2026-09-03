from __future__ import annotations

import getpass
import os
import pickle
import socket
import uuid
from typing import Any

import zmq


class InstrumentBusyError(RuntimeError):
    """Someone else owns the instrument.

    Its own type so a caller can distinguish "wait for a colleague" from a
    genuine fault — the first is a scheduling problem, the second is not.
    """


# A *static* identity, when set: the run lock treats re-acquisition by the
# same client_id as a lease renewal, so a restarted kernel carrying the same
# NIMBUS_CLIENT_ID walks back into its own lock instead of being refused by
# its dead predecessor for the rest of the lease. The cost is deliberate and
# on the operator: two live processes sharing the id share the lock, so set
# it per session (the on-scope notebook does), not machine-wide.
CLIENT_ID_ENV_VAR = "NIMBUS_CLIENT_ID"


def _default_client_id() -> str:
    """Identify this process to the instrument server.

    Carries who and where as well as a unique token, because the useful part
    of a refusal message is not "client a3f9 holds it" but "tara on
    analysis-pc holds it". ``NIMBUS_CLIENT_ID`` overrides all of it (see
    above); stripped rather than verbatim, because an invisible trailing
    space would mint what looks like the same id but never matches the lock.
    """
    override = os.environ.get(CLIENT_ID_ENV_VAR, "").strip()
    if override:
        return override
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - unusual environments
        user = "unknown"
    return f"{user}@{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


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
        client_id: str | None = None,
    ):
        self.host = host
        self.port = port
        # Identity travels with every message. ``zmq.REP`` fair-queues requests
        # from all peers, so without it the server cannot tell two clients
        # apart and their requests interleave into one another's runs.
        self.client_id = client_id or _default_client_id()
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
        # Protocol 4 is the newest every supported Python can read. PyJEM
        # documents 3.5-3.12, and leaving the default would emit protocol 5
        # from a modern client that an older server cannot load.
        payload = {"client_id": self.client_id, **message}
        self._awaiting_reply = True
        self._socket.send(pickle.dumps(payload, protocol=4))
        reply = pickle.loads(self._socket.recv())
        self._awaiting_reply = False
        message_text = reply.get("reply_message", "")
        if isinstance(message_text, str) and message_text.startswith("error: LockError"):
            raise InstrumentBusyError(message_text[len("error: ") :])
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

    def release(self) -> None:
        """Give up ownership of the instrument, if we hold it.

        Best-effort: a server that predates the lock answers "unknown
        instruction", and a socket already gone cannot be told anything. Either
        way the lease expires on its own, so failing here must not stop a
        client shutting down.
        """
        try:
            self.send({"type": "release_lock"})
        except Exception:
            pass

    def close(self) -> None:
        self.release()
        self._socket.close(linger=0)

    def __enter__(self) -> "ZMQTransport":
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
