"""Simulator MCP service with an independent local operator console."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
from pathlib import Path

from .control import AgentError, SimulatorCoordinator

logger = logging.getLogger(__name__)


def operator_console(coordinator: SimulatorCoordinator, stop: threading.Event) -> None:
    print("SIMULATION ONLY. Commands: pending, approve <id>, invalidate, quit.", flush=True)
    try:
        while not stop.is_set():
            try:
                line = input("operator> ").strip()
            except EOFError:
                return
            parts = line.split()
            if parts == ["quit"]:
                return
            try:
                if parts == ["pending"]:
                    print(json.dumps(coordinator.pending(), indent=2), flush=True)
                elif len(parts) == 2 and parts[0] == "approve":
                    # Show the exact request before a separate confirmation.
                    action = next(
                        (a for a in coordinator.pending() if a["action_id"] == parts[1]), None,
                    )
                    if action is None:
                        print("No pending action with that ID.", flush=True)
                        continue
                    print(json.dumps(action, indent=2), flush=True)
                    try:
                        confirmation = input("Type the full action ID to approve: ").strip()
                    except EOFError:
                        return
                    if confirmation != parts[1]:
                        print("Not approved.", flush=True)
                        continue
                    print(json.dumps(coordinator.approve(parts[1]), indent=2), flush=True)
                elif parts == ["invalidate"]:
                    coordinator.invalidate()
                    print("All pending approvals invalidated.", flush=True)
                else:
                    print("Use pending, approve <id>, invalidate or quit.", flush=True)
            except (ValueError, OSError, RuntimeError) as exc:
                logger.exception("Operator command failed")
                print(f"FAILED: {exc}", file=sys.stderr, flush=True)
    finally:
        stop.set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(
        "Serve a simulator-only MCP interface on loopback. No hardware option exists."
    ))
    parser.add_argument("--credentials", type=Path, required=True,
                        help="private JSON file of agent tokens and permissions")
    parser.add_argument("--directory", type=Path, required=True,
                        help="new session directory for the audit log and archived runs")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--profile", default="jeol-f200",
                        help="instrument limits the simulator stands in for "
                             "(jeol-f200, unprofiled); default jeol-f200")
    parser.add_argument("--max-scan-seconds", type=float, default=None,
                        help="session beam-time budget in simulated seconds "
                             f"(default {SimulatorCoordinator.MAX_SCAN_SECONDS:g}); "
                             "Not a dose limit")
    args = parser.parse_args(argv)
    if os.name != "posix":
        parser.error("this simulator milestone requires a macOS/Linux operator terminal")
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    if not sys.stdin.isatty():
        parser.error("a local operator terminal is required; unattended startup is disabled")
    try:
        import uvicorn

        from .mcp import create_server, load_credentials
    except ImportError as exc:
        print(f"Install nimbus[mcp] to use this command: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO)
    try:
        credentials = load_credentials(args.credentials)
        with SimulatorCoordinator(
            args.directory, tuple(c.principal() for c in credentials),
            profile=args.profile, max_scan_seconds=args.max_scan_seconds,
        ) as coordinator:
            mcp = create_server(coordinator, credentials, port=args.port)
            server = uvicorn.Server(uvicorn.Config(
                mcp.streamable_http_app(), host="127.0.0.1", port=args.port,
            ))
            stop = threading.Event()
            console = threading.Thread(
                target=operator_console, args=(coordinator, stop), daemon=True,
            )
            console.start()

            def stop_on_console_exit() -> None:
                stop.wait()
                server.should_exit = True

            threading.Thread(target=stop_on_console_exit, daemon=True).start()
            try:
                server.run()
            finally:
                stop.set()
            return 0 if server.started else 1
    except (ValueError, OSError, AgentError) as exc:
        logger.exception("Simulator MCP startup/shutdown failed")
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
