import { useSyncExternalStore } from 'react';
import { dispatchCommand, nextClientRef } from './api';
import { acquireGateReason, canAcquireNow, canMoveNow, gateReason } from './drive';
import { store, type AppState } from './store';

export type EdsMode = 'off' | 'point' | 'map' | 'points';

export interface EdsRoi {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface EdsSpectrum {
  runId: string | null;
  x: number;
  y: number;
  dwellS: number | null;
  counts: number[];
  energyStartEv: number | null;
  energyPerChannelEv: number | null;
  at: number;
}

export interface EdsMapRun {
  scanW: number;
  scanH: number;
  etaS: number | null;
  startedAt: number;
}

export interface EdsMapResult {
  runId: string | null;
  scanW: number;
  scanH: number;
  totalCounts: number[];
  roi: EdsRoi | null;
  at: number;
}

export interface PendingPoint {
  x: number;
  y: number;
  clientRef: string;
  startedAt: number;
}

export interface BlobPoint {
  id: number;
  x: number;
  y: number;
  r: number;
  selected: boolean;
  done: boolean;
  manual: boolean;
}

export interface PointStudyRun {
  i: number;
  n: number;
  etaS: number | null;
  runId: string | null;
  startedAt: number;
}

export interface PointStudyResult {
  runId: string | null;
  n: number;
  totalCounts: number[];
  at: number;
}

export const POINT_DWELL_MIN_S = 0.1;
export const POINT_DWELL_MAX_S = 300;
export const POINT_DWELL_DEFAULT_S = 50;

export const MAP_DWELL_MIN_S = 0.01;
export const MAP_DWELL_MAX_S = 60;
export const MAP_DWELL_DEFAULT_S = 1;

export const SCAN_MIN = 4;
export const SCAN_MAX = 256;
export const SCAN_DEFAULT = 32;

export const SPECTRA_CAP = 5;
export const NOTE_MAX = 200;
export const MIN_ROI_PX = 4;

export const MIN_SIGMA_MIN = 0.5;
export const MIN_SIGMA_MAX = 100;
export const MIN_SIGMA_DEFAULT = 1;

export const MAX_SIGMA_MIN = 1;
export const MAX_SIGMA_MAX = 200;
export const MAX_SIGMA_DEFAULT = 50;

export const THRESHOLD_MIN = 0.001;
export const THRESHOLD_MAX = 1;
export const THRESHOLD_DEFAULT = 0.2;

export const MAX_STUDY_POINTS = 200;

export const BLOB_HIT_SLOP_PX = 5;

const DETECT_GRACE_S = 90;
const STUDY_GRACE_S = 300;

// Added on top of the commanded dwell/eta, not absolute: a 300 s point
// spectrum legitimately answers nothing for five minutes, and the pending
// marker must not clear while the study is still honestly running.
const POINT_GRACE_S = 90;
const MAP_GRACE_S = 300;

interface EdsSettings {
  pointDwellS: number;
  mapDwellS: number;
  scanW: number;
  scanH: number;
  minSigma: number;
  maxSigma: number;
  threshold: number;
  runImmediately: boolean;
}

interface EdsState extends EdsSettings {
  mode: EdsMode;
  note: string;
  expanded: boolean;
  pending: PendingPoint | null;
  roi: EdsRoi | null;
  drawing: EdsRoi | null;
  mapPending: boolean;
  mapRun: EdsMapRun | null;
  map: EdsMapResult | null;
  spectra: EdsSpectrum[];
  selected: number;
  yLog: boolean;
  blobs: BlobPoint[];
  addPoints: boolean;
  detectPending: boolean;
  detectedAt: number | null;
  studyPending: boolean;
  studyRun: PointStudyRun | null;
  study: PointStudyResult | null;
}

const STORAGE_KEY = 'nimbus.eds';

const DEFAULTS: EdsSettings = {
  pointDwellS: POINT_DWELL_DEFAULT_S,
  mapDwellS: MAP_DWELL_DEFAULT_S,
  scanW: SCAN_DEFAULT,
  scanH: SCAN_DEFAULT,
  minSigma: MIN_SIGMA_DEFAULT,
  maxSigma: MAX_SIGMA_DEFAULT,
  threshold: THRESHOLD_DEFAULT,
  runImmediately: false,
};

function inRange(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max;
}

function cleanDwell(value: unknown, min: number, max: number): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  const clamped = Math.min(max, Math.max(min, value));
  return Math.round(clamped * 1000) / 1000;
}

function cleanScan(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return Math.round(Math.min(SCAN_MAX, Math.max(SCAN_MIN, value)));
}

