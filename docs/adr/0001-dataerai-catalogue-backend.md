# ADR 0001: A Dataerai backend behind the catalogue seam

## Status

Accepted, 2026-12-10, for the branch that adds the backend. One question is open and is not
nimbus's to answer: the licence of Dataerai's SDK (decision 3). The Dataerai project's owner
settles it before this work is proposed to the upstream project.

What the backend must do, statement by statement and with the test that holds each, is in
[`docs/requirements/dataerai-catalogue-backend.md`](../requirements/dataerai-catalogue-backend.md).
How a site sets it up is in [`DEPLOYMENT.md`](../../DEPLOYMENT.md#depositing-into-dataerai).

## Context

nimbus archives every run on disk and then deposits it into a catalogue through one seam: the
`CatalogBackend` protocol in `src/nimbus/catalog/backends/base.py`, with five operations
(`upsert`, `get`, `link`, `relations`, `attach`) and a contract suite,
`tests/test_catalog_contract.py`, that defines what a correct backend does. Until now the seam
had one real implementation, for Kadi4Mat, and an in-memory one for tests.

Dataerai is a second research-data catalogue. It differs from Kadi4Mat in ways that matter to
the seam:

- It assigns every record's ID itself. The seam's rule was that a record is found by the
  identifier nimbus gives it, never by the catalogue's own ID.
- Its record types are a closed list, which did not include electron microscopy.
- It stores some values differently from how they were sent: a string that is JSON text of an
  object or an array becomes that structure, a float of 1e16 or more reads back as an integer,
  and −0.0 as 0.0.
- It has a lock for a record's metadata (a write names the `updated_at` it read) and none for
  the description, type and tags.
- Its files are uploaded to an object store, at an address the instance hands out for a short
  time, or through Dataerai's own transfer daemon.
- Its REST API is public and documented. Its Python SDK and command-line tool are proprietary;
  nimbus is GPL-3.0-only.

A control PC at a microscope is usually one shared OS account, may not be a machine anyone can
install software onto freely, and must never lose an acquisition because a network service was
down. nimbus also holds that tests which pass against a wrong stand-in are worse than no tests,
so a backend has to be checkable against the real instance a site will use.

## Decision

### 1. A second backend behind the existing seam, not a fork of the Kadi path

`DataeraiCatalog` (`src/nimbus/catalog/backends/dataerai.py`) implements `CatalogBackend` and is
exported from `nimbus.catalog` beside `KadiCatalog` and `MemoryCatalog`.
`NIMBUS_CATALOG_BACKEND` chooses between `kadi` (the default, when unset) and `dataerai`; any
other value is refused rather than guessed (`src/nimbus/catalog/config.py`,
`backends.backend_for`). The contract suite gained an entry for the new backend and no assertion
of it was changed. The seam itself gained two neutral fields, `CatalogRecord.sample_id` and
`.experiment` (`src/nimbus/catalog/record.py`), which name no catalogue and which the Kadi
backend ignores. A Kadi deployment that sets nothing new sends what it sent before.

*Why:* the seam exists so that a catalogue is a class and not a code path. Everything above it
(`deposit_run`, `nimbus deposit`, the run's teardown) stays one implementation.

### 2. REST through the public API, with Python's standard library

Every request goes through `src/nimbus/catalog/backends/dataerai_http.py`, which uses
`http.client` and nothing else. `[project].dependencies` in `pyproject.toml` is unchanged, so
depositing into Dataerai needs no extra.

*Why:* the core must install on a control PC with five dependencies, and the choices an HTTP
library makes by default (following redirects, reading proxy settings and certificate variables
from the environment, reusing connections) are exactly the ones decision 9 needs to make itself.

### 3. The proprietary SDK only as an optional extra, for two things

The extra `dataerai` (`pip install 'nimbus[dataerai]'`) names Dataerai's SDK and command-line
tool. nimbus uses them for two things and nothing else: finding the sign-in that
`dataerai auth login` stored (`backends/dataerai_signin.py`), and uploading a large file through
Dataerai's daemon (`backends/dataerai_daemon.py`). The SDK is imported only at the moment one of
the two is needed, never when nimbus or the backend is imported. nimbus never hands its own
token to the SDK or the daemon.

**Open:** nimbus is GPL-3.0-only and the SDK is proprietary today. Calling a public REST API
raises no licence question; importing a proprietary library from GPL code does. The Dataerai
project's owner chose this use knowing that, and the licence change or grant is theirs to make
before upstreaming. Until then the extra is optional, and everything in decisions 1, 2 and 4 to
10 works without it.

### 4. Dataerai assigns the record's ID; nimbus's identifier is kept and found again

nimbus sends no ID of its own choosing. Its identifier becomes the asset's title and alias and
the metadata string `nimbus_identifier` (`backends/dataerai_record.py`). One exact lookup by
title across the project serves every operation; it is believed only where it returns what was
asked for. Several assets of one identifier are refused and named, never chosen between; an
asset in Trash is not looked for, and its identifier is deposited afresh; an asset a person made
by hand with that title can be linked to and is never written to.

*Why:* the Dataerai project's owner decided that Dataerai keeps control of its IDs and stores
nimbus's identifier as metadata. The lookup is then the mapping, and nimbus keeps no local table
that could drift from the catalogue.

### 5. One asset per run, in a collection named after the sample

A site names one project and one **parent** collection. Each sample's runs go in a child
collection titled with the sample's ID, found or made by one atomic call at that sample's first
deposit; a record with no sample goes in the parent. An asset that exists is never moved or
renamed.

### 6. The record type follows the experiment, with a fallback

Dataerai's list of types is closed, and the Dataerai project is adding nine for electron
microscopy. `EXPERIMENT_TYPES` in `backends/dataerai_record.py` is the table:

| Experiment that made the run | Dataerai record type |
|---|---|
| `single_frame` | `stem_imaging` |
| `eds_map`, `point_eds` | `eds` |
| `saed` | `electron_diffraction` |
| `tilt_series`, `tracked_tilt_series` | `electron_tomography` |
| `particle_loop` | `electron_microscopy` |
| none, or any other | `experiment` |

A type other than `experiment` is written as itself where Dataerai has it and as `dataset`
otherwise. Where an instance refuses one of the nine, the write is sent once more with
`measurement`, a warning says so, the record's own type stays in its metadata, and a later
deposit writes the finer type once the instance has it. *Why:* no deposit should be lost to the
version of an instance, and a guessed type is worse than a general one.

### 7. Metadata is written under Dataerai's lock, and compared after writing

A record written again replaces the asset's metadata whole, naming the `updated_at` it read; a
conflict is read again and retried, at most three writes in one operation. Description, type and
tags go by a separate request that Dataerai does not lock. After every write nimbus compares
what the instance holds with what it sent, allows exactly the alterations listed under Context,
and fails naming the keys on any other difference.

### 8. Uploads by presigned `PUT`, believed only when the checksum is listed

A file is hashed, declared with its size and SHA-256 on the asset's current content version
(which keeps the record's other files), sent to the address the instance gives with none of
nimbus's credentials, completed, and then read back: only when the content lists the file with
the size and checksum declared is it recorded on the record. An unchanged file is not sent
again. An upload left unfinished by another process is removed only where nimbus can show it is
dead. A file at or above `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` goes through the daemon
where the extra is installed and the daemon is signed in to the same instance as the same user;
otherwise by `PUT`, with a warning.

### 9. The connection is safe by construction

The token goes in one header to one host, the one configured. TLS is verified against the system
trust store or `NIMBUS_CATALOG_CA_BUNDLE`, and `NIMBUS_CATALOG_INSECURE` is refused for this
backend. A redirect is reported, never followed. No proxy, cookie or reused connection is used.
Every wait, answer and operation is bounded by `NIMBUS_CATALOG_DATAERAI_TIMEOUT_S`; retries are
at most four; answers, listings and request bodies have fixed size limits. Anything the instance
says is shown only after it has been searched for the token, in any letter case and for any run
of twelve of its characters (`config.shown`), so redaction does not depend on which field the
instance chose to repeat it in.

### 10. A deposit never fails or loses an acquisition

The archive is on disk before a deposit begins. `deposit_run` (`src/nimbus/runs/storage.py`)
catches every failure, a wrong configuration included, returns it, and records it in the run's
manifest; where the record had already been made, its identifier is recorded beside the error.
The run warns and names the command that redoes it, `nimbus deposit <run directory>`, which is
safe to repeat: run again where nothing changed, it sends only reads. A deposit is never
rerouted to the other catalogue.

### 11. Personal sign-in is an opt-in mode

By default one credential and one place serve the control PC. With
`NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1` (`backends/dataerai_personal.py`,
`src/nimbus/tools/login.py`, `src/nimbus/metadata/operator.py`, `src/nimbus/runs/placement.py`):

- each person signs in to Dataerai as themselves at `nimbus login`, through Dataerai's own
  command, into a store of their own under `~/.nimbus/dataerai/` and never the OS keyring;
- the project is picked for the session from a list the site writes
  (`NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE`), and the run's manifest records it;
- each nimbus user is bound to one Dataerai account the first time they sign in, and a sign-in
  that is another account's is refused, naming both, with nothing sent; every token is shown to
  be the bound account's before it is used for anything else;
- a run already deposited in one place is not deposited in a second, in either mode; the one way
  to say where an older run belongs is `nimbus deposit <run directory> --project <name>`;
- the person is signed out at `nimbus logout`, at the booking's end (a job scheduled with
  `systemd-run --user` that runs `nimbus logout --expired`), and when someone else logs in.

In this mode the shared credential and the PC-wide project and collection variables are refused
by name, not ignored.

**What it does not protect against.** Everyone at the PC is the same OS user, so a person at the
keyboard can read another's stored sign-in while it is there and can edit the user list that
holds the bindings. Signing out removes the sign-in from the PC and revokes nothing on the
server. The mode is refused on anything but Linux, where Dataerai's tools keep a sign-in in a
file; elsewhere they keep it in the OS account's keychain, which is shared.

## Consequences

**Gained.** A site chooses its catalogue with one variable. The backend can be checked against a
real instance with the backend's own code (`nimbus check-catalog`, then `--write`) before it is
trusted. Deposits are repeatable, bounded in time and memory, and attributable to a person where
a site wants that.

**Costs, accepted.**

- nimbus maintains its own HTTP layer and a set of stand-ins for Dataerai in `tests/`. A
  stand-in is only as right as the measurements it was built from; `tests/test_dataerai_live.py`
  and `nimbus check-catalog --write` are the correction, and neither runs unless a person points
  it at an instance.
- Identity rests on the asset's title. An asset a person renames is no longer found and the run
  is deposited afresh; an asset restored from Trash beside a newer one makes two, and every
  operation then refuses until a person renames or removes one. Uniqueness across collections
  rests on nimbus's lookups before and after a create, not on a key in Dataerai's database.
- Description, type and tags are last-write-wins.
- The record's metadata holds the absolute path each file was uploaded from, readable by anyone
  who can read the record.
- Without the extra and a usable daemon, a file of any size goes by one `PUT`, which the storage
  may refuse for its size.
- The extra pins the SDK and the tool below the next minor version of each, since nimbus calls
  interfaces it measured in those versions.
- Personal sign-in is the largest single part of the backend, depends on systemd for the timed
  sign-out, and is Linux only.

**Known limits.** A request body, and so a record's metadata, is at most 2,621,440 bytes. Links
past a record's 500th outgoing one cannot be read back. Quota is the instance's, and Trash does
not free it. The check with `--write` leaves a collection `nimbus-selfcheck` under the parent
and two records in Trash. An instance without the electron-microscopy types shows runs as
`measurement` until it gains them. The real device flow, a large upload through the real daemon,
and the timer at a real booking's end have been exercised only against stand-ins; the
requirements document lists these.

## Alternatives considered

**A client built on the SDK alone.** Rejected. Depositing would then need proprietary software
on every control PC, the licence question of decision 3 would cover the whole backend rather
than an optional part, and the connection rules of decision 9 would be whatever the SDK does.

**A new required HTTP dependency.** Rejected. The package's required dependencies are few on
purpose, and a general HTTP library's defaults (redirects followed, proxies and certificate
variables read from the environment) would each have to be switched off and kept off.

**IDs assigned by nimbus.** Rejected by the Dataerai project's owner: Dataerai keeps control of
its IDs. nimbus keeps no local table from identifier to Dataerai ID either, since it would be a
second source of truth on a PC that may be reinstalled. The price is the title-based identity
described under Consequences.

**A shared credential only.** Kept as the default, and not enough alone: Dataerai cannot then
say who deposited, one person's access cannot be withdrawn without everyone's, and two projects
cannot share a control PC.

**A separate OS account for each person.** Rejected as something nimbus cannot require.
Instrument control PCs are commonly run under one account, and nimbus already records who is at
the microscope with its own `nimbus login`. Per-person stores under that login give attribution
and separate projects, without the protection between users that only separate OS accounts would
give; decision 11 says what that leaves unprotected.
