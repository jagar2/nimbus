"""The watchdog: its own process, read-only signals, declared actions (H-5 item 1).

    nimbus watchdog                 # NIMBUS_DATA_ROOT, every 10 s, until Ctrl-C
    nimbus watchdog --once          # one pass, exit 1 if anything is wrong

Separate from the experiment and from any agent: it watches, it never decides
anything scientific, and it takes only the actions declared here.

**Version 1 (2026-11-30) watches what the client machine can see:**

- **the archive disk**: free space under ``--min-free-gb``, or not writable
  (``/scratch`` went ``emergency_ro`` on 2026-11-26). Action: a stop request.
- **run progress**: an incomplete run whose store has not been written for
  ``--stall-min`` minutes. Action: an alert only. A stop request cannot reach
  a call that is hung, and the client's reply deadline ends that call anyway.

**The stop request is a file**, ``<data root>/.nimbus/STOP`` (JSON: reason,
time). A scan that polls ``stop_requested()`` between points honours one newer
than its own start and takes its ordinary way out -- hold released, HAADF
back, the cube described, the run marked incomplete -- exactly as for the
operator's Ctrl-C. ``lut-4dstem`` does (``OperatorStop``). A file is the one
path that never queues behind a move: no socket, no server, no COM.

Every event is appended to ``<data root>/.nimbus/watchdog_events.jsonl``.

**Not yet, because each needs the server** (a thread beside the single-threaded
REP loop, which must not touch PyJEM): vacuum and gun / beam-valve state, a
heartbeat that tells "busy" from "dead", stage motion, and a stop that
preempts a running call. Designed in automation-brief H-5 item 1.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

#: Below this much free space under the data root, ask the run to stop. A 30x30
#: LUT scan at 2048x2048 uint16 is ~7.5 GB; this leaves room to finish a point
#: and write the description.
MIN_FREE_GB = 5.0

#: An incomplete run unwritten for this long is reported as stalled. Above the
#: client's 10-minute reply deadline, so a slow call ends before this fires.
STALL_MIN = 15.0

#: Runs whose store was last written longer ago than this are history, not
#: running: never reported as stalled.
ACTIVE_WITHIN_H = 12.0

POLL_S = 10.0


def control_dir(root: str | Path) -> Path:
    return Path(root) / ".nimbus"


def stop_file(root: str | Path) -> Path:
    return control_dir(root) / "STOP"


def request_stop(root: str | Path, reason: str, *, by: str = "watchdog") -> Path:
    path = stop_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"reason": reason, "by": by, "time_unix": time.time()}))
    os.replace(tmp, path)
    return path


def stop_reason(root: str | Path | None, *, since: float = 0.0) -> str | None:
    """The reason in a stop request made after ``since`` (unix time), or None.

    A request older than the run is someone else's, from before it started: a
    run must not stop on a file left over from yesterday.
    """
    if root is None:
        return None
    try:
        data = json.loads(stop_file(root).read_text())
    except (OSError, ValueError):
        return None
    if float(data.get("time_unix", 0.0)) < since:
        return None
    return f"{data.get('by', 'watchdog')}: {data.get('reason', 'stop requested')}"


def clear_stop(root: str | Path) -> None:
    try:
        stop_file(root).unlink()
    except FileNotFoundError:
        pass


@dataclass
class Alert:
    check: str
    #: "stop" requests a stop; "alert" only reports.
    action: str
    message: str
    path: str | None = None


def check_disk(root: str | Path, min_free_gb: float = MIN_FREE_GB) -> list[Alert]:
    root = Path(root)
    alerts = []
    try:
        free_gb = shutil.disk_usage(root).free / 1e9
    except OSError as exc:
        return [Alert("disk", "stop", f"cannot read the data root's disk: {exc}", str(root))]
    if free_gb < min_free_gb:
        alerts.append(Alert("disk", "stop", f"{free_gb:.1f} GB free under {root}, below "
                                            f"{min_free_gb:g} GB", str(root)))
    probe = control_dir(root) / f".write-probe-{os.getpid()}"
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        alerts.append(Alert("disk", "stop", f"the data root is not writable: {exc}",
                            str(root)))
    return alerts


def _store_state(store: Path) -> tuple[bool | None, float]:
    """(complete, newest mtime) of a Zarr store; complete None when unreadable."""
    complete = None
    try:
        attrs = json.loads((store / "zarr.json").read_text()).get("attributes", {})
        if "complete" in attrs:
            complete = bool(attrs["complete"])
    except (OSError, ValueError):
        pass
    newest = 0.0
    for dirpath, _dirs, files in os.walk(store):
        for name in files:
            try:
                newest = max(newest, os.stat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                pass
    return complete, newest


def check_progress(root: str | Path, stall_min: float = STALL_MIN, *,
                   now: float | None = None) -> list[Alert]:
    now = time.time() if now is None else now
    alerts = []
    for store in Path(root).glob("*/run-*/*.zarr"):
        complete, newest = _store_state(store)
        if complete is not False or not newest:
            continue
        idle = now - newest
        if idle > ACTIVE_WITHIN_H * 3600:
            continue
        if idle > stall_min * 60:
            alerts.append(Alert("progress", "alert",
                                f"{store.parent.name}: nothing written for {idle / 60:.0f} "
                                "min and the run is not complete. Hung call, or the "
                                "client died? Check the console.", str(store.parent)))
    return alerts


class Watchdog:
    def __init__(self, root: str | Path, *, min_free_gb: float = MIN_FREE_GB,
                 stall_min: float = STALL_MIN, say=print):
        self.root = Path(root)
        self.min_free_gb = min_free_gb
        self.stall_min = stall_min
        self.say = say
        self._active: set[tuple[str, str | None]] = set()

    def check(self) -> list[Alert]:
        return check_disk(self.root, self.min_free_gb) + check_progress(self.root,
                                                                        self.stall_min)

    def poll(self) -> list[Alert]:
        """One pass: act on new alerts, log them, and log the ones that cleared."""
        alerts = self.check()
        keys = {(a.check, a.path) for a in alerts}
        for alert in alerts:
            if (alert.check, alert.path) in self._active:
                continue
            self._log({"event": "alert", **asdict(alert)})
            self.say(f"[WATCHDOG] {alert.check}: {alert.message}")
            if alert.action == "stop":
                path = request_stop(self.root, alert.message)
                self._log({"event": "stop_requested", "reason": alert.message,
                           "file": str(path)})
                self.say(f"[WATCHDOG] stop requested ({path}); a running scan stops "
                         "after the pattern in hand")
        for key in self._active - keys:
            self._log({"event": "cleared", "check": key[0], "path": key[1]})
            self.say(f"[WATCHDOG] {key[0]}: cleared")
        self._active = keys
        return alerts

    def _log(self, event: dict[str, Any]) -> None:
        event = {"time_unix": time.time(), **event}
        try:
            path = control_dir(self.root) / "watchdog_events.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as f:
                f.write(json.dumps(event) + "\n")
        except OSError:
            pass  # a read-only disk is itself the alert; the console has it


def main(argv: list[str] | None = None) -> int:
    from .storage import resolve_data_root

    parser = argparse.ArgumentParser(prog="nimbus watchdog", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", default=None,
                        help="default: NIMBUS_DATA_ROOT")
    parser.add_argument("--min-free-gb", type=float, default=MIN_FREE_GB)
    parser.add_argument("--stall-min", type=float, default=STALL_MIN)
    parser.add_argument("--poll", type=float, default=POLL_S, help="seconds between checks")
    parser.add_argument("--once", action="store_true",
                        help="one pass; exit 1 if anything is wrong")
    parser.add_argument("--clear-stop", action="store_true",
                        help="remove a stop request and exit")
    args = parser.parse_args(argv)
    root = resolve_data_root(args.data_root)
    if args.clear_stop:
        clear_stop(root)
        print(f"cleared {stop_file(root)}")
        return 0
    dog = Watchdog(root, min_free_gb=args.min_free_gb, stall_min=args.stall_min)
    if args.once:
        alerts = dog.poll()
        if not alerts:
            print(f"[WATCHDOG] {root}: all clear")
        return 1 if alerts else 0
    print(f"[WATCHDOG] watching {root} every {args.poll:g} s (Ctrl-C ends it)")
    try:
        while True:
            dog.poll()
            time.sleep(args.poll)
    except KeyboardInterrupt:
        print("\n[WATCHDOG] stopped")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
