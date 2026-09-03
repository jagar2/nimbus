import { useEffect, useRef } from 'react';
import { AlertIcon, CheckIcon } from '../../icons';
import { useAppState } from '../../store';
import {
  BOX_LEGEND,
  ROI_FRAMES_MAX,
  ROI_FRAMES_MIN,
  clearRoiBox,
  confirmRoiStudy,
  formatMag,
  formatRegionSize,
  regionGrid,
  roiBoxWarning,
  roiStepGateReason,
  setRoiBoxMode,
  setRoiFrames,
  skipRoiStudy,
  useEds,
  type EdsRegion,
  type RoiAsk,
  type RoiBoxKind,
  type RoiCentreMode,
  type RoiMagMode,
} from '../../eds';

const MODE_WORD: Record<RoiMagMode, string> = {
  ask_every: 'stopping at every point',
  ask_once: 'asking once, then reusing this magnification',
};

export const CENTRE_WORD: Record<RoiCentreMode, string> = {
  beam: 'beam shift',
  stage: 'stage',
};

const MINUS = '−';

const DRAW_TITLE: Record<RoiBoxKind, string> = {
  map: 'Drag a rectangle on the live view — the map is collected over that box instead of the whole field',
  drift: 'Drag a small rectangle on a high-contrast feature near, but not overlapping, the map area — it is re-scanned between frames and cross-correlated',
};

export interface RoiHandoffCardProps {
  i: number;
  n: number;
  ask: RoiAsk | null;
}

