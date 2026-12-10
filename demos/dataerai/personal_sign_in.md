# Demo B: personal sign-in to Dataerai, a project for each session (mock)

The output of one real run of `demos/dataerai/personal_sign_in.py`, step by step: the sentences before each block are the script's own, and each block is what the script printed. Nothing here was written by hand. Only what differs from one run to the next is replaced by a name: the temporary folder (`<tmp>`), this checkout (`<repo>`), loopback ports (`<instance>`, `<storage>`, ...), the identifiers the stand-in instance made up (`<uuid-1>`, ...; the same name is the same identifier throughout), run names (`run-<time>-1`, ...) and the hash of one in a record's identifier (`-r<hash-1>`, ...), SHA-256 checksums (`<sha256-1>`, ...), the digits of the systemd unit's name, and times and times left (`<time>`).

Regenerate it with `UV_NO_SYNC=1 uv run python demos/dataerai/personal_sign_in.py --transcript demos/dataerai/personal_sign_in.md`.

One shared control PC, two people, two projects. With personal sign-in on, each person signs in to Dataerai as themselves at `nimbus login`, picks the project their runs go into, and is signed out at `nimbus logout`. The instance, Dataerai's command and SDK, and systemd's scheduler are stand-ins; the microscope is nimbus's MockMicroscope; the commands are nimbus's own.

## 1. The site's configuration, and its list of two projects

What an administrator sets up once: the switch, no shared token and no PC-wide project, and `dataerai-projects.json` beside the user list. `PATH` and `PYTHONPATH` here are what stands for `pip install 'nimbus[dataerai]'`: they put the stand-in `dataerai` command and SDK (and the stand-in `systemd-run` and `systemctl`) where nimbus finds them.

```text
export NIMBUS_DATA_ROOT=<tmp>/data
export NIMBUS_USERS_FILE=<tmp>/site/users.json
export NIMBUS_CATALOG_BACKEND=dataerai
export NIMBUS_CATALOG_HOST=http://127.0.0.1:<instance>
export NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1
export PYTHONPATH=<tmp>/stand-ins/sdk
export PATH=<tmp>/stand-ins/bin:$PATH

$ cat <tmp>/site/dataerai-projects.json
{
  "battery": {
    "project": "aaaaaaaa-0000-4000-8000-00000000000a",
    "collection": "aaaaaaaa-0000-4000-8000-0000000000c1"
  },
  "catalysis": {
    "project": "bbbbbbbb-0000-4000-8000-00000000000b",
    "collection": "bbbbbbbb-0000-4000-8000-0000000000c2"
  }
}
[exit status 0]

$ systemctl --user list-units --all 'nimbus-dataerai*'
# this machine's real systemctl, before the demo
  UNIT LOAD ACTIVE SUB DESCRIPTION

0 loaded units listed.
To show all installed unit files use 'systemctl list-unit-files'.
```

## 2. A run from before personal sign-in was turned on

For later: one run made and deposited the old way, with the PC's shared token into the PC-wide project (the switch unset for this one command). Its manifest names no person and no place.

```text
$ env -u NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN NIMBUS_CATALOG_PAT='<made-up token, not shown>' NIMBUS_CATALOG_DATAERAI_PROJECT=aaaaaaaa-0000-4000-8000-00000000000a NIMBUS_CATALOG_DATAERAI_COLLECTION=aaaaaaaa-0000-4000-8000-0000000000c1 python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-tio2-20260808-01
experiment: single_frame on MockMicroscope
directory : <tmp>/data/fkf-tio2-20260808-01/run-<time>-1
warning   : NIMBUS_OPERATOR is not set, so this archive will not record who acquired it. On a shared instrument that makes a run untraceable to a person afterwards. Set it once per session:

    export NIMBUS_OPERATOR="Your Name"
    export NIMBUS_OPERATOR_ORCID="0000-0000-0000-0000"   # optional

Warned once per process, not per acquisition.
[exit status 0]

# <tmp>/data/fkf-tio2-20260808-01/run-<time>-1/run.json, the keys run_id, acquired_by, dataerai, deposit:
{
  "acquired_by": "<not in the manifest>",
  "dataerai": "<not in the manifest>",
  "deposit": {
    "error": null,
    "identifier": "fkf-tio2-20260808-01-r<hash-1>"
  },
  "run_id": "run-<time>-1"
}
```

