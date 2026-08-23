import { useSyncExternalStore } from 'react';
import { DWELL_MAX_US, DWELL_MIN_US, currentAcquisition } from './acquisition';
import { dispatchCommand, nextClientRef } from './api';
import { acquireGateReason, canAcquireNow, canMoveNow, gateReason } from './drive';
import { store, type AppState } from './store';

export type TiltStatus = 'done' | 'aborted' | 'error';

export const ALPHA_MIN_DEG = -80;
export const ALPHA_MAX_DEG = 80;
export const STEP_MIN_DEG = 0.1;
export const STEP_MAX_DEG = 15;
export const MAX_TILTS = 401;
export const NOTE_MAX = 200;

// A guess, not a measurement: notebook runs land ~12-20 s/tilt with
// recentering + autofocus. Replace with a measured figure (or a backend
// eta, as eds_map sends) once a browser-launched series has been timed.
export const ROUGH_S_PER_TILT = 15;

// Grace bridges POST -> first "running" message (start) and POST ->
// terminal message (abort), never the series itself.
const START_GRACE_S = 120;
const ABORT_GRACE_S = 60;

export interface TiltRun {
  i: number;
  n: number;
  alphaDeg: number | null;
  runId: string | null;
  startedAt: number;
}

export interface TiltResult {
  status: TiltStatus;
  i: number;
  n: number;
  runId: string | null;
  at: number;
}

interface TomoSettings {
  alphaStartDeg: number;
  alphaEndDeg: number;
  alphaStepDeg: number;
  dwellUs: number;
  autofocus: boolean;
}

interface TomoState extends TomoSettings {
  note: string;
  expanded: boolean;
  pending: boolean;
  aborting: boolean;
  run: TiltRun | null;
  result: TiltResult | null;
}

const STORAGE_KEY = 'nimbus.tomo';

const DEFAULTS: TomoSettings = {
  alphaStartDeg: -60,
  alphaEndDeg: 60,
  alphaStepDeg: 2,
  dwellUs: currentAcquisition().dwellUs,
  autofocus: true,
};

function round3(value: number): number {
  return Math.round(value * 1000) / 1000;
}

function cleanAngle(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return round3(Math.min(ALPHA_MAX_DEG, Math.max(ALPHA_MIN_DEG, value)));
}

function cleanStep(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return round3(Math.min(STEP_MAX_DEG, Math.max(STEP_MIN_DEG, value)));
}

function cleanDwell(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return round3(Math.min(DWELL_MAX_US, Math.max(DWELL_MIN_US, value)));
}

function inRange(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max;
}

function load(): TomoSettings {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULTS;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return DEFAULTS;
    const saved = parsed as Record<string, unknown>;
    return {
      alphaStartDeg: inRange(saved.alphaStartDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)
        ? (cleanAngle(saved.alphaStartDeg) ?? DEFAULTS.alphaStartDeg)
        : DEFAULTS.alphaStartDeg,
      alphaEndDeg: inRange(saved.alphaEndDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)
        ? (cleanAngle(saved.alphaEndDeg) ?? DEFAULTS.alphaEndDeg)
        : DEFAULTS.alphaEndDeg,
      alphaStepDeg: inRange(saved.alphaStepDeg, STEP_MIN_DEG, STEP_MAX_DEG)
        ? (cleanStep(saved.alphaStepDeg) ?? DEFAULTS.alphaStepDeg)
        : DEFAULTS.alphaStepDeg,
      dwellUs: inRange(saved.dwellUs, DWELL_MIN_US, DWELL_MAX_US)
        ? (cleanDwell(saved.dwellUs) ?? DEFAULTS.dwellUs)
        : DEFAULTS.dwellUs,
      autofocus: typeof saved.autofocus === 'boolean' ? saved.autofocus : DEFAULTS.autofocus,
    };
  } catch {
    return DEFAULTS;
  }
}

function save(value: TomoState): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        alphaStartDeg: value.alphaStartDeg,
        alphaEndDeg: value.alphaEndDeg,
        alphaStepDeg: value.alphaStepDeg,
        dwellUs: value.dwellUs,
        autofocus: value.autofocus,
      }),
    );
  } catch {
    return;
  }
}

let state: TomoState = {
  ...load(),
  note: '',
  expanded: false,
  pending: false,
  aborting: false,
  run: null,
  result: null,
};

const listeners = new Set<() => void>();

