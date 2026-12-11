# Requirement: a Dataerai backend for the catalogue seam

This is what the Dataerai backend must do, as behaviour that can be observed from outside: by
the `nimbus` command, by the names `nimbus.catalog` exports, by the files of a run directory,
and by the HTTP requests an instance receives. Each statement says where it is verified. Why the
backend is shaped this way is in [ADR 0001](../adr/0001-dataerai-catalogue-backend.md); how a
site sets it up is in [`DEPLOYMENT.md`](../../DEPLOYMENT.md#depositing-into-dataerai), and the
shortest path through it in [`QUICKSTART.md`](../../QUICKSTART.md).

## Purpose and scope

nimbus can deposit a run into a Dataerai instance through its existing catalogue seam, as it
deposits into Kadi4Mat. A site chooses the backend and names the instance, the project and the
parent collection in the environment; signs in with a token, with Dataerai's own stored sign-in,
or person by person; checks the instance with `nimbus check-catalog`; and from then on a
finished run deposits itself, and `nimbus deposit` redoes a deposit that failed.

The backend is `DataeraiCatalog`, exported from `nimbus.catalog` beside `KadiCatalog` and
`MemoryCatalog`. It writes and reads records over Dataerai's documented REST API with Python's
standard library. With the optional `dataerai` extra it may use Dataerai's SDK and local daemon
for two things: a stored sign-in, and the upload of a large file.

Words used below. **The instance** is the Dataerai server a site configured. **The storage** is
the object store an upload's address points at. **The lookup** of an identifier is one
`GET /api/assets/` by owning project and exact title. **Fails** means: a backend method raises;
a command exits non-zero with a message and not a traceback; `deposit_run` raises nothing and
returns the error for the manifest. **Shown** means in any output, warning, log record,
exception text, manifest or other file nimbus writes.

## Out of scope

- Any change inside Dataerai. The electron-microscopy record types (R-30) are the Dataerai
  project's own to add.
- Dataerai's MCP server, and any use of its SDK, command or daemon beyond the stored sign-in,
  the sign-in and sign-out nimbus runs for a person (R-51, R-59), and the upload of a file.
- A sign-in flow of nimbus's own. nimbus runs Dataerai's command and never opens, copies or
  stores a credential file itself.
- Using the storage credentials that come with a transfer.
- Copying a referenced payload to an object store, or deriving its address from
  `NIMBUS_CATALOG_EXTERNAL_BASE_URI`, which is read and used by neither backend.
- Deleting, restoring or purging anything in Dataerai, other than the check moving its own two
  records to Trash (R-9) and the removal of a dead unfinished upload (R-49).
- Moving or renaming an asset or a collection.
- Reading Dataerai content back into nimbus, and searching Dataerai.
- Any change to what the Kadi backend does.
- The licence of Dataerai's SDK, which is the Dataerai project's owner's to settle (see the
  ADR).

## What a site sets

| Variable | Meaning | Default |
|---|---|---|
| `NIMBUS_CATALOG_BACKEND` | `kadi` or `dataerai`, written exactly. Any other value is refused | `kadi`, when unset or empty |
| `NIMBUS_CATALOG_HOST` | The instance, as `https://<server>` and nothing more. Plain `http://` only to this machine | none; unset means no catalogue |
| `NIMBUS_CATALOG_PAT` | The access token. Read on use, never stored. For Dataerai it may be unset where the extra is installed and `dataerai auth login` stored a sign-in for this host. Refused with personal sign-in on | none |
| `NIMBUS_CATALOG_CA_BUNDLE` | A CA file that replaces the system trust store; read by both backends | the system trust store |
| `NIMBUS_CATALOG_INSECURE` | `1` turns TLS verification off for Kadi. The Dataerai backend refuses it | unset |
| `NIMBUS_CATALOG_EXTERNAL_BASE_URI` | Read, and used by neither backend | none |
| `NIMBUS_CATALOG_DATAERAI_PROJECT` | UUID of the project that owns the records. Refused with personal sign-in on | none; required otherwise |
| `NIMBUS_CATALOG_DATAERAI_COLLECTION` | UUID of the **parent** collection in that project. Refused with personal sign-in on | none; required otherwise |
| `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` | Dataerai: a payload at or above this many bytes is referenced, not uploaded. A whole number above 0. Kadi checks the value and applies no threshold | none: every payload is uploaded |
| `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` | A file at or above this many bytes goes through Dataerai's daemon, where it can be used. A whole number from 0 to 1099511627776 | 1073741824 (1 GiB) |
| `NIMBUS_CATALOG_DATAERAI_TIMEOUT_S` | The longest single wait for the instance or the storage, 1 to 300 seconds | 30 |
| `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN` | `1` turns personal sign-in on. Unset, empty or `0` is off; any other value is refused. Linux only | off |
| `NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE` | With personal sign-in: the site's list of projects, a JSON file | `dataerai-projects.json` beside the user list (`NIMBUS_USERS_FILE`) |

