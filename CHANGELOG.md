# Changelog

## 2.0.1 — Unreleased

### Added

- **Each person can deposit into Dataerai as themselves, into the project they
  pick.** Off unless a site sets `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1`
  (Dataerai backend, the `dataerai` extra, Linux), and off nothing changes.
  On, `nimbus login username=<you> walltime=<w> project=<name>` runs
  Dataerai's own `dataerai auth login --server <host>` (device flow, or
  `signin=pat` with a token read from standard input) into a store of the
  person's own under `~/.nimbus/dataerai/`, never the OS keyring; asks the
  instance whose the sign-in is; binds the nimbus user to that Dataerai
  account the first time, once confirmed, and refuses any other account
  afterwards, naming both; and records the project, one of the site's list
  (`NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE`, by default
  `dataerai-projects.json` beside the user list). `nimbus logout`, the end of
  a booking and another person's login each sign the person out of Dataerai
  on the PC. A deposit goes with the logged-in person's sign-in only, shown to
  be the bound account's by `GET /api/me/` before anything else is sent;
  without one nothing is sent and the run stays archived, its manifest saying
  why. `run.json` records who acquired (`acquired_by`) and the project
  (`dataerai`), `nimbus deposit` uses the manifest's project, and the asset's
  metadata records depositor and acquirer under `nimbus_deposit`.
  `NIMBUS_CATALOG_PAT`, Dataerai's own credential variables and the PC-wide
  project and collection variables are refused by name in this mode.
  `nimbus login unbind=<username>` removes a binding. `nimbus check-catalog`
  reports the person, the project, the store and the binding. The user
  registry is now written by a rename, so an interrupted write cannot leave
  half a file. `tests/test_dataerai_live.py` gains a case for it, run only
  with `NIMBUS_E2E_DATAERAI_PERSONAL_PAT` set as well.
  Review of 2026-12-10: a stored sign-in is used again only by a login that
  extends the same person's live session; `nimbus logout` exits 1 and says
  where the sign-in lies when it could not be removed, and no login is taken
  until it is gone; the sign-out at a booking's end is scheduled with
  `systemd-run --user` (`nimbus logout --expired`), and the login says where
  that cannot be done; Dataerai's SDK is asked for a token in a child
  process, so this process's environment is never swapped; a person's daemon
  is started, recorded and ended by nimbus; the user registry is written
  under a lock, through a link, keeping owner, group and mode. A run already
  deposited somewhere is not deposited somewhere else (`nimbus deposit
  --project <name>` says where a run deposited before the switch belongs),
  an administrator can log in without a project to list the places before
  the site's list exists (`nimbus check-catalog --places --project <ID>`),
  and `nimbus_deposit.depositors` keeps everyone who deposited a record.
  Last review of 2026-12-10: a login holds a lock
  (`~/.nimbus/dataerai/.login.lock`) from before it signs anyone out until
  its session is started, and the sign-out scheduled for a booking's end
  waits for it, so it no longer removes the sign-in of a login under way; a
  second login beside one under way is refused. A login that is interrupted
  anywhere between Dataerai's sign-in and its session (Ctrl-C, `SIGTERM`, a
  closed terminal) signs its store out and exits 1. The child that asks
  Dataerai's SDK and the scheduled job are started isolated (`python -I`,
  the import path given outright, in the root folder), so no file in a
  person's store or in the account's home is imported. The scheduled unit is
  named for the home (`nimbus-dataerai-sign-out-<digits>`), and taking it
  back stops a job that is still running. Where the user registry has to be
  written in place it is no longer emptied first: a copy is kept beside it
  (`.users.json.bak`) until the write is whole, a registry that is half
  written is read from the copy, one that cannot be read is refused by name
  and never taken for an empty one, and it does not stop an acquisition. A
  deposit that made its record and then failed records the record and its
  place in the manifest; a deposit with the switch off keeps a place the
  manifest named only under `deposit`; a session that names no project
  deposits nothing, whatever the manifest or `--project` names; a resumed run
  keeps its manifest's place and `acquired_by` and its own deposit follows
  the rule of `nimbus deposit`. Three refusals of `nimbus deposit` now give a
  remedy that works (another instance, a run deposited with the shared
  credential or into another catalogue, a project listed with another parent
  collection). The patterns that hide a token are dropped when the tokens
  known change.
  Fourth review of 2026-12-10: a run that begins no longer waits for a login
  that is under way (it waited two seconds, and behind a question nobody
  answered without end); the questions of a login wait 120 s at a terminal.
  A login that extends a live session and is interrupted before it began a
  sign-in of its own leaves the session, its sign-in and its scheduled
  sign-out as they were and says `The booking was not extended`; told once, a
  login is not told again until its sign-out is done. `nimbus logout` signs
  out what a scheduled job it stops had not come to. A virtual environment
  under `~/.nimbus` keeps its place on a helper's import path. The copy
  beside a user registry written in place (`.users.json.bak`) is read only
  for a registry that bears the mark of an unfinished write: a registry with
  a typing mistake is reported by name, never answered from an old copy. A
  run resumed over a `run.json` that cannot be read is not deposited into
  Dataerai by that run, and `run.json` is now replaced by a rename.
  Fifth review of 2026-12-10: a login that extends a live session and cannot
  ask the instance whose the stored sign-in is (not reached, or any answer
  but 401 or 403) is refused with `The booking was not extended` and begins
  no new sign-in, where it began one and, when that failed, signed out the
  live session's valid sign-in; wherever an extension does sign the store
  out, it says the live session now holds no Dataerai sign-in. `run.json`
  that is a symbolic link stays one, and in a folder that cannot be written
  it is written in place. A question that timed out leaves nothing typed in
  the terminal for the shell. A write of the user registry in place stops
  before it marks the registry where an older copy beside it can be neither
  refreshed nor removed, and `nimbus login` says a registry that cannot be
  read by name, with status 1. A run that begins with an ended session signs
  its store out first where no login holds the lock, and waits for that
  (about 50 s at worst).
