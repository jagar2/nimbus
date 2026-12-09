# Deploying nimbus

Everything a site needs to configure once, and everything that has to happen on
a microscope PC. Split out of `README.md` on 2026-09-27 to keep that file
readable; the content is unchanged.

- **`README.md`** — what the package is, and a first archive in five minutes.
- **`llm.md`** — architecture, the abstractions, and the invariants that must
  not be "simplified". Written for an agent reading the repository cold, and
  equally useful to a person.
- **`SAFETY.md`** — routines needing a scientist present, and the calls the
  abstraction deliberately does not expose.

---

## Site configuration — once per installation

**Nothing is edited in the source tree.** Every site value comes from the
environment or from a file the lab owns. Three institutions run this package
from one `main`, so a site setting committed here is a setting imposed on
everyone else — and a site setting left uncommitted is a working tree that
conflicts on every `git pull`.

### Required

| Variable | What it is |
|---|---|
| `NIMBUS_DATA_ROOT` | Where runs are written. Experiments **refuse to start** without it |
| `NIMBUS_MICROSCOPE_HOST` | The microscope PC's address. `--host` overrides it |
| `NIMBUS_MATERIALS_FILE` | The lab's material vocabulary. See below |

### Who and where

| Variable | What it is |
|---|---|
| `NIMBUS_INSTITUTE_CODE` | Short code for the organisation, e.g. `lbl`. Becomes the first field of every sample identifier it mints. Defaults to `fkf` |
| `NIMBUS_INSTRUMENT_LOCATION` | Where the microscope physically stands, free text. Written to NXem's `NXem_instrument/location` |
| `NIMBUS_OPERATOR` | The person at the microscope, as they would write their name |
| `NIMBUS_OPERATOR_ORCID` | Their ORCID. Preferred over a local id, which no one outside the institute can resolve |
| `NIMBUS_OPERATOR_ID` | A local short id. Setting it groups runs per person under the data root; unset keeps the flat layout |

On a shared control PC the operator is usually set per session rather than in a
profile — `nimbus login` records who is at the microscope, `nimbus logout` ends
it — so the three variables above are the fallback for a single-user machine.
| `NIMBUS_USERS_FILE` | The lab's user list. Defaults beside the material list |

### Measured site files

Written by `nimbus` commands, not by hand. All default to sitting beside the
material list, so a site that set `NIMBUS_MATERIALS_FILE` needs no more:

| Variable | Written by |
|---|---|
| `NIMBUS_ED_CALIBRATION_FILE` | `nimbus ed-calibration` — measured reciprocal calibrations |
| `NIMBUS_CAMERA_LENGTHS_FILE` | `nimbus camera-lengths discover` — the instrument's camera-length table (JEOL) |

### Catalog, when deposition is configured

| Variable | What it is |
|---|---|
| `NIMBUS_CATALOG_BACKEND` | `kadi` or `dataerai`, written exactly. Unset or empty means `kadi`; any other value is refused |
| `NIMBUS_CATALOG_HOST` | The catalog instance. Unset means no catalog, and acquisitions still run and archive. For Dataerai, `https://<server>` and nothing more, the server an IP address or a name of ASCII letters, digits, hyphens, underscores and dots (an international name in its `xn--` form), or an IPv6 address in brackets without a zone, as `https://[2001:db8::1]:8443`; plain `http://` only to this machine |
| `NIMBUS_CATALOG_PAT` | Access token. Read on use, never stored. For Dataerai it may be unset: the token is then taken from the sign-in `dataerai auth login` stored on this PC, where the `dataerai` extra is installed, and only where that sign-in was made for `NIMBUS_CATALOG_HOST` |
| `NIMBUS_CATALOG_CA_BUNDLE` | A CA file that signs the instance's certificate, in place of the system trust store. Default: the system trust store. For Dataerai it is the one way to widen trust: `SSL_CERT_FILE` and `SSL_CERT_DIR` are not read, and `SSLKEYLOGFILE` is ignored |
| `NIMBUS_CATALOG_INSECURE` | `1` turns TLS verification off for Kadi, for demonstration only. The Dataerai backend refuses it |
| `NIMBUS_CATALOG_EXTERNAL_BASE_URI` | Base URI for payloads held outside the catalog |
| `NIMBUS_CATALOG_DATAERAI_PROJECT` | Dataerai: UUID of the project that owns the records. Required; `nimbus check-catalog --places` lists them |
| `NIMBUS_CATALOG_DATAERAI_COLLECTION` | Dataerai: UUID of the **parent** collection, in that project. Each sample's runs go in a collection of the sample's name under it, made at that sample's first deposit. Required |
| `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` | A payload at or above this many bytes is referenced, not uploaded. Default: none, for either backend: every payload is uploaded |
| `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` | Dataerai: a file at or above this many bytes goes through Dataerai's daemon, where it can be used; a whole number from 0 to 1099511627776, in ASCII digits. Default: 1073741824 (1 GiB). The daemon is used only with the `dataerai` extra, reached or started, and signed in (`dataerai auth login`) to this host as the token's user; otherwise the file goes by one presigned `PUT` and a warning says why |
| `NIMBUS_CATALOG_DATAERAI_TIMEOUT_S` | Dataerai: the longest single wait for the instance, 1 to 300 seconds, written in ASCII digits with at most one point. One answer is given four times it, and one operation ten times it. Default: 30 |
| `NIMBUS_COMPANION_TOKEN_FILE` | Shared secret for the companion web app |

