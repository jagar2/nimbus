import { useAppState } from '../store';
import './panels.css';

const EM_DASH = '—';
const MINUS = '−';

/** Metres -> µm, 3 decimals, with a typographic minus. */
function microns(metres: number): string {
  return (metres * 1e6).toFixed(3).replace('-', MINUS);
}

/** Radians -> degrees, 1 decimal, always signed. */
function degrees(radians: number): string {
  const deg = (radians * 180) / Math.PI;
  return `${deg < 0 ? MINUS : '+'}${Math.abs(deg).toFixed(1)}°`;
}

interface CardProps {
  axis: string;
  value: string;
  /** Omitted when the value already carries its unit, as the tilt's ° does. */
  unit?: string;
  empty: boolean;
}

function Card({ axis, value, unit, empty }: CardProps) {
  return (
    <div className="stage-card">
      <span className="stage-axis">{axis}</span>
      <span className={empty ? 'stage-value is-empty' : 'stage-value'}>{value}</span>
      <span className="stage-unit">{unit ?? ''}</span>
    </div>
  );
}

export default function StagePanel() {
  const { stage } = useAppState();
  const empty = stage == null;

  return (
    <section className="panel">
      <header className="panel-head">
        <span className="panel-eyebrow">Stage</span>
      </header>
      <div className="panel-body">
        <div className="stage-grid">
          <Card axis="X" value={stage ? microns(stage.x) : EM_DASH} unit="µm" empty={empty} />
          <Card axis="Y" value={stage ? microns(stage.y) : EM_DASH} unit="µm" empty={empty} />
          <Card axis="Z" value={stage ? microns(stage.z) : EM_DASH} unit="µm" empty={empty} />
          <Card axis="α" value={stage ? degrees(stage.alpha) : EM_DASH} empty={empty} />
        </div>
        {empty && <p className="panel-caption">no stage data</p>}
      </div>
    </section>
  );
}
