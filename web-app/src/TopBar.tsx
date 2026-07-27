import { useCallback, useEffect, useRef, useState } from 'react';
import { breakGlass, claimPen, releasePen } from './api';
import { LockIcon, PenIcon } from './icons';
import { setModalOpen } from './keyboard';
import { useAppState, type AppState, type Pen } from './store';

/** Gear, 24 viewBox, 1.7 stroke, round caps, no fills. */
function GearIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="12" cy="12" r="3.1" />
      <path d="M19.4 14.6a1.5 1.5 0 0 0 .3 1.65l.05.05a1.8 1.8 0 1 1-2.55 2.55l-.05-.05a1.5 1.5 0 0 0-1.65-.3 1.5 1.5 0 0 0-.91 1.37v.13a1.8 1.8 0 1 1-3.6 0v-.07a1.5 1.5 0 0 0-.98-1.37 1.5 1.5 0 0 0-1.65.3l-.05.05a1.8 1.8 0 1 1-2.55-2.55l.05-.05a1.5 1.5 0 0 0 .3-1.65 1.5 1.5 0 0 0-1.37-.91h-.13a1.8 1.8 0 1 1 0-3.6h.07a1.5 1.5 0 0 0 1.37-.98 1.5 1.5 0 0 0-.3-1.65l-.05-.05a1.8 1.8 0 1 1 2.55-2.55l.05.05a1.5 1.5 0 0 0 1.65.3h.07a1.5 1.5 0 0 0 .91-1.37v-.13a1.8 1.8 0 1 1 3.6 0v.07a1.5 1.5 0 0 0 .91 1.37 1.5 1.5 0 0 0 1.65-.3l.05-.05a1.8 1.8 0 1 1 2.55 2.55l-.05.05a1.5 1.5 0 0 0-.3 1.65v.07a1.5 1.5 0 0 0 1.37.91h.13a1.8 1.8 0 1 1 0 3.6h-.07a1.5 1.5 0 0 0-1.37.91Z" />
    </svg>
  );
}

type ConnTone = 'fresh' | 'aging' | 'stale';

interface ConnView {
  tone: ConnTone;
  text: string;
  fps: string | null;
}

function connectionView(
  connection: AppState['connection'],
  publisher: AppState['publisher'],
  fps: number | null,
): ConnView {
  if (connection === 'connecting') {
    return { tone: 'aging', text: 'connecting to companion…', fps: null };
  }
  if (connection !== 'open') {
    return { tone: 'stale', text: 'companion unreachable — retrying…', fps: null };
  }
  if (publisher === 'unknown') {
    return { tone: 'aging', text: 'waiting for publisher status…', fps: null };
  }
  if (publisher === 'connected') {
    return {
      tone: 'fresh',
      text: 'publisher connected',
      fps: fps === null ? null : `${fps.toFixed(1)} fps`,
    };
  }
  return { tone: 'aging', text: 'publisher disconnected — reconnecting…', fps: null };
}

/* ------------------------------------------------------------------ pen --- */

function mmss(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

/** How long the current holder has had it, ticked once a second. */
function useHeldFor(since: number | null): string | null {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (since == null) return;
    setNow(Date.now() / 1000);
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, [since]);
  if (since == null) return null;
  return mmss(now - since);
}

function PenChip({ pen, held }: { pen: Pen | null; held: string | null }) {
  if (!pen) {
    return (
      <div className="pen pen--free">
        <LockIcon size={12} />
        <span className="pen-eyebrow">PEN</span>
        <span className="pen-holder">free</span>
        <span className="pen-divider" />
        <span className="pen-reason">nobody is driving</span>
      </div>
    );
  }

  return (
    <div className={`pen pen--${pen.kind}`} role="status" aria-live="polite">
      <PenIcon size={12} />
      <span className="pen-eyebrow">PEN</span>
      <span className="pen-holder">{pen.holder}</span>
      <span className="pen-divider" />
      <span className="pen-reason">{pen.reason || 'no reason given'}</span>
      {held !== null && <span className="pen-duration">{held}</span>}
    </div>
  );
}

/* ------------------------------------------------------- break glass --- */

/**
 * What the operator was actually shown when they opened the dialog.
 *
 * Consent is to *this* interruption of *this* holder, not to "interrupt
 * whoever holds the pen when I get round to clicking". If the pen moves while
 * the dialog is up — the task finished, someone else broke in, a rev ticked —
 * the premise the operator agreed to no longer exists and the dialog closes
 * unconfirmed. Reopening shows them the new truth.
 */
interface GlassTarget {
  holder: string;
  reason: string;
  rev: number | undefined;
}

