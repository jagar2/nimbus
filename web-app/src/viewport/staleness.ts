/**
 * Frame age, ticked at 10 Hz — the safety anchor of the whole console.
 *
 * Age is measured from `meta.localArrivedAt`, the moment this browser received
 * the frame, not from the kernel's `ts` or the companion's `receivedAt`. Those
 * two clocks belong to other machines: a kernel running five minutes ahead
 * would make a frozen frame read as fresh for five minutes. The acquisition
 * timestamp is still shown in the header — it is for reading, not for judging
 * whether the image is current.
 */

import { useEffect, useState } from 'react';
import { useAppState } from '../store';

export type StalenessLevel = 'fresh' | 'aging' | 'stale';

/** Seconds. Constant for now; a tilt series cadence will parameterise these. */
export const AGING_AFTER_S = 5;
export const STALE_AFTER_S = 30;

export function levelForAge(ageSec: number): StalenessLevel {
  if (ageSec < AGING_AFTER_S) return 'fresh';
  if (ageSec < STALE_AFTER_S) return 'aging';
  return 'stale';
}

export interface FrameAge {
  ageSec: number | null;
  level: StalenessLevel | null;
}

export function useFrameAge(): FrameAge {
  const { frame } = useAppState();
  const arrivedAt = frame ? frame.meta.localArrivedAt : null;
  const [now, setNow] = useState(() => Date.now() / 1000);

  useEffect(() => {
    if (arrivedAt == null) return;
    setNow(Date.now() / 1000);
    const id = window.setInterval(() => setNow(Date.now() / 1000), 100);
    return () => window.clearInterval(id);
  }, [arrivedAt]);

  if (arrivedAt == null) return { ageSec: null, level: null };
  const elapsed = now - arrivedAt;
  // Same clock at both ends, so only a mid-session system clock change can make
  // this negative; a frame is never younger than zero.
  if (!Number.isFinite(elapsed)) return { ageSec: NaN, level: 'stale' };
  const ageSec = Math.max(0, elapsed);
  return { ageSec, level: levelForAge(ageSec) };
}

/**
 * "0.4 s ago" below 10 s, "47 s ago" below a minute, then "3 m 12 s ago".
 * An age we cannot compute is said out loud rather than rendered as NaN.
 */
export function formatAge(ageSec: number): string {
  if (!Number.isFinite(ageSec)) return 'age unknown';
  if (ageSec < 10) return `${ageSec.toFixed(1)} s ago`;
  // Round the whole age first: rounding minutes and seconds apart yields "1 m 60 s",
  // and rounding before the minute test keeps 59.7 s from printing as "60 s".
  const total = Math.round(ageSec);
  if (total < 60) return `${total} s ago`;
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m} m ${s.toString().padStart(2, '0')} s ago`;
}
