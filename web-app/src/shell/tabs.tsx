import AcquirePanel from '../live/AcquirePanel';
import Viewport from '../viewport/Viewport';
import { tabId, tabPanelId } from './TitleBar';
import type { ConsoleTab } from '../store';

export function LiveTab() {
  return (
    <div
      className="live"
      role="tabpanel"
      id={tabPanelId('live')}
      aria-labelledby={tabId('live')}
    >
      <div className="live__stage">
        <Viewport />
      </div>
      <aside className="task-panel" aria-label="Acquire">
        <div className="task-panel__head">
          <span className="section-label">ACQUIRE</span>
        </div>
        <AcquirePanel />
      </aside>
    </div>
  );
}

interface PlaceholderProps {
  tab: ConsoleTab;
  title: string;
  lede: string;
  note: string;
}

function Placeholder({ tab, title, lede, note }: PlaceholderProps) {
  return (
    <div
      className="page"
      role="tabpanel"
      id={tabPanelId(tab)}
      aria-labelledby={tabId(tab)}
      tabIndex={0}
    >
      <div className="page__head">
        <h1 className="page__title">{title}</h1>
        <p className="page__lede">{lede}</p>
      </div>
      <div className="card page__card">
        <span className="section-label">NOT BUILT YET</span>
        <p className="page__note">{note}</p>
      </div>
    </div>
  );
}

export function WorkflowsTab() {
  return (
    <Placeholder
      tab="workflows"
      title="Workflows"
      lede="Tilt series, point EDS spectra and multi-ROI 2D EDS maps, each set up on its own page."
      note="The hub, the wizards and the running view arrive with the workflow milestones. Until then, run workflows from the notebook — the pen chip above shows when one is holding the scope."
    />
  );
}

export function ReviewTab() {
  return (
    <Placeholder
      tab="review"
      title="Review"
      lede="Every run that has been written, with its contact sheet, its maps and the settings to run it again."
      note="Run listing reads run manifests the companion does not yet serve. Runs written today are on disk under the data root and can be opened from the notebook."
    />
  );
}
