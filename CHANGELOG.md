# Changelog

## 2.1.0 — Unreleased

### Added

- **CI** (`.github/workflows/ci.yml`): lint; the suite on a bare install
  (Python 3.11 and 3.14) and with every extra the tests use (3.14, where NXem
  validation may not skip); the staged servers under the microscope PCs' own
  Python, NumPy and pyzmq on Windows; and a weekly non-blocking run against
  the newest numpy, zarr, h5py and pynxtools.
- **`tests/test_declared_dependencies.py`**: every third-party import in `src/`
  is declared in the group the table says, vendor modules stay in the
  servers, and every declared dependency is used.
- **JEOL function-mode switching by name.** `select_function_mode("MAG")`
  drives `EOS3.SelectFunctionMode` within the current imaging mode — MAG /
  MAG2 / LowMAG / SAMAG / DIFF in TEM, Align / SM-LMAG / SM-MAG / AMAG /
  uuDIFF / Rocking in STEM. The name is resolved against `GetTemStemMode()` at
  the moment of the call, because the index means different things on either
  side, and the result is confirmed by read-back: a mismatch raises. Entering
  diffraction with the HAADF inserted is refused. TEM ↔ STEM switching is
  deliberately not exposed. The names the F200 itself reports in STEM,
  `Alignment` and `MAG`, are accepted alongside the reference names. The
  mode read-back is verified on the F200; the switch itself is not yet.
- **Real-space TEM camera imaging** (`experiments.tem_camera.run_tem_camera_image`),
  archived as an NXem record. It switches to MAG and refuses any mode that is
  not TEM real-space. `run_saed` now switches to DIFF the same way.
