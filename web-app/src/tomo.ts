import { useSyncExternalStore } from 'react';
import { DWELL_MAX_US, DWELL_MIN_US, currentAcquisition } from './acquisition';
import { dispatchCommand, nextClientRef } from './api';
import { acquireGateReason, canAcquireNow, canMoveNow, gateReason } from './drive';
import { setTiltLock, store, type AppState } from './store';

export type TiltStatus = 'done' | 'aborted' | 'error';

export type TiltRunStatus = 'running' | 'holding';

export type TiltHoldAction = 'hold' | 'resume';

export type TomoMode = 'direct' | 'taught';

export const ALPHA_MIN_DEG = -80;
export const ALPHA_MAX_DEG = 80;
export const STEP_MIN_DEG = 0.1;
export const STEP_MAX_DEG = 15;
export const MAX_TILTS = 401;
export const NOTE_MAX = 200;

export const ANCHOR_STEP_MIN_DEG = 1;
export const ANCHOR_STEP_MAX_DEG = 20;
export const MAX_ANCHORS = 81;

export const ROUGH_S_PER_ANCHOR = 25;

export const ASSUMED_HEIGHT_ERROR_M = 300e-9;

export const CORRELATION_GATE_FRACTION = 0.25;

// Measured 2026-08-24 on the Themis: 13-tilt tracked series with stage
// feed-forward, beam-shift nulling and two-stage autofocus at 1 µs/512² —
// 25-32 s per tilt, median ~30. A backend eta (as eds_map sends) would
// still be better; until then this is a measurement, not a guess.
export const ROUGH_S_PER_TILT = 30;

// Grace bridges POST -> first "running" message (start) and POST ->
// terminal message (abort), never the series itself.
const START_GRACE_S = 120;
const ABORT_GRACE_S = 60;

export interface TiltRun {
  status: TiltRunStatus;
  i: number;
  n: number;
  alphaDeg: number | null;
  runId: string | null;
  holds: number[];
  holdPending: boolean;
  allowed: string[];
  startedAt: number;
}

export interface TiltResult {
  status: TiltStatus;
  i: number;
  n: number;
  runId: string | null;
  at: number;
}

export interface TeachRun {
  i: number;
  n: number;
  alphaDeg: number | null;
  runId: string | null;
  startedAt: number;
}

export interface TeachResult {
  status: TiltStatus;
  i: number;
  n: number;
  runId: string | null;
  at: number;
}

export interface TeachModel {
  runId: string | null;
  nAnchors: number;
  alphaMinDeg: number;
  alphaMaxDeg: number;
  direction: 'up' | 'down';
  taughtAt: number;
  magKx: number | null;
}

interface TomoSettings {
  mode: TomoMode;
  alphaStartDeg: number;
  alphaEndDeg: number;
  alphaStepDeg: number;
  dwellUs: number;
  autofocus: boolean;
  anchorStepDeg: number;
  teachAutofocus: boolean;
  teachDwellUs: number;
  afDwellUs: number;
  holdAtDeg: number[];
}

interface TomoState extends TomoSettings {
  note: string;
  expanded: boolean;
  pending: boolean;
  aborting: boolean;
  run: TiltRun | null;
  result: TiltResult | null;
  teachPending: boolean;
  teachRun: TeachRun | null;
  teachResult: TeachResult | null;
  teachModel: TeachModel | null;
  holdSending: TiltHoldAction | null;
  holdRefused: string | null;
  holdAckedFor: string | null;
}

const STORAGE_KEY = 'nimbus.tomo';

