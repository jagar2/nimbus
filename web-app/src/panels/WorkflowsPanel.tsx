import type { ReactNode } from 'react';
import { useAppState } from '../store';
import {
  blobsCapable,
  blobsGateReason,
  formatSeconds,
  mapCapable,
  mapGateReason,
  pointCapable,
  pointGateReason,
  pointsGateReason,
  roiBusy,
  roiCapable,
  roiGateReason,
  roiLabel,
  roiStepGateReason,
  selectedBlobs,
  setMode,
  studyCapable,
  studyGateReason,
  useEds,
  type EdsMode,
} from '../eds';
import {
  abortGateReason,
  abortTiltSeries,
  formatDeg,
  formatStepDeg,
  setExpanded,
  tiltCapable,
  tiltCount,
  tiltGateReason,
  useTomo,
} from '../tomo';
import { ChevronDownIcon, ChevronRightIcon } from '../icons';
import { MapControls, PointControls, PointsControls, RoiStudyControls } from './EdsControls';
import TomoControls from './TomoControls';
import './panels.css';
import './workflows.css';

const NOTEBOOK_ONLY = 'runs from the notebook for now — nimbus.workflows';

const TOMO_NAME = 'Tomography · tracked tilt series';
const TOMO_ABSENT_SUB =
  '±60° · teach-and-track recenter + autofocus per tilt · runs from the notebook for now';

interface NotebookRow {
  id: string;
  name: string;
  sub: string;
}

const NOTEBOOK_ROWS: NotebookRow[] = [
  { id: 'eucentric', name: 'Eucentric height', sub: 'secant search · ~2 min' },
  { id: 'particle_survey', name: 'Particle survey', sub: 'grid scan · minutes–hours' },
];

interface LiveRowProps {
  mode: Exclude<EdsMode, 'off'>;
  name: string;
  sub: string;
  capable: boolean;
  gate: string | null;
  running: { label: string; eta: string | null } | null;
  controls: ReactNode;
}

function LiveRow({ mode, name, sub, capable, gate, running, controls }: LiveRowProps) {
  const eds = useEds();
  const armed = eds.mode === mode;
  const disabled = gate !== null && !armed;

  return (
    <div className="wf-row" data-armed={armed ? 'true' : 'false'} data-running={running ? 'true' : 'false'}>
      <button
        type="button"
        className={capable ? 'wf-head' : 'wf-head is-uncapable'}
        aria-expanded={armed}
        disabled={disabled}
        title={gate ?? (armed ? 'Disarm this workflow' : 'Arm this workflow')}
        onClick={() => setMode(mode)}
      >
        <span className="wf-text">
          <span className="wf-name">
            {running && <span className="wf-dot" />}
            {name}
          </span>
          <span className="wf-sub">
            {running ? `${running.label}${running.eta ? ` · ${running.eta} left` : ''}` : sub}
          </span>
        </span>
        <span className="wf-chevron">
          {armed ? <ChevronDownIcon size={14} /> : <ChevronRightIcon size={14} />}
        </span>
      </button>
      {armed && <div className="wf-panel">{controls}</div>}
    </div>
  );
}

