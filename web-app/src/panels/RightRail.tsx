import DrivePad from './DrivePad';
import StagePanel from './StagePanel';
import RoiPanel from './RoiPanel';
import WindowingPanel from './WindowingPanel';
import DosePanel from './DosePanel';
import './panels.css';

/**
 * The 400px right rail, ordered by how often the operator touches each panel.
 * Drive sits above the fold with the position readout directly under it, so the
 * numbers you are steering by are never off screen while you steer. The ROI
 * library follows the stage readout because it is the other way of getting
 * somewhere — you either nudge there or you jump there — and both belong next
 * to the coordinates they act on.
 */
export default function RightRail() {
  return (
    <div className="rail">
      <DrivePad />
      <StagePanel />
      <RoiPanel />
      <WindowingPanel />
      <DosePanel />
      <div className="rail-spacer" />
    </div>
  );
}