function cleanSigma(value: unknown, min: number, max: number): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return Math.round(Math.min(max, Math.max(min, value)) * 10) / 10;
}

function cleanThreshold(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  const clamped = Math.min(THRESHOLD_MAX, Math.max(THRESHOLD_MIN, value));
  return Math.round(clamped * 1000) / 1000;
}

function load(): EdsSettings {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULTS;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return DEFAULTS;
    const saved = parsed as Record<string, unknown>;
    return {
      pointDwellS: inRange(saved.pointDwellS, POINT_DWELL_MIN_S, POINT_DWELL_MAX_S)
        ? (cleanDwell(saved.pointDwellS, POINT_DWELL_MIN_S, POINT_DWELL_MAX_S) ??
          DEFAULTS.pointDwellS)
        : DEFAULTS.pointDwellS,
      mapDwellS: inRange(saved.mapDwellS, MAP_DWELL_MIN_S, MAP_DWELL_MAX_S)
        ? (cleanDwell(saved.mapDwellS, MAP_DWELL_MIN_S, MAP_DWELL_MAX_S) ?? DEFAULTS.mapDwellS)
        : DEFAULTS.mapDwellS,
      scanW: inRange(saved.scanW, SCAN_MIN, SCAN_MAX)
        ? (cleanScan(saved.scanW) ?? DEFAULTS.scanW)
        : DEFAULTS.scanW,
      scanH: inRange(saved.scanH, SCAN_MIN, SCAN_MAX)
        ? (cleanScan(saved.scanH) ?? DEFAULTS.scanH)
        : DEFAULTS.scanH,
      minSigma: cleanSigma(saved.minSigma, MIN_SIGMA_MIN, MIN_SIGMA_MAX) ?? DEFAULTS.minSigma,
      maxSigma: cleanSigma(saved.maxSigma, MAX_SIGMA_MIN, MAX_SIGMA_MAX) ?? DEFAULTS.maxSigma,
      threshold: cleanThreshold(saved.threshold) ?? DEFAULTS.threshold,
      runImmediately: saved.runImmediately === true,
    };
  } catch {
    return DEFAULTS;
  }
}

function save(value: EdsState): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        pointDwellS: value.pointDwellS,
        mapDwellS: value.mapDwellS,
        scanW: value.scanW,
        scanH: value.scanH,
        minSigma: value.minSigma,
        maxSigma: value.maxSigma,
        threshold: value.threshold,
        runImmediately: value.runImmediately,
      }),
    );
  } catch {
    return;
  }
}

let state: EdsState = {
  ...load(),
  mode: 'off',
  note: '',
  expanded: false,
  pending: null,
  roi: null,
  drawing: null,
  mapPending: false,
  mapRun: null,
  map: null,
  spectra: [],
  selected: 0,
  yLog: true,
  blobs: [],
  addPoints: false,
  detectPending: false,
  detectedAt: null,
  studyPending: false,
  studyRun: null,
  study: null,
};

let blobSeq = 0;

const listeners = new Set<() => void>();