## 3. With nobody logged in, a run is archived and not deposited

Personal sign-in is on and nobody has logged in. The acquisition completes and is archived; nothing is sent to the instance, and the manifest says why the run was not deposited.

```text
$ python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-au-20260819-02
experiment: single_frame on MockMicroscope
directory : <tmp>/data/fkf-au-20260819-02/run-<time>-2
warning   : NIMBUS_OPERATOR is not set, so this archive will not record who acquired it. On a shared instrument that makes a run untraceable to a person afterwards. Set it once per session:

    export NIMBUS_OPERATOR="Your Name"
    export NIMBUS_OPERATOR_ORCID="0000-0000-0000-0000"   # optional

Warned once per process, not per acquisition.
warning   : the run was archived, but depositing it into the catalog failed: PersonalSignInError: nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.. The archive is at <tmp>/data/fkf-au-20260819-02/run-<time>-2. Retry with: nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-2
[exit status 0]

# the run on disk, <tmp>/data/fkf-au-20260819-02/run-<time>-2:
acquisition.nxs  preview.png  run.json  store.zarr
# <tmp>/data/fkf-au-20260819-02/run-<time>-2/run.json, the keys run_id, complete, acquired_by, dataerai, deposit:
{
  "acquired_by": "<not in the manifest>",
  "complete": true,
  "dataerai": "<not in the manifest>",
  "deposit": {
    "error": "PersonalSignInError: nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.",
    "identifier": null
  },
  "run_id": "run-<time>-2"
}
# requests the instance received meanwhile: 0
```

## 4. Ada logs in for the project battery

`nimbus login` runs Dataerai's own sign-in (its device flow: an address and a code; the stand-in command plays the person approving in a browser), asks the instance whose the sign-in is, and, this being Ada's first, asks her to confirm the binding of the nimbus user to that Dataerai account. It schedules her sign-out for the end of the booking.

```text
$ nimbus login username=ada walltime=1h project=battery
# typed: yes, at the question about the binding
Signing ada in to Dataerai at http://127.0.0.1:<instance>, with Dataerai's own sign-in:
  To complete sign-in, open the following URL on any device:
    http://127.0.0.1:<instance>/activate/
    Enter code: O5Z5-NTPM
  Waiting for authorization...
  Logged in as ada@example.org

First Dataerai sign-in of nimbus user 'ada' (Ada Lovelace) at http://127.0.0.1:<instance>.
  The sign-in is the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111).
  Binding it means: from now on only that account may deposit as 'ada' from this site, and any other is refused.
  Bind them? Type yes to bind:   bound, in <tmp>/site/users.json

logged in for 1:00:00
  ada — Ada Lovelace
           ada@fkf.example
           ORCID 0000-0002-1825-0097
  Dataerai: signed in as Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111)
  project → battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1)
  sign-out → scheduled for the end of the booking, in <time> (a timer of this OS account's systemd, nimbus-dataerai-sign-out-<digits>; it counts time the PC is running, so a PC that is suspended signs out that much later)
  data →   <tmp>/data/ada/
[exit status 0]

# what nimbus asked the scheduler for (the stand-in systemd-run recorded it; this machine's systemd was not asked):
[
  "--user",
  "--unit=nimbus-dataerai-sign-out-<digits>",
  "--on-active=3605s",
  "...",
  "logout",
  "--expired"
]
$ stat -c '%a %n' <tmp>/home/.nimbus/dataerai/ada <tmp>/home/.nimbus/dataerai/ada/dataerai/credentials
700 <tmp>/home/.nimbus/dataerai/ada
600 <tmp>/home/.nimbus/dataerai/ada/dataerai/credentials
[exit status 0]
```