- **Two mock demos of depositing into Dataerai.** `demos/dataerai/` runs the
  real commands against the test stand-ins and `MockMicroscope`, with a
  transcript of each (shared credential; personal sign-in), and
  `tests/test_dataerai_demos.py` runs both.
- **A quickstart.** `QUICKSTART.md` goes from a fresh clone to a run deposited in Dataerai; `tests/test_quickstart.py` holds it to the source.
- **An architecture decision record and a requirement for the Dataerai backend.** `docs/adr/0001-dataerai-catalogue-backend.md` and `docs/requirements/dataerai-catalogue-backend.md`; `tests/test_dataerai_documents.py` holds them to the source.
- **An end-to-end test against a real Dataerai instance.**
  `tests/test_dataerai_live.py` runs `nimbus check-catalog`, `--places`,
  `--write` and `nimbus deposit` against an instance named by
  `NIMBUS_E2E_DATAERAI_HOST`, `_PAT`, `_PROJECT` and `_COLLECTION`, deposits a
  mock run twice and reads it back. It is skipped unless all four are set.
- **Dataerai can be chosen, configured and checked.** `NIMBUS_CATALOG_BACKEND`
  is `kadi` (the default, when unset) or `dataerai`; any other value is
  refused by name. A Dataerai configuration names its project and collection
  by UUID and is checked whole before anything is sent: the host's shape,
  plain HTTP only to this machine, `NIMBUS_CATALOG_INSECURE` refused, the size
  threshold and the timeout in range. `nimbus check-catalog` signs in and says
  by name where deposits will land, sending only reads, and
  `nimbus check-catalog --places` lists the projects and collections a token
  can see. nimbus speaks to Dataerai over its documented REST API with
  Python's standard library: the core's dependencies are unchanged. What the
  instance answers is untrusted: an answer that trickles
  in is cut at four timeouts, status line and headers included, whether it
  keeps the connection or closes it; one that is
  malformed, nested past the parser or holds an unreadable `Retry-After` is a
  failure that says so; so is one shorter than the length it announced, a
  page of a listing with more items than were asked for or that does not say
  whether more follow, and a collection listed for a project that does not
  own it; and the token is never printed, even where the
  instance repeats it in a name. A host that holds a user or password is
  refused without being repeated, whatever else is wrong with it. An IPv6
  host connects to the address written, on the scheme's port when it names
  none; brackets around anything else, or an address with a zone, are
  refused. The host's rules hold for a configuration built by hand as for one
  read from the environment, and a URL that would carry the token, as a
  cursor the instance handed back, is not sent. The check
  writes a character its output cannot encode as one it can, rather than
  stopping. Depositing into Dataerai was not built then; a run with `dataerai`
  chosen was archived, and its deposit recorded as refused, never sent to Kadi.