const DEFAULTS: TomoSettings = {
  mode: 'direct',
  alphaStartDeg: -60,
  alphaEndDeg: 60,
  alphaStepDeg: 2,
  dwellUs: currentAcquisition().dwellUs,
  autofocus: true,
  anchorStepDeg: 10,
  teachAutofocus: true,
  teachDwellUs: currentAcquisition().dwellUs,
  afDwellUs: Math.max(DWELL_MIN_US, Math.min(DWELL_MAX_US, 0.5)),
  holdAtDeg: [],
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

function cleanAnchorStep(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return round3(Math.min(ANCHOR_STEP_MAX_DEG, Math.max(ANCHOR_STEP_MIN_DEG, value)));
}

function cleanDwell(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return round3(Math.min(DWELL_MAX_US, Math.max(DWELL_MIN_US, value)));
}

function inRange(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max;
}

const SAME_DEG = 1e-6;

function hasDeg(list: number[], deg: number): boolean {
  return list.some((d) => Math.abs(d - deg) < SAME_DEG);
}

function cleanHolds(value: unknown): number[] {
  if (!Array.isArray(value)) return [];
  const out: number[] = [];
  for (const item of value) {
    if (!inRange(item, ALPHA_MIN_DEG, ALPHA_MAX_DEG)) continue;
    const deg = round3(item);
    if (!hasDeg(out, deg)) out.push(deg);
  }
  return out.sort((a, b) => a - b).slice(0, MAX_TILTS);
}

function sameDegs(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((deg, i) => Math.abs(deg - b[i]) < SAME_DEG);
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
      mode: saved.mode === 'taught' ? 'taught' : DEFAULTS.mode,
      anchorStepDeg: inRange(saved.anchorStepDeg, ANCHOR_STEP_MIN_DEG, ANCHOR_STEP_MAX_DEG)
        ? (cleanAnchorStep(saved.anchorStepDeg) ?? DEFAULTS.anchorStepDeg)
        : DEFAULTS.anchorStepDeg,
      teachAutofocus:
        typeof saved.teachAutofocus === 'boolean'
          ? saved.teachAutofocus
          : DEFAULTS.teachAutofocus,
      teachDwellUs: inRange(saved.teachDwellUs, DWELL_MIN_US, DWELL_MAX_US)
        ? (cleanDwell(saved.teachDwellUs) ?? DEFAULTS.teachDwellUs)
        : DEFAULTS.teachDwellUs,
      afDwellUs: inRange(saved.afDwellUs, DWELL_MIN_US, DWELL_MAX_US)
        ? (cleanDwell(saved.afDwellUs) ?? DEFAULTS.afDwellUs)
        : DEFAULTS.afDwellUs,
      holdAtDeg: cleanHolds(saved.holdAtDeg),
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
        mode: value.mode,
        anchorStepDeg: value.anchorStepDeg,
        teachAutofocus: value.teachAutofocus,
        teachDwellUs: value.teachDwellUs,
        afDwellUs: value.afDwellUs,
        holdAtDeg: value.holdAtDeg,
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
  teachPending: false,
  teachRun: null,
  teachResult: null,
  teachModel: null,
  holdSending: null,
  holdRefused: null,
  holdAckedFor: null,
};

let holdInFlight: { key: string; action: TiltHoldAction } | null = null;

const listeners = new Set<() => void>();

// Exported solely for non-React observers (the session run log); components
// keep going through useTomo().
export const tomoStore = {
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
    next.autofocus !== state.autofocus ||
    next.mode !== state.mode ||
    next.anchorStepDeg !== state.anchorStepDeg ||
    next.teachAutofocus !== state.teachAutofocus ||
    next.teachDwellUs !== state.teachDwellUs ||
    next.afDwellUs !== state.afDwellUs ||
    next.holdAtDeg !== state.holdAtDeg;
  state = next;
  if (settingsChanged) save(state);
  for (const cb of listeners) cb();
}

let kernelWasAttached = store.get().kernelAttached;
const unwatchKernel = store.subscribe(() => {
  const attached = store.get().kernelAttached;
  const lost = kernelWasAttached && !attached;
  kernelWasAttached = attached;
  if (!lost) return;
  holdInFlight = null;
  setTiltLock(null);
  if (state.run === null && !state.aborting && state.holdSending === null) return;
  set({
    run: null,
    aborting: false,
    holdSending: null,
    holdRefused: null,
    holdAckedFor: null,
  });
});

if (import.meta.hot) {
  import.meta.hot.dispose(() => {
    unwatchKernel();
  });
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

export function holdGateReason(s: AppState): string | null {
  return acquireGateReason(s);
}

export function tiltHolding(s: TomoState = state): boolean {
  return s.run !== null && s.run.status === 'holding';
}

export function tiltRunning(s: TomoState = state): boolean {
  return s.run !== null && s.run.status === 'running';
}

export function holdKey(run: TiltRun): string {
  return `${run.runId ?? ''}:${run.i}`;
}

export function holdRequested(s: TomoState = state): boolean {
  const run = s.run;
  if (run === null || run.status !== 'running') return false;
  return run.holdPending || s.holdAckedFor === holdKey(run);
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

type LadderSpec = Pick<TomoSettings, 'alphaStartDeg' | 'alphaEndDeg' | 'alphaStepDeg'>;

export function ladderAngles(s: LadderSpec = state): number[] {
  const n = tiltCount(s.alphaStartDeg, s.alphaEndDeg, s.alphaStepDeg);
  if (n < 1 || n > MAX_TILTS) return [];
  const dir = s.alphaEndDeg >= s.alphaStartDeg ? 1 : -1;
  const step = Math.abs(s.alphaStepDeg);
  return Array.from({ length: n }, (_, i) => round3(s.alphaStartDeg + dir * step * i));
}

function snapHolds(holds: number[], ladder: number[], stepDeg: number): number[] {
  if (ladder.length === 0) return holds;
  const reach = Math.abs(stepDeg) / 2 + SAME_DEG;
  const out: number[] = [];
  for (const deg of holds) {
    let best: number | null = null;
    for (const angle of ladder) {
      if (best === null || Math.abs(angle - deg) < Math.abs(best - deg)) best = angle;
    }
    if (best !== null && Math.abs(best - deg) <= reach && !hasDeg(out, best)) out.push(best);
  }
  out.sort((a, b) => a - b);
  return sameDegs(out, holds) ? holds : out;
}

export function isHoldDeg(deg: number, holds: number[] = state.holdAtDeg): boolean {
  return hasDeg(holds, deg);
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

/* ----------------------------------------------------------------- teach --- */

export function anchorCount(s: TomoState = state): number {
  return tiltCount(s.alphaStartDeg, s.alphaEndDeg, s.anchorStepDeg);
}

export function teachSeconds(n: number): number {
  return n * ROUGH_S_PER_ANCHOR;
}

export function teachFormError(s: TomoState = state): string | null {
  if (!inRange(s.alphaStartDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)) {
    return `α start must be between ${ALPHA_MIN_DEG}° and ${ALPHA_MAX_DEG}°.`;
  }
  if (!inRange(s.alphaEndDeg, ALPHA_MIN_DEG, ALPHA_MAX_DEG)) {
    return `α end must be between ${ALPHA_MIN_DEG}° and ${ALPHA_MAX_DEG}°.`;
  }
  if (!inRange(s.anchorStepDeg, ANCHOR_STEP_MIN_DEG, ANCHOR_STEP_MAX_DEG)) {
    return `Anchor step must be between ${ANCHOR_STEP_MIN_DEG}° and ${ANCHOR_STEP_MAX_DEG}°.`;
  }
  if (!inRange(s.teachDwellUs, DWELL_MIN_US, DWELL_MAX_US)) {
    return `Acquisition dwell must be between ${DWELL_MIN_US} µs and ${DWELL_MAX_US} µs.`;
  }
  if (!inRange(s.afDwellUs, DWELL_MIN_US, DWELL_MAX_US)) {
    return `Focusing dwell must be between ${DWELL_MIN_US} µs and ${DWELL_MAX_US} µs.`;
  }
  const n = anchorCount(s);
  if (n < 2) return 'A teach pass needs at least two anchors — narrow the step.';
  if (n > MAX_ANCHORS) {
    return `${n} anchors — a pass is capped at ${MAX_ANCHORS}. Widen the step.`;
  }
  return null;
}

export function anchorOverlapWarning(
  s: TomoState = state,
  frame = store.get().frame,
): string | null {
  const pixelSizeM = frame?.meta.pixelSizeM ?? null;
  if (pixelSizeM === null || !Number.isFinite(pixelSizeM) || pixelSizeM <= 0) return null;
  const side = Math.min(frame!.meta.shape[0], frame!.meta.shape[1]);
  const fovM = pixelSizeM * side;
  const gateM = CORRELATION_GATE_FRACTION * fovM;
  const swingM = ASSUMED_HEIGHT_ERROR_M * (s.anchorStepDeg * (Math.PI / 180));
  if (swingM <= gateM) return null;
  return (
    `At ${formatStepDeg(s.anchorStepDeg)} the feature may move about ` +
    `${Math.round(swingM * 1e9)} nm between anchors, past the ` +
    `${Math.round(gateM * 1e9)} nm correlation gate for this ` +
    `${Math.round(fovM * 1e9)} nm field of view. Anchors that do not overlap ` +
    'are recorded uncorrelated and weaken the model — narrow the step, or ' +
    'zoom out.'
  );
}

export function modelCovers(model: TeachModel | null, s: TomoState = state): boolean {
  if (model === null) return false;
  const low = Math.min(s.alphaStartDeg, s.alphaEndDeg);
  const high = Math.max(s.alphaStartDeg, s.alphaEndDeg);
  return model.alphaMinDeg <= low + 1e-6 && model.alphaMaxDeg >= high - 1e-6;
}

export function seriesDirection(s: TomoState = state): 'up' | 'down' {
  return s.alphaEndDeg >= s.alphaStartDeg ? 'up' : 'down';
}

export function taughtGateReason(s: TomoState = state): string | null {
  const model = s.teachModel;
  if (model === null) return 'No teach model yet — run a teach pass first.';
  if (!modelCovers(model, s)) {
    return (
      `The model covers ${formatDeg(model.alphaMinDeg)} to ${formatDeg(model.alphaMaxDeg)}, ` +
      `not ${formatDeg(s.alphaStartDeg)} → ${formatDeg(s.alphaEndDeg)}. Re-teach over the ` +
      'range you mean to acquire.'
    );
  }
  if (model.direction !== seriesDirection(s)) {
    return (
      `The pass was taught ${model.direction}wards and this series runs ` +
      `${seriesDirection(s)}wards. Stage hysteresis is direction-specific — re-teach in the ` +
      'acquisition direction.'
    );
  }
  return null;
}

export function modelAgeSeconds(model: TeachModel, now = Date.now() / 1000): number {
  return Math.max(0, now - model.taughtAt);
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

function setLadder(patch: Partial<LadderSpec>): void {
  const next = { ...state, ...patch };
  set({ ...patch, holdAtDeg: snapHolds(state.holdAtDeg, ladderAngles(next), next.alphaStepDeg) });
}

export function setAlphaStartDeg(value: number): void {
  const clean = cleanAngle(value);
  if (clean === null) return;
  setLadder({ alphaStartDeg: clean });
}

export function setAlphaEndDeg(value: number): void {
  const clean = cleanAngle(value);
  if (clean === null) return;
  setLadder({ alphaEndDeg: clean });
}

export function setAlphaStepDeg(value: number): void {
  const clean = cleanStep(value);
  if (clean === null) return;
  setLadder({ alphaStepDeg: clean });
}

export function setHoldAtDeg(values: number[]): void {
  const clean = cleanHolds(values);
  if (sameDegs(clean, state.holdAtDeg)) return;
  set({ holdAtDeg: clean });
}

export function toggleHoldAtDeg(deg: number): void {
  const clean = cleanAngle(deg);
  if (clean === null) return;
  const held = state.holdAtDeg;
  setHoldAtDeg(
    hasDeg(held, clean) ? held.filter((d) => Math.abs(d - clean) >= SAME_DEG) : [...held, clean],
  );
}

export function clearHolds(): void {
  setHoldAtDeg([]);
}

export function holdEvery(k: number): void {
  const ladder = ladderAngles(state);
  if (ladder.length === 0 || !Number.isInteger(k) || k < 1) return;
  setHoldAtDeg(ladder.filter((_, i) => i % k === 0 || i === ladder.length - 1));
}

export function holdEnds(): void {
  const ladder = ladderAngles(state);
  if (ladder.length === 0) return;
  setHoldAtDeg([ladder[0], ladder[ladder.length - 1]]);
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

export function setMode(mode: TomoMode): void {
  set({ mode });
}

export function setAnchorStepDeg(value: number): void {
  const clean = cleanAnchorStep(value);
  if (clean === null) return;
  set({ anchorStepDeg: clean });
}

export function setTeachAutofocus(teachAutofocus: boolean): void {
  set({ teachAutofocus });
}

export function setTeachDwellUs(value: number): void {
  const clean = cleanDwell(value);
  if (clean === null) return;
  set({ teachDwellUs: clean });
}

export function setAfDwellUs(value: number): void {
  const clean = cleanDwell(value);
  if (clean === null) return;
  set({ afDwellUs: clean });
}

export function clearTeachResult(): void {
  set({ teachResult: null });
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
  if (state.teachPending || state.teachRun) return;
  if (formError(state) !== null) return;
  const taught = state.mode === 'taught';
  if (taught && taughtGateReason(state) !== null) return;

  const clientRef = nextClientRef();
  const note = state.note.trim();
  const holds = snapHolds(state.holdAtDeg, ladderAngles(state), state.alphaStepDeg);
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
      use_teach: taught,
      af_dwell_us: state.afDwellUs,
      ...(holds.length > 0 ? { hold_at_deg: holds } : {}),
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

const HOLD_ROW_GRACE_S = 30;

function holdRefusal(clientRef: string): string {
  const row = store.get().commands.find((r) => r.clientRef === clientRef);
  return row?.reason ?? 'the companion refused this request';
}

function awaitHoldRow(clientRef: string, key: string, action: TiltHoldAction): void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  const settled = (): boolean => {
    const row = store.get().commands.find((r) => r.clientRef === clientRef);
    if (!row) return false;
    if (row.status === 'rejected' || row.status === 'error') {
      settleHold(key, action, holdRefusal(clientRef));
      return true;
    }
    if (row.status === 'done') {
      settleHold(key, action, null);
      return true;
    }
    return false;
  };
  if (settled()) return;
  const unsub = store.subscribe(() => {
    if (!settled()) return;
    if (timer !== null) clearTimeout(timer);
    unsub();
  });
  timer = setTimeout(() => {
    unsub();
    settleHold(key, action, null);
  }, HOLD_ROW_GRACE_S * 1000);
}

function holdFlightKey(run: TiltRun): string {
  return `${holdKey(run)}:${run.status}`;
}

function settleHold(key: string, action: TiltHoldAction, refused: string | null): void {
  if (holdInFlight === null || holdInFlight.key !== key || holdInFlight.action !== action) return;
  holdInFlight = null;
  const run = state.run;
  const acked =
    refused === null && action === 'hold' && run !== null && holdFlightKey(run) === key;
  set({
    holdSending: null,
    holdRefused: refused,
    holdAckedFor: acked && run !== null ? holdKey(run) : state.holdAckedFor,
  });
}

function sendTiltHold(action: TiltHoldAction): void {
  const run = state.run;
  if (run === null || state.holdSending !== null) return;
  if (action === 'hold' && (run.status !== 'running' || holdRequested(state))) return;
  if (action === 'resume' && run.status !== 'holding') return;
  if (holdGateReason(store.get()) !== null) return;
  const key = holdFlightKey(run);
  holdInFlight = { key, action };
  set({ holdSending: action, holdRefused: null });
  void dispatchCommand('tilt_hold', {
    action,
    ...(run.runId !== null && run.runId !== '' ? { run_id: run.runId } : {}),
  }).then(
    (out) => {
      if (out.ok) awaitHoldRow(out.clientRef, key, action);
      else settleHold(key, action, holdRefusal(out.clientRef));
    },
    () => {
      settleHold(key, action, 'could not send this request — check the audit trail');
    },
  );
}

export function requestTiltHold(): void {
  sendTiltHold('hold');
}

export function resumeTiltSeries(): void {
  sendTiltHold('resume');
}

export function startTeachPass(): void {
  if (!allowStart()) return;
  if (state.teachPending || state.teachRun) return;
  if (state.pending || state.run) return;
  if (teachFormError(state) !== null) return;

  const clientRef = nextClientRef();
  const note = state.note.trim();
  set({ teachPending: true, expanded: true, teachResult: null });
  watchOutcome(clientRef, START_GRACE_S, () => {
    if (state.teachPending && state.teachRun === null) set({ teachPending: false });
  });
  void dispatchCommand(
    'teach_pass',
    {
      alpha_start_deg: state.alphaStartDeg,
      alpha_end_deg: state.alphaEndDeg,
      anchor_step_deg: state.anchorStepDeg,
      dwell_us: state.teachDwellUs,
      autofocus: state.teachAutofocus,
      review: true,
      af_dwell_us: state.afDwellUs,
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

export function abortTiltSeries(): void {
  if (!canAcquireNow()) return;
  if (
    !state.pending &&
    state.run === null &&
    !state.teachPending &&
    state.teachRun === null
  ) {
    return;
  }
  const clientRef = nextClientRef();
  set({ aborting: true });
  watchOutcome(clientRef, ABORT_GRACE_S, () => {
    if (state.aborting) set({ aborting: false });
  });
  void dispatchCommand('abort_workflow', {}, clientRef);
}

/* --------------------------------------------------------------- writers --- */

export function setTiltRunning(run: TiltRun): void {
  const prev = state.run;
  const moved = prev === null || holdFlightKey(prev) !== holdFlightKey(run);
  set({
    pending: false,
    run,
    result: null,
    ...(moved ? { holdRefused: null } : {}),
    ...(run.status === 'holding' ? { holdAckedFor: null } : {}),
  });
  setTiltLock({
    holding: run.status === 'holding',
    allowed: run.status === 'holding' ? run.allowed : [],
    alphaDeg: run.alphaDeg,
  });
}

export function setTiltTerminal(result: TiltResult): void {
  holdInFlight = null;
  set({
    pending: false,
    aborting: false,
    run: null,
    result,
    expanded: true,
    holdSending: null,
    holdRefused: null,
    holdAckedFor: null,
  });
  setTiltLock(null);
}

export function setTeachRunning(teachRun: TeachRun): void {
  set({ teachPending: false, teachRun, teachResult: null });
}

export function setTeachTerminal(teachResult: TeachResult): void {
  set({
    teachPending: false,
    aborting: false,
    teachRun: null,
    teachResult,
    expanded: true,
  });
}

export function setTeachModel(teachModel: TeachModel): void {
  set({ teachModel });
}