```bash
export NIMBUS_DATA_ROOT=/scratch/nimbus_data
export NIMBUS_MICROSCOPE_HOST=<the microscope PC on the private link>
export NIMBUS_MATERIALS_FILE=/srv/nimbus/materials.txt
export NIMBUS_INSTITUTE_CODE=lbl
export NIMBUS_INSTRUMENT_LOCATION="Molecular Foundry, LBNL, Berkeley CA"
```

**There is deliberately no default for the data root or the microscope host.**
No address or path is correct at more than one installation, so a baked-in one
is wrong everywhere except the machine it was written on — and it publishes the
network layout of whichever lab shipped it.

The data root refuses rather than falling back for a sharper reason: a wrong
microscope address fails immediately, whereas a wrong or absent data root
*succeeds*. The run completes, the files are written, and the mistake surfaces
when somebody cannot find their data. Refusing is the cheaper failure.

`NIMBUS_INSTITUTE_CODE` does have a default, `fkf`, only so an existing
installation keeps working. Set it. It is validated at import, so a malformed
one fails immediately rather than after a run has minted identifiers the
catalog will refuse.

**Choosing Dataerai.** Set `NIMBUS_CATALOG_BACKEND=dataerai`, the host and
the token, then run `nimbus check-catalog --places` to list the projects the
token can see (and, once the project is set, its collections, each with the
collection it lies in), and set the two UUIDs. The collection is the parent:
each sample's runs go in a collection of the sample's name under it, made at
that sample's first deposit, and `--places` counts those rather than listing
them once the parent is set. `nimbus check-catalog` then signs in, reads the
project and the parent, and prints their names: where deposits will land, and
where the token came from. It sends only reads, and says whether large files
will go through Dataerai's daemon from this PC.

**Checking a real instance before trusting it.** `nimbus check-catalog
--write` then tries what nimbus assumes of the instance, in a collection
`nimbus-selfcheck` it makes under the parent and leaves there: two records
titled `nimbus-selfcheck-<UTC time>` and that with `-b`, written, locked,
linked, given two small files and, with the extra installed, one more through
the daemon. Each assumption is printed numbered, OK or FAILED with what the
instance sent back, and the last lines say whether every one held. The two
records are then moved to Dataerai's Trash, where they hold their quota until
they are deleted from it; `--keep` leaves them, named, to look at. A token
with the read scope only, a user who has not accepted the instance's terms, a
user who may not add a collection or upload, a project with no storage
allocation and a storage this PC cannot reach are each said with who must do
what.

