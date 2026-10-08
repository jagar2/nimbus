# nimbus — architecture for machine readers

Orientation for an LLM (or a new developer) working on this package. It is a
map, not a reference: it says what exists, how the pieces fit, and which
decisions look arbitrary but are not. Read it before changing anything; the
docstrings in the code carry the detail and the measurements behind each
choice.

`nimbus` = **N**ext-gen **I**nfrastructure for **M**icroscopy and **B**uilt-in
**U**nified **S**olutions for **A**nalysis. Python ≥ 3.10.

---

## 1. What the package does, and the one idea behind it

It drives electron microscopes and writes each acquisition as a
**NeXus/NXem record at the moment the measurement is made**.

The reason it is built this way, and the thing every design decision follows
from: **an electron microscope is in a given state once.** The magnification,
dwell time, detector configuration, stage position and probe settings that
produced a particular image exist physically for the duration of the exposure
and are then gone. A converter run afterwards can only rearrange what the
vendor file happened to retain. So the conformant record is built *inside* the
acquisition loop, not derived from files later.

Two consequences shape the codebase:

- **Vendor returns are untrusted.** Instrument interfaces report failure as
  ordinary data — a status dict, a string, a plausible number — rather than
  by raising. A return value that is ignored is an error that is ignored.
- **Absence is recorded, never filled.** A quantity the instrument cannot
  report is written as unavailable *with its reason*. A plausible default is
  worse than a gap, because nothing downstream can tell it was invented.

---

## 2. Two machines, and why

```
   control workstation                      microscope PC
   (yours to modify)                        (vendor's, often no route off-site)
   ┌───────────────────────────┐            ┌──────────────────────────┐
   │ experiments/              │            │ servers/jeol/server.py   │
   │ workflows/                │            │ servers/tfs/themis_...   │
   │ microscopes/<vendor>/     │──ZMQ──────▶│ servers/runlock.py       │
   │ nxem/  metadata/  runs/   │  pickle    │                          │
   │ catalog/  tools/          │            │ + vendor SDK (PyJEM,     │
   └───────────────────────────┘            │   comtypes/TIA)          │
                                            └──────────────────────────┘
```

The instrument computer frequently cannot have this package installed — it is
locked down, offline, or not yours. So the server travels there as **a handful
of copied files** (`nimbus stage-server` builds the bundle from the *installed*
package, never from a checked-in copy). Each server imports exactly **one**
internal module, `servers.runlock` — asserted by
`tests/test_stage_server.py`, which also stages the bundle and imports it on
its own. Everything
else — schema knowledge, unit conversion, experiment logic — lives on the
control side, which is the half you are permitted to change.

The transports are ZMQ REQ/REP with pickled payloads. JEOL defaults to port
7002, TFS to 7001.

---

## 3. Package map

| Package | What lives there |
|---|---|
| `microscopes/` | Client side of the instrument. `capabilities.py` (the Protocols), `types.py` (frame/spectrum dataclasses), `jeol/`, `tfs/`, `mock.py`, `geometry.py` (pixel ↔ beam), `transport.py` |
| `servers/` | What runs on the instrument PC. `jeol/server.py`, `tfs/themis_server.py`, `runlock.py`, `lutscan.py`. Copied, never installed |
| `experiments/` | One acquisition pattern each: `single_frame`, `point_eds`, `eds_map`, `saed`, `tem_camera` (real-space TEM camera image), `tomography`, `multi_modal_particle` (the particle loop) |
| `workflows/` | Reusable procedures composed by experiments: autofocus, beam shift, eucentric height, grid scan, stage alignment, live view |
| `nxem/` | The record. `tree.py` (backend-neutral IR), `build.py`, `zarr_store.py`, `hdf5.py`, `sink.py` (Zarr working store), `package.py` (Zarr → `.nxs`), `preview.py` |
| `metadata/` | `snapshot.py` (instrument state per event), `conventions.py` (sample ids, materials), `sample.py`, `operator.py`, `provenance.py`, `fields.py`, `camera_lengths.py`, `ed_calibration.py` |
| `runs/` | Run lifecycle. `teardown.py` (`run_context`), `storage.py` (`archived_run`, `deposit_run`), `sink.py` (the `Sink` protocol), `resume.py`, `errors.py`, `logging.py` |
| `catalog/` | ELN/repository deposition. `record.py`, `backends/base.py` (protocol), `backends/kadi.py`, `backends/memory.py`, `config.py` |
| `tools/` | The `nimbus` CLI. One subcommand per module; see §8 |
| `companion/` | Optional browser live view over ZMQ for remote operation |
| `processing/` | Image analysis used to *decide where to point the beam* — particle finding, tilt stacks. Never used to acquire |

