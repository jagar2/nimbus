"""What the two Dataerai demos share: a throw-away PC, the stand-ins, and a way of showing.

A demo is a list of steps. Each step says in a sentence what it shows, runs
real ``nimbus`` commands in child processes as a person types them, and prints
each command before what it printed and the status it ended with. Nothing of
nimbus is imported into the demo's own process, and nothing of it is patched:
the commands are ``python -m nimbus.tools ...`` of this checkout, shown as
``nimbus ...``.

What is not real is everything nimbus talks to. The Dataerai instance and its
object store are the test suite's stand-ins (``tests/acceptance/dataerai_server.py``),
started here on free loopback ports; the microscope is nimbus's own
``MockMicroscope`` (``mock_run.py``). ``HOME``, the site's files and the data
root are in one temporary folder, removed at the end.

No token is printed. Every token here is made up and says so in its own
text; the demo still treats each as a secret, looks for it (whole, and in any
run of 12 of its characters, in either letter case) in everything it is about
to print, and fails if it finds one.

``--transcript FILE`` also writes the run as Markdown, with what changes from
one run to the next replaced by a name: the temporary folder, loopback ports,
identifiers the stand-in instance made up, run names and times.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.acceptance.dataerai_server import (
    Canned,
    DataeraiServer,
    Received,
    StorageServer,
)
from tests.acceptance.outside import shows_secret, subprocess_env

__all__ = [
    "HERE",
    "REPO",
    "Canned",
    "DataeraiServer",
    "Demo",
    "DemoFailed",
    "Link",
    "Received",
    "StorageServer",
]

#: The unit nimbus schedules a booking's sign-out under, as ``systemctl`` globs it.
UNITS = "nimbus-dataerai*"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_RUN = re.compile(r"run-\d{8}T\d{6}-[0-9a-f]{6}")
_TIME = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?( ?UTC|Z|[+-]\d\d:\d\d)?|\d{8}[Tt]\d{6}Z?")
_CLOCK = re.compile(r"(?<!logged in for )\b\d+:\d\d:\d\d\b")
_SHA256 = re.compile(r"\b[0-9a-f]{64}\b")
_IDENTIFIER = re.compile(r"-r[0-9a-f]{16}\b")
_PORT = re.compile(r"(127\.0\.0\.1|localhost):(\d{2,5})")


class DemoFailed(Exception):
    """A step did not do what the demo says it shows."""


class Link:
    """The network between the control PC and the instance: a relay on a loopback port.

    nimbus is given this port as the instance's. ``cut()`` stops listening and
    drops what is open, so a connection is refused, as with a cable out or a
    server down; ``restore()`` listens on the same port again. The instance
    behind it is one and the same throughout, and keeps what it holds.
    """

    def __init__(self, target_port: int) -> None:
        self.target = ("127.0.0.1", target_port)
        self._listening: socket.socket | None = None
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        self.port = 0
        self.restore()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def restore(self) -> None:
        listening = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listening.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listening.bind(("127.0.0.1", self.port))
        listening.listen(32)
        self.port = listening.getsockname()[1]
        self._listening = listening
        threading.Thread(target=self._accept, args=(listening,), daemon=True).start()

    def cut(self) -> None:
        listening, self._listening = self._listening, None
        if listening is not None:
            # shutdown() wakes the thread blocked in accept(); close() alone does not.
            with contextlib.suppress(OSError):
                listening.shutdown(socket.SHUT_RDWR)
            listening.close()
        with self._lock:
            held, self._open = self._open, set()
        for sock in held:
            with contextlib.suppress(OSError):
                sock.close()

    def _accept(self, listening: socket.socket) -> None:
        while True:
            try:
                near, _ = listening.accept()
            except OSError:
                return
            try:
                far = socket.create_connection(self.target, timeout=10)
            except OSError:
                near.close()
                continue
            with self._lock:
                self._open.update((near, far))
            for source, sink in ((near, far), (far, near)):
                threading.Thread(target=self._pump, args=(source, sink), daemon=True).start()

    def _pump(self, source: socket.socket, sink: socket.socket) -> None:
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                sink.sendall(data)
        except OSError:
            pass  # the other end went away, or the link was cut
        finally:
            for sock in (source, sink):
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                sock.close()
                with self._lock:
                    self._open.discard(sock)


class Demo:
    """One demo: its throw-away PC, what it prints, and what it leaves (nothing)."""

    def __init__(self, title: str, argv: list[str] | None = None) -> None:
        parser = argparse.ArgumentParser(description=title)
        parser.add_argument("--transcript", metavar="FILE", default=None,
                            help="also write this run as Markdown, normalised, to FILE")
        self.args = parser.parse_args(argv)
        self.title = title
        #: One folder for everything; short, since a person's sign-in store
        #: lies under the home and holds a Unix socket's path.
        self.root = Path(tempfile.mkdtemp(prefix="nimbus-demo-"))
        os.chmod(self.root, 0o700)
        self.home = self.root / "home"
        self.site = self.root / "site"
        self.data = self.root / "data"
        for folder in (self.home, self.site, self.data):
            folder.mkdir(mode=0o700)
        #: The variables every command of the demo runs with, as a site sets them.
        self.variables: dict[str, str] = {"NIMBUS_DATA_ROOT": str(self.data)}
        self.secrets: list[str] = []
        #: What a transcript names in place of a value: text -> name.
        self.names: dict[str, str] = {str(self.root): "<tmp>", str(REPO): "<repo>"}
        self.ports: dict[int, str] = {}
        self.known_uuids: set[str] = set()
        self._stops: list[Any] = []
        self._intro: list[str] = []
        self._steps: list[dict[str, Any]] = []
        self._systemctl = shutil.which("systemctl")
        self._real_nimbus = Path(os.path.expanduser("~")) / ".nimbus"
        self._real_before = self._listing(self._real_nimbus)
        self._units_before: str | None = None

    # --- the stand-ins ------------------------------------------------------------------

    def started(self, server: Any, name: str) -> Any:
        """Keep a started stand-in server, to stop at the end, and name its port."""
        self._stops.append(server.stop)
        self.ports[server.port] = name
        return server

    def at_end(self, stop: Any) -> None:
        """Call ``stop()`` when the demo closes, whatever happened."""
        self._stops.append(stop)

    def secret(self, token: str) -> str:
        self.secrets.append(token)
        return token

    def keep(self, *uuids: str) -> None:
        """Identifiers the demo itself chose, which a transcript shows as they are."""
        self.known_uuids.update(uuids)

    # --- printing -------------------------------------------------------------------------

    def _checked(self, text: str) -> str:
        for token in self.secrets:
            runs = shows_secret(text, token)
            if runs:
                raise DemoFailed(
                    f"a token was about to be printed ({len(runs)} runs of 12 characters of "
                    "it); nothing of it is shown here")
        return text

    def say(self, text: str = "") -> None:
        """Print ``text``, into the step under way."""
        self._checked(text)
        print(text, flush=True)
        if self._steps:
            self._steps[-1]["lines"].append(text)

    def intro(self, text: str) -> None:
        self._checked(text)
        print(text + "\n", flush=True)
        self._intro.append(text)

    def step(self, title: str, shows: str) -> None:
        number = len(self._steps) + 1
        self._checked(title + shows)
        print(f"\n=== {number}. {title} ===\n{shows}\n", flush=True)
        self._steps.append({"title": f"{number}. {title}", "shows": shows, "lines": []})

    def note(self, text: str) -> None:
        """A line of the demo's own, set apart from what a command printed."""
        self.say(f"# {text}")

    def holds(self, what: str, value: Any) -> None:
        """Show something read straight from a stand-in or the disk, as JSON."""
        self.note(what)
        self.say(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False))

    # --- commands ---------------------------------------------------------------------------

    def environment(self, **changes: str | None) -> dict[str, str]:
        variables: dict[str, str | None] = dict(self.variables)
        variables.update(changes)
        env = subprocess_env({k: v for k, v in variables.items() if v is not None}, self.home)
        # A command's two streams in the order it wrote them, as a terminal shows them.
        env["PYTHONUNBUFFERED"] = "1"
        for name in list(env):
            # Nothing of the invoking shell's nimbus settings reaches a command.
            if name.startswith("NIMBUS_") and name not in variables:
                del env[name]
        return env

    def shown_value(self, value: str) -> str:
        return "<made-up token, not shown>" if value in self.secrets else value

    def run(self, shown: str, argv: list[str], *, expect: int | None = 0, stdin: str = "",
            typed: str | None = None, **changes: str | None) -> subprocess.CompletedProcess[str]:
        """Run ``argv``; print ``$ shown``, what it printed, and its status.

        ``changes`` are variables set (or, ``None``, unset) for this command
        alone, shown before the command as a shell shows them. ``typed`` says
        what was given on standard input, in words. A status other than
        ``expect`` fails the demo.
        """
        prefix = "".join(
            f"{name}={shlex.quote(self.shown_value(value))} " if value is not None
            else f"env -u {name} " for name, value in changes.items())
        self.say(f"$ {prefix}{shown}")
        if typed:
            self.note(f"typed: {typed}")
        done = subprocess.run(argv, env=self.environment(**changes), cwd=str(self.home),
                              input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=300, check=False)
        output = done.stdout.rstrip("\n")
        if output:
            self.say(output)
        self.say(f"[exit status {done.returncode}]")
        self.say()
        if expect is not None and done.returncode != expect:
            raise DemoFailed(f"`{shown}` ended with status {done.returncode}, not {expect}")
        return done

    def nimbus(self, *args: str, **how: Any) -> subprocess.CompletedProcess[str]:
        """``nimbus <args>``: this checkout's command, in a child process."""
        return self.run("nimbus " + " ".join(shlex.quote(a) for a in args),
                        [sys.executable, "-m", "nimbus.tools", *args], **how)

    def mock_run(self, sample_id: str, experiment: str = "single_frame",
                 **how: Any) -> Path | None:
        """One acquisition on ``MockMicroscope`` by ``mock_run.py``; the run's directory."""
        done = self.run(
            f"python demos/dataerai/mock_run.py --experiment {experiment} "
            f"--sample-id {sample_id}",
            [sys.executable, str(HERE / "mock_run.py"), "--experiment", experiment,
             "--sample-id", sample_id], **how)
        found = re.search(r"^directory : (.+)$", done.stdout, re.MULTILINE)
        return Path(found.group(1)) if found else None

    def expect(self, text: str, *needles: str) -> None:
        """Fail the demo unless ``text`` holds every needle: a demo that stopped showing it."""
        for needle in needles:
            if needle not in text:
                raise DemoFailed(f"the output no longer says {needle!r}")

    def manifest(self, directory: Path, *keys: str) -> dict[str, Any]:
        """Show the named keys of a run's ``run.json``; the whole manifest."""
        manifest = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        self.holds(f"{directory / 'run.json'}, the keys {', '.join(keys)}:",
                   {key: manifest.get(key, "<not in the manifest>") for key in keys})
        return manifest

    def on_disk(self, directory: Path) -> None:
        self.note(f"the run on disk, {directory}:")
        self.say("  ".join(sorted(p.name for p in directory.iterdir())))

    # --- what must be left as it was ------------------------------------------------------

    @staticmethod
    def _listing(folder: Path) -> list[tuple[str, int]] | None:
        if not folder.exists():
            return None
        return sorted((str(p), p.lstat().st_mtime_ns) for p in folder.rglob("*"))

    def units(self, when: str) -> None:
        """This machine's own systemd, asked for nimbus's sign-out unit: the real ``systemctl``."""
        self.say(f"$ systemctl --user list-units --all '{UNITS}'")
        self.note(f"this machine's real systemctl, {when} the demo")
        if self._systemctl is None:
            listed = "systemctl is not installed here, so no unit can exist"
        else:
            env = {k: v for k, v in os.environ.items()}
            done = subprocess.run(
                [self._systemctl, "--user", "--no-pager", "list-units", "--all", UNITS],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                timeout=60, check=False)
            listed = done.stdout.strip("\n")
        self.say(listed)
        self.say()
        if self._units_before is None:
            self._units_before = listed
        elif listed != self._units_before:
            raise DemoFailed("the systemd units named nimbus-dataerai* changed during the demo")
        if "nimbus-dataerai-sign-out" in listed:
            self.note("a unit of that name is this machine's own, from outside the demo")

    def _processes_left(self) -> list[str]:
        left = []
        mine = os.getpid()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit() or int(entry.name) == mine:
                continue
            try:
                command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                    "utf-8", "replace")
                cwd = os.readlink(entry / "cwd")
            except OSError:
                continue
            if str(self.root) in command or cwd.startswith(str(self.root)):
                left.append(f"{entry.name}: {command.strip()[:120]}")
        return left

    def close(self) -> None:
        """Stop the stand-ins and remove the temporary folder; safe to call twice."""
        stops, self._stops = self._stops, []
        for stop in stops:
            # Whatever one stop does, the rest are still to be stopped.
            with contextlib.suppress(Exception):
                stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def finish(self) -> None:
        """The last step: clean up, and say what was checked to be left as it was."""
        self.step("Nothing is left behind",
                  "The stand-ins are stopped and the temporary folder is removed; the demo "
                  "then checks that no process of its own is running, that the invoking "
                  "user's own ~/.nimbus is as it was, and that no token reached the output.")
        left = self._processes_left()
        self.close()
        if left:
            raise DemoFailed("processes of the demo are still running: " + "; ".join(left))
        self.note("no process of the demo is running")
        if self.root.exists():
            raise DemoFailed(f"{self.root} could not be removed")
        self.note(f"{self.root} is removed")
        after = self._listing(self._real_nimbus)
        if after != self._real_before:
            raise DemoFailed(f"{self._real_nimbus} changed during the demo")
        self.note("the invoking user's own ~/.nimbus: "
                  + ("there was none, and there is none" if after is None
                     else "exists, and nothing in it was changed"))
        self.note(f"{len(self.secrets)} made-up token(s) were looked for in every line "
                  "printed above, whole and in any run of 12 of their characters, in either "
                  "letter case: none was found")
        if self.args.transcript:
            Path(self.args.transcript).write_text(self.markdown(), encoding="utf-8")

    # --- the transcript -----------------------------------------------------------------------

    def normalised(self, text: str) -> str:
        """``text`` with what differs from run to run replaced by a name."""
        for value, name in sorted(self.names.items(), key=lambda item: -len(item[0])):
            text = text.replace(value, name)

        def port(found: re.Match[str]) -> str:
            name = self.ports.get(int(found.group(2)), "port")
            return f"{found.group(1)}:<{name}>"

        def uuid(found: re.Match[str]) -> str:
            value = found.group(0)
            if value in self.known_uuids:
                return value
            return self.names.setdefault(value, f"<uuid-{self._count('<uuid-')}>")

        def run(found: re.Match[str]) -> str:
            return self.names.setdefault(found.group(0), f"run-<time>-{self._count('run-<')}")

        def digest(found: re.Match[str]) -> str:
            return self.names.setdefault(found.group(0), f"<sha256-{self._count('<sha256-')}>")

        def identifier(found: re.Match[str]) -> str:
            return self.names.setdefault(found.group(0), f"-r<hash-{self._count('-r<hash-')}>")

        text = _PORT.sub(port, text)
        text = _RUN.sub(run, text)
        text = _UUID.sub(uuid, text)
        text = _SHA256.sub(digest, text)
        text = _IDENTIFIER.sub(identifier, text)
        text = _TIME.sub("<time>", text)
        text = _CLOCK.sub("<time>", text)
        return re.sub(r"nimbus-dataerai-sign-out-[0-9a-f]{10}",
                      "nimbus-dataerai-sign-out-<digits>", text)

    def _count(self, prefix: str) -> int:
        return 1 + sum(1 for name in self.names.values() if name.startswith(prefix))

    def markdown(self) -> str:
        script = Path(sys.argv[0]).name
        parts = [
            f"# {self.title}",
            "",
            (f"The output of one real run of `demos/dataerai/{script}`, step by step: "
             "the sentences before each block are the script's own, and each block is "
             "what the script printed. Nothing here was written by hand. Only what "
             "differs from one run to the next is replaced by a name: the temporary "
             "folder (`<tmp>`), this checkout (`<repo>`), loopback ports (`<instance>`, "
             "`<storage>`, ...), the "
             "identifiers the stand-in instance made up (`<uuid-1>`, ...; the same name "
             "is the same identifier throughout), run names (`run-<time>-1`, ...) and the "
             "hash of one in a record's identifier (`-r<hash-1>`, ...), SHA-256 checksums "
             "(`<sha256-1>`, ...), the digits of the systemd unit's name, and times and "
             "times left (`<time>`)."),
            "",
            ("Regenerate it with "
             f"`UV_NO_SYNC=1 uv run python demos/dataerai/{script} --transcript "
             f"demos/dataerai/{Path(script).stem}.md`."),
            "",
        ]
        for text in self._intro:
            parts += [self.normalised(text), ""]
        for step in self._steps:
            body = "\n".join(step["lines"]).strip("\n")
            parts += [f"## {step['title']}", "", self.normalised(step["shows"]), "",
                      "```text", self.normalised(body), "```", ""]
        return "\n".join(parts)


def main(title: str, body: Any, argv: list[str] | None = None) -> int:
    """Run ``body(demo)`` and leave nothing behind, whatever happens."""
    demo = Demo(title, argv)
    try:
        body(demo)
        demo.finish()
    except DemoFailed as failed:
        print(f"\nDEMO FAILED: {failed}", file=sys.stderr, flush=True)
        return 1
    finally:
        demo.close()
    print("\nDemo complete.", flush=True)
    return 0
