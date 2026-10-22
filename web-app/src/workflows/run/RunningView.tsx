import { formatSeconds } from '../../eds';
import { AlertIcon } from '../../icons';
import { useAppState } from '../../store';
import {
  MAX_TILTS,
  ROUGH_S_PER_ANCHOR,
  anchorCount,
  formatDeg,
  holdGateReason,
  holdKey,
  holdRequested,
  isHoldDeg,
  requestTiltHold,
  tiltCount,
  useTomo,
} from '../../tomo';
import {
  AF_DEFAULTS,
  CENTRING_DEFAULTS,
  DEFAULT_FRAME_SIDE,
  estimateTilt,
} from '../tilt/estimate';
import type { RunningWorkflow } from '../running';
import HandoffCard from './HandoffCard';
import HoldCard from './HoldCard';
import PointRunningView from './PointRunningView';
import RoiRunningView from './RoiRunningView';
import RunFrame, { type Chip, type Item, type ItemState } from './RunFrame';
import { teachWaitKey, useTeachReview } from './review';
import './run.css';

function round3(value: number): number {
  return Math.round(value * 1000) / 1000;
}

function angles(startDeg: number, endDeg: number, stepDeg: number): number[] {
  const n = tiltCount(startDeg, endDeg, stepDeg);
  if (n < 1 || n > MAX_TILTS) return [];
  const dir = endDeg >= startDeg ? 1 : -1;
  const step = Math.abs(stepDeg);
  return Array.from({ length: n }, (_, i) => round3(startDeg + dir * step * i));
}

export interface RunningViewProps {
  running: RunningWorkflow;
}

export default function RunningView({ running }: RunningViewProps) {
  if (running.wf === 'roi') return <RoiRunningView running={running} />;
  if (running.wf === 'point') return <PointRunningView running={running} />;
  return <TiltRunningView running={running} />;
}

