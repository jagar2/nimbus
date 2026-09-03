import { useMemo, useState } from 'react';
import {
  CENTRE_BEAM_NOTE,
  CENTRE_STAGE_NOTE,
  DRIFT_BAND_TARGET_S,
  DRIFT_UNVALIDATED_NOTE,
  MAP_DWELL_MAX_S,
  MAP_DWELL_MIN_S,
  MAX_SIGMA_MAX,
  MAX_SIGMA_MIN,
  MAX_STUDY_POINTS,
  MIN_SIGMA_MAX,
  MIN_SIGMA_MIN,
  NOTE_MAX,
  ROI_FRAMES_MAX,
  ROI_FRAMES_MIN,
  ROI_MAG_AUTO_ABSENT,
  ROI_MAG_MODE_DEFAULT,
  SCAN_MAX,
  SCAN_MIN,
  SURVEY_DWELL_MAX_S,
  SURVEY_DWELL_MIN_S,
  THRESHOLD_MAX,
  THRESHOLD_MIN,
  addManualPoint,
  blobsGateReason,
  centreBeamGateReason,
  cleanRoiMag,
  clearBlobs,
  driftGateReason,
  driftOverheadSeconds,
  edsState,
  formatSeconds,
  removeBlob,
  requestDetectBlobs,
  roiGateReason,
  selectedBlobs,
  setCentreWith,
  setDriftCompensation,
  setDriftCorrect,
  setDwellSurvey,
  setFrames,
  setMapDwellS,
  setMaxSigma,
  setMinSigma,
  setNote,
  setScanH,
  setScanW,
  setSurveyDwellS,
  setThreshold,
  startRoiStudy,
  surveyMaxPasses,
  useEds,
  type RoiCentreMode,
  type RoiMagMode,
} from '../../eds';
import { CALIBRATE_EXPLAINER } from '../../drive';
import { NumberField } from '../../panels/EdsControls';
import { CalibrateTargetingButton } from '../../rail/CalibrateTargeting';
import { useAppState } from '../../store';
import {
  EstimateCard,
  RadioCardGroup,
  SettingsGroup,
  SettingsNote,
  SettingsRow,
  StepperRow,
  ToggleRow,
  WizardShell,
  useWizard,
  type WizardStep,
} from '../../wizard';
import { AbsentRow } from '../shared/AbsentRow';
import { PeriodicTable } from '../shared/PeriodicTable';
import { SurveyPicker } from '../shared/SurveyPicker';
import { formatShiftUm, useSurveyCapture } from '../shared/useSurveyCapture';
import {
  DWELL_LADDER_S,
  FRAMES_LADDER,
  SCAN_LADDER,
  estimateRoi,
  formatPointMag,
  ladderMove,
  type RoiMagChoice,
  type RoiSettings,
} from './estimate';
import './roi.css';

/** Points are identified by where they sit, because that is all the wire carries. */
function pointKey(p: { x: number; y: number }): string {
  return `${p.x},${p.y}`;
}

const DRIFT_EXCLUSIVE =
  'The two corrections are mutually exclusive — the row-band method corrects inside one long map, the Velox method re-takes the map as frames and aligns them. Turning one on turns the other off.';
const DRIFT_COMPENSATION_NOTE =
  'Velox’s method: the map is acquired as N frames and each is cross-correlated onto the first before they are summed. With a drift box drawn at a handoff that box is what gets re-scanned and correlated; with none, the frames themselves are the reference — the kernel’s default.';
const DRIFT_PRE_MAP_ONLY =
  'Off: the acquire pass still cross-correlates onto the confirmed view before each map whenever the session holds a beam-shift calibration — what this adds is correction inside the map, between bands.';
const REFERENCE_DWELL_ABSENT =
  'the reference image is taken at the companion’s own scan settings — roi_study carries no reference dwell, only the map dwell below';
const OVERLAP_ABSENT =
  'the detector’s overlap is fixed in the kernel and detect_blobs carries no overlap parameter, so only σ and threshold reach it';
const ELEMENTS_CLIENT_ONLY =
  'roi_study takes no element list, so nothing here reaches the scope: the maps are collected whole and this selection is kept in the browser for when REVIEW can quantify them';
const DETECT_REUSES =
  'Detect runs on the survey itself — no frame is acquired, no dose is spent, and the survey does not change, so σ and threshold can be tried as often as you like';

export interface RoiWizardProps {
  onExit: () => void;
  preset?: RoiSettings;
}

