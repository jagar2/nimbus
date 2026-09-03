/**
 * Keyboard driving, inherited from the terminal recentring loop that this app
 * replaces: hands on WASD, eyes on the frame.
 *
 * Four safety properties matter more than the bindings themselves:
 *
 * - The gate is checked at dispatch time, not at install time. Holding W while
 *   the pen is taken away, or while the view crosses the stale threshold, stops
 *   moving the stage on the very next repeat — auto-repeat is just more
 *   keydowns, and each one asks again.
 * - Typing never drives. While focus is in a text field the bindings are off —
 *   but Esc is read *before* that rule, because leaving a field is itself the
 *   thing Esc should do there.
 * - A held key is rate-limited and backpressured. The OS repeat rate is a
 *   property of the operator's keyboard settings, not of what the microscope
 *   can absorb; left unchecked it turns a leaned-on key into a queue of stage
 *   moves that keep executing long after the key comes up.
 * - A modal dialog absorbs the keyboard. If a decision is on screen, keystrokes
 *   belong to that decision and not to the scope.
 */

import { useSyncExternalStore } from 'react';
import { releasePen } from './api';
import {
  acquireFrame,
  canAcquireNow,
  canMoveNow,
  canToggleLiveNow,
  cyclePreset,
  nudgeBeamShift,
  nudgeDefocus,
  nudgeStage,
  toggleLive,
} from './drive';
import { pendingFromThisTab, store } from './store';

/* ------------------------------------------------- overlay and modality --- */

let overlayOpen = false;
let modalOpen = false;
const listeners = new Set<() => void>();

function emit(): void {
  for (const cb of listeners) cb();
}

const overlayStore = {
  get(): boolean {
    return overlayOpen;
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => {
      listeners.delete(cb);
    };
  },
};

export function useShortcutOverlay(): boolean {
  return useSyncExternalStore(overlayStore.subscribe, overlayStore.get, overlayStore.get);
}

export function setShortcutOverlay(open: boolean): void {
  if (open === overlayOpen) return;
  overlayOpen = open;
  emit();
}

/**
 * Told by whatever puts a modal on screen (today: break glass).
 *
 * While one is open the driving keys are dead. An operator reading a dialog
 * about interrupting someone else's experiment is not, at that moment, driving,
 * and a stray W behind the scrim would move a stage they cannot see.
 */
export function setModalOpen(open: boolean): void {
  modalOpen = open;
}

/** True when something on screen owns the keyboard. */
function blocking(): boolean {
  return overlayOpen || modalOpen;
}

/* ------------------------------------------------------------ bindings --- */

export interface Shortcut {
  keys: string;
  what: string;
}

/** Single source of truth for the bindings and for the overlay that lists them. */
export const SHORTCUTS: Shortcut[] = [
  {
    keys: 'W A S D',
    what: 'nudge the stage by one step (screen directions once targeting is calibrated)',
  },
  { keys: '⇧ + arrows', what: 'nudge the beam shift — fine, no backlash' },
  { keys: 'Q  E', what: 'defocus one step under / over' },
  { keys: '[  ]', what: 'coarser / finer step preset' },
  { keys: 'F', what: 'acquire a single frame (costs dose)' },
  { keys: 'Space', what: 'pause / resume live scanning' },
  { keys: 'Esc', what: 'close this, leave a text field, or release the pen' },
  { keys: '?', what: 'this list' },
];