export default function RoiHandoffCard({ i, n, ask }: RoiHandoffCardProps) {
  const app = useAppState();
  const eds = useEds();
  const primaryRef = useRef<HTMLButtonElement | null>(null);

  const gate = roiStepGateReason(app);
  const busy = eds.roiActing || eds.roiAborting;
  const locked = gate !== null || busy;
  const notice = gate ?? eds.roiRefused ?? eds.roiError;
  const mode = ask?.magMode ?? null;
  const centreMode = eds.roiCentreMode;
  const preDialled = ask?.mag ?? null;
  const referenceMag = ask?.referenceMag ?? null;

  const shape = app.frame?.meta.shape ?? null;
  const srcW = shape === null ? 0 : shape[1];
  const srcH = shape === null ? 0 : shape[0];
  const pixelSizeM = app.frame?.meta.pixelSizeM ?? null;
  const mapRegion = eds.roiMapRegion;
  const driftRegion = eds.roiDriftRegion;
  const boxWarning = roiBoxWarning(mapRegion, driftRegion);
  const frames = eds.roiFrames;

  const sizeText = (region: EdsRegion): string =>
    shape === null ? '—' : formatRegionSize(region, srcW, srcH, pixelSizeM);

  const grid =
    mapRegion === null
      ? { w: eds.roiScanW, h: eds.roiScanH }
      : regionGrid(mapRegion, eds.roiScanW, eds.roiScanH);

  const mapText =
    mapRegion === null
      ? `full field · ${eds.roiScanW} × ${eds.roiScanH} map`
      : `${sizeText(mapRegion)} · ${grid.w} × ${grid.h} map`;

  const driftText =
    driftRegion === null
      ? 'none drawn — the map frames themselves are the reference'
      : sizeText(driftRegion);

  useEffect(() => {
    primaryRef.current?.focus();
  }, []);

  return (
    <section className="handoff" aria-label="Point handoff">
      <div className="handoff__alert" role="alert">
        <div className="handoff__head">
          <span className="pill pill--amber">
            <span className="pill__dot pill__dot--live" />
            needs you
          </span>
          <span className="handoff__count mono">
            point {i} / {n}
          </span>
        </div>

        <h2 className="handoff__title">Magnify in on point R{i}</h2>
      </div>

      <p className="handoff__body">
        The stage is centred on this point at the survey magnification
        {referenceMag === null ? '' : ` (${formatMag(referenceMag)})`}. Dial the magnification up
        at the microscope, check the point sits where you want it, then continue — the pose and a
        reference image are recorded at whatever magnification you set. The map itself runs later,
        unattended.
      </p>
      {preDialled !== null && (
        <p className="handoff__body">
          The loop has set <strong>{formatMag(preDialled)}</strong> from last time — adjust it if
          it looks wrong.
        </p>
      )}
      {ask?.magRestores === true && (
        <p className="handoff__body">
          The loop returns to the survey magnification itself before the next point — do not zoom
          back out by hand.
        </p>
      )}

      <div className="handoff__stats">
        {referenceMag !== null && (
          <div className="handoff__stat">
            <span className="handoff__stat-label">SURVEY MAG</span>
            <span className="handoff__stat-value mono">{formatMag(referenceMag)}</span>
          </div>
        )}
        <div className="handoff__stat">
          <span className="handoff__stat-label">THIS POINT</span>
          <span className="handoff__stat-value mono">
            {preDialled === null ? 'not set yet' : formatMag(preDialled)}
          </span>
        </div>
        {mode !== null && (
          <div className="handoff__stat">
            <span className="handoff__stat-label">ASKING</span>
            <span className="handoff__stat-value">{MODE_WORD[mode]}</span>
          </div>
        )}
        {centreMode !== null && (
          <div className="handoff__stat">
            <span className="handoff__stat-label">CENTRING</span>
            <span className="handoff__stat-value">{CENTRE_WORD[centreMode]}</span>
          </div>
        )}
      </div>

      <div className="handoff__nudge">
        <div className="handoff__nudge-head">
          <span className="section-sublabel">MAP AND DRIFT AREAS</span>
          <span className="handoff__nudge-step mono">
            {shape === null ? 'no frame' : `${srcW} × ${srcH} frame`}
          </span>
        </div>

        {/* Button, swatch and readout in one column per box, so the colour on
            the viewport, the control that draws it and the number it produced
            are read as one thing rather than three rows to correlate. */}
        <div className="box-pair" role="group" aria-label="Draw a box on the live view">
          <div className="box-col" data-box="map">
            <button
              type="button"
              className="box-draw"
              aria-pressed={eds.roiBox === 'map'}
              disabled={busy}
              title={DRAW_TITLE.map}
              onClick={() => setRoiBoxMode('map')}
            >
              <span className="box-swatch" data-box="map" />
              Draw map area
            </button>
            <span className="box-col__value mono">{mapText}</span>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              aria-disabled={mapRegion === null || busy}
              title="Drop the map box — the map covers the whole field again"
              onClick={() => {
                if (mapRegion === null || busy) return;
                clearRoiBox('map');
              }}
            >
              Clear
            </button>
          </div>

          <div className="box-col" data-box="drift">
            <button
              type="button"
              className="box-draw"
              aria-pressed={eds.roiBox === 'drift'}
              disabled={busy}
              title={DRAW_TITLE.drift}
              onClick={() => setRoiBoxMode('drift')}
            >
              <span className="box-swatch" data-box="drift" />
              Draw drift reference
            </button>
            <span className="box-col__value mono">{driftText}</span>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              aria-disabled={driftRegion === null || busy}
              title="Drop the drift box"
              onClick={() => {
                if (driftRegion === null || busy) return;
                clearRoiBox('drift');
              }}
            >
              Clear
            </button>
          </div>
        </div>

        <p className="box-legend">{BOX_LEGEND}</p>

        {boxWarning !== null && (
          <p className="handoff__gate" role="status">
            <AlertIcon size={14} />
            {boxWarning}
          </p>
        )}

        <div className="handoff__nudge-head">
          <span className="section-sublabel">FRAMES</span>
          <span className="handoff__nudge-step mono">
            {`${ROI_FRAMES_MIN}–${ROI_FRAMES_MAX} · drift-corrected and summed`}
          </span>
        </div>
        <div className="handoff__nudge-row">
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            aria-label="One frame fewer"
            aria-disabled={busy || frames <= ROI_FRAMES_MIN}
            onClick={() => {
              if (busy || frames <= ROI_FRAMES_MIN) return;
              setRoiFrames(frames - 1);
            }}
          >
            {MINUS}
          </button>
          <span className="handoff__nudge-value mono">
            {`${frames} frame${frames === 1 ? '' : 's'}`}
          </span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            aria-label="One frame more"
            aria-disabled={busy || frames >= ROI_FRAMES_MAX}
            onClick={() => {
              if (busy || frames >= ROI_FRAMES_MAX) return;
              setRoiFrames(frames + 1);
            }}
          >
            +
          </button>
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
            confirmRoiStudy();
          }}
        >
          <CheckIcon size={15} />
          {eds.roiActing && eds.roiSkipping === null ? 'Recording…' : 'Continue — record this point'}
        </button>

        <div className="handoff__secondary">
          <button
            type="button"
            className="btn btn--ghost btn--md"
            aria-disabled={locked}
            title={notice ?? 'Skip this point — no reference image, no map, no dose'}
            onClick={() => {
              if (locked) return;
              skipRoiStudy();
            }}
          >
            {eds.roiSkipping !== null ? 'Skipping…' : 'Skip this point'}
          </button>
        </div>
      </div>
    </section>
  );
}
