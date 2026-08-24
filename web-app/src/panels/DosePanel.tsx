import { useEffect, useState } from 'react';
import { useAppState } from '../store';
import './panels.css';
import './drive.css';

/**
 * The dose guardrail: how long the beam stays on the sample before `attend()`
 * stops acquiring by itself. The number arrives once per frame, so it is
 * counted down locally in between — otherwise a 2 s frame cadence would make a
 * countdown that only moves every other second.
 */

function mmss(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

export default function DosePanel() {
  const { dose, busy } = useAppState();
  const { autoStopInSec, beamOn } = dose;

  // Anchor: the value we were told, and when we were told it.
  const [tick, setTick] = useState(() => Date.now() / 1000);
  const [anchor, setAnchor] = useState(() => ({ at: Date.now() / 1000, value: autoStopInSec }));

  useEffect(() => {
    setAnchor({ at: Date.now() / 1000, value: autoStopInSec });
    setTick(Date.now() / 1000);
  }, [autoStopInSec]);

  useEffect(() => {
    if (autoStopInSec == null || !beamOn) return;
    const id = window.setInterval(() => setTick(Date.now() / 1000), 500);
    return () => window.clearInterval(id);
  }, [autoStopInSec, beamOn]);

  const counting = anchor.value != null && beamOn;
  const remaining = counting ? Math.max(0, anchor.value! - (tick - anchor.at)) : null;

  // The window we are counting down over: the largest remaining time we have
  // seen for this run, which is the deadline the operator set.
  const [span, setSpan] = useState(0);
  useEffect(() => {
    if (autoStopInSec == null) setSpan(0);
    else setSpan((prev) => Math.max(prev, autoStopInSec));
  }, [autoStopInSec]);

  const fraction = counting && span > 0 ? Math.min(1, Math.max(0, remaining! / span)) : 0;

  return (
    <section className="panel">
      <header className="panel-head">
        <span className="panel-eyebrow">Dose guardrail</span>
      </header>
      <div className="panel-body">
        {busy && (
          <p className="dose-copy">
            Kernel busy — {busy.command}
            {busy.expectedS !== null ? ` · about ${mmss(busy.expectedS)}` : ''}. State
            updates resume when it finishes.
          </p>
        )}
        {counting ? (
          <>
            <span className="dose-count">{mmss(remaining!)}</span>
            <div className="dose-bar">
              <div className="dose-bar-fill" style={{ width: `${(fraction * 100).toFixed(1)}%` }} />
            </div>
            <p className="dose-copy">
              Live view auto-stops in {mmss(remaining!)} — the beam is on the sample. Remote blank
              unavailable until NIMB-10.
            </p>
          </>
        ) : (
          <p className="dose-copy is-idle">
            {beamOn
              ? 'No auto-stop set — the beam stays on until the notebook stops it.'
              : 'Beam not reported on the sample. A dose limit appears here when attend() runs with max_seconds.'}
          </p>
        )}
      </div>
    </section>
  );
}