Dataerai's own variables matter in two places. Where the stored sign-in is used,
`DATAERAI_TOKEN` or `DATAERAI_SERVER` set without the other is refused, since the SDK would pair
a token with a server it was not made for. With personal sign-in on, `DATAERAI_TOKEN`,
`DATAERAI_CREDENTIALS_JSON` and `DATAERAI_CREDENTIALS_JSON_FILE` are each refused by name.

A UUID may be given in either letter case; nimbus uses it in lower case.

## Requirements

Unless a statement names another file, it is verified by `tests/acceptance/test_ac_0001.py`,
which drives nimbus from outside against a local stand-in for the instance and the storage, and
by the unit tests in `tests/test_dataerai.py`. "Probe *n*" is a numbered finding of
`nimbus check-catalog --write`, which tries the same behaviour against a real instance with the
backend's own code.

### Configuring and checking

**R-1.** With the backend unset or `kadi`, nimbus sends only Kadi's API requests: a Kadi
deployment that sets nothing new behaves as it did, and Kadi's own check is unchanged. Also
`tests/test_catalog.py`, `tests/test_catalog_contract.py`.

**R-2.** With `NIMBUS_CATALOG_HOST` unset there is no catalogue: `nimbus deposit` and
`nimbus check-catalog` exit 2 saying so, a run archives without depositing, and no connection is
opened.

**R-3.** A backend name other than the two is refused, never guessed: `nimbus check-catalog`
exits 2, `nimbus deposit` exits 1 printing `FAILED:`, and nothing is sent. The message names the
variable and the two values allowed.

**R-4.** A Dataerai configuration is checked whole before anything is sent: a missing or
malformed project or collection, a host with a user, password, path, query or fragment, plain
`http` to another machine, `NIMBUS_CATALOG_INSECURE=1`, or a threshold or timeout out of range.
Each refusal names the variable at fault and never repeats its value, since a person may have
pasted a secret into it. A configuration built in code is held to the same rules.
`nimbus check-catalog --places` needs neither the project nor the collection.

**R-5.** The token is `NIMBUS_CATALOG_PAT` where set, and the SDK is then not imported. Unset,
it is Dataerai's stored sign-in, used only where that sign-in was made for the same scheme,
server and port as the host; a sign-in for another server is refused naming both, and nothing is
sent. With neither, the message names the variable and the command `dataerai auth login` with
`--server`. The stored token is asked for at each operation and kept no longer.

**R-6.** `nimbus check-catalog` sends only reads, and prints the host, the names of the project
and the parent collection, where the token came from, that each sample's runs go in a collection
of its name under the parent, and which way a large file will go from this PC. It exits 1 naming
what is wrong: a refused or expired token, a project or collection not found or not visible, a
collection another project owns, the instance's terms not accepted.

**R-7.** `nimbus check-catalog --places` lists the projects the token can see and, once the
project is set, its collections, each with the collection it lies in; with the parent set it
marks the parent and counts the collections under it. It sends only reads.