function typing(): boolean {
  const el = document.activeElement as HTMLElement | null;
  if (!el) return false;
  if (el.isContentEditable) return true;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

/* --------------------------------------------------- repeat and backpressure --- */

/**
 * One movement dispatch per key per this many milliseconds.
 *
 * Auto-repeat fires at whatever rate the operator's OS is set to — commonly
 * 30 Hz. At the coarse preset that is 60 µm of stage travel a second from a key
 * that felt like a nudge. 200 ms is fast enough to feel continuous when held
 * and slow enough that every step is one the operator can see land.
 */
const REPEAT_MS = 200;

/**
 * Stop dispatching once this many of our commands are still in flight.
 *
 * The throttle bounds how fast we *ask*; this bounds how far ahead of the
 * microscope we are allowed to get. Without it a scope that is slower than
 * 5 Hz accumulates a backlog that keeps moving the stage after the operator has
 * stopped pressing — the single most alarming thing remote driving can do.
 */
const MAX_IN_FLIGHT = 4;

const lastDispatch = new Map<string, number>();

/** True when this movement key may fire now, and records that it did. */
function takeMovementSlot(id: string): boolean {
  if (pendingFromThisTab() > MAX_IN_FLIGHT) return false;
  const now = Date.now();
  const previous = lastDispatch.get(id);
  if (previous !== undefined && now - previous < REPEAT_MS) return false;
  lastDispatch.set(id, now);
  return true;
}

/** Movement bindings: gate, throttle and backpressure all apply. */
function movement(ev: KeyboardEvent, id: string, run: () => void): void {
  ev.preventDefault();
  if (!canMoveNow()) return;
  if (!takeMovementSlot(id)) return;
  run();
}

function handle(ev: KeyboardEvent): void {
  if (ev.ctrlKey || ev.metaKey || ev.altKey) return;

  // Esc is read before the typing guard. Inside a text field the first Esc
  // leaves the field and the second releases the pen: releasing while the
  // operator is mid-word in a reason box would be a surprise, and an Esc that
  // does nothing at all would train them to press it twice as a habit.
  if (ev.key === 'Escape') {
    if (overlayOpen) {
      ev.preventDefault();
      setShortcutOverlay(false);
      return;
    }
    // A modal handles its own Escape (and its own focus); leave it alone.
    if (modalOpen) return;
    if (typing()) {
      ev.preventDefault();
      (document.activeElement as HTMLElement | null)?.blur();
      return;
    }
    if (store.get().penMine) {
      ev.preventDefault();
      void releasePen();
    }
    return;
  }

  if (typing()) return;

  // The overlay works whatever the gate says: it is how you get out of a state,
  // not how you get into one.
  if (ev.key === '?') {
    ev.preventDefault();
    setShortcutOverlay(!overlayOpen);
    return;
  }

  // Everything below either drives the scope or configures how it drives, and
  // none of it belongs to a screen with a dialog on it.
  if (blocking()) return;

  if (ev.key === '[' || ev.key === ']') {
    ev.preventDefault();
    cyclePreset(ev.key === '[' ? -1 : 1);
    return;
  }

  if (ev.shiftKey) {
    switch (ev.key) {
      case 'ArrowUp':
        return movement(ev, 'beam-up', () => nudgeBeamShift(0, 1));
      case 'ArrowDown':
        return movement(ev, 'beam-down', () => nudgeBeamShift(0, -1));
      case 'ArrowLeft':
        return movement(ev, 'beam-left', () => nudgeBeamShift(-1, 0));
      case 'ArrowRight':
        return movement(ev, 'beam-right', () => nudgeBeamShift(1, 0));
      default:
        break;
    }
  }

  switch (ev.key.toLowerCase()) {
    case 'w':
      return movement(ev, 'stage-up', () => nudgeStage(0, 1));
    case 's':
      return movement(ev, 'stage-down', () => nudgeStage(0, -1));
    case 'a':
      return movement(ev, 'stage-left', () => nudgeStage(-1, 0));
    case 'd':
      return movement(ev, 'stage-right', () => nudgeStage(1, 0));
    case 'q':
      return movement(ev, 'defocus-under', () => nudgeDefocus(-1));
    case 'e':
      return movement(ev, 'defocus-over', () => nudgeDefocus(1));
    case ' ':
      // Always swallowed, gate or no gate: Space scrolls the page, and a
      // console that jumps under the operator because the pen was elsewhere is
      // its own small emergency.
      ev.preventDefault();
      // Auto-repeat would flip live on and off as fast as the key repeats, each
      // flip re-blanking or re-exposing the sample. One press, one decision.
      if (ev.repeat) return;
      if (!canToggleLiveNow()) return;
      toggleLive();
      return;
    case 'f':
      ev.preventDefault();
      // Never on auto-repeat. Acquisition costs dose on the sample, so it takes
      // one deliberate press per frame — a leaned-on F must not burn a series
      // of exposures into the specimen.
      if (ev.repeat) return;
      if (!canAcquireNow()) return;
      acquireFrame();
      return;
    default:
      break;
  }
}

/** Idempotent enough for StrictMode's double-invoked effects. */
export function installKeyboard(): () => void {
  window.addEventListener('keydown', handle);
  return () => window.removeEventListener('keydown', handle);
}
