"""TLS host bridge to one fixed loopback MCP server, never an arbitrary proxy."""

from __future__ import annotations

import argparse
import ipaddress
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
REQUEST_HEADERS = ("authorization", "accept", "content-type", "mcp-protocol-version", "mcp-session-id")
RESPONSE_HEADERS = ("content-type", "mcp-session-id", "www-authenticate")


def create_bridge(
    authority: str, *, upstream_port: int = 8765, transport: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    from ..agent_app.bridge import validate_endpoint

    validate_endpoint(f"https://{authority}/mcp", mcp=True, sandbox=True)
    if not 1024 <= upstream_port <= 65535:
        raise ValueError("upstream port must be between 1024 and 65535")
    upstream = f"http://127.0.0.1:{upstream_port}/mcp"

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with httpx.AsyncClient(
            timeout=30, trust_env=False, follow_redirects=False, transport=transport,
        ) as client:
            app.state.client = client
            yield

    async def forward(request: Request) -> Response:
        if request.method not in {"POST", "GET", "DELETE"}:
            return Response("method not permitted", status_code=405)
        if request.headers.get("host") != authority:
            return Response("unapproved host", status_code=421)
        if "origin" in request.headers or request.url.query:
            return Response("browser origins and query strings are not permitted", status_code=403)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                return Response("request too large", status_code=413)
            body.extend(chunk)
        headers = {name: request.headers[name] for name in REQUEST_HEADERS if name in request.headers}
        # Host and forwarding headers from the caller never reach the trusted server.
        try:
            async with request.app.state.client.stream(
                request.method, upstream, headers=headers, content=bytes(body),
            ) as result:
                output = bytearray()
                async for chunk in result.aiter_bytes():
                    if len(output) + len(chunk) > MAX_RESPONSE_BYTES:
                        return Response("upstream response too large", status_code=502)
                    output.extend(chunk)
                if 300 <= result.status_code < 400:
                    return Response("upstream redirect refused", status_code=502)
                return Response(
                    bytes(output), status_code=result.status_code,
                    headers={name: result.headers[name] for name in RESPONSE_HEADERS if name in result.headers},
                )
        except httpx.HTTPError:
            return Response("MCP upstream unavailable; request not retried", status_code=502)

    app = Starlette(
        routes=[Route("/mcp", forward, methods=["POST", "GET", "DELETE"])],
        lifespan=lifespan,
    )
    app.router.redirect_slashes = False
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(
        "Host-side TLS bridge to the simulator's fixed loopback MCP endpoint. "
        "Run outside the sandbox; restrict ingress to the sandbox network."
    ))
    parser.add_argument("--bind", required=True, help="specific private interface IP, never 0.0.0.0")
    parser.add_argument("--authority", required=True, help="approved external hostname:port")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--upstream-port", type=int, default=8765)
    parser.add_argument("--cert", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        address = ipaddress.ip_address(args.bind)
        if not address.is_private or address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError("bind must be a specific private or loopback interface IP")
        from urllib.parse import urlsplit

        if not 1024 <= args.port <= 65535 or urlsplit(f"https://{args.authority}").port != args.port:
            raise ValueError("authority must include the bridge's port")
        app = create_bridge(args.authority, upstream_port=args.upstream_port)
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    import uvicorn

    uvicorn.run(
        app, host=args.bind, port=args.port, ssl_certfile=str(args.cert),
        ssl_keyfile=str(args.key), access_log=False, proxy_headers=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
