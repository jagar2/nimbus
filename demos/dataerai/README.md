# Mock demos of the Dataerai catalogue backend

Two scripts that show, end to end, what depositing a run into Dataerai looks
like from a control PC, without a Dataerai instance and without a microscope.
Each runs the real `nimbus` commands as a person types them, prints every
command before its output, checks as it goes that the step still shows what it
says, and removes everything it made. Each has a transcript of one real run
beside it.

| Demo | Script | Transcript |
|---|---|---|
| A. A shared credential: one token and one project for the control PC | [`shared_credential.py`](shared_credential.py) | [`shared_credential.md`](shared_credential.md) |
| B. Personal sign-in: each person as themselves, a project for each session | [`personal_sign_in.py`](personal_sign_in.py) | [`personal_sign_in.md`](personal_sign_in.md) |

## Running them

From the repository's top, in the development environment (nothing more to
install):

```bash
UV_NO_SYNC=1 uv run python demos/dataerai/shared_credential.py    # about 8 s
UV_NO_SYNC=1 uv run python demos/dataerai/personal_sign_in.py     # about 6 s
```

A demo ends with status 0 and `Demo complete.`, or with status 1 and
`DEMO FAILED: <what no longer holds>`. Add `--transcript <file>` to write the
run as Markdown as well; that is how the two transcripts here were made, and
how to make them again after nimbus's output changes:

```bash
UV_NO_SYNC=1 uv run python demos/dataerai/shared_credential.py --transcript demos/dataerai/shared_credential.md
UV_NO_SYNC=1 uv run python demos/dataerai/personal_sign_in.py --transcript demos/dataerai/personal_sign_in.md
```

`tests/test_dataerai_demos.py` runs both scripts in the suite and fails if one
stops, loses a line a reader comes for, shows a token, leaves its folder
behind, or no longer has the steps of its committed transcript.

## What each shows

**A. Shared credential** (`NIMBUS_CATALOG_PAT`, `NIMBUS_CATALOG_DATAERAI_PROJECT`
and `_COLLECTION`):

- `nimbus check-catalog`, `--places` and `--write` against the instance.
- A mock run that deposits itself when it finishes, and the record as the
  instance then holds it: an ID the instance assigned, nimbus's own identifier
  kept as the title, the alias and the metadata key `nimbus_identifier`, the
  record type chosen from the experiment (`single_frame` gives `stem_imaging`,
  `eds_map` gives `eds`), the sample's collection under the parent, and the
  archive and preview as its files.
- `nimbus deposit <run>` on a run already deposited: the same record, and not
  one request that writes.
- The instance out of reach: the run completes and stays on disk, its manifest
  records the error, and `nimbus deposit` succeeds once the instance is back.
- An instance that repeats the token in an error: nimbus prints `<the token>`
  in its place.

**B. Personal sign-in** (`NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1`):

- The site's list of two projects, and a run made with nobody logged in:
  archived, nothing sent, the manifest saying why.
- `nimbus login username=ada walltime=1h project=battery`: Dataerai's device
  flow, the first binding of the nimbus user to the Dataerai account, and the
  sign-out scheduled for the booking's end.
- `nimbus login` alone, `nimbus check-catalog` and `--places` with Ada's
  sign-in.
- A run that deposits itself into Ada's project, and the asset's
  `nimbus_deposit`: who deposited, who acquired, and the project.
- Another Dataerai account in Ada's store: the deposit is refused, both
  accounts are named, the only request made is the one that asks whose the
  sign-in is, and the run stays on disk; after Ada signs in again
  (`signin=pat`) the same run is deposited.
- A run deposited before personal sign-in was turned on: refused for a session
  of another project ("not deposited somewhere else"), deposited as the same
  record with `--project battery`, and refused for `--project catalysis`
  afterwards.
- `NIMBUS_CATALOG_PAT` and `NIMBUS_CATALOG_DATAERAI_PROJECT` refused by name.
- `nimbus logout` removing the sign-in and the session, and a deposit with
  nobody logged in refused with the run kept.

