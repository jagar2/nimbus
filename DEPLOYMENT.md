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
| `NIMBUS_CATALOG_BACKEND` | `kadi` or `dataerai`, written exactly. Default: `kadi`, when unset or empty; any other value is refused |
| `NIMBUS_CATALOG_HOST` | The catalog instance. Unset means no catalog, and acquisitions still run and archive. For Dataerai, `https://<server>` and nothing more, the server an IP address or a name of ASCII letters, digits, hyphens, underscores and dots (an international name in its `xn--` form), or an IPv6 address in brackets without a zone, as `https://[2001:db8::1]:8443`; plain `http://` only to this machine |
| `NIMBUS_CATALOG_PAT` | Access token. Read on use, never stored. Default: none. For Dataerai it may be unset: the token is then taken from the sign-in `dataerai auth login` stored on this PC, where the `dataerai` extra is installed, and only where that sign-in was made for `NIMBUS_CATALOG_HOST`. Refused where personal sign-in is on |
| `NIMBUS_CATALOG_CA_BUNDLE` | A CA file that signs the instance's certificate, in place of the system trust store; read by both backends. Default: the system trust store. For Dataerai it is the one way to widen trust. `SSL_CERT_FILE` and `SSL_CERT_DIR` are not read by the Dataerai backend, so they do not widen its trust, and `SSLKEYLOGFILE` is ignored |
| `NIMBUS_CATALOG_INSECURE` | `1` turns TLS verification off for Kadi, for demonstration only. Default: unset, and verification on. The Dataerai backend refuses it |
| `NIMBUS_CATALOG_EXTERNAL_BASE_URI` | Base URI for payloads held outside the catalog. Default: none. Read, and used by neither backend yet: a referenced payload is named by its absolute path |
| `NIMBUS_CATALOG_DATAERAI_PROJECT` | Dataerai: UUID of the project that owns the records. Required, unless personal sign-in is on, when the site's projects file gives it and this variable is refused; `nimbus check-catalog --places` lists them |
| `NIMBUS_CATALOG_DATAERAI_COLLECTION` | Dataerai: UUID of the **parent** collection, in that project. Each sample's runs go in a collection of the sample's name under it, made at that sample's first deposit. Required, unless personal sign-in is on, when the site's projects file gives it and this variable is refused |
| `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` | Dataerai: a payload at or above this many bytes is referenced, not uploaded. Read by both backends, and a value that is not a whole number above 0 refuses either configuration; the Kadi backend checks it and applies no threshold, uploading every payload whatever its size. Default: none, for either backend: every payload is uploaded |
| `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` | Dataerai: a file at or above this many bytes goes through Dataerai's daemon, where it can be used; a whole number from 0 to 1099511627776, in ASCII digits. Default: 1073741824 (1 GiB). The daemon is used only with the `dataerai` extra, reached or started, and signed in (`dataerai auth login`) to this host as the token's user; otherwise the file goes by one presigned `PUT` and a warning says why |
| `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN` | Dataerai: `1` makes each person sign in to Dataerai as themselves at `nimbus login` and deposit into the project they pick there; see *Personal sign-in to Dataerai* below. Default: unset, which with `0` or empty is off, one credential and one place for this control PC, exactly as without the variable; any other value is refused. On, `NIMBUS_CATALOG_PAT`, `DATAERAI_TOKEN`, `DATAERAI_CREDENTIALS_JSON`, `DATAERAI_CREDENTIALS_JSON_FILE`, `NIMBUS_CATALOG_DATAERAI_PROJECT` and `NIMBUS_CATALOG_DATAERAI_COLLECTION` are each refused by name where set. Linux only |
| `NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE` | Dataerai, with personal sign-in: the site's list of the projects a person may pick, a JSON file. Default: `dataerai-projects.json` beside the user list (`NIMBUS_USERS_FILE`). Read only with personal sign-in on |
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

**Installing a new microscope changes none of this** — that is a new client
subclass (see `microscopes/tfs/themis.py` for the pattern), not configuration.

### Depositing into Dataerai

Dataerai is the second catalogue behind the same seam, chosen with
`NIMBUS_CATALOG_BACKEND=dataerai`. nimbus speaks to it over its REST API with
Python's standard library, so depositing into Dataerai needs no extra. The
`dataerai` extra (`pip install 'nimbus[dataerai]'`) adds two things: Dataerai's
stored sign-in, and large uploads through Dataerai's daemon. What follows is
in the order a site does it.