## 5. Who is logged in, and where deposits will go

`nimbus login` alone says who, which project, the time left and whether the Dataerai sign-in still holds. `nimbus check-catalog` adds the sign-in store and that the binding holds, and `--places` lists what Ada's account can see.

```text
$ nimbus login
session: <time> remaining
  ada — Ada Lovelace
           ada@fkf.example
           ORCID 0000-0002-1825-0097
  project: battery
  Dataerai: signed in at http://127.0.0.1:<instance> as Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111), the account ada is bound to
           sign-in store <tmp>/home/.nimbus/dataerai/ada
[exit status 0]

$ nimbus check-catalog
catalog: http://127.0.0.1:<instance> (Dataerai)
personal sign-in: on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1): each deposit goes with the logged-in person's own Dataerai sign-in.
logged in: ada — Ada Lovelace
project: battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1), from the site's list (NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE: <tmp>/site/dataerai-projects.json)
bound to: the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111) at http://127.0.0.1:<instance>
sign-in store: <tmp>/home/.nimbus/dataerai/ada
token: from ada's own Dataerai sign-in, in their store on this PC

[0] is the token accepted?
    OK — the token was accepted (from ada's own Dataerai sign-in, in their store on this PC); it is the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111), the one ada is bound to: the binding holds.
      This does not prove the token may write: a token without the write
      scope is refused at the first deposit.

[1] can the token see the project (the session's project 'battery')?
    OK — aaaaaaaa-0000-4000-8000-00000000000a: Battery

[2] can the token see the parent collection (the parent collection of 'battery')?
    OK — aaaaaaaa-0000-4000-8000-0000000000c1: Battery runs, owned by that project, is the parent collection.
      Each sample's runs go in a collection of the sample's name
      under it, made at that sample's first deposit; a record with
      no sample goes in the parent itself.

Large files from this control PC:
      Files at or above 1073741824 bytes (NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES)
      will go through Dataerai's daemon, which is signed in to this host as
      the token's user; smaller ones by a single upload (one presigned PUT).

==============================================================
Deposits will land at http://127.0.0.1:<instance>, in project Battery (aaaaaaaa-0000-4000-8000-00000000000a): each sample's runs in a collection of its name under the parent collection Battery runs (aaaaaaaa-0000-4000-8000-0000000000c1).
Only reads were sent. The probes that write were not run: nimbus check-catalog --write runs them. It makes two records, nimbus-selfcheck-<time>, in a collection nimbus-selfcheck under the parent, and moves the records to Dataerai's Trash at its end.
[exit status 0]

$ nimbus check-catalog --places
catalog: http://127.0.0.1:<instance> (Dataerai)
personal sign-in: on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1): each deposit goes with the logged-in person's own Dataerai sign-in.
logged in: ada — Ada Lovelace
project: battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1), from the site's list (NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE: <tmp>/site/dataerai-projects.json)
bound to: the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111) at http://127.0.0.1:<instance>
sign-in store: <tmp>/home/.nimbus/dataerai/ada
token: from ada's own Dataerai sign-in, in their store on this PC

Projects this token can see (2), for 'project' in an entry of the site's list:
  aaaaaaaa-0000-4000-8000-00000000000a  Battery  [direct]
  bbbbbbbb-0000-4000-8000-00000000000b  Catalysis  [direct]

Collections of project aaaaaaaa-0000-4000-8000-00000000000a (2), for the session's parent collection, the parent of each sample's collection:
  aaaaaaaa-0000-4000-8000-0000000000c1  Battery runs  (top level)  <- the parent in use (the session's parent collection), with 1 collection(s) under it, one for each sample, not listed
[exit status 0]
```

## 6. Ada's run deposits itself into her project, as her

A mock run while Ada is logged in. The manifest records who acquired it and the project picked, and the run's own deposit goes with Ada's sign-in into battery.

