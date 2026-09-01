import {
  abortPointStudy,
  abortRoiStudy,
  roiAbortable,
  roiBusy,
  roiCapable,
  studyAbortable,
  studyCapable,
  studyStepGateReason,
  useEds,
} from '../eds';
import { acquireGateReason } from '../drive';
import { abortGateReason, abortTiltSeries, formatDeg, useTomo } from '../tomo';
import { useAppState, type WorkflowKey } from '../store';

export interface RunningWorkflow {
  wf: WorkflowKey | null;
  name: string;
  phase: string;
  i: number | null;
  n: number | null;
  abort: (() => void) | null;
  abortReason: string | null;
  aborting: boolean;
}

const ROI_PHASE: Record<string, string> = {
  centering: 'centring on the point',
  awaiting: 'waiting for you',
  confirming: 'confirming automatically',
  confirmed: 'point confirmed',
  restoring: 'restoring the pose',
  mapping: 'mapping',
  mapped: 'point mapped',
};

export function useRunningWorkflow(): RunningWorkflow | null {
  const app = useAppState();
  const tomo = useTomo();
  const eds = useEds();

  const tiltAbortReason = abortGateReason(app);

  if (tomo.teachPending || tomo.teachRun !== null) {
    const run = tomo.teachRun;
    return {
      wf: 'tilt',
      name: 'Tilt series · teach pass',
      phase:
        run === null
          ? 'starting'
          : run.alphaDeg === null
            ? 'teaching'
            : `teaching at ${formatDeg(run.alphaDeg)}`,
      i: run?.i ?? null,
      n: run?.n ?? null,
      abort: abortTiltSeries,
      abortReason: tiltAbortReason,
      aborting: tomo.aborting,
    };
  }

  if (tomo.pending || tomo.run !== null) {
    const run = tomo.run;
    return {
      wf: 'tilt',
      name: 'Tilt series',
      phase:
        run === null
          ? 'starting'
          : run.alphaDeg === null
            ? 'acquiring'
            : `acquiring at ${formatDeg(run.alphaDeg)}`,
      i: run?.i ?? null,
      n: run?.n ?? null,
      abort: abortTiltSeries,
      abortReason: tiltAbortReason,
      aborting: tomo.aborting,
    };
  }

  if (roiBusy(eds)) {
    const run = eds.roiRun;
    const abortable = roiAbortable(eds);
    const roiAbortReason = !abortable
      ? 'the study has not reported a run yet — abort becomes available once it does'
      : !roiCapable(app)
        ? 'this companion cannot drive an ROI study'
        : acquireGateReason(app);
    return {
      wf: 'roi',
      name: 'Multi-ROI 2D EDS maps',
      phase: run === null ? 'starting' : (ROI_PHASE[run.phase] ?? run.phase),
      i: run?.i ?? null,
      n: run?.n ?? null,
      abort: abortable ? abortRoiStudy : null,
      abortReason: roiAbortReason,
      aborting: eds.roiAborting,
    };
  }

  if (eds.studyPending || eds.studyRun !== null) {
    const run = eds.studyRun;
    const abortable = studyAbortable(eds);
    const studyAbortReason = !abortable
      ? 'the study has not reported a run yet — abort becomes available once it does'
      : !studyCapable(app)
        ? 'this companion cannot drive a point study'
        : studyStepGateReason(app);
    return {
      wf: 'point',
      name: 'Point EDS spectra',
      phase: run === null ? 'starting' : 'collecting spectra',
      i: run?.i ?? null,
      n: run?.n ?? null,
      abort: abortable ? abortPointStudy : null,
      abortReason: studyAbortReason,
      aborting: eds.studyAborting,
    };
  }

  if (eds.mapPending || eds.mapRun !== null) {
    const run = eds.mapRun;
    return {
      wf: null,
      name: 'EDS map',
      phase: run === null ? 'starting' : `mapping ${run.scanW} × ${run.scanH}`,
      i: null,
      n: null,
      abort: null,
      abortReason: 'this companion has no abort for a map — stop it from the notebook',
      aborting: false,
    };
  }

  return null;
}