const tomoStore = {
  get(): TomoState {
    return state;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

function set(patch: Partial<TomoState>): void {
  const next = { ...state, ...patch };
  const settingsChanged =
    next.alphaStartDeg !== state.alphaStartDeg ||
    next.alphaEndDeg !== state.alphaEndDeg ||
    next.alphaStepDeg !== state.alphaStepDeg ||
    next.dwellUs !== state.dwellUs ||
    next.autofocus !== state.autofocus;
  state = next;
  if (settingsChanged) save(state);
  for (const cb of listeners) cb();
}

export function useTomo(): TomoState {
  return useSyncExternalStore(tomoStore.subscribe, tomoStore.get, tomoStore.get);
}

export function tomoState(): TomoState {
  return state;
}

/* ----------------------------------------------------------------- gate --- */

export function tiltCapable(s: AppState): boolean {
  return s.capabilities.tilt_series === true;
}

export const TILT_ABSENT =
  'this companion does not report a tilt series capability — the tracked series runs from the notebook for now, nimbus.workflows';

export function tiltGateReason(s: AppState): string | null {
  if (!tiltCapable(s)) return TILT_ABSENT;
  return gateReason(s);
}

// Connection/pen gate only, never the staleness gate: a running series
// pauses the live loop, so the view is stale exactly when aborting
// matters most. Same reasoning as the blank and live toggles.
export function abortGateReason(s: AppState): string | null {
  return acquireGateReason(s);
}

function allowStart(): boolean {
  return canMoveNow() && tiltCapable(store.get());
}

export function canStartTiltNow(): boolean {
  return allowStart();
}

/* --------------------------------------------------------------- derived --- */

export function tiltCount(startDeg: number, endDeg: number, stepDeg: number): number {
  if (!Number.isFinite(startDeg) || !Number.isFinite(endDeg)) return 0;
  if (!Number.isFinite(stepDeg) || stepDeg <= 0) return 0;
  return Math.floor(Math.abs(endDeg - startDeg) / stepDeg) + 1;
}

export function formError(s: TomoState = state): string | null {
  if (!inRange(s.alphaStartDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)) {
    return `α start must be between ${ALPHA_MIN_DEG}° and ${ALPHA_MAX_DEG}°.`;
  }
  if (!inRange(s.alphaEndDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)) {
    return `α end must be between ${ALPHA_MIN_DEG}° and ${ALPHA_MAX_DEG}°.`;
  }
  if (!inRange(s.alphaStepDeg, STEP_MIN_DEG, STEP_MAX_DEG)) {
    return `α step must be between ${STEP_MIN_DEG}° and ${STEP_MAX_DEG}°.`;
  }
  if (!inRange(s.dwellUs, DWELL_MIN_US, DWELL_MAX_US)) {
    return `Dwell must be between ${DWELL_MIN_US} µs and ${DWELL_MAX_US} µs.`;
  }
  const n = tiltCount(s.alphaStartDeg, s.alphaEndDeg, s.alphaStepDeg);
  if (n < 1) return 'This range yields no tilts.';
  if (n > MAX_TILTS) return `${n} tilts — the series is capped at ${MAX_TILTS}. Widen the step.`;
  return null;
}

export function roughSeconds(n: number): number {
  return n * ROUGH_S_PER_TILT;
}

const MINUS = '−';

export function formatDeg(deg: number): string {
  if (!Number.isFinite(deg)) return '—';
  const sign = deg < 0 ? MINUS : '+';
  return `${sign}${Math.abs(deg).toFixed(1)}°`;
}

export function formatStepDeg(deg: number): string {
  return `${round3(deg)}°`;
}

/* --------------------------------------------------------------- setters --- */

export function setExpanded(expanded: boolean): void {
  set({ expanded });
}

export function setAlphaStartDeg(value: number): void {
  const clean = cleanAngle(value);
  if (clean === null) return;
  set({ alphaStartDeg: clean });
}

export function setAlphaEndDeg(value: number): void {
  const clean = cleanAngle(value);
  if (clean === null) return;
  set({ alphaEndDeg: clean });
}

export function setAlphaStepDeg(value: number): void {
  const clean = cleanStep(value);
  if (clean === null) return;
  set({ alphaStepDeg: clean });
}

export function setDwellUs(value: number): void {
  const clean = cleanDwell(value);
  if (clean === null) return;
  set({ dwellUs: clean });
}

export function setAutofocus(autofocus: boolean): void {
  set({ autofocus });
}

export function setNote(note: string): void {
  set({ note: note.slice(0, NOTE_MAX) });
}

export function clearResult(): void {
  set({ result: null });
}

/* -------------------------------------------------------------- commands --- */

// Near-copy of eds.ts's private watchOutcome, duplicated rather than
// exporting EDS internals here; a third workflow should lift it into a
// shared module.
function watchOutcome(clientRef: string, graceS: number, onSettled: () => void): void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  const unsub = store.subscribe(() => {
    const row = store.get().commands.find((r) => r.clientRef === clientRef);
    if (!row) return;
    if (row.status !== 'rejected' && row.status !== 'error') return;
    if (timer !== null) clearTimeout(timer);
    unsub();
    onSettled();
  });
  timer = setTimeout(() => {
    unsub();
    onSettled();
  }, graceS * 1000);
}

export function startTiltSeries(): void {
  if (!allowStart()) return;
  if (state.pending || state.run) return;
  if (formError(state) !== null) return;

  const clientRef = nextClientRef();
  const note = state.note.trim();
  set({ pending: true, expanded: true, result: null });
  watchOutcome(clientRef, START_GRACE_S, () => {
    if (state.pending && state.run === null) set({ pending: false });
  });
  void dispatchCommand(
    'tilt_series',
    {
      alpha_start_deg: state.alphaStartDeg,
      alpha_end_deg: state.alphaEndDeg,
      alpha_step_deg: state.alphaStepDeg,
      dwell_us: state.dwellUs,
      autofocus: state.autofocus,
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

export function abortTiltSeries(): void {
  if (!canAcquireNow()) return;
  if (!state.pending && state.run === null) return;
  const clientRef = nextClientRef();
  set({ aborting: true });
  watchOutcome(clientRef, ABORT_GRACE_S, () => {
    if (state.aborting) set({ aborting: false });
  });
  void dispatchCommand('abort_workflow', {}, clientRef);
}

/* --------------------------------------------------------------- writers --- */

export function setTiltRunning(run: TiltRun): void {
  set({ pending: false, run, result: null });
}

export function setTiltTerminal(result: TiltResult): void {
  set({ pending: false, aborting: false, run: null, result, expanded: true });
}