**Signing in without a token in the environment.** Install the extra
(`pip install 'nimbus[dataerai]'`, which brings Dataerai's SDK and its
`dataerai` command), run `dataerai auth login` on the control PC, and leave
`NIMBUS_CATALOG_PAT` unset. nimbus then asks Dataerai's SDK for that sign-in's
token at each operation and keeps it no longer. It uses it only where the
sign-in was made for `NIMBUS_CATALOG_HOST`, the same scheme, server and port:
`http://localhost:<port>` and `http://127.0.0.1:<port>` are two servers here.
`DATAERAI_TOKEN` or `DATAERAI_SERVER` set without the other is refused, since
the SDK would then pair a token with a server it was not made for. A token in
`NIMBUS_CATALOG_PAT` always wins, and the SDK is then not imported at all. Each fault is named by the variable that fixes it, before anything is
sent, and the value is never repeated: a person may have pasted a password or
the token into it. A listing is read in pages of at most 100 items, and 100
pages and 10000 items at most; of each item nimbus keeps its ID, which must be
a UUID, and 255 characters of its name. A page that holds more than was asked,
does not say once, as `X-Has-More` `true` or `false`, whether more follow,
gives a cursor twice, again, or when it says no more follow, adds no item not
listed already, or lists a collection the project does not own is reported as
not answering what its API documents, rather than believed. A listing that
stops before its end, for that or because it is too long or too slow, is
printed by `--places` as far as it was read and said to be cut, not all the
token can see, and the check exits 1.

**How nimbus treats a Dataerai instance.** The token goes only in the
`Authorization` header, to the host configured; it is never printed, written
or put in a URL, however an instance hands it back: split by a control or
invisible character, in another letter case, or a part of 12 of its
characters or more. A control character in what an instance says is dropped
by itself, so what followed an escape's `ESC` is shown as plain text, `[31m`
for example. TLS is verified
against the system trust store or `NIMBUS_CATALOG_CA_BUNDLE` alone, and a
redirect is reported, never followed. A request is tried at most four times,
on a connection that failed or timed out before the answer began and on 429,
502, 503 and 504 (an answer that began and then stopped is reported, not
asked for again), waiting at
least 0.5 s, 1 s and 2 s, or longer where `Retry-After` asks; one that asks
more than 60 s, or more than the operation has left, fails at once; one that
cannot be read (more than nine digits among it) changes nothing. Every wait,
and the connection with its TLS handshake, is bounded by
`NIMBUS_CATALOG_DATAERAI_TIMEOUT_S`; a whole answer, from the request sent to
its last byte, by four times it; and one operation (a step of the check, a
listing) by ten times it, its waits included. An answer must be JSON of at
most 8 MiB and a million values, whole as announced; anything else is
reported as not what the API documents, and at most 300 characters of what
the instance said are shown, with no control character. A character the
output cannot write is printed as `?`.

With `dataerai` chosen, a finished run deposits itself into Dataerai, and
never into Kadi instead: one asset in the collection of its sample under the
parent, typed by its experiment, with the archive and the preview. A deposit
that fails is recorded in the run's manifest, costs nothing of the run, and is
redone with `nimbus deposit <the run directory>`. Where
`NIMBUS_CATALOG_UPLOAD_MAX_BYTES` is set, a payload at or above it is
referenced by its absolute path, size and SHA-256 instead of uploaded; a Kadi
deposit uploads whatever it is set to, as before.

**Installing a new microscope changes none of this** — that is a new client
subclass (see `microscopes/tfs/themis.py` for the pattern), not configuration.

### Where a sample was prepared, and where it was measured

These are different facts and the archive records both.

| | |
|---|---|
| **Prepared** | the sample id's first field, e.g. `fkf-au-20260903-01` |
| **Measured** | `NIMBUS_INSTITUTE_CODE` at the machine that ran the acquisition |

A specimen prepared at one institute and measured at another is ordinary, so a
sample id whose prefix differs from this site's code is **accepted** — it is
correct, and refusing it would be wrong. nimbus says so once per run:

```
[NOTE] sample id says 'fkf'; this site is 'lbl'. Correct if the specimen was
prepared elsewhere — otherwise the archive will name the wrong institute.
```

which is there to catch the other case: a typo or a copy-pasted identifier
attributing an archive to an institute that does not exist.

In the archive:

```
entry/sample/identifier_sample          fkf-au-20260903-01
entry/nimbus/measured_at_institute      lbl
entry/measurement/instrument/location   Molecular Foundry, LBNL, Berkeley CA
```

Identifiers already minted keep their original code. They were prepared at that
institute; do not retrofit them.

### The material vocabulary

One material per line, as `<token>: <element symbols>`:

