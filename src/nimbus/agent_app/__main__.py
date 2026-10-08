"""CLI model connector. Secrets are read from the environment, not arguments."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(
        "Connect an OpenAI-compatible model to unchanged Nimbus MCP. Read-only by default."
    ))
    parser.add_argument("--model-url", required=True, help="API base URL including /v1 if required")
    parser.add_argument("--model", required=True, help="provider's exact tool-capable model ID")
    parser.add_argument("--mcp-url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument("--allow-remote-model", action="store_true",
                        help="consent to sending prompts, tool schemas and filtered results off this PC")
    parser.add_argument("--allow-simulator-acquisition", action="store_true",
                        help="allow one request per run; independent operator approval still required")
    parser.add_argument("--max-rounds", type=int, default=4)
    args = parser.parse_args(argv)
    phase = "configuration"
    try:
        import httpx
        if sys.version_info >= (3, 11):
            from builtins import ExceptionGroup
        else:
            from exceptiongroup import ExceptionGroup
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        from .bridge import BridgeError, OpenAICompatible, run, validate_endpoint
    except ImportError:
        print("Install nimbus[agent-app] to use this command.", file=sys.stderr)
        return 2
    try:
        remote = validate_endpoint(args.model_url)
        validate_endpoint(args.mcp_url, mcp=True)
        if remote and not args.allow_remote_model:
            raise BridgeError("remote inference requires --allow-remote-model")
        if not 1 <= args.max_rounds <= 8:
            raise BridgeError("max-rounds must be between 1 and 8")
        token = os.environ.get("NIMBUS_MCP_TOKEN", "")
        key = os.environ.get("NIMBUS_MODEL_API_KEY", "")
        if not token or not token.isascii() or not all(c.isalnum() or c in "_-" for c in token):
            raise BridgeError("set NIMBUS_MCP_TOKEN to your agent's token")
        if remote and not key:
            raise BridgeError("set NIMBUS_MODEL_API_KEY for remote inference")
        if key and (not key.isascii() or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in key)):
            raise BridgeError("model API credential must contain printable ASCII without whitespace")
        if key == token:
            raise BridgeError("model and MCP credentials must be different")
        prompt = input("Scientist request (sent to selected model)> ")
        if token in prompt or key and key in prompt:
            raise BridgeError("request contains a configured credential; not sent")

        async def exercise() -> str:
            nonlocal phase
            async with httpx.AsyncClient(timeout=60, trust_env=False) as model_client:
                provider = OpenAICompatible(model_client, args.model_url, args.model, key)
                async with httpx.AsyncClient(
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=30, trust_env=False, follow_redirects=False,
                ) as mcp_client:
                    phase = "local Nimbus MCP connection"
                    async with streamable_http_client(
                        args.mcp_url, http_client=mcp_client,
                    ) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            phase = "local Nimbus MCP initialization"
                            await session.initialize()
                            phase = "model/tool conversation"
                            return await run(
                                session, provider, prompt,
                                allow_acquisition=args.allow_simulator_acquisition,
                                max_rounds=args.max_rounds,
                            )

        print(asyncio.run(exercise()))
        return 0
    except BridgeError as exc:
        print(f"Agent application stopped: {exc}", file=sys.stderr)
        return 1
    except (httpx.HTTPError, OSError, RuntimeError, ExceptionGroup) as exc:
        def describe(error: BaseException) -> list[str]:
            if isinstance(error, ExceptionGroup):
                return [detail for child in error.exceptions for detail in describe(child)]
            if isinstance(error, BridgeError):
                return [str(error)]
            if isinstance(error, httpx.HTTPStatusError):
                status = error.response.status_code
                hint = " Check the local agent token and server credentials." if status in {401, 403} else ""
                return [f"HTTP {status}.{hint}"]
            if isinstance(error, httpx.ConnectError):
                return ["Connection failed; check that the endpoint service is running."]
            if isinstance(error, httpx.TimeoutException):
                return ["Connection/request timed out."]
            # Exception strings can contain URLs, headers or remote response bodies.
            return [type(error).__name__]

        details = "; ".join(dict.fromkeys(describe(exc)))
        print(f"Agent application stopped during {phase}: {details} No retry. "
              "Inspect local Nimbus status before submitting any new acquisition.", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Agent application interrupted; pending/running Nimbus actions are not cancelled.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
