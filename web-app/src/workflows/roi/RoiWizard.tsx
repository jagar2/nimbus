import { useEffect, useMemo, useState } from 'react';
import { acquisitionParams, scanSeconds } from '../../acquisition';
import { dispatchCommand, nextClientRef } from '../../api';
import { acquireGateReason } from '../../drive';
import {
  MAP_DWELL_MAX_S,
  MAP_DWELL_MIN_S,
  MAX_SIGMA_MAX,
  MAX_SIGMA_MIN,
  MAX_STUDY_POINTS,
  MIN_SIGMA_MAX,
  MIN_SIGMA_MIN,
  NOTE_MAX,
  ROI_MAG_AUTO_ABSENT,
  ROI_MAG_MODE_DEFAULT,
  SCAN_MAX,
  SCAN_MIN,
  THRESHOLD_MAX,
  THRESHOLD_MIN,
  addManualPoint,
  blobsGateReason,
  cleanRoiMag,
  clearBlobs,
  edsState,
  formatSeconds,
  removeBlob,
  requestDetectBlobs,
  roiGateReason,
  selectedBlobs,
  setMapDwellS,
  setMaxSigma,
  setMinSigma,
  setNote,
  setScanH,
  setScanW,
  setThreshold,
  startRoiStudy,
  useEds,
  type RoiMagMode,
} from '../../eds';
import { NumberField } from '../../panels/EdsControls';
import { useAppState, type Frame, type Stage } from '../../store';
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
import { PeriodicTable } from './PeriodicTable';
import { SurveyPicker } from './SurveyPicker';
import {
  DWELL_LADDER_S,
  SCAN_LADDER,
  estimateRoi,
  formatPointMag,
  ladderMove,
  type RoiMagChoice,
  type RoiSettings,
} from './estimate';
import './roi.css';

const STAGE_MOVED_M = 5e-8;

/**
 * The title the kernel puts on the frame `acquire_frame` produced.
 *
 * Frames arrive on one stream from one publisher, so "a frame whose id is not
 * the one I saw before I asked" is not an answer to "did *my* acquire land?" —
 * while the live loop is running, one of its own frames wins that race every
 * time, and the survey becomes an image nobody chose. The kernel titles the
 * live loop's frames `attend · frame N` and the commanded one exactly this, so
 * the title is what tells them apart. See `_acquire_on_request` in attend.py.
 */
const ACQUIRED_TITLE = 'attend · acquired on request';

/**
 * Backstop for a request that never comes back at all.
 *
 * The audit row clears the wait on a refusal, but an outcome that never
 * arrives — kernel gone mid-scan, socket dropped past the reconnect burst —
 * would otherwise leave the button reading "Acquiring…" forever. The frame's
 * own scan time plus a wide margin: too short and a legitimate long acquire is
 * declared lost, which is worse than waiting.
 */
const ACQUIRE_GRACE_S = 60;

const SURVEY_SUPERSEDED =
  'the survey is no longer what the companion is aiming at — re-acquire it';

/** Points are identified by where they sit, because that is all the wire carries. */
function pointKey(p: { x: number; y: number }): string {
  return `${p.x},${p.y}`;
}

const FRAMES_ABSENT =
  'the companion takes one map per region and carries no frames-per-map parameter, so this cannot be set from here — repeat maps are separate runs';
const DRIFT_ABSENT =
  'drift correction is not a switch on this wire: the acquire pass cross-correlates onto the confirmed view whenever the session holds a beam-shift calibration, and nothing turns it off';
const DRIFT_UNCALIBRATED =
  'this session reports no beam-shift calibration, so the acquire pass restores each pose without a correlation onto the confirmed view — calibrate in the notebook and pass it to attend()';
const REFERENCE_DWELL_ABSENT =
  'the reference image is taken at the companion’s own scan settings — roi_study carries no reference dwell, only the map dwell below';
const OVERLAP_ABSENT =
  'the detector’s overlap is fixed in the kernel and detect_blobs carries no overlap parameter, so only σ and threshold reach it';
const ELEMENTS_CLIENT_ONLY =
  'roi_study takes no element list, so nothing here reaches the scope: the maps are collected whole and this selection is kept in the browser for when REVIEW can quantify them';
const DETECT_REUSES =
  'Detect runs on the survey itself — no frame is acquired, no dose is spent, and the survey does not change, so σ and threshold can be tried as often as you like';

function stageShiftM(a: Stage | null, b: Stage | null): number | null {
  if (a === null || b === null) return null;
  return Math.hypot(b.x - a.x, b.y - a.y);
}

function formatShiftUm(metres: number): string {
  return `${(metres * 1e6).toFixed(2)} µm`;
}