- **Condenser optics, read and set (JEOL).** `get_optics_state` returns every
  lens with its value and free-lens-control (FLC) state, the alignment
  deflectors, spot size and function mode, as raw DAC integers.
  `set_deflector` (Beam Align 1/2, CL stigmator, PLA), `set_lens_flc` (CL1–3,
  CM) and `release_lens_flc` (the FLC dialogue's Reset) prove every write by
  read-back, because the PyJEM setters return nothing. Each knob was
  identified on the F200 by perturbation against the panel.
- **`workflows.optics_session.OpticsSession`**, the only way a workflow changes
  optics: a step cap per write (deliberately tight first-run values), a range
  warning for Beam Align 1/2, a record of every write with its reason, and a
  restore on exit — including after an error — that visits every function
  mode the run entered, because CL stigmator, PLA and FLC values are stored
  per mode while Beam Align 1/2 are shared.
- **`processing.probe_metrics`** (numpy only): probe centre, size and
  ellipticity; probe movement through focus; transmitted-disc centre and
  diameter; noise-corrected sharpness; convergence semi-angle from disc
  diameter over disc spacing. Every result carries a confidence and its
  reasons; pure noise stays below 0.03 for spot and disc and below 0.3 for
  sharpness.
- **Every lens and alignment deflector setting is archived with each event**,
  in NXem `ebeam_column`: 15 lens groups with the raw DAC count in
  `power_setting` (units `counts`) and `mode` (`free lens control` /
  `preset`), deflector groups with their names, their `[x, y]` counts in an
  `NXcollection`, and `operation_mode`. `current` is deliberately left empty:
  the count is not a calibrated current.

- **The nanobeam alignment, end to end on a simulated column** (not yet run on
  a microscope): `workflows.observers` (screen camera, HAADF sharpness, the
  operator; one `Observation` type with a confidence), `alignment_controllers`
  (centring, tilt via an OLf rock, CL3 focus, stigmation, aperture check),
  `nanobeam_procedure` (SOP 6.2–6.6 as data, run by `AlignmentEngine`, with an
  operator-only mode when no camera is configured) and `decision_records` (one
  JSON-lines record per decision). `OpticsSession.keep()` leaves a completed
  alignment on the column; an abort still restores.
- **The screen camera** as the alignment's eyes: `acquire_beam_image`, opened by
  name from `--beam-camera` / `--beam-camera-package` on the JEOL server (expected
  `'Screen Camera'` in `PyJEM.detector`). The `beam_camera` capability is False
  until one is declared; the screen position is recorded before and after each
  frame, because selecting this camera in TEM Center lowers the screen.
- **Point-by-point 4D-STEM** (`experiments.pointwise_4dstem`): one survey, then
  `park_beam` (no raster per point) and a bottom-camera pattern per point into an
  `image_4d` datacube written pattern by pattern (`nxem.datacube`), with a size
  check before the scan, a saturation stop that keeps the data, drift
  re-surveys (`processing.drift`) and `resume_from`, which re-registers to the
  original survey first. The HAADF is moved by the scan — in for every survey,
  out for the patterns, restored at the end — because the camera cannot see past
  it; every move is read back and logged. `workflows.nanobeam_capture.align_and_scan`
  joins the alignment and the scan.
- **The large tier** (`runs.large_tier`, extra `largetier`): archives at or above
  the catalog threshold go to S3/MinIO as a multipart upload, hashed while
  read, length-checked and aborted on failure; the record carries the URI,
  size and SHA-256. Never yet run against a real MinIO.
- **A stale instrument server is detected.** `stage-server` stamps the bundle
  (`BUILD.json`: version, revision, time); both servers report it and the
  instructions they handle in `identify` (the TFS server gains an `identify`
  route). The client warns at connect when the server is older or a different
  revision, and refuses an instruction the server does not handle before it is
  sent (`StaleServerError`). `nimbus check-link` reports both revisions.
- Simulators for the mock: `microscopes.probe_sim` (the probe as the optics move
  it) and `microscopes.specimen_sim` (a phantom specimen).

### Changed

- **Python 3.11 or later is required** (was 3.10). zarr 3, a core dependency,
  already required 3.11, so 3.10 could never install the package; 3.10 also
  reached end of life in October 2026. The staged microscope-PC servers are
  unaffected: they never install nimbus (Python 3.8 on the Themis, 3.12 on the
  F200), and CI now runs them under those versions.
- **Pillow is a core dependency.** It draws the archive's preview image, which
  every run writes by default, yet it was declared nowhere: an install without
  it silently wrote no preview. A missing Pillow is now reported.
- **`mrcfile` joins the `analysis` extra**, for `save_aligned_stack(...,
  "x.mrc")`; it was imported but undeclared.
- **The HyperSpy savers are removed** (`save_hyperspy`, `load_hyperspy`, the
  `hyperspy` extra). The NXem `acquisition.nxs` is the archive of every run;
  `save_quantem` stays.
- **The LUT 4D-STEM scan no longer needs scipy.** The survey smoothing that
  picks the targeting points was the one scipy call on that acquisition path,
  so a bare install could not take a 4D scan. It is now numpy, the same filter
  as `scipy.ndimage.gaussian_filter` (checked against it in the tests).
- Tilt-stack alignment, eucentric height and ED ring fitting now name the
  `analysis` extra when it is missing, instead of a bare `ModuleNotFoundError`.

- **Archives of 250 MB and more are no longer uploaded into the catalog.**
  `CatalogConfig.upload_max_bytes` now defaults to 250 MB (was unset, so
  everything was uploaded). Such an archive goes to the large tier when one is
  configured, and is otherwise referenced by local path, size and SHA-256 with
  a warning. The record and the preview are deposited either way.
- **OLf may be rocked** through FLC, within `OLF_ROCK_WINDOW` (0x300) of its value
  at the start of an `OpticsSession`, for the tilt check; it is never used to
  focus, and the direct `SetOLf`/`SetOLc` stay excluded.
- **The nanobeam procedure follows the operator's SOP corrections.** Probe size
  1 and the condenser aperture out come first, before the centring and tilt.
  The CM ramp always ends at the chosen target CM, including one that is not
  a multiple of the step. At the target, a refinement pass adds "condense a
  little more" (CL3) and a re-centre; that step is always the operator's,
  because no stopping rule for it is known. The aperture check rocks OLf
  instead of CL3, and the probe simulator shows an off-centre aperture
  through OLf defocus.
- **Judged steps are assigned per step.** `AlignmentEngine(camera_for=...)`
  gives the camera the step kinds (or step names) it judges, and the operator
  does the rest by hand. `supervise="step"` asks before each camera step, and
  the operator may take that step by hand instead. `supervise="move"` also
  proposes every correction before it is written: knob, delta and expected
  result. Each answer is a decision record, and the run's first record says
  who judges each step. `nbd-session` s12 offers the camera centring, tilt
  and the aperture check by default, under `move` supervision; focus and
  stigmation stay by hand, because they rest on the probe's size, which the
  12-bit Screen Camera clips.
- **Focus by V-curve, stigmation off focus.** The probe's focus step no longer
  minimises the size of the focused probe, which the 12-bit Screen Camera
  clips. It scans CL3 and fits σ_major² + σ_minor² = a(x − f)² + c to the
  frames whose size can be trusted, on both sides of focus. It moves to f and
  checks that the probe is the same size either side. When the frames lie on
  one arm only, it follows the fit (or that arm's line) to a new scan, within
  `max_travel` of the start. Stigmation measures the probe's shape at CL3
  focus ± d, where an astigmatic probe is stretched one way and then the
  perpendicular way, and uses half the difference. d is where the last focus
  fit says the probe's area has doubled, its most sensitive point. The probe
  simulator now models astigmatism physically: round at best focus, the long
  axis turning 90° through it. `SpotMeasurement.size_valid` (and the camera
  observer's `size_valid` value) says when a size can be trusted.
- **Per-call timing of LUT 4D-STEM points.** The JEOL server times each PyJEM
  call of an `acquire_ed_at` point on its own. That covers the LUT load, the
  MDP setters, livestart, the wait, `get_selectdata`, both LUT-position reads,
  each camera call, the camera-length, high-tension and illumination reads,
  opening the camera handle and the blanker read. The reply carries them in
  order (`beam.calls_s`), with the server's whole time (`beam.handler_s`). The
  client adds its round trip and decode. `lut-4dstem` stores per point the
  server time, the transport (round trip minus server), the write and the wall
  period, plus a per-call summary (median / p90 / max). It prints the table at
  the end of a scan. A server staged before this sends no per-call timing, and
  the summary says so. The existing phase timings are unchanged. Server
  change: re-stage.
- **Two opt-in speed-ups for held LUT 4D points, off by default and not yet
  run on the column.**
  - `--cache-reads` opens the camera handle and reads camera length, HT and
    illumination once per MDP hold instead of at every point. They are read
    again every 25 points, so a panel change shows within 25 patterns.
  - `--camera-live` keeps the camera live across the hold, sets binning, area
    and exposure once, and throws away `--discard-frames` (default 1, at most
    5) frames per point before keeping one. It is stopped when the hold is
    released, on every path. The registration stays one request per point.
  - A **carry-over check** runs before a live scan. Two templates each at the
    bright and dark targeting points are taken with the camera started per
    point. Then frames alternating between the two points are taken live. Each
    frame is scored between its own point's template (+0.5) and the other's
    (-0.5), and the scan uses the live camera only if every frame scores at
    least 0.25. Otherwise it falls back to the per-point camera and says why.
  - The archive records `camera_mode`, `mdp_reads`, `carry_over_check` and the
    run's `synchronisation` ("per-point request (software) ... no hardware
    trigger"). Each point's reply says whether its reads were cached and how
    many frames were discarded.
  - A server older than the options ignores them; the client warns and
    archives the run as it actually ran. The mock can inject a live-camera lag
    (`live_camera_lag`). Server change: re-stage.
- **Session guards.**
  - `nbd-session` s00/n00 stops when the client reports no git revision. That
    was the tell of the stale site-packages snapshot on pcstem44 (2026-11-26),
    and the build check had stayed silent because the comparison needed both
    revisions. The build check now names a client with no revision too.
  - n04 does not finish until the spot size reads back as it started. It asks
    again up to three times, then stops and says the condenser is not as it
    was.
  - `nimbus stage-server` prints the package it copies the server from and its
    revision. It refuses a package with no git revision (a non-editable
    install that `git pull` never reaches) unless given `--allow-no-revision`.
- `test_cli`: `ed_calibration_fit.py` is named as a helper of
  `nimbus ed-calibration fit`, and checked to have no `main()`, instead of
  failing as a tool missing from the command table.
- **The first LUT 4D point's time no longer includes the cube setup.** It was
  taken after the size check, disc measurement, metadata read and datacube
  creation, which put ~0.4 s into `seconds_per_point[0]`. It is now taken at
  the call, like every other point. Earlier archives keep the inflated value.
- `SAFETY.md` documents the condenser setters; `EXCLUDED_CALLS` now also
  covers `Def3.SetScan1/2`, `Def3.SetStemIS`, `Lens3.SetOLc/SetOLf` and the
  bulk calls `SetFLCSwAllLens`, `SetStdFocus` and `SetNtrl`.

### Fixed

- **Spot size is 0-indexed on JEOL, and archives did not say so.**
  `GetSpotSize()` reports panel spot 10 as 9. Earlier JEOL archives carry the
  raw index in `probe` with nothing stating the base; the base (0) is now
  archived beside it, and applies to those archives too.
- `MockMicroscope._record` takes the call name positionally, so a mocked call
  can record its own `name=` argument.
- The mock `acquire_tem_image` accepts `image_size=None` / `binning=None`, as
  the JEOL client does.

## 2.0.0 — 2026-10-27

The package was renamed from `fourdstem_eds` to `nimbus`, and the thing it
produces changed. Version 1.0.0 saved vendor-shaped files and left the
metadata to a converter; 2.0.0 writes a NeXus/NXem record inside the
acquisition loop, because an electron microscope is in a given state once and
a converter run afterwards can only rearrange what the vendor file happened to
retain.

**Breaking.** The import root is `nimbus`, not `fourdstem_eds`. Every
experiment archives by default to `NIMBUS_DATA_ROOT`; the former `save_dir`
output is deprecated and emits a `DeprecationWarning`. Site facts — host,
data root, institute code, operator identity, calibration files — come from
the environment rather than from source.

### Added

- **A `LICENSE` file** — GNU General Public License v3.0 only. The licence
  itself is unchanged: v1.0.0 was published under GPL-3.0. But no licence text
  had ever been committed to this repository, so until now the declared
  licence and the distributed source disagreed.
- **The NXem record.** A backend-neutral tree intermediate representation
  serialised twice: a Zarr working store during the run, and a validated
  NeXus/HDF5 `acquisition.nxs` at the end. HDF5 cannot be the live container
  because its single-writer mode forbids creating groups once the writer has
  entered, and NXem models acquisitions as one group per event.
- **Unavailable fields with their reasons.** Every quantity the instrument or
  sample source could not supply is listed in `nimbus/unavailable_fields`, and
  `nimbus/unavailable_reasons` gives the reason for each, in the same order.
- **JEOL JEM-F200 support**, over PyJEM and the FEMTUS REST interface,
  alongside the existing Thermo Fisher path over TIA/COM. No experiment names
  a manufacturer.
- **Capability negotiation at connection**, with three states — present,
  absent, or undetermined with a reason. There is deliberately no
  configuration file describing the hardware.
- **Electron diffraction**: point ED on the F200, and SAED. Defaults to off
  and requires a scientist present.
- **EDS**: point spectra and native mapping, with the point and mapped
  acquisition paths split.
- **Catalogue deposition** to Kadi4Mat behind a backend protocol, with a
  contract suite every backend must pass. Nothing upstream of `catalog/`
  imports a catalogue client, so a lab with no ELN still gets complete
  archives.
- **Run lifecycle**: guaranteed teardown that cannot raise, crash-safe
  archiving, resume driven by reading the store rather than a checkpoint, and
  explicitly recorded completion — an interrupted run still produces an
  archive, marked incomplete.
- **Operator identity from a session** (`nimbus login`) rather than the OS
  login, which is wrong for everyone but one person on a shared instrument
  account. Where nobody has identified themselves, the `NXuser` group is
  absent rather than guessed.
- **The `nimbus` CLI**: `acquire`, `check-archive`, `check-catalog`,
  `check-link`, `stage-server`, `login`, `logout`, `preview`, `deposit`,
  `package`, `materials`, `camera-lengths`, `ed-calibration`,
  `import-capture`, `verify-targeting`, `probe-currents`, `companion`.
- **`nimbus stage-server`**, which builds the instrument-PC bundle from the
  installed package rather than a checked-in copy. Each server imports exactly
  one internal module, asserted by a test. Supports WinPython and a Python 3.8
  floor, because the two microscope PCs run different interpreters.
- **Streaming packaging** with spectrum-image chunking, so a large EDS map no
  longer has to be materialised whole.
- **The companion**: an optional browser live view and control plane for
  remote operation, with command validation, staleness checks, an operator
  interlock and an audit ring.
- **Targeting and the particle loop**: classical particle finding drives an
  unattended survey-then-visit acquisition, recording the detection method and
  its parameters so a beam position is reproducible from the archive.
- **Provenance**: archive provenance, institute code and measured-at fields,
  sample provenance for commercial specimens, and material atom types, which
  NXem requires.
- **A material vocabulary in a file the lab owns**, rather than a tracked
  module that left a dirty working tree on every editable install.

### Changed

- Every vendor return is checked. Instrument interfaces report failure as
  ordinary data — a status dict, the string `'False'`, a plausible number — so
  a dropped return turns a refused setting into a hang several calls later.
- Every PyJEM call is bounded in time (`NIMBUS_PYJEM_HTTP_TIMEOUT_S`). PyJEM
  reaches TEM Center over HTTP with no socket timeout, so an unanswered
  request blocks forever with nothing to catch.
- "The caller did not specify" is no longer collapsed with "use our default".
  An unspecified detector dispersion or spot size now means *leave the
  instrument as the operator set it*. A shared-layer default once overrode an
  operator's 2 eV/ch with 5 eV/ch, putting every peak at 2.5× its energy.
- Scans are restricted to square shapes on JEOL: the vendor reshapes
  width-first, which for an unequal buffer is a transpose relative to the
  `(rows, cols)` convention used everywhere else.
- Payload keys into a sink are a contract, and an unknown key is refused
  rather than silently dropped.
- `opencv-python-headless` replaces the GUI build, which needs GTK/glib shared
  objects a locked-down instrument PC does not have.
- `zarr>=3` and `h5py>=3` moved into the core dependencies, because archiving
  is now the default path for every experiment.

### Fixed

- Scale bars in micrometres; ED binning; the camera-length selector's limit
  detection; the ED spot size; the TFS dispersion; the particle-loop beam
  fraction; EDS completion debounce; a zero-chunk packaging case; and beam
  settling after parking.

### Removed

- The quarantined `legacy/` tree — BEACON, the raw vendor test scripts, the
  batch EDS analysis scripts, and the ported twins of both. Recoverable at the
  `legacy-archive-20261026` tag.

### Known issues

- A run refused because another client holds the run lock still writes
  `acquisition.nxs` into the run directory.
- `pynxtools` 0.15.0 reports `AXISNAME_indices` as missing for correctly named
  attributes (upstream, fixed but unreleased). NIMBUS does not write a
  placeholder attribute to satisfy it.
- `sample/preparation_date` is reported as a validation finding for commercial
  specimens. This is a declared absence and is intended: a cleaner validator
  report would mean a fabricated date.

## 1.0.0 — 2026-05-31

Initial tagged release, under the earlier `fourdstem_eds` name.
