import { useRef, useState } from 'react';
import { formatSeconds } from '../../eds';
import { AlertIcon, StopIcon } from '../../icons';
import ConfirmModal from '../../shell/ConfirmModal';
import { useAppState, type CommandRow } from '../../store';
import {
  MAX_TILTS,
  ROUGH_S_PER_ANCHOR,
  anchorCount,
  formatDeg,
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
import { useJournal, watchJournal } from './journal';
import { teachWaitKey, useTeachReview } from './review';
import './run.css';

watchJournal();

type ChipState = 'done' | 'active' | 'needs-you' | 'queued';
type ItemState = 'done' | 'active' | 'needs-you' | 'queued';

interface Chip {
  key: string;
  label: string;
  state: ChipState;
}

interface Item {
  key: string;
  label: string;
  state: ItemState;
}

const RUN_START_KINDS = ['teach_pass', 'tilt_series'];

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

function clock(t: number): string {
  const d = new Date(t * 1000);
  const pad = (n: number) => n.toString().padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function paramText(params: Record<string, unknown>): string {
  const parts = Object.entries(params).map(([k, v]) => {
    if (typeof v === 'number' && k.endsWith('_m')) {
      return `${k.replace(/_m$/, '')}=${Math.round(v * 1e9)} nm`;
    }
    if (typeof v === 'number') return `${k}=${Math.round(v * 1000) / 1000}`;
    return `${k}=${String(v)}`;
  });
  return parts.join(', ');
}

function commandText(row: CommandRow): string {
  const outcome =
    row.status === 'rejected' || row.status === 'error'
      ? ` — refused: ${row.reason ?? 'no reason given'}`
      : row.status === 'done'
        ? ''
        : ` · ${row.status}`;
  return `${row.actor.holder}: ${row.kind}(${paramText(row.params)})${outcome}`;
}

function runOrigin(commands: CommandRow[]): number | null {
  for (let idx = commands.length - 1; idx >= 0; idx -= 1) {
    if (RUN_START_KINDS.includes(commands[idx].kind)) return commands[idx].t;
  }
  return null;
}

export interface RunningViewProps {
  running: RunningWorkflow;
}

export default function RunningView({ running }: RunningViewProps) {
  const app = useAppState();
  const tomo = useTomo();
  const { awaiting, sending, refused } = useTeachReview();
  const journal = useJournal();
  const [confirmingAbort, setConfirmingAbort] = useState(false);
  const abortRef = useRef<HTMLButtonElement | null>(null);

  // The awaiting state outranks tomo's run bookkeeping: a reconnect heartbeat
  // can be the first and only evidence a pass is waiting, and the card must
  // show on it even before a teachRun exists.
  const needsYou = awaiting !== null;
  const teaching = needsYou || tomo.teachPending || tomo.teachRun !== null;
  const predict = tomo.mode === 'taught';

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
  const chips: Chip[] = predict || teaching ? [teachChip, seriesChip] : [seriesChip];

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
    alignDwellUs: tomo.dwellUs,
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
  const labels =
    n !== null && ladder.length !== n
      ? Array.from({ length: n }, (_, index) => `${teaching ? 'anchor' : 'tilt'} ${index + 1}`)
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
    return { key: `${at}`, label, state };
  });

  const origin = runOrigin(app.commands);
  const log = app.commands.filter((row) => origin === null || row.t >= origin);
  const feed = [
    ...journal
      .filter((entry) => origin === null || entry.t >= origin)
      .map((entry) => ({
        id: entry.id,
        t: entry.t,
        text: entry.text,
        tone: entry.tone as string,
      })),
    ...log.map((row) => ({
      id: row.id,
      t: row.t,
      text: commandText(row),
      tone:
        row.status === 'rejected' || row.status === 'error'
          ? 'bad'
          : row.actor.kind === 'web'
            ? 'human'
            : 'machine',
    })),
  ]
    .sort((a, b) => b.t - a.t)
    .slice(0, 40);

  const abortBlocked =
    running.abort === null || running.abortReason !== null || running.aborting;

  return (
    <div className="run" data-needs-you={needsYou ? 'true' : 'false'}>
      <div className="run__chips" role="list" aria-label="Phases">
        {chips.map((chip) => (
          <div className="run__chip" role="listitem" key={chip.key} data-state={chip.state}>
            <span className="run__chip-dot" />
            <span className="run__chip-label">{chip.label}</span>
          </div>
        ))}
      </div>

      <div className="run__cols">
        <div className="run__left">
          <div className="run__stage">
            <div className="run__stage-head">
              <span className="pill pill--neutral">
                <span className="pill__dot pill__dot--live" />
                {running.name}
              </span>
              <span className="run__stage-phase">
                {needsYou ? 'waiting for you' : running.phase}
              </span>
            </div>
            <p className="run__stage-note">
              The live image stays on the LIVE tab — this run holds the pen, and the viewport
              there shows exactly what it is looking at. Drive controls for the recentring are in
              the rail while an anchor waits.
            </p>
            <div className="run__stage-count mono">
              {i !== null && n !== null ? `${i} / ${n}` : '—'}
            </div>
          </div>

          <section className="run__log" aria-label="Workflow log">
            <span className="section-label">WORKFLOW LOG</span>
            {feed.length === 0 ? (
              <p className="run__log-empty">Nothing logged for this run yet.</p>
            ) : (
              <ul className="run__log-list">
                {feed.map((entry) => (
                  <li className="run__log-row" key={entry.id} data-tone={entry.tone}>
                    <span className="run__log-time mono">{clock(entry.t)}</span>
                    <span className="run__log-text">{entry.text}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>

        <div className="run__right">
          {awaiting !== null ? (
            <HandoffCard
              key={teachWaitKey(awaiting)}
              awaiting={awaiting}
              sending={sending}
              refused={refused}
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
              <div className="run__bar" role="progressbar" aria-valuemin={0} aria-valuemax={n ?? 0} aria-valuenow={i ?? 0}>
                <div
                  className="run__bar-fill"
                  style={{ width: `${((fraction ?? 0) * 100).toFixed(1)}%` }}
                />
              </div>
              <div className="run__progress-foot">
                <span className="mono">
                  {i ?? 0} of {n ?? 0} {teaching ? 'anchors' : 'tilts'}
                </span>
                <span className="mono">{timeLeft ?? '—'}</span>
              </div>
            </section>
          )}

          <section className="run__items" aria-label={teaching ? 'Anchors' : 'Tilts'}>
            <span className="section-label">{teaching ? 'TEACH ANCHORS' : 'TILT LADDER'}</span>
            <ul className="run__item-list">
              {items.map((item) => (
                <li className="run__item" key={item.key} data-state={item.state}>
                  <span className="run__item-dot" />
                  <span className="run__item-label mono">{item.label}</span>
                  <span className="run__item-state">
                    {item.state === 'done'
                      ? teaching
                        ? 'taught'
                        : 'saved'
                      : item.state === 'needs-you'
                        ? 'your turn'
                        : item.state === 'active'
                          ? 'running'
                          : 'queued'}
                  </span>
                </li>
              ))}
            </ul>
          </section>

          <button
            type="button"
            ref={abortRef}
            className="btn btn--danger btn--md btn--block"
            aria-disabled={abortBlocked}
            title={running.abortReason ?? undefined}
            onClick={() => {
              if (abortBlocked) return;
              setConfirmingAbort(true);
            }}
          >
            <StopIcon size={13} />
            {running.aborting ? 'Aborting…' : 'Abort this run'}
          </button>
          {abortBlocked && running.abortReason !== null && (
            <p className="run__gate" role="status">
              <AlertIcon size={14} />
              {running.abortReason}
            </p>
          )}
        </div>
      </div>

      {confirmingAbort && (
        <ConfirmModal
          title={teaching ? 'Abort the teach pass?' : 'Abort the tilt series?'}
          cancelLabel="Keep running"
          confirmLabel="Abort"
          fallbackFocus={abortRef}
          onCancel={() => setConfirmingAbort(false)}
          onConfirm={() => {
            setConfirmingAbort(false);
            running.abort?.();
          }}
        >
          <p className="modal__copy">
            Everything written so far is kept and archived. The stage stays where it is, and the
            rest of the range is not visited.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}