function TiltRunningView({ running }: RunningViewProps) {
  const app = useAppState();
  const tomo = useTomo();
  const { awaiting, sending, refused } = useTeachReview();

  // The awaiting state outranks tomo's run bookkeeping: a reconnect heartbeat
  // can be the first and only evidence a pass is waiting, and the card must
  // show on it even before a teachRun exists.
  const teaching = awaiting !== null || tomo.teachPending || tomo.teachRun !== null;
  const run = teaching ? null : tomo.run;
  const holding = run !== null && run.status === 'holding' ? run : null;
  const needsYou = awaiting !== null || holding !== null;
  const predict = tomo.mode === 'taught';
  const holds = run?.holds ?? tomo.holdAtDeg;

  const anchorAngles = angles(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.anchorStepDeg);
  const tiltAngles = angles(tomo.alphaStartDeg, tomo.alphaEndDeg, tomo.alphaStepDeg);

  const teachChip: Chip = {
    key: 'teach',
    label: `Teach · ${anchorCount(tomo)} anchors`,
    state: teaching ? (needsYou ? 'needs-you' : 'active') : 'done',
  };
  const seriesChip: Chip = {
    key: 'series',
    label: `Series · ${tiltAngles.length} tilts`,
    state: teaching ? 'queued' : 'active',
  };
  const holdChip: Chip | null =
    holding === null
      ? null
      : { key: 'hold', label: `Hold · tilt ${holding.i}`, state: 'needs-you' };
  const chips: Chip[] = [
    ...(predict || teaching ? [teachChip] : []),
    seriesChip,
    ...(holdChip === null ? [] : [holdChip]),
  ];

  const i = awaiting?.i ?? running.i;
  const n = awaiting?.n ?? running.n;
  const fraction = i !== null && n !== null && n > 0 ? Math.min(1, Math.max(0, i / n)) : null;

  const frameShape = app.frame?.meta.shape ?? null;
  const frameRows = frameShape === null ? DEFAULT_FRAME_SIDE : Math.max(1, frameShape[0]);
  const frameCols = frameShape === null ? DEFAULT_FRAME_SIDE : Math.max(1, frameShape[1]);
  const estimate = estimateTilt({
    angleCount: tiltAngles.length,
    frameRows,
    frameCols,
    dwellUs: tomo.dwellUs,
    afDwellUs: tomo.afDwellUs,
    alignDwellUs: tomo.afDwellUs,
    predict,
    correct: app.capabilities.beam_calibrated === true,
    afMethod: tomo.autofocus ? 'variance' : 'off',
    coarseHalfRangeNm: AF_DEFAULTS.coarseHalfRangeNm,
    coarseStepNm: AF_DEFAULTS.coarseStepNm,
    fineStepNm: AF_DEFAULTS.fineStepNm,
    fineHalfRangeNm: AF_DEFAULTS.coarseStepNm,
    restoreIfWorse: AF_DEFAULTS.restoreIfWorse,
    bayesIterations: AF_DEFAULTS.bayesIterations,
    residualIters: CENTRING_DEFAULTS.residualIters,
  });

  const remaining = i !== null && n !== null ? Math.max(0, n - i) : null;
  const timeLeft =
    remaining === null
      ? null
      : teaching
        ? `about ${formatSeconds(remaining * ROUGH_S_PER_ANCHOR)} of machine time, plus your own`
        : `${formatSeconds(remaining * estimate.perStepSeconds)} left`;

  const ladder = teaching ? anchorAngles : tiltAngles;
  const onLadder = n === null || ladder.length === n;
  const labels = !onLadder
    ? Array.from({ length: n ?? 0 }, (_, index) => `${teaching ? 'anchor' : 'tilt'} ${index + 1}`)
    : ladder.map((deg) => formatDeg(deg));
  const items: Item[] = labels.map((label, index) => {
    const at = index + 1;
    const state: ItemState =
      i === null
        ? 'queued'
        : at < i
          ? 'done'
          : at === i
            ? needsYou
              ? 'needs-you'
              : 'active'
            : 'queued';
    const word =
      state === 'done'
        ? teaching
          ? 'taught'
          : 'saved'
        : state === 'needs-you'
          ? holding !== null
            ? 'holding'
            : 'your turn'
          : state === 'active'
            ? 'running'
            : 'queued';
    const hold = !teaching && onLadder && isHoldDeg(ladder[index], holds);
    return { key: `${at}`, label, state, word, hold };
  });

  const holdGate = holdGateReason(app);
  const asked = holdRequested(tomo);
  const holdBusy = tomo.holdSending !== null;
  const holdLocked = holdGate !== null || asked || holdBusy || tomo.aborting;
  const holdButton =
    run !== null && run.status === 'running' ? (
      <>
        <button
          type="button"
          className="btn btn--ghost btn--md btn--block"
          aria-disabled={holdLocked}
          title={
            holdGate ??
            (asked
              ? 'The series will park after this tilt is saved'
              : 'Park the stage after this tilt is saved, beam blanked, until you resume')
          }
          onClick={() => {
            if (holdLocked) return;
            requestTiltHold();
          }}
        >
          {asked
            ? 'Hold requested'
            : tomo.holdSending === 'hold'
              ? 'Requesting hold…'
              : 'Hold after this tilt'}
        </button>
        {tomo.holdRefused !== null && (
          <p className="run__gate" role="status">
            <AlertIcon size={14} />
            {tomo.holdRefused}
          </p>
        )}
      </>
    ) : null;

  const right =
    awaiting !== null ? (
      <HandoffCard
        key={teachWaitKey(awaiting)}
        awaiting={awaiting}
        sending={sending}
        refused={refused}
      />
    ) : holding !== null ? (
      <HoldCard
        key={holdKey(holding)}
        run={holding}
        sending={tomo.holdSending}
        refused={tomo.holdRefused}
      />
    ) : (
      <section className="run__progress" aria-label="Progress">
        <div className="run__progress-head">
          <span className="pill pill--accent">
            <span className="pill__dot pill__dot--live" />
            unattended
          </span>
          <span className="run__progress-phase">{running.phase}</span>
        </div>
        <h2 className="run__progress-title">
          {teaching ? 'Walking the anchors' : 'Stepping through the tilt range'}
        </h2>
        <div
          className="run__bar"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={n ?? 0}
          aria-valuenow={i ?? 0}
        >
          <div className="run__bar-fill" style={{ width: `${((fraction ?? 0) * 100).toFixed(1)}%` }} />
        </div>
        <div className="run__progress-foot">
          <span className="mono">
            {i ?? 0} of {n ?? 0} {teaching ? 'anchors' : 'tilts'}
          </span>
          <span className="mono">{timeLeft ?? '—'}</span>
        </div>
        {holdButton}
      </section>
    );

  return (
    <RunFrame
      running={running}
      needsYou={needsYou}
      chips={chips}
      items={items}
      itemsLabel={teaching ? 'TEACH ANCHORS' : 'TILT LADDER'}
      itemsAria={teaching ? 'Anchors' : 'Tilts'}
      stageNote="The live image stays on the LIVE tab — this run holds the pen, and the viewport there shows exactly what it is looking at. Drive controls for the recentring are in the rail while an anchor waits."
      count={i !== null && n !== null ? `${i} / ${n}` : '—'}
      right={right}
      abortTitle={teaching ? 'Abort the teach pass?' : 'Abort the tilt series?'}
      abortCopy="Everything written so far is kept and archived. The stage stays where it is, and the rest of the range is not visited."
    />
  );
}
