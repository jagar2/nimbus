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

**The SDK is not waited for without end.** Asked for its token it refreshes
an expired sign-in over the network, with no bound of its own, and asked for
its server it may read a keyring that waits on a person. Each is called in a
thread of its own and given what the operation has left (``bounded``); one
that does not answer in it is a sign-in that could not be had, and nothing
is sent.

**What the SDK says is not shown.** Its errors may quote a sign-in, a
refresh token among it, so a failure here names the SDK's exception by its
type only, in nimbus's own words, and carries no context. Of the server it
names, only a scheme, a server and a port are shown, and only where that is
all it is: a user, a password or a query in it is never repeated.

**A person is told the whole command.** Dataerai's ``auth login`` signs in to
Dataerai's own development server unless it is told another (measured, the
command's help in the second live report of 2026-12-08, D.2c), and a sign-in
made there is one nimbus then refuses as made for another server. So every
message that says to sign in gives ``--server`` with the configured host
(``sign_in_command``).
"""

from __future__ import annotations

import importlib
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ..config import (
    PAT_ENV_VAR,
    CatalogConfigError,
    dataerai_server,
    remember_secret,
    shown,
)

#: The extra that installs Dataerai's SDK and its command-line tool.
SDK_EXTRA = "dataerai"

#: How a person signs in on a control PC, in Dataerai's own words for it.
#: **Never given to a person bare**: without ``--server`` it signs in to
#: Dataerai's development server (``sign_in_command``).
SIGN_IN_COMMAND = "dataerai auth login"

#: How long the SDK is given for one answer where the caller names no bound.
SDK_CALL_TIMEOUT_S = 30.0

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


def describe_source(source: str, host: str | None = None) -> str:
    """Where the token came from, in words for a person; with ``host``, the command that made it."""
    if source == FROM_VARIABLE:
        return PAT_ENV_VAR
    command = sign_in_command(host) if host is not None else SIGN_IN_COMMAND
    return f"Dataerai's stored sign-in for this host ({command})"


def origin_text(scheme: str, hostname: str, port: int) -> str:
    """An origin as a person writes one: the port left out where it is the scheme's own, IPv6 in brackets."""
    name = f"[{hostname}]" if ":" in hostname else hostname
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{name}" + ("" if port == default else f":{port}")


def sign_in_command(host: str) -> str:
    """The command that signs a person in **to the configured host**: ``dataerai auth login --server <origin>``.

    Measured: ``dataerai auth login`` without ``--server`` signs in to
    ``https://dev.dataerai.com`` (the command's own help, second live report
    of 2026-12-08, D.2c). The sign-in it stores is then for that server, and
    nimbus refuses it for any other, so a message that named the bare
    command would send a person round the same refusal for ever. The origin
    is ``host`` held to the rules a Dataerai host is held to, written as a
    scheme, a server and a port; where ``host`` is not one, the variable is
    named in its place and nothing of the value is repeated.
    """
    server: str | None = None
    try:
        configured = dataerai_server(host)
        server = origin_text(configured.scheme, configured.hostname, configured.port)
    except (CatalogConfigError, ValueError, TypeError, AttributeError):
        server = None
    if server is None:
        return f"{SIGN_IN_COMMAND} --server <the address in NIMBUS_CATALOG_HOST>"
    if "[" in server:
        server = f"'{server}'"  # a shell reads brackets as a pattern
    return f"{SIGN_IN_COMMAND} --server {shown(server, 300)}"


def named_origin(server: object) -> str | None:
    """``server`` as it may be shown, where it is an origin and nothing more; else ``None``.

    Written again from its scheme, server and port, never repeated as it
    came: what the SDK or the daemon calls its server is a URL someone
    typed, and may carry a user, a password or a query.
    """
    if not isinstance(server, str):
        return None
    parts = origin(server)
    return shown(origin_text(*parts), 200) if parts is not None else None


@dataclass
class _Outcome:
    answered: bool
    value: Any = None
    error: BaseException | None = None


