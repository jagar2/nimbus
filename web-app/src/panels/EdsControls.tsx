import { useEffect, useRef, useState } from 'react';
import {
  MAP_DWELL_MAX_S,
  MAP_DWELL_MIN_S,
  MAX_SIGMA_MAX,
  MAX_SIGMA_MIN,
  MAX_STUDY_POINTS,
  MIN_SIGMA_MAX,
  MIN_SIGMA_MIN,
  POINT_DWELL_MAX_S,
  POINT_DWELL_MIN_S,
  SCAN_MAX,
  SCAN_MIN,
  THRESHOLD_MAX,
  THRESHOLD_MIN,
  clearBlobs,
  clearRoi,
  edsState,
  formatSeconds,
  mapSeconds,
  requestDetectBlobs,
  roiSize,
  selectAllBlobs,
  selectedBlobs,
  setAddPoints,
  setMapDwellS,
  setMaxSigma,
  setMinSigma,
  setNote,
  setPointDwellS,
  setRunImmediately,
  setScanH,
  setScanW,
  setThreshold,
  startMap,
  startPointStudy,
  studyBusy,
  studySeconds,
  useEds,
} from '../eds';
import './eds.css';

interface NumberFieldProps {
  id: string;
  label: string;
  unit: string;
  value: number;
  min: number;
  max: number;
  disabled?: boolean;
  commit: (value: number) => void;
  read: () => number;
}

export function NumberField({
  id,
  label,
  unit,
  value,
  min,
  max,
  disabled,
  commit,
  read,
}: NumberFieldProps) {
  const [draft, setDraft] = useState(() => String(value));
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (document.activeElement !== inputRef.current) setDraft(String(value));
  }, [value]);

  const revert = () => setDraft(String(value));

  const apply = () => {
    const text = draft.trim();
    const parsed = Number(text);
    if (text === '' || !Number.isFinite(parsed)) {
      revert();
      return;
    }
    commit(parsed);
    setDraft(String(read()));
  };

  return (
    <div className="eds-field">
      <label className="eds-field-label" htmlFor={id}>
        {label}
      </label>
      <span className="eds-field-box">
        <input
          id={id}
          ref={inputRef}
          className="eds-field-input"
          type="text"
          inputMode="decimal"
          autoComplete="off"
          spellCheck={false}
          disabled={disabled}
          value={draft}
          aria-label={`${label}, ${min} to ${max} ${unit}`}
          title={`${min}–${max} ${unit}. Enter commits, Esc reverts.`}
          onChange={(ev) => setDraft(ev.target.value)}
          onFocus={(ev) => ev.target.select()}
          onBlur={apply}
          onKeyDown={(ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              apply();
              inputRef.current?.blur();
              return;
            }
            if (ev.key === 'Escape') {
              ev.preventDefault();
              ev.stopPropagation();
              revert();
              inputRef.current?.blur();
            }
          }}
        />
        <span className="eds-field-unit">{unit}</span>
      </span>
    </div>
  );
}

export function NoteField({ id }: { id: string }) {
  const eds = useEds();
  return (
    <div className="eds-field">
      <label className="eds-field-label" htmlFor={id}>
        Note
      </label>
      <input
        id={id}
        className="eds-note"
        type="text"
        autoComplete="off"
        spellCheck={false}
        placeholder="run note — saved with the run"
        value={eds.note}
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
  );
}

export function PointControls({ gate }: { gate: string | null }) {
  const eds = useEds();
  return (
    <div className="eds-controls">
      <NumberField
        id="eds-point-dwell"
        label="Dwell"
        unit="s"
        value={eds.pointDwellS}
        min={POINT_DWELL_MIN_S}
        max={POINT_DWELL_MAX_S}
        commit={setPointDwellS}
        read={() => edsState().pointDwellS}
      />
      <NoteField id="eds-point-note" />
      <p className="panel-caption">
        {eds.pending
          ? `Acquiring at (${eds.pending.x}, ${eds.pending.y}) — ${formatSeconds(eds.pointDwellS)} of beam on one spot.`
          : `Click a feature on the image. Costs dose — ${formatSeconds(eds.pointDwellS)} of beam on one spot.`}
      </p>
      {gate !== null && (
        <p className="drive-status" role="status">
          {gate}
        </p>
      )}
    </div>
  );
}

