import { useEffect, useRef, useState } from 'react';
import { useAppState } from '../store';
import {
  SCAN_SIZES,
  SCAN_SIZE_LABELS,
  atDwellLimit,
  formatDwell,
  formatScanTime,
  scanSeconds,
  setScanSize,
  stepDwell,
  useAcquisition,
} from '../acquisition';
import {
  BEAM_STEP_M,
  CUSTOM_MAX_NM,
  CUSTOM_MIN_NM,
  PRESETS,
  PRESET_LABELS,
  acquireFrame,
  acquireGateReason,
  acquireGateTooltip,
  applyScanToLiveView,
  currentCustomNm,
  currentSteps,
  formatStep,
  gateReason,
  gateTooltip,
  nudgeBeamShift,
  nudgeDefocus,
  nudgeStage,
  nudgeZ,
  setBlank,
  setCustomNm,
  setPreset,
  signedStep,
  splitStep,
  stepsFor,
  useDrive,
} from '../drive';
import {
  ArrowDownIcon,
  ArrowLeftIcon,
  ArrowRightIcon,
  ArrowUpIcon,
} from '../icons';
import './panels.css';
import './drive.css';

/**
 * Nudge-and-watch remote operation, coarse to fine top to bottom: stage pad,
 * Z and defocus, step presets, then the beam shift block behind a divider
 * because it is a different corrector with different physics.
 *
 * Nothing here is optimistic. A press posts a command and returns; the stage
 * readout above updates when the microscope says it moved.
 */

interface PadButtonProps {
  label: string;
  onPress: () => void;
  children: React.ReactNode;
  small?: boolean;
}

function PadButton({ label, onPress, children, small }: PadButtonProps) {
  return (
    <button
      type="button"
      className={small ? 'pad-btn pad-btn--small' : 'pad-btn'}
      onClick={onPress}
      aria-label={label}
      title={label}
    >
      {children}
    </button>
  );
}

/**
 * The custom stage step, in nanometres.
 *
 * A free-text field that ends up multiplying every W/A/S/D press deserves more
 * care than a slider: it is committed only on Enter or blur (never per
 * keystroke, which would make "75" a live 75 nm step on the way to typing 750),
 * clamped into range on commit, and reverted wholesale by Escape.
 *
 * Committing also *selects* CUSTOM. The alternative — storing the number but
 * leaving COARSE active — is the one genuinely dangerous reading of this
 * control: an operator who typed 750 and pressed Enter would believe the next
 * nudge moves 750 nm while the pad quietly moves 2 µm. Whatever this field
 * commits is what the arrows will do.
 */
function CustomStep({ preset, customNm }: { preset: string; customNm: number }) {
  const [draft, setDraft] = useState(() => String(customNm));
  const inputRef = useRef<HTMLInputElement | null>(null);
  const active = preset === 'custom';

  // Follow the stored value whenever it changes under us — a revert, another
  // tab — but never while the operator is mid-edit in this very field.
  useEffect(() => {
    if (document.activeElement !== inputRef.current) setDraft(String(customNm));
  }, [customNm]);

  const revert = () => setDraft(String(customNm));

  const commit = () => {
    const text = draft.trim();
    const parsed = Number(text);
    // Empty or unparseable is not an instruction, it is a slip: keep the last
    // value that was good rather than guessing at an intent.
    if (text === '' || !Number.isFinite(parsed)) {
      revert();
      return;
    }
    setCustomNm(parsed);
    // Echo back what was actually stored, so a clamped 99999 visibly becomes
    // 10000 in the field the operator is looking at.
    setDraft(String(currentCustomNm()));
    setPreset('custom');
  };

  const effective = `→ moves ${formatStep(customNm * 1e-9)}`;

  return (
    <div className="step-custom" data-active={active ? 'true' : 'false'}>
      <label className="step-custom-label" htmlFor="custom-step">
        Custom
      </label>
      <span className="step-custom-field">
        <input
          id="custom-step"
          ref={inputRef}
          className="step-custom-input"
          type="text"
          inputMode="numeric"
          autoComplete="off"
          spellCheck={false}
          value={draft}
          placeholder={String(customNm)}
          aria-label={`Custom stage step in nanometres, ${CUSTOM_MIN_NM} to ${CUSTOM_MAX_NM}`}
          title={`${CUSTOM_MIN_NM}–${CUSTOM_MAX_NM} nm. Enter commits, Esc reverts. ${effective}`}
          onChange={(ev) => setDraft(ev.target.value)}
          onFocus={(ev) => ev.target.select()}
          onBlur={commit}
          onKeyDown={(ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              commit();
              inputRef.current?.blur();
              return;
            }
            if (ev.key === 'Escape') {
              ev.preventDefault();
              // Stop it reaching the window handler. That handler blurs a
              // focused field on the first Esc and releases the pen when
              // nothing is focused — and since we blur here, it would see an
              // unfocused console and drop the pen on a keystroke that was
              // only ever meant to undo a typo.
              ev.stopPropagation();
              revert();
              inputRef.current?.blur();
            }
          }}
        />
        <span className="step-custom-unit">nm</span>
      </span>
      <span className="step-custom-effect">{effective}</span>
    </div>
  );
}