**R-8.** `nimbus check-catalog --write` prints numbered findings, each `OK` or `FAILED` with
what was sent and what came back, and ends with `Every assumption held` (exit 0) or a line
containing `did NOT hold` (exit 1). A probe that fails does not stop the others. The findings
are: (1) a create with no ID of nimbus's choosing lands where asked, is found once, and repeated
is the same asset; (2) the sample's collection is made once; (3) the metadata lock holds and a
replace replaces the whole document; (4) values, units and concept IRIs, nulls and texts come
back unchanged; (5) the instance alters what is listed in R-24 and no more; (6) a relation reads
back by its name, once; (7) a small file uploads, verified, a second keeps the first and the
first is not sent again; (8) tags read back, and which record type a run will be written with;
(9) with the extra and a usable daemon, a small file goes through the daemon, keeping the
record's other files.

**R-9.** The check with `--write` writes only to two records titled
`nimbus-selfcheck-<UTC time>` and that with `-b`, in a collection `nimbus-selfcheck` under the
parent. It moves both to Dataerai's Trash at its end and says they hold quota there until
deleted; `--keep` leaves and names them. The collection is left for the next check.

**R-10.** Where the token or the deployment lacks something, the check with `--write` says what
and who must act: a token that may read and not write; a project with no storage allocation; a
storage address this PC cannot reach; a user who may not add a collection under the parent; a
user who may write records and not upload content.

**R-11.** The required dependencies of the package do not grow. Only the extra `dataerai` names
Dataerai's software, and after importing `nimbus.catalog` and constructing the backend the SDK
is not imported, no connection is open, no process started and no token needed.

**R-12.** The test suite cannot reach a configured instance, a stored sign-in or a daemon:
`tests/conftest.py` clears every catalogue variable and every one of Dataerai's before each
test.

### Connection safety

**R-13.** The token goes in `Authorization: Bearer`, once, to the configured host only. It is in
no URL, body, file or message, is never sent to the storage, and is never given to the SDK or
the daemon. The same holds for the storage credentials and the signature in a transfer's answer,
which nimbus neither uses nor shows. Also `tests/test_dataerai_upload.py`.

**R-14.** No secret is shown however the instance hands it back: in a body at any depth, a
header's value or name, a status line, in another letter case, split by control or invisible
characters, or as any run of twelve of its characters. At most 300 characters of the instance's
text are in one message, with no control character, and a character the output cannot encode is
replaced, never a traceback. Also `tests/test_dataerai_review.py`.

**R-15.** TLS is verified against the system trust store, or against `NIMBUS_CATALOG_CA_BUNDLE`
alone where set. A certificate that cannot be verified exits 1 naming that variable, and the
request is not sent.

**R-16.** A redirect is reported and never followed, from the instance or from the storage. No
proxy and no cookie is used.

**R-17.** A request is tried at most four times: on a connection that failed before an answer
began, and on 429, 502, 503 and 504, waiting at least 0.5 s, 1 s and 2 s. A `Retry-After` of up
to 60 s is honoured; one that asks more, or more than the operation has left, fails at once; one
that cannot be read changes nothing. An answer that began and then stopped is not asked for
again. A request that makes something new each time it arrives is not sent a second time once it
may have arrived.

**R-18.** Every wait is bounded. With `T` the configured timeout: a connection and each wait for
bytes by `T`; one whole answer by 4 × `T`, however slowly and however framed it comes; one
operation (a backend method, a listing, a step of the check) by 10 × `T`, its waits included,
the bytes of a file on their way aside.

**R-19.** The instance does not choose what an answer costs. An answer must be strict JSON of at
most 8 MiB and a million values, whole as announced; a listing is read in pages of at most 100
items, at most 100 pages and 10,000 items; a page that holds more than was asked, does not say
once whether more follow, repeats a cursor or adds nothing new is refused. A listing that was
cut is printed as far as read and said to be cut. Peak memory stays under 384 MiB whatever is
answered.

**R-20.** What the instance answers is untrusted. Only a 404 with a JSON body means absent. An
ID goes into a path only where it is a UUID, in lower case; no path holds a `.` or `..` part. An
answer of the wrong shape is a failure that says so, in the instance's own words where it gave
any.

**R-21.** No request body is larger than 2,621,440 bytes, the most the instance takes: a larger
one is refused before it is sent, naming the size and the limit.

### Records