const edsStore = {
  get(): EdsState {
    return state;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

function set(patch: Partial<EdsState>): void {
  const next = { ...state, ...patch };
  const settingsChanged =
    next.pointDwellS !== state.pointDwellS ||
    next.mapDwellS !== state.mapDwellS ||
    next.scanW !== state.scanW ||
    next.scanH !== state.scanH ||
    next.minSigma !== state.minSigma ||
    next.maxSigma !== state.maxSigma ||
    next.threshold !== state.threshold ||
    next.runImmediately !== state.runImmediately;
  state = next;
  if (settingsChanged) save(state);
  for (const cb of listeners) cb();
}

export function useEds(): EdsState {
  return useSyncExternalStore(edsStore.subscribe, edsStore.get, edsStore.get);
}

export function edsState(): EdsState {
  return state;
}

/* ----------------------------------------------------------------- gate --- */

export function pointCapable(s: AppState): boolean {
  return s.capabilities.eds_point === true;
}

export function mapCapable(s: AppState): boolean {
  return s.capabilities.eds_map === true;
}

export const EDS_ABSENT_POINT =
  'this companion does not report an EDS point capability — check the detector is inserted and the notebook attended with an EDS-capable microscope';
export const EDS_ABSENT_MAP =
  'this companion does not report an EDS map capability — check the detector is inserted and the notebook attended with an EDS-capable microscope';

export function blobsCapable(s: AppState): boolean {
  return s.capabilities.detect_blobs === true;
}

export function studyCapable(s: AppState): boolean {
  return s.capabilities.point_study === true;
}

export const BLOBS_ABSENT =
  'this companion reports no blob-detection capability — the kernel needs the optional analysis extra (pip install \'nimbus[analysis]\') and an imaging microscope';
export const STUDY_ABSENT =
  'this companion reports no point-study capability — check the detector is inserted and the notebook attended with an EDS-capable microscope';

export function blobsGateReason(s: AppState): string | null {
  if (!blobsCapable(s)) return BLOBS_ABSENT;
  return acquireGateReason(s);
}

export function studyGateReason(s: AppState): string | null {
  if (!studyCapable(s)) return STUDY_ABSENT;
  return gateReason(s);
}

export function pointsGateReason(s: AppState): string | null {
  return blobsCapable(s) ? studyGateReason(s) : BLOBS_ABSENT;
}

export function pointGateReason(s: AppState): string | null {
  if (!pointCapable(s)) return EDS_ABSENT_POINT;
  return gateReason(s);
}

export function mapGateReason(s: AppState): string | null {
  if (!mapCapable(s)) return EDS_ABSENT_MAP;
  return gateReason(s);
}

export function pointGateTooltip(s: AppState): string | undefined {
  return pointGateReason(s) ?? undefined;
}

export function mapGateTooltip(s: AppState): string | undefined {
  return mapGateReason(s) ?? undefined;
}

function allowPoint(): boolean {
  return canMoveNow() && pointCapable(store.get());
}

function allowMap(): boolean {
  return canMoveNow() && mapCapable(store.get());
}

function allowDetect(): boolean {
  return canAcquireNow() && blobsCapable(store.get());
}

function allowStudy(): boolean {
  return canMoveNow() && studyCapable(store.get());
}

export function canPointNow(): boolean {
  return allowPoint();
}

export function canDetectNow(): boolean {
  return allowDetect();
}

export function canStudyNow(): boolean {
  return allowStudy();
}

export function canMapNow(): boolean {
  return allowMap();
}

/* ----------------------------------------------------------- mode & prefs --- */

export function setMode(mode: EdsMode): void {
  if (mode === state.mode) {
    set({ mode: 'off', drawing: null });
    return;
  }
  set({ mode, expanded: mode === 'off' ? state.expanded : true, drawing: null });
}

export function setExpanded(expanded: boolean): void {
  set({ expanded });
}

export function setPointDwellS(value: number): void {
  const clean = cleanDwell(value, POINT_DWELL_MIN_S, POINT_DWELL_MAX_S);
  if (clean === null) return;
  set({ pointDwellS: clean });
}

export function setMapDwellS(value: number): void {
  const clean = cleanDwell(value, MAP_DWELL_MIN_S, MAP_DWELL_MAX_S);
  if (clean === null) return;
  set({ mapDwellS: clean });
}

export function setScanW(value: number): void {
  const clean = cleanScan(value);
  if (clean === null) return;
  set({ scanW: clean });
}

export function setScanH(value: number): void {
  const clean = cleanScan(value);
  if (clean === null) return;
  set({ scanH: clean });
}

export function setMinSigma(value: number): void {
  const clean = cleanSigma(value, MIN_SIGMA_MIN, MIN_SIGMA_MAX);
  if (clean === null) return;
  set({ minSigma: clean });
}

export function setMaxSigma(value: number): void {
  const clean = cleanSigma(value, MAX_SIGMA_MIN, MAX_SIGMA_MAX);
  if (clean === null) return;
  set({ maxSigma: clean });
}

export function setThreshold(value: number): void {
  const clean = cleanThreshold(value);
  if (clean === null) return;
  set({ threshold: clean });
}

export function setRunImmediately(runImmediately: boolean): void {
  set({ runImmediately });
}

export function setAddPoints(addPoints: boolean): void {
  set({ addPoints });
}

export function setNote(note: string): void {
  set({ note: note.slice(0, NOTE_MAX) });
}

export function setYLog(yLog: boolean): void {
  set({ yLog });
}

export function selectSpectrum(index: number): void {
  if (index < 0 || index >= state.spectra.length) return;
  set({ selected: index });
}

/* ------------------------------------------------------------------ roi --- */

function normalise(roi: EdsRoi): EdsRoi {
  return {
    x0: Math.min(roi.x0, roi.x1),
    y0: Math.min(roi.y0, roi.y1),
    x1: Math.max(roi.x0, roi.x1),
    y1: Math.max(roi.y0, roi.y1),
  };
}

export function roiSize(roi: EdsRoi): { w: number; h: number } {
  const n = normalise(roi);
  return { w: Math.round(n.x1 - n.x0), h: Math.round(n.y1 - n.y0) };
}

export function beginRoi(x: number, y: number): void {
  set({ drawing: { x0: x, y0: y, x1: x, y1: y } });
}

export function updateRoi(x: number, y: number): void {
  if (!state.drawing) return;
  set({ drawing: { ...state.drawing, x1: x, y1: y } });
}

export function endRoi(): void {
  const drawing = state.drawing;
  if (!drawing) return;
  const roi = normalise(drawing);
  const { w, h } = roiSize(roi);
  if (w < MIN_ROI_PX || h < MIN_ROI_PX) {
    set({ drawing: null });
    return;
  }
  set({ drawing: null, roi, expanded: true });
}

export function clearRoi(): void {
  if (state.mapPending || state.mapRun) return;
  set({ roi: null, drawing: null });
}

/* --------------------------------------------------------------- derived --- */

export function mapSeconds(scanW: number, scanH: number, dwellS: number): number {
  return scanW * scanH * dwellS;
}

export function formatSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : seconds.toFixed(0)} s`;
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h} h ${String(m).padStart(2, '0')} m`;
  return `${m} m ${String(s).padStart(2, '0')} s`;
}

