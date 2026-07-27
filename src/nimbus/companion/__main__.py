"""Run the companion server: ``python -m nimbus.companion``.

Long-lived by design — start it once, leave it up, restart kernels underneath
it as often as you like.
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m nimbus.companion",
        description="Serve the NIMBUS Companion live view.",
    )
    p.add_argument("--host", default="127.0.0.1", help="HTTP bind host")
    p.add_argument("--port", type=int, default=8641, help="HTTP/WebSocket port")
    p.add_argument(
        "--frames-port",
        type=int,
        default=8642,
        help="ZMQ port bound for kernel frame publishers",
    )
    p.add_argument(
        "--static-dir",
        default=None,
        help="Built web app directory (default: repo web-app/dist)",
    )
    p.add_argument(
        "--publisher-timeout",
        type=float,
        default=15.0,
        help=(
            "Seconds of kernel silence before the browser is told the "
            "publisher is gone (a killed kernel never sends 'bye')"
        ),
    )
    args = p.parse_args(argv)
    if not (args.publisher_timeout > 0):
        p.error("--publisher-timeout must be greater than 0")

    try:
        import uvicorn

        from .server import create_app
    except ImportError as exc:
        print(
            f"[companion] missing dependency ({exc.name}). "
            "Install the server extra:\n\n    pip install nimbus[companion]\n",
            file=sys.stderr,
        )
        return 1

    frames_address = f"tcp://127.0.0.1:{args.frames_port}"
    app = create_app(
        frames_address=frames_address,
        static_dir=args.static_dir,
        publisher_timeout=args.publisher_timeout,
    )
    print(f"[companion] http://{args.host}:{args.port}  frames <- {frames_address}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
