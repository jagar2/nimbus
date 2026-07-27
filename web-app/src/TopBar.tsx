import { useAppState, type AppState } from './store';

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

export default function TopBar() {
  const { connection, publisher, fps } = useAppState();
  const conn = connectionView(connection, publisher, fps);

  return (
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

      <div className="topbar-spacer" />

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
  );
}