**R-22.** A record is one asset of the project. Dataerai assigns its ID, and nimbus sends none.
The identifier is the asset's title and alias and the metadata string `nimbus_identifier`; the
record's title is the asset's description; its extras are the metadata, each dotted key nested
by its dots. Metadata keys that begin `nimbus_` are the backend's own, and a record's extras may
not use them. Probe 1. Also `tests/test_dataerai_record.py`.

**R-23.** A record with a sample goes in the child collection of the parent titled with the
sample's ID, found or made by one find-or-create call, once however often and from however many
places it is asked for; a record with no sample goes in the parent. A token that may not add a
collection there fails naming `NIMBUS_CATALOG_DATAERAI_COLLECTION`, and the record is put
nowhere else. Probe 2.

**R-24.** A round trip keeps every key, value, unit and concept IRI, a null included. Exactly
three alterations by the instance are accepted and read back as the instance gives them: a
string that is JSON text of an object or an array becomes that structure; a float of magnitude
1e16 or more becomes an integer of the same value; −0.0 becomes 0.0. Any other difference
between what was sent and what the instance holds fails, naming up to ten keys. A string holding
U+0000 or a lone surrogate is written with U+FFFD in its place, and a warning names the keys
changed. Probes 4 and 5.

**R-25.** A record the conventions cannot carry is refused before anything is sent: an
identifier outside nimbus's policy, an invalid sample ID, an empty or clashing dotted key, a key
that begins `nimbus_`, a value that is `NaN`, an infinity or bytes.

**R-26.** `get` resolves nothing by Dataerai's own ID. A value that is not a nimbus identifier
returns `None` and sends nothing; an identifier with no asset returns `None` after the lookup
alone.

**R-27.** The lookup is believed only where it is what was asked for: the right title, a UUID
for an ID, the right owner, and a `nimbus_identifier` that is either absent or equal. Anything
else fails saying which.

**R-28.** The seam carries a record's sample and experiment (`CatalogRecord.sample_id`,
`.experiment`) and learns nothing of Dataerai: `src/nimbus/catalog/record.py` imports no
backend, and a Kadi deposit sends the same bytes with the fields set or not.
`tests/test_catalog.py`.

### Record types

**R-29.** A record of type `experiment` is written with the type its experiment gives:
`single_frame` → `stem_imaging`; `eds_map` and `point_eds` → `eds`; `saed` →
`electron_diffraction`; `tilt_series` and `tracked_tilt_series` → `electron_tomography`;
`particle_loop` → `electron_microscopy`; none or any other → `experiment`. Any other type is
written as itself where Dataerai has it and as `dataset` otherwise. `get` returns the type as it
was written to nimbus. `tests/test_dataerai_record.py`.

**R-30.** Where an instance refuses one of the nine electron-microscopy types by a 400 that
names `record_type`, the write is sent once more with `measurement`, and a warning says the
instance does not have those types. A later deposit writes the finer type once the instance has
it. Any other 400 is not sent again. Probe 8 reports which applies.

### Writing again under the lock

**R-31.** A second upsert replaces and does not accumulate: the metadata by one `merge-metadata`
in replace mode with `expected_updated_at` the stamp as read, character for character; then
description, type and tags by one `PATCH`, which carries no metadata and never the title. The
asset stays in its collection. Repeating an upsert of a record the instance already holds sends
only reads. Probe 3.

**R-32.** A conflict (409) on the metadata is read again and written over what the asset holds
now, keeping the payload entries on it; at most three such writes are sent in one operation, and
then the upsert fails saying the asset keeps changing. A failure between the metadata and the
`PATCH` fails saying so, and repeating the upsert finishes the work.

**R-33.** Tags follow the record and keep what people added in Dataerai; a tag the instance
normalised is not a difference.

**R-34.** A create that the instance answers by handing back an asset it already held wrote
nothing, so the differences are then written as in R-31.

### One identifier, one asset

**R-35.** Two creates of one identifier in one collection at the same moment end as one asset,
and both upserts succeed. A create whose answer is lost is safe to send again, and leaves one
asset.

**R-36.** Several assets of one identifier are refused by every operation, naming the identifier
and the assets' IDs and saying a person must rename or remove one. The lookup is made again
after every create, so two creates in two collections are both refused. Nothing is deleted.