- **The connection to a Dataerai instance holds against one that is hostile
  or broken.** The token is looked for in what an instance answers, or a
  person set, before that text is lowered, cut, decoded, escaped or made
  printable, and nothing reaches a message, an exception, a warning or a file
  any other way: an instance that gives the token back as an answer's media
  type, a status line or a name that is not text no longer has it printed,
  and no exception keeps a cause that quotes it. Making text printable takes
  out only the characters that cannot be printed, an escape's `ESC` among
  them, and never the character after it, so an `ESC` put before a letter of
  the token no longer takes that letter with it; and no run of 12 of the
  token's characters is shown or sent in a URL, in any letter case. What an instance can make
  nimbus hold is bounded as a whole: a listing by its pages and items, an
  item by an ID that must be a UUID and 255 characters kept of its name,
  an answer by its count of values as well as its bytes, and
  what is made printable by what is shown; running out of a bound is a
  refusal that names it, never a `MemoryError`. A header given twice is read
  as both values, and a `Retry-After` of no wait still waits the floor. An answer that began and then stopped is
  reported and not asked for again, since the request reached the instance,
  and a `Content-Length` that is not ASCII digits is refused before any of the
  body is read. TLS trust is the system store or
  `NIMBUS_CATALOG_CA_BUNDLE` alone: `SSL_CERT_FILE`, `SSL_CERT_DIR` and
  `SSLKEYLOGFILE` are not read. A configuration built by hand is held to a
  wait a socket takes and to UUIDs, and a path with a `.` or empty part is
  not sent. The timeout takes ASCII digits only, and a host with a backslash
  or a `%` is refused for that, by name.
- **Dataerai's backend follows the decisions of 2026-12-08.** The collection
  `NIMBUS_CATALOG_DATAERAI_COLLECTION` names is the **parent**: each sample's
  runs will go in a collection of the sample's name under it, made at that
  sample's first deposit. `nimbus check-catalog` says so, and says whether the
  token came from `NIMBUS_CATALOG_PAT` or from Dataerai's stored sign-in;
  `--places` prints each collection with the one it lies in, or as at the top
  level, and with the parent set, marks it and counts the collections under
  it rather than listing them. With `NIMBUS_CATALOG_PAT` unset, the token is
  taken from the sign-in `dataerai auth login` stored, through Dataerai's SDK,
  from a new optional extra, `dataerai` (`dataerai-sdk[rest]` and
  `dataerai-cli`), imported only then. It is used only where that sign-in was
  made for the host configured, by scheme, server and port, is asked for at
  each operation and kept no longer, and is never shown; `DATAERAI_TOKEN` or
  `DATAERAI_SERVER` set without the other is refused, since the SDK would
  pair a token with a server it was not made for. Nothing is referenced for
  its size unless a site sets `NIMBUS_CATALOG_UPLOAD_MAX_BYTES`: Dataerai's
  default of 4 GiB is gone, as for Kadi. The tests clear every `DATAERAI_*`
  variable and keep Dataerai's SDK unimportable, so no test reaches a stored
  sign-in or a daemon.
- **What the reviews of Dataerai's first story found is held as a class.**
  One operation (a step of the check, a listing) is given ten timeouts as a
  whole, its waits included, and a `Retry-After` longer than it has left fails
  at once; one that cannot be read, a number of more than nine digits among
  them, waits the backoff. The connection and its TLS handshake are given one
  timeout, however slowly the handshake comes. An answer is read to 8 MiB.
  A listing keeps 255 characters of a name and no longer refuses a longer one;
  it is held to 100 pages and 10000 items, counts an item listed twice once,
  and refuses a page that adds nothing new, `X-Has-More` or `X-Next-Cursor`
  given twice, and a cursor where no more follow. A listing that stops early
  is printed by `--places` as far as it was read, and said to be cut. An
  answer cut short of its length says it is not what the API documents.
  `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` is read and held to 0 to 1 TiB
  (default 1 GiB). A refused setting names its variable and no longer repeats
  its value, so neither a password nor a token pasted into it is shown, even
  with `NIMBUS_CATALOG_PAT` unset. Plain HTTP is allowed to `localhost`,
  `127.0.0.0/8` and `::1` only, and a name the C library reads as an address
  (`0x7f000001`) is refused. A character the check's output cannot write is
  printed as `?`.