def bounded(call: Callable[[], Any], seconds: float, *,
            name: str = "nimbus-dataerai-sdk") -> _Outcome:
    """``call()`` in a thread of its own, waited for ``seconds`` at most.

    For every call into Dataerai's SDK or its daemon, none of which bounds
    itself. Measured, a call of the SDK that waits on a daemon that died is
    not woken (second live report of 2026-12-08, D.14j). A thread left
    blocked is a daemon thread: it holds nothing of nimbus's and does not
    keep the process alive.
    """
    box = _Outcome(answered=False)
    done = threading.Event()

    def run() -> None:
        try:
            box.value = call()
        except BaseException as exc:  # noqa: BLE001 - handed to the caller
            box.error = exc
        finally:
            done.set()

    threading.Thread(target=run, name=name, daemon=True).start()
    box.answered = done.wait(max(0.0, seconds))
    return box


#: The SDK's answers that are under way and were given up on, by the SDK
#: module that was asked: what a later asking waits for, and does not ask
#: again beside.
_in_flight_lock = threading.Lock()
_in_flight: dict[int, tuple[Any, _Outcome, threading.Event]] = {}


def single_flight(owner: Any, call: Callable[[], Any], seconds: float, *,
                  name: str = "nimbus-dataerai-sdk") -> _Outcome:
    """``bounded``, with one call of ``owner``'s under way at a time: a call given up on is joined, not made again.

    Asked for its token, the SDK refreshes an expired sign-in: it sends the
    refresh token and is given a new one (they rotate). A call nimbus
    stopped waiting for is still doing that. A second call started beside
    it would send the same refresh token, and the instance was measured to
    revoke every token of a sign-in whose refresh token is used twice
    (second live report of 2026-12-08, D.8d to D.8g): the person would be signed out
    everywhere. So while a call for ``owner`` has not ended, whoever asks
    next waits, for its own ``seconds``, on that same call, and is given
    its answer.
    """
    with _in_flight_lock:
        running = _in_flight.get(id(owner))
        if running is None:
            box = _Outcome(answered=False)
            done = threading.Event()

            def run() -> None:
                try:
                    box.value = call()
                except BaseException as exc:  # noqa: BLE001 - handed to the caller
                    box.error = exc
                finally:
                    with _in_flight_lock:
                        if _in_flight.get(id(owner), (None, None, None))[2] is done:
                            del _in_flight[id(owner)]
                    done.set()

            _in_flight[id(owner)] = (owner, box, done)
            threading.Thread(target=run, name=name, daemon=True).start()
        else:
            _, box, done = running
    if not done.wait(max(0.0, seconds)):
        return _Outcome(answered=False)
    return _Outcome(answered=True, value=box.value, error=box.error)


def bearer_token(host: str, *, within: float | None = None) -> str:
    """The token for ``host``: ``NIMBUS_CATALOG_PAT``, or else Dataerai's stored sign-in.

    ``within`` is how many seconds the SDK is given in all, where it is
    asked: what the operation that needs the token has left, as
    ``DataeraiHttp`` gives it, or ``SDK_CALL_TIMEOUT_S`` where none is
    named. A stored sign-in's token is named to ``config.remember_secret``
    before it is returned, so nothing shown from here on can hold it.

    Raises ``SignInError`` naming what to set or run, having sent nothing.
    """
    token = os.environ.get(PAT_ENV_VAR)
    if token:
        return token
    limit = SDK_CALL_TIMEOUT_S if within is None else max(0.0, float(within))
    token = _stored_token(host, limit)
    remember_secret(token)
    return token


def _sdk_rest() -> Any:
    """Dataerai's ``dataerai.rest``, imported now. Raises ``ImportError`` without the extra."""
    return importlib.import_module("dataerai.rest")


def origin(url: str) -> tuple[str, str, int] | None:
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


def _no_sign_in(why: str, host: str) -> SignInError:
    return SignInError(
        f"{PAT_ENV_VAR} is not set, and {why}. Set {PAT_ENV_VAR} to a token "
        f"made in Dataerai's web app, or sign in to this host on this PC with "
        f"`{sign_in_command(host)}`. Nothing was sent."
    )