**R-37.** An asset in Trash is not looked for; its identifier is deposited afresh. nimbus sends
nothing to a trash, restore or purge path.

**R-38.** An asset nimbus did not write (it has the title and no `nimbus_identifier`) is found
by `get` and may be the target of a link. `upsert` and `attach` refuse to write to it, naming
it.

### Links

**R-39.** A link is one outgoing relationship of the source's asset whose type is the relation's
text, verbatim. Linking twice makes one edge. `relations` returns the outgoing edges only. Probe
6.

**R-40.** A link that cannot be made fails naming both identifiers: an end that does not exist,
an empty or over-long relation, a source equal to its target.

**R-41.** A record's links are made with it. A target that is not yet one record of the project
warns and does not cost the deposit.

**R-42.** `relations` believes a target only where the lookup of its title gives that same
asset; other edges are left out with a warning. Where Dataerai cut the listing (at 500 edges)
and outgoing edges may lie past the cut, a warning says so.

### Uploads

**R-43.** A file is uploaded through a transfer: hashed; declared with its size and `sha256:`
checksum, on the current available content version where there is one, so that version's other
files are kept; sent by `PUT` to the address given, with the file's exact bytes and no
credential of nimbus's, streamed and never held whole in memory; completed; and believed only
when the asset's current content is the version declared, available, and lists the file with
that size and checksum. Nothing is sent to an address after its transfer is completed or
aborted. Probe 7. `tests/test_dataerai_upload.py`.

**R-44.** Every upload is then recorded on the record under the metadata lock, as an entry of
`nimbus_payloads` (file name, size, SHA-256, the checksum the content lists, and the absolute
path it was read from). A file the content already lists unchanged is not uploaded again. An
attachment never creates the record it names.

**R-45.** A failed upload is reported for what it is (the storage's status, a refused
completion, quota, a file the storage refuses for its size) and its transfer is aborted, so no
version nimbus made is left unfinished. The storage's address is untrusted: one that is not a
usable address is refused before a byte is sent.

**R-46.** A payload is referenced and not uploaded only where a site set
`NIMBUS_CATALOG_UPLOAD_MAX_BYTES` and the file is at or above it. The reference is an entry of
`nimbus_external_payloads` (its absolute path as URI, size and SHA-256), written under the lock,
and an upsert keeps it.

**R-47.** A file at or above `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` goes through Dataerai's
daemon where the extra is installed, the daemon can be reached or started, and it is signed in
to the configured host as the token's user. The record's other files are sent again with it,
each checked against its recorded size and SHA-256 first, since a daemon upload keeps only what
it is given. Probe 9. `tests/test_dataerai_daemon.py`.

**R-48.** Where the daemon cannot be used, the file goes by `PUT` whatever its size and a
warning says why (without the extra there is nothing to warn of). Once a daemon upload has been
asked for it is never sent another way: a failure or a stall is cancelled through the daemon and
reported. `tests/test_dataerai_daemon.py`.

### Unfinished uploads

**R-49.** A content version left unfinished blocks the record's next upload. nimbus removes one
only where it can show it is dead: declared with a `sha256:` checksum on every file, as nimbus
declares, and created more than 3,600 s ago by the instance's own clock; or listed by the local
daemon as a paused or failed transfer of a file about to be sent. Any other is left alone, and
the attach fails naming the version, its age and, where it will be, when it can be cleared. An
available version is never removed.

**R-50.** The backend passes the contract suite as the suite is written, and the stand-in behind
that entry alters what Dataerai alters. `tests/test_catalog_contract.py`,
`tests/test_fake_dataerai.py`.

### Personal sign-in

Off unless `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1`, and off nothing below applies. Verified
by `tests/test_personal_signin.py` (each piece alone), `tests/test_personal_signin_e2e.py` (the
commands in child processes against stand-ins for the instance, Dataerai's command and SDK, and
`systemd-run`) and `tests/test_operator.py` (the user list).

**R-51.** `nimbus login username=<you> walltime=<w> project=<name>` runs Dataerai's own
`dataerai auth login --server <host>` for the person: the device flow, or with `signin=pat` a
personal access token read from the terminal or standard input, never an argument or a variable.
The sign-in is kept in a store of the person's own under `~/.nimbus/dataerai/`, a folder only
this OS user can enter, and never in the OS keyring.