function AbsentRow({ label, value, why }: { label: string; value: string; why: string }) {
  return (
    <SettingsRow label={label}>
      <span className="roi-absent" title={why}>
        {value}
      </span>
    </SettingsRow>
  );
}

export interface RoiWizardProps {
  onExit: () => void;
  preset?: RoiSettings;
}

export default function RoiWizard({ onExit, preset }: RoiWizardProps) {
  const eds = useEds();
  const app = useAppState();

  const [survey, setSurvey] = useState<Frame | null>(null);
  const [surveyStage, setSurveyStage] = useState<Stage | null>(null);
  const [capture, setCapture] = useState<{ ref: string; at: number; from: number | null } | null>(
    null,
  );
  const [captureError, setCaptureError] = useState<string | null>(null);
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

  const capturing = capture !== null;

  // Adopt the frame our own acquire produced, and nothing else: it has to have
  // arrived after we asked, carry the kernel's commanded-frame title, and not
  // be the frame we were already looking at.
  useEffect(() => {
    if (capture === null) return;
    const frame = app.frame;
    if (frame === null) return;
    if (frame.meta.frameId === capture.from) return;
    if (frame.meta.localArrivedAt < capture.at) return;
    if (frame.meta.title !== ACQUIRED_TITLE) return;
    setCapture(null);
    setCaptureError(null);
    setSurvey(frame);
    setSurveyStage(app.stage);
    // A point is a position in a survey, and a magnification is a point's. A
    // new survey is a new image, so both go with the old one rather than
    // hanging over onto pixels that mean something else now.
    setMagByPoint(new Map());
    clearBlobs();
  }, [capture, app.frame, app.stage]);

  // A refused acquire is an outcome too. Without this the button says
  // "Acquiring…" for the rest of the session over a command the companion
  // never ran, and the reason it gave sits unread in the audit strip.
  useEffect(() => {
    if (capture === null) return;
    const row = app.commands.find((r) => r.clientRef === capture.ref);
    if (row === undefined) return;
    if (row.status !== 'rejected' && row.status !== 'error') return;
    setCapture(null);
    setCaptureError(row.reason ?? 'the companion refused it without saying why');
  }, [capture, app.commands]);

  useEffect(() => {
    if (capture === null) return;
    const timer = setTimeout(
      () => {
        setCapture(null);
        setCaptureError('no answer from the companion — the frame never arrived. Try again.');
      },
      (scanSeconds() + ACQUIRE_GRACE_S) * 1000,
    );
    return () => clearTimeout(timer);
  }, [capture]);

  const points = selectedBlobs(eds);
  const n = points.length;
  const manual = points.filter((p) => p.manual).length;
  const rememberedList = points.map((p) => magByPoint.get(pointKey(p)) ?? null);
  const remembered = remember ? rememberedList.filter((m) => m !== null).length : 0;
  const sendPointMag = remember && remembered > 0 ? rememberedList : null;

  const acquireGate = acquireGateReason(app);
  const scopeGate = roiGateReason(app);
  const calibrated = app.capabilities.beam_calibrated === true;

  const liveFrame = app.frame;
  const surveyMoved =
    survey !== null && liveFrame !== null && liveFrame.meta.frameId !== survey.meta.frameId;
  const shift = stageShiftM(surveyStage, app.stage);
  const stageMoved = shift !== null && shift > STAGE_MOVED_M;

  const estimate = estimateRoi({
    points: n,
    remembered,
    magMode,
    scanW: eds.scanW,
    scanH: eds.scanH,
    dwellS: eds.mapDwellS,
  });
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
  const currentGate = () => {
    if (survey === null) return null;
    if (liveFrame === null || liveFrame.meta.frameId !== survey.meta.frameId) {
      return SURVEY_SUPERSEDED;
    }
    return null;
  };

  const detectGate = blobsGateReason(app) ?? currentGate();

  const captureSurvey = () => {
    if (acquireGate !== null || capture !== null) return;
    const ref = nextClientRef();
    setCaptureError(null);
    setCapture({ ref, at: Date.now() / 1000, from: app.frame?.meta.frameId ?? null });
    void dispatchCommand('acquire_frame', acquisitionParams(), ref);
  };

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
          {survey !== null && surveyMoved && (
            <SettingsNote tone={stageMoved ? 'warn' : 'default'}>
              {stageMoved && shift !== null
                ? `The stage has moved ${formatShiftUm(shift)} since the survey was captured, so the points you pick will not sit where you picked them. Re-acquire.`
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
              <span className="mono roi-value">
                {`${n} point${n === 1 ? '' : 's'}${manual > 0 ? ` · ${manual} by hand` : ''}`}
              </span>
            </SettingsRow>
            {n > 0 && (
              <ol className="roi-list">
                {points.map((p, i) => (
                  <li className="roi-list__row" key={p.id}>
                    <span className="roi-list__name">R{i + 1}</span>
                    <span className="mono roi-list__at">
                      {Math.round(p.x)}, {Math.round(p.y)}
                    </span>
                    <span className="roi-list__mag">
                      {formatPointMag(rememberedList[i])}
                    </span>
                    <button
                      type="button"
                      className="btn btn--quiet btn--xs"
                      title={`Drop R${i + 1} from the list`}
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
            <div className="roi-fields">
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
              {`${estimate.spectraPerMap} spectra a map, ${formatSeconds(estimate.perMapSeconds)} each including the setup the companion prices per map.`}
            </SettingsNote>
            <AbsentRow label="Frames per map" value="1" why={FRAMES_ABSENT} />
            <SettingsNote tone="warn">{FRAMES_ABSENT}</SettingsNote>
            <AbsentRow
              label="Drift correction"
              value={calibrated ? 'automatic' : 'unavailable'}
              why={calibrated ? DRIFT_ABSENT : DRIFT_UNCALIBRATED}
            />
            <SettingsNote tone="warn">
              {calibrated ? DRIFT_ABSENT : DRIFT_UNCALIBRATED}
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
              <span className="mono roi-value">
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
            {`2 · Setup pass, one region at a time: the stage centres on the point at survey magnification, ${
              magMode === 'ask_once'
                ? estimate.stops === 0
                  ? 'and — every point carrying a remembered magnification — it never stops for you'
                  : 'and stops once, at the first point with nothing remembered; every later point reuses that answer'
                : 'and stops for you at every point'
            }. At a stop you magnify in, frame the particle and confirm; the loop records the pose and returns to the survey magnification itself.`}
          </SettingsNote>
          <SettingsNote>
            {`3 · Acquire pass, unattended, only after the last region is confirmed: each recorded pose is restored — magnify out, move, magnify back in, beam shift restored${calibrated ? ', then a cross-correlation onto the confirmed view' : ' (no correlation: this session has no beam-shift calibration)'} — and one ${gridLabel} map is collected at ${eds.mapDwellS} s a pixel.`}
          </SettingsNote>
          <SettingsNote>
            {`4 · ${formatSeconds(estimate.perMapSeconds)} a map × ${n} = ${formatSeconds(estimate.mapsSeconds)} of mapping. The pose restore before each map is not priced — nothing measures how long a magnify-out, move and correlation take, so the estimate below counts the maps only and will run long.`}
          </SettingsNote>
          <SettingsNote>
            {`5 · Each region's map is archived as its own run, and the study keeps the survey, the point list, the confirmed poses and the magnification of each${elements.length > 0 ? `. The ${elements.length} element${elements.length === 1 ? '' : 's'} you picked are not among them — they stay in this browser` : ''}.`}
          </SettingsNote>
          <SettingsNote>
            {`Sent as mag_mode ${magMode === 'target_auto' ? ROI_MAG_MODE_DEFAULT : magMode}${sendPointMag === null ? ' with no point_mag — every region is asked fresh' : `, with point_mag for ${remembered} of ${n} region${n === 1 ? '' : 's'}`}.`}
          </SettingsNote>
          {scopeGate !== null && <SettingsNote tone="warn">{scopeGate}</SettingsNote>}
          {currentGate() !== null && (
            <SettingsNote tone="warn">
              {`${SURVEY_SUPERSEDED}. The points below are positions in an image the study would not be looking at.`}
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
    shift,
    capturing,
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
    acquireGate,
    detectGate,
    scopeGate,
    sendPointMag,
    rememberedList,
  ]);

  const nav = useWizard(steps);
  const picking = nav.step?.id === 'points';

  const estimateCard = (
    <EstimateCard
      rows={[
        { label: `${n} region${n === 1 ? '' : 's'}`, value: `${formatSeconds(estimate.perMapSeconds)} each` },
        { label: 'Map grid', value: `${gridLabel} · ${eds.mapDwellS} s / px` },
        {
          label: 'Stops for you',
          value: `${estimate.stops} of ${n}`,
        },
      ]}
      attended={{
        label: `Your time · ${estimate.stops} magnify-in${estimate.stops === 1 ? '' : 's'}`,
        unpredictable: estimate.stops > 0,
        value: estimate.stops === 0 ? 'none — nothing stops for you' : undefined,
      }}
      unattended={{ label: 'Unattended · maps', value: formatSeconds(estimate.mapsSeconds) }}
      total={{
        label: 'Total',
        value: estimate.stops === 0 ? formatSeconds(estimate.mapsSeconds) : undefined,
        unpredictable: estimate.stops > 0,
      }}
      note={
        estimate.stops > 0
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
