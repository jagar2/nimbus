/**
 * Display windowing state: black/white points, gamma, colormap, lock.
 *
 * This is purely client-side — changing it costs no dose and never talks to the
 * microscope. Same tiny store pattern as `store.ts` so components can subscribe
 * with `useSyncExternalStore`.
 */

import { useSyncExternalStore } from 'react';
import type { FrameMeta, TypedArray } from './store';
import type { ColormapName } from './viewport/colormaps';
import { percentiles } from './viewport/render';

export interface Windowing {
  black: number;
  white: number;
  gamma: number; // 0.25 - 4, default 1
  colormap: ColormapName;
  locked: boolean; // locked = keep this window across frames
}

export const GAMMA_MIN = 0.25;
export const GAMMA_MAX = 4;

/** Percentile pair used by auto-windowing. */
export const AUTO_LOW = 0.005;
export const AUTO_HIGH = 0.995;

let state: Windowing = {
  black: 0,
  white: 1,
  gamma: 1,
  colormap: 'grayscale',
  locked: false,
};

/**
 * Identity of a frame for once-per-frame work.
 *
 * The publisher's frame id restarts at 1 with every kernel, so keying on it
 * would leave a fresh session's first frames wearing the previous session's
 * window. Local arrival time is unique per frame for the life of the page.
 */
export function frameKey(meta: FrameMeta): number {
  return meta.localArrivedAt;
}

/** Frame this window was last auto-computed for; keeps auto to once per frame. */
let autoKey: number | null = null;

/** Walked once per auto-window so the percentile sample is not always in phase. */
let samplePhase = 0;

/**
 * Smallest window the renderer can divide by safely, scaled to where the
 * operator is working: black and white must never meet or cross.
 */
function minSpan(a: number, b: number): number {
  const magnitude = Math.max(Math.abs(a), Math.abs(b), 1);
  return magnitude * 1e-6;
}

const listeners = new Set<() => void>();

function emit(): void {
  for (const cb of listeners) cb();
}

function set(next: Partial<Windowing>): void {
  state = { ...state, ...next };
  emit();
}

export const windowStore = {
  get(): Windowing {
    return state;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

export function useWindowing(): Windowing {
  return useSyncExternalStore(windowStore.subscribe, windowStore.get, windowStore.get);
}

/**
 * Move the black and/or white point, keeping white strictly above black.
 *
 * Dragging one past the other used to invert the image, which is a real display
 * mode in some viewers but an undocumented accident here — a black-on-white
 * HAADF frame reads as a completely different specimen. The endpoint being
 * moved stops at the other one instead.
 */
export function setBlackWhite(black: number, white: number): void {
  const eps = minSpan(black, white);
  if (white >= black + eps) {
    set({ black, white });
    return;
  }
  const blackMoved = black !== state.black;
  const whiteMoved = white !== state.white;
  if (blackMoved && !whiteMoved) {
    set({ black: white - eps, white });
  } else {
    set({ black, white: black + eps });
  }
}

export function setGamma(gamma: number): void {
  const clamped = Math.min(GAMMA_MAX, Math.max(GAMMA_MIN, gamma));
  set({ gamma: Number.isFinite(clamped) ? clamped : 1 });
}

export function setColormap(colormap: ColormapName): void {
  set({ colormap });
}

export function setLocked(locked: boolean): void {
  set({ locked });
}

/**
 * Set black/white to the 0.5 / 99.5 percentiles of `data`.
 * `key`, when given, is remembered so `maybeAutoWindow` runs at most once
 * per frame.
 */
export function autoWindow(data: TypedArray, key?: number): void {
  const [lo, hi] = percentiles(data, [AUTO_LOW, AUTO_HIGH], undefined, samplePhase++);
  if (key !== undefined) autoKey = key;
  if (hi > lo) {
    set({ black: lo, white: hi });
    return;
  }
  // A flat frame gives lo === hi. Centring the window on that value renders it
  // mid-scale; opening it upwards instead would paint a saturated detector
  // solid black, which looks exactly like no signal at all.
  const half = Math.max(0.5, minSpan(lo, lo));
  set({ black: lo - half, white: lo + half });
}

/** Auto-window unless the operator locked the window or this frame is done. */
export function maybeAutoWindow(data: TypedArray, key: number): void {
  if (state.locked) return;
  if (autoKey === key) return;
  autoWindow(data, key);
}

/**
 * Full range of the current frame, gamma back to 1. Colormap and lock survive.
 * `key` marks the frame as already windowed, so an unlocked reset is not undone
 * by auto-windowing on the very next render.
 */
export function resetWindow(min: number, max: number, key?: number): void {
  if (key !== undefined) autoKey = key;
  const white = max > min ? max : min + Math.max(1, minSpan(min, max));
  set({ black: min, white, gamma: 1 });
}
