import { useSyncExternalStore } from 'react';

/**
 * The single client-side store. Every panel is a pure consumer of the event
 * stream: `ws.ts` is the only writer, components only read through
 * `useAppState()`. No per-panel fetching, no state library.
 */

export type TypedArray = Uint8Array | Uint16Array | Int32Array | Float32Array | Float64Array;

export interface FrameMeta {
  frameId: number;
  ts: number;
  dtype: string;
  shape: [number, number];
  pixelSizeM: number | null;
  unit: string;
  dwellUs: number | null;
  magKx: number | null;
  title: string | null;
  info: string | null;
  source: string;
  /** Companion arrival time, epoch seconds — companion clock, display only. */
  receivedAt: number;
  /**
   * Browser arrival time, epoch seconds, stamped by `setFrame`.
   *
   * Every age we show the operator is measured from this, never from `ts` or
   * `receivedAt`: those come from other machines, and a kernel clock running a
   * few minutes ahead would otherwise keep a frozen frame looking fresh for
   * exactly as long as the skew. One clock, ours, for anything safety-bearing.
   */
  localArrivedAt: number;
}

export interface Frame {
  meta: FrameMeta;
  data: TypedArray;
}

/** A frame as decoded off the wire: everything but the local arrival stamp. */
export interface IncomingFrame {
  meta: Omit<FrameMeta, 'localArrivedAt'>;
  data: TypedArray;
}

export interface Stage {
  x: number;
  y: number;
  z: number;
  alpha: number;
  beta: number;
}

export interface AppState {
  /** browser <-> companion WebSocket */
  connection: 'connecting' | 'open' | 'closed';
  /** kernel publisher, as reported by the companion */
  publisher: 'unknown' | 'connected' | 'disconnected';
  /** rolling estimate from frame arrivals, null until 2 frames */
  fps: number | null;
  frame: Frame | null;
  stage: Stage | null;
  stageTs: number | null;
}

const INITIAL: AppState = {
  connection: 'connecting',
  publisher: 'unknown',
  fps: null,
  frame: null,
  stage: null,
  stageTs: null,
};

let state: AppState = INITIAL;
const listeners = new Set<() => void>();

function emit(): void {
  for (const cb of listeners) cb();
}

function set(patch: Partial<AppState>): void {
  state = { ...state, ...patch };
  emit();
}

export const store = {
  get(): AppState {
    return state;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

export function useAppState(): AppState {
  return useSyncExternalStore(store.subscribe, store.get, store.get);
}

/* --------------------------------------------------------------- writers --- */

/** Local arrival times (epoch seconds) of the most recent frames, oldest first. */
const FPS_WINDOW = 5;
let arrivals: number[] = [];

function estimateFps(arrivedAt: number): number | null {
  arrivals.push(arrivedAt);
  // Keep at most FPS_WINDOW intervals, i.e. FPS_WINDOW + 1 samples.
  if (arrivals.length > FPS_WINDOW + 1) arrivals = arrivals.slice(-(FPS_WINDOW + 1));
  if (arrivals.length < 2) return null;
  const span = arrivals[arrivals.length - 1] - arrivals[0];
  const intervals = arrivals.length - 1;
  if (!(span > 0)) return null;
  return intervals / span;
}

export function setConnection(connection: AppState['connection']): void {
  if (connection !== 'open') {
    // A dropped socket invalidates the rate estimate; the last frame stays
    // visible and ages normally, but we must not claim a live frame rate.
    arrivals = [];
    set({ connection, fps: null });
    return;
  }
  set({ connection });
}

export function setPublisher(publisher: AppState['publisher']): void {
  if (publisher !== 'connected') {
    arrivals = [];
    set({ publisher, fps: null });
    return;
  }
  set({ publisher });
}

export function setFrame(frame: IncomingFrame): void {
  const localArrivedAt = Date.now() / 1000;
  const stamped: Frame = { data: frame.data, meta: { ...frame.meta, localArrivedAt } };
  set({ frame: stamped, fps: estimateFps(localArrivedAt) });
}

export function setStage(stage: Stage, ts: number): void {
  set({ stage, stageTs: ts });
}
