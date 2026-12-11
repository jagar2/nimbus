"""Demo B: each person deposits into Dataerai as themselves, into the project they pick.

Run it from the repository's top:

    UV_NO_SYNC=1 uv run python demos/dataerai/personal_sign_in.py

No Dataerai instance, no Dataerai software and no microscope are involved:
see ``README.md`` beside this file for what is a stand-in and what is nimbus's
own code.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _demo import (
    Canned,
    DataeraiServer,
    Demo,
    DemoFailed,
    Received,
    StorageServer,
    main,
)

from tests.acceptance.stand_in_sdk import DAEMON_TOKEN
from tests.acceptance.stand_in_sdk import install as install_sdk
from tests.stand_in_dataerai_cli import install as install_cli

TITLE = "Demo B: personal sign-in to Dataerai, a project for each session (mock)"

#: Made up, and say so. The demo never prints one. They begin ``drai_``
#: because Dataerai's command takes no token that does not.
TOKEN_ADA = "drai_MADE-UP-demo-token-of-ada-1111-not-a-secret"
TOKEN_BOB = "drai_MADE-UP-demo-token-of-bob-2222-not-a-secret"
TOKEN_SHARED = "drai_MADE-UP-demo-token-of-the-shared-account-0000"
REFRESH_ADA = "MADE-UP-demo-refresh-token-of-ada-3333"

ADA = {"id": "11111111-aaaa-4aaa-8aaa-111111111111", "email": "ada@example.org",
       "name": "Ada Lovelace"}
BOB = {"id": "22222222-bbbb-4bbb-8bbb-222222222222", "email": "bob@example.org",
       "name": "Bob Burnell"}
SHARED = {"id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01", "email": "em-facility@example.org",
          "name": "EM Facility (shared account)"}

BATTERY = ("aaaaaaaa-0000-4000-8000-00000000000a", "aaaaaaaa-0000-4000-8000-0000000000c1")
CATALYSIS = ("bbbbbbbb-0000-4000-8000-00000000000b", "bbbbbbbb-0000-4000-8000-0000000000c2")

SWITCH = "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"


def _bearer(request: Received) -> str | None:
    values = request.header_values("Authorization")
    if len(values) == 1 and values[0].startswith("Bearer "):
        return values[0][len("Bearer "):]
    return None


class Instance:
    """The stand-in instance with three accounts, told apart by token as a real one's are."""

    def __init__(self, demo: Demo) -> None:
        self.server = demo.started(DataeraiServer(TOKEN_ADA).start(), "instance")
        self.storage = demo.started(StorageServer().start(), "storage")
        self.server.storage = self.storage
        self.accounts = {TOKEN_ADA: ADA, TOKEN_BOB: BOB, TOKEN_SHARED: SHARED}
        for token in self.accounts:
            self.server.accept_token(token)
        for (project, collection), name in ((BATTERY, "Battery"), (CATALYSIS, "Catalysis")):
            self.server.add_project(project, name)
            self.server.add_collection(collection, f"{name} runs", project)
        self.server.respond(self._me)

    def _me(self, request: Received) -> Canned | None:
        if request.path == "/api/me/" and request.method == "GET":
            account = self.accounts.get(_bearer(request) or "")
            if account is not None:
                return Canned(200, dict(account))
        return None

    def sent(self, since: int = 0) -> list[str]:
        """Each request the instance received from ``since`` on, and whose token it carried."""
        names = {TOKEN_ADA: "Ada's token", TOKEN_BOB: "Bob's token",
                 TOKEN_SHARED: "the shared token"}
        return [f"{r.method} {r.path}  ({names.get(_bearer(r) or '', 'no token it knows')})"
                for r in self.server.requests()[since:]]

    def count(self) -> int:
        return len(self.server.requests())

    def assets(self) -> list[dict[str, Any]]:
        """Every record the instance holds, with where it lies and what it says of the deposit."""
        held = []
        for asset_id, asset in self.server.assets.items():
            collection = self.server.collections.get(
                self.server.collection_of(asset_id) or "", {})
            project = self.server.projects.get(collection.get("owner_project_id") or "", {})
            held.append({
                "id (assigned by the instance)": asset_id,
                "title": asset.get("title"),
                "record_type": asset.get("record_type"),
                "in the project": project.get("name"),
                "in the collection": collection.get("title"),
                "metadata.nimbus_deposit": (asset.get("metadata") or {}).get(
                    "nimbus_deposit", "<the record has no such key>"),
            })
        return held


