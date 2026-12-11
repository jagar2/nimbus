# Quickstart: from a fresh clone to a run in Dataerai

The shortest path through nimbus, in the order you would take it. The first
three sections need no microscope and no Dataerai instance, and each section
says where the full account is.

## 1. What you need

Python 3.10 or newer, and this repository. From its top folder:

```bash
pip install -e ".[dev,nxem]"
```

That one line is enough for sections 2 to 4: writing archives needs no extra,
and nor does depositing into Dataerai with a token. The extras are for these:

| Extra | What it is for |
|---|---|
| `dev` | The test suite (`pytest`), which needs no hardware |
| `nxem` | Validating an archive with `nimbus check-archive` |
| `dataerai` | Section 5 only: Dataerai's own sign-in, and large uploads through its daemon |

## 2. Five minutes with no microscope and no Dataerai

Two scripts run the real `nimbus` commands against a stand-in Dataerai
instance and nimbus's simulated microscope, and remove everything they made:

```bash
python demos/dataerai/shared_credential.py    # one token and one project for the PC
python demos/dataerai/personal_sign_in.py     # each person as themselves (Linux)
```

Each takes under ten seconds, prints every command before its output, and ends
with `Demo complete.`, or with `DEMO FAILED:` and the reason. Look for these
lines in the first one:

- `Every assumption held.` at the end of `nimbus check-catalog --write`: the
  instance does what nimbus expects, and the token may write.
- `"record_type": "stem_imaging"` and `"record_type": "eds"`: a run became a
  record, typed by its experiment.
- `ConnectionRefusedError: Connection refused`, and then the same run
  deposited once the instance is back: a failed deposit loses nothing.

In the second, look for `First Dataerai sign-in of nimbus user 'ada'`,
`"deposited_by": "ada"`, and `FAILED: PersonalSignInError: nobody is logged in`
after `nimbus logout`. [`demos/dataerai/README.md`](demos/dataerai/README.md)
says what is a stand-in, and links a transcript of one real run of each.

## 3. A first archive, with the mock microscope

nimbus's command line acquires from a real instrument only; anything else is a
Python script. `demos/dataerai/mock_run.py` is one, with `MockMicroscope` in
place of the instrument. It needs a data root, for which there is no default:

```bash
export NIMBUS_DATA_ROOT=~/nimbus-data
export NIMBUS_OPERATOR="Your Name"
python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-tio2-20260808-01
```

It prints `experiment: single_frame on MockMicroscope` and, after
`directory :`, the run directory. In that folder are `acquisition.nxs` (the
NXem archive), `preview.png`, `run.json` (the manifest) and `store.zarr` (the
working store). Check the archive before relying on it:

```bash
nimbus check-archive <run directory>
```

