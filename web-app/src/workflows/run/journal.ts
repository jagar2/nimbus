import { useSyncExternalStore } from 'react';
import { randomId } from '../../store';
import { formatDeg, tomoStore } from '../../tomo';
import { subscribeTeachReview, teachReviewState, teachWaitKey } from './review';

export type JournalTone = 'machine' | 'human' | 'good' | 'bad';

export interface JournalEntry {
  id: string;
  t: number;
  text: string;
  tone: JournalTone;
}

export const JOURNAL_CAP = 60;

let entries: JournalEntry[] = [];
const listeners = new Set<() => void>();

const journalStore = {
  get(): JournalEntry[] {
    return entries;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

export function useJournal(): JournalEntry[] {
  return useSyncExternalStore(journalStore.subscribe, journalStore.get, journalStore.get);
}

function push(text: string, tone: JournalTone): void {
  entries = [{ id: randomId(), t: Date.now() / 1000, text, tone }, ...entries].slice(
    0,
    JOURNAL_CAP,
  );
  for (const cb of listeners) cb();
}

function angle(deg: number | null): string {
  return deg === null ? 'an unreported angle' : formatDeg(deg);
}

let seenTeachPending = false;
let seenTiltPending = false;
let seenTeachStep = '';
let seenTiltStep = '';
let seenTeachResult: unknown = null;
let seenTiltResult: unknown = null;
let seenWait = '';

function scan(): void {
  const tomo = tomoStore.get();

  if (tomo.teachPending && !seenTeachPending) push('teach pass requested', 'machine');
  seenTeachPending = tomo.teachPending;
  if (tomo.pending && !seenTiltPending) push('tilt series requested', 'machine');
  seenTiltPending = tomo.pending;

  const teachRun = tomo.teachRun;
  const teachStep = teachRun === null ? '' : `${teachRun.runId ?? ''}:${teachRun.i}`;
  if (teachStep !== '' && teachStep !== seenTeachStep) {
    push(
      `anchor ${teachRun!.i} of ${teachRun!.n} · tilted to ${angle(teachRun!.alphaDeg)} and settled`,
      'machine',
    );
  }
  seenTeachStep = teachStep;

  const run = tomo.run;
  const tiltStep = run === null ? '' : `${run.runId ?? ''}:${run.i}`;
  if (tiltStep !== '' && tiltStep !== seenTiltStep) {
    push(`tilt ${run!.i} of ${run!.n} · acquiring at ${angle(run!.alphaDeg)}`, 'machine');
  }
  seenTiltStep = tiltStep;

  if (tomo.teachResult !== seenTeachResult) {
    seenTeachResult = tomo.teachResult;
    const result = tomo.teachResult;
    if (result !== null) {
      push(
        `teach pass ${result.status} at anchor ${result.i} of ${result.n}`,
        result.status === 'done' ? 'good' : 'bad',
      );
    }
  }

  if (tomo.result !== seenTiltResult) {
    seenTiltResult = tomo.result;
    const result = tomo.result;
    if (result !== null) {
      push(
        `tilt series ${result.status} at tilt ${result.i} of ${result.n}`,
        result.status === 'done' ? 'good' : 'bad',
      );
    }
  }

  const awaiting = teachReviewState().awaiting;
  const key = awaiting === null ? '' : teachWaitKey(awaiting);
  if (key !== '' && key !== seenWait) {
    push(
      `anchor ${awaiting!.i} of ${awaiting!.n} at ${angle(awaiting!.alphaDeg)} — waiting for you` +
        (awaiting!.attempt > 1 ? ` (attempt ${awaiting!.attempt})` : ''),
      'human',
    );
  }
  seenWait = key;
}

let watching = false;
let unwatch: Array<() => void> = [];

export function watchJournal(): void {
  if (watching) return;
  watching = true;
  scan();
  unwatch = [tomoStore.subscribe(scan), subscribeTeachReview(scan)];
}

export function unwatchJournal(): void {
  for (const off of unwatch) off();
  unwatch = [];
  watching = false;
}

if (import.meta.hot) {
  import.meta.hot.dispose(() => {
    unwatchJournal();
  });
}
