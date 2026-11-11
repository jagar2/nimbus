# Changelog

## 2.1.0 — Unreleased

### Added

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

### Changed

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