export function PointsControls({
  detectGate,
  studyGate,
}: {
  detectGate: string | null;
  studyGate: string | null;
}) {
  const eds = useEds();
  const selected = selectedBlobs(eds).length;
  const busy = studyBusy(eds);
  const estimate = studySeconds(selected, eds.pointDwellS);
  const tooMany = selected > MAX_STUDY_POINTS;

  return (
    <div className="eds-controls">
      <div className="eds-field-row">
        <NumberField
          id="eds-blob-min-sigma"
          label="Min σ"
          unit="px"
          value={eds.minSigma}
          min={MIN_SIGMA_MIN}
          max={MIN_SIGMA_MAX}
          disabled={busy}
          commit={setMinSigma}
          read={() => edsState().minSigma}
        />
        <NumberField
          id="eds-blob-max-sigma"
          label="Max σ"
          unit="px"
          value={eds.maxSigma}
          min={MAX_SIGMA_MIN}
          max={MAX_SIGMA_MAX}
          disabled={busy}
          commit={setMaxSigma}
          read={() => edsState().maxSigma}
        />
      </div>
      <NumberField
        id="eds-blob-threshold"
        label="Threshold"
        unit=""
        value={eds.threshold}
        min={THRESHOLD_MIN}
        max={THRESHOLD_MAX}
        disabled={busy}
        commit={setThreshold}
        read={() => edsState().threshold}
      />
      <NumberField
        id="eds-study-dwell"
        label="Dwell"
        unit="s"
        value={eds.pointDwellS}
        min={POINT_DWELL_MIN_S}
        max={POINT_DWELL_MAX_S}
        disabled={busy}
        commit={setPointDwellS}
        read={() => edsState().pointDwellS}
      />
      <NoteField id="eds-study-note" />

      <div className="eds-roi-actions">
        <button
          type="button"
          className="btn"
          disabled={detectGate !== null || eds.detectPending || busy}
          title={detectGate ?? 'Acquire a frame and find particles in it'}
          onClick={requestDetectBlobs}
        >
          {eds.detectPending ? 'Detecting…' : 'Detect particles'}
        </button>
        <button
          type="button"
          className="eds-mode"
          aria-pressed={eds.runImmediately}
          disabled={busy}
          title={
            eds.runImmediately
              ? 'Detection fires the study straight away — no confirm step'
              : 'Skip the confirm pause: fire the study straight from the detection result'
          }
          onClick={() => setRunImmediately(!eds.runImmediately)}
        >
          Run immediately
        </button>
      </div>

      <div className="eds-roi">
        <div className="eds-roi-line">
          <span className="eds-roi-label">Points</span>
          <span className="eds-roi-value">
            {selected} selected of {eds.blobs.length}
          </span>
        </div>
        <div className="eds-roi-line">
          <span className="eds-roi-label">Time</span>
          <span className="eds-roi-value">
            {selected > 0 ? formatSeconds(estimate) : '—'}
          </span>
        </div>
        {eds.studyRun && (
          <div className="eds-roi-line">
            <span className="eds-roi-label">Visited</span>
            <span className="eds-roi-value">
              {eds.studyRun.i}/{eds.studyRun.n}
              {eds.studyRun.etaS !== null ? ` · ${formatSeconds(eds.studyRun.etaS)} left` : ''}
            </span>
          </div>
        )}
        {eds.study && (
          <div className="eds-roi-line">
            <span className="eds-roi-label">Run</span>
            <span className="eds-roi-value">{eds.study.runId ?? 'run id unknown'}</span>
          </div>
        )}

        <div className="eds-roi-actions">
          <button
            type="button"
            className="btn btn--primary"
            disabled={studyGate !== null || busy || selected === 0 || tooMany}
            title={
              studyGate ??
              (selected === 0
                ? 'Select at least one candidate first'
                : tooMany
                  ? `At most ${MAX_STUDY_POINTS} points in one study`
                  : 'Visit every selected point and archive them as one run')
            }
            onClick={startPointStudy}
          >
            {busy ? 'Running study…' : `Run point study, ${selected} points`}
          </button>
          <button
            type="button"
            className="eds-mode"
            aria-pressed={eds.addPoints}
            disabled={busy}
            title="Click empty image to add a point of your own"
            onClick={() => setAddPoints(!eds.addPoints)}
          >
            Add point
          </button>
          <button
            type="button"
            className="btn"
            disabled={busy || eds.blobs.length === 0}
            title="Select every candidate"
            onClick={() => selectAllBlobs(true)}
          >
            All
          </button>
          <button
            type="button"
            className="btn"
            disabled={busy || eds.blobs.length === 0}
            title="Discard the candidate list"
            onClick={clearBlobs}
          >
            Clear
          </button>
        </div>

        <p className="panel-caption">
          {eds.blobs.length === 0
            ? 'Detect first — candidates appear on the image, selected by default.'
            : `Costs dose — ${selected} spectra at ${eds.pointDwellS} s each. Click a circle to deselect it.`}
        </p>
      </div>

      {detectGate !== null && (
        <p className="drive-status" role="status">
          {detectGate}
        </p>
      )}
      {studyGate !== null && studyGate !== detectGate && (
        <p className="drive-status" role="status">
          {studyGate}
        </p>
      )}
    </div>
  );
}

