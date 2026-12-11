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
| `experiments/` | One acquisition pattern each: `single_frame`, `point_eds`, `eds_map`, `saed`, `tomography`, `multi_modal_particle` (the particle loop) |
| `workflows/` | Reusable procedures composed by experiments: autofocus, beam shift, eucentric height, grid scan, stage alignment, live view |
| `nxem/` | The record. `tree.py` (backend-neutral IR), `build.py`, `zarr_store.py`, `hdf5.py`, `sink.py` (Zarr working store), `package.py` (Zarr → `.nxs`), `preview.py` |
| `metadata/` | `snapshot.py` (instrument state per event), `conventions.py` (sample ids, materials), `sample.py`, `operator.py`, `provenance.py`, `fields.py`, `camera_lengths.py`, `ed_calibration.py` |
| `runs/` | Run lifecycle. `teardown.py` (`run_context`), `storage.py` (`archived_run`, `deposit_run`), `placement.py` (where a run belongs in Dataerai by its manifest, and when it is not deposited; imported by `storage.py` and `tools/deposit.py`, importing neither), `sink.py` (the `Sink` protocol), `resume.py`, `errors.py`, `logging.py` |
| `catalog/` | ELN/repository deposition. `record.py`, `backends/base.py` (protocol), `backends/kadi.py`, `backends/dataerai.py` with `backends/dataerai_http.py` (standard-library HTTP), `backends/dataerai_record.py` (how a record is carried by an asset and read back; pure data) and `backends/dataerai_signin.py` (the token: the variable, or Dataerai's stored sign-in), `backends/dataerai_daemon.py` (a large file through Dataerai's daemon), `backends/dataerai_personal.py` (personal sign-in: each person's own store, sign-in, sign-out, daemon and place; imported only with the switch on), `backends/dataerai_check.py` (the probes of `nimbus check-catalog --write`, through the backend's own requests), `backends/memory.py`, `config.py` |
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
        CatalogBackend.upsert() + attach()       # catalog/ → Kadi4Mat, Dataerai or memory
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

---

## 5. The four abstractions worth knowing

### Capabilities — `microscopes/capabilities.py`

Experiments are written against small `Protocol`s naming one thing an
instrument might do: `STEMImager`, `EDSSpectrometer`, `EDSMapper`,
`Diffractor`, `Tiltable`/`DualTiltable`, `FocusControl`, `BeamShiftable`,
`BeamBlanker`, `DetectorMechanics`, `LiveScannable`, `InstrumentState`,
`ScreenReadable`/`ScreenControl`, `MagnificationReadable`.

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

