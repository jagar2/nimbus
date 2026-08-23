import { DWELL_MAX_US, DWELL_MIN_US } from '../acquisition';
import { formatSeconds } from '../eds';
import {
  ALPHA_MAX_DEG,
  ALPHA_MIN_DEG,
  MAX_TILTS,
  NOTE_MAX,
  STEP_MAX_DEG,
  STEP_MIN_DEG,
  clearResult,
  formError,
  formatDeg,
  formatStepDeg,
  roughSeconds,
  setAlphaEndDeg,
  setAlphaStartDeg,
  setAlphaStepDeg,
  setAutofocus,
  setDwellUs,
  setNote,
  startTiltSeries,
  tiltCount,
  tomoState,
  useTomo,
  type TiltResult,
} from '../tomo';
import { NumberField } from './EdsControls';
import './eds.css';
import './workflows.css';

const TERMINAL_WORD: Record<TiltResult['status'], string> = {
  done: 'Series complete',
  aborted: 'Series aborted',
  error: 'Series failed',
};

function ResultCard({ result }: { result: TiltResult }) {
  return (
    <div className="eds-roi wf-result" data-status={result.status} role="status">
      <div className="eds-roi-line">
        <span className="eds-roi-label">{result.status === 'done' ? 'Done' : 'Ended'}</span>
        <span className="eds-roi-value">
          {result.status === 'done'
            ? `${result.n} frames`
            : `aborted at ${result.i}/${result.n}`}
        </span>
      </div>
      <div className="eds-roi-line">
        <span className="eds-roi-label">Run</span>
        <span className="eds-roi-value">{result.runId ?? 'run id unknown'}</span>
      </div>
      <p className="panel-caption">
        {result.status === 'error'
          ? 'The companion reported an error — the audit log below is the record of what happened.'
          : `${TERMINAL_WORD[result.status]} — archived as run ${result.runId ?? 'id unknown'}.`}
      </p>
      <div className="eds-roi-actions">
        <button type="button" className="btn" title="Dismiss this result" onClick={clearResult}>
          Dismiss
        </button>
      </div>
    </div>
  );
}

export default function TomoControls({
  gate,
  running,
}: {
  gate: string | null;
  running: boolean;
}) {
  const tomo = useTomo();
  const n = tiltCount(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.alphaStepDeg);
  const invalid = formError(tomo);
  const busy = running || tomo.pending;

  return (
    <div className="eds-controls">
      <div className="eds-field-row">
        <NumberField
          id="tomo-alpha-start"
          label="α start"
          unit="°"
          value={tomo.alphaStartDeg}
          min={ALPHA_MIN_DEG}
          max={ALPHA_MAX_DEG}
          disabled={busy}
          commit={setAlphaStartDeg}
          read={() => tomoState().alphaStartDeg}
        />
        <NumberField
          id="tomo-alpha-end"
          label="α end"
          unit="°"
          value={tomo.alphaEndDeg}
          min={ALPHA_MIN_DEG}
          max={ALPHA_MAX_DEG}
          disabled={busy}
          commit={setAlphaEndDeg}
          read={() => tomoState().alphaEndDeg}
        />
      </div>
      <div className="eds-field-row">
        <NumberField
          id="tomo-alpha-step"
          label="α step"
          unit="°"
          value={tomo.alphaStepDeg}
          min={STEP_MIN_DEG}
          max={STEP_MAX_DEG}
          disabled={busy}
          commit={setAlphaStepDeg}
          read={() => tomoState().alphaStepDeg}
        />
        <NumberField
          id="tomo-dwell"
          label="Dwell"
          unit="µs"
          value={tomo.dwellUs}
          min={DWELL_MIN_US}
          max={DWELL_MAX_US}
          disabled={busy}
          commit={setDwellUs}
          read={() => tomoState().dwellUs}
        />
      </div>

      <div className="eds-field">
        <span className="eds-field-label">Autofocus</span>
        <button
          type="button"
          className="btn wf-toggle"
          aria-pressed={tomo.autofocus}
          disabled={busy}
          title="Refocus at every tilt before the frame is taken"
          onClick={() => setAutofocus(!tomo.autofocus)}
        >
          {tomo.autofocus ? 'On · refocus each tilt' : 'Off · focus set once'}
        </button>
      </div>

      <div className="eds-field">
        <label className="eds-field-label" htmlFor="tomo-note">
          Note
        </label>
        <input
          id="tomo-note"
          className="eds-note"
          type="text"
          autoComplete="off"
          spellCheck={false}
          maxLength={NOTE_MAX}
          placeholder="run note — saved with the run"
          value={tomo.note}
          onChange={(ev) => setNote(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === 'Escape') {
              ev.preventDefault();
              ev.stopPropagation();
              (ev.target as HTMLInputElement).blur();
            }
          }}
        />
      </div>

      <div className="eds-roi">
        <div className="eds-roi-line">
          <span className="eds-roi-label">Series</span>
          <span className="eds-roi-value">
            {n} tilts · {formatDeg(tomo.alphaStartDeg)} → {formatDeg(tomo.alphaEndDeg)} in{' '}
            {formatStepDeg(tomo.alphaStepDeg)} steps
          </span>
        </div>
        <div className="eds-roi-line">
          <span className="eds-roi-label">Rough</span>
          <span className="eds-roi-value">
            ~{formatSeconds(roughSeconds(n))} · {formatSeconds(roughSeconds(1))} per tilt
          </span>
        </div>
        <div className="eds-roi-actions">
          <button
            type="button"
            className="btn btn--primary"
            disabled={gate !== null || busy || invalid !== null}
            title={gate ?? invalid ?? 'Start the series — the stage tilts and the beam runs'}
            onClick={startTiltSeries}
          >
            {busy ? 'Running…' : `Start series · ${n} tilts`}
          </button>
        </div>
        <p className="panel-caption">
          Costs dose — {n} frames at {tomo.dwellUs} µs per pixel, plus a tracking frame at every
          tilt. The estimate is rough: it assumes {roughSeconds(1)} s per tilt and ignores stage
          settling.
        </p>
      </div>

      {invalid !== null && (
        <p className="drive-status" role="status">
          {invalid}
        </p>
      )}

      {tomo.result && <ResultCard result={tomo.result} />}

      <p className="drive-status">
        Teach-and-track feed-forward and beam-shift calibration stay notebook-side — a
        browser-launched series runs with residual tracking and autofocus only.
      </p>

      {gate !== null && (
        <p className="drive-status" role="status">
          {gate}
        </p>
      )}

      <p className="panel-caption">
        Up to {MAX_TILTS} tilts per series. Live frames pause while the series runs — the ageing
        viewport is the series, not a fault.
      </p>
    </div>
  );
}