```text
$ python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-si-20260901-03
experiment: single_frame on MockMicroscope
directory : <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
[exit status 0]

# <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3/run.json, the keys run_id, acquired_by, dataerai, deposit:
{
  "acquired_by": "ada",
  "dataerai": {
    "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
    "host": "http://127.0.0.1:<instance>",
    "project": "aaaaaaaa-0000-4000-8000-00000000000a",
    "project_name": "battery"
  },
  "deposit": {
    "dataerai": {
      "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
      "host": "http://127.0.0.1:<instance>",
      "project": "aaaaaaaa-0000-4000-8000-00000000000a",
      "project_name": "battery"
    },
    "deposited_by": "ada",
    "error": null,
    "identifier": "fkf-si-20260901-03-r<hash-2>"
  },
  "run_id": "run-<time>-3"
}
```

## 7. The asset says who deposited, who acquired, and the project

Read straight from the stand-in's memory: the new record lies in the project Battery, and its metadata key `nimbus_deposit` names the depositor (nimbus user and Dataerai account), the acquirer, and the project. Every request of that deposit carried Ada's token.

```text
# the record of Ada's run, as the stand-in instance holds it:
{
  "id (assigned by the instance)": "<uuid-1>",
  "in the collection": "fkf-si-20260901-03",
  "in the project": "Battery",
  "metadata.nimbus_deposit": {
    "acquired_by": {
      "name": "Ada Lovelace",
      "orcid": "0000-0002-1825-0097",
      "username": "ada"
    },
    "deposited_by": {
      "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
      "username": "ada"
    },
    "depositors": [
      {
        "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
        "username": "ada",
        "utc": "<time>"
      }
    ],
    "project": "battery"
  },
  "record_type": "stem_imaging",
  "title": "fkf-si-20260901-03-r<hash-2>"
}
# whose token the requests of that deposit carried:
[
  "Ada's token"
]
```

## 8. Another Dataerai account under Ada's nimbus user is refused

Someone signs Bob's Dataerai account in to Ada's store by hand, with Dataerai's own command. The next deposit asks the instance whose the sign-in is, finds it is not the account Ada is bound to, sends nothing else, names both accounts, signs the store out, and leaves the run on disk. Its manifest is as it was: not deposited (a refused `nimbus deposit` that made no record rewrites nothing).

```text
$ XDG_CONFIG_HOME=<tmp>/home/.nimbus/dataerai/ada DBUS_SESSION_BUS_ADDRESS=unix:path=<tmp>/home/.nimbus/dataerai/ada/no-keyring-bus dataerai auth login --server http://127.0.0.1:<instance> --pat-stdin
# typed: Bob's made-up token, on standard input
Logged in with a personal access token as bob@example.org.
[exit status 0]

$ nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-2
depositing run-<time>-2 (fkf-au-20260819-02) from <tmp>/data/fkf-au-20260819-02/run-<time>-2 ...
  as ada, into the project battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1)
  note: the run's manifest names no project, so it is deposited into the session's, 'battery'.
<repo>/src/nimbus/runs/storage.py:728: RuntimeWarning: the run was archived, but depositing it into the catalog failed: PersonalSignInError: the Dataerai sign-in is not the account of 'ada'. nimbus user 'ada' is bound to the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111) at http://127.0.0.1:<instance>, and the sign-in in their store is the account Bob Burnell (22222222-bbbb-4bbb-8bbb-222222222222). Nothing was sent with it. Sign in as the bound account; if the binding itself is wrong, an administrator removes it with `nimbus login unbind=ada`. ada: signed out of Dataerai on this PC: Dataerai's own sign-out (`dataerai auth logout`) reported a failure, and nimbus removed the stored sign-in itself; the sign-in is gone from this PC. It was not revoked on the server: Dataerai's sign-out removes the stored sign-in only, so a token copied elsewhere works until it expires or is revoked in Dataerai's web app (Settings, Security).. The archive is at <tmp>/data/fkf-au-20260819-02/run-<time>-2. Retry with: nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-2
  return failed(exc)
FAILED: PersonalSignInError: the Dataerai sign-in is not the account of 'ada'. nimbus user 'ada' is bound to the Dataerai account Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111) at http://127.0.0.1:<instance>, and the sign-in in their store is the account Bob Burnell (22222222-bbbb-4bbb-8bbb-222222222222). Nothing was sent with it. Sign in as the bound account; if the binding itself is wrong, an administrator removes it with `nimbus login unbind=ada`. ada: signed out of Dataerai on this PC: Dataerai's own sign-out (`dataerai auth logout`) reported a failure, and nimbus removed the stored sign-in itself; the sign-in is gone from this PC. It was not revoked on the server: Dataerai's sign-out removes the stored sign-in only, so a token copied elsewhere works until it expires or is revoked in Dataerai's web app (Settings, Security).
[exit status 1]

# everything the instance received from that command:
[
  "GET /api/me/  (Bob's token)"
]
# the run on disk, <tmp>/data/fkf-au-20260819-02/run-<time>-2:
acquisition.nxs  preview.png  run.json  store.zarr
# <tmp>/data/fkf-au-20260819-02/run-<time>-2/run.json, the keys run_id, complete, deposit:
{
  "complete": true,
  "deposit": {
    "error": "PersonalSignInError: nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.",
    "identifier": null
  },
  "run_id": "run-<time>-2"
}
# Ada's sign-in store still holds a sign-in: no, it was signed out
```

