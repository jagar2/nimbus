import StagePanel from './StagePanel';
import WindowingPanel from './WindowingPanel';
import './panels.css';

/**
 * The 400px right rail. Panels are ordered by how often the operator touches
 * them; the spacer holds the space that acquisition, workflows and the ROI
 * library will take in later milestones.
 */
export default function RightRail() {
  return (
    <div className="rail">
      <WindowingPanel />
      <StagePanel />
      <div className="rail-spacer" />
    </div>
  );
}
