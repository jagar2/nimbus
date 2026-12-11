# NIMBUS

**N**ext-gen **I**nfrastructure for **M**icroscopy and **B**uilt-in **U**nified
**S**olutions for **A**nalysis.

Multi-modal acquisition — HAADF, EDS, electron diffraction, tomography — for
Thermo Fisher and JEOL electron microscopes, which writes each acquisition as a
[NXem](https://fairmat-nfdi.github.io/nexus_definitions/classes/applications/NXem.html)
record **at the moment the measurement is made**.

**Original author:** Tara Mishra — t.mishra@fkf.mpg.de
**Core collaborators:** Cedric Lim, Alexander Pattison, Karen Bustillo,
Peter Ercius, Mary Scott

> **Read `SAFETY.md` before running anything on an instrument.** It lists the
> routines that require a scientist present, and the vendor calls this
> abstraction deliberately does not expose.

**New here?** [`QUICKSTART.md`](QUICKSTART.md) goes from a fresh clone to a run deposited in Dataerai, and its first steps need no microscope.

---

## Why write the record during the acquisition

An electron microscope is in a given state once. The magnification, dwell time,
detector configuration and probe settings that produced a particular image
exist physically for the duration of the exposure and are then gone. Software
run afterwards can only rearrange whatever the vendor file happened to retain.

So nimbus builds the conformant record inside the acquisition loop, with
ontology concept identifiers bound at write time. Two consequences run through
the whole package:

- **Vendor returns are untrusted.** Instrument interfaces report failure as
  ordinary data — a status dict, a string, a plausible number — rather than by
  raising. A return value that is ignored is an error that is ignored.
- **Absence is recorded, never filled.** A quantity the instrument cannot
  report is written as unavailable *with its reason*. A plausible default is
  worse than a gap, because nothing downstream can tell it was invented.

## Status

| | |
|---|---|
| Deployed at | three institutions, four instruments, two manufacturers, one codebase |
| Vendor interfaces | PyJEM + FEMTUS (JEOL), AutoScript and COM/TIA (Thermo Fisher) |
| Hardware-validated | HAADF, point EDS, EDS mapping, selected-area diffraction, and an unattended particle loop |
| Archives | validated against the reference NeXus validator |

Two of the three deployments run with no electronic lab notebook at all, and
produce the same archives. Depositing into one is the last step, not a
precondition.

---

## Install

On the **control PC** — the machine that runs experiments and writes archives:

```bash
pip install -e ".[dev,nxem]"
```

That is the one to use unless you know otherwise. `zarr` and `h5py` are **core
dependencies, not extras**: every experiment archives by default, so an install
that could not write NXem would fail on the first acquisition.

```bash
pip install -e ".[dev,analysis]"   # + drift correction and particle finding
pip install -e ".[dev,catalog]"    # + Kadi4Mat deposition
pip install -e ".[dev,dataerai]"   # + Dataerai's stored sign-in and large uploads through its daemon
```

Depositing into Dataerai needs no extra: nimbus speaks to its REST API with
Python's standard library. The `dataerai` extra adds what Dataerai's own
software gives: the sign-in `dataerai auth login` stores, in place of a token
in the environment, and large uploads through Dataerai's daemon. How to set
either catalogue up, and what an administrator of a Dataerai instance must
have done first, is in [`DEPLOYMENT.md`](DEPLOYMENT.md).

On a shared control PC a site can have each person deposit into Dataerai as
themselves (`NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1`, with the `dataerai`
extra, on Linux): `nimbus login username=<you> walltime=4h project=<name>`
signs the person in with Dataerai's own sign-in and records the project their
runs go into, and `nimbus logout` signs them out, as does a job scheduled for
the booking's end (`nimbus logout --expired`). An administrator finds the IDs
for the site's list of projects with `nimbus check-catalog --places` and
`nimbus check-catalog --places --project <project ID>`, after a login without
`project=` that is taken only while that list does not exist. A run is
deposited into the project its manifest records, whoever runs
`nimbus deposit <run>`; `nimbus deposit <run> --project <name>` says where a
run deposited before the switch belongs. It is off unless set;
[`DEPLOYMENT.md`](DEPLOYMENT.md) says how to set it up and what it does not
protect against.

`analysis` is for deciding *where to look* — cross-correlating tilts, detecting
blobs. Acquisition and archiving never need it.

**PyJEM is never a dependency and is never vendored.** The JEOL licence forbids
reproduction and bars the software from leaving the country of installation.
Tests import it optionally and skip when it is absent.

A `git pull` is usually enough afterwards: an editable install picks up source
changes, and the single `nimbus` console script dispatches subcommands from a
table at runtime, so even a new subcommand needs no reinstall.

**Site configuration, the microscope-PC install and server staging are in
[`DEPLOYMENT.md`](DEPLOYMENT.md).** Do that once per installation.

---

## A first archive

### 1. Start the server, on the microscope PC

```cmd
:: JEOL — --model declares the instrument, since PyJEM cannot report it
python -m nimbus.servers.jeol.server --model f200 --port 7002

:: Thermo Fisher
python -m nimbus.servers.tfs.themis_server --port 7001
```

The server imports nothing from the package beyond one module, so it runs on
the constrained Python that ships with a microscope PC. If the declared model
and the probed gun disagree it refuses to start, naming both — a mislabelled
session would otherwise write subtly wrong metadata into every archive.

### 2. Check the link before touching the beam

```bash
nimbus check-link --port 7002
```

Walks the layers — NIC, firewall, server responding, capabilities declared — so
a failure names one thing rather than "connection refused".

### 3. Say who is at the microscope

```bash
nimbus login
```

Shared instrument accounts tell the operating system nothing about who is
present, so `NXuser` is filled from this and from nothing else. Without it the
group is absent rather than guessed.

### 4. Acquire

```python
from nimbus.microscopes.jeol import F200Microscope
from nimbus.experiments.single_frame import run_single_frame

m = F200Microscope.connect()
try:
    r = run_single_frame(m, sample_id="fkf-magical-20260925-01",
                         dwell=3e-5, shape=(512, 512))
    print(r.archive)
finally:
    m.close()
```

That writes a chunked Zarr working store during the run and packages it into a
validated `.nxs` at the end, with a preview and a manifest beside it.

### 5. Check it before relying on it

```bash
nimbus check-archive <run directory>
```

Reports the software revision that produced each archive, the validator
findings, and how many fields were declared unavailable.

Two findings are expected and correct: a known defect in the released validator
(pynxtools #813, fixed upstream but unreleased), and `sample/preparation_date`
on a commercially obtained specimen, which has no preparation date to give. A
cleaner report would mean a fabricated value.

---

## Things worth knowing early

**Sample identifiers** are `<institute>-<material>-<yyyymmdd>-<nn>`, and they
are the join key between the run directory, the archive and any catalogue
record. The `<material>` must be registered first:

```bash
nimbus materials add <token> --elements Si Ge
```

The elements become `sample/atom_types`, which NXem requires — a material
registered without them produces archives that fail validation.

**Experiments are Python, not CLI.** A tilt series with drift correction, or a
particle loop that finds its own targets, has parameters and branching that a
flag cannot express. The CLI covers bring-up, single frames and the
diagnostics; anything real imports from `nimbus.experiments`.

**Tests need no hardware.**

```bash
pytest
```

`MockMicroscope` is the contract. Anything requiring a microscope PC, PyJEM,
COM or a live catalogue is skipped and says so.

---

## Where to go next

| | |
|---|---|
| [`QUICKSTART.md`](QUICKSTART.md) | The shortest path from a fresh clone to a run deposited in Dataerai, in the order you would take it |
| [`llm.md`](llm.md) | **The package map** — one row per subpackage, so start here for where something lives. Also the architecture, the data path, the four abstractions, and the invariants that must not be "simplified". Written for an agent reading the repo cold, and equally useful to a person |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Site configuration, the two-machine install, server staging, on-scope discovery |
| [`SAFETY.md`](SAFETY.md) | What needs a scientist present, and what is deliberately not exposed |
| [`demos/dataerai/`](demos/dataerai/README.md) | Two runnable mock demos of depositing into Dataerai (shared credential, personal sign-in), each with a transcript of a real run; no instance and no microscope needed |
| [`docs/`](docs/adr/0001-dataerai-catalogue-backend.md) | Why the Dataerai backend is built as it is ([ADR 0001](docs/adr/0001-dataerai-catalogue-backend.md)) and what it must do, statement by statement ([the requirement](docs/requirements/dataerai-catalogue-backend.md)) |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed between releases |

---

## Licence

NIMBUS is free software under the **GNU General Public License v3.0 only**.
See [`LICENSE`](LICENSE) for the full terms.

Copyright © 2026 Tara Mishra and the NIMBUS contributors.

The licence file is the FSF's verbatim text, which may not be modified, so the
copyright notice lives here rather than inside it.