## 9. Ada signs in again, and the kept run is deposited

This time with a personal access token of her own (`signin=pat`: read from standard input, never an argument or a variable). The account is the one she is bound to, so nothing is asked, and `nimbus deposit` sends the run kept since step 3 into her session's project.

```text
$ nimbus login username=ada walltime=1h project=battery signin=pat
# typed: Ada's made-up token, on standard input

logged in for 1:00:00
  ada — Ada Lovelace
           ada@fkf.example
           ORCID 0000-0002-1825-0097
  Dataerai: signed in as Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111)
  project → battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1)
  sign-out → scheduled for the end of the booking, in <time> (a timer of this OS account's systemd, nimbus-dataerai-sign-out-<digits>; it counts time the PC is running, so a PC that is suspended signs out that much later)
  data →   <tmp>/data/ada/
[exit status 0]

$ nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-2
depositing run-<time>-2 (fkf-au-20260819-02) from <tmp>/data/fkf-au-20260819-02/run-<time>-2 ...
  as ada, into the project battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1)
  note: the run's manifest names no project, so it is deposited into the session's, 'battery'.
deposited as fkf-au-20260819-02-r<hash-3>
[exit status 0]

# <tmp>/data/fkf-au-20260819-02/run-<time>-2/run.json, the keys run_id, dataerai, deposit:
{
  "dataerai": {
    "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
    "host": "http://127.0.0.1:<instance>",
    "project": "aaaaaaaa-0000-4000-8000-00000000000a",
    "project_name": "battery"
  },
  "deposit": {
    "dataerai": {
      "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
      "host": "http://127.0.0.1:<instance>",
      "project": "aaaaaaaa-0000-4000-8000-00000000000a",
      "project_name": "battery"
    },
    "deposited_by": "ada",
    "error": null,
    "identifier": "fkf-au-20260819-02-r<hash-3>"
  },
  "run_id": "run-<time>-2"
}
```

## 10. A run already deposited is not deposited somewhere else

Ada extends her booking and picks catalysis. The run of step 2 was deposited with the shared token and its manifest names no place, so the session's project may not be where its record lies: the deposit is refused and nothing is sent.