- **A record is created in Dataerai where it belongs, found by its identifier
  and read back.** `CatalogRecord` carries the run's `sample_id` and
  `experiment`, which `record_from_tree` sets; Kadi ignores both. The Dataerai
  backend's `upsert` makes a new record's asset in a collection of the
  sample's name under the configured parent, found or made by Dataerai's
  folder-tree call, with no ID of nimbus's choosing; the identifier is the
  asset's title and alias, the extras are nested by their dots, and what the
  asset's fields cannot hold is kept under `nimbus_record`. `get` finds a
  record by its title across the project and gives it back as it was
  written. Several assets of one identifier are refused and named, never
  chosen between; an asset a person made is found, and never written to. A
  record the conventions cannot carry, or whose body would be over the
  2621440 bytes the instance takes, is refused before anything is sent. A
  refusal is given in the instance's words with the field it is about, and
  a 404 that is not JSON is a path not routed, not an absent record. Writing
  a record again where it differs, links and attachments were not built then.
- **A Dataerai record has a Dataerai type, and what the instance alters is
  accepted and no more.** The asset's `record_type` comes from Dataerai's
  closed list by a rule: a run of the type `experiment` takes the finest type
  its experiment makes certain (`single_frame` is `stem_imaging`, `eds_map`
  and `point_eds` are `eds`, `saed` is `electron_diffraction`, the tilt series
  are `electron_tomography`, `particle_loop` is `electron_microscopy`, any
  other is `experiment`); another type is itself where Dataerai has it, and
  `dataset` where it does not. `get` gives back the type as written. An
  instance that has not got the nine electron-microscopy types yet takes the
  record as `measurement`, with a warning, and a later deposit writes the finer
  type once it has them. A string the instance turns into the structure it
  spells, a float of 1e16 or more it gives back as an integer of its value, and
  −0.0 given back as 0.0 are accepted, and any other difference fails, naming
  it. U+0000 and a lone surrogate in a value, which the instance cannot store,
  are written as U+FFFD, with a warning that names where; the archive on disk
  keeps the exact text.
- **A Dataerai record can be written again, under the metadata lock.** An
  upsert of a record whose asset differs replaces the asset's metadata whole
  by Dataerai's `merge-metadata` in its replace mode, sent with the asset's
  `updated_at` exactly as the instance gave it, so a person's edit made since
  the asset was read is answered 409: nimbus reads the asset again and writes
  over what it holds then, three times at most, and otherwise fails, saying
  the asset keeps changing. Then one `PATCH` writes those of the description,
  type and tags that differ, and nothing else; these are last-write-wins, as
  Dataerai holds no lock for them. A key the record no longer has goes, a tag
  a person added stays, a tag nimbus wrote before and no longer writes goes,
  and the files uploaded or referenced are kept. An upsert of a record the
  instance holds already sends no write; one whose `PATCH` failed after the
  metadata was written says so, and repeating it finishes the work. A create
  answered 200, an asset of that title the instance held already, is written
  the same way. What the instance stored is compared with what was sent after
  every write, and read once where an answer leaves the metadata out.
  `attach(..., external=True)` references a payload held elsewhere in the
  record's metadata, under the same lock, with its size and SHA-256 where it is
  a file here and with a warning where it is not; a reference held already is
  not written again, and `get` lists the references as the record's
  `external`. Uploading a payload and links were not built then.
- **One identifier stays one Dataerai asset, and an asset a person made is
  never written to.** Two control PCs that deposit one record at once end
  with one asset where both create it in one collection, as Dataerai's own
  same-title create holds there; where they create it in two collections the
  lookup made after every create finds both, and each fails naming the
  identifier and both assets, deleting nothing. Every operation refuses an
  identifier several assets hold, naming them and saying a person must rename
  or remove all but one, and writes nothing. An asset in Trash is not looked
  for, and its identifier is deposited afresh. A create whose answer was lost
  is sent again and answered with the asset made, which is written nothing
  more. An asset a person made with a record's identifier for its title is
  read by `get` and may be linked to and from; `upsert` and `attach` refuse
  it, naming it. `link` makes one outgoing relationship whose type is the
  relation, verbatim, between the assets the lookup finds, and never a second
  (an edge listed already is not sent; a 409 is the edge already there).
  `relations` and `get` read a record's outgoing links, each target believed
  only when the lookup of its title gives that asset, with a warning for the
  edges that are not, and for a listing Dataerai cut where outgoing edges may
  lie past the cut. Uploading a payload, and the links an upsert makes, were
  not built then.
