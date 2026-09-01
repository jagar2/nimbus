import type { ReactNode } from 'react';
import DrivePanel from './DrivePanel';
import { useTeachReview } from '../workflows/run/review';

export interface RailPromotion {
  label: string;
  note: string;
  node: ReactNode;
}

export function useRailPromotion(): RailPromotion | null {
  const { awaiting } = useTeachReview();
  if (awaiting === null) return null;
  return {
    label: 'NEEDS YOU',
    note: `anchor ${awaiting.i} of ${awaiting.n}`,
    node: <DrivePanel />,
  };
}