`CatalogRecord` also carries `sample_id` and `experiment`, nimbus's own
words for the run's sample and the experiment that made it, so a backend that
files by sample (Dataerai puts each sample's records in a collection of its
own) need not parse them out of the identifier. Kadi ignores both.
Dataerai assigns its own IDs: its backend finds a record by the identifier as
the asset's title, across the project, and refuses where several assets hold
one identifier rather than choosing. It writes a record again with the
metadata under Dataerai's lock (`merge-metadata`, replace mode, the
`updated_at` it read sent back verbatim; a 409 is read again, three writes at
most) and the description, type and tags by one unlocked `PATCH` after it:
never the metadata in a `PATCH`, which would overwrite a person's edit unseen.
Only the metadata says which of an asset's tags nimbus wrote, so a tag the
record lost is taken off the asset by a `PATCH` **before** the metadata is
written without it, and a new one is added after: at any failure between,
every tag of nimbus's on the asset is still one the metadata names, and none
is left looking like a person's.
The lookup is made again after every create answered 201, because Dataerai's
own same-title create holds inside one collection only; an asset with no
`nimbus_identifier` (made by a person) is found and linkable and never
written to. A link is an outgoing relationship whose type is the relation
verbatim, and `relations` believes a target only when the lookup of its
title gives that asset. An upsert makes the record's links after writing it;
a target that is not yet one record of the project warns rather than costing
the deposit. `attach` uploads by a presigned `PUT` through one of
Dataerai's transfers, with none of nimbus's credentials going to the
storage, and believes the upload only once the asset's current content
lists the file with the size and `sha256:` checksum declared; it then
records the file in the metadata's `nimbus_payloads` under the same lock.
A transfer of its own that fails is aborted at once. The two requests that
make something new at each arrival, the declaration of a content version and
the request for a transfer, are sent with `resend=False`: once such a request
may have arrived (no answer, or a gateway's 502 or 504) it is not sent again
as it was (`Unanswered`); nimbus removes the version it declared, found by
its ID or else by this file's name, size and checksum made at that moment,
and only then begins again, so no version of its own is left `uploading`. A
presigned `PUT` is sent again only while the tries that failed have sent
1 GiB or less. A version another
process left `uploading`, which blocks every upload that keeps the record's
other files, is removed only where it is provably dead: declared with
`sha256:` on every file, as nimbus declares, and over an hour old by the
instance's own clock (`Date` against `created_at`), past any upload
address's life. Any other is left alone and the attach fails, naming it.
A file at or above the daemon's threshold goes through Dataerai's daemon
(`dataerai_daemon.py`) where it is signed in to the host as the token's user,
with every other file of the current version read again from the `source`
its entry records, since a daemon upload keeps only the files it is given;
otherwise by `PUT`, with a warning. Once the daemon has a file it is never
sent another way: a refusal, a stall of 600 s or a silent daemon fails the
attach.

Everything shown of an instance, a storage or a person's file goes through
`config.shown`, which hides any run of 12 characters of the token, in any
case and across white space. A token from the stored sign-in is in no
environment variable, so whatever hands a request its token names it first
(`config.remember_secret`); never show text through `config._printable`,
which is private for that reason (a test reads every module's syntax tree
for it). A storage address on plain `http` to this PC is taken only where the instance
itself is on this PC. The SDK's calls for the stored sign-in are bounded by
what the operation has left, and a message that tells a person to sign in
gives `dataerai auth login --server <host>` (`sign_in_command`): the bare
command signs in to Dataerai's development server.

**Personal sign-in** (`catalog/backends/dataerai_personal.py`, on only with
`NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1`; off, the module is never
imported and nothing differs). Each person signs in to Dataerai as themselves
at `nimbus login ... project=<name>` and is signed out at `nimbus logout`,
when the booking ends, or when someone else logs in. The rules to keep:
nimbus runs no sign-in of its own and never opens a credential file; it runs
Dataerai's `auth login` and `auth logout` and asks the SDK for the token.
A person's store is `~/.nimbus/dataerai/<username>/`, handed to Dataerai's
tools as `XDG_CONFIG_HOME` by `Store.child_env`, which also strips every
`DATAERAI_*` credential variable and puts the OS keyring out of reach (it is
shared by the OS account). **This process's own environment is never
changed**: everything of Dataerai's that runs for a person is a child
process started by `_spawn` with that environment given outright, in a
process group of its own, ended with its group in a `finally` and dying with
nimbus. That holds for the sign-in, the sign-out, the daemon
(`start_daemon`: nimbus starts it, records it in `daemon.pid`, and makes the
SDK's client with `auto_start=False`) and the SDK itself, which is asked for
the token in a child (`store_token`), under the store's lock (`sdk.lock`) so
two nimbus processes never refresh one sign-in together. Before a token is
asked for, the SDK must say its credentials file is the store's
(`credentials_path()`). A stored sign-in is reused only by a login that
extends the same person's live session; a sign-out that leaves anything
behind (`SignedOut.clean` false) makes `nimbus logout` exit 1 and refuses
every login until it is gone. The sign-out at a booking's end is a systemd
user timer that runs `nimbus logout --expired` (`schedule_sign_out`; the unit
is named for the home, `sign_out_unit`, and counts time the PC is running);
where none can be scheduled the login says so and the next command signs out.
**A login holds `login_lock` from before it signs anyone out until its
session is started**, and every sign-out nimbus makes unasked
(`sign_out_expired`, `end_expired_session`, `sign_out_others`) is made under
it with the session read again: between a login's sign-in and its session the
sign-in belongs to no live session. **A run never waits for that lock**:
`end_expired_session` reads the session first and returns unless it has ended
with something in its store, and `placement_now` then asks for the lock with
no wait. A login that is told to end anywhere in
that stretch signs out what it made (`tools/login.py`, one `except` around the
sign-in and the session, inside `ended_when_told`, which tells a login once
and then nothing until the block is left); one that extends a live session
and had begun no sign-in of its own (`fresh`) leaves store, session and timer
as they were, and so does one that could not ask the instance whose the
stored sign-in is: only a stored sign-in that gives no token, or that the
instance refuses (401 or 403), is replaced by a new one. The questions of a login that holds the lock wait 120 s at a
terminal (`_answer`). **A helper interpreter is started isolated**
(`python -I`, the import path given outright by `_import_path`, never in a
person's store and never `-m`): the child that asks the SDK, and the
scheduled job. `PersonTokens` is the only token source of a
personal backend: it re-reads the session each time (an ended one is signed
out and refused) and sends a token to `GET /api/me/` before any other request
may carry it; an account other than the one the registry binds the user to
(`metadata/operator.bind_dataerai`, trust on first use, confirmed by the
person) is refused naming both accounts by ID and display name, and signed
out. The shared credentials (`NIMBUS_CATALOG_PAT`, `DATAERAI_TOKEN`,
`DATAERAI_CREDENTIALS_JSON`, `DATAERAI_CREDENTIALS_JSON_FILE`) and the
PC-wide place are **refused by name** in this mode, never ignored. The project comes from the site's list
(`config.read_dataerai_projects`); a run's manifest records `acquired_by`
and `dataerai` (host, project name, project and collection UUIDs) when the
run begins (or, begun with nobody logged in, the place it was deposited
into), and a later `nimbus deposit` uses the manifest's place, never
silently the session's: **a run already deposited somewhere is not deposited
somewhere else**, in either mode (`runs/placement.py` has the rule; the one
explicit way is `nimbus deposit <run> --project <name>` for a manifest that
names no place). A place is recorded, and honoured, whenever a record was
made there, also by a deposit that then failed (`deposit_run` keeps
`identifier` beside the `error` for Dataerai in either mode, from the moment
the backend says the asset exists, `DataeraiCatalog.written`, and `dataerai`
with personal sign-in); a resumed run keeps its
manifest's place and `acquired_by` and its own deposit follows the same rule
(`storage._placement_of_resumed`, `_refusal_of_resumed`), a failed one still
naming the record made before, and one over a manifest that cannot be read
withheld; the manifest is replaced by a rename (`replace_manifest`); and a session that
names no project of the site's list deposits nothing, whatever the manifest
says (`person_for`). `nimbus_deposit` on the asset keeps everyone who deposited
(`dataerai_record.carried_deposit`). An administrator writes the site's list
with a session that names no project (a login without `project=`, taken only
while the list does not exist): `nimbus check-catalog --places` lists the
projects their account sees and `nimbus check-catalog --places --project
<ID>` one project's collections (both in `tests/test_personal_signin_e2e.py`
against the stand-in; the live test runs `--places` alone). `DataeraiCatalog`, `DataeraiInstance`
and `DataeraiHttp` each refuse to be built for a personal configuration
without the person's token source, so no code path can fall back to the
PC-wide one. The user registry is written under an exclusive lock
(`operator._change_registry`), and a binding is judged again under it; it is
replaced by a rename where that keeps the file's owner, and otherwise written
in place behind a copy (`_write_in_place`: its first byte a NUL until its
last byte is down, and `_read_registry` reads the copy for a registry that
bears that mark and for no other). `read_users` raises for
a registry that is not JSON, never returns an empty one for it, and
`current_operator` catches that: an acquisition goes on. Linux only: elsewhere Dataerai's tools use the OS
keychain, and the mode is refused.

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
| `NIMBUS_CATALOG_HOST`, `NIMBUS_CATALOG_PAT` | catalogue. **Absence of the host is what turns deposition off** — not a flag. For Dataerai an unset token means Dataerai's stored sign-in for that host (`catalog/backends/dataerai_signin.py`) |
| `NIMBUS_CATALOG_BACKEND` | `kadi` (unset) or `dataerai`; anything else is refused, never guessed |
| `NIMBUS_CATALOG_DATAERAI_PROJECT`, `_COLLECTION`, `_TIMEOUT_S`, `_DAEMON_MIN_BYTES` | Dataerai's place (UUIDs: the project, and the **parent** collection under which each sample's runs get a collection of their own), its wait bound (`T`: each wait; `4 × T` an answer; `10 × T` an operation, waits included) and the size from which a file will go through Dataerai's daemon. Validated whole in `catalog/config.py` before anything is sent; a refusal names the variable and never repeats its value |
| `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN`, `NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE` | `1` turns personal sign-in on (unset, empty or `0`: off; anything else refused); the site's list of projects a person may pick, by default `dataerai-projects.json` beside the users file. On, `NIMBUS_CATALOG_PAT`, `_DATAERAI_PROJECT` and `_DATAERAI_COLLECTION` are refused |
| `NIMBUS_CATALOG_UPLOAD_MAX_BYTES`, `NIMBUS_CATALOG_CA_BUNDLE` | the size threshold and the one way to widen TLS trust. Read for either backend; a bad threshold refuses a Kadi configuration too, but only a Dataerai deposit applies it (`deposit_run`): Kadi uploads every payload. Unset, there is no threshold for either |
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
`zarr` (a redundant alias of the core pins), `dev` (pytest), `dataerai`
(Dataerai's SDK and command, imported only by `catalog/backends/dataerai_signin.py`
to read a stored sign-in, when `NIMBUS_CATALOG_PAT` is unset, and by
`catalog/backends/dataerai_daemon.py` to upload a file at or above the daemon's
threshold).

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
a double cannot, against a live instance: for Dataerai, `--write` runs nine
numbered probes (`catalog/backends/dataerai_check.py`) of what the backend
and its double assume, each OK or FAILED with what came back, and moves what
it made to Trash unless `--keep`.

**Contract suites over shared protocols.** `tests/test_catalog_contract.py`
runs every backend through the same behavioural requirements — idempotency,
independence from service-assigned identifiers, links readable after writing —
because a method signature cannot express any of them. Dataerai runs it over
HTTP against `KeepingDataerai` in `tests/fake_dataerai.py`, a double that
keeps what it is sent and alters it as the instance was measured to (JSON
text to structure, floats of 1e16 and over to integers, −0.0 to 0.0, U+0000
answered 500); `tests/test_fake_dataerai.py` holds that it does, and that
the suite's record carries nothing it alters, so the suite's exact
comparisons still mean something there.

A double is only as right as the measurements behind it, so one module runs
against an instance that exists: `tests/test_dataerai_live.py` runs
`nimbus check-catalog` (with `--places` and `--write`) and `nimbus deposit` in
a child process, deposits a mock run twice and reads it back. It is skipped
unless `NIMBUS_E2E_DATAERAI_HOST`, `_PAT`, `_PROJECT` and `_COLLECTION` are all
set, so the ordinary suite stays offline; point it at a throw-away project,
since it leaves what `--write` and a deposit leave. Run it before a release and
after any change to what nimbus assumes of the instance.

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
| Add an ELN or repository | Implement `CatalogBackend` (five operations), construct it in `backends.backend_for`, add it to `BACKENDS`, and pass the contract suite. The ELN may assign its own IDs, as Dataerai does, where one exact query finds a record by nimbus's identifier. The porting note in `backends/base.py` lists the rest |
| Change what a run writes | `runs/storage.py` (`archived_run`, `_finish_run`) and `nxem/sink.py` |
| Go from a fresh clone to a run deposited in Dataerai | `QUICKSTART.md`: the commands in order, with links to `DEPLOYMENT.md` for the rest; `tests/test_quickstart.py` holds its variables, subcommands, options and links to the source |
| See a Dataerai deposit end to end without an instance | `demos/dataerai/` (`README.md` there): two scripts that run the real commands against the test stand-ins and `MockMicroscope`, each with a committed transcript; `tests/test_dataerai_demos.py` runs both |
| Learn why the Dataerai backend is built as it is, or what it must do | `docs/adr/0001-dataerai-catalogue-backend.md` (the decisions and their costs) and `docs/requirements/dataerai-catalogue-backend.md` (numbered statements, each with its test); `tests/test_dataerai_documents.py` holds both to the source |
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