export function MapControls({ gate }: { gate: string | null }) {
  const eds = useEds();
  const roi = eds.drawing ?? eds.roi;
  const size = roi ? roiSize(roi) : null;
  const estimate = mapSeconds(eds.scanW, eds.scanH, eds.mapDwellS);
  const running = eds.mapPending || eds.mapRun !== null;

  return (
    <div className="eds-controls">
      <div className="eds-field-row">
        <NumberField
          id="eds-scan-w"
          label="Scan W"
          unit="px"
          value={eds.scanW}
          min={SCAN_MIN}
          max={SCAN_MAX}
          commit={setScanW}
          read={() => edsState().scanW}
        />
        <NumberField
          id="eds-scan-h"
          label="Scan H"
          unit="px"
          value={eds.scanH}
          min={SCAN_MIN}
          max={SCAN_MAX}
          commit={setScanH}
          read={() => edsState().scanH}
        />
      </div>
      <NumberField
        id="eds-map-dwell"
        label="Dwell"
        unit="s"
        value={eds.mapDwellS}
        min={MAP_DWELL_MIN_S}
        max={MAP_DWELL_MAX_S}
        commit={setMapDwellS}
        read={() => edsState().mapDwellS}
      />
      <NoteField id="eds-map-note" />

      {roi && size ? (
        <div className="eds-roi">
          <div className="eds-roi-line">
            <span className="eds-roi-label">ROI</span>
            <span className="eds-roi-value">
              {size.w} × {size.h} px @ ({Math.round(roi.x0)}, {Math.round(roi.y0)})
            </span>
          </div>
          <div className="eds-roi-line">
            <span className="eds-roi-label">Grid</span>
            <span className="eds-roi-value">
              {eds.scanW} × {eds.scanH} · {eds.mapDwellS} s / px
            </span>
          </div>
          <div className="eds-roi-line">
            <span className="eds-roi-label">Time</span>
            <span className="eds-roi-value">{formatSeconds(estimate)}</span>
          </div>
          <div className="eds-roi-actions">
            <button
              type="button"
              className="btn btn--primary"
              disabled={gate !== null || running}
              title={gate ?? 'Start the map — the beam scans this region'}
              onClick={startMap}
            >
              {running ? 'Mapping…' : 'Start map'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={running}
              title="Discard this region"
              onClick={clearRoi}
            >
              Clear
            </button>
          </div>
          <p className="panel-caption">
            Costs dose — {eds.scanW * eds.scanH} spectra at {eds.mapDwellS} s each.
          </p>
      {/* Same weight as a gate explanation on purpose: an operator who
          skips this line would run a map believing it was cropped. Delete
          together with the "not cropped yet" caption when the server
          honours offset. */}
          <p className="drive-status">
            Maps the full field of view for now — the drawn ROI is recorded with the run, and
            cropping lands with the next server patch.
          </p>
        </div>
      ) : (
        <p className="panel-caption">Drag a rectangle on the image to set the region.</p>
      )}

      {gate !== null && (
        <p className="drive-status" role="status">
          {gate}
        </p>
      )}
    </div>
  );
}