export default function DrivePad() {
  const state = useAppState();
  const { preset, customNm } = useDrive();
  const steps = currentSteps();
  const acquisition = useAcquisition();

  // Two gates, because two of these controls are the way *out* of a blocked
  // state rather than more driving: acquiring a frame answers "no frame yet"
  // and "view is stale", and blanking removes dose regardless of the view.
  const gate = gateReason(state);
  const acquireGate = acquireGateReason(state);
  const live = gate === null;
  const canAcquire = acquireGate === null;
  const tooltip = gateTooltip(state);
  const acquireTooltip = acquireGateTooltip(state);

  const stageCentre = splitStep(steps.stage);
  const blankCapable = state.capabilities.beam_blank === true;

  return (
    <section className="panel">
      <header className="panel-head">
        <span className="panel-eyebrow">Drive</span>
        <span className="panel-head-note">{live ? 'you have the pen' : 'view only'}</span>
      </header>

      <div className="panel-body">
        {/* Everything that moves the microscope lives inside this one gated
            block, so a control can never be added outside the gate by mistake.
            The fieldset is what actually disables them: a CSS-only lock still
            leaves the buttons focusable and clickable by keyboard, and still
            announces them as available to a screen reader. */}
        <div className={live ? 'gated' : 'gated is-locked'} title={tooltip} aria-disabled={!live}>
          <fieldset className="gate-set" disabled={!live}>
          <div className="pad" role="group" aria-label="Stage nudge">
            <span className="pad-blank" />
            <PadButton label={`Stage +Y, ${formatStep(steps.stage)}`} onPress={() => nudgeStage(0, 1)}>
              <ArrowUpIcon size={16} />
            </PadButton>
            <span className="pad-blank" />

            <PadButton label={`Stage −X, ${formatStep(steps.stage)}`} onPress={() => nudgeStage(-1, 0)}>
              <ArrowLeftIcon size={16} />
            </PadButton>
            <div className="pad-centre" aria-hidden="true">
              <span className="pad-centre-value">{stageCentre.value}</span>
              <span className="pad-centre-unit">{stageCentre.unit}</span>
            </div>
            <PadButton label={`Stage +X, ${formatStep(steps.stage)}`} onPress={() => nudgeStage(1, 0)}>
              <ArrowRightIcon size={16} />
            </PadButton>

            <span className="pad-blank" />
            <PadButton label={`Stage −Y, ${formatStep(steps.stage)}`} onPress={() => nudgeStage(0, -1)}>
              <ArrowDownIcon size={16} />
            </PadButton>
            <span className="pad-blank" />
          </div>

          <p className="drive-hint">
            <kbd>W</kbd> <kbd>A</kbd> <kbd>S</kbd> <kbd>D</kbd> nudges the stage{' '}
            {formatStep(steps.stage)} in stage coordinates
          </p>

          <div className="delta-grid">
            <span className="delta-label">Z</span>
            <button type="button" className="btn delta-btn" onClick={() => nudgeZ(-1)}>
              {signedStep(steps.z, -1)}
            </button>
            <button type="button" className="btn delta-btn" onClick={() => nudgeZ(1)}>
              {signedStep(steps.z, 1)}
            </button>

            <span className="delta-label">Defocus</span>
            <button type="button" className="btn delta-btn" onClick={() => nudgeDefocus(-1)}>
              {signedStep(steps.defocus, -1)}
            </button>
            <button type="button" className="btn delta-btn" onClick={() => nudgeDefocus(1)}>
              {signedStep(steps.defocus, 1)}
            </button>
          </div>

          <div className="segmented segmented--four" role="group" aria-label="Step size">
            {PRESETS.map((p) => (
              <button
                key={p}
                type="button"
                className="segment"
                aria-pressed={p === preset}
                onClick={() => setPreset(p)}
              >
                <span className="segment-name">{PRESET_LABELS[p]}</span>
                <span className="segment-value">{formatStep(stepsFor(p, customNm).stage)}</span>
              </button>
            ))}
          </div>

          <CustomStep preset={preset} customNm={customNm} />

          <div className="drive-divider" />

          <div className="beam">
            <div className="beam-head">
              <span className="panel-eyebrow">Beam shift</span>
              <span className="beam-step">{formatStep(BEAM_STEP_M)}</span>
            </div>
            <div className="beam-row">
              <div className="pad pad--small" role="group" aria-label="Beam shift nudge">
                <span className="pad-blank" />
                <PadButton small label="Beam shift +Y" onPress={() => nudgeBeamShift(0, 1)}>
                  <ArrowUpIcon size={13} />
                </PadButton>
                <span className="pad-blank" />
                <PadButton small label="Beam shift −X" onPress={() => nudgeBeamShift(-1, 0)}>
                  <ArrowLeftIcon size={13} />
                </PadButton>
                <span className="pad-blank" />
                <PadButton small label="Beam shift +X" onPress={() => nudgeBeamShift(1, 0)}>
                  <ArrowRightIcon size={13} />
                </PadButton>
                <span className="pad-blank" />
                <PadButton small label="Beam shift −Y" onPress={() => nudgeBeamShift(0, -1)}>
                  <ArrowDownIcon size={13} />
                </PadButton>
                <span className="pad-blank" />
              </div>
              <p className="beam-caption">
                Fine, no backlash. Use it to null out the last few tens of nanometres after a
                stage move. <kbd>⇧</kbd> + arrows.
              </p>
            </div>
          </div>
          </fieldset>
        </div>

        {/* Acquisition settings are deliberately OUTSIDE both gates. Choosing a
            dwell costs nothing and sends nothing; it is the acquire below that
            commands the scope. Locking these with the pen would leave an
            operator unable to even read what the next frame would cost. */}
        <div className="drive-divider" />

        <div className="acq">
          <div className="acq-head">
            <span className="panel-eyebrow">Acquisition</span>
            <span className="acq-time">{formatScanTime(scanSeconds(acquisition))}</span>
          </div>

          <div className="acq-dwell">
            <span className="delta-label">Dwell</span>
            <button
              type="button"
              className="acq-step"
              onClick={() => stepDwell(-1)}
              disabled={atDwellLimit(-1)}
              aria-label="Shorter dwell"
              title="Shorter dwell"
            >
              −
            </button>
            <span className="acq-value">
              {formatDwell(acquisition.dwellUs)}
              <span className="acq-unit"> µs</span>
            </span>
            <button
              type="button"
              className="acq-step"
              onClick={() => stepDwell(1)}
              disabled={atDwellLimit(1)}
              aria-label="Longer dwell"
              title="Longer dwell"
            >
              +
            </button>
          </div>

          <div className="segmented segmented--four" role="group" aria-label="Scan size">
            {SCAN_SIZES.map((size) => (
              <button
                key={size}
                type="button"
                className="segment"
                aria-pressed={size === acquisition.size}
                onClick={() => setScanSize(size)}
              >
                <span className="segment-name">{SCAN_SIZE_LABELS[size]}</span>
              </button>
            ))}
          </div>

          <button
            type="button"
            className="btn acq-apply"
            disabled={!canAcquire}
            title={
              acquireGate ??
              'Retune the live view to this dwell and scan size — the settings above otherwise apply only to the next frame you take'
            }
            onClick={applyScanToLiveView}
          >
            Apply to live view
          </button>
        </div>

        {/* Blank and acquire sit behind the *acquire* gate, not the movement
            one. Acquiring is how the operator escapes "no frame yet" and "view
            is stale"; blanking only ever takes dose off the sample, and the
            companion exempts it from the staleness veto for that reason. */}
        <div
          className={canAcquire ? 'gated' : 'gated is-locked'}
          title={acquireTooltip}
          aria-disabled={!canAcquire}
        >
          <fieldset className="gate-set" disabled={!canAcquire}>
          <div className="drive-divider" />

          <div className="blank-row">
            <button
              type="button"
              className={blankCapable ? 'btn' : 'btn is-uncapable'}
              disabled={!blankCapable}
              title={
                blankCapable
                  ? 'Blank the beam between acquisitions'
                  : 'requires server patch NIMB-10 — redeploy on-site'
              }
              onClick={() => setBlank(true)}
            >
              Blank beam
            </button>
            <button
              type="button"
              className={blankCapable ? 'btn' : 'btn is-uncapable'}
              disabled={!blankCapable}
              title={
                blankCapable
                  ? 'Unblank the beam'
                  : 'requires server patch NIMB-10 — redeploy on-site'
              }
              onClick={() => setBlank(false)}
            >
              Unblank
            </button>
            {!blankCapable && <span className="cap-marker">NIMB-10</span>}
          </div>

          <button type="button" className="btn btn--primary" onClick={acquireFrame}>
            Acquire single frame
          </button>
          {/* Name the actual cost rather than gesturing at "the current
              settings": the number above is what the sample is about to
              absorb, and it is one line away from the button that spends it.
              The second sentence is the *sequence* the companion runs, not a
              hint: an operator who does not know the beam ends up blanked will
              read the paused viewport as a crash and go looking for one. */}
          <p className="panel-caption">
            Costs dose — one HAADF, {formatDwell(acquisition.dwellUs)} µs × {acquisition.size}²,{' '}
            {formatScanTime(scanSeconds(acquisition))}. <kbd>F</kbd>
          </p>
          <p className="panel-caption">
            {blankCapable
              ? 'Pauses live view, takes one frame, blanks the beam. Resume from the LIVE chip above the image.'
              : 'Pauses live view, takes one frame. Resume from the LIVE chip above the image.'}
          </p>
          </fieldset>
        </div>

        {gate !== null && (
          <p className="drive-status" role="status">
            {gate}
          </p>
        )}
      </div>
    </section>
  );
}
