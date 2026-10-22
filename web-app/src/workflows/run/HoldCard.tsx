import { useEffect, useRef } from 'react';
import { AlertIcon, PlayIcon } from '../../icons';
import { setTab, useAppState } from '../../store';
import {
  formatDeg,
  holdGateReason,
  resumeTiltSeries,
  type TiltHoldAction,
  type TiltRun,
} from '../../tomo';

export interface HoldCardProps {
  run: TiltRun;
  sending: TiltHoldAction | null;
  refused: string | null;
}

export default function HoldCard({ run, sending, refused }: HoldCardProps) {
  const app = useAppState();
  const primaryRef = useRef<HTMLButtonElement | null>(null);

  const gate = holdGateReason(app);
  const locked = gate !== null || sending !== null;
  const notice = gate ?? refused;
  const alpha = run.alphaDeg === null ? null : formatDeg(run.alphaDeg);
  const planned = run.holds.length;

  useEffect(() => {
    primaryRef.current?.focus();
  }, []);

  return (
    <section className="handoff hold" aria-label="Series hold">
      <div className="handoff__alert" role="alert">
        <div className="handoff__head">
          <span className="pill pill--amber">
            <span className="pill__dot pill__dot--live" />
            needs you
          </span>
          <span className="handoff__count mono">
            tilt {run.i} / {run.n}
          </span>
        </div>

        <h2 className="handoff__title">
          Holding at tilt {run.i} of {run.n}
          {alpha === null ? '' : ` · α = ${alpha}`}
        </h2>
      </div>

      <p className="handoff__body">
        The stage is parked and the beam is blanked. Collect EDS from the LIVE tab on the image
        already there, or use Velox, then resume. Acquiring a frame first is optional, for a fresher
        picture after unblanking.
      </p>

      <div className="handoff__stats">
        <div className="handoff__stat">
          <span className="handoff__stat-label">ALPHA</span>
          <span className="handoff__stat-value mono">{alpha ?? '—'}</span>
        </div>
        <div className="handoff__stat">
          <span className="handoff__stat-label">PLANNED HOLDS</span>
          <span className="handoff__stat-value mono">{planned}</span>
        </div>
      </div>

      <div className="handoff__acts">
        <button
          type="button"
          ref={primaryRef}
          className="btn btn--primary btn--lg btn--block"
          aria-disabled={locked}
          title={notice ?? undefined}
          onClick={() => {
            if (locked) return;
            resumeTiltSeries();
          }}
        >
          <PlayIcon size={13} />
          {sending === 'resume' ? 'Resuming…' : 'Resume series'}
        </button>
        <button
          type="button"
          className="btn btn--ghost btn--md btn--block"
          onClick={() => setTab('live')}
        >
          Go to the LIVE tab
        </button>
      </div>

      {notice !== null && (
        <p className="handoff__gate" role="status">
          <AlertIcon size={14} />
          {notice}
        </p>
      )}
    </section>
  );
}
