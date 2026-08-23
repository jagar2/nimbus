import { useEffect, useState } from 'react';
import DrivePad from './DrivePad';
import StagePanel from './StagePanel';
import RoiPanel from './RoiPanel';
import WindowingPanel from './WindowingPanel';
import DosePanel from './DosePanel';
import WorkflowsPanel from './WorkflowsPanel';
import { useEds } from '../eds';
import './panels.css';

/**
 * The 400px right rail, ordered by how often the operator touches each panel.
 * Drive sits above the fold with the position readout directly under it, so the
 * numbers you are steering by are never off screen while you steer. The ROI
 * library follows the stage readout because it is the other way of getting
 * somewhere — you either nudge there or you jump there — and both belong next
 * to the coordinates they act on.
 */

type Tab = 'drive' | 'workflows';

export default function RightRail() {
  const [tab, setTab] = useState<Tab>('drive');
  const eds = useEds();
  const armed = eds.mode !== 'off';

  // One-way, on the armed transition only: arming pulls the Workflows tab
  // into view, but the operator can still open Drive while a map runs.
  useEffect(() => {
    if (armed) setTab('workflows');
  }, [armed]);

  const active = tab;

  return (
    <div className="rail">
      <div className="rail-tabs" role="tablist" aria-label="Rail">
        <button
          type="button"
          className="rail-tab"
          role="tab"
          aria-selected={active === 'drive'}
          onClick={() => setTab('drive')}
        >
          Drive
        </button>
        <button
          type="button"
          className="rail-tab"
          role="tab"
          aria-selected={active === 'workflows'}
          onClick={() => setTab('workflows')}
        >
          Workflows
        </button>
      </div>

      {active === 'drive' ? (
        <>
          <DrivePad />
          <StagePanel />
          <RoiPanel />
          <WindowingPanel />
          <DosePanel />
        </>
      ) : (
        <>
          <WorkflowsPanel />
          <StagePanel />
          <WindowingPanel />
          <DosePanel />
        </>
      )}
      <div className="rail-spacer" />
    </div>
  );
}