```
# nimbus material vocabulary
au: Au
autetorpedos: Au Te
steel:
```

The elements become `sample/atom_types`, which **NXem requires** — nothing else
can supply it, so registering a material without them produces archives that
fail validation days later. Managed with:

```bash
nimbus materials add autetorpedos --elements Au Te
nimbus materials list
```

`--elements` is required. A material with no honest formula — an alloy of
varying grade, a test specimen — takes `--no-elements`, which writes a bare
trailing colon: the record that somebody considered it and decided, as opposed
to an older entry that predates the requirement.

The list lives in a file rather than in this repository because it is
effectively unbounded and belongs to the lab. It used to be a constant here,
and adding a material meant either a dirty working tree that conflicted on
every `git pull` or a commit that made one lab's materials everyone's.

Sample identifiers are `<institute>-<material>-<yyyymmdd>-<nn>`, e.g.
`fkf-tio2-20260808-01`, where the date is the sample's *preparation* date.
Sub-samples append a suffix — `-l3` for a lamella, `-g2` for a grid.

Each run lands at `<NIMBUS_DATA_ROOT>/<sample_id>/<run_id>/`:

```
store.zarr/         resumable working store
acquisition.nxs     the archive
preview.png         quick look, with a scale bar where there is a pixel size
run.json            enumerable without opening HDF5
```

One directory per acquisition, not per sample — a run is the unit of
provenance, and appending a second acquisition to the first would leave one
`run.json` describing two different sets of lens conditions.

## Two machines, one isolated link

The reference deployment is a **control PC** bridging an air-gapped microscope
PC to the institute network:

```
  microscope PC  (Windows)                 control PC  (Linux)
  ┌────────────────────────┐               ┌─────────────────────────────┐
  │ vendor stack:          │               │ nimbus (full install)       │
  │   JEOL   PyJEM, FEMTUS │   private     │ experiments, NXem, catalog  │
  │   TFS    TIA via COM   │   ethernet    │                             │
  │                        │◄──────────────┤ NIC 1  static, no gateway   │
  │ server.py + runlock.py │  :7002 JEOL   │                             │
  │ pyzmq, numpy           │  :7001 TFS    │ NIC 2 ──► institute network │
  │                        │               │          Kadi, MinIO        │
  │ NO route to the        │               └─────────────────────────────┘
  │ institute network      │
  └────────────────────────┘
```

Why this shape: the microscope PC keeps a vendor-supported, unpatched software
stack and never sees the institute network, while the control PC — which can be
updated, backed up and reinstalled freely — does the archiving and deposition.
Only the control PC needs a full nimbus install.

### Installing on the microscope PC

Nothing is installed there — not nimbus, and nothing into the vendor's Python.
The server travels as files and runs off `PYTHONPATH`, so the machine is left
exactly as it was and there is nothing to roll back. That matters more than it
sounds: these are machines running an unpatched, vendor-supported stack that
nobody is allowed to disturb.

**The two instruments differ in six details and nothing else.** `stage-server`
knows them; you declare the machine.

| | JEOL (JEM-F200) | TFS (Themis) |
|---|---|---|
| vendor stack | PyJEM, FEMTUS | TIA over COM (`comtypes`) |
| Python | Miniconda env | portable **WinPython** |
| launcher checks | `zmq`, `PyJEM` | `zmq`, `comtypes` |
| launcher | `start-jeol-server.cmd` | `start-themis-server.cmd` |
| port | 7002 | 7001 |
| `--model` | required | not accepted |

**1. Build the bundle** (on any machine with nimbus):

```bash
# JEOL: Miniconda environment holding PyJEM
nimbus stage-server --dest /media/usb --model f200 --ed-camera TVCAM_B

# TFS: portable WinPython, no conda anywhere on that machine
nimbus stage-server --dest /media/usb --vendor tfs \
  --python-dir 'C:\WPy64-3890\python-3.8.9.amd64'
```

`--python-dir` puts that interpreter first on `PATH` for the launcher's window
instead of activating conda. Omit it and the launcher assumes you are already
in the WinPython Command Prompt. `--ed-camera` is JEOL-only: the Detector
Service names the diffraction camera per installation and no PyJEM call can
enumerate it, while TFS declares its camera as a class constant.

