/**
 * The segmentation sidecar client.
 *
 * SAM2 runs in its own process on port 8643, in its own virtualenv, on the same
 * machine as the browser's companion. It is deliberately *not* part of the
 * companion: it needs torch and a GPU, it is slow to start, and nothing about
 * the console may depend on it being there. Hence the shape of this module —
 * the feature probes for the sidecar, and if there is no answer it does not
 * appear at all rather than appearing broken.
 *
 * Nothing here touches the microscope. Points, masks and prompts are entirely a
 * property of the frame the operator is looking at; no result of a segmentation
 * ever becomes a command on its own.
 *
 * Coordinates are always SOURCE pixels — the detector's own grid, the same
 * space the returned polygons live in — so zooming or panning the viewport
 * cannot move a prompt point relative to the sample.
 */

import { useSyncExternalStore } from 'react';
import type { Frame } from './store';

/** A prompt. `label` 1 means "inside the thing I want", 0 means "not that". */
export interface PromptPoint {
  x: number;
  y: number;
  label: 0 | 1;
}

export interface Mask {
  score: number;
  areaPx: number;
  /** [x0, y0, x1, y1] in source pixels */
  bbox: [number, number, number, number];
  centroid: [number, number];
  polygon: [number, number][];
}

export const MAX_POINTS = 5;

/** The sidecar is a localhost tool: same host as the page, its own port. */
const SIDECAR = `http://${location.hostname}:8643`;

/** Long enough for a cold first inference, short enough to notice a hang. */
const RUN_TIMEOUT_MS = 20000;
/** The probe only has to answer, not think. */
const PROBE_TIMEOUT_MS = 2000;

interface SegmentState {
  /**
   * `null` until probed, `false` when there is no sidecar on this machine.
   * The viewport shows no segmentation UI at all in either case.
   */
  available: boolean | null;
  /** segment mode is on: clicks place prompts instead of panning */
  enabled: boolean;
  points: PromptPoint[];
  masks: Mask[];
  /** a /segment call is in flight */
  running: boolean;
  /** something to tell the operator, inline; never a toast */
  error: string | null;
  /** the frame the current masks were computed from */
  frameId: number | null;
}

const INITIAL: SegmentState = {
  available: null,
  enabled: false,
  points: [],
  masks: [],
  running: false,
  error: null,
  frameId: null,
};

let state: SegmentState = INITIAL;
const listeners = new Set<() => void>();