def body(demo: Demo) -> None:
    for token in (TOKEN_ADA, TOKEN_BOB, TOKEN_SHARED, REFRESH_ADA, DAEMON_TOKEN):
        demo.secret(token)
    demo.keep(ADA["id"], BOB["id"], SHARED["id"], *BATTERY, *CATALYSIS)
    instance = Instance(demo)
    server = instance.server
    watch = [TOKEN_ADA, TOKEN_BOB, TOKEN_SHARED, REFRESH_ADA]
    sdk = install_sdk(demo.root / "stand-ins" / "sdk", mode="environment", watch=watch)
    cli = install_cli(demo.root / "stand-ins" / "bin", sys.executable, watch=watch,
                      device={"access_token": TOKEN_ADA, "refresh_token": REFRESH_ADA})

    users = demo.site / "users.json"
    users.write_text(json.dumps({
        "ada": {"name": "Ada Lovelace", "email": "ada@fkf.example",
                "orcid": "0000-0002-1825-0097"},
        "bob": {"name": "Bob Burnell", "email": "bob@fkf.example"},
    }, indent=2) + "\n", encoding="utf-8")
    projects = demo.site / "dataerai-projects.json"
    projects.write_text(json.dumps({
        "battery": {"project": BATTERY[0], "collection": BATTERY[1]},
        "catalysis": {"project": CATALYSIS[0], "collection": CATALYSIS[1]},
    }, indent=2) + "\n", encoding="utf-8")

    demo.variables.update({
        "NIMBUS_USERS_FILE": str(users),
        "NIMBUS_CATALOG_BACKEND": "dataerai",
        "NIMBUS_CATALOG_HOST": server.url,
        SWITCH: "1",
        "PYTHONPATH": str(sdk.root),
        "PATH": f"{cli.bin}{os.pathsep}{os.environ.get('PATH', '')}",
    })
    off = {SWITCH: None, "NIMBUS_CATALOG_PAT": TOKEN_SHARED,
           "NIMBUS_CATALOG_DATAERAI_PROJECT": BATTERY[0],
           "NIMBUS_CATALOG_DATAERAI_COLLECTION": BATTERY[1]}
    store = demo.home / ".nimbus" / "dataerai" / "ada"
    credentials = store / "dataerai" / "credentials"

    demo.intro(
        "One shared control PC, two people, two projects. With personal sign-in on, each "
        "person signs in to Dataerai as themselves at `nimbus login`, picks the project "
        "their runs go into, and is signed out at `nimbus logout`. The instance, Dataerai's "
        "command and SDK, and systemd's scheduler are stand-ins; the microscope is nimbus's "
        "MockMicroscope; the commands are nimbus's own.")

    demo.step("The site's configuration, and its list of two projects",
              "What an administrator sets up once: the switch, no shared token and no "
              "PC-wide project, and `dataerai-projects.json` beside the user list. `PATH` "
              "and `PYTHONPATH` here are what stands for `pip install 'nimbus[dataerai]'`: "
              "they put the stand-in `dataerai` command and SDK (and the stand-in "
              "`systemd-run` and `systemctl`) where nimbus finds them.")
    for name, value in demo.variables.items():
        shown = value.replace(os.environ.get("PATH", "\0"), "$PATH") if name == "PATH" else value
        demo.say(f"export {name}={shown}")
    demo.say()
    demo.run(f"cat {projects}", ["cat", str(projects)])
    demo.units("before")

    demo.step("A run from before personal sign-in was turned on",
              "For later: one run made and deposited the old way, with the PC's shared "
              "token into the PC-wide project (the switch unset for this one command). Its "
              "manifest names no person and no place.")
    old_run = demo.mock_run("fkf-tio2-20260808-01", **off)
    if old_run is None:
        raise DemoFailed("the mock run named no directory")
    demo.manifest(old_run, "run_id", "acquired_by", "dataerai", "deposit")

    demo.step("With nobody logged in, a run is archived and not deposited",
              "Personal sign-in is on and nobody has logged in. The acquisition completes "
              "and is archived; nothing is sent to the instance, and the manifest says why "
              "the run was not deposited.")
    seen = instance.count()
    kept_run = demo.mock_run("fkf-au-20260819-02")
    if kept_run is None:
        raise DemoFailed("the mock run named no directory")
    demo.on_disk(kept_run)
    manifest = demo.manifest(kept_run, "run_id", "complete", "acquired_by", "dataerai",
                             "deposit")
    demo.note(f"requests the instance received meanwhile: {instance.count() - seen}")
    if instance.count() != seen or "nobody is logged in" not in manifest["deposit"]["error"]:
        raise DemoFailed("the run was not kept with nothing sent")

    demo.step("Ada logs in for the project battery",
              "`nimbus login` runs Dataerai's own sign-in (its device flow: an address and a "
              "code; the stand-in command plays the person approving in a browser), asks "
              "the instance whose the sign-in is, and, this being Ada's first, asks her to "
              "confirm the binding of the nimbus user to that Dataerai account. It "
              "schedules her sign-out for the end of the booking.")
    done = demo.nimbus("login", "username=ada", "walltime=1h", "project=battery",
                       stdin="yes\n", typed="yes, at the question about the binding")
    demo.expect(done.stdout, "Enter code:", "First Dataerai sign-in of nimbus user 'ada'",
                ADA["id"], "sign-out → scheduled")
    (job,) = cli.scheduled("systemd-run")
    demo.holds("what nimbus asked the scheduler for (the stand-in systemd-run recorded it; "
               "this machine's systemd was not asked):",
               [a for a in job["argv"] if a.startswith(("--user", "--unit=", "--on-active="))]
               + ["...", *job["argv"][-2:]])
    demo.run(f"stat -c '%a %n' {store} {credentials}",
             ["stat", "-c", "%a %n", str(store), str(credentials)])

    # The stand-in SDK's daemon, for the rest of the demo, is Ada's: signed in to
    # this instance as her account, as the daemon nimbus starts from her store is.
    server.accept_token(DAEMON_TOKEN)
    sdk.daemon(server.url, user_id=ADA["id"], user_email=ADA["email"])

    demo.step("Who is logged in, and where deposits will go",
              "`nimbus login` alone says who, which project, the time left and whether the "
              "Dataerai sign-in still holds. `nimbus check-catalog` adds the sign-in store "
              "and that the binding holds, and `--places` lists what Ada's account can see.")
    demo.nimbus("login")
    done = demo.nimbus("check-catalog")
    demo.expect(done.stdout, "personal sign-in: on", "logged in: ada", "the binding holds")
    done = demo.nimbus("check-catalog", "--places")
    demo.expect(done.stdout, BATTERY[0], CATALYSIS[0])

    demo.step("Ada's run deposits itself into her project, as her",
              "A mock run while Ada is logged in. The manifest records who acquired it and "
              "the project picked, and the run's own deposit goes with Ada's sign-in into "
              "battery.")
    seen = instance.count()
    ada_run = demo.mock_run("fkf-si-20260901-03")
    if ada_run is None:
        raise DemoFailed("the mock run named no directory")
    manifest = demo.manifest(ada_run, "run_id", "acquired_by", "dataerai", "deposit")
    if manifest.get("acquired_by") != "ada" or manifest["deposit"].get("error") is not None:
        raise DemoFailed("Ada's run was not deposited as hers")

    demo.step("The asset says who deposited, who acquired, and the project",
              "Read straight from the stand-in's memory: the new record lies in the project "
              "Battery, and its metadata key `nimbus_deposit` names the depositor (nimbus "
              "user and Dataerai account), the acquirer, and the project. Every request of "
              "that deposit carried Ada's token.")
    mine = [a for a in instance.assets() if a["in the project"] == "Battery"
            and a["metadata.nimbus_deposit"] != "<the record has no such key>"]
    if len(mine) != 1 or mine[0]["metadata.nimbus_deposit"]["deposited_by"] != {
            "username": "ada", "dataerai_user_id": ADA["id"]}:
        raise DemoFailed("the asset does not record Ada as its depositor")
    demo.holds("the record of Ada's run, as the stand-in instance holds it:", mine[0])
    carried = sorted({line.split("  (")[1].rstrip(")") for line in instance.sent(seen)})
    demo.holds("whose token the requests of that deposit carried:", carried)
    if carried != ["Ada's token"]:
        raise DemoFailed("a request of Ada's deposit carried another token")

    demo.step("Another Dataerai account under Ada's nimbus user is refused",
              "Someone signs Bob's Dataerai account in to Ada's store by hand, with "
              "Dataerai's own command. The next deposit asks the instance whose the sign-in "
              "is, finds it is not the account Ada is bound to, sends nothing else, names "
              "both accounts, signs the store out, and leaves the run on disk. Its manifest is "
              "as it was: not deposited (a refused `nimbus deposit` that made no record "
              "rewrites nothing).")
    demo.run(f"dataerai auth login --server {server.url} --pat-stdin",
             [sys.executable, str(cli.bin / "dataerai"), "auth", "login", "--server",
              server.url, "--pat-stdin"], stdin=TOKEN_BOB,
             typed="Bob's made-up token, on standard input",
             XDG_CONFIG_HOME=str(store),
             DBUS_SESSION_BUS_ADDRESS=f"unix:path={store}/no-keyring-bus")
    seen = instance.count()
    records = len(server.assets)
    done = demo.nimbus("deposit", str(kept_run), expect=1)
    demo.expect(done.stdout, ADA["id"], "Ada Lovelace", BOB["id"], "Bob Burnell")
    demo.holds("everything the instance received from that command:", instance.sent(seen))
    demo.on_disk(kept_run)
    demo.manifest(kept_run, "run_id", "complete", "deposit")
    demo.note("Ada's sign-in store still holds a sign-in: "
              + ("yes" if credentials.exists() else "no, it was signed out"))
    if ([r.split("  (")[0] for r in instance.sent(seen)] != ["GET /api/me/"]
            or len(server.assets) != records or credentials.exists()):
        raise DemoFailed("the refused deposit sent something, or left the sign-in")

    demo.step("Ada signs in again, and the kept run is deposited",
              "This time with a personal access token of her own (`signin=pat`: read from "
              "standard input, never an argument or a variable). The account is the one she "
              "is bound to, so nothing is asked, and `nimbus deposit` sends the run kept "
              "since step 3 into her session's project.")
    done = demo.nimbus("login", "username=ada", "walltime=1h", "project=battery", "signin=pat",
                       stdin=f"{TOKEN_ADA}\n",
                       typed="Ada's made-up token, on standard input")
    done = demo.nimbus("deposit", str(kept_run))
    demo.expect(done.stdout, "as ada, into the project battery")
    demo.manifest(kept_run, "run_id", "dataerai", "deposit")

    demo.step("A run already deposited is not deposited somewhere else",
              "Ada extends her booking and picks catalysis. The run of step 2 was deposited "
              "with the shared token and its manifest names no place, so the session's "
              "project may not be where its record lies: the deposit is refused and nothing "
              "is sent.")
    demo.nimbus("login", "username=ada", "walltime=2h", "project=catalysis")
    seen = instance.count()
    done = demo.nimbus("deposit", str(old_run), expect=1)
    demo.expect(done.stdout, "nimbus deposit <run> --project <name>", "Nothing was sent")
    demo.note(f"requests the instance received from that command: {instance.count() - seen}")
    if instance.count() != seen:
        raise DemoFailed("the refused deposit sent something")

    demo.step("Saying where it belongs, once: --project",
              "`nimbus deposit <run> --project battery` names the place of the site's list "
              "the record lies in. It is the same record, not a second one, and the manifest "
              "records the place from then on; naming another place afterwards is refused.")
    records = len(server.assets)
    demo.nimbus("deposit", str(old_run), "--project", "battery")
    manifest = demo.manifest(old_run, "run_id", "dataerai", "deposit")
    demo.note(f"records the instance holds: {records} before that command, "
              f"{len(server.assets)} after")
    if len(server.assets) != records or manifest["dataerai"]["project_name"] != "battery":
        raise DemoFailed("--project made a second record, or the manifest names no place")
    seen = instance.count()
    done = demo.nimbus("deposit", str(old_run), "--project", "catalysis", expect=1)
    demo.expect(done.stdout, "already names the Dataerai place")
    if instance.count() != seen:
        raise DemoFailed("the refused --project sent something")

    demo.step("The shared credential and the PC-wide project are refused in this mode",
              "With the switch on, a set `NIMBUS_CATALOG_PAT` or "
              "`NIMBUS_CATALOG_DATAERAI_PROJECT` stops the command, naming the variable: a "
              "deposit that quietly went with the PC's token is what the mode exists to end. "
              "Nothing is sent.")
    seen = instance.count()
    done = demo.nimbus("deposit", str(ada_run), expect=1, NIMBUS_CATALOG_PAT=TOKEN_SHARED)
    demo.expect(done.stdout, "NIMBUS_CATALOG_PAT")
    done = demo.nimbus("check-catalog", expect=2, NIMBUS_CATALOG_PAT=TOKEN_SHARED)
    demo.expect(done.stdout, "NIMBUS_CATALOG_PAT")
    done = demo.nimbus("deposit", str(ada_run), expect=1,
                       NIMBUS_CATALOG_DATAERAI_PROJECT=CATALYSIS[0])
    demo.expect(done.stdout, "NIMBUS_CATALOG_DATAERAI_PROJECT")
    demo.note(f"requests the instance received from those three commands: "
              f"{instance.count() - seen}")
    if instance.count() != seen:
        raise DemoFailed("a refused command sent something")

    demo.step("nimbus logout removes the sign-in",
              "`nimbus logout` runs Dataerai's own sign-out, checks that the stored sign-in "
              "is gone, takes the scheduled sign-out back, and ends the session. The "
              "stand-in command ends as the real one was measured to where no keyring is in "
              "reach: it removes the file and still reports a failure, so nimbus says it "
              "made sure itself.")
    done = demo.nimbus("logout")
    demo.expect(done.stdout, "ada: signed out of Dataerai on this PC", "logged out ada")
    demo.run(f"find {demo.home / '.nimbus'} | sort",
             ["sh", "-c", 'find "$1" | sort', "sh", str(demo.home / ".nimbus")])
    demo.holds("what nimbus asked the scheduler for at logout (the stand-in systemctl "
               "recorded it):", [" ".join(["systemctl", *c["argv"]])
                                 for c in cli.scheduled("systemctl")[-2:]])
    if credentials.exists() or (demo.home / ".nimbus" / "session.json").exists():
        raise DemoFailed("the sign-in or the session is still there after logout")

    demo.step("With nobody logged in, a deposit is refused and the run is kept",
              "The sign-in is gone and is not used: `nimbus deposit` ends with status 1, "
              "says to log in, and sends nothing. The run is on disk as it was.")
    seen = instance.count()
    done = demo.nimbus("deposit", str(ada_run), expect=1)
    demo.expect(done.stdout, "nobody is logged in")
    demo.on_disk(ada_run)
    demo.note(f"requests the instance received from that command: {instance.count() - seen}")
    if instance.count() != seen:
        raise DemoFailed("a deposit with nobody logged in sent something")
    demo.nimbus("check-catalog", expect=1)

    demo.step("What the instance holds at the end, and this machine's systemd",
              "Three records, all in Battery, none in Catalysis, each naming Ada as its "
              "depositor; only the run she acquired while logged in names an acquirer. No "
              "token reached an argument or a variable of Dataerai's command, its SDK or "
              "the scheduler, and this machine's own systemd has the units it had.")
    held = instance.assets()
    demo.holds("the records of the stand-in instance:", held)
    if [a["in the project"] for a in held] != ["Battery"] * 3:
        raise DemoFailed("the instance does not hold three records in Battery")
    for call in [*cli.calls(), *cli.scheduled()]:
        if call["argv_holds"] or call["env_holds"]:
            raise DemoFailed("a token reached an argument or a variable of a command")
    for call in sdk.calls():
        if call.get("env_holds"):
            raise DemoFailed("a token reached a variable of the SDK")
    if not (cli.calls() and cli.scheduled() and sdk.calls()):
        raise DemoFailed("a stand-in recorded no call, so nothing was checked")
    demo.note("every recorded run of the stand-in dataerai command, systemd-run and "
              "systemctl, and every call of the stand-in SDK: no token in any argument or "
              "environment variable")
    demo.units("after")


if __name__ == "__main__":
    raise SystemExit(main(TITLE, body))