---

## 4. The data path

```
experiment                                       # experiments/<name>/
  ├─ capability checks + instrument state        # metadata/snapshot.py
  ├─ acquire                                     # microscopes/<vendor>/ → ZMQ → servers/
  └─ sink.append(step, {"metadata": …, "haadf": frame})
                    │
                    ▼
        ZarrSink  (nxem/sink.py)                 # chunked working store, resumable
                    │  run teardown
                    ▼
        package()  (nxem/package.py)             # arrays copied in, not referenced
                    │
                    ▼
        acquisition.nxs  (NeXus/HDF5, NXem)      # the archival record
                    │  optional, last
                    ▼
        CatalogBackend.upsert() + attach()       # catalog/ → Kadi4Mat or memory
```

**One tree, two serialisations.** `nxem/tree.py` is a backend-neutral
intermediate representation (`Group`, `Field`). The same builder feeds the Zarr
writer and the HDF5 writer, so the two containers cannot describe the
instrument differently. They differ only in that scalars are attributes in Zarr
and datasets in HDF5.

**Why Zarr in flight and HDF5 at rest.** HDF5's single-writer/multiple-reader
mode forbids creating groups once the writer has entered it, and NXem models
acquisitions as one group per event — so HDF5 is ruled out as the live
container by the shape of the application definition, not by preference. Zarr
also fails better: chunks are independent objects, so an interrupted write
loses at most the chunk in flight, where a partially written HDF5 file can be
unreadable entirely. Resume reads the store itself rather than a separate
checkpoint, so the record of what completed cannot disagree with the data.

**Why the upload is a separate step.** Payloads at or above a size threshold
are left outside the catalog, which carries a URI, size and SHA-256 instead —
see `attach(external=True)` and `CatalogConfig.external_base_uri`. The object
store is self-hosted, so *we* are the guarantor that objects do not move, and
that checksum is the only integrity check in the system. What goes up is the
packaged `.nxs`, one object per run, and that is what keeps a single checksum
sufficient: a chunked store uploaded as many objects would need an integrity
story this system does not have.

The alternative was write-through — stream to object storage as the acquisition
runs, and skip the local copy. It was rejected because it puts the network
inside the acquisition path, where a stalled upload becomes a stalled
acquisition on an instrument whose run cannot simply be paused and resumed. So
the order is fixed: acquire to the local Zarr store, `package()` at teardown,
upload once, deposit last. Each step can fail without costing the one before
it, which is the same reason the catalogue record is rebuilt from the archive
on disk rather than from anything held in memory (invariant 9).

**Not built yet.** No uploader exists: `external_base_uri` and
`upload_max_bytes` are both `None`, no S3 client is in the dependency set, and
the threshold is deliberately unset — guessing it would mean either uploading
something that should be external or externalising something that could simply
have been uploaded. The seam is implemented and under contract test; what sits
behind it is not.

---

## 5. The four abstractions worth knowing

### Capabilities — `microscopes/capabilities.py`

Experiments are written against small `Protocol`s naming one thing an
instrument might do: `STEMImager`, `EDSSpectrometer`, `EDSMapper`,
`Diffractor`, `TEMCameraImager`, `Tiltable`/`DualTiltable`, `FocusControl`, `BeamShiftable`,
`BeamBlanker`, `DetectorMechanics`, `FunctionModeControl`, `LiveScannable`,
`InstrumentState`, `ScreenReadable`/`ScreenControl`, `MagnificationReadable`.

