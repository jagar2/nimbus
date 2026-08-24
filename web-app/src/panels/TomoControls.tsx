import { DWELL_MAX_US, DWELL_MIN_US } from '../acquisition';
import { formatSeconds } from '../eds';
import { useAppState } from '../store';
import {
  ALPHA_MAX_DEG,
  ALPHA_MIN_DEG,
  ANCHOR_STEP_MAX_DEG,
  ANCHOR_STEP_MIN_DEG,
  MAX_ANCHORS,
  MAX_TILTS,
  NOTE_MAX,
  STEP_MAX_DEG,
  STEP_MIN_DEG,
  anchorCount,
  anchorOverlapWarning,
  clearResult,
  clearTeachResult,
  formError,
  formatDeg,
  formatStepDeg,
  modelAgeSeconds,
  roughSeconds,
  setAfDwellUs,
  setAlphaEndDeg,
  setAlphaStartDeg,
  setAlphaStepDeg,
  setAnchorStepDeg,
  setAutofocus,
  setDwellUs,
  setMode,
  setNote,
  setTeachAutofocus,
  setTeachDwellUs,
  startTeachPass,
  startTiltSeries,
  taughtGateReason,
  teachFormError,
  teachSeconds,
  tiltCount,
  tomoState,
  useTomo,
  type TeachModel,
  type TiltResult,
  type TomoMode,
} from '../tomo';
import { NumberField } from './EdsControls';
import './eds.css';
import './workflows.css';

const TERMINAL_WORD: Record<TiltResult['status'], string> = {
  done: 'Series complete',
  aborted: 'Series aborted',
  error: 'Series failed',
};

const TEACH_TERMINAL_WORD: Record<TiltResult['status'], string> = {
  done: 'Teach pass complete',
  aborted: 'Teach pass aborted',
  error: 'Teach pass failed',
};

const MODES: { mode: TomoMode; label: string; title: string }[] = [
  {
    mode: 'direct',
    label: 'Direct',
    title:
      'Track from frame to frame only — no teach pass, and the stage gets no help beyond the residual correction',
  },
  {
    mode: 'taught',
    label: 'Teach-then-track',
    title:
      'Walk the range once to learn where the stage has to sit, then feed that forward at every tilt of the series',
  },
];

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

function TeachResultCard({ result }: { result: TiltResult }) {
  return (
    <div className="eds-roi wf-result" data-status={result.status} role="status">
      <div className="eds-roi-line">
        <span className="eds-roi-label">{result.status === 'done' ? 'Taught' : 'Ended'}</span>
        <span className="eds-roi-value">
          {result.status === 'done'
            ? `${result.n} anchors`
            : `stopped at ${result.i}/${result.n}`}
        </span>
      </div>
      <p className="panel-caption">
        {result.status === 'done'
          ? `${TEACH_TERMINAL_WORD[result.status]} — archived as run ${result.runId ?? 'id unknown'}.`
          : 'A pass that did not finish teaches nothing usable: the model was discarded and the frames it took are archived as an incomplete run.'}
      </p>
      <div className="eds-roi-actions">
        <button type="button" className="btn" title="Dismiss this result" onClick={clearTeachResult}>
          Dismiss
        </button>
      </div>
    </div>
  );
}