It copies from the **installed package**, so the bundle can never be older than
the code. A checked-in `deploy/` copy would be a second source of truth and go
stale the first time someone fixed the real file and forgot it.

```
nimbus/
├── deps/                              <- extract the pyzmq wheel here
├── server/
│   └── nimbus/
│       ├── __init__.py
│       ├── servers/
│       │   ├── __init__.py
│       │   ├── runlock.py             <- stdlib only, both vendors
│       │   ├── lutscan.py             <- JEOL only: MDP scan positions
│       │   ├── jeol/server.py         <- with --vendor jeol
│       │   └── tfs/themis_server.py   <- with --vendor tfs
├── start-<instrument>-server.cmd
└── README.txt
```

A handful of Python files; the rest are package markers that import nothing.
**Each server imports exactly one internal module** (`servers.runlock`), which
is what makes a copied bundle work at all — and a test asserts it stays that
way, because a second internal import would break the deployment silently.
`lutscan` travels with JEOL only: it carries MDP beam positions and the TFS
server has no MDP.

A test also parses every staged file at **Python 3.8**, the oldest interpreter
on either microscope PC. `requires-python = ">=3.10"` governs the pip install
and never applies to a bundle, so nothing else would catch a `match` statement
until it failed on the instrument.

**Copying a single file is enough when only that file changed.** `server.py`
alone is the common case, and the bundle is only needed when `SERVER_FILES`
gains a module or a machine is being set up from scratch. Either way, **restart
the server afterwards** — Python will not pick up the new file otherwise, and
that is the easy mistake here.

**2. Fetch the pyzmq wheel matching *that machine's* interpreter.** The
microscope PC has no internet, so download elsewhere and carry it. **The ABI tag
is the part people get wrong** — an `abi3` wheel built for 3.12 will not load on
WinPython 3.8, and the failure is an import error with nothing pointing at the
tag as the cause. Check first:

```cmd
python -c "import sys; print(sys.version)"
```

```bash
# JEOL PC, CPython 3.12 (abi3 is also correct: stable ABI, 3.12 and later)
pip download pyzmq --only-binary=:all: \
  --implementation cp --python-version 312 --abi cp312 \
  --platform win_amd64 --dest ./wheels

# Themis PC, WinPython WPy64-3890 — that is Python 3.8, so cp38
pip download pyzmq --only-binary=:all: \
  --implementation cp --python-version 38 --abi cp38 \
  --platform win_amd64 --dest ./wheels
```

pyzmq has no runtime dependencies on CPython, so it is a single file either way.

**3. Copy the `nimbus` folder onto the microscope PC** and extract the wheel
into its `deps`:

```cmd
:: JEOL — inside the conda environment
conda activate vjem312
python -m zipfile -e D:\wheels\pyzmq-...-cp312-abi3-win_amd64.whl D:\nimbus\deps\

:: TFS — WinPython, nothing to activate
python -m zipfile -e D:\wheels\pyzmq-...-cp38-cp38-win_amd64.whl N:\...\nimbus\deps\
```

**4. Start it from the right prompt** — not plain `cmd.exe`, and not by
double-clicking, since an environment is only set up in a shell that
initialised it:

```cmd
:: JEOL, from the Miniconda Prompt. --offline rehearses against PyJEM's stubs
D:\nimbus\start-jeol-server.cmd --offline

:: TFS, from the WinPython Command Prompt. No stub mode: this talks to the scope
N:\...\nimbus\start-themis-server.cmd
```

The launcher puts the right Python on `PATH`, sets `PYTHONPATH` for that window
only, and runs three import checks — `zmq`, the vendor module (`PyJEM` or
`comtypes`), then the server — **separately**, before starting anything. One
traceback from the server could be any of the three and each is fixed by a
different person.

Nothing is installed and nothing on the machine is modified, so closing the
window undoes everything.

**If you have to skip the launcher**, set the path yourself — but use `-m`, not
the file. Running `python themis_server.py` fails on its relative import of
`runlock`:

```cmd
set PYTHONPATH=N:\...\nimbus\deps;N:\...\nimbus\server
python -m nimbus.servers.tfs.themis_server --port 7001
```