**R-52.** The project is one of the site's list, a JSON file of names, each with exactly a
`project` and a `collection` UUID. The file is validated whole. A project not in the list starts
no session.

**R-53.** After signing in, nimbus asks the instance whose the sign-in is. The first time, it
shows the account and asks the person to type `yes`, and from then on that nimbus user is bound
to that Dataerai account at that host. One Dataerai account is bound to one nimbus user.
`nimbus login unbind=<username>` removes a binding.

**R-54.** A sign-in that is another account's than the bound one is refused wherever it is met
(at login, at a deposit, in `nimbus check-catalog`): the message names both accounts, nothing
else is sent with it, and it is signed out of the PC. Every token's first request is
`GET /api/me/`.

**R-55.** A deposit goes with the logged-in person's sign-in, from their store and nowhere else,
into the project of the run. With nobody logged in, an ended session or no valid sign-in,
nothing is sent, the run is archived, and its manifest says why.

**R-56.** The shared credentials and places are refused by name, not ignored:
`NIMBUS_CATALOG_PAT`, Dataerai's own credential variables, `NIMBUS_CATALOG_DATAERAI_PROJECT` and
`NIMBUS_CATALOG_DATAERAI_COLLECTION`.

**R-57.** A run's manifest records who acquired it (`acquired_by`) and the place (`dataerai`:
host, project name, project and parent collection). After a deposit it records who deposited and
where. The asset's metadata records depositor and acquirer under `nimbus_deposit`.

**R-58.** A run already deposited in one place is never deposited in a second by
`nimbus deposit`, in either mode. The manifest's place is used whoever runs the command. A
manifest that names a place other than the PC-wide one is refused with the mode off. A manifest
that was deposited before and names no place is refused with the mode on until a person says
where it belongs, once, with `nimbus deposit <run directory> --project <name>`; `--project` is
refused where the manifest already names another place.

**R-59.** The person is signed out of Dataerai on the PC by `nimbus logout`, by another person's
login, and at the booking's end by a job scheduled with `systemd-run --user` that runs
`nimbus logout --expired`. Where the job cannot be scheduled the login says
`sign-out → NOT scheduled`, and the next nimbus command signs out first. An ended session's
sign-in is never used. `nimbus logout` exits 1 saying `NOT signed out of Dataerai` where a
sign-in could not be removed, and no login is taken until it is gone.

**R-60.** A login that fails, is refused or is interrupted leaves no sign-in of its own behind.
A login that extends a live session reuses that person's stored sign-in; where the instance
cannot be asked whose it is, the login is refused saying `The booking was not extended`, and
nothing is changed.

**R-61.** The mode is refused on any system but Linux, and no token is printed by any command.

### Failure behaviour

**R-62.** A finished run deposits itself: after `run_single_frame` returns, the instance holds
the run's asset in its sample's collection, typed by its experiment, with the archive and the
preview, and the manifest's `deposit` names the record with a null error.
`nimbus deposit <run directory>` does the same for a run on disk, printing
`deposited as <identifier>`, and run again where nothing changed sends only reads.

**R-63.** A failure of the catalogue never costs an acquisition. With the instance unreachable,
hung, answering 500 or 401, the storage refusing, the collection forbidden, two assets of the
identifier, or the configuration wrong, the run completes as it does with no catalogue; the
archive is unchanged; the manifest says `complete` with a `deposit.error`; a warning names
`nimbus deposit` and the directory; and once the fault is gone that command deposits the run and
clears the error.

**R-64.** Where a deposit into Dataerai made the record and then failed (at an upload, a link,
or the lookup after the create), the manifest's `deposit` names the record's identifier beside
the error, in either mode, and with personal sign-in on the place as well. A failure before any
record was made records a null identifier. A deposit that is interrupted is still interrupted,
and what it had made is recorded first.

**R-65.** A deposit with `dataerai` chosen is never sent to Kadi instead, and no secret reaches
the manifest or any output of a deposit.