No experiment names a manufacturer, so the same acquisition code runs on
instruments whose control surfaces share no call, no transport and no Python
version.

A Protocol only proves the *class* has the method; it passes even when the
server on the other end predates the route or the hardware is not fitted. So
capability is also negotiated **at runtime**, at connection, with three states:
present, absent, or *undetermined with a reason*. The third state is the point
— a timed-out probe means the check failed, not that no spectrometer exists.
Use `has_capability` / `require_capability`; on JEOL the results land in
`declared_capabilities` and `undetermined_capabilities`.

There is deliberately **no configuration file** describing the hardware. A
static description goes stale the first time a detector is swapped or
retracted, and it is wrong for the second instrument of the same model.

**JEOL TEM-camera workflows share hardware, not data semantics.**
`experiments.tem_camera.run_tem_camera_image` selects TEM `MAG` and returns a
`TEMCameraFrame`; `experiments.saed.run_saed` selects TEM `DIFF` and returns a
`DiffractionFrame`. Both verify mode read-back before acquisition, leave the
column in the selected mode, and refuse to cross TEM/STEM. Neither moves
detectors or apertures: the operator must retract the HAADF and prepare the
camera/selected-area aperture. `settle_s` is a caller-supplied wait for a mode
change, not a measured readiness flag. These transitions remain
hardware-unverified; follow `SAFETY.md`.

The server's shared camera capture reads the actual exposure, binning and
camera name. Real-space images travel under the `tem_image` sink payload key
and archive as `image`, not `diffraction` or HAADF. Sensor pixel pitch is
detector metadata, **not specimen-space calibration**: these images have
uncalibrated pixel-index axes and previews without a scale bar. Diffraction
retains its separate reciprocal-calibration path. Deploy the updated JEOL
server bundle before using the new `acquire_tem_image` route.

### `Sink` — `runs/sink.py`

Three methods: `open(run_id, snapshot)`, `append(step_index, payload)`,
`close()`. The payload is a plain dict, so a sink never needs to know which
modality it is receiving. Implementations: `MemorySink` (default, test
double), `ZarrSink` (the real working store), `QuantemSink`.

**Payload keys are a contract.** An unknown key is refused rather than silently
dropped — this exists because experiments once wrote `haadf_image` while the
sink read `_haadf`, and every real run archived metadata and no data at all.

### The tree IR — `nxem/tree.py`

`Field` and `Group`, plus `nxdata()` and `collection()` helpers. Build the tree
once; serialise it twice. Any new field goes in here, not into a writer.

### `CatalogBackend` — `catalog/backends/base.py`

`upsert`, `get`, `link`, `relations`, `attach`. **`upsert`, not `create`**: a
repackaged run must update its record, never leave two claiming to describe one
acquisition. Record identifiers derive from the sample and run, never from a
number the catalogue allocates, so moving hosts is a change of configuration
rather than a re-identification of everything.

`relations` exists so `link` has a read path; without it a backend could
implement `link` as `pass` and the provenance chain would silently not exist.

---

## 6. Invariants — do not "simplify" these

Each of these looks like an accident and is a decision. Most cost an on-scope
session to learn.

1. **Never collapse "the caller did not specify" with "use our default."**
   Passing `None` for `dispersion_index` or `spot_size` means *leave the
   instrument as the operator set it*. A shared-layer default once overrode an
   operator's 2 eV/ch with 5 eV/ch, putting every peak at 2.5× its energy; the
   same pattern applied a STEM spot size to a diffraction acquisition and put
   more current on a camera than the vendor's own default allows.

