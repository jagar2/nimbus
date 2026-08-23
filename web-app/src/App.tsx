import { useEffect } from 'react';
import TopBar from './TopBar';
import ShortcutOverlay from './ShortcutOverlay';
import Viewport from './viewport/Viewport';
import RightRail from './panels/RightRail';
import AuditLog from './panels/AuditLog';
import EdsPanel from './panels/EdsPanel';
import { installKeyboard } from './keyboard';
import { useAppState } from './store';
import './shell.css';

/**
 * The console. There is exactly one route; everything below is a region of the
 * same screen. Direction 1a: viewport hero, a single 400px rail, and the audit
 * strip along the bottom. The page never scrolls — the rail does, if it must.
 */
export default function App() {
  const { pen, penMine } = useAppState();
  useEffect(installKeyboard, []);

  // When someone else is driving, the whole console is ringed in their colour.
  // You should not be able to glance at this screen and think you are in charge.
  const ambient = pen && !penMine ? `ambient ambient--${pen.kind}` : null;

  return (
    <div className="app">
      <TopBar />
      <main className="app-main">
        <section className="app-hero">
          <Viewport />
        </section>
        <aside className="app-rail">
          <RightRail />
        </aside>
      </main>
      <EdsPanel />
      <AuditLog />
      {ambient && <div className={ambient} aria-hidden="true" />}
      <ShortcutOverlay />
    </div>
  );
}