```text
$ nimbus login username=ada walltime=2h project=catalysis

logged in for 2:00:00
  ada — Ada Lovelace
           ada@fkf.example
           ORCID 0000-0002-1825-0097
  Dataerai: signed in as Ada Lovelace (11111111-aaaa-4aaa-8aaa-111111111111)
  project → catalysis (project bbbbbbbb-0000-4000-8000-00000000000b, parent collection bbbbbbbb-0000-4000-8000-0000000000c2)
  sign-out → scheduled for the end of the booking, in <time> (a timer of this OS account's systemd, nimbus-dataerai-sign-out-<digits>; it counts time the PC is running, so a PC that is suspended signs out that much later)
  data →   <tmp>/data/ada/
[exit status 0]

$ nimbus deposit <tmp>/data/fkf-tio2-20260808-01/run-<time>-1
depositing run-<time>-1 (fkf-tio2-20260808-01) from <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 ...
FAILED: this run was deposited before (as fkf-tio2-20260808-01-r<hash-1>) and its manifest does not say into which Dataerai project: it was deposited with this PC's shared credential (personal sign-in off), or into another catalogue. The session's project may not be where it lies, and nimbus does not deposit a run a second time somewhere else. Say where it belongs, by a name of the site's list: nimbus deposit <run> --project <name>. If it lies in the project and parent collection this PC deposited into then (NIMBUS_CATALOG_DATAERAI_PROJECT and NIMBUS_CATALOG_DATAERAI_COLLECTION as they were set), that place has to be in the site's list (NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE) under a name first: an administrator adds it. If it was never deposited into this Dataerai instance, name the project it is to go into. Nothing was sent.
[exit status 1]

# requests the instance received from that command: 0
```

## 11. Saying where it belongs, once: --project

`nimbus deposit <run> --project battery` names the place of the site's list the record lies in. It is the same record, not a second one, and the manifest records the place from then on; naming another place afterwards is refused.

```text
$ nimbus deposit <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 --project battery
depositing run-<time>-1 (fkf-tio2-20260808-01) from <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 ...
  into the project battery, as --project says; the manifest named none, and records it from now on
  as ada, into the project battery (project aaaaaaaa-0000-4000-8000-00000000000a, parent collection aaaaaaaa-0000-4000-8000-0000000000c1)
  note: the run was acquired for the project 'battery' and is deposited there; the session's project is 'catalysis', and is not used for it.
deposited as fkf-tio2-20260808-01-r<hash-1>
[exit status 0]

# <tmp>/data/fkf-tio2-20260808-01/run-<time>-1/run.json, the keys run_id, dataerai, deposit:
{
  "dataerai": {
    "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
    "host": "http://127.0.0.1:<instance>",
    "project": "aaaaaaaa-0000-4000-8000-00000000000a",
    "project_name": "battery"
  },
  "deposit": {
    "dataerai": {
      "collection": "aaaaaaaa-0000-4000-8000-0000000000c1",
      "host": "http://127.0.0.1:<instance>",
      "project": "aaaaaaaa-0000-4000-8000-00000000000a",
      "project_name": "battery"
    },
    "deposited_by": "ada",
    "error": null,
    "identifier": "fkf-tio2-20260808-01-r<hash-1>"
  },
  "run_id": "run-<time>-1"
}
# records the instance holds: 3 before that command, 3 after
$ nimbus deposit <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 --project catalysis
depositing run-<time>-1 (fkf-tio2-20260808-01) from <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 ...
FAILED: the run's manifest already names the Dataerai place it belongs in, and it is not the project catalysis that --project names. nimbus does not deposit a run a second time somewhere else; a record is moved in Dataerai itself. Nothing was sent.
[exit status 1]
```

## 12. The shared credential and the PC-wide project are refused in this mode

With the switch on, a set `NIMBUS_CATALOG_PAT` or `NIMBUS_CATALOG_DATAERAI_PROJECT` stops the command, naming the variable: a deposit that quietly went with the PC's token is what the mode exists to end. Nothing is sent.