2. **Check every vendor return.** Setters report failure in band —
   `{'status': 'FAILED'}`, the string `'False'` (note `bool('False')` is
   `True`), an error sentence identical for every fault. Dropping a return
   turns a refused setting into a hang several calls later.

   **And where there is no return, read the state back.** Some setters report
   nothing at all: `EOS3.SelectFunctionMode` and `SelectProbMode` return `None`,
   and PyJEM flattens every EOS fault into one identical string, so neither the
   reply nor the exception text can say whether the optics moved. The getter
   afterwards is the only evidence. Where acting on a wrong state would produce
   a file indistinguishable from a correct one, the mismatch **raises** rather
   than warning — see `select_function_mode` in `servers/jeol/server.py`.

3. **Bound every vendor call in time.** Some vendor calls neither succeed nor
   fail: PyJEM reaches TEM Center over HTTP with no socket timeout, so an
   unanswered request blocks forever with nothing to catch. Checking return
   values cannot catch a call that never returns.

4. **Record absence with a reason.** `unavailable_reasons` in the snapshot, and
   a required field is allowed to produce a validation finding rather than be
   filled with something that describes a different quantity.

5. **Never mint an identifier that resolves to nothing.** Where the standard
   defines no term, the value goes into a marked local collection and stays
   unbound. A fabricated IRI would prevent a reader distinguishing local values
   from standard ones, which is the whole purpose of binding them.

6. **Teardown must not raise.** It runs in a `finally`, so an exception there
   would replace the acquisition's. Each step is guarded separately and catches
   `BaseException`, so a second Ctrl-C cannot skip cleanup either.

7. **Nothing upstream of `catalog/` may import a catalogue client.** A lab with
   no ELN must get complete, validated archives. Asserted by
   `test_the_record_module_imports_no_catalog_client` in `tests/test_catalog.py`.

8. **Completion is recorded explicitly**, never inferred from the presence of a
   file or a frame count. An interrupted run still produces an archive, marked
   incomplete; producing no record is not a safe outcome.

9. **The archive is the source of truth for the catalogue record**, rebuilt
   from the store on disk rather than from anything held in memory — which is
   what makes a deposit retryable weeks later.

10. **Square scans only on JEOL.** The vendor reshapes width-first, which for
    an unequal buffer is a transpose relative to the `(rows, cols)` convention
    used everywhere else, and a transposed frame puts the beam on the wrong
    feature.

---

## 7. Conventions

**Sample identifiers** — `<institute>-<material>-<yyyymmdd>-<nn>`, optionally
suffixed `-<letter><digits>`. Lower case, ≤ 32 characters. See
`metadata/conventions.py`. They are the join key between the run directory, the
archive and the catalogue record. `<material>` must be registered in the site
vocabulary (`nimbus materials add <token> --elements <symbols>`), because the
elements become `sample/atom_types`, which NXem requires. These are
locally-scoped identifiers with a documented format, not globally resolvable
PIDs — do not describe them as persistent.

**Environment** — site facts come from the environment, never from source:

| Variable | Purpose |
|---|---|
| `NIMBUS_MICROSCOPE_HOST` | where the server is |
| `NIMBUS_DATA_ROOT` | where runs are written |
| `NIMBUS_INSTITUTE_CODE`, `NIMBUS_INSTRUMENT_LOCATION` | site identity |
| `NIMBUS_OPERATOR`, `NIMBUS_OPERATOR_ID`, `NIMBUS_OPERATOR_ORCID` | who acquired it (`NXuser`) |
| `NIMBUS_MATERIALS_FILE`, `NIMBUS_USERS_FILE` | site vocabularies. **A materials file replaces the built-in list rather than extending it** |
| `NIMBUS_CATALOG_HOST`, `NIMBUS_CATALOG_PAT` | catalogue. **Absence of the host is what turns deposition off** — not a flag |
| `NIMBUS_CAMERA_LENGTHS_FILE`, `NIMBUS_ED_CALIBRATION_FILE` | operator-supplied calibrations |

**Operator identity comes from the environment, never the OS login.** On a
shared instrument account the login name is wrong for everyone but one person
and undetectable downstream. Where nobody has identified themselves the
`NXuser` group is absent rather than guessed.

**Dependencies.** Core is deliberately small — `numpy`, `pyzmq`, `tqdm`,
`zarr>=3`, `h5py>=3`. The two storage libraries are core rather than optional
because archiving is the default path for every experiment, and a package
whose default path raises `ImportError` is broken.