interface ModalProps {
  target: GlassTarget;
  held: string | null;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

function BreakGlassModal({ target, held, busy, onCancel, onConfirm }: ModalProps) {
  const dialog = useRef<HTMLDivElement | null>(null);
  const cancel = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    // Tell the keyboard layer to stand down while this is up, and hand focus to
    // the *safe* choice: the operator should have to travel to the dangerous
    // button, and a stray Enter should never interrupt anyone.
    setModalOpen(true);
    const restore = document.activeElement as HTMLElement | null;
    cancel.current?.focus();
    return () => {
      setModalOpen(false);
      restore?.focus?.();
    };
  }, []);

  function onKeyDown(ev: React.KeyboardEvent): void {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      onCancel();
      return;
    }
    if (ev.key !== 'Tab') return;
    // Trap Tab inside the dialog: focus escaping to the controls behind the
    // scrim would let the operator drive the scope through a decision they have
    // not made yet.
    const root = dialog.current;
    if (!root) return;
    const items = Array.from(
      root.querySelectorAll<HTMLElement>('button:not([disabled]), [tabindex]:not([tabindex="-1"])'),
    );
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    const outside = !root.contains(active);
    if (ev.shiftKey && (active === first || outside)) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && (active === last || outside)) {
      ev.preventDefault();
      first.focus();
    }
  }

  return (
    <div className="scrim" role="presentation" onClick={onCancel} onKeyDown={onKeyDown}>
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="break-glass-title"
        ref={dialog}
        onClick={(ev) => ev.stopPropagation()}
      >
        <h2 className="modal-title" id="break-glass-title">
          Interrupt {target.holder}?
        </h2>
        <p className="modal-copy">
          {target.holder} has held the pen for {held ?? '0:00'} to run{' '}
          <span className="modal-mono">{target.reason || 'an unnamed task'}</span>. Breaking the
          glass takes control away mid-task: whatever it was doing stops getting its commands
          through, and anything half-finished stays half-finished.
        </p>
        <p className="modal-copy">
          Do this when the scope is doing something you need to stop. Otherwise wait for it to
          finish and the pen comes back on its own.
        </p>
        <div className="modal-actions">
          <button type="button" className="btn" ref={cancel} onClick={onCancel}>
            Leave it alone
          </button>
          <button
            type="button"
            className="btn btn--glass"
            disabled={busy}
            onClick={onConfirm}
          >
            Break glass and take the pen
          </button>
        </div>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------- top bar --- */

export default function TopBar() {
  const state = useAppState();
  const { connection, publisher, fps, pen, penMine, kernelAttached } = state;
  const conn = connectionView(connection, publisher, fps);
  const held = useHeldFor(pen ? pen.since : null);
  const [target, setTarget] = useState<GlassTarget | null>(null);
  const [busy, setBusy] = useState(false);

  const heldElsewhere = pen !== null && !penMine;

  // The pen moved under an open dialog: the interruption the operator was
  // reading about is no longer the one that would happen. Close it and make
  // them look again.
  useEffect(() => {
    if (target === null) return;
    if (pen === null || pen.holder !== target.holder || pen.rev !== target.rev) setTarget(null);
  }, [pen, target]);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
    } finally {
      setBusy(false);
    }
  }, []);

  return (
    <>
      <header className="topbar">
        <div className="wordmark">
          <div className="wordmark-mark" />
          <div className="wordmark-text">
            <span className="wordmark-name">NIMBUS</span>
            <span className="wordmark-sub">Companion</span>
          </div>
        </div>

        <div className="topbar-divider" />

        <div className="mode">
          <span className="mode-badge">MIRROR</span>
          <span className="mode-caption">kernel owns the scope</span>
        </div>

        <div className="conn" role="status" aria-live="polite">
          <span className={`conn-dot conn-dot--${conn.tone}`} />
          <span className="conn-text">{conn.text}</span>
          {conn.fps !== null && <span className="conn-fps">{conn.fps}</span>}
        </div>

        {!kernelAttached && (
          <span className="kernel-chip" title="The companion has no command relay to talk to.">
            no kernel attached — run attend() in the notebook
          </span>
        )}

        <div className="topbar-spacer" />

        <PenChip pen={pen} held={held} />

        {!heldElsewhere &&
          (penMine ? (
            <button
              type="button"
              className="btn btn--bar"
              disabled={busy}
              onClick={() => void run(releasePen)}
              title="Give the pen back (Esc)"
            >
              Release pen
            </button>
          ) : (
            <button
              type="button"
              className="btn btn--bar btn--accent"
              disabled={busy}
              onClick={() => void run(() => claimPen('manual drive'))}
              title="Take control of the microscope from this browser"
            >
              Claim pen
            </button>
          ))}

        {/* Always present, never primary — an operator should never have to hunt
            for the way to interrupt the microscope. */}
        <button
          type="button"
          className="btn btn--bar btn--glass"
          disabled={busy || !heldElsewhere}
          title={
            heldElsewhere
              ? `Interrupt ${pen?.holder} and take the pen`
              : penMine
                ? 'You already hold the pen'
                : 'Nobody is driving — nothing to interrupt'
          }
          onClick={() =>
            pen && setTarget({ holder: pen.holder, reason: pen.reason, rev: pen.rev })
          }
        >
          Break glass
        </button>

        <button
          type="button"
          className="icon-btn"
          disabled
          title="Settings — not available yet"
          aria-label="Settings"
        >
          <GearIcon />
        </button>
      </header>

      {target && (
        <BreakGlassModal
          target={target}
          held={held}
          busy={busy}
          onCancel={() => setTarget(null)}
          onConfirm={() => {
            setTarget(null);
            // The holder the operator consented to interrupt travels with the
            // request, so a companion that checks it can refuse a break-glass
            // whose premise expired in the milliseconds after the click.
            void run(() => breakGlass('break glass — manual drive', target.holder));
          }}
        />
      )}
    </>
  );
}