function TiltRow({
  capable,
  gate,
  abortGate,
}: {
  capable: boolean;
  gate: string | null;
  abortGate: string | null;
}) {
  const tomo = useTomo();
  const run = tomo.run;
  const teachRun = tomo.teachRun;
  const running = run !== null || tomo.pending || teachRun !== null || tomo.teachPending;
  const n = tiltCount(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.alphaStepDeg);
  const active = run ?? teachRun;
  const fraction = active && active.n > 0 ? Math.min(1, Math.max(0, active.i / active.n)) : 0;

  const sub = !capable
    ? TOMO_ABSENT_SUB
    : run
      ? `${run.i}/${run.n}${run.alphaDeg !== null ? ` · α=${formatDeg(run.alphaDeg)}` : ''}`
      : teachRun
        ? `teaching ${teachRun.i}/${teachRun.n}${teachRun.alphaDeg !== null ? ` · α=${formatDeg(teachRun.alphaDeg)}` : ''}`
        : tomo.pending || tomo.teachPending
          ? 'queued'
          : `${n} tilts · ${formatDeg(tomo.alphaStartDeg)} → ${formatDeg(tomo.alphaEndDeg)} in ${formatStepDeg(tomo.alphaStepDeg)} steps`;

  return (
    <div
      className="wf-row"
      data-armed={tomo.expanded ? 'true' : 'false'}
      data-running={running ? 'true' : 'false'}
    >
      <button
        type="button"
        className={capable ? 'wf-head' : 'wf-head is-uncapable'}
        aria-expanded={tomo.expanded}
        disabled={!capable}
        title={
          capable ? (tomo.expanded ? 'Collapse this workflow' : 'Set up a tilt series') : NOTEBOOK_ONLY
        }
        onClick={() => setExpanded(!tomo.expanded)}
      >
        <span className="wf-text">
          <span className="wf-name">
            {running && <span className="wf-dot" />}
            {TOMO_NAME}
          </span>
          <span className="wf-sub">{sub}</span>
        </span>
        <span className="wf-chevron">
          {tomo.expanded ? <ChevronDownIcon size={14} /> : <ChevronRightIcon size={14} />}
        </span>
      </button>

      {running && (
        <div className="wf-run">
          <div
            className="wf-progress"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={active?.n ?? n}
            aria-valuenow={active?.i ?? 0}
            aria-label={teachRun ? 'Teach pass progress' : 'Tilt series progress'}
          >
            <span className="wf-progress-fill" style={{ width: `${(fraction * 100).toFixed(1)}%` }} />
          </div>
          <button
            type="button"
            className="wf-abort"
            disabled={abortGate !== null || tomo.aborting}
            title={
              abortGate ??
              (teachRun
                ? 'Stop the teach pass — the stage stays where it is, and the partial model is discarded'
                : 'Stop the series — the stage stays where it is')
            }
            onClick={abortTiltSeries}
          >
            {tomo.aborting ? 'Aborting…' : 'Abort'}
          </button>
        </div>
      )}

      {tomo.expanded && (
        <div className="wf-panel">
          <TomoControls gate={gate} running={run !== null} />
        </div>
      )}
    </div>
  );
}

function NotebookRowView({ row }: { row: NotebookRow }) {
  return (
    <div className="wf-row">
      <button
        type="button"
        className="wf-head is-uncapable"
        disabled
        title={NOTEBOOK_ONLY}
      >
        <span className="wf-text">
          <span className="wf-name">{row.name}</span>
          <span className="wf-sub">{row.sub}</span>
        </span>
        <span className="wf-chevron">
          <ChevronRightIcon size={14} />
        </span>
      </button>
    </div>
  );
}