Extras, reported through `_optional.py` when absent: `analysis`
(scikit-image/learn, scipy, opencv-headless — for *deciding where to point the
beam*, never for acquiring), `catalog` (kadi-apy), `nxem` (pynxtools, pinned,
for validation), `companion` (fastapi/uvicorn), `quantem`, `hyperspy`,
`zarr` (a redundant alias of the core pins), `dev` (pytest).

The acquisition half must stay importable without any extra, because it runs
where installing things may be impossible. `opencv-python-headless`
specifically: the GUI build additionally needs GTK/glib shared objects, which
a locked-down instrument PC does not have and cannot easily be given.

---

## 8. The CLI

`nimbus <subcommand>`, one entry point (`tools/__main__.py`), each subcommand a
module in `tools/` imported lazily.

`acquire`, `check-archive`, `check-catalog`, `check-link`, `stage-server`,
`login`, `logout`, `preview`, `deposit`, `package`, `materials`,
`camera-lengths`, `ed-calibration`, `import-capture`, `verify-targeting`,
`probe-currents`, `companion`.

**The command line is not the main interface and should not become one.** A
tilt series with drift correction, or a particle loop that finds targets and
points the beam, has parameters, branching and analysis between steps — none of
which a flag expresses well. Those are Python scripts importing from
`nimbus.experiments`. The CLI covers bring-up, single frames, and the
diagnostics.

---

## 9. How this package is tested

~80 test modules under `tests/`. Three habits matter more than coverage:

**Validate generated artifacts, not writer functions.** A unit test asserts
what the code *builds*; only running the reference validator against a written
file asserts what the file *is*. Defects have survived a full suite and been
caught only this way — including one where the direct build→HDF5 path was
correct and the path through the Zarr working store was not, because Zarr
attributes are JSON and numpy dtypes do not survive the round trip.

**Doubles must model the real service, not its documentation.**
`tests/fake_kadi.py` models measured behaviour, including behaviour that is
inconvenient — e.g. that `add_metadata(force=True)` replaces a flat metadatum
and silently does *not* replace a nested one. Green tests against a wrong
double are worse than no tests. `tools/check_catalog.py` exists to settle what
a double cannot, against a live instance.

**Contract suites over shared protocols.** `tests/test_catalog_contract.py`
runs every backend through the same behavioural requirements — idempotency,
independence from service-assigned identifiers, links readable after writing —
because a method signature cannot express any of them.

Instrument-dependent behaviour is exercised through `MockMicroscope` and, for
JEOL, the vendor's offline stubs. When a stub cannot supply a value honestly,
the client declines to record it rather than archiving the stub's canned
answer.

---

## 10. Where to start, by task

| Task | Start here |
|---|---|
| Add a modality | `microscopes/capabilities.py` for the Protocol, then a client method per vendor, then the server route, then an experiment |
| Support another instrument | A client subclass in `microscopes/<vendor>/` and a server module. Nothing above them changes |
| Add a metadata field | `nxem/tree.py` / `build.py`, and `metadata/snapshot.py` if it comes from the instrument. Never in a writer |
| Add an ELN or repository | Implement `CatalogBackend` (five operations), register the backend, and pass the contract suite |
| Change what a run writes | `runs/storage.py` (`archived_run`, `_finish_run`) and `nxem/sink.py` |
| Understand a failure mid-run | `runs/errors.py` for classification and retry, `runs/teardown.py` for what is guaranteed |
| Diagnose an instrument link | `nimbus check-link`, then the server console. The client stack only ever says "no reply yet" — **instrument the server** |

---

## 11. Reading the code

The docstrings are unusually long on purpose. Where a comment explains why
something is not written the obvious way, it is normally recording a
measurement made on a real instrument, and the obvious way was tried first.
Prefer reading the docstring over inferring intent from the code, and preserve
that reasoning when editing — a decision whose justification is deleted gets
re-litigated, usually at an instrument.