```text
$ NIMBUS_CATALOG_PAT='<made-up token, not shown>' nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
depositing run-<time>-3 (fkf-si-20260901-03) from <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3 ...
<repo>/src/nimbus/tools/deposit.py:139: RuntimeWarning: the run was archived, but depositing it into the catalog failed: CatalogConfigError: NIMBUS_CATALOG_PAT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1. It is one credential for everyone at this control PC, and with personal sign-in each deposit goes with the signed-in person's own. Unset it (its value is not repeated here); each person signs in with nimbus login. Nothing was sent.. The archive is at <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3. Retry with: nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
  outcome = deposit_run(
FAILED: CatalogConfigError: NIMBUS_CATALOG_PAT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1. It is one credential for everyone at this control PC, and with personal sign-in each deposit goes with the signed-in person's own. Unset it (its value is not repeated here); each person signs in with nimbus login. Nothing was sent.
[exit status 1]

$ NIMBUS_CATALOG_PAT='<made-up token, not shown>' nimbus check-catalog
The catalogue is misconfigured, and nothing was sent.
  NIMBUS_CATALOG_PAT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1. It is one credential for everyone at this control PC, and with personal sign-in each deposit goes with the signed-in person's own. Unset it (its value is not repeated here); each person signs in with nimbus login. Nothing was sent.
[exit status 2]

$ NIMBUS_CATALOG_DATAERAI_PROJECT=bbbbbbbb-0000-4000-8000-00000000000b nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
depositing run-<time>-3 (fkf-si-20260901-03) from <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3 ...
<repo>/src/nimbus/tools/deposit.py:139: RuntimeWarning: the run was archived, but depositing it into the catalog failed: CatalogConfigError: NIMBUS_CATALOG_DATAERAI_PROJECT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1. With personal sign-in the project and its parent collection are the ones a person picks at nimbus login project=<name>, from the site's list (NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE). Unset it, and put the place in that list. Nothing was sent.. The archive is at <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3. Retry with: nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
  outcome = deposit_run(
FAILED: CatalogConfigError: NIMBUS_CATALOG_DATAERAI_PROJECT: is set while NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN is 1. With personal sign-in the project and its parent collection are the ones a person picks at nimbus login project=<name>, from the site's list (NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE). Unset it, and put the place in that list. Nothing was sent.
[exit status 1]

# requests the instance received from those three commands: 0
```

## 13. nimbus logout removes the sign-in

`nimbus logout` runs Dataerai's own sign-out, checks that the stored sign-in is gone, takes the scheduled sign-out back, and ends the session. The stand-in command ends as the real one was measured to where no keyring is in reach: it removes the file and still reports a failure, so nimbus says it made sure itself.

```text
$ nimbus logout
ada: signed out of Dataerai on this PC: Dataerai's own sign-out (`dataerai auth logout`) reported a failure, and nimbus removed the stored sign-in itself; the sign-in is gone from this PC. It was not revoked on the server: Dataerai's sign-out removes the stored sign-in only, so a token copied elsewhere works until it expires or is revoked in Dataerai's web app (Settings, Security).
logged out ada
[exit status 0]

$ find <tmp>/home/.nimbus | sort
<tmp>/home/.nimbus
<tmp>/home/.nimbus/dataerai
<tmp>/home/.nimbus/dataerai/ada
<tmp>/home/.nimbus/dataerai/ada/dataerai
<tmp>/home/.nimbus/dataerai/ada/sdk.lock
<tmp>/home/.nimbus/dataerai/.login.lock
[exit status 0]

# what nimbus asked the scheduler for at logout (the stand-in systemctl recorded it):
[
  "systemctl --user --quiet stop nimbus-dataerai-sign-out-<digits>.timer",
  "systemctl --user --quiet stop nimbus-dataerai-sign-out-<digits>.service"
]
```

## 14. With nobody logged in, a deposit is refused and the run is kept

The sign-in is gone and is not used: `nimbus deposit` ends with status 1, says to log in, and sends nothing. The run is on disk as it was.

