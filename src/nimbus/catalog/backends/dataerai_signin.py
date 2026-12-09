"""Where the Dataerai backend's token comes from: the variable, or Dataerai's stored sign-in.

**``NIMBUS_CATALOG_PAT`` first, and when it is set nothing else is asked.**
A token a person put in the environment is the one they meant, and the SDK
is then never imported.

**Unset, the token is Dataerai's own stored sign-in**, the one
``dataerai auth login`` writes, read through Dataerai's SDK
(``dataerai.rest.resolve_token`` and ``resolve_server_url``), where the
``dataerai`` extra is installed (the developer's decision D10 of 2026-12-08).
nimbus runs no sign-in flow of its own, and gives the SDK nothing: not its
token, not a host. The SDK is imported here, when a token is first needed,
and nowhere else, so importing nimbus or constructing the backend imports
none of it.

**A stored sign-in is used only for the host configured.** Its server is
asked first, and compared with ``NIMBUS_CATALOG_HOST`` by scheme, server and
port; another origin is refused, naming both, before the token is asked
for. ``localhost`` and ``127.0.0.1`` are two origins here, as they are to the
SDK's own client (measured, second live report of 2026-12-08, D.5i): a
token signed in for one is not sent to the other.

**The SDK's environment must pair a token with its server.** Measured
(D.5b, D.5i): the SDK takes ``DATAERAI_TOKEN`` and ``DATAERAI_SERVER`` each
on its own, so ``DATAERAI_SERVER`` alone pairs that server with a token
stored for another, and ``DATAERAI_TOKEN`` alone pairs that token with
whatever server is stored. Either alone is refused, naming the other; the
SDK's own client refuses the first case too.

**The token is asked for at each operation and kept no longer.**
``DataeraiHttp.operation`` holds it for one operation and forgets it; the
SDK refreshes an expired sign-in when asked, so a run that deposits hours
after the last one still signs in. What nimbus shows of anything said
while it held the token has been searched for it by then.

**What the SDK says is not shown.** Its errors may quote a sign-in, a
refresh token among it, so a failure here names the SDK's exception by its
type only, in nimbus's own words, and carries no context.
"""

from __future__ import annotations

import importlib
import os
from typing import Any
from urllib.parse import urlsplit

from ..config import PAT_ENV_VAR, dataerai_server, shown

#: The extra that installs Dataerai's SDK and its command-line tool.
SDK_EXTRA = "dataerai"

#: How a person signs in on a control PC, in Dataerai's own words for it.
SIGN_IN_COMMAND = "dataerai auth login"

#: The SDK's own variables, which it reads before its stored sign-in.
SDK_TOKEN_ENV_VAR = "DATAERAI_TOKEN"
SDK_SERVER_ENV_VAR = "DATAERAI_SERVER"

#: Where the token came from, as ``token_source`` says it.
FROM_VARIABLE = "variable"
FROM_STORED_SIGN_IN = "stored sign-in"


class SignInError(RuntimeError):
    """No token could be had, and nothing was sent.

    A ``RuntimeError``, as ``CatalogConfig.token``'s refusal is, so whatever
    caught a missing token before catches this. The message names what a
    person sets or runs to fix it.
    """

    def __init__(self, message: str):
        super().__init__(shown(message, 2000))


def token_source() -> str:
    """``FROM_VARIABLE`` when ``NIMBUS_CATALOG_PAT`` is set, else ``FROM_STORED_SIGN_IN``.

    Read from the environment alone, without asking the SDK, so a message
    about a refused token can say which one it was.
    """
    return FROM_VARIABLE if os.environ.get(PAT_ENV_VAR) else FROM_STORED_SIGN_IN


def describe_source(source: str) -> str:
    """Where the token came from, in words for a person."""
    if source == FROM_VARIABLE:
        return PAT_ENV_VAR
    return f"Dataerai's stored sign-in for this host ({SIGN_IN_COMMAND})"


def bearer_token(host: str) -> str:
    """The token for ``host``: ``NIMBUS_CATALOG_PAT``, or else Dataerai's stored sign-in.

    Raises ``SignInError`` naming what to set or run, having sent nothing.
    """
    token = os.environ.get(PAT_ENV_VAR)
    if token:
        return token
    return _stored_token(host)