export function energyKeV(spectrum: EdsSpectrum, channel: number): number | null {
  const { energyStartEv, energyPerChannelEv } = spectrum;
  if (energyStartEv === null || energyPerChannelEv === null) return null;
  return (energyStartEv + channel * energyPerChannelEv) / 1000;
}

/* -------------------------------------------------------------- commands --- */

// Mirrors useLivePending in drive.ts: the pending marker clears on a
// terminal audit row under our own clientRef, and the grace timeout is the
// backstop so a marker never spins forever when no outcome ever arrives.
function watchOutcome(clientRef: string, graceS: number, onSettled: (rejected: boolean) => void): void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  const unsub = store.subscribe(() => {
    const row = store.get().commands.find((r) => r.clientRef === clientRef);
    if (!row) return;
    if (row.status !== 'rejected' && row.status !== 'error') return;
    if (timer !== null) clearTimeout(timer);
    unsub();
    onSettled(true);
  });
  timer = setTimeout(() => {
    unsub();
    onSettled(false);
  }, graceS * 1000);
}

export function requestPointEds(x: number, y: number): void {
  if (!allowPoint()) return;
  if (state.pending) return;
  const clientRef = nextClientRef();
  const note = state.note.trim();
  set({
    pending: { x, y, clientRef, startedAt: Date.now() / 1000 },
    expanded: true,
  });
  watchOutcome(clientRef, state.pointDwellS + POINT_GRACE_S, () => {
    if (state.pending && state.pending.clientRef === clientRef) set({ pending: null });
  });
  void dispatchCommand(
    'point_eds',
    {
      x_px: x,
      y_px: y,
      eds_dwell_s: state.pointDwellS,
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

export function startMap(): void {
  if (!allowMap()) return;
  const roi = state.roi;
  if (!roi || state.mapPending || state.mapRun) return;
  const clientRef = nextClientRef();
  const note = state.note.trim();
  const { scanW, scanH, mapDwellS } = state;
  set({ mapPending: true, expanded: true });
  watchOutcome(clientRef, mapSeconds(scanW, scanH, mapDwellS) + MAP_GRACE_S, () => {
    if (state.mapPending) set({ mapPending: false });
  });
  void dispatchCommand(
    'eds_map',
    {
      x0_px: Math.round(roi.x0),
      y0_px: Math.round(roi.y0),
      x1_px: Math.round(roi.x1),
      y1_px: Math.round(roi.y1),
      scan_w: scanW,
      scan_h: scanH,
      eds_dwell_s: mapDwellS,
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

/* ---------------------------------------------------------------- blobs --- */

export function selectedBlobs(s: EdsState = state): BlobPoint[] {
  return s.blobs.filter((b) => b.selected);
}

export function studyBusy(s: EdsState = state): boolean {
  return s.studyPending || s.studyRun !== null;
}

export function toggleBlob(id: number): void {
  if (studyBusy()) return;
  set({
    blobs: state.blobs.map((b) => (b.id === id ? { ...b, selected: !b.selected } : b)),
  });
}

export function selectAllBlobs(selected: boolean): void {
  if (studyBusy()) return;
  set({ blobs: state.blobs.map((b) => ({ ...b, selected })) });
}

export function clearBlobs(): void {
  if (studyBusy()) return;
  set({ blobs: [], study: null });
}

export function addManualPoint(x: number, y: number): void {
  if (studyBusy()) return;
  if (state.blobs.length >= MAX_STUDY_POINTS) return;
  blobSeq += 1;
  set({
    blobs: [
      ...state.blobs,
      { id: blobSeq, x, y, r: 0, selected: true, done: false, manual: true },
    ],
    expanded: true,
  });
}

export function blobAt(x: number, y: number): BlobPoint | null {
  let best: BlobPoint | null = null;
  let bestD = Infinity;
  for (const blob of state.blobs) {
    const d = Math.hypot(blob.x - x, blob.y - y);
    if (d > Math.max(blob.r, 0) + BLOB_HIT_SLOP_PX) continue;
    if (d < bestD) {
      best = blob;
      bestD = d;
    }
  }
  return best;
}

export function clickPoints(x: number, y: number): void {
  const hit = blobAt(x, y);
  if (hit) {
    toggleBlob(hit.id);
    return;
  }
  if (state.addPoints) addManualPoint(x, y);
}

/* -------------------------------------------------------------- studies --- */

export function requestDetectBlobs(): void {
  if (!allowDetect()) return;
  if (state.detectPending || studyBusy()) return;
  const clientRef = nextClientRef();
  const { minSigma, maxSigma, threshold } = state;
  set({ detectPending: true, expanded: true, mode: 'points' });
  watchOutcome(clientRef, DETECT_GRACE_S, () => {
    if (state.detectPending) set({ detectPending: false });
  });
  void dispatchCommand(
    'detect_blobs',
    { min_sigma: minSigma, max_sigma: maxSigma, threshold },
    clientRef,
  );
}

export function startPointStudy(): void {
  if (!allowStudy()) return;
  if (studyBusy()) return;
  const points = selectedBlobs();
  if (points.length === 0 || points.length > MAX_STUDY_POINTS) return;
  const clientRef = nextClientRef();
  const note = state.note.trim();
  const dwellS = state.pointDwellS;
  set({
    studyPending: true,
    study: null,
    expanded: true,
    blobs: state.blobs.map((b) => ({ ...b, done: false })),
  });
  watchOutcome(clientRef, points.length * dwellS + STUDY_GRACE_S, () => {
    if (state.studyPending) set({ studyPending: false });
  });
  void dispatchCommand(
    'point_study',
    {
      x_px: points.map((b) => b.x),
      y_px: points.map((b) => b.y),
      eds_dwell_s: dwellS,
      ...(note ? { note } : {}),
    },
    clientRef,
  );
}

export function studySeconds(points: number, dwellS: number): number {
  return points * dwellS;
}

/* --------------------------------------------------------------- writers --- */

export function pushSpectrum(spectrum: EdsSpectrum): void {
  const spectra = [spectrum, ...state.spectra].slice(0, SPECTRA_CAP);
  set({ spectra, selected: 0, pending: null, expanded: true });
}

export function setMapRunning(scanW: number, scanH: number, etaS: number | null): void {
  set({
    mapPending: false,
    mapRun: { scanW, scanH, etaS, startedAt: Date.now() / 1000 },
    expanded: true,
  });
}

export function setBlobs(found: { x: number; y: number; r: number }[]): void {
  const blobs = found.map((b) => {
    blobSeq += 1;
    return {
      id: blobSeq,
      x: b.x,
      y: b.y,
      r: b.r,
      selected: true,
      done: false,
      manual: false,
    };
  });
  set({
    blobs,
    detectPending: false,
    detectedAt: Date.now() / 1000,
    study: null,
    expanded: true,
    mode: state.mode === 'off' ? 'points' : state.mode,
  });
  if (state.runImmediately && blobs.length > 0) startPointStudy();
}

export function setStudyRunning(run: PointStudyRun): void {
  set({ studyPending: false, studyRun: run, expanded: true });
}

export function markPointDone(x: number, y: number): void {
  set({
    blobs: state.blobs.map((b) =>
      !b.done && Math.abs(b.x - x) < 0.5 && Math.abs(b.y - y) < 0.5
        ? { ...b, done: true }
        : b,
    ),
  });
}

export function setStudyDone(result: PointStudyResult): void {
  set({
    studyPending: false,
    studyRun: null,
    study: result,
    expanded: true,
    blobs: state.blobs.map((b) => (b.selected ? { ...b, done: true } : b)),
  });
}

export function setStudyFailed(): void {
  set({ studyPending: false, studyRun: null });
}

export function setMapDone(result: EdsMapResult): void {
  set({
    mapPending: false,
    mapRun: null,
    map: result,
    roi: result.roi ?? state.roi,
    expanded: true,
  });
}