const segmentStore = {
  get(): SegmentState {
    return state;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

function set(patch: Partial<SegmentState>): void {
  state = { ...state, ...patch };
  for (const cb of listeners) cb();
}

export function useSegment(): SegmentState {
  return useSyncExternalStore(segmentStore.subscribe, segmentStore.get, segmentStore.get);
}

export function segmentState(): SegmentState {
  return state;
}

/* ----------------------------------------------------------------- probe --- */

let probed = false;

/**
 * Ask once whether there is a sidecar at all.
 *
 * A missing sidecar is the normal case on a machine that has never had the
 * SAM2 environment installed, so it is reported at `info` and exactly once —
 * a console full of failed health checks would train the operator to ignore it.
 */
export function probeSidecar(): void {
  if (probed) return;
  probed = true;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
  void fetch(`${SIDECAR}/healthz`, { signal: controller.signal })
    .then(async (res) => {
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const body = (await res.json()) as { ok?: unknown; device?: unknown; model?: unknown };
      if (body.ok !== true) throw new Error('sidecar not ready');
      set({ available: true });
      console.info('[nimbus] segmentation sidecar available', body.model ?? '', body.device ?? '');
    })
    .catch(() => {
      set({ available: false });
      console.info(
        `[nimbus] no segmentation sidecar on ${SIDECAR} — the Segment tool stays hidden`,
      );
    })
    .finally(() => clearTimeout(timer));
}

/* ------------------------------------------------------------- mode & pts --- */

export function toggleSegment(): void {
  if (state.available !== true) return;
  // Leaving the mode keeps the masks on screen — they are a reading of the
  // frame, and hiding them the instant you stop clicking would make the tool
  // useless for anything but looking at it once.
  set({ enabled: !state.enabled, error: null });
}

/** Ignored past `MAX_POINTS`: SAM2 gains nothing from a scattering of prompts. */
export function addPoint(x: number, y: number, label: 0 | 1): void {
  if (!state.enabled || state.points.length >= MAX_POINTS) return;
  set({ points: [...state.points, { x, y, label }], error: null });
}

export function undoPoint(): void {
  if (state.points.length === 0) return;
  set({ points: state.points.slice(0, -1) });
}

export function clearSegment(): void {
  set({ points: [], masks: [], error: null, frameId: null });
}

/* ------------------------------------------------------------------- run --- */

/**
 * Base64 of the array's own bytes, exactly as they sit in the frame we received
 * — no rescaling, no windowing, no colormap. The sidecar segments what the
 * detector measured, not what the operator's contrast settings happen to show.
 */
function base64Of(frame: Frame): string {
  const view = new Uint8Array(frame.data.buffer, frame.data.byteOffset, frame.data.byteLength);
  const CHUNK = 0x8000;
  let binary = '';
  for (let i = 0; i < view.length; i += CHUNK) {
    binary += String.fromCharCode(...view.subarray(i, i + CHUNK));
  }
  return btoa(binary);
}

function toMask(value: unknown): Mask | null {
  if (!value || typeof value !== 'object') return null;
  const m = value as Record<string, unknown>;
  const polygon = m.polygon;
  if (!Array.isArray(polygon) || polygon.length < 3) return null;

  const points: [number, number][] = [];
  for (const p of polygon) {
    if (!Array.isArray(p) || p.length < 2) continue;
    const x = Number(p[0]);
    const y = Number(p[1]);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    points.push([x, y]);
  }
  if (points.length < 3) return null;

  const bbox = Array.isArray(m.bbox) && m.bbox.length === 4 ? m.bbox.map(Number) : [0, 0, 0, 0];
  const centroid =
    Array.isArray(m.centroid) && m.centroid.length === 2 ? m.centroid.map(Number) : null;

  return {
    score: typeof m.score === 'number' ? m.score : 0,
    areaPx: typeof m.area_px === 'number' ? m.area_px : 0,
    bbox: [bbox[0], bbox[1], bbox[2], bbox[3]],
    // Fall back to the polygon's own mean rather than dropping the mask: the
    // centroid only positions a score chip.
    centroid: centroid
      ? [centroid[0], centroid[1]]
      : [
          points.reduce((a, p) => a + p[0], 0) / points.length,
          points.reduce((a, p) => a + p[1], 0) / points.length,
        ],
    polygon: points,
  };
}

/**
 * Segment the frame currently on screen.
 *
 * The frame is passed in rather than read from the store so that the masks can
 * be tied to the exact frame they were computed from: a live view can deliver a
 * new frame while the sidecar is thinking, and polygons drawn over a *different*
 * frame than the one they describe would be a quietly wrong picture of the
 * sample.
 */
export async function runSegment(frame: Frame): Promise<void> {
  if (state.available !== true || state.running) return;
  if (state.points.length === 0) {
    set({ error: 'click a point on the image first' });
    return;
  }

  const [h, w] = frame.meta.shape;
  set({ running: true, error: null });

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), RUN_TIMEOUT_MS);
  try {
    const res = await fetch(`${SIDECAR}/segment`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        w,
        h,
        dtype: frame.meta.dtype,
        data_b64: base64Of(frame),
        mode: 'points',
        points: state.points.map((p) => [p.x, p.y]),
        labels: state.points.map((p) => p.label),
      }),
      signal: controller.signal,
    });
    if (!res.ok) {
      set({ running: false, error: `sidecar refused the frame (HTTP ${res.status})` });
      return;
    }
    const body = (await res.json()) as { masks?: unknown };
    const masks: Mask[] = [];
    if (Array.isArray(body.masks)) {
      for (const raw of body.masks) {
        const mask = toMask(raw);
        if (mask) masks.push(mask);
      }
    }
    set({
      running: false,
      masks,
      frameId: frame.meta.frameId,
      error: masks.length === 0 ? 'no mask found for those points' : null,
    });
  } catch {
    // A sidecar that has gone away mid-session is treated exactly like one that
    // was never there: the tool disappears rather than sitting there failing.
    set({
      running: false,
      available: false,
      enabled: false,
      error: null,
    });
    console.info(`[nimbus] segmentation sidecar on ${SIDECAR} stopped answering — tool hidden`);
  } finally {
    clearTimeout(timer);
  }
}