def _asked(call: Callable[[], Any], deadline: float, limit: float, what: str,
           host: str, *, one_at_a_time_for: Any = None) -> _Outcome:
    """One answer of the SDK, within what is left until ``deadline``; raises where none came in it.

    ``one_at_a_time_for`` is the SDK module, for the call that may refresh
    the sign-in: it is then never under way twice (``single_flight``).
    """
    left = deadline - time.monotonic()
    asked = (bounded(call, left) if one_at_a_time_for is None
             else single_flight(one_at_a_time_for, call, left))
    if not asked.answered:
        raise _no_sign_in(
            f"Dataerai's SDK did not {what} within the {limit:g} s nimbus gives it: "
            "it reads a stored sign-in, and refreshes an expired one over the "
            "network, without a bound of its own, and was not waited for", host)
    return asked


def _stored_token(host: str, limit: float = SDK_CALL_TIMEOUT_S) -> str:
    """The stored sign-in's token, once its server is shown to be ``host``.

    The SDK is given ``limit`` seconds in all for its two answers, each
    asked in a thread of its own (``bounded``). Every failure is raised
    outside the handler that caught its cause, so it keeps no context that
    quotes the SDK.
    """
    deadline = time.monotonic() + limit
    paired = {name: bool(os.environ.get(name)) for name in (SDK_TOKEN_ENV_VAR, SDK_SERVER_ENV_VAR)}
    if paired[SDK_TOKEN_ENV_VAR] != paired[SDK_SERVER_ENV_VAR]:
        given, missing = ((SDK_TOKEN_ENV_VAR, SDK_SERVER_ENV_VAR) if paired[SDK_TOKEN_ENV_VAR]
                          else (SDK_SERVER_ENV_VAR, SDK_TOKEN_ENV_VAR))
        raise _no_sign_in(
            f"{given} is set without {missing}, so Dataerai's SDK would pair a "
            "token with a server it was not signed in for. Set both, or neither",
            host)

    failure: SignInError | None = None
    rest = None
    try:
        rest = _sdk_rest()
    except ImportError:
        failure = _no_sign_in(
            f"a stored sign-in needs the '{SDK_EXTRA}' extra, which is not "
            f"installed: pip install 'nimbus[{SDK_EXTRA}]'", host)
    except Exception as exc:  # noqa: BLE001 - an SDK that will not load is reported
        failure = _no_sign_in(
            f"Dataerai's SDK, which reads a stored sign-in, could not be loaded "
            f"({type(exc).__name__})", host)
    if failure is not None:
        raise failure

    asked = _asked(rest.resolve_server_url, deadline, limit, "say which server it is signed in to",
                   host)
    if asked.error is not None:
        # The SDK's words are not shown: its exception is named by its type.
        raise _no_sign_in(
            f"Dataerai's SDK found no stored sign-in ({type(asked.error).__name__})", host)
    server: object = asked.value

    configured = dataerai_server(host)
    want = (configured.scheme, configured.hostname.lower(), configured.port)
    if not isinstance(server, str) or origin(server) != want:
        said = named_origin(server) or "a server it does not name as an origin"
        raise SignInError(
            f"the stored sign-in is for another server: it was made for "
            f"{said}, and {PAT_ENV_VAR} is unset while NIMBUS_CATALOG_HOST is "
            f"{shown(host, 200)}. nimbus sends a stored sign-in's token only to "
            f"the server it was made for. Sign in to this host with "
            f"`{sign_in_command(host)}`, or set {PAT_ENV_VAR}. Nothing was sent."
        )

    asked = _asked(rest.resolve_token, deadline, limit, "give the stored sign-in's token", host,
                   one_at_a_time_for=rest)
    if asked.error is not None:
        raise _no_sign_in(
            f"Dataerai's SDK could not give the stored sign-in's token "
            f"({type(asked.error).__name__}); it may have expired", host)
    token: object = asked.value
    if not isinstance(token, str) or not token:
        raise _no_sign_in("Dataerai's SDK gave no token for the stored sign-in", host)
    return token