`PYTHONPATH` points at the directory *containing* `nimbus\`, never at `nimbus\`
itself.

**Network.** An isolated segment has no DHCP and no DNS, so give both ends
static addresses on the same subnet and use the **IP address**, not a name.
Windows Firewall blocks the inbound port by default (7002 JEOL, 7001 TFS); add
a rule scoped to the private adapter. Leave the private NIC without a default gateway so the
control PC's default route stays on the institute side.

**Do not enable IP forwarding on the control PC.** With forwarding off it is a
dual-homed host, not a router, and the microscope stays unreachable from the
institute network — which is the entire reason for the arrangement.

**Check the link before anything else:**

```bash
export NIMBUS_MICROSCOPE_HOST=<microscope PC address on the private link>
nimbus check-link --port 7002        # JEOL
nimbus check-link --port 7001        # TFS
```

**The port is the easiest thing to get wrong once two instruments are in play**,
and the wrong one fails as a connection timeout — which reads exactly like the
server being down.

It walks resolve → TCP → RPC ping → identify → run lock → state sweep and
stops at the first failure, naming which layer broke and who fixes it. Five
different faults produce "it didn't connect" — wrong NIC, firewall, server not
running, PyJEM not responding, instrument already held — and they need
different people. It is read-only and safe to run mid-experiment.

Rehearse without the column: `--offline` uses PyJEM's own stubs, so the whole
server can be exercised on the microscope PC with the beam off. `identify`
reports `offline: True` and the link check says so, since a full row of ticks
against stub values would otherwise read as a working instrument.


---

## Camera length (JEOL)

`EOS3.SetSelector` takes an *index*, and nothing on the API reports which index
is which length — so the mapping is walked once per instrument and stored:

```bash
nimbus camera-lengths discover --model f200 --note "TEM DIFF, 200 kV"
nimbus camera-lengths list
```

Run it **in a diffraction mode**, with the instrument free. It steps the lens
through every setting it has, and the server refuses outside DIFF rather than
stepping the magnification instead. On a JEM-F200 this returns 16 lengths from
60 mm to 2000 mm.

Then, from a script:

```python
reached = microscope.set_camera_length_mm(300, settle_s=2.0)
# {'index': 7, 'requested_index': 7, 'value': 300, 'unit': 'mm', 'settle_s': 2.0}
```

The value is **read back from the instrument**, not echoed from the request, so
a setting that did not take is visible rather than assumed. A length the
instrument does not offer is refused with the list of what it does — never
rounded to a neighbour, because they are discrete lens configurations and a
substitution would put the pattern at the wrong scale with nothing in the
archive to say so.

**`settle_s` is deliberately un-tuned.** How long a projector lens takes to
settle belongs to the column and its supply, not to this package; a constant
measured on one instrument would be a guess everywhere else that reads like a
measurement. Set it yourself, and it is recorded in the reply so a pattern
taken too soon can be identified afterwards. The default is `0.0` — right for
reading a value back, wrong if you acquire immediately after the change.

The camera length is **not restored** afterwards. Unlike spot size and
dispersion, which an acquisition changes incidentally and hands back, this is
usually the variable of the experiment.


---

## On-scope discovery — first contact with a new instrument

Before the JEOL path is trusted on hardware, a read-only checklist establishes
what the instrument actually reports — gun type, defocus units, pixel-size
accessor, frame orientation:

```cmd
set NIMBUS_ONSCOPE=1
python tests\test_instrument_discovery.py
```

It writes `nimbus_onscope_report.txt`. Checks that move the stage or acquire
are gated separately behind `NIMBUS_ONSCOPE_ACTIVE=1` and are skipped by
default, so first contact cannot disturb a live session. Without
`NIMBUS_ONSCOPE=1` the whole module skips, so a stray `pytest` on the
microscope PC does nothing.

Three further tools belong to this stage:

| Command | What it is for |
|---|---|
| `nimbus import-capture` | Replay a capture taken on the microscope PC through the real client, snapshot, sink and writer. **The only archiving path where nimbus cannot be installed on the microscope PC**, which is the case on the JEOL |
| `nimbus verify-targeting` | Check the beam lands where the image says it does, by parking it at known points and reading a detector. Establishes the beam↔image mapping rather than assuming it |
| `nimbus probe-currents` | Report which current readings the vendor API actually exposes on this instrument |