One finding, `AXISNAME_indices`, is reported as a known defect in the
validator and not in the file. With no catalogue configured the run is
archived and nothing is sent anywhere. For a real instrument, follow
[A first archive](README.md#a-first-archive) in the README, after reading
[`SAFETY.md`](SAFETY.md).

## 4. Deposit into Dataerai with a shared credential

This is one token and one project for the whole control PC. An administrator
of the Dataerai instance must first have given the token's account a project
it may write to; [`DEPLOYMENT.md`](DEPLOYMENT.md#depositing-into-dataerai)
lists what that takes. Make a token with read and write in Dataerai's web app,
then set three variables:

```bash
export NIMBUS_CATALOG_BACKEND=dataerai
export NIMBUS_CATALOG_HOST=https://dataerai.example.org
export NIMBUS_CATALOG_PAT=<your token>
```

The other two are IDs, and `nimbus check-catalog --places` lists them for you:
set the project, and run it again to see that project's collections. Then
check the instance, reading only and then writing:

```bash
nimbus check-catalog --places          # the projects the token can see
export NIMBUS_CATALOG_DATAERAI_PROJECT=<project ID>
nimbus check-catalog --places          # and now that project's collections
export NIMBUS_CATALOG_DATAERAI_COLLECTION=<parent collection ID>
nimbus check-catalog                   # reads only: where deposits will land
nimbus check-catalog --write           # proves that the token may write
```

The collection is a parent: each sample's runs go in a collection of the
sample's name under it. `--write` makes two small test records, moves them to
Dataerai's Trash, and must end with `Every assumption held.` Until it has, do
not trust deposits to that instance. Then deposit the run from section 3:

```bash
nimbus deposit <run directory>
```

Success ends with `deposited as <the record's identifier>` and status 0;
`run.json` then holds that identifier under `deposit`, with `"error": null`.
A failure is a line that begins `FAILED:`, and status 1, for example:

```text
FAILED: DataeraiError: could not reach http://127.0.0.1:<instance> for GET /api/assets/ after 4 tries: ConnectionRefusedError: Connection refused
```

**The run always stays on disk.** A failed deposit costs nothing of the run:
the manifest records the error, and `nimbus deposit <run directory>` can be
run as often as needed. From now on every run made with these variables set
deposits itself when it finishes, and one that could not says how to retry.

## 5. Each person as themselves (personal sign-in)

With a shared credential Dataerai cannot say who deposited. With personal
sign-in each person signs in to Dataerai as themselves at `nimbus login` and
picks the project their runs go into.

**The administrator, once.** Install the `dataerai` extra, turn the switch on,
and unset the shared token and the two IDs, which are refused by name here:

```bash
pip install -e ".[dev,dataerai]"
export NIMBUS_CATALOG_BACKEND=dataerai
export NIMBUS_CATALOG_HOST=https://dataerai.example.org
export NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1
export NIMBUS_USERS_FILE=/srv/nimbus/users.json
unset NIMBUS_CATALOG_PAT NIMBUS_CATALOG_DATAERAI_PROJECT NIMBUS_CATALOG_DATAERAI_COLLECTION
```

The site's projects are listed in `dataerai-projects.json` beside the user
list (or in the file `NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE` names). A name is
what a person types at login:

```json
{
  "battery": {"project": "<project ID>", "collection": "<parent collection ID>"}
}
```

To find the IDs, log in without `project=`, which is taken only while that
file does not exist, and list what your account can see:

```bash
nimbus login username=<you> walltime=30m
nimbus check-catalog --places
nimbus check-catalog --places --project <project ID>
```

Write the file from those IDs, log in again with `project=`, and prove a
deposit there with `nimbus check-catalog --write`. Then each person, each
session:

```bash
nimbus login username=<you> walltime=4h project=battery
python demos/dataerai/mock_run.py --sample-id fkf-tio2-20260808-01
nimbus deposit <run directory>
nimbus logout
```

`nimbus login` runs Dataerai's own sign-in, which gives an address and a code
to enter in a browser on any device. The first time, it asks a new user's name
and e-mail address, shows the Dataerai account, and asks you to type `yes` to
bind that account to your nimbus username. A run made while you are logged in
deposits itself into your project, so `nimbus deposit` is for a run that was
kept. `nimbus logout` signs you out of Dataerai on the PC, and so does a job
scheduled for the end of the booking.

**What is refused.** A sign-in that is another Dataerai account than the one
your username is bound to is refused, naming both accounts, and nothing is
sent with it. A run is never deposited a second time somewhere else: one
deposited before the switch was turned on is refused until you say where it
belongs, once, with `nimbus deposit <run directory> --project <name>`, and a
run whose manifest names a project goes there whatever your session's is. With
nobody logged in nothing is sent, and the run is archived and kept.

**What a site must know.** Personal sign-in is Linux only. Everyone at the PC
is the same operating-system account, so it keeps deposits apart and
attributable and does not protect one person's stored sign-in from another at
the keyboard: log out when leaving. Signing out removes the sign-in from the
PC and does not revoke the token on the server. The whole account is in
[`DEPLOYMENT.md`](DEPLOYMENT.md#personal-sign-in-to-dataerai), with
[the limits](DEPLOYMENT.md#personal-sign-in-where-a-sign-in-is-kept-and-the-limits-of-that).

## 6. When something goes wrong

Each message names what to fix: a variable at fault is named at the start of
its line. These are the likeliest, as nimbus prints them:

| The message says | Do this |
|---|---|
| `No data root given and NIMBUS_DATA_ROOT is not set.` | Set `NIMBUS_DATA_ROOT` to the folder runs are to be written under |
| `No catalog configured.` or `No catalog is configured` | Set `NIMBUS_CATALOG_HOST`, with `NIMBUS_CATALOG_BACKEND=dataerai` |
| `NIMBUS_CATALOG_DATAERAI_PROJECT: is not set.` | Run `nimbus check-catalog --places` and set the ID it lists |
| `could not reach <host> for GET ...` | The instance is out of reach. The run is on disk: run `nimbus deposit <run directory>` when it is back |
| `The token was refused or has expired` | Make a new token in Dataerai's web app and set it in `NIMBUS_CATALOG_PAT` |
| `nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in.` | Run `nimbus login username=<you> walltime=4h project=<name>`, then `nimbus deposit <run directory>` |

## 7. Where next

| | |
|---|---|
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Every variable, what an administrator of a Dataerai instance must have done, the limits, and the microscope-PC install |
| [`README.md`](README.md) | What nimbus is, the install, and a first archive on a real instrument |
| [`llm.md`](llm.md) | The package map: where each thing lives, and why it is built as it is |
| [`demos/dataerai/`](demos/dataerai/README.md) | The two demos of section 2, with their transcripts |
| [`SAFETY.md`](SAFETY.md) | What needs a scientist present. Read it before running anything on an instrument |
