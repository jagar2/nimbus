import {
  CALIBRATE_EXPLAINER,
  acquireGateFor,
  calibrateTargeting,
  formatResponse,
} from '../drive';
import { useAppState, type CalSummary } from '../store';
import { formatAge } from '../viewport/staleness';
import './rail.css';

const RUNNING_WORD: Record<string, string> = {
  beam: 'calibrating… beam shift',
  stage: 'calibrating… stage',
};

export interface CalibrateTargetingButtonProps {
  className?: string;
}

export function CalibrateTargetingButton({ className }: CalibrateTargetingButtonProps) {
  const state = useAppState();
  const gate = acquireGateFor(state, 'calibrate_targeting');
  const run = state.calibrationRun;
  const running = run !== null && run.status === 'running';
  const word = running ? (run.stage ? RUNNING_WORD[run.stage] : 'calibrating…') : null;

  return (
    <button
      type="button"
      className={className ?? 'btn btn--ghost btn--sm'}
      disabled={gate !== null || running}
      title={gate ?? CALIBRATE_EXPLAINER}
      onClick={calibrateTargeting}
    >
      {word ?? 'Calibrate targeting'}
    </button>
  );
}

function Summary({ name, summary }: { name: string; summary: CalSummary | null }) {
  if (summary === null) {
    return (
      <div className="cal-row">
        <span className="cal-row__name">{name}</span>
        <span className="cal-row__empty">not measured</span>
      </div>
    );
  }
  return (
    <div className="cal-row">
      <span className="cal-row__name">{name}</span>
      <span className="cal-row__age">{formatAge(Math.max(0, Date.now() / 1000 - summary.at))}</span>
      <span className="cal-row__resp mono">x → {formatResponse(summary.xResponseM)}</span>
      <span className="cal-row__resp mono">y → {formatResponse(summary.yResponseM)}</span>
    </div>
  );
}

export default function CalibrateTargetingPanel() {
  const state = useAppState();
  const run = state.calibrationRun;

  return (
    <div className="cal">
      <div className="cal-head">
        <span className="section-sublabel">TARGETING</span>
        <CalibrateTargetingButton className="btn btn--ghost btn--xs cal-btn" />
      </div>
      <p className="cal-note">{CALIBRATE_EXPLAINER}</p>
      <Summary name="Beam shift" summary={state.calibration.beam} />
      <Summary name="Stage" summary={state.calibration.stage} />
      {run !== null && run.status === 'error' && (
        <p className="cal-error" role="status">
          {run.reason ?? 'The kernel refused the calibration without giving a reason.'}
        </p>
      )}
    </div>
  );
}