**R-66.** The manifest is replaced by a rename, so a crash leaves the old one or the new one. A
resumed run keeps the place and the acquirer its manifest named.
`tests/test_personal_signin.py`.

### Documentation and demos

**R-67.** `DEPLOYMENT.md` has a row for every catalogue variable with its default and a part on
Dataerai in the order a site works: what an administrator of the instance must have done,
signing in, the daemon, finding the project and the parent, checking, depositing, and the
limits. `tests/test_catalog_docs.py` holds its numbers to the source.

**R-68.** `README.md`, `llm.md` and `CHANGELOG.md` name the second backend, and none says that
Kadi is the only one or that a backend must choose a record's ID.

**R-69.** [`QUICKSTART.md`](../../QUICKSTART.md) and
[`demos/dataerai/`](../../demos/dataerai/README.md) name only variables, subcommands and options
that exist, and the two demos run the real commands against the stand-ins and still show what
their transcripts say. `tests/test_quickstart.py`, `tests/test_dataerai_demos.py`.

**R-70.** This document and the ADR are held the same way: every variable, subcommand, option,
file and link they name exists. `tests/test_dataerai_documents.py`.

## Differences from the original requirement

The requirement this document condenses was written before the code and revised as an instance
was measured. Where the two ended apart, the statements above say what the code does:

- **A failed deposit may name the record.** The original said a failed deposit always records a
  null identifier. The code records the identifier beside the error where the record had already
  been made (R-64). Otherwise, once a site turned personal sign-in on, such a run could have
  been deposited a second time, into another project.
- **Personal sign-in was added.** The original put signing a person in out of scope, and had one
  credential and one place for a control PC. R-51 to R-61 are new, with the two variables that
  go with them and the `nimbus_deposit` metadata key.
- **OpenSSL's certificate variables do not widen trust.** The original accepted that
  `SSL_CERT_FILE` and `SSL_CERT_DIR` would. The backend builds its own TLS context and reads
  neither; the CA bundle is the one way (R-15).
- **Some requests are never repeated.** The original retried any request on a connection that
  gave no byte. The declaration of an upload and the request for its transfer make something new
  at each arrival, so neither is sent again once it may have arrived (R-17); the version it may
  have made is removed first.
- **A `PUT` to the storage may be tried again** before its transfer is completed, under the same
  limit of four tries, and only while the failed tries have sent 1 GiB or less between them. The
  original spoke of one `PUT`.
- **The size threshold applies to Dataerai only.** The original described
  `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` for both backends. Kadi validates the value and uploads
  every payload as before (R-46).
- **Two bounds were added.** An answer may hold at most a million values, and a `Retry-After` of
  more than nine digits counts as one that cannot be read.

## Not verified against a real instance

Apart from `tests/test_dataerai_live.py`, no test named above reaches a real instance. They run
against stand-ins: a local server that answers as Dataerai's API is documented and as a
development instance was measured to answer in December 2026, a stand-in object store, and
stand-ins for Dataerai's command, SDK and daemon. A stand-in is only as right as those
measurements. The live test runs the same commands against an instance named in the environment
and is skipped otherwise, so an ordinary run of the suite proves nothing about any deployment,
and this document records no result from one. Before a site trusts the backend it runs
`nimbus check-catalog` and then `nimbus check-catalog --write` against the instance it will use.

Exercised only against stand-ins:

- **The real device flow.** The stand-in command prints an address and a code and proceeds as
  though a person had approved. No browser, identity provider or token refresh is involved.
- **A large upload through the real daemon.** Multi-part transfers, a stalled or resumed
  transfer, and the 1 GiB threshold with a file of that size.
- **The sign-out timer at a real booking's end.** The tests record what nimbus asks
  `systemd-run` to schedule; nothing fires, and a suspended PC or an OS account without
  lingering is not tried.
- **What depends on a deployment.** Permissions and roles, quota, the terms an account must
  accept, the record types an instance really has, the largest single `PUT` a storage takes, and
  TLS with a site's own CA.
- **Anything but Linux.** Personal sign-in is refused elsewhere, the tests run on Linux, and
  this document records no run of the rest of the backend on Windows or macOS.