export default function RoiWizard({ onExit, preset }: RoiWizardProps) {
  const eds = useEds();
  const app = useAppState();

  const [magMode, setMagMode] = useState<RoiMagChoice>(preset?.magMode ?? ROI_MAG_MODE_DEFAULT);
  const [remember, setRemember] = useState(true);
  const [elements, setElements] = useState<string[]>([]);

  /**
   * Remembered magnifications, bound to the point each one belongs to.
   *
   * A saved set arrives as an array parallel to the point list *as it was when
   * the set was saved*. Keeping it an array makes every later edit a silent
   * reassignment — drop R2 and every magnification after it slides onto the
   * wrong particle, which in `ask_once` is how a run goes unattended with
   * somebody else's numbers. Resolved to identity once, here, and never
   * consulted by index again.
   */
  const [magByPoint, setMagByPoint] = useState<Map<string, number>>(() => {
    const out = new Map<string, number>();
    const asked = preset?.pointMag ?? [];
    const loaded = selectedBlobs(edsState());
    asked.forEach((mag, i) => {
      const point = loaded[i];
      if (point === undefined) return;
      const clean = cleanRoiMag(mag);
      if (clean === null) return;
      out.set(pointKey(point), clean);
    });
    return out;
  });

  const {
    survey,
    liveFrame,
    capturing,
    captureError,
    acquireGate,
    captureSurvey,
    surveyMoved,
    stageMoved,
    shiftM,
    supersededReason,
  } = useSurveyCapture({
    // A point is a position in a survey, and a magnification is a point's. A
    // new survey is a new image, so both go with the old one rather than
    // hanging over onto pixels that mean something else now.
    onAdopt: () => {
      setMagByPoint(new Map());
      clearBlobs();
    },
  });

  const points = selectedBlobs(eds);
  const n = points.length;
  const manual = points.filter((p) => p.manual).length;
  const rememberedList = points.map((p) => magByPoint.get(pointKey(p)) ?? null);
  const remembered = remember ? rememberedList.filter((m) => m !== null).length : 0;
  const sendPointMag = remember && remembered > 0 ? rememberedList : null;

  const scopeGate = roiGateReason(app);
  const calibrated = app.capabilities.beam_calibrated === true;
  const driftGate = driftGateReason(app);
  const driftOn = eds.driftCorrect && driftGate === null;
  const compensationOn = eds.driftCompensation && !driftOn;
  const frames = eds.frames;

  const centreBeamGate = centreBeamGateReason(app);
  const centreWith: RoiCentreMode =
    eds.centreWith === 'beam' && centreBeamGate === null ? 'beam' : 'stage';
  const centreWord = centreWith === 'beam' ? 'beam shift' : 'stage';

  const surveyOn = eds.dwellSurvey;
  const surveyDwell = eds.surveyDwellS;
  const surveyCeiling = surveyMaxPasses(surveyDwell);

  const estimate = estimateRoi({
    points: n,
    remembered,
    magMode,
    scanW: eds.scanW,
    scanH: eds.scanH,
    dwellS: eds.mapDwellS,
    driftCorrect: driftOn,
    frames,
    surveyDwellS: surveyOn ? surveyDwell : null,
  });
  const driftMapBands = estimate.bandsPerMap;
  const square = eds.scanW === eds.scanH;
  const gridLabel = square ? `${eds.scanW}²` : `${eds.scanW} × ${eds.scanH}`;
  const tooMany = n > MAX_STUDY_POINTS;

  const surveyGate = () =>
    survey === null ? 'acquire a survey image before picking points' : null;
  const pointsGate = () =>
    n === 0
      ? 'place at least one point on the survey'
      : tooMany
        ? `at most ${MAX_STUDY_POINTS} regions in one study`
        : null;
  /**
   * The survey is only usable while it is still the frame the companion holds.
   *
   * `roi_study` takes pixel positions and applies them to whatever frame is
   * current when it starts — it is never told which image they were picked in.
   * The earlier steps say so; here it is enforced, because past this point the
   * next thing that happens is the stage moving. Detection is held to the same
   * rule: it reads the held frame, so it only describes the survey while the
   * two are the same frame.
   */
  const currentGate = () => supersededReason;

  const detectGate = blobsGateReason(app) ?? currentGate();

  const steps = useMemo<WizardStep[]>(() => {
    const surveyStep: WizardStep = {
      id: 'survey',
      title: 'Reference survey',
      gate: surveyGate,
      render: () => (
        <SettingsGroup title="Reference survey">
          <SettingsNote>
            {survey === null
              ? 'Start scanning in the Instrument rail, frame the area you care about, then acquire it. Every point you pick is a location inside this image, and the study centres the stage on each one at this magnification.'
              : '✓ Survey acquired. Re-acquire if you have moved the stage since.'}
          </SettingsNote>
          <SettingsRow>
            <button
              type="button"
              className="btn btn--primary btn--md btn--block"
              disabled={acquireGate !== null || capturing}
              title={acquireGate ?? 'Acquire a frame and keep it as the survey image'}
              onClick={captureSurvey}
            >
              {capturing
                ? 'Acquiring…'
                : survey === null
                  ? 'Acquire as survey image'
                  : 'Re-acquire survey'}
            </button>
          </SettingsRow>
          <SettingsNote>
            The frame is acquired at the dwell and scan size set in the Instrument rail, not
            here — this step keeps the frame it produced, it does not choose one.
          </SettingsNote>
          {captureError !== null && (
            <SettingsNote tone="warn">
              {`The acquire did not produce a survey: ${captureError}`}
            </SettingsNote>
          )}
          {survey !== null && (
            <SettingsNote>
              {`Survey frame #${survey.meta.frameId} · ${survey.meta.shape[1]} × ${survey.meta.shape[0]}` +
                (survey.meta.magKx === null ? '' : ` · ${survey.meta.magKx} k×`) +
                (survey.meta.dwellUs === null ? '' : ` · ${survey.meta.dwellUs} µs`)}
            </SettingsNote>
          )}
          {survey !== null && (surveyMoved || stageMoved) && (
            <SettingsNote tone={stageMoved ? 'warn' : 'default'}>
              {stageMoved && shiftM !== null
                ? `The stage has moved ${formatShiftUm(shiftM)} since the survey was captured, so the points you pick will not sit where you picked them. Re-acquire.`
                : 'The companion has taken newer frames since this one. The study aims at the frame that is current when it starts, so re-acquire if you have moved the stage since.'}
            </SettingsNote>
          )}
          {acquireGate !== null && <SettingsNote tone="warn">{acquireGate}</SettingsNote>}
        </SettingsGroup>
      ),
    };

    const pickStep: WizardStep = {
      id: 'points',
      title: 'Pick points',
      gate: pointsGate,
      render: () => (
        <>
          <SettingsGroup title="Points">
            <SettingsNote>
              Click the survey to drop a point, click a point to remove it. Each one is a place
              the study centres on and asks you to zoom in before its map.
            </SettingsNote>
            <SettingsRow label="Placed">
              <span className="mono wf-value">
                {`${n} point${n === 1 ? '' : 's'}${manual > 0 ? ` · ${manual} by hand` : ''}`}
              </span>
            </SettingsRow>
            {n > 0 && (
              <ol className="wf-list">
                {points.map((p, i) => (
                  <li className="wf-list__row" key={p.id}>
                    <span className="wf-list__name">R{i + 1}</span>
                    <span className="mono wf-list__at">
                      {Math.round(p.x)}, {Math.round(p.y)}
                    </span>
                    <span className="wf-list__rest">
                      {formatPointMag(rememberedList[i])}
                    </span>
                    <button
                      type="button"
                      className="btn btn--quiet btn--xs"
                      title={`Drop R${i + 1} from the list`}
                      aria-label={`Drop region ${i + 1} of ${n} at ${Math.round(p.x)}, ${Math.round(p.y)}`}
                      onClick={() => removeBlob(p.id)}
                    >
                      Drop
                    </button>
                  </li>
                ))}
              </ol>
            )}
            {tooMany && (
              <SettingsNote tone="warn">
                {`${n} points is past the ${MAX_STUDY_POINTS} the companion accepts in one study — drop some.`}
              </SettingsNote>
            )}
            <SettingsRow>
              <button
                type="button"
                className="btn btn--md"
                disabled={eds.blobs.length === 0}
                title="Discard every placed and detected point"
                onClick={clearBlobs}
              >
                Clear all points
              </button>
            </SettingsRow>
            <SettingsNote>
              No magnification is remembered on a fresh point set, so every entry reads “none
              remembered”. A set loaded from a past run brings its magnifications with it.
            </SettingsNote>
          </SettingsGroup>
          <SettingsGroup title="Detection">
            <div className="wf-fields">
              <NumberField
                id="roi-wiz-min-sigma"
                label="Min σ"
                unit="px"
                value={eds.minSigma}
                min={MIN_SIGMA_MIN}
                max={MIN_SIGMA_MAX}
                commit={setMinSigma}
                read={() => edsState().minSigma}
              />
              <NumberField
                id="roi-wiz-max-sigma"
                label="Max σ"
                unit="px"
                value={eds.maxSigma}
                min={MAX_SIGMA_MIN}
                max={MAX_SIGMA_MAX}
                commit={setMaxSigma}
                read={() => edsState().maxSigma}
              />
            </div>
            <NumberField
              id="roi-wiz-threshold"
              label="Threshold"
              unit=""
              value={eds.threshold}
              min={THRESHOLD_MIN}
              max={THRESHOLD_MAX}
              commit={setThreshold}
              read={() => edsState().threshold}
            />
            <AbsentRow label="Overlap" value="fixed" why={OVERLAP_ABSENT} />
            <SettingsNote tone="warn">{OVERLAP_ABSENT}</SettingsNote>
            <SettingsRow>
              <button
                type="button"
                className="btn btn--md btn--block"
                disabled={detectGate !== null || eds.detectPending}
                title={detectGate ?? DETECT_REUSES}
                onClick={() => requestDetectBlobs({ reuseFrame: true })}
              >
                {eds.detectPending
                  ? 'Detecting…'
                  : eds.blobs.length > 0
                    ? 'Re-detect particles'
                    : 'Detect particles'}
              </button>
            </SettingsRow>
            <SettingsNote>{DETECT_REUSES}</SettingsNote>
            {eds.blobs.length > 0 && (
              <SettingsNote tone="warn">
                {`A detection replaces the whole list — the ${eds.blobs.length} point${eds.blobs.length === 1 ? '' : 's'} on the survey now${manual > 0 ? `, including the ${manual} you placed by hand,` : ''} would go with it.`}
              </SettingsNote>
            )}
            <SettingsNote>
              Detection is an aid, never a prerequisite: a study of hand-picked points runs
              exactly the same way.
            </SettingsNote>
            {detectGate !== null && <SettingsNote tone="warn">{detectGate}</SettingsNote>}
          </SettingsGroup>
        </>
      ),
    };

    const loopStep: WizardStep = {
      id: 'loop',
      title: 'Reference loop',
      render: () => (
        <>
          <SettingsGroup title="How the magnification is set">
            <RadioCardGroup<RoiMagChoice>
              name="roi-mag-mode"
              legend="How the magnification is set"
              value={magMode}
              onChange={setMagMode}
              options={[
                {
                  value: 'ask_every',
                  label: 'Ask me at every point',
                  description:
                    'The loop centres each point, then waits — at every point, including the ones that already carry a remembered magnification, where the value is dialled in for you before it stops.',
                },
                {
                  value: 'ask_once',
                  label: 'Ask me once, reuse for all points',
                  description:
                    'Stops only where no answer exists: the first point without a remembered magnification. That answer is then reused for every later point that has none of its own.',
                },
                {
                  value: 'target_auto',
                  label: 'Use the target magnification, do not stop',
                  badge: 'not implemented',
                  disabled: true,
                  description: ROI_MAG_AUTO_ABSENT,
                },
              ]}
            />
            <ToggleRow
              label="Send each point’s remembered magnification"
              checked={remember}
              onChange={setRemember}
            />
            <SettingsNote>
              {remembered > 0
                ? `${remembered} of ${n} point${n === 1 ? '' : 's'} carry a remembered magnification.`
                : 'Nothing is remembered for this point set, so no magnification is sent whatever this toggle says — the loop asks and records what you dial.'}
            </SettingsNote>
            <SettingsNote>
              {magMode === 'ask_once'
                ? `${estimate.stops === 0 ? 'No stop' : 'One stop'}: ${estimate.stops === 0 ? 'every point already has a magnification, so the setup pass runs without you' : 'the first point with nothing remembered, reused for the rest'}.`
                : `${n} stop${n === 1 ? '' : 's'} — one per point.`}
            </SettingsNote>
          </SettingsGroup>
          <SettingsGroup title="How each region is reached">
            <RadioCardGroup<RoiCentreMode>
              name="roi-centre-with"
              legend="Centre each region with"
              value={centreWith}
              onChange={setCentreWith}
              options={[
                {
                  value: 'beam',
                  label: 'Beam shift',
                  disabled: centreBeamGate !== null,
                  description: centreBeamGate ?? CENTRE_BEAM_NOTE,
                },
                {
                  value: 'stage',
                  label: 'Stage',
                  description: CENTRE_STAGE_NOTE,
                },
              ]}
            />
            <SettingsNote tone={centreBeamGate === null ? undefined : 'warn'}>
              {centreBeamGate ??
                'Sent as centre_with — the kernel refuses beam without a calibration, so the choice is made here where the session can be asked.'}
            </SettingsNote>
            {centreBeamGate !== null && (
              <>
                <SettingsRow label="Targeting calibration">
                  <CalibrateTargetingButton />
                </SettingsRow>
                <SettingsNote>{CALIBRATE_EXPLAINER}</SettingsNote>
              </>
            )}
          </SettingsGroup>
          <SettingsGroup title="Reference image">
            <AbsentRow
              label="Reference dwell"
              value="companion’s"
              why={REFERENCE_DWELL_ABSENT}
            />
            <SettingsNote tone="warn">{REFERENCE_DWELL_ABSENT}</SettingsNote>
            <SettingsNote>
              After each confirm the loop returns to the survey magnification itself, so the
              next centring happens in the same frame of reference. There is nothing for you to
              zoom back out.
            </SettingsNote>
          </SettingsGroup>
        </>
      ),
    };

    const mapsStep: WizardStep = {
      id: 'maps',
      title: 'EDS maps',
      render: () => (
        <>
          <SettingsGroup title="Map">
            <StepperRow
              label="Map size"
              value={gridLabel}
              onDecrement={() => {
                const next = ladderMove(SCAN_LADDER, Math.max(eds.scanW, eds.scanH), -1);
                setScanW(next);
                setScanH(next);
              }}
              onIncrement={() => {
                const next = ladderMove(SCAN_LADDER, Math.max(eds.scanW, eds.scanH), 1);
                setScanW(next);
                setScanH(next);
              }}
              decrementDisabled={Math.min(eds.scanW, eds.scanH) <= SCAN_MIN}
              incrementDisabled={Math.max(eds.scanW, eds.scanH) >= SCAN_MAX}
            />
            {!square && (
              <SettingsNote tone="warn">
                {`The EDS panel left a ${eds.scanW} × ${eds.scanH} grid; stepping the size here squares it.`}
              </SettingsNote>
            )}
            <StepperRow
              label="Dwell"
              value={`${eds.mapDwellS} s / px`}
              onDecrement={() => setMapDwellS(ladderMove(DWELL_LADDER_S, eds.mapDwellS, -1))}
              onIncrement={() => setMapDwellS(ladderMove(DWELL_LADDER_S, eds.mapDwellS, 1))}
              decrementDisabled={eds.mapDwellS <= MAP_DWELL_MIN_S}
              incrementDisabled={eds.mapDwellS >= MAP_DWELL_MAX_S}
            />
            <SettingsNote>
              {`${estimate.spectraPerMap} spectra a map, ${formatSeconds(estimate.perFrameSeconds)} a frame including the setup the companion prices per map${frames === 1 ? '' : `, ${formatSeconds(estimate.perMapSeconds)} for all ${frames}`}.`}
            </SettingsNote>
            <StepperRow
              label="Frames"
              value={frames === 1 ? '1 frame' : `${frames} frames`}
              onDecrement={() => setFrames(ladderMove(FRAMES_LADDER, frames, -1))}
              onIncrement={() => setFrames(ladderMove(FRAMES_LADDER, frames, 1))}
              decrementDisabled={frames <= ROI_FRAMES_MIN}
              incrementDisabled={frames >= ROI_FRAMES_MAX}
            />
            <SettingsNote>
              {frames === 1
                ? `One pass over the map area. ${ROI_FRAMES_MIN}–${ROI_FRAMES_MAX} frames may be asked for; each is a whole pass, so both the time and the dose are multiplied by the count. A handoff can override this for its own region.`
                : `${frames} passes over the map area, summed. Dose is pixels × dwell × frames, so this region costs ${frames}× what one frame does — ${formatSeconds(estimate.perMapSeconds)} a map. A handoff can override this for its own region.`}
            </SettingsNote>
            <ToggleRow
              label="Row-band drift correction (legacy)"
              checked={driftOn}
              disabled={driftGate !== null}
              onChange={setDriftCorrect}
            />
            <SettingsNote tone="warn">
              {driftGate ??
                `Each map is acquired in bands of about ${DRIFT_BAND_TARGET_S} s — roughly ${driftMapBands} band${driftMapBands === 1 ? '' : 's'} at this grid and dwell — and between bands the loop measures the drift and nulls it with the beam shift. ${DRIFT_UNVALIDATED_NOTE}.`}
            </SettingsNote>
            <SettingsNote>
              {driftOn
                ? `An estimated ${formatSeconds(driftOverheadSeconds(driftMapBands))} of every frame above is the realigning between bands.`
                : DRIFT_PRE_MAP_ONLY}
            </SettingsNote>
            <ToggleRow
              label={`Drift compensation (Velox method: ${frames} frame${frames === 1 ? '' : 's'}, cross-correlated)`}
              checked={compensationOn}
              onChange={setDriftCompensation}
            />
            <SettingsNote>{DRIFT_COMPENSATION_NOTE}</SettingsNote>
            <SettingsNote tone="warn">
              {compensationOn && frames === 1
                ? `${DRIFT_EXCLUSIVE} At one frame there is nothing to correlate — raise the frame count above for this to do anything.`
                : DRIFT_EXCLUSIVE}
            </SettingsNote>
          </SettingsGroup>
          <SettingsGroup title="Dwell survey">
            <ToggleRow
              label="Survey the dwell on the first point"
              checked={surveyOn}
              onChange={setDwellSurvey}
            />
            <NumberField
              id="roi-wiz-survey-dwell"
              label="Pass dwell"
              unit="s / px"
              value={surveyDwell}
              min={SURVEY_DWELL_MIN_S}
              max={SURVEY_DWELL_MAX_S}
              disabled={!surveyOn}
              commit={setSurveyDwellS}
              read={() => edsState().surveyDwellS}
            />
            <SettingsNote>
              {surveyOn
                ? `After R1 is confirmed the run stops and maps it at ${surveyDwell} s / px — ${formatSeconds(estimate.surveyPassSeconds ?? 0)} a pass at this grid. Each extra pass is another cheap map of the same region and the counts add up, so two passes read about like one map at ${surveyDwell * 2} s / px.`
                : 'Off: every region is mapped at the dwell set above, chosen before anything was measured.'}
            </SettingsNote>
            <SettingsNote>
              {`Accepting locks passes × ${surveyDwell} s / px as the map dwell for the whole batch, R1 included — its map is taken fresh in the acquire pass at the locked dwell, so the survey passes are never the batch's data. Skipping in the run leaves the batch at the ${eds.mapDwellS} s / px set above.`}
            </SettingsNote>
            <SettingsNote tone="warn">
              {`A map may be asked for at most ${MAP_DWELL_MAX_S} s / px, so at ${surveyDwell} s / px up to ${surveyCeiling} pass${surveyCeiling === 1 ? '' : 'es'} fit under it — ${surveyCeiling} pass${surveyCeiling === 1 ? '' : 'es'} lock ${surveyCeiling * surveyDwell} s / px. The passes are separate archived runs, and the accumulated picture the run shows is a client-side sum — drift between passes blurs it slightly.`}
            </SettingsNote>
          </SettingsGroup>
          <SettingsGroup title="Expected elements">
            <PeriodicTable
              selected={elements}
              onToggle={(symbol) =>
                setElements(
                  elements.includes(symbol)
                    ? elements.filter((e) => e !== symbol)
                    : [...elements, symbol],
                )
              }
            />
            <SettingsRow label="Included">
              <span className="mono wf-value">
                {elements.length === 0 ? 'none' : elements.join(' ')}
              </span>
            </SettingsRow>
            <SettingsNote tone="warn">{ELEMENTS_CLIENT_ONLY}</SettingsNote>
          </SettingsGroup>
        </>
      ),
    };

    const reviewStep: WizardStep = {
      id: 'review',
      title: 'Review & run',
      gate: () => scopeGate ?? surveyGate() ?? pointsGate() ?? currentGate(),
      nextLabel: `Run workflow · ${n} region${n === 1 ? '' : 's'}`,
      footerNote: 'the workflow takes the pen when you run it and releases it when it ends',
      render: () => (
        <SettingsGroup title="What will happen">
          <SettingsNote>
            {`1 · The study aims at the frame the companion holds when it starts, and reads the survey magnification from the column at that moment. ${n} point${n === 1 ? '' : 's'} are sent as pixel positions in it.`}
          </SettingsNote>
          <SettingsNote>
            {`2 · Setup pass, one region at a time: ${centreWith === 'beam' ? 'the beam shift centres' : 'the stage centres'} on the point at survey magnification, ${
              magMode === 'ask_once'
                ? estimate.stops === 0
                  ? 'and — every point carrying a remembered magnification — it never stops for you'
                  : 'and stops once, at the first point with nothing remembered; every later point reuses that answer'
                : 'and stops for you at every point'
            }. At a stop you magnify in, frame the particle and confirm; the loop records the pose and returns to the survey magnification itself.`}
          </SettingsNote>
          {surveyOn && (
            <SettingsNote>
              {`2b · Dwell survey, attended, once: after R1 is confirmed the run maps it at ${surveyDwell} s / px and waits. Add passes until the accumulated counts look right — the counts add up — then accept, which locks passes × ${surveyDwell} s / px as the map dwell for every region, R1 included and re-mapped fresh at it. Skip and the batch maps at ${eds.mapDwellS} s / px. Up to ${surveyCeiling} pass${surveyCeiling === 1 ? '' : 'es'} fit under the ${MAP_DWELL_MAX_S} s / px ceiling, which is ${surveyCeiling * surveyDwell} s / px.`}
            </SettingsNote>
          )}
          <SettingsNote>
            {`3 · Acquire pass, unattended, only after the last region is confirmed: each recorded pose is restored — magnify out, move, magnify back in, beam shift restored${calibrated ? ', then a cross-correlation onto the confirmed view' : ' (no correlation: this session has no beam-shift calibration)'} — and ${frames === 1 ? `one ${gridLabel} map is` : `${frames} ${gridLabel} frames are`} collected at ${eds.mapDwellS} s a pixel${frames === 1 ? '' : `, cross-correlated onto the first and summed${compensationOn ? '' : ' only if drift compensation is on'}`}${driftOn ? `, in about ${driftMapBands} band${driftMapBands === 1 ? '' : 's'} with a drift correction between each — ${DRIFT_UNVALIDATED_NOTE}` : ''}. At a handoff you may draw a smaller map area and a drift box on the live view; a region with no box drawn is mapped over the full field.`}
          </SettingsNote>
          <SettingsNote>
            {`4 · ${formatSeconds(estimate.perFrameSeconds)} a frame × ${frames} frame${frames === 1 ? '' : 's'} = ${formatSeconds(estimate.perMapSeconds)} a map, × ${n} = ${formatSeconds(estimate.mapsSeconds)} of mapping. A handoff that draws a smaller map area or overrides the frame count moves its own region off this figure. The pose restore before each map is not priced — nothing measures how long a magnify-out, move and correlation take, so the estimate below counts the maps only and will run long.`}
          </SettingsNote>
          <SettingsNote>
            {`5 · Each region's map is archived as its own run, and the study keeps the survey, the point list, the confirmed poses and the magnification of each${elements.length > 0 ? `. The ${elements.length} element${elements.length === 1 ? '' : 's'} you picked are not among them — they stay in this browser` : ''}.`}
          </SettingsNote>
          <SettingsNote>
            {`Sent as mag_mode ${magMode === 'target_auto' ? ROI_MAG_MODE_DEFAULT : magMode} and centre_with ${centreWith} — centring by ${centreWord}${sendPointMag === null ? ', with no point_mag — every region is asked fresh' : `, with point_mag for ${remembered} of ${n} region${n === 1 ? '' : 's'}`}${driftOn ? ', and drift_correct true' : ''}${compensationOn ? ', and drift_compensation true' : ''}, with frames ${frames}${surveyOn ? `, and dwell_survey true with survey_dwell_s ${surveyDwell}` : ''}. Each handoff sends its own map_region, drift_region and frames with roi_study_continue.`}
          </SettingsNote>
          {scopeGate !== null && <SettingsNote tone="warn">{scopeGate}</SettingsNote>}
          {currentGate() !== null && (
            <SettingsNote tone="warn">
              {`${currentGate()}. The points below are positions in an image the study would not be looking at.`}
            </SettingsNote>
          )}
        </SettingsGroup>
      ),
    };

    return [surveyStep, pickStep, loopStep, mapsStep, reviewStep];
  }, [
    eds,
    app,
    survey,
    surveyMoved,
    stageMoved,
    shiftM,
    capturing,
    captureSurvey,
    supersededReason,
    captureError,
    liveFrame,
    magMode,
    remember,
    remembered,
    elements,
    points,
    n,
    manual,
    tooMany,
    estimate,
    square,
    gridLabel,
    calibrated,
    centreBeamGate,
    centreWith,
    centreWord,
    driftGate,
    driftOn,
    compensationOn,
    frames,
    driftMapBands,
    acquireGate,
    detectGate,
    scopeGate,
    sendPointMag,
    rememberedList,
    surveyOn,
    surveyDwell,
    surveyCeiling,
  ]);

  const nav = useWizard(steps);
  const picking = nav.step?.id === 'points';

  const estimateCard = (
    <EstimateCard
      rows={[
        { label: `${n} region${n === 1 ? '' : 's'}`, value: `${formatSeconds(estimate.perMapSeconds)} each` },
        { label: 'Map grid', value: `${gridLabel} · ${eds.mapDwellS} s / px` },
        {
          label: 'Frames a map',
          value: `${frames} × ${formatSeconds(estimate.perFrameSeconds)}`,
        },
        {
          label: 'Drift',
          value: driftOn ? 'row bands (legacy)' : compensationOn ? 'Velox frames' : 'none in-map',
        },
        {
          label: 'Stops for you',
          value: `${estimate.stops} of ${n}`,
        },
        ...(surveyOn
          ? [
              {
                label: 'Dwell survey · R1',
                value: `${formatSeconds(estimate.surveyPassSeconds ?? 0)} a pass`,
              },
            ]
          : []),
      ]}
      attended={{
        label: surveyOn
          ? `Your time · ${estimate.stops} magnify-in${estimate.stops === 1 ? '' : 's'} + the dwell survey`
          : `Your time · ${estimate.stops} magnify-in${estimate.stops === 1 ? '' : 's'}`,
        unpredictable: estimate.stops > 0 || surveyOn,
        value: estimate.stops === 0 && !surveyOn ? 'none — nothing stops for you' : undefined,
      }}
      unattended={{ label: 'Unattended · maps', value: formatSeconds(estimate.mapsSeconds) }}
      total={{
        label: 'Total',
        value: estimate.stops === 0 && !surveyOn ? formatSeconds(estimate.mapsSeconds) : undefined,
        unpredictable: estimate.stops > 0 || surveyOn,
      }}
      note={
        surveyOn
          ? 'The dwell survey waits on you and takes as many passes as you ask for, so neither its time nor the batch dwell it locks can be estimated from here — the unattended figure below prices the maps at the dwell set in step 4, not at whatever the survey locks.'
          : estimate.stops > 0
            ? 'Every stop waits on you and never times out, so the setup pass cannot be estimated end to end. The unattended figure counts the maps only — the pose restore before each one is real time nobody has measured.'
            : 'The unattended figure counts the maps only — the pose restore before each one is real time nobody has measured, so the run will go long.'
      }
    />
  );

  const evidenceFrame = survey ?? (nav.step?.id === 'survey' ? liveFrame : null);

  return (
    <div className="roi-wiz" data-current-step={nav.step?.id ?? ''}>
      <WizardShell
        nav={nav}
        workflowName="Multi-ROI 2D EDS maps"
        note={eds.note}
        noteMaxLength={NOTE_MAX}
        onNoteChange={setNote}
        onExit={onExit}
        onRun={() => {
          // The footer already refuses a blocked step; this is the same check
          // at the point of dispatch, where a stale closure cannot get past it.
          if (scopeGate ?? surveyGate() ?? pointsGate() ?? currentGate()) return;
          startRoiStudy({
            magMode: (magMode === 'target_auto'
              ? ROI_MAG_MODE_DEFAULT
              : magMode) as RoiMagMode,
            ...(sendPointMag !== null ? { pointMag: sendPointMag } : {}),
            driftCorrect: driftOn,
            driftCompensation: compensationOn,
            frames,
            centreWith,
            dwellSurvey: surveyOn,
            ...(surveyOn ? { surveyDwellS: surveyDwell } : {}),
          });
          onExit();
        }}
        estimate={estimateCard}
        evidence={
          <SurveyPicker
            frame={evidenceFrame}
            points={survey === null ? [] : points.map((p) => ({ id: p.id, x: p.x, y: p.y, manual: p.manual }))}
            picking={picking && survey !== null}
            onAdd={picking ? (x, y) => addManualPoint(x, y) : undefined}
            onRemove={picking ? removeBlob : undefined}
            caption={
              survey === null
                ? liveFrame === null
                  ? 'no frame'
                  : `live · frame #${liveFrame.meta.frameId}`
                : `survey · frame #${survey.meta.frameId} · ${n} point${n === 1 ? '' : 's'}`
            }
            hint={
              survey === null
                ? 'Start scanning in the Instrument rail, frame the area, then acquire it as the survey.'
                : picking
                  ? 'Click the image to add a point, click a marker to drop it.'
                  : 'The points below are positions in this survey image.'
            }
            empty="No frame has arrived yet. Start scanning in the Instrument rail, then acquire the survey."
          />
        }
      />
    </div>
  );
}