- **A Dataerai record's links go with it.** An upsert makes the links the
  record carries, from the asset it wrote, as the Kadi backend does: one edge
  for each pair, an edge listed already not sent again and a 409 taken as the
  edge already there. A link to a record not yet in the project, to an
  identifier several assets hold, or to one gone to Trash meanwhile warns,
  naming the record and the target, and the record is deposited all the same;
  a later deposit makes the link. A link the record cannot carry (an empty
  relation, one with white space at either end or over 255 characters, a
  target that is no identifier, the record itself) refuses the upsert before
  anything is sent. Any other failure while linking fails the upsert, saying
  the record was written and that depositing it again finishes the work.
- **A payload can be uploaded to a Dataerai record, and is recorded on it.**
  `attach` hashes the file before anything is sent, declares it on the
  record's content with its size and `sha256:` checksum and on the current
  version, so the record's other files are kept, and sends it by one `PUT`
  to the address the transfer gives. That address is held to the rules the
  instance's host is (plain HTTP to this machine only, never the token in
  it), and the `PUT` carries no token and no cookie, streams the file a piece
  at a time and holds back its last piece until the bytes are known to be
  the ones declared. The storage credentials a transfer carries are never
  used or shown, nor is the storage's error document beyond its code. The
  upload is believed only once the asset's current content is the version
  declared, available, and lists the file with the size and checksum
  declared; then its entry in `nimbus_payloads` (name, size, SHA-256, the
  checksum as listed, the path it was read from) is written under the
  metadata lock. A file the content lists unchanged is not sent again; a
  file the instance holds already is not sent at all. A refusal is said for
  what it is: quota, a completion the instance refused, a file the storage
  refused for its size; and a transfer of nimbus's own that fails is aborted
  at once. Clearing an upload another process left unfinished, and uploads
  through Dataerai's daemon, were not built then.
- **An upload left unfinished is cleared only where it is provably dead, and
  the Dataerai backend passes the contract suite.** Dataerai takes no upload
  that keeps a record's other files while a version of its content is left
  `uploading`. Before such an upload `attach` lists the record's versions and
  removes each that nimbus can show is dead: `uploading`, every file declared
  with a `sha256:` checksum as nimbus declares one, and created more than an
  hour before, by the instance's own clock (its `Date` against the version's
  `created_at`), when no upload's address can still be live. Any other
  unfinished version is left alone, and the attach fails naming it, its age
  and, where it will become clearable, when: it may be an upload under way
  from another control PC or Dataerai's daemon. A version that is
  `available` is never removed. `DataeraiCatalog` is entered in the contract
  suite, against a double of Dataerai at the HTTP boundary that keeps what it
  is sent and alters it as the instance was measured to (JSON text to
  structure, large floats to integers, −0.0 to 0.0, U+0000 answered 500); a
  test outside the suite holds that the suite's record carries none of those.
  Uploads through Dataerai's daemon were not built then.
- **A large file goes through Dataerai's daemon, where it can be used.** A
  file at or above `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` (1 GiB unless
  set) is given to Dataerai's daemon, through the SDK of the `dataerai` extra,
  imported only then. The daemon is used only where it can be reached or
  started and is signed in, by its own sign-in, to the configured host as the
  user of nimbus's token; nimbus gives it nothing of its own. A daemon upload
  makes a version holding only the files it is given, so the call carries
  every other file of the record's current version, each read again from the
  path its entry records once its size and SHA-256 are shown unchanged. A
  `paused` or `failed` transfer of one of those files that the daemon holds
  is cancelled first. Where the daemon cannot be used, or another file cannot
  be sent again, a warning says why and the file goes by presigned `PUT`, as
  every file does without the extra. Once the daemon has the file it is never
  sent another way: a refusal fails the attach, said for what it is, with the
  daemon's code and at most 300 characters of its message, every run that
  could be a secret taken out; an upload that finishes no part for 600 s is
  cancelled; a daemon that stops answering fails the attach within a minute.
  The upload is believed only once the asset's content shows the version the
  daemon names, available, with each file at its size, and the files are
  unchanged on disk; then every file's entry, with the `blake3:` checksum the
  content lists, is written by one write under the metadata lock.