#### 1. What an administrator of the instance must have done

A token cannot write until an administrator of the instance has done all of
this. nimbus can do none of it, and `nimbus check-catalog --write` says which
is missing, with who must do what.

- API tokens are switched on in both places: the setting
  `PAT_MANAGEMENT_ENABLED` and the platform feature `personal_access_tokens`.
- The user is a member of an organisation, with a project they may write to
  and a default storage allocation for that project.
- The user may, on a parent collection in that project, add collections and
  assets and upload content to them.
- Measured: the collection role "Write" lets a user make a collection and an
  asset and does not let them upload content to another user's asset, so
  uploading has to be granted beyond it.
- A storage endpoint the control PC can reach, `REPO_AGENT_PUBLIC_ENDPOINT`.
  It must be served over `https` where the daemon is used, since the daemon
  refuses plain-`http` storage.
- The instance's terms, accepted by the user in a browser.
- The electron-microscopy record types (Dataerai's own requirement DSS-6870:
  `experiment`, `electron_microscopy`, `stem_imaging`, `tem_imaging`, `eds`,
  `eels`, `electron_diffraction`, `four_d_stem`, `electron_tomography`).
  Until the instance has them, nimbus writes each run's record type as
  `measurement`, with a warning, keeps the run's own type in the record's
  metadata, and writes the finer type at the first deposit after the instance
  gains them.

#### 2. Signing in

There are two ways, and the first that is set is used.

- **A token in `NIMBUS_CATALOG_PAT`.** Make the token in Dataerai's web app
  (Settings, then API tokens) with read and write, for 30, 90 or 365 days. A
  token is not renewed: make a new one before the old one expires, set it,
  and revoke the old one.
- **Dataerai's own stored sign-in.** Install the extra,
  `pip install 'nimbus[dataerai]'`, which brings Dataerai's SDK and its
  `dataerai` command; run `dataerai auth login --server "$NIMBUS_CATALOG_HOST"`
  on the control PC; and leave `NIMBUS_CATALOG_PAT` unset. Give `--server`
  every time: without it `dataerai auth login` signs in to Dataerai's own
  development server, `https://dev.dataerai.com`, and nimbus refuses a sign-in
  made for any server but `NIMBUS_CATALOG_HOST`. nimbus then asks the SDK for
  that sign-in's token at each operation, and sends it nowhere but that host.

`NIMBUS_CATALOG_PAT` always wins over a stored sign-in: where it is set, the
SDK is not imported at all. A stored sign-in is used only for the server it
was made for, the same scheme, server and port as `NIMBUS_CATALOG_HOST`, so
`http://localhost:<port>` and `http://127.0.0.1:<port>` are two servers here.
`DATAERAI_TOKEN` or `DATAERAI_SERVER` set without the other is refused, since
the SDK would then pair a token with a server it was not made for. An
unattended control PC should sign in with a token, by
`printf %s "$TOKEN" | dataerai auth login --pat-stdin --server "$NIMBUS_CATALOG_HOST"`,
since a sign-in made through the browser needs a person at the screen to make
it again.

#### 3. What the daemon needs

The daemon has its own stored sign-in, and does not read a token from the
environment: neither `NIMBUS_CATALOG_PAT` nor `DATAERAI_TOKEN` reaches it, and
nimbus never gives it one. So it needs
`dataerai auth login --server "$NIMBUS_CATALOG_HOST"` on this PC whichever
way nimbus signs in, to the same server, as the user of nimbus's token;
nimbus uses it only where it is signed in so. It refuses to start
where any directory above its configuration folder is writable by group or
others: a home directory made with umask `0002` is enough to stop it.
`nimbus check-catalog` says whether the daemon will be used from this PC, and
if not, why.

#### 4. Finding the project and the parent collection

Set the backend, the host and the token, then find the project and the parent
collection with `nimbus check-catalog --places`. It lists the projects the token can see and,
once `NIMBUS_CATALOG_DATAERAI_PROJECT` is set, that project's collections,
each with the collection it lies in. Set the two UUIDs. The collection is the
parent: each sample's runs go in a collection of the sample's name under it,
made at that sample's first deposit, and `--places` counts those rather than
listing them once the parent is set.

#### 5. Checking the instance

