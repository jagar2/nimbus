import {
  setConnection,
  setFrame,
  setPublisher,
  setStage,
  type IncomingFrame,
  type TypedArray,
} from './store';

/**
 * The single WebSocket to the companion process.
 *
 * The companion outlives the Jupyter kernel, so publisher loss is routine and is
 * never treated as an error: we keep the last frame, surface the state in the top
 * bar, and re-subscribe automatically. Losing the socket itself is handled the
 * same way, with a capped exponential backoff.
 */

const RECONNECT_MIN_MS = 500;
const RECONNECT_MAX_MS = 5000;

let socket: WebSocket | null = null;
let backoffMs = RECONNECT_MIN_MS;
let retryTimer: ReturnType<typeof setTimeout> | null = null;

type Ctor = new (buffer: ArrayBuffer) => TypedArray;

const DTYPES: Record<string, { ctor: Ctor; bytes: number }> = {
  uint8: { ctor: Uint8Array, bytes: 1 },
  uint16: { ctor: Uint16Array, bytes: 2 },
  int32: { ctor: Int32Array, bytes: 4 },
  float32: { ctor: Float32Array, bytes: 4 },
  float64: { ctor: Float64Array, bytes: 8 },
};

interface RawFrameHeader {
  frame_id: number;
  ts: number;
  dtype: string;
  shape: [number, number];
  pixel_size_m: number | null;
  unit: string;
  dwell_us: number | null;
  mag_kx: number | null;
  title: string | null;
  info: string | null;
  source: string;
  received_at: number;
}

function toMeta(h: RawFrameHeader): IncomingFrame['meta'] {
  return {
    frameId: h.frame_id,
    ts: h.ts,
    dtype: h.dtype,
    shape: h.shape,
    pixelSizeM: h.pixel_size_m ?? null,
    unit: h.unit,
    dwellUs: h.dwell_us ?? null,
    magKx: h.mag_kx ?? null,
    title: h.title ?? null,
    info: h.info ?? null,
    source: h.source,
    receivedAt: h.received_at,
  };
}

/**
 * Binary frame layout: 4-byte little-endian header length, UTF-8 JSON header,
 * then the array's raw C-contiguous bytes.
 */
function decodeFrame(buf: ArrayBuffer): IncomingFrame | null {
  if (buf.byteLength < 4) return null;
  const headerLen = new DataView(buf).getUint32(0, true);
  const bodyStart = 4 + headerLen;
  if (bodyStart > buf.byteLength) return null;

  const headerText = new TextDecoder().decode(new Uint8Array(buf, 4, headerLen));
  const header = JSON.parse(headerText) as RawFrameHeader;

  const spec = DTYPES[header.dtype];
  if (!spec) {
    console.warn('[nimbus] unsupported frame dtype', header.dtype);
    return null;
  }

  const h = Array.isArray(header.shape) ? Number(header.shape[0]) : NaN;
  const w = Array.isArray(header.shape) ? Number(header.shape[1]) : NaN;
  if (!Number.isSafeInteger(h) || !Number.isSafeInteger(w) || h <= 0 || w <= 0) {
    console.warn('[nimbus] invalid frame shape', header.shape);
    return null;
  }

  // The header is variable length, so the array bytes are almost never aligned
  // to the element size. Copy the tail into its own buffer rather than gamble.
  const body = buf.slice(bodyStart);
  const expected = h * w * spec.bytes;
  if (body.byteLength !== expected) {
    console.warn('[nimbus] frame body length mismatch', body.byteLength, 'expected', expected);
    return null;
  }

  const data = new spec.ctor(body);
  return { meta: toMeta(header), data };
}

interface TextMessage {
  type: string;
  [key: string]: unknown;
}

function handleText(raw: string): void {
  let msg: TextMessage;
  try {
    msg = JSON.parse(raw) as TextMessage;
  } catch {
    console.warn('[nimbus] unparseable text message');
    return;
  }

  switch (msg.type) {
    case 'hello':
      // { type: 'hello', mode: 'mirror' } — only mirror mode exists in v1.
      break;
    case 'publisher': {
      const status = msg.status as string | undefined;
      setPublisher(status === 'connected' ? 'connected' : 'disconnected');
      break;
    }
    case 'state': {
      if ((msg.kind as string | undefined) === 'stage' && msg.stage) {
        const s = msg.stage as Record<string, number>;
        setStage(
          { x: s.x, y: s.y, z: s.z, alpha: s.alpha, beta: s.beta },
          typeof msg.ts === 'number' ? msg.ts : Date.now() / 1000,
        );
      }
      break;
    }
    default:
      break;
  }
}

function scheduleReconnect(): void {
  if (retryTimer !== null) return;
  const delay = backoffMs;
  backoffMs = Math.min(backoffMs * 2, RECONNECT_MAX_MS);
  retryTimer = setTimeout(() => {
    retryTimer = null;
    open();
  }, delay);
}

function open(): void {
  if (retryTimer !== null) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }

  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = `${proto}//${location.host}/ws`;

  setConnection('connecting');
  let ws: WebSocket;
  try {
    ws = new WebSocket(url);
  } catch {
    setConnection('closed');
    scheduleReconnect();
    return;
  }
  ws.binaryType = 'arraybuffer';
  socket = ws;

  // Only treat the connection as healthy (and reset the backoff) once it has
  // stayed open for a moment — an accept-then-drop server otherwise gets
  // hammered at the minimum interval forever.
  let stableTimer: ReturnType<typeof setTimeout> | null = null;

  ws.onopen = () => {
    setConnection('open');
    stableTimer = setTimeout(() => {
      backoffMs = RECONNECT_MIN_MS;
    }, 3000);
  };

  ws.onmessage = (ev: MessageEvent) => {
    if (typeof ev.data === 'string') {
      handleText(ev.data);
      return;
    }
    if (ev.data instanceof ArrayBuffer) {
      try {
        const frame = decodeFrame(ev.data);
        if (frame) setFrame(frame);
      } catch (err) {
        console.warn('[nimbus] failed to decode frame', err);
      }
    }
  };

  ws.onerror = () => {
    // `close` always follows; reconnect is handled there.
  };

  ws.onclose = () => {
    if (stableTimer !== null) clearTimeout(stableTimer);
    if (socket !== ws) return; // a replacement socket already took over
    socket = null;
    setConnection('closed');
    setPublisher('unknown');
    scheduleReconnect();
  };
}

/** Idempotent: opens the socket once and keeps it open for the page's lifetime. */
export function connect(): void {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  open();
}