def _sdk_rest() -> Any:
    """Dataerai's ``dataerai.rest``, imported now. Raises ``ImportError`` without the extra."""
    return importlib.import_module("dataerai.rest")


def _origin(url: str) -> tuple[str, str, int] | None:
    """The scheme, server and port of ``url``, or ``None`` when it is no bare origin.

    The port is always given, the scheme's own when the URL names none, so
    ``https://x`` and ``https://x:443`` are one origin. A user, a path other
    than ``/``, a query or a fragment is no origin a sign-in is for.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if (scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        return None
    return scheme, parts.hostname.lower(), port or (443 if scheme == "https" else 80)


def _no_sign_in(why: str) -> SignInError:
    return SignInError(
        f"{PAT_ENV_VAR} is not set, and {why}. Set {PAT_ENV_VAR} to a token "
        f"made in Dataerai's web app, or sign in on this PC with "
        f"`{SIGN_IN_COMMAND}`. Nothing was sent."
    )


def _stored_token(host: str) -> str:
    """The stored sign-in's token, once its server is shown to be ``host``.

    Every failure is raised outside the handler that caught its cause, so it
    keeps no context that quotes the SDK.
    """
    paired = {name: bool(os.environ.get(name)) for name in (SDK_TOKEN_ENV_VAR, SDK_SERVER_ENV_VAR)}
    if paired[SDK_TOKEN_ENV_VAR] != paired[SDK_SERVER_ENV_VAR]:
        given, missing = ((SDK_TOKEN_ENV_VAR, SDK_SERVER_ENV_VAR) if paired[SDK_TOKEN_ENV_VAR]
                          else (SDK_SERVER_ENV_VAR, SDK_TOKEN_ENV_VAR))
        raise _no_sign_in(
            f"{given} is set without {missing}, so Dataerai's SDK would pair a "
            "token with a server it was not signed in for. Set both, or neither"
        )

    failure: SignInError | None = None
    rest = None
    try:
        rest = _sdk_rest()
    except ImportError:
        failure = _no_sign_in(
            f"a stored sign-in needs the '{SDK_EXTRA}' extra, which is not "
            f"installed: pip install 'nimbus[{SDK_EXTRA}]'"
        )
    except Exception as exc:  # noqa: BLE001 - an SDK that will not load is reported
        failure = _no_sign_in(
            f"Dataerai's SDK, which reads a stored sign-in, could not be loaded "
            f"({type(exc).__name__})"
        )
    if failure is not None:
        raise failure

    server: object = None
    try:
        server = rest.resolve_server_url()
    except Exception as exc:  # noqa: BLE001 - the SDK's words are not shown
        failure = _no_sign_in(f"Dataerai's SDK found no stored sign-in ({type(exc).__name__})")
    if failure is not None:
        raise failure

    configured = dataerai_server(host)
    want = (configured.scheme, configured.hostname.lower(), configured.port)
    if not isinstance(server, str) or _origin(server) != want:
        said = shown(server, 200) if isinstance(server, str) else "no server"
        raise SignInError(
            f"the stored sign-in is for another server: it was made for "
            f"{said}, and {PAT_ENV_VAR} is unset while NIMBUS_CATALOG_HOST is "
            f"{shown(host, 200)}. nimbus sends a stored sign-in's token only to "
            f"the server it was made for. Sign in to this host with "
            f"`{SIGN_IN_COMMAND}`, or set {PAT_ENV_VAR}. Nothing was sent."
        )

    token: object = None
    try:
        token = rest.resolve_token()
    except Exception as exc:  # noqa: BLE001 - the SDK's words are not shown
        failure = _no_sign_in(
            f"Dataerai's SDK could not give the stored sign-in's token "
            f"({type(exc).__name__}); it may have expired"
        )
    if failure is not None:
        raise failure
    if not isinstance(token, str) or not token:
        raise _no_sign_in("Dataerai's SDK gave no token for the stored sign-in")
    return token