`nimbus check-catalog` signs in, reads the project and the parent, and prints
their names: where deposits will land, and where the token came from. It
sends only reads. Then run `nimbus check-catalog --write`. Only `--write`
shows whether the token may write records and upload content, since a read
cannot tell. It tries what nimbus assumes of the instance on two records
titled `nimbus-selfcheck-<UTC time>` and that with `-b`, in a collection
`nimbus-selfcheck` it makes under the parent: written, locked, linked, given
two small files and, with the extra installed, one more through the daemon.
Each assumption is printed numbered, OK or FAILED with what the instance sent
back, and the last lines say whether every one held. Until it has passed
against the instance a site will use, the backend is not to be trusted,
whatever the tests say.

The check leaves two things behind. Without `--keep`, it moves its two
records to Dataerai's Trash at its end, and in Trash they still hold their
quota until they are deleted there, in the web app. The collection
`nimbus-selfcheck` is left under the parent for the next check. `--keep`
leaves the two records where they are, and prints them.

#### 6. Depositing a run

With `dataerai` chosen, a finished run deposits itself into Dataerai, and
never into Kadi instead: one asset in the collection of its sample under the
parent, typed by its experiment, with the archive and the preview. A deposit
that fails is recorded in the run's manifest and costs nothing of the run.
Where it failed after the asset was made (at the archive's upload, say), the
manifest's `deposit` names the record beside the error
(`"identifier": "<the record>", "error": "..."`): the record exists, and is
not complete until a deposit succeeds.
Redo it with `nimbus deposit <the run directory>`, as often as needed: run
again where nothing changed, it sends only reads.

#### 7. The limits

- There is no size limit unless `NIMBUS_CATALOG_UPLOAD_MAX_BYTES` is set.
  Where it is set, a payload at or above it is referenced and not uploaded:
  the record's `nimbus_external_payloads` holds its absolute path as its URI,
  its size and its SHA-256.
- A file at or above `NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES` (1 GiB unless
  set) goes through the daemon, where the daemon can be used, with the
  record's other files sent again with it. Without the daemon, a file of any
  size goes by one presigned `PUT`, which the storage may refuse for its size;
  nimbus reports that refusal and says the `dataerai` extra allows larger
  files.
- An upload's address lives under an hour. An upload that was killed blocks
  the record's next upload until it can be shown dead, and nimbus clears it at
  the latest an hour after it was begun; an upload it cannot show dead is left
  alone, and the deposit fails, naming it.
- Quota is the instance's, and a deposit the instance refuses for it says
  quota. Trash does not free quota: an asset there holds it until it is
  deleted from Trash.
- A record is found by its title, the run's identifier, across the whole
  project. An asset a person renamed is not found, and the run is deposited
  afresh. An asset in Trash is not looked for either, and its identifier is
  deposited afresh. Two assets of one title are refused, by every operation,
  until a person renames or removes one; nimbus never chooses between them.
- A record a person made by hand with a run's identifier as its title can be
  linked to, and is never overwritten: a deposit to it is refused, naming it.
- An asset stays in the collection it was made in: nimbus never moves or
  renames one, and one a person moves within the project is still found.
- A record's metadata cannot make a request larger than 2621440 bytes, the
  most the instance takes; such a record is refused before anything is sent.
- A string that is JSON text of an object or an array shows in Dataerai as
  that structure. A float of 1e16 or more shows as an integer of the same
  value, and −0.0 as 0.0. A NUL (U+0000) or a lone surrogate in a string is
  written as U+FFFD, with a warning; the archive on disk keeps the exact text.
- The record's metadata holds the path each file was uploaded from, as the
  `source` of its entry in `nimbus_payloads`; anyone who can read the record
  can read it.
- Description, type and tags are last-write-wins, since Dataerai holds no
  lock for them; the metadata is not, being written under Dataerai's lock.
- Links past a record's 500th outgoing one cannot be read back, and nimbus
  warns where Dataerai cut the listing.
- A token expires: deposits then fail, saying the token was refused or has
  expired, until a new one is set.

#### How nimbus treats a Dataerai instance

The token goes only in the `Authorization` header, to the host configured; it
is never printed, written or put in a URL, however an instance hands it back:
split by a control or invisible character, in another letter case, or a part
of 12 of its characters or more. A control character in what an instance says
is dropped by itself, so what followed an escape's `ESC` is shown as plain
text, `[31m` for example. TLS is verified against the system trust store or
`NIMBUS_CATALOG_CA_BUNDLE` alone, and a redirect is reported, never followed.
A request is tried at most four times, on a connection that failed or timed
out before the answer began and on 429, 502, 503 and 504 (an answer that
began and then stopped is reported, not asked for again), waiting at least
0.5 s, 1 s and 2 s, or longer where `Retry-After` asks; one that asks more
than 60 s, or more than the operation has left, fails at once; one that
cannot be read (more than nine digits among it) changes nothing. Every wait,
and the connection with its TLS handshake, is bounded by
`NIMBUS_CATALOG_DATAERAI_TIMEOUT_S`; a whole answer, from the request sent to
its last byte, by four times it; and one operation (a step of the check, a
listing, a backend method) by ten times it, its waits included, the bytes of
a file on their way aside. An answer must be JSON of at most 8 MiB and a
million values, whole as announced; anything else is reported as not what
the API documents, and at most 300 characters of what the instance said are
shown, with no control character. A character the output cannot write is
printed as `?`.

A listing is read in pages of at most 100 items, and 100 pages and 10000
items at most; of each item nimbus keeps its ID, which must be a UUID, and
255 characters of its name. A page that holds more than was asked, does not
say once, as `X-Has-More` `true` or `false`, whether more follow, gives a
cursor twice, again, or when it says no more follow, adds no item not listed
already, or lists a collection the project does not own is reported as not
answering what its API documents, rather than believed. A listing that stops
before its end, for that or because it is too long or too slow, is printed by
`--places` as far as it was read and said to be cut, not all the token can
see, and the check exits 1. Each fault of the configuration is named by the
variable that fixes it, before anything is sent, and the value is never
repeated: a person may have pasted a password or the token into it.

### Personal sign-in to Dataerai

A control PC is one shared OS account. Set up as above, every deposit from it
goes with one credential and into one project, so Dataerai cannot say who
deposited, one person's access cannot be withdrawn alone, and two projects
cannot share the PC. With `NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1` each
person signs in to Dataerai as themselves when they log in to nimbus, picks
the project their runs go into, and is signed out when they log out or their
booking ends. It is off unless set, and off nothing here applies. It needs the
`dataerai` extra (Dataerai's command and SDK), and Linux: on macOS and Windows
Dataerai's tools keep a sign-in in the OS account's keychain, which is shared,
so nimbus refuses the mode there.

**What an administrator sets up, once.**

```bash
pip install 'nimbus[dataerai]'
export NIMBUS_CATALOG_BACKEND=dataerai
export NIMBUS_CATALOG_HOST=https://dataerai.example.org
export NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1
# unset: NIMBUS_CATALOG_PAT, NIMBUS_CATALOG_DATAERAI_PROJECT, NIMBUS_CATALOG_DATAERAI_COLLECTION
```

and the site's list of projects, `dataerai-projects.json` beside the user
list (or the file `NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE` names):

```json
{
  "battery":   {"project": "<project UUID>", "collection": "<parent collection UUID>"},
  "catalysis": {"project": "<project UUID>", "collection": "<parent collection UUID>"}
}
```

A name is what a person types at login and what a run's manifest records:
lower-case letters, digits, hyphens and underscores, at most 64 characters.
Each entry is exactly `project` and `collection`, the same two UUIDs the
variables of that name hold without personal sign-in. The file
is validated whole: an entry with another key, an ID that is not a UUID, a
name given twice, or two names for the same project and collection refuses
the file, naming the entry and never repeating an ID. Everything the numbered
steps above ask of the instance holds per person: each needs a Dataerai
account that may write to the projects they pick.

The IDs for that file are read with the administrator's own sign-in, before
the file exists:

- First, `nimbus login username=<you> walltime=30m` (add `signin=pat` to give
  a token). With no `project=` **and no projects file yet**, nimbus signs the
  administrator in and starts a session that names no project. Nothing can be
  deposited with such a session, whatever a manifest names. Once the file exists, a login without
  `project=` is refused as before.
- Then `nimbus check-catalog --places` lists the projects that account can
  see, each with its ID.
- Then `nimbus check-catalog --places --project <project ID>` lists that
  project's collections, each with its ID. Run it for each project the site
  will list.
- Last, write `dataerai-projects.json` from those IDs, then
  `nimbus login username=<you> walltime=30m project=<a name of the list>` and
  `nimbus check-catalog --write` to prove a deposit there.

`--places` with nobody logged in sends nothing and says to log in that way.

The shared credentials are refused, not ignored. With the switch on, a set
`NIMBUS_CATALOG_PAT`, `DATAERAI_TOKEN`, `DATAERAI_CREDENTIALS_JSON` or
`DATAERAI_CREDENTIALS_JSON_FILE` stops every catalogue command, naming the
variable, and so do `NIMBUS_CATALOG_DATAERAI_PROJECT` and
`NIMBUS_CATALOG_DATAERAI_COLLECTION`: a deposit that quietly went with the
PC's token, or into the PC's project, is what the mode exists to end.

What holds at a login, a sign-out, a failed or resumed deposit and each
refusal is under *Personal sign-in: logins, sign-outs and deposits in detail*.

**What a person does.** At the start of a session:

```bash
nimbus login username=tpm walltime=4h project=battery              # Dataerai's device flow
nimbus login username=tpm walltime=4h project=battery signin=pat   # a token of their own
```

nimbus runs Dataerai's own sign-in for them, the command
`dataerai auth login --server "$NIMBUS_CATALOG_HOST"` with its device flow (an
address and a code to enter in a browser on any device), into a store of their
own. With `signin=pat` it runs
`dataerai auth login --pat-stdin --server "$NIMBUS_CATALOG_HOST"` and hands it a
personal access token read from the terminal without showing it, or from
standard input; a token is never an argument or a variable. nimbus then asks
the instance whose the sign-in is. The first time, it shows that account's
name and ID and asks the person to type `yes`: from then on that nimbus user
is bound to that Dataerai account at that host, recorded in the user list.
Every later sign-in must be the same account. Only then does the session
start. A step that fails starts no session, says what to run, and leaves no
sign-in behind. `nimbus login` alone says who is logged in, the project, the
time left and whether the Dataerai sign-in still holds.

A sign-in already in a person's store is used again by one login only: one
that extends that same person's session while it is still live. Every other
login signs the store out first and authenticates afresh, so a sign-in left
behind is nobody's to pick up by typing a username.

At the end, `nimbus logout` runs Dataerai's own sign-out
(`dataerai auth logout`), checks that the stored sign-in is gone and removes
it itself if not, then ends the session, and says which happened. It needs no
network. **`nimbus logout` exits 1 where a sign-in could not be removed**
(a folder that cannot be written, a daemon that could not be stopped): it
says `NOT signed out of Dataerai`, names the person and the folder the
sign-in still lies in, and until that is removed by hand **no login is taken
on this PC** with personal sign-in on, the owner's included. Logging in as
someone else signs the previous person out first, by the same rule.

A booking that runs out is signed out by a job nimbus schedules at login:
`systemd-run --user` starts a one-shot timer (`nimbus-dataerai-sign-out-<digits>`, one for each
home) for
five seconds after the booking's end, which runs `nimbus logout --expired`.
That command signs out every store no live session is using and ends no
session, so it is harmless if the booking was extended or someone else has
logged in since; a login that extends a booking moves the timer, and
`nimbus logout` takes it back. The login line `sign-out → scheduled ...` says
it was scheduled. Where it says `sign-out → NOT scheduled` (no `systemd-run`,
or the OS account has no systemd user session, as under some remote logins
and in containers), the login still succeeds and the older rule is all there
is: the next nimbus command that would use the session, and any
`nimbus login`, signs that person out first. That rule holds in every case,
and an ended session's sign-in is never used. For the timer to fire after the
OS account's last login session closes, an administrator enables lingering
once: `loginctl enable-linger <os account>`.

A Dataerai daemon is started for a person by nimbus itself, with that
person's store as its configuration and none of the OS account's variables or
keyring, only for an upload that needs it; nimbus records its process in the
store (`daemon.pid`) and ends it when the upload is over. At a sign-out any
daemon still serving the store is ended and seen to be gone before the
sign-out is called done, and one that cannot be ended is named with its PID.

**What a deposit does.** It goes with the logged-in person's sign-in, taken
from their store and nowhere else, into the project of the run. Before the
token is used for anything it is sent once to `GET /api/me/`, and the account
it names must be the one the person is bound to. With nobody logged in, an
ended session, no valid sign-in or another account's, nothing is sent: the run
is archived as always, its manifest says it was not deposited and why, and the
acquisition does not fail. `nimbus deposit <run>` sends it later.

A sign-in that is another account's than the bound one is refused wherever it
is met, at login, at a deposit, in `nimbus check-catalog`: the message names
both accounts by display name and ID, nothing is sent with it, and it is
signed out of the PC. If the binding itself is wrong, an administrator removes
it with `nimbus login unbind=<username>`, which asks for the username to be
typed again; the person's next login binds anew, in the open. One Dataerai
account is bound to one nimbus user: a second user signing in with it is
refused.

**What is recorded.** A run's manifest (`run.json`) records, when the run
begins, the nimbus username logged in (`acquired_by`) and the project picked
(`dataerai`: the host, the project's name, and the project and parent
collection UUIDs). A run begun with nobody logged in and deposited at its
end by someone who logged in meanwhile records the place it went to as its
`dataerai`. After a deposit the manifest's `deposit` says, beside
`identifier` and `error`, who deposited (`deposit.deposited_by`, the nimbus
username) and where it went (`deposit.dataerai`, in the same four fields).

`nimbus deposit <run>` deposits into the manifest's project, whoever runs it
and whatever project their own session names, and says so where they differ;
a project that has since left the site's list is refused, not replaced.
**A run already deposited somewhere is never deposited somewhere else by
`nimbus deposit`**, with the switch on or off:

- The manifest's place is its `dataerai`, or else its `deposit.dataerai`.
- With personal sign-in **off**, a manifest that names a place other than the
  PC-wide one (`NIMBUS_CATALOG_DATAERAI_PROJECT` and `_COLLECTION` at
  `NIMBUS_CATALOG_HOST`) is refused and nothing is sent. Deposit it with
  personal sign-in on, or point the two variables at the manifest's place.
- With personal sign-in **on**, a manifest that names no place and was
  deposited before (with the switch off, into the PC-wide place) is refused
  too: the session's project may not be where the record lies. Say where it
  belongs, once: `nimbus deposit <run> --project <name of the site's list>`.
  The manifest records it from then on. `--project` is refused where the
  manifest already names another place; a record is moved in Dataerai.
- A manifest that names no place and was never deposited goes into the
  session's project, which the manifest then records.

The asset's metadata gains one key of nimbus's own, `nimbus_deposit`: who
deposited last (`deposited_by`: nimbus username and Dataerai user ID), who
acquired (nimbus username, and the name and ORCID the archive holds), the
project's name, and `depositors`: everyone who has deposited the record,
oldest first, each with the Dataerai user ID and the time, the last twenty. A
second deposit by the same person adds nothing to it. A deposit with personal
sign-in off, into the same place, leaves the key as it is. A record's own
extras cannot carry a key that begins `nimbus_`. In Dataerai itself the asset
is created by the first depositor's account.

`nimbus check-catalog` says who is logged in, the project and parent
collection, where the person's sign-in store is, whose Dataerai account it
holds and whether the binding holds; `--places`, `--places --project <project
ID>` and `--write` run with that person's sign-in. `nimbus login` alone does the same check of the sign-in,
and signs out one it finds to be another account's. No token is printed by
any command.

### Personal sign-in: where a sign-in is kept, and the limits of that

Each person's sign-in is
in `~/.nimbus/dataerai/<username>/`, a folder nimbus makes with mode 0700 and
hands to Dataerai's tools as their configuration folder; before each use
nimbus checks that it and the folders in it are real folders of this OS user
that nobody else can enter, under folders nobody else can write, and refuses
otherwise, saying which. The OS keyring is never used: it is one for the OS
account. Be clear with users about what this does not give:

- **Everyone at the PC is the same OS user**, so anyone at the keyboard while
  a person is logged in can read that person's stored sign-in, and can edit
  the user list that holds the bindings. Personal sign-in keeps people's
  deposits apart and attributable; it does not protect one user of the shared
  account from another. Log out when leaving.
- **Signing out removes the sign-in from this PC and revokes nothing on the
  server**: that is what Dataerai's sign-out does. A token copied while it was
  there works until it expires or is revoked in Dataerai's web app. A person
  who signs in with `signin=pat` should use a token made for this PC, with a
  short life.
- **A booking's end is acted on by a scheduled job where the PC can run one**
  (see above), and otherwise by the next nimbus command: where the login said
  `sign-out → NOT scheduled`, or the PC was off at the booking's end, the
  sign-in is still on disk until a nimbus command runs, though nimbus will
  not use it.
- **The user list is written by one nimbus at a time** (a lock file beside
  it, `.users.json.lock`, there only while a write is made), through a link
  where the list is one, keeping its owner, group and mode. A list nimbus
  cannot write stops a new user or a binding with a message that names the
  file. How whole a write is depends on how it can be made:
  - Where nimbus can make a file beside the list and give it the list's
    owner and group, the list is replaced by a rename: a reader finds the old
    list or the new one, and a crash leaves the old one.
  - Otherwise (the folder cannot be written, the owner cannot be kept, or the
    list has a second name) the list is written in place. nimbus first copies
    the list as it is to `.users.json.bak` beside it and marks the list as
    unfinished until the last byte is on the disk; whoever reads it meanwhile,
    or after a crash, reads the copy, which is the list as it was, and the
    next write finishes the job and removes the copy. The copy is read
    **only** for a list that bears that mark (its first byte is a NUL). A
    list that is not JSON for any other reason, a typing mistake in an edit
    made by hand for one, is said to be unreadable by name, whether or not a
    copy lies beside it, and nothing is written over it.
  - Where the list is written in place **and no copy can be made** (the
    folder cannot be written), a crash in the middle of a write leaves a list
    that cannot be read. nimbus then says so by name at the next login and
    never takes it for an empty list; a running acquisition goes on, and
    records the operator only where `NIMBUS_OPERATOR` gives one. Restore the
    list from a backup, and give nimbus a folder it can write to avoid it.
    An older `.users.json.bak` that lies there and that nimbus can neither
    write afresh nor remove stops the write before the list is touched, with
    a message that names the list: remove that copy by hand.

### Personal sign-in: logins, sign-outs and deposits in detail

**The scheduled sign-out.** The unit is named
`nimbus-dataerai-sign-out-<ten hexadecimal digits>`, the digits made from the
home folder, so one OS account that runs nimbus with two homes has a timer
for each; the login line names it. The job is run by the Python that
scheduled it, isolated (`python -I`, with that Python's own import path) and
in the root folder, so no file in the account's home is run in nimbus's
stead. `nimbus logout` takes the timer back, with a job of it that is still
running, and then signs out itself whatever that job had not come to. A
virtual environment installed under `~/.nimbus` is found by both helpers;
only the stores (`~/.nimbus/dataerai`) are kept off their import path.

**The timer counts the time the PC is running.** A PC that is suspended
through the booking's end runs the job that much later after it wakes. Until
then the sign-in is on the disk and is not used: the first nimbus command
after the booking's end signs out before it does anything else.

**A login and a sign-out do not cross.** While a `nimbus login` is under way,
from before it signs anyone out until its session is started or it is
refused, it holds a lock (`~/.nimbus/dataerai/.login.lock`, a lock of the
kernel's that ends with the process). `nimbus logout --expired` waits for it,
up to six minutes, and then signs out what has ended; it removes nothing of a
login that is under way, and where the login outlasts the wait it says so and
exits 1. A second `nimbus login` beside one under way waits two minutes and
is then refused, with nothing changed. `nimbus logout`, typed by a person, is
not held up: it signs the session's person out at once, and leaves any other
store to the login that is under way.

**A run never waits for a login.** A run that begins reads the session and
goes on. Only where the session has ended and its sign-in is still on the
disk does it ask for the lock, once, without waiting: where a login holds it,
the sign-out is left to that login or to the next command, and the ended
sign-in is not used meanwhile. Where the lock is free, the run signs the
ended session's store out itself before it begins, and waits for that
sign-out: once per ended booking, bounded, about 50 seconds at worst
(4 seconds measured with a slow `dataerai` command).

**A question nobody answers ends the login.** With personal sign-in on, the
questions for a new user and "Bind them?" wait 120 seconds for a line at a
terminal. After that the login is refused, a sign-in it had made is signed
out, and the lock is free again. (A login whose answers come from a pipe is
not timed.)

**A login that is interrupted leaves no sign-in.** Ctrl-C, a `SIGTERM` or a
closed terminal (`SIGHUP`), at any point from Dataerai's sign-in to the
moment the session is written, signs the store out again and ends the login
with status 1. A login that is killed outright (`SIGKILL`, a power cut)
cannot do that: what it left is removed by the next `nimbus login` or
`nimbus logout`, and is not used meanwhile, since no session names it. Told
once, a login is not told again until that sign-out is done: a second Ctrl-C
does not cut it short.

**A login that extends a live session removes only a sign-in it made
itself.** It first asks the instance whose the stored sign-in is. Where the
instance cannot be asked (it is not reached, or answers anything but a
refusal of the sign-in), the login is refused and nothing is touched: it
says `The booking was not extended`, and the session, its sign-in and the
sign-out scheduled for its end are as they were. No new sign-in is begun.
The same holds where the login is interrupted before it began a sign-in of
its own (the stored one still held, or the person had not yet been asked).
A new sign-in is begun only where the stored one gives no token, or the
instance refuses it (401 or 403). Where that new sign-in fails, is cancelled
or interrupted, or is refused afterwards (another account, a binding not
confirmed), the store is signed out; the session is still live until its own
end and holds no Dataerai sign-in, which the message says: `The booking was
not extended. The session of <username> is still live and holds no Dataerai
sign-in now: log in again to deposit.`

**What a deposit leaves in the manifest.** A deposit into Dataerai that made
the record and then failed (the archive's upload, a link, the lookup made
after the create) records the record's `identifier` beside its `error`,
**with personal sign-in on or off**. With it on it records `deposit.dataerai`
too, and the place as the manifest's `dataerai` where it named none: the
record exists there, and the next deposit goes to it. With it off (the PC's
shared credential) there is no place to record, and the identifier is what
says the run was deposited; before 2026-12-10 such a deposit recorded
`"identifier": null`, and once the site turned personal sign-in on the run
could be deposited a second time, into another project. A failed
`nimbus deposit` writes the manifest for that and nothing else. A deposit
that is interrupted (Ctrl-C during an upload) is still interrupted, and what
it had made by then is recorded first. The manifest is replaced by a rename,
so a crash leaves the old one or the new one, never half of one; a `run.json`
that is a symbolic link stays one, and its target is replaced. Only where the
run's folder cannot be written and `run.json` can is it written in place,
which a crash can cut.

A **resumed run** keeps what its manifest said when it was resumed:
`acquired_by`, and the place (`dataerai`, or else `deposit.dataerai`),
whoever resumes it and whatever project they are logged in for. Resumed with
no catalogue configured (`NIMBUS_CATALOG_HOST` unset), it makes no deposit
and keeps the manifest's `deposit` unchanged. Its own
deposit at the end follows the rules below, as `nimbus deposit` does; where
that refuses it, the run is archived, the manifest's `deposit.error` says
why, and `deposit.identifier` still names the record made before; so it does
where the deposit was tried and failed. A run that had no manifest place and
no record yet goes into the project of whoever resumes it. A run resumed
over a `run.json` that cannot be read (not JSON) is archived and **not
deposited into Dataerai** by that run: where it belongs, and whether it was
deposited before, is not known, and `deposit.error` says so. Look for the
run in Dataerai before running `nimbus deposit` on it. (With Kadi, which has
one place, it is deposited as before.)

**Where `nimbus deposit` sends a run, rule by rule.** A run already deposited
somewhere is never deposited somewhere else, with the switch on or off:

- The manifest's place is its `dataerai`, or else its `deposit.dataerai`,
  whether or not that deposit failed. A deposit with the switch off keeps a
  place the manifest named only under `deposit`, as its `dataerai`.
- With personal sign-in **off**, a manifest that names a place other than the
  PC-wide one (`NIMBUS_CATALOG_DATAERAI_PROJECT` and `_COLLECTION` at
  `NIMBUS_CATALOG_HOST`) is refused and nothing is sent. Deposit it with
  personal sign-in on, or set the two variables to the manifest's project
  and parent collection, which the refusal gives. Where the manifest names
  another instance, `NIMBUS_CATALOG_HOST` has to be that instance first, and
  the refusal says so.
- With personal sign-in **on**, a manifest that names no place and was
  deposited before (with the switch off, into the PC-wide place, or into
  another catalogue) is refused too: the session's project may not be where
  the record lies. Say where it belongs, once:
  `nimbus deposit <run> --project <name of the site's list>`. Where it lies
  in the place the PC deposited into before the switch, an administrator
  first adds that project and parent collection to the site's list under a
  name. The manifest records it from then on. `--project` is refused where
  the manifest already names another place; a record is moved in Dataerai.
- A manifest whose place is no longer in the site's list by both IDs (the
  project was taken off, or is listed with another parent collection) is
  refused, giving the two IDs: an administrator adds an entry with that
  project and that parent collection, under any name. One project may be
  listed once for each parent collection.
- A session that names no project of the site's list deposits nothing,
  whatever the manifest names.
- A manifest that names no place and was never deposited goes into the
  session's project, which the manifest then records.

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

