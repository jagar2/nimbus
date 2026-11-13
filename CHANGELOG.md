# Changelog

## 2.2.0 — Unreleased

Follows 2.1.0 (the nanobeam alignment and 4D-STEM work), which is expected to
reach `main` first.

### Added

- **An operator-approved agent interface, simulator only** (`nimbus.agent`,
  `nimbus agent-simulator`): an MCP server through which a configured agent
  may read state and *request* an acquisition. Nothing runs until the operator
  approves that exact request at a local console; approvals expire, are
  consumed once, and are bound to the request and an ownership epoch. Every
  event goes to an fsync'd audit log. Session limits on frames and simulated
  scan time are scan-time limits, not dose limits.
- **Approved frames are real archived runs.** Each runs `run_single_frame` on
  the simulated microscope and produces a NeXus/NXem `acquisition.nxs` with
  preview and manifest under the session directory; the agent receives the
  archive URIs, never image data.
- **Every agent-requested archive records the decision that produced it**
  (`nimbus.agent.decision`): `entry/nimbus/decisions/decision_<action id>`
  holds the request and its validated arguments, the options offered, the
  state the agent last read, the registry version and the operator's
  approval — written before acquisition, so a failed run keeps it. Model
  details come from an optional `model` block in the credential file and are
  marked declared, not verified; what the coordinator cannot see (including
  the operator's chat message) is recorded as unavailable with a reason.
  `run_single_frame(decisions=...)` and `ZarrSink.record_decision` carry it.
- **An experiment registry for agents** (`nimbus.agent.registry`): single
  frame, preview pair, point EDS and native EDS map, each with strict bounded
  parameters, effects, required capabilities and permission. The
  `request_point_eds` and `request_eds_map` MCP tools are generated from it.
  Requests are checked against a per-instrument limits profile whose ceilings
  name their measurement (`jeol-f200`: map dwell at most 0.09 s); withheld
  experiments are listed with the reason. `nimbus agent-simulator` gains
  `--profile` and `--max-scan-seconds`. The session's simulated beam-time
  budget rises from 5 s to 120 s, enough for a 16×16 F200 map.
- **Grounding generated from the registry** (`nimbus.agent.grounding`): the
  MCP server's `instructions` now state the experiments and the tool for each,
  the profile's ceilings with their measurement, what is withheld and why,
  the session budget and the refusal codes. A new read-only
  `describe_experiment` tool gives one entry in full. `nimbus agent-chat`
  forwards both to the model; the documentation is not sent.
- The workflow listing names the tool that requests each experiment. It used
  to give `request_single_frame` and `request_preview_pair`, which do not
  exist.
- `archived_run(decisions=...)` and `ZarrSink(decisions=...)`: any experiment
  can carry decision records, written when the store opens. `run_point_eds`
  and `run_eds_map` take `decisions` too.
- **`nimbus agent-chat`** (`nimbus.agent_app`): connects a replaceable model
  provider to the simulator MCP server.
- **A sandboxed deployment** (`deployment/openshell/`): the agent runs inside an
  OpenShell sandbox and reaches the coordinator only through a restricted TLS
  bridge; the coordinator, console, credentials and archives stay outside.
- Extras `mcp` and `agent-app`.

### Fixed

- **A simulated run is never deposited into a configured catalogue.** With
  `NIMBUS_CATALOG_HOST` set, any run — a demo, a test, an agent session —
  deposited at teardown, mock data included. A run whose instrument model is
  `mock` is now skipped by the automatic deposit, with the reason recorded; an
  explicitly passed catalogue backend still deposits.

## 2.0.1 — Unreleased

### Fixed

- **A refused run is not a run.** A run refused because another client holds
  the run lock (`InstrumentBusyError`), before any step was written, is no
  longer packaged, previewed, deposited or described. Its working store stays,
  marked incomplete; the refusal is reported to whoever asked. A lock lost
  after steps were written is still archived as an interrupted run.
- **The test suite no longer deposits into a real catalogue.** Tests clear
  `NIMBUS_CATALOG_*`, so a shell configured for a live instance cannot receive
  a record per test.
- A failed deposit's warning no longer says the run "completed": it also fires
  for interrupted runs.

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
