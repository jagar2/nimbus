import TopBar from './TopBar';
import Viewport from './viewport/Viewport';
import RightRail from './panels/RightRail';
import './shell.css';

/**
 * The console. There is exactly one route; everything below is a region of the
 * same screen. Direction 1a: viewport hero plus a single 400px rail, sized to
 * the window so nothing scrolls at 1600x900.
 */
export default function App() {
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
    </div>
  );
}