export default function WorkflowsPanel() {
  const state = useAppState();
  const eds = useEds();
  const tomo = useTomo();

  const pointGate = pointGateReason(state);
  const mapGate = mapGateReason(state);

  const run = eds.mapRun;
  const running = run
    ? {
        label: `${run.scanW} × ${run.scanH}`,
        eta: run.etaS !== null ? formatSeconds(run.etaS) : null,
      }
    : eds.mapPending
      ? { label: 'queued', eta: null }
      : null;

  const point = (
    <LiveRow
      key="eds_point"
      mode="point"
      name="EDS point spectra"
      sub={`click a feature · ~${formatSeconds(eds.pointDwellS)} per point`}
      capable={pointCapable(state)}
      gate={pointGate}
      running={null}
      controls={<PointControls gate={pointGate} />}
    />
  );

  const map = (
    <LiveRow
      key="eds_map"
      mode="map"
      name="EDS map"
      sub="draw ROI on survey · minutes–hours"
      capable={mapCapable(state)}
      gate={mapGate}
      running={running}
      controls={<MapControls gate={mapGate} />}
    />
  );

  const selectedPoints = selectedBlobs(eds).length;
  const studyRun = eds.studyRun;
  const studyRunning = studyRun
    ? {
        label: `${studyRun.i}/${studyRun.n} points`,
        eta: studyRun.etaS !== null ? formatSeconds(studyRun.etaS) : null,
      }
    : eds.studyPending
      ? { label: 'queued', eta: null }
      : eds.detectPending
        ? { label: 'detecting', eta: null }
        : null;

  const points = (
    <LiveRow
      key="point_study"
      mode="points"
      name="Particle point study"
      sub={
        eds.blobs.length > 0
          ? `${selectedPoints} of ${eds.blobs.length} candidates · ~${formatSeconds(
              selectedPoints * eds.pointDwellS,
            )}`
          : 'detect particles · confirm · one run over every point'
      }
      capable={blobsCapable(state) && studyCapable(state)}
      gate={pointsGateReason(state)}
      running={studyRunning}
      controls={
        <PointsControls
          detectGate={blobsGateReason(state)}
          studyGate={studyGateReason(state)}
        />
      }
    />
  );

  const roiRun = eds.roiRun;
  const roiRunning = roiRun
    ? {
        label:
          roiRun.phase === 'awaiting'
            ? `${roiLabel(roiRun.i)} — waiting on you`
            : `${roiLabel(roiRun.i)} ${roiRun.phase}`,
        eta: null,
      }
    : eds.roiPending
      ? { label: 'queued', eta: null }
      : null;

  const roiPoints = selectedPoints;

  const roiStudy = (
    <LiveRow
      key="roi_study"
      mode="roi"
      name="Multi-ROI EDS map study"
      sub={
        roiPoints > 0
          ? `${roiPoints} region${roiPoints === 1 ? '' : 's'} · ${formatSeconds(
              eds.scanW * eds.scanH * eds.mapDwellS * roiPoints,
            )} of mapping`
          : 'place points · centre, magnify, map — one archived run per ROI'
      }
      capable={roiCapable(state)}
      gate={roiGateReason(state)}
      running={roiRunning}
      controls={
        <RoiStudyControls gate={roiGateReason(state)} stepGate={roiStepGateReason(state)} />
      }
    />
  );

  const tilt = (
    <TiltRow
      key="tilt_series"
      capable={tiltCapable(state)}
      gate={tiltGateReason(state)}
      abortGate={abortGateReason(state)}
    />
  );

  const tiltRunning =
    tomo.run !== null || tomo.pending || tomo.teachRun !== null || tomo.teachPending;
  const roiActive = roiBusy(eds);
  const rows = roiActive
    ? [roiStudy, points, point, map, tilt]
    : tiltRunning
      ? [tilt, roiStudy, points, point, map]
      : studyRunning
        ? [points, roiStudy, point, map, tilt]
        : running
          ? [map, roiStudy, points, point, tilt]
          : [points, roiStudy, point, map, tilt];

  return (
    <section className="panel wf">
      <header className="panel-head">
        <span className="panel-eyebrow">Workflows</span>
        <span className="wf-head-note">
          {roiActive
            ? roiRun && roiRun.phase === 'awaiting'
              ? 'the map study is waiting on you'
              : 'a map study is running'
            : tiltRunning
            ? tomo.teachRun !== null || tomo.teachPending
              ? 'a teach pass is running'
              : 'a tilt series is running'
            : studyRunning
              ? 'a point study is running'
              : running
                ? 'a map is running'
                : 'pick one, then work on the image'}
        </span>
      </header>
      <div className="panel-body wf-list">
        {rows}
        {NOTEBOOK_ROWS.map((row) => (
          <NotebookRowView key={row.id} row={row} />
        ))}
      </div>
    </section>
  );
}
