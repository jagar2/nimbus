"""The companion process: ZMQ SUB in, WebSocket out.

This is the long-lived half of the pair. It **binds** the frame port and stays
up across kernel restarts, so a notebook can die and reconnect without the
browser tab noticing anything worse than a ``publisher: disconnected`` badge.

Two things it deliberately does not do:

* **No commands.** There is no route that touches the microscope. The kernel
  owns the REQ socket and all instrument state; a web page that could also
  drive the scope would be a second, unsynchronised operator.
* **No history.** Exactly one frame and one stage state are cached — the latest.
  This is a live view, not a data store; frames are on disk (or in the kernel)
  already, and buffering megabytes of pixels for a browser that may never
  reconnect is how a viewer turns into an OOM.

Fan-out to browsers goes through a bounded outbox per client, drained by one
task per client. The ZMQ pump only ever *enqueues*, so a tab that has stopped
reading — a backgrounded laptop, a paused debugger — cannot hold the pump and
starve every other tab. Its outbox overflows and sheds frames instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

import zmq
import zmq.asyncio

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

DEFAULT_FRAMES_ADDRESS = "tcp://127.0.0.1:8642"

# No message at all from the kernel for this long ⇒ report the publisher gone.
# A hard-killed kernel never gets to send ``bye``, so silence is the only
# evidence the browser will ever get.
DEFAULT_PUBLISHER_TIMEOUT = 15.0

# Payload sizes the browser can unpack, and the only dtypes we forward.
ITEMSIZE = {"uint8": 1, "uint16": 2, "int32": 4, "float32": 4, "float64": 8}

log = logging.getLogger("nimbus.companion")


def pack_frame_message(header: dict[str, Any], array_bytes: bytes) -> bytes:
    """Pack one binary WebSocket frame message.

    Layout: little-endian ``uint32`` header length, then the UTF-8 JSON header,
    then the array bytes verbatim. Pure function so the framing is testable
    without standing up a server.
    """
    blob = json.dumps(header, allow_nan=False).encode("utf-8")
    return struct.pack("<I", len(blob)) + blob + array_bytes


def default_static_dir() -> Path:
    """``web-app/dist`` at the repo root, resolved from this file's location
    (src/nimbus/companion/server.py -> repo root is three parents up)."""
    return Path(__file__).resolve().parents[3] / "web-app" / "dist"


_NOT_BUILT_HTML = """<!doctype html>
<title>NIMBUS Companion</title>
<style>
 body{font:16px/1.6 system-ui,sans-serif;margin:6rem auto;max-width:40rem;padding:0 1.5rem}
 code{background:#eee;padding:.15em .4em;border-radius:3px}
 pre{background:#eee;padding:1rem;border-radius:6px;overflow-x:auto}
</style>
<h1>NIMBUS Companion</h1>
<p>The server is running, but the web app has not been built.</p>
<pre>cd web-app
npm install
npm run build</pre>
<p>Then reload this page. The WebSocket endpoint is live regardless, at
<code>/ws</code>.</p>
"""


class _Client:
    """One browser: a bounded outbox and the task that drains it.

    Producers call :meth:`send`, which never blocks and never awaits. When the
    outbox is full the *oldest queued frame* is shed first: a stale frame is
    worthless to a live view, while dropping a status or stage message would
    leave the browser displaying a lie.
    """

    MAX_QUEUED = 4

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self._out: deque[tuple[str, Any]] = deque()
        self._wake = asyncio.Event()
        self._stopped = False
        self.dropped = 0

    def send(self, kind: str, payload: Any) -> None:
        if self._stopped:
            return
        self._out.append((kind, payload))
        while len(self._out) > self.MAX_QUEUED:
            self.dropped += 1
            # Never shed the message just appended — it is the freshest thing
            # in the queue and the whole point of dropping the others.
            for i in range(len(self._out) - 1):
                if self._out[i][0] == "bytes":
                    del self._out[i]
                    break
            else:
                self._out.popleft()
        self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._out.clear()
        self._wake.set()

    async def run(self) -> None:
        """Drain the outbox until the socket dies. Any send error ends the
        task, which is what tears the client down."""
        while not self._stopped:
            if not self._out:
                self._wake.clear()
                if not self._out:
                    await self._wake.wait()
                continue
            kind, payload = self._out.popleft()
            if kind == "text":
                await self.ws.send_text(payload)
            else:
                await self.ws.send_bytes(payload)


async def _park(ws: WebSocket) -> None:
    """Nothing is expected from the browser; this read exists only to notice
    that the client went away."""
    with contextlib.suppress(WebSocketDisconnect):
        while True:
            await ws.receive_text()


class _Hub:
    """Latest-frame cache plus the set of connected browsers."""

    def __init__(self) -> None:
        self.clients: set[_Client] = set()
        self.last_frame: Optional[tuple[dict[str, Any], bytes]] = None
        self.last_state: Optional[dict[str, Any]] = None
        self.publisher_status = "disconnected"
        self.publisher_source: Optional[str] = None
        self.last_message_at = time.monotonic()
        self.bad_frames = 0  # consecutive rejects, so we log per burst

    def publisher_message(self) -> dict[str, Any]:
        return {
            "type": "publisher",
            "status": self.publisher_status,
            "source": self.publisher_source,
        }

    def broadcast_text(self, payload: dict[str, Any]) -> None:
        try:
            blob = json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError):
            log.warning("companion dropped an unencodable message: %r", payload)
            return
        for client in list(self.clients):
            client.send("text", blob)

    def broadcast_bytes(self, data: bytes) -> None:
        for client in list(self.clients):
            client.send("bytes", data)

    def initial_burst(self, client: _Client) -> None:
        """Queue identity, publisher status and the cached state/frame.

        Queued *before* the client joins :attr:`clients`, so ordering against
        live traffic is guaranteed by the single sender task rather than by
        luck.
        """
        client.send("text", json.dumps({"type": "hello", "mode": "mirror"}))
        client.send("text", json.dumps(self.publisher_message()))
        if self.last_state is not None:
            with contextlib.suppress(TypeError, ValueError):
                client.send("text", json.dumps(self.last_state, allow_nan=False))
        if self.last_frame is not None:
            header, blob = self.last_frame
            client.send("bytes", pack_frame_message(header, blob))


def validate_frame(meta: Any, payload: bytes) -> Optional[str]:
    """Return why this frame is unusable, or ``None`` if it checks out.

    A publisher is another process and may be an old build, a half-written
    experiment, or garbage; anything cached here is served to every browser
    that connects afterwards, so a frame whose header disagrees with its
    payload must never reach the cache.
    """
    if not isinstance(meta, dict):
        return "meta is not an object"
    dtype = meta.get("dtype")
    if dtype not in ITEMSIZE:
        return f"dtype {dtype!r} not supported"
    shape = meta.get("shape")
    if not isinstance(shape, list) or len(shape) != 2:
        return f"shape {shape!r} is not [height, width]"
    if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0
               for n in shape):
        return f"shape {shape!r} is not two positive ints"
    expected = shape[0] * shape[1] * ITEMSIZE[dtype]
    if len(payload) != expected:
        return f"payload is {len(payload)} bytes, header implies {expected}"
    for key in ("frame_id", "ts"):
        value = meta.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return f"{key} {value!r} is not numeric"
    try:
        # The header is re-encoded for the browser, whose JSON.parse rejects
        # NaN/Infinity — catch that here rather than at fan-out time.
        json.dumps(meta, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return f"meta is not strict JSON ({exc})"
    return None


async def _zmq_pump(
    app: FastAPI, sock: zmq.asyncio.Socket, publisher_timeout: float
) -> None:
    """Receive kernel messages forever, cache them, fan them out.

    The socket arrives already bound (see :func:`create_app`) so a port clash
    fails startup instead of leaving a healthy HTTP server with dead ingestion.
    Polls rather than blocking on ``recv`` so silence is observable.
    """
    hub: _Hub = app.state.hub
    poll_ms = max(50, min(500, int(publisher_timeout * 1000 / 3)))
    try:
        while True:
            if await sock.poll(timeout=poll_ms):
                parts = await sock.recv_multipart()
                hub.last_message_at = time.monotonic()
                try:
                    _handle(hub, parts)
                except Exception:  # noqa: BLE001 — malformed message, not fatal
                    log.debug("companion dropped a malformed message", exc_info=True)
                continue
            if (
                hub.publisher_status == "connected"
                and time.monotonic() - hub.last_message_at > publisher_timeout
            ):
                # A kernel killed with -9 never sends ``bye``; silence is the
                # only signal that the badge is stale.
                hub.publisher_status = "disconnected"
                hub.broadcast_text(hub.publisher_message())
    except asyncio.CancelledError:
        raise  # ordinary shutdown; nothing to report
    except Exception:  # noqa: BLE001
        log.exception("companion frame pump stopped; frame ingestion is dead")


def _note_publisher_alive(hub: _Hub, source: Optional[str]) -> None:
    """Data implies a live publisher. ZMQ PUB drops anything sent before a
    subscriber's handshake completes, so the ``hello`` that follows a kernel
    restart is routinely lost — inferring liveness from the first frame keeps
    the browser badge honest."""
    if hub.publisher_status != "connected":
        hub.publisher_status = "connected"
        hub.publisher_source = source
        hub.broadcast_text(hub.publisher_message())


def _handle(hub: _Hub, parts: list[bytes]) -> None:
    topic = parts[0]
    if topic == b"frame" and len(parts) >= 3:
        meta = json.loads(parts[1].decode("utf-8"))
        reason = validate_frame(meta, parts[2])
        if reason is not None:
            hub.bad_frames += 1
            if hub.bad_frames == 1:  # once per burst, not once per frame
                log.warning("companion rejected a frame: %s", reason)
            return
        hub.bad_frames = 0
        header = dict(meta)
        header["type"] = "frame"
        header["received_at"] = time.time()
        hub.last_frame = (header, parts[2])
        _note_publisher_alive(hub, meta.get("source"))
        hub.broadcast_bytes(pack_frame_message(header, parts[2]))
    elif topic == b"state" and len(parts) >= 2:
        state = json.loads(parts[1].decode("utf-8"))
        if not isinstance(state, dict):
            return
        state["type"] = "state"
        hub.last_state = state
        _note_publisher_alive(hub, hub.publisher_source)
        hub.broadcast_text(state)
    elif topic == b"hello" and len(parts) >= 2:
        info = json.loads(parts[1].decode("utf-8"))
        hub.publisher_status = "connected"
        hub.publisher_source = info.get("source") if isinstance(info, dict) else None
        hub.broadcast_text(hub.publisher_message())
    elif topic == b"bye":
        hub.publisher_status = "disconnected"
        hub.broadcast_text(hub.publisher_message())


def create_app(
    frames_address: str = DEFAULT_FRAMES_ADDRESS,
    static_dir: Optional[str | Path] = None,
    publisher_timeout: float = DEFAULT_PUBLISHER_TIMEOUT,
) -> FastAPI:
    """Build the companion ASGI app.

    ``frames_address`` is **bound** (not connected) — see the module docstring
    — during startup, so a port clash kills the process instead of serving a
    healthy-looking page that will never show a frame. ``static_dir`` defaults
    to the repo's ``web-app/dist``; if it is missing the root route explains
    how to build it rather than 404-ing. ``publisher_timeout`` is how long the
    kernel may stay silent before the browser is told it is gone.
    """
    static_path = Path(static_dir) if static_dir is not None else default_static_dir()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.hub = _Hub()
        ctx = zmq.asyncio.Context.instance()
        sock = ctx.socket(zmq.SUB)
        sock.setsockopt(zmq.RCVHWM, 8)
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.SUBSCRIBE, b"")
        try:
            sock.bind(frames_address)
        except zmq.ZMQError as exc:
            sock.close(linger=0)
            raise RuntimeError(
                f"companion cannot bind the frame port {frames_address}: {exc}. "
                "Another companion is probably already running — stop it, or "
                "start this one with a different --frames-port."
            ) from exc
        app.state.zmq_socket = sock
        task = asyncio.create_task(_zmq_pump(app, sock, publisher_timeout))
        app.state.pump = task
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            sock.close(linger=0)

    app = FastAPI(title="NIMBUS Companion", lifespan=lifespan)
    app.state.hub = _Hub()  # so the app is usable before/without lifespan
    app.state.frames_address = frames_address
    app.state.static_dir = static_path

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:  # noqa: ANN202
        hub: _Hub = app.state.hub
        await ws.accept()
        client = _Client(ws)
        # Burst first, register second: the sender task sees hello, status,
        # cached state and cached frame ahead of any live traffic, so the
        # browser can never be handed a frame before it has been told who is
        # publishing it.
        hub.initial_burst(client)
        hub.clients.add(client)

        sender = asyncio.create_task(client.run())
        reader = asyncio.create_task(_park(ws))
        try:
            # Either side finishing means this client is done: a send error is
            # as terminal as a disconnect.
            await asyncio.wait({sender, reader}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            hub.clients.discard(client)
            client.stop()
            for task in (sender, reader):
                task.cancel()
            for task in (sender, reader):
                with contextlib.suppress(BaseException):
                    await task

    if static_path.is_dir():
        app.mount("/", StaticFiles(directory=str(static_path), html=True), name="app")
    else:

        @app.get("/", response_class=HTMLResponse)
        async def index() -> str:  # noqa: ANN202
            return _NOT_BUILT_HTML

    return app
