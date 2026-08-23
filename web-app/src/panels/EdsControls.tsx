import { useEffect, useRef, useState } from 'react';
import {
  MAP_DWELL_MAX_S,
  MAP_DWELL_MIN_S,
  POINT_DWELL_MAX_S,
  POINT_DWELL_MIN_S,
  SCAN_MAX,
  SCAN_MIN,
  clearRoi,
  edsState,
  formatSeconds,
  mapSeconds,
  roiSize,
  setMapDwellS,
  setNote,
  setPointDwellS,
  setScanH,
  setScanW,
  startMap,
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
