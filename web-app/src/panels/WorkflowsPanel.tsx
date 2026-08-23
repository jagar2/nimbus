import { useAppState } from '../store';
import {
  formatSeconds,
  mapCapable,
  mapGateReason,
  pointCapable,
  pointGateReason,
  setMode,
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
import { MapControls, PointControls } from './EdsControls';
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
}

function LiveRow({ mode, name, sub, capable, gate, running }: LiveRowProps) {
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
      {armed && (
        <div className="wf-panel">
          {mode === 'point' ? <PointControls gate={gate} /> : <MapControls gate={gate} />}
        </div>
      )}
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
  const running = run !== null || tomo.pending;
  const n = tiltCount(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.alphaStepDeg);
  const fraction = run && run.n > 0 ? Math.min(1, Math.max(0, run.i / run.n)) : 0;

  const sub = !capable
    ? TOMO_ABSENT_SUB
    : run
      ? `${run.i}/${run.n}${run.alphaDeg !== null ? ` · α=${formatDeg(run.alphaDeg)}` : ''}`
      : tomo.pending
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
            aria-valuemax={run?.n ?? n}
            aria-valuenow={run?.i ?? 0}
            aria-label="Tilt series progress"
          >
            <span className="wf-progress-fill" style={{ width: `${(fraction * 100).toFixed(1)}%` }} />
          </div>
          <button
            type="button"
            className="wf-abort"
            disabled={abortGate !== null || tomo.aborting}
            title={abortGate ?? 'Stop the series — the stage stays where it is'}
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

  const tiltRunning = tomo.run !== null || tomo.pending;
  const rows = tiltRunning
    ? [tilt, point, map]
    : running
      ? [map, point, tilt]
      : [point, map, tilt];

  return (
    <section className="panel wf">
      <header className="panel-head">
        <span className="panel-eyebrow">Workflows</span>
        <span className="wf-head-note">
          {tiltRunning
            ? 'a tilt series is running'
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