## What is mock, and what is nimbus

Real, and unchanged: every `nimbus` command (`python -m nimbus.tools ...` of
this checkout, run in a child process and shown as `nimbus ...`), the
experiments (`run_single_frame`, `run_eds_map`), the run directory, the NXem
archive, the manifest, and the whole Dataerai backend with its HTTP client.
Nothing of nimbus is patched or imported into the demo's own process.

Stand-ins, all from the test suite, none of them Dataerai's code:

| What | Stand-in | Used by |
|---|---|---|
| The Dataerai instance (its REST API) | `tests/acceptance/dataerai_server.py`, `DataeraiServer`, on a free loopback port | A, B |
| The instance's object store | the same file, `StorageServer` | A, B |
| The microscope | nimbus's own `MockMicroscope`, driven by [`mock_run.py`](mock_run.py) | A, B |
| Dataerai's command, `dataerai` (`auth login`, `auth logout`) | `tests/stand_in_dataerai_cli.py`, put first on `PATH` | B |
| Dataerai's SDK, the Python package `dataerai` | `tests/acceptance/stand_in_sdk.py`, put on `PYTHONPATH` | B |
| `systemd-run` and `systemctl` | the recorders `tests/stand_in_dataerai_cli.py` installs beside the command | B |
| The network between the PC and the instance | a relay on a loopback port in [`_demo.py`](_demo.py) (`Link`), cut and restored | A |

The suite has a second double of an instance, `tests/fake_dataerai.py`, for
the unit tests of the backend; the demos use the acceptance server because it
also models content, transfers and the object store.

Demo B never asks this machine's systemd for anything: nimbus's
`systemd-run --user ...` reaches the recorder, which the demo then reads to
show what was asked. The demo runs the real
`systemctl --user list-units --all 'nimbus-dataerai*'` before and after and
fails if the two differ.

Everything a demo writes is under one temporary folder (`HOME`, the site's
files, the data root, the stand-ins), removed at the end. The last step checks
that the folder is gone, that no process of the demo is running, and that the
invoking user's own `~/.nimbus` is as it was.

**Tokens.** Every token is made up and says so in its own text
(`drai_MADE-UP-demo-token-...`). None is printed: a command that is given one
shows `<made-up token, not shown>` or says it was typed. The demo looks for
each token, whole and in any run of 12 of its characters, in everything it is
about to print, and fails if it finds one; Demo B also checks that none
reached an argument or an environment variable of the stand-in command, SDK
or scheduler.

## What the demos do not show

- **A real Dataerai instance.** The stand-in answers as Dataerai's API was
  documented and measured in December 2026; it is not Dataerai. Permissions,
  quota, terms, the record types an instance really has, and TLS are not
  exercised. `nimbus check-catalog --write` against the instance a site will
  use is the proof, and `tests/test_dataerai_live.py` the test (skipped unless
  an instance is named).
- **The real device flow.** In Demo B the stand-in command prints an address
  and a code and then proceeds as though a person had approved in a browser.
  No browser, no identity provider, no token refresh, and no OS keyring are
  involved; the stand-in command's sign-out reports the failure the real one
  was measured to report where no keyring is in reach.
- **Real large uploads.** The files here are tens of kilobytes and go by one
  presigned `PUT` to the stand-in store. Dataerai's daemon, multi-part
  transfers, a stalled or resumed transfer and the 1 GiB threshold are not
  shown.
- **A real microscope.** `MockMicroscope` returns simulated frames and
  spectra; `nimbus acquire`, which needs an instrument, is not run.
- **The timer firing.** The sign-out at a booking's end is scheduled with the
  recorder, so nothing fires; an ended booking, a second person logging in,
  `nimbus login unbind=`, and Kadi are covered by the tests
  (`tests/test_personal_signin_e2e.py`), not here.
- **Windows and macOS.** Personal sign-in is Linux only, and so is Demo B.
