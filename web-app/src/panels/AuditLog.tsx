import { useEffect, useRef, useState } from 'react';
import { useAppState, type CommandRow } from '../store';
import { ChevronDownIcon, ChevronRightIcon } from '../icons';
import './audit.css';

/**
 * The trust surface: every command, executed or refused, with who issued it and
 * what came back. It reads like a flight recorder, not debug spam — newest at
 * the bottom, one line each, and a refusal that explains itself in place.
 */

const MINUS = '−';

function clock(t: number): string {
  const d = new Date(t * 1000);
  const pad = (n: number) => n.toString().padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** Metres come off the wire; the operator thinks in nm and µm. */
function metres(value: number): string {
  const nm = value * 1e9;
  const sign = nm < 0 ? MINUS : '+';
  const abs = Math.abs(nm);
  if (abs >= 1000) return `${sign}${round(abs / 1000)} µm`;
  return `${sign}${round(abs)} nm`;
}

function round(value: number): string {
  return String(Math.round(value * 100) / 100);
}

/**
 * Bare pose keys. A restore carries the resolved bookmark pose as `x,y,z` in
 * metres and `alpha,beta` in radians — no `_m` suffix to key off — and the
 * generic number formatter would round 1.2e-6 to `0`, printing a trip to the
 * origin where the log should show where the scope was actually sent.
 */
const POSE_METRES = new Set(['x', 'y', 'z']);
const POSE_RADIANS = new Set(['alpha', 'beta']);

function formatParam(key: string, value: unknown): string {
  const name = key.replace(/_m$/, '');
  if (typeof value === 'number' && key.endsWith('_m')) return `${name}=${metres(value)}`;
  if (typeof value === 'number' && POSE_METRES.has(key)) return `${name}=${metres(value)}`;
  if (typeof value === 'number' && POSE_RADIANS.has(key)) {
    const deg = (value * 180) / Math.PI;
    return `${name}=${deg < 0 ? MINUS : '+'}${round(Math.abs(deg))}°`;
  }
  if (typeof value === 'boolean') return `${name}=${value ? 'true' : 'false'}`;
  if (typeof value === 'number') return `${name}=${round(value)}`;
  return `${name}=${String(value)}`;
}

function signature(row: CommandRow): string {
  const parts = Object.entries(row.params).map(([k, v]) => formatParam(k, v));
  return `${row.kind}(${parts.join(', ')})`;
}

function outcomeText(row: CommandRow): string {
  switch (row.status) {
    case 'queued':
      return 'queued';
    case 'executing':
      return 'executing…';
    case 'done':
      return row.ms == null ? 'done' : `done · ${Math.round(row.ms)} ms`;
    case 'rejected':
      return 'rejected';
    default:
      return 'error';
  }
}

function tone(status: CommandRow['status']): string {
  if (status === 'done') return 'is-done';
  if (status === 'rejected' || status === 'error') return 'is-refused';
  return 'is-pending';
}

/**
 * The companion's stale-view rejections, and only those, start this way — see
 * `_veto` in `companion/control.py`.
 *
 * The recovery advice below is written for that one refusal. It used to be
 * appended whenever the frame id had merely moved on, which is true of almost
 * every refusal a moment after it happens: an operator refused for holding the
 * wrong pen was told "pen held from another session. Issued against frame #5;
 * the current frame is #8. Look at the current frame, then try again." — two
 * unrelated explanations stapled together, the second one useless advice for
 * the problem they actually had. A rejection must explain *its own* cause.
 */
const STALE_REJECTION = 'stale frame';

function isStaleRejection(reason: string | undefined): boolean {
  return reason !== undefined && reason.trim().toLowerCase().startsWith(STALE_REJECTION);
}

interface RowProps {
  row: CommandRow;
  index: number;
  currentFrameId: number | null;
}

function Row({ row, index, currentFrameId }: RowProps) {
  const refused = row.status === 'rejected' || row.status === 'error';
  const stale = isStaleRejection(row.reason);
  const drifted =
    row.frameId != null && currentFrameId != null && row.frameId !== currentFrameId;

  return (
    <div className={index % 2 === 0 ? 'audit-row' : 'audit-row is-alt'}>
      <span className="audit-time">{clock(row.t)}</span>
      <span className="audit-actor">
        <span className={`audit-dot audit-dot--${row.actor.kind}`} />
        <span className="audit-name">{row.actor.holder}</span>
      </span>
      <span className="audit-cmd">{signature(row)}</span>
      <span className={`audit-outcome ${tone(row.status)}`}>{outcomeText(row)}</span>

      {refused && (
        <div className="audit-why">
          {row.reason ?? 'The companion refused this command without giving a reason.'}
          {stale && (
            <>
              {drifted && (
                <>
                  {' '}
                  Issued against frame #{row.frameId}; the current frame is #{currentFrameId}.
                </>
              )}{' '}
              Look at the current frame, then try again.
            </>
          )}
        </div>
      )}
    </div>
  );
}

export default function AuditLog() {
  const { commands, frame } = useAppState();
  const [open, setOpen] = useState(true);
  const scroller = useRef<HTMLDivElement | null>(null);
  // Pinned to the bottom until the operator scrolls up to read something; then
  // new rows must not yank the view out from under them.
  const pinned = useRef(true);

  useEffect(() => {
    const el = scroller.current;
    if (!el || !open || !pinned.current) return;
    el.scrollTop = el.scrollHeight;
  }, [commands, open]);

  function onScroll() {
    const el = scroller.current;
    if (!el) return;
    pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  }

  return (
    <section className={open ? 'audit' : 'audit is-collapsed'}>
      <button
        type="button"
        className="audit-head"
        onClick={() =>
          setOpen((v) => {
            // Collapsing hides the scroll position; rows keep arriving behind
            // it. Reopening should land where the log lives — at the newest
            // row — rather than restoring a pin state from before the gap.
            if (v) pinned.current = true;
            return !v;
          })
        }
        aria-expanded={open}
      >
        {open ? <ChevronDownIcon size={13} /> : <ChevronRightIcon size={13} />}
        <span className="panel-eyebrow">Command log</span>
        <span className="audit-count">{commands.length}</span>
        <span className="audit-head-note">
          every command, executed or refused — newest at the bottom
        </span>
      </button>

      {open && (
        <div className="audit-body" ref={scroller} onScroll={onScroll}>
          {commands.length === 0 ? (
            <p className="audit-empty">No commands yet this session.</p>
          ) : (
            commands.map((row, i) => (
              <Row
                key={row.id}
                row={row}
                index={i}
                currentFrameId={frame ? frame.meta.frameId : null}
              />
            ))
          )}
        </div>
      )}
    </section>
  );
}
