from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """The wire between a microscope client and its server.

    Implementations send a primitive message dict and return a primitive reply
    dict of shape ``{"reply_message": str, "reply_data": Any}``. The reply is
    parsed into typed dataclasses by ``TFSMicroscopeBase``.
    """

    def send(self, message: dict[str, Any]) -> dict[str, Any]: ...


class InProcessTransport:
    """In-process transport. Dispatches each message type to a Python callable.

    Used by ``MockMicroscope`` tests and by anything that wants to drive a
    ``TFSMicroscopeBase`` without standing up a real server.
    """

    def __init__(self, handlers: dict[str, Callable[[dict[str, Any]], Any]]):
        self._handlers = handlers

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        msg_type = message.get("type")
        if msg_type not in self._handlers:
            raise KeyError(f"No handler for message type {msg_type!r}")
        reply_data = self._handlers[msg_type](message)
        return {"reply_message": "ok", "reply_data": reply_data}




#: Environment variable holding the microscope PC's address.
#:
#: There is deliberately **no default host anywhere in this package.** No
#: address is correct at more than one installation, so a baked-in one is wrong
#: everywhere except the machine it was written on — and it also publishes the
#: network layout of whichever lab shipped it. Same reasoning as
#: ``catalog.config.PAT_ENV_VAR``: site facts come from the environment, not
#: from source.
HOST_ENV_VAR = "NIMBUS_MICROSCOPE_HOST"


def resolve_host(host: str | None = None) -> str:
    """The microscope PC's address, explicit or from the environment.

    Raises rather than guessing. A wrong-but-plausible default is worse than a
    refusal here: connecting to the wrong machine on a shared subnet is a
    failure that looks like success until the data is inspected.
    """
    if host:
        return host
    import os

    value = os.environ.get(HOST_ENV_VAR)
    if not value:
        raise RuntimeError(
            f"No microscope host given and {HOST_ENV_VAR} is not set. Pass "
            f"host= explicitly, or set {HOST_ENV_VAR} to the address of the "
            "PC running the server. There is no default: no address is "
            "correct at more than one installation."
        )
    return value