- **A real Dataerai instance can be checked before the backend is trusted.**
  `nimbus check-catalog --write` runs, once the reads hold, nine numbered
  probes of what the backend and its test double assume, through the
  backend's own requests: a create lands once in the collection asked for and
  a repeat writes nothing; the child collection is made once; the metadata
  lock holds and a replace replaces; values, nulls and texts come back
  unchanged and only what was measured is altered; a relation reads back
  once by its name; two small files upload verified and the first is not
  sent again; tags read back, and which record type runs will be written
  with; and, with the `dataerai` extra, a small file through the daemon.
  Each is printed OK or FAILED with what the instance sent back, a failed
  one does not stop the next where it need not, and the last lines say
  whether every assumption held. The records it made, and only those, go to
  Trash, said with their quota; `--keep` leaves them, named. The read-only
  check says whether large files will go through the daemon from this PC. A
  token with the read scope only, terms not accepted, a missing right to add
  a collection or to upload, a project with no storage allocation and a
  storage this PC cannot reach are each said with who must do what.
- **A finished run deposits itself into Dataerai, and `nimbus deposit` redoes
  it.** With `dataerai` chosen, a run's teardown deposits it as it deposits
  into Kadi: one asset in the collection of the run's sample under the
  parent, typed by the experiment that made it, with the archive and the
  preview uploaded and recorded. `nimbus deposit` passes the experiment its
  manifest names, so a deposit redone weeks later is typed as the run's own
  was; one that names none is `experiment`. Depositing again sends only
  reads where nothing changed. Where `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` is set,
  a payload at or above it is referenced in the record by its absolute path,
  size and SHA-256, and not uploaded; unset, every payload is uploaded. A Kadi
  deposit still uploads whatever is set, as it always has. A failure of the
  instance, its storage or its configuration is recorded in the manifest and
  costs nothing of the run.
- **The documentation says how to deposit into Dataerai.** `DEPLOYMENT.md`
  gives every catalogue variable with its default and which backends read it,
  and a part on Dataerai, in the order a site does it: what an administrator
  of the instance must have done before a token can write, the two ways to
  sign in, what the daemon needs, finding the project and the parent
  collection, checking the instance, depositing and redoing a deposit, and
  the limits a person meets. `README.md` says Dataerai needs no extra and
  what the `dataerai` extra adds. The porting note in `backends/base.py` no
  longer asks that an ELN take nimbus's identifier as its own ID: an exact
  lookup by it serves, as Dataerai's by title does.

### Changed

- **A run's manifest is read again when the run is resumed, and a Dataerai
  deposit that made its record says so, with personal sign-in on or off.**
  Both hold for every site, not only for one that turned personal sign-in on.
  A resumed run reads the `run.json` in its directory, in every mode, Kadi
  included: it may warn that the manifest could not be read, and with
  Dataerai it may record a refusal in `deposit.error` in place of depositing
  (a manifest that names another Dataerai place than the PC-wide one, or one
  that could not be read). A resumed run whose deposit fails keeps the
  `deposit.identifier` its manifest had, in every mode, where it was written
  over with `null`. A run resumed with no catalogue configured
  (`NIMBUS_CATALOG_HOST` unset) makes no deposit and keeps its manifest's
  `deposit` unchanged, where the key was dropped and the manifest forgot the
  run was ever deposited. A deposit into Dataerai with the PC's shared credential
  that fails after the record was made (the archive's upload, a link) now
  records `"identifier": "<the record>"` beside its `error`, where it
  recorded `null`; `nimbus deposit` writes the same into a manifest that did
  not say it. That is what makes a later deposit ask where the record lies
  once the site turns personal sign-in on, in place of making a second asset
  in another project. Anything that reads `deposit.identifier` as "the
  deposit succeeded" must read `deposit.error` as well. Kadi's own deposits
  record what they did. `run.json` is written by a rename.

### Fixed

- **A Dataerai refusal for the token or its user is said for what it is.** A
  403 for a token's scope or for terms the user has not accepted was told as
  a missing right on the parent collection, or to upload; it now says the
  token needs read and write, or that the user must accept the terms in the
  web app.

- **A refused run is not a run.** A run refused because another client holds
  the run lock (`InstrumentBusyError`), before any step was written, is no
  longer packaged, previewed, deposited or described. Its working store stays,
  marked incomplete; the refusal is reported to whoever asked. A lock lost
  after steps were written is still archived as an interrupted run.
- **The test suite no longer deposits into a real catalogue.** Tests clear
  every `NIMBUS_CATALOG_*` variable, by its prefix, so a shell configured for a
  live instance cannot receive a record per test. (The first version cleared a
  list of five names, which a new variable would have slipped past.)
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