```text
$ nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
depositing run-<time>-3 (fkf-si-20260901-03) from <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3 ...
<repo>/src/nimbus/tools/deposit.py:139: RuntimeWarning: the run was archived, but depositing it into the catalog failed: PersonalSignInError: nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.. The archive is at <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3. Retry with: nimbus deposit <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3
  outcome = deposit_run(
FAILED: PersonalSignInError: nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.
[exit status 1]

# the run on disk, <tmp>/data/ada/fkf-si-20260901-03/run-<time>-3:
acquisition.nxs  preview.png  run.json  store.zarr
# requests the instance received from that command: 0
$ nimbus check-catalog
catalog: http://127.0.0.1:<instance> (Dataerai)
personal sign-in: on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1): each deposit goes with the logged-in person's own Dataerai sign-in.
  nobody is logged in, and with personal sign-in a deposit goes with the logged-in person's own Dataerai sign-in. Log in with `nimbus login username=<you> walltime=4h project=<project>`, which runs Dataerai's own sign-in into a store of your own. Nothing was sent.
[exit status 1]
```

## 15. What the instance holds at the end, and this machine's systemd

Three records, all in Battery, none in Catalysis, each naming Ada as its depositor; only the run she acquired while logged in names an acquirer. No token reached an argument or a variable of Dataerai's command, its SDK or the scheduler, and this machine's own systemd has the units it had.

```text
# the records of the stand-in instance:
[
  {
    "id (assigned by the instance)": "<uuid-2>",
    "in the collection": "fkf-tio2-20260808-01",
    "in the project": "Battery",
    "metadata.nimbus_deposit": {
      "acquired_by": {},
      "deposited_by": {
        "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
        "username": "ada"
      },
      "depositors": [
        {
          "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
          "username": "ada",
          "utc": "<time>"
        }
      ],
      "project": "battery"
    },
    "record_type": "stem_imaging",
    "title": "fkf-tio2-20260808-01-r<hash-1>"
  },
  {
    "id (assigned by the instance)": "<uuid-1>",
    "in the collection": "fkf-si-20260901-03",
    "in the project": "Battery",
    "metadata.nimbus_deposit": {
      "acquired_by": {
        "name": "Ada Lovelace",
        "orcid": "0000-0002-1825-0097",
        "username": "ada"
      },
      "deposited_by": {
        "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
        "username": "ada"
      },
      "depositors": [
        {
          "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
          "username": "ada",
          "utc": "<time>"
        }
      ],
      "project": "battery"
    },
    "record_type": "stem_imaging",
    "title": "fkf-si-20260901-03-r<hash-2>"
  },
  {
    "id (assigned by the instance)": "<uuid-3>",
    "in the collection": "fkf-au-20260819-02",
    "in the project": "Battery",
    "metadata.nimbus_deposit": {
      "acquired_by": {},
      "deposited_by": {
        "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
        "username": "ada"
      },
      "depositors": [
        {
          "dataerai_user_id": "11111111-aaaa-4aaa-8aaa-111111111111",
          "username": "ada",
          "utc": "<time>"
        }
      ],
      "project": "battery"
    },
    "record_type": "stem_imaging",
    "title": "fkf-au-20260819-02-r<hash-3>"
  }
]
# every recorded run of the stand-in dataerai command, systemd-run and systemctl, and every call of the stand-in SDK: no token in any argument or environment variable
$ systemctl --user list-units --all 'nimbus-dataerai*'
# this machine's real systemctl, after the demo
  UNIT LOAD ACTIVE SUB DESCRIPTION

0 loaded units listed.
To show all installed unit files use 'systemctl list-unit-files'.
```

## 16. Nothing is left behind

The stand-ins are stopped and the temporary folder is removed; the demo then checks that no process of its own is running, that the invoking user's own ~/.nimbus is as it was, and that no token reached the output.

```text
# no process of the demo is running
# <tmp> is removed
# the invoking user's own ~/.nimbus: there was none, and there is none
# 5 made-up token(s) were looked for in every line printed above, whole and in any run of 12 of their characters, in either letter case: none was found
```
