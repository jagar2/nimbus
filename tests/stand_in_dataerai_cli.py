"""A stand-in for Dataerai's command, ``dataerai``, for the tests of personal sign-in.

Written as an executable script into a folder a test puts on a child's
``PATH``. It does what the command was measured to do and no more (second
live report of 2026-12-08, transcript D.2 to D.7, and the measurements of
2026-12-10 made with the binary of gamma 7f2045424af, no token needed):

* ``auth login --server <origin> --pat-stdin [--timeout <d>]`` reads the
  token from standard input. One that does not begin ``drai_`` is refused
  (D.4i); it is validated against the server's ``GET /api/me/`` (D.4h: a
  refused one ends with status 1 and ``personal access token validation
  returned HTTP 401``; an unreachable server, measured 2026-12-10, with
  ``could not validate personal access token; check the server and
  connection``). Accepted, the sign-in is written to
  ``$XDG_CONFIG_HOME/dataerai/credentials``, mode 0600 in a folder 0700, as
  one JSON object with ``access_token``, ``token_type``, ``user_email``,
  ``server_url`` and ``client_id: "dataerai-pat"`` (D.4b, D.4c), and the
  command says ``Logged in with a personal access token as <email>.``
* ``auth login --server <origin> --device [--timeout <d>]`` prints the
  address to open and a code (D.7a), waits, and stores ``access_token``,
  ``refresh_token``, ``expires_at`` an hour ahead and ``client_id:
  "dataerai-cli"`` (D.7f). The person's approval in a browser is stood in
  for by the settings: ``device`` holds the tokens the approval gives;
  without it nobody approves and the command times out with status 1
  (D.7a). With ``device_waits`` it waits as the real one does while nobody
  has approved, a helper process beside it, and records both PIDs.
* ``auth logout`` removes the stored file. Measured 2026-12-10: with no
  keyring to reach, the file is removed and the command still ends with
  status 1 (``error: delete credentials: [dial unix ...]``); it speaks to no
  server. With ``logout_succeeds`` in the settings it ends with status 0
  and ``Logged out.``, as the command does where it could clear every place
  it keeps a sign-in (its documented success; not provoked on the headless
  box of the measurements, where no keyring answers).
* ``--socket <path>`` is the daemon, as Dataerai's SDK starts it (read in
  ``dataerai-sdk`` 0.3.1, ``_daemon.spawn_daemon``: the command with
  ``--socket <path>`` and ``DATAERAI_SOCKET`` in its environment). The
  stand-in listens on the socket and does nothing else, until it is told to
  end; what a daemon does for a client is the stand-in SDK's to model
  (``tests/acceptance/stand_in_sdk.py``). ``daemon_start`` in the settings
  makes it ``"exit"`` at once with status 3, never make its socket
  (``"silent"``), or not end when asked politely (``"ignore-term"``). It
  ends by itself after ten minutes, so none outlives the suite.
* Without ``--server`` a login would go to Dataerai's development server
  (D.2c). The stand-in sends nothing there: it ends with status 9.

**The keyring is not modelled** (it was not measured: D.4, D.20). The real
command stores a sign-in in the OS keyring where it can reach one, and only
otherwise in the file. So the stand-in ends with status 7 and stores
nothing unless the keyring is out of reach in the way nimbus makes it so:
``DBUS_SESSION_BUS_ADDRESS`` naming a Unix socket that does not exist. A
test whose sign-in succeeded has thereby shown nimbus cut the keyring off.

Every run is recorded, one JSON line, in ``cli-calls.jsonl`` beside the
script: the arguments, ``XDG_CONFIG_HOME``, the names of the environment
variables and the indices of the arguments that hold one of the texts the
settings name under ``watch``, and how many characters came on standard
input. No token is written down.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

_SCRIPT = r'''#!{python}
import json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent


def settings():
    try:
        return json.loads((HERE / "cli.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(**more):
    watch = [w.lower() for w in settings().get("watch") or [] if w]
    entry = {
        "argv": sys.argv[1:],
        "xdg_config_home": os.environ.get("XDG_CONFIG_HOME"),
        "env_holds": sorted(k for k, v in os.environ.items()
                            if any(w in f"{k}={v}".lower() for w in watch)),
        "argv_holds": [i for i, a in enumerate(sys.argv) if any(w in a.lower() for w in watch)],
        "dataerai_env": sorted(k for k in os.environ if k.startswith("DATAERAI_")),
        "at": time.time(),
    }
    entry.update(more)
    with open(HERE / "cli-calls.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def keyring_out_of_reach():
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    return address.startswith("unix:path=") and not os.path.exists(address[len("unix:path="):])


def store():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "dataerai" / "credentials"


def flag(name):
    return f"--{name}" in sys.argv or f"-{name}" in sys.argv


def value(name):
    for spelt in (f"--{name}", f"-{name}"):
        if spelt in sys.argv:
            i = sys.argv.index(spelt)
            if i + 1 < len(sys.argv):
                return sys.argv[i + 1]
    return None


def save(credentials):
    path = store()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(".credentials.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as fh:
        json.dump(credentials, fh)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def me(server, token):
    request = urllib.request.Request(server.rstrip("/") + "/api/me/",
                                     headers={"Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=20) as answer:
        return json.loads(answer.read())


def login():
    server = value("server")
    if not server:
        record(outcome="no --server")
        print("stand-in: without --server the command signs in to Dataerai's development "
              "server; the stand-in sends nothing there", file=sys.stderr)
        return 9
    if not keyring_out_of_reach():
        record(outcome="keyring in reach")
        print("stand-in: a keyring is in reach, and the keyring is not modelled",
              file=sys.stderr)
        return 7
    if flag("pat-stdin"):
        token = sys.stdin.read().strip()
        if not token.startswith("drai_"):
            record(outcome="not a token", stdin_chars=len(token))
            print("error: personal access token must start with drai_", file=sys.stderr)
            return 1
        try:
            user = me(server, token)
        except urllib.error.HTTPError as exc:
            record(outcome=f"HTTP {exc.code}", stdin_chars=len(token))
            print(f"error: personal access token validation returned HTTP {exc.code}",
                  file=sys.stderr)
            return 1
        except OSError:
            record(outcome="unreachable", stdin_chars=len(token))
            print("error: could not validate personal access token; check the server and "
                  "connection", file=sys.stderr)
            return 1
        save({"access_token": token, "token_type": "Bearer", "user_email": user.get("email"),
              "server_url": server, "client_id": "dataerai-pat"})
        record(outcome="logged in", stdin_chars=len(token))
        print(f"Logged in with a personal access token as {user.get('email')}.")
        return 0
    if flag("device"):
        print("\nTo complete sign-in, open the following URL on any device:\n")
        print(f"  {server.rstrip('/')}/activate/\n")
        print("  Enter code: O5Z5-NTPM\n")
        print("Waiting for authorization...", flush=True)
        approved = settings().get("device")
        if settings().get("device_waits"):
            # A person who has not approved yet: the command waits, as the
            # real one does until its --timeout, with a helper of its own
            # beside it (as a browser opener would be).
            import subprocess
            helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
            record(outcome="waiting", pid=os.getpid(), helper=helper.pid)
            time.sleep(600)
        if not approved:
            record(outcome="nobody approved")
            print("error: timed out waiting for device authorization", file=sys.stderr)
            return 1
        try:
            user = me(server, approved["access_token"])
        except (urllib.error.HTTPError, OSError):
            record(outcome="device token refused")
            print("error: timed out waiting for device authorization", file=sys.stderr)
            return 1
        expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        save({"access_token": approved["access_token"],
              "refresh_token": approved.get("refresh_token", "stand-in-refresh"),
              "token_type": "Bearer", "expires_at": expires,
              "user_email": user.get("email"), "server_url": server,
              "client_id": "dataerai-cli"})
        record(outcome="logged in")
        print(f"Logged in as {user.get('email')}")
        return 0
    record(outcome="browser flow not modelled")
    print("stand-in: the browser flow is not modelled", file=sys.stderr)
    return 9


def logout():
    if not keyring_out_of_reach():
        record(outcome="keyring in reach")
        print("stand-in: a keyring is in reach, and the keyring is not modelled",
              file=sys.stderr)
        return 7
    held = store().exists()
    try:
        store().unlink()
    except FileNotFoundError:
        pass
    record(outcome="logged out", held=held)
    if settings().get("logout_succeeds"):
        print("Logged out.")
        return 0
    print("error: delete credentials: [dial unix: connect: no such file or directory]",
          file=sys.stderr)
    return 1


def daemon():
    import signal, socket
    path = value("socket")
    how = settings().get("daemon_start")
    record(outcome="daemon", socket=path, pid=os.getpid(), ppid=os.getppid(),
           socket_env=os.environ.get("DATAERAI_SOCKET"),
           keyring_out_of_reach=keyring_out_of_reach())
    if how == "exit":
        return 3
    if how == "ignore-term":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    listening = None
    if how != "silent":
        listening = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listening.bind(path)
        listening.listen(16)
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(0.2)
    return 0


def main():
    args = sys.argv[1:]
    if args[:1] == ["--socket"]:
        return daemon()
    if args[:2] == ["auth", "login"]:
        return login()
    if args[:2] == ["auth", "logout"]:
        return logout()
    record(outcome="not modelled")
    print("stand-in: not modelled: " + " ".join(args[:2]), file=sys.stderr)
    return 9


sys.exit(main())
'''


#: Stand-ins for ``systemd-run`` and ``systemctl``, beside the stand-in command
#: and so before the real ones on a child's ``PATH``: no test asks this
#: machine's systemd for anything. Each run is recorded, one JSON line, in
#: ``scheduler-calls.jsonl``: the program, its arguments, and the names of the
#: environment variables and the indices of the arguments that hold a watched
#: text. ``scheduler`` in the settings is the status they end with (0 unless
#: given), so a PC whose OS account has no systemd of its own is one where it
#: is 1.
_SCHEDULER = r'''#!{python}
import json, os, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    settings = json.loads((HERE / "cli.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    settings = {}
watch = [w.lower() for w in settings.get("watch") or [] if w]
entry = {
    "program": Path(sys.argv[0]).name, "argv": sys.argv[1:], "at": time.time(),
    "env_holds": sorted(k for k, v in os.environ.items()
                        if any(w in f"{k}={v}".lower() for w in watch)),
    "argv_holds": [i for i, a in enumerate(sys.argv) if any(w in a.lower() for w in watch)],
}
with open(HERE / "scheduler-calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\n")
sys.exit(int(settings.get("scheduler", 0)))
'''


class StandInCli:
    """The stand-in command in ``bin``: ``bin`` goes at the front of a child's ``PATH``."""

    def __init__(self, bin_dir: Path) -> None:
        self.bin = bin_dir

    def configure(self, **settings: Any) -> StandInCli:
        (self.bin / "cli.json").write_text(json.dumps(settings), encoding="utf-8")
        return self

    def calls(self, *prefix: str) -> list[dict[str, Any]]:
        """Every run recorded, or those whose arguments begin with ``prefix``."""
        path = self.bin / "cli-calls.jsonl"
        if not path.exists():
            return []
        seen = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        return [c for c in seen if c["argv"][:len(prefix)] == list(prefix)]

    def scheduled(self, program: str | None = None) -> list[dict[str, Any]]:
        """Every run of the stand-in ``systemd-run`` and ``systemctl``, or those of ``program``."""
        path = self.bin / "scheduler-calls.jsonl"
        if not path.exists():
            return []
        seen = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        return [c for c in seen if program is None or c["program"] == program]


def install(bin_dir: Path, python: str, **settings: Any) -> StandInCli:
    """Write the executable ``dataerai`` into ``bin_dir``, run by ``python``, with ``settings``."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "dataerai"
    script.write_text(_SCRIPT.replace("{python}", python), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    for name in ("systemd-run", "systemctl"):
        scheduler = bin_dir / name
        scheduler.write_text(_SCHEDULER.replace("{python}", python), encoding="utf-8")
        scheduler.chmod(scheduler.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return StandInCli(bin_dir).configure(**settings)


def sign_in_by_hand(cli: StandInCli, python: str, store: Path, server: str, token: str,
                    environ: dict[str, str] | None = None) -> int:
    """Run the stand-in's ``auth login --pat-stdin`` into ``store`` directly, as a person at a shell could."""
    import subprocess

    env = dict(environ if environ is not None else os.environ)
    env["XDG_CONFIG_HOME"] = str(store)
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={store}/no-keyring-bus"
    done = subprocess.run(
        [python, str(cli.bin / "dataerai"), "auth", "login", "--server", server, "--pat-stdin"],
        input=token, env=env, capture_output=True, text=True, timeout=60, check=False)
    return done.returncode