function ModelCard({ model, busy }: { model: TeachModel; busy: boolean }) {
  return (
    <div className="eds-roi wf-model">
      <div className="eds-roi-line">
        <span className="eds-roi-label">Model</span>
        <span className="eds-roi-value">
          {model.nAnchors} anchors · {formatDeg(model.alphaMinDeg)} → {formatDeg(model.alphaMaxDeg)}{' '}
          ({model.direction}wards)
        </span>
      </div>
      <div className="eds-roi-line">
        <span className="eds-roi-label">Taught</span>
        <span className="eds-roi-value">
          {formatSeconds(modelAgeSeconds(model))} ago
          {model.magKx !== null ? ` · ${model.magKx} kx` : ''}
        </span>
      </div>
      <div className="eds-roi-line">
        <span className="eds-roi-label">Run</span>
        <span className="eds-roi-value">{model.runId ?? 'run id unknown'}</span>
      </div>
      <p className="panel-caption">
        Held by the kernel, not by this tab — it survives a reload and is lost when{' '}
        <code>attend()</code> stops. Re-teach after any stage reseat, a magnification change, or
        anything else that moves the feature.
      </p>
      <div className="eds-roi-actions">
        <button
          type="button"
          className="btn"
          disabled={busy}
          title="Run the teach pass again and replace this model"
          onClick={startTeachPass}
        >
          Re-teach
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
  const app = useAppState();
  const n = tiltCount(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.alphaStepDeg);
  const anchors = anchorCount(tomo);
  const invalid = formError(tomo);
  const teachInvalid = teachFormError(tomo);
  const teaching = tomo.teachRun !== null || tomo.teachPending;
  const busy = running || tomo.pending || teaching;
  const taught = tomo.mode === 'taught';
  const taughtGate = taught ? taughtGateReason(tomo) : null;
  const overlap = anchorOverlapWarning(tomo, app.frame);
  const calibrated = app.capabilities.beam_calibrated === true;

  return (
    <div className="eds-controls">
      <div className="segmented" role="group" aria-label="Tomography mode">
        {MODES.map((entry) => (
          <button
            key={entry.mode}
            type="button"
            className="segment"
            aria-pressed={tomo.mode === entry.mode}
            disabled={busy}
            title={entry.title}
            onClick={() => setMode(entry.mode)}
          >
            <span className="segment-name">{entry.label}</span>
          </button>
        ))}
      </div>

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

      {taught && (
        <div className="eds-roi wf-teach">
          <div className="eds-roi-line">
            <span className="eds-roi-label">Teach</span>
            <span className="eds-roi-value">
              {anchors} anchors · {formatDeg(tomo.alphaStartDeg)} → {formatDeg(tomo.alphaEndDeg)} in{' '}
              {formatStepDeg(tomo.anchorStepDeg)} steps
            </span>
          </div>

          <div className="eds-field-row">
            <NumberField
              id="tomo-anchor-step"
              label="Anchor step"
              unit="°"
              value={tomo.anchorStepDeg}
              min={ANCHOR_STEP_MIN_DEG}
              max={ANCHOR_STEP_MAX_DEG}
              disabled={busy}
              commit={setAnchorStepDeg}
              read={() => tomoState().anchorStepDeg}
            />
            <NumberField
              id="tomo-teach-dwell"
              label="Anchor dwell"
              unit="µs"
              value={tomo.teachDwellUs}
              min={DWELL_MIN_US}
              max={DWELL_MAX_US}
              disabled={busy}
              commit={setTeachDwellUs}
              read={() => tomoState().teachDwellUs}
            />
          </div>
          <div className="eds-field-row">
            <NumberField
              id="tomo-af-dwell"
              label="Focusing dwell"
              unit="µs"
              value={tomo.afDwellUs}
              min={DWELL_MIN_US}
              max={DWELL_MAX_US}
              disabled={busy}
              commit={setAfDwellUs}
              read={() => tomoState().afDwellUs}
            />
            <div className="eds-field">
              <span className="eds-field-label">Focus anchors</span>
              <button
                type="button"
                className="btn wf-toggle"
                aria-pressed={tomo.teachAutofocus}
                disabled={busy}
                title="Refocus at every anchor, and record the focus in the model"
                onClick={() => setTeachAutofocus(!tomo.teachAutofocus)}
              >
                {tomo.teachAutofocus ? 'On' : 'Off'}
              </button>
            </div>
          </div>

          <div className="eds-roi-actions">
            <button
              type="button"
              className="btn"
              disabled={gate !== null || busy || teachInvalid !== null}
              title={
                gate ??
                teachInvalid ??
                'Walk the range once, recentering at each anchor — the model it learns is what the series feeds forward'
              }
              onClick={startTeachPass}
            >
              {teaching ? 'Teaching…' : `Teach · ${anchors} anchors`}
            </button>
          </div>
          <p className="panel-caption">
            Costs dose — {anchors} anchor frames at {tomo.teachDwellUs} µs per pixel, plus a
            recentering frame at each and{' '}
            {tomo.teachAutofocus ? `a focus sweep at ${tomo.afDwellUs} µs` : 'no focus sweep'}. Rough:
            ~{formatSeconds(teachSeconds(anchors))}, at {teachSeconds(1)} s per anchor.
          </p>
          {teachInvalid !== null && (
            <p className="drive-status" role="status">
              {teachInvalid}
            </p>
          )}
          {overlap !== null && (
            <p className="drive-status" role="status">
              {overlap}
            </p>
          )}
        </div>
      )}

      {taught && tomo.teachModel !== null && <ModelCard model={tomo.teachModel} busy={busy} />}
      {taught && tomo.teachResult && <TeachResultCard result={tomo.teachResult} />}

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
            disabled={gate !== null || busy || invalid !== null || taughtGate !== null}
            title={
              gate ??
              invalid ??
              taughtGate ??
              (taught
                ? 'Run the series, feeding the taught stage positions forward at every tilt'
                : 'Start the series — the stage tilts and the beam runs')
            }
            onClick={startTiltSeries}
          >
            {busy ? 'Running…' : `${taught ? 'Track' : 'Start series'} · ${n} tilts`}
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

      {taughtGate !== null && (
        <p className="drive-status" role="status">
          {taughtGate}
        </p>
      )}

      {tomo.result && <ResultCard result={tomo.result} />}

      <p className="drive-status">
        {calibrated
          ? 'Beam shift is calibrated for this session, so the residual left after each tilt is nulled with beam shift — the backlash-free corrector.'
          : 'Beam shift is not calibrated for this session: the series tilts, tracks and focuses, but the residual after each tilt is not nulled. Calibrate in the notebook and pass it to attend().'}
      </p>

      {gate !== null && (
        <p className="drive-status" role="status">
          {gate}
        </p>
      )}

      <p className="panel-caption">
        Up to {MAX_TILTS} tilts per series, {MAX_ANCHORS} anchors per teach pass. Live frames pause
        while either runs — the ageing viewport is the run, not a fault.
      </p>
    </div>
  );
}
