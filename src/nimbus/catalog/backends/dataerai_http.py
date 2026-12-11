"""HTTP to a Dataerai instance, with Python's standard library and nothing else.

Dataerai is reached through its documented REST API, and every request goes
through here. Dataerai's SDK is used for two things only, each in a module of
its own and only where its optional extra is installed: finding a stored
sign-in (``dataerai_signin``) and uploading a large file through its daemon
(``dataerai_daemon``). A control PC needs neither to deposit a run, so the HTTP
is ``http.client``, and everything a library would do by default is decided
here instead, on purpose:

* **The token goes in ``Authorization: Bearer`` to the configured host, and
  nowhere else.** It is ``NIMBUS_CATALOG_PAT``, or else Dataerai's stored
  sign-in for this host (``dataerai_signin.bearer_token``); it is asked for
  once for each operation (``DataeraiHttp.operation``) and forgotten when the
  operation ends, never kept on an object, and never put in a URL, a body, a
  log line or an error;
  a request whose URL would hold it, or a run of ``config.SECRET_RUN_CHARS``
  of it in any case, because the instance handed it back as a cursor or an
  ID, is not sent. Anything the instance says, and anything a
  person set, is shown only through ``config.shown``, which looks for the
  token before the text is changed in any way: an error's detail, a name in
  a 2xx answer, a media type and a status line alike. A token that came
  from the stored sign-in is in no environment variable for ``shown`` to
  read, so the token of every request is named to ``config`` as it is
  handed over (``config.remember_secret``), and ``shown`` hides it whether
  or not the caller passed it. No exception nimbus
  raises keeps the one it replaced as its context, since that may quote the
  instance verbatim.
* **The host is held to its rules here, not only in ``from_env``.**
  ``config.dataerai_server`` is asked again when a ``DataeraiHttp`` is made,
  so a configuration built by hand cannot send the token in clear or to a
  server other than the one written, and the port is always passed to
  ``http.client``, which would otherwise read the last group of an IPv6
  address as one.
* **TLS is verified, and trusted as configured and no other way.**
  ``NIMBUS_CATALOG_CA_BUNDLE`` replaces the system trust store with one named
  file; nothing switches verification off, and a configuration that asks for
  it is refused. The context is built here rather than by
  ``ssl.create_default_context``, which also reads ``SSL_CERT_FILE`` and
  ``SSL_CERT_DIR`` (a second way to widen trust) and ``SSLKEYLOGFILE`` (which
  writes the keys of every session, and so the token, to a file). Plain HTTP
  is allowed only to this machine.
* **A redirect is never followed.** A ``Location`` the instance names is a host
  nobody configured, and following it would hand that host the token.
  ``http.client`` follows nothing, which is one reason it is used rather than
  ``urllib.request``; the other is that ``urllib`` reads proxy settings from
  the environment and would route the token through them.
* **No proxy, no cookie, no connection reuse.** Each attempt is one fresh
  connection, so a half-read answer cannot poison the next request.
* **Every wait is bounded** by ``NIMBUS_CATALOG_DATAERAI_TIMEOUT_S`` (``T``):
  each wait for bytes, and the connection with its TLS handshake as a whole;
  the whole of one answer, from the request sent to its last byte, by
  ``4 × T``, however slowly it trickles in; and one operation (a backend
  method, a listing, a step of the check), its waits between tries included,
  by ``10 × T``. When an operation's time is spent it fails and sends
  nothing more, so no instance can hold a run's teardown longer than that.
* **Retries are few and polite.** At most ``MAX_ATTEMPTS`` tries, on a
  connection that failed or timed out before the answer began, and on 429,
  502, 503 and 504. An answer that began and then stopped, cut or stalled,
  was received: the request is not sent again, since for anything but a
  ``GET`` the instance may have acted on it. A request that makes something
  new at each arrival is sent with ``resend=False``: once it may have
  arrived (it was sent and no answer came, or a gateway answered 502 or 504
  in the instance's place) it fails as ``Unanswered`` for its caller to
  undo, where one that never reached the instance, or was answered 429 or
  503 by it, is still tried again. A
  ``Retry-After`` of up to ``MAX_RETRY_AFTER_S`` is honoured; a longer one
  fails at once rather than holding a run's teardown for an hour. The waits
  are at least 0.5 s, 1 s and 2 s whatever ``Retry-After`` says, so an
  instance that asks for no wait is not asked again at once; a wait longer
  than the operation has left fails at once.
* **An answer is untrusted.** It must be JSON, at most ``MAX_ANSWER_BYTES``
  and ``MAX_ANSWER_VALUES``, strict (no ``NaN``), and the caller then checks
  its shape. A header given twice is read as both values, as HTTP combines
  them, so the second cannot quietly override the first. Only a 404 whose
  body is JSON means absent: the instance answers a path it does not route
  404 with an HTML page. Any other status is a failure that says which, in
  the instance's words, whatever shape they come in, with the field they
  are about. Running out of a bound is a refusal naming it, never a
  ``MemoryError``.
* **No body is sent over ``MAX_BODY_BYTES``**, the most the instance takes
  (D12); a larger one is refused before anything is sent, naming its size
  and the limit.
* **A payload goes to the storage the instance names, and nothing else of
  nimbus's goes with it** (``DataeraiHttp.put_payload``). The address is the
  instance's answer and is held to the host's rules before a connection is
  tried (``storage_address``): plain HTTP to this machine only, and only
  where the instance itself is on this machine, a server
  named as a resolver takes it, no user or password, never the token. The
  ``PUT`` carries no ``Authorization`` and no cookie; it streams the file a
  piece at a time, hashing what it sends, and cuts the body short where the
  file is not what was declared. Its answer is read to a bound and shown
  only as its status and an error document's code, since a storage's error
  repeats the address, live signature and all. The storage credentials a
  transfer's answer carries are never read here at all.
"""

from __future__ import annotations

import email.utils
import hashlib
import http.client
import json
import math
import os
import random
import re
import socket
import ssl
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote, unquote_plus, urlencode, urlsplit

from ... import __version__
from ..config import (
    CA_BUNDLE_ENV_VAR,
    DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
    DATAERAI_TIMEOUT_ENV_VAR,
    DATAERAI_TIMEOUT_RANGE_S,
    HOST_ENV_VAR,
    INSECURE_ENV_VAR,
    PAT_ENV_VAR,
    CatalogConfig,
    CatalogConfigError,
    _is_ipv6_literal,
    _is_loopback,
    _is_server_name,
    _secrets,
    dataerai_server,
    holds_secret,
    remember_secret,
    shown,
)
from .dataerai_signin import bearer_token

#: Tries of one request, the first included.
MAX_ATTEMPTS = 4

#: The ``code`` of Dataerai's refusal of every request but ``/api/me/`` from a
#: user who has not accepted the instance's current terms, answered 403 with
#: ``{"code": "terms_acceptance_required", "pending": [...]}``. Read in
#: Dataerai's code (first live report of 2026-12-08), not measured: the
#: measured instance had no terms to accept.
TERMS_CODE = "terms_acceptance_required"

#: What a refusal for that code adds: only a person can accept, and in a browser.
TERMS_ADVICE = (" The token's user has not accepted the instance's terms: they must sign in "
                "to Dataerai's web app in a browser and accept them; nimbus cannot.")

#: What Dataerai's 403 says of a token made without the scope a request needs.
#: Measured: a token with the read scope only is answered 403 ``{"detail":
#: "Token does not have the required scope."}`` on every write (first live
#: report of 2026-12-08, item 2).
SCOPE_TEXT = "does not have the required scope"

#: What a refusal for want of scope adds.
SCOPE_ADVICE = (" The token was made without the scope this request needs: a token that "
                "deposits needs read and write.")


def refused_for_the_account(exc: BaseException) -> bool:
    """Whether ``exc`` is a 403 about the token or its user, not about the object asked for.

    The token's scope, or terms its user has not accepted: every write is
    refused alike, and saying that the user may not write to this place
    would send a person to the wrong setting.
    """
    if getattr(exc, "status", None) != 403:
        return False
    detail = getattr(exc, "detail", None)
    return (getattr(exc, "code", None) == TERMS_CODE
            or (isinstance(detail, str) and SCOPE_TEXT in detail.lower()))

#: Statuses worth another try: the instance said it is busy or a gateway
#: between failed. Anything else is an answer, and repeating it changes nothing.
RETRY_STATUSES = frozenset({429, 502, 503, 504})

#: Of those, the two a gateway gives in the instance's place, which do not say
#: whether the instance took the request: a request that must not arrive
#: twice (``resend=False``) is not sent again after one.
_GATEWAY_STATUSES = frozenset({502, 504})

#: The longest ``Retry-After`` honoured. Longer means the instance is down for
#: maintenance, and waiting it out inside a run's teardown would hold the
#: microscope's next acquisition hostage to the catalogue.
MAX_RETRY_AFTER_S = 60.0

#: Waits before the second, third and fourth try when no ``Retry-After`` came.
BACKOFF_S = (0.5, 1.0, 2.0)

#: The largest answer read: 8 MiB. Nothing nimbus asks Dataerai for is near
#: this (a full page of a listing is tens of kilobytes); an answer that is
#: larger is broken or hostile, and reading it whole would let the instance
#: choose how much memory the control PC spends.
MAX_ANSWER_BYTES = 8 * 1024 * 1024

#: The most JSON values one answer may hold, counted before it is parsed (as
#: its commas, ``[`` and ``{``, which is never fewer). A parsed value costs
#: far more than its bytes: 8 MiB of ``{},`` is nearly three million
#: dictionaries and some hundreds of megabytes, where AC-0001-77 holds the
#: whole check under 384 MiB. Nothing nimbus asks for holds a hundredth of
#: this.
MAX_ANSWER_VALUES = 1_000_000

#: One operation is given this many timeouts as a whole, its waits included.
OPERATION_TIMEOUTS = 10

#: One answer is given this many timeouts, from its request sent to its last byte.
ANSWER_TIMEOUTS = 4

#: The most digits of a ``Retry-After`` read as a number of seconds. A day is
#: five; more than nine is no wait any instance means, and is read as a value
#: that cannot be read, which changes nothing, rather than as a wait so long
#: that the request fails at once.
MAX_RETRY_AFTER_DIGITS = 9

#: The largest request body sent: 2621440 bytes (2.5 MiB). Measured: Dataerai
#: answers a larger body, sent with a bearer token, 400 with an HTML page and
#: closes the connection without reading it (first live report of
#: 2026-12-08, item 10). The developer decided such a body is refused before
#: it is sent, naming its size and the limit (D12), so a record too large to
#: deposit says why instead of failing as a broken connection.
MAX_BODY_BYTES = 2621440

#: How much of what an instance says is shown in an error.
MAX_SHOWN_CHARS = 300

#: How much of one of nimbus's own messages is kept. Each part that came from
#: elsewhere has been through ``shown`` already; the whole is too.
MAX_MESSAGE_CHARS = 2000

#: Sent as ``User-Agent``, so an instance's administrator can tell nimbus's
#: requests from a person's.
USER_AGENT = f"nimbus/{__version__}"

#: What a bearer token may hold: visible ASCII, no space.
_HEADER_SAFE = re.compile(r"[\x21-\x7e]+")


class DataeraiError(RuntimeError):
    """A request to Dataerai failed. ``status`` is the HTTP status, if one came.

    The message says what happened in words a person at the microscope can act
    on, and carries at most ``MAX_SHOWN_CHARS`` of what the instance said, with
    no control character and never the token.

    ``fields`` are the names of the fields a refusal is about, where its
    body is a JSON object keyed by them, as Dataerai refuses a field
    (``{"record_type": ["..."]}``, first live report of 2026-12-08, item 10).
    They are for deciding what to do, as whether a write may be sent again
    with another type, and are never shown.

    ``code`` is the refusal's ``code`` where its body gives one as a short
    word, as Dataerai names a quota it has no room for
    (``ERR_QUOTA_EXCEEDED``, first live report of 2026-12-08, item 9). Like
    ``fields`` it is for deciding, and is never shown as it came.
    """

    def __init__(self, message: str, *, status: int | None = None,
                 detail: str | None = None, fields: frozenset[str] = frozenset(),
                 code: str | None = None):
        # The whole message through shown as well as each part of it: a
        # message is composed in many places, and this is the one every
        # DataeraiError passes.
        super().__init__(shown(message, MAX_MESSAGE_CHARS))
        self.status = status
        self.detail = detail
        self.fields = fields
        self.code = code


class Unanswered(DataeraiError):
    """A request that was sent, got no answer nimbus can read, and is not sent a second time.

    Raised only for a request made with ``resend=False``, one that makes
    something new each time the instance takes it (a content version, a
    transfer): the connection was made and the request went out, and then no
    byte came, or a gateway answered 502 or 504 in the instance's place. The
    instance may have acted on it or not, and nothing here can say which. A
    caller that knows how to find and remove what it may have made does so,
    and only then asks again.
    """


class BodyTooLarge(ValueError):
    """A request body over ``MAX_BODY_BYTES``, refused before anything was sent.

    A ``ValueError``: what is too large is the record nimbus was given, not
    the instance's answer, and repeating the call changes nothing.
    """


def encode_body(body: Any) -> bytes:
    """A request body as it is sent: strict JSON, in UTF-8, nothing escaped that need not be."""
    return json.dumps(body, allow_nan=False, ensure_ascii=False).encode("utf-8")


def refuse_large_body(size: int, what: str) -> None:
    """Raise ``BodyTooLarge`` for a body of ``size`` bytes over ``MAX_BODY_BYTES``."""
    if size > MAX_BODY_BYTES:
        raise BodyTooLarge(
            f"the body of {what} would be {size} bytes, over the limit of "
            f"{MAX_BODY_BYTES} bytes a Dataerai instance takes; nothing was sent."
        )


@dataclass(frozen=True)
class Answer:
    """What the instance answered: status, headers, the parsed JSON body, its size.

    ``headers`` are keyed by lower-cased name; a header given more than once
    holds every value, joined by ``", "`` as HTTP joins them, and its name is
    in ``repeated``. ``size`` is the bytes of the body as read.
    """

    status: int
    headers: dict[str, str]
    body: Any
    size: int = 0
    repeated: frozenset[str] = frozenset()

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def _scrub(text: object, token: str | None) -> str:
    """What the instance said, through ``shown``, for a message about one request."""
    return shown(text, MAX_SHOWN_CHARS, token=token)


#: What parsing an untrusted body may raise, besides a ``ValueError`` for text
#: that is not JSON: ``RecursionError`` for arrays nested past what the parser
#: takes, which 200,000 ``[`` are.
_NOT_JSON = (UnicodeDecodeError, ValueError, RecursionError)


def _parsed_error(raw: bytes) -> tuple[bool, Any]:
    """Whether an error answer's body is JSON, and what it holds.

    Held to the bounds of a 2xx answer before it is parsed: an error is no
    more trusted than a success. An empty body is neither: it is not
    reported as text that is not JSON.
    """
    if not raw.strip() or _values_in(raw) > MAX_ANSWER_VALUES:
        return False, None
    try:
        return True, json.loads(raw.decode("utf-8"))
    except (*_NOT_JSON, MemoryError):
        return False, None


def _detail_of(raw: bytes, token: str | None) -> str | None:
    """What an error answer says, in the instance's words, made safe to show.

    Dataerai was measured to refuse in several shapes (first live report of
    2026-12-08, item 10): ``{"detail": "..."}``; ``{"<field>": ["..."]}``;
    ``{"<field>": "..."}``; one nested by index,
    ``{"file_hashes": {"0": {"sha256": ["..."]}}}``; and
    ``{"non_field_errors": [...]}``. ``detail`` (or ``message``, ``error``)
    is given alone where there is one; otherwise every message is given with
    the dotted path of the field it is about, since "This field may not be
    blank." is no help without the field's name. At most ``MAX_SHOWN_CHARS``
    of the whole, through ``shown``.
    """
    is_json, parsed = _parsed_error(raw)
    if not is_json:
        return None
    if isinstance(parsed, dict):
        for key in ("detail", "message", "error"):
            if isinstance(parsed.get(key), str):
                return _scrub(parsed[key], token)
    said: list[str] = []
    _said_in(parsed, "", said)
    if not said:
        return None
    return _scrub("; ".join(said), token)


#: The longest field name ``_fields_of`` keeps. Dataerai's are short words.
_MAX_FIELD_CHARS = 64


def _fields_of(raw: bytes) -> frozenset[str]:
    """The names of the fields an error answer is about: the keys of its JSON object, if it is one.

    Only names up to ``_MAX_FIELD_CHARS`` are kept; a longer one is no field
    nimbus sends.
    """
    is_json, parsed = _parsed_error(raw)
    if not is_json or not isinstance(parsed, dict):
        return frozenset()
    return frozenset(key for key in parsed
                     if isinstance(key, str) and len(key) <= _MAX_FIELD_CHARS)


#: What a refusal's ``code`` may be to be kept: a word of letters, digits and
#: underscores, as Dataerai writes its codes (``ERR_QUOTA_EXCEEDED``,
#: ``statement_timeout``).
_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def _code_of(raw: bytes) -> str | None:
    """An error answer's ``code``, where its body is a JSON object that gives one as a short word."""
    is_json, parsed = _parsed_error(raw)
    if not is_json or not isinstance(parsed, dict):
        return None
    code = parsed.get("code")
    return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else None


#: The most messages gathered from one error answer. What is shown is cut at
#: ``MAX_SHOWN_CHARS`` in any case; this bounds the walk.
_MAX_SAID = 20


def _said_in(value: Any, path: str, said: list[str], depth: int = 0) -> None:
    """Each text of an error body, with the dotted path to it, into ``said``."""
    if len(said) >= _MAX_SAID or depth > 8:
        return
    if isinstance(value, str):
        said.append(f"{path}: {value}" if path and path != "non_field_errors" else value)
    elif isinstance(value, list):
        for item in value:
            _said_in(item, path, said, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            _said_in(item, f"{path}.{key}" if path else str(key), said, depth + 1)


def _is_json_type(headers: dict[str, str]) -> bool:
    """Whether an answer's ``Content-Type`` is JSON, compared lowered and cut at its parameters."""
    given = headers.get("content-type", "")
    return given.split(";")[0].strip().lower() == "application/json"


def _values_in(raw: bytes) -> int:
    """At least the number of JSON values in ``raw``, counted without parsing it."""
    return raw.count(b",") + raw.count(b"[") + raw.count(b"{")


def _api_path_refused(path: str) -> bool:
    """Whether ``path`` is not one nimbus sends: under ``/api/``, without a dot part.

    A ``.`` or ``..`` part, or an empty one, would let an ID from a
    configuration built by hand, or from an answer, name a path the code
    did not mean (``/api/projects/../../admin/``), with the token.
    """
    if not path.startswith("/api/") or "?" in path or "#" in path or "\\" in path:
        return True
    parts = path.split("/")[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    return any(part in ("", ".", "..") for part in parts)


def system_trust() -> ssl.SSLContext:
    """A client context that trusts the system's store and nothing the environment adds.

    What ``ssl.create_default_context`` would load, without the variables it
    also reads: the CAs OpenSSL was built to trust, at the paths it was built
    with, and on Windows the system's CA and ROOT stores, as Python itself
    loads them.
    """
    context = _client_context()
    paths = ssl.get_default_verify_paths()
    cafile = paths.openssl_cafile if paths.openssl_cafile and os.path.isfile(paths.openssl_cafile) else None
    capath = paths.openssl_capath if paths.openssl_capath and os.path.isdir(paths.openssl_capath) else None
    if cafile or capath:
        context.load_verify_locations(cafile=cafile, capath=capath)
    if sys.platform == "win32":  # pragma: no cover - the tests run on Linux
        for store in ("CA", "ROOT"):
            certs = bytearray()
            try:
                for cert, encoding, trust in ssl.enum_certificates(store):
                    if encoding == "x509_asn" and (
                            trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
                        certs.extend(cert)
            except PermissionError:
                continue
            if certs:
                context.load_verify_locations(cadata=bytes(certs))
    return context


def _client_context() -> ssl.SSLContext:
    """A TLS client context that verifies the certificate and its name, trusting nothing yet.

    ``PROTOCOL_TLS_CLIENT`` requires a certificate and checks the host's
    name. At least TLS 1.2, and the strict X.509 checks Python 3.13 makes its
    default. No key log is kept, whatever ``SSLKEYLOGFILE`` says.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= getattr(ssl, "VERIFY_X509_STRICT", 0)
    context.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    return context


def _retry_after(value: str | None, now: float) -> float | None:
    """Seconds a ``Retry-After`` asks for, or ``None`` if absent or unreadable.

    Both of its documented forms: a number of seconds, and an HTTP date.
    Seconds are ASCII digits only, at most ``MAX_RETRY_AFTER_DIGITS`` of
    them: ``str.isdigit`` is true for ``²`` and other digits ``float``
    refuses, and a header is the instance's to write. Anything else that
    cannot be read is ``None``, never an exception, and a ``None`` changes
    nothing: the wait is the backoff's (AC-0001-76).
    """
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        if len(value) > MAX_RETRY_AFTER_DIGITS:
            return None
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
        if when is None:
            return None
        return max(0.0, when.timestamp() - now)
    except (TypeError, ValueError, IndexError, OverflowError, OSError):
        return None


class DataeraiHttp:
    """Requests to one Dataerai instance, as the module docstring describes.

    Construction opens nothing and reads no token: a run that ends up not
    depositing must not have needed credentials or a network to get that far.
    ``sleep`` and ``clock`` are injectable so tests of the retry policy need
    not wait in real time, and ``token_for`` so a test of the sign-in need
    not install Dataerai's SDK.
    """

    def __init__(self, config: CatalogConfig, *,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time,
                 token_for: Callable[[str], str] = bearer_token):
        # The host's rules are held here as well as in from_env: this is what
        # sends the token, and a configuration built by hand has been through
        # nothing. So plain HTTP to another machine, a user and password, a
        # path, and an IPv6 host http.client would cut short are refused
        # here too, and the port is always given.
        if config.insecure:
            raise CatalogConfigError(
                INSECURE_ENV_VAR,
                "the Dataerai backend never turns TLS verification off. Give "
                f"the CA that signs the instance's certificate in {CA_BUNDLE_ENV_VAR}.",
            )
        server = dataerai_server(config.host)
        # And the wait: 0 makes every socket non-blocking, so every request
        # fails at once; NaN or infinity no socket takes. Above the range
        # from_env allows is refused too; below it is a test's to choose.
        timeout = config.timeout_s
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 0 < timeout <= DATAERAI_TIMEOUT_RANGE_S[1]):
            raise CatalogConfigError(
                DATAERAI_TIMEOUT_ENV_VAR,
                f"{shown(repr(timeout), 40)} is not a number of seconds above 0 "
                f"and at most {DATAERAI_TIMEOUT_RANGE_S[1]:g}.",
            )
        if getattr(config, "dataerai_personal", False) and token_for is bearer_token:
            # With personal sign-in the only token is the logged-in person's,
            # handed in by dataerai_personal. The default source is the OS
            # account's own sign-in, which everyone at the PC shares: it is
            # refused here, where the token is asked for, so nothing built
            # on this class (DataeraiInstance, DataeraiCatalog, a probe) can
            # fall back to it by leaving the argument out.
            raise CatalogConfigError(
                DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
                "is 1, so a request to Dataerai carries the logged-in person's own "
                "sign-in, which nimbus.catalog.backends.dataerai_personal hands it. "
                "Nothing was sent.")
        self._config = config
        self._scheme = server.scheme
        self._hostname = server.hostname
        self._port = server.port
        self._timeout = float(timeout)
        self._sleep = sleep
        self._clock = clock
        self._token_for = token_for
        self._tls: ssl.SSLContext | None = None
        # The token of the operation under way in each thread, and how deep.
        self._held = threading.local()

    @property
    def host(self) -> str:
        """The instance, as the person configured it, as it may be shown."""
        return shown(self._config.host, 200)

    # --- the token, one operation at a time ------------------------------------

    @contextmanager
    def operation(self) -> Iterator[None]:
        """One operation: the token is asked for at its first request and forgotten at its end.

        A backend method, a listing, a step of the check: each is one. A
        stored sign-in's token may be refreshed or revoked between two runs
        of a microscope, so it is asked for again each time and not kept on
        an object for the life of a process. Within one operation it is
        asked once, so a listing of a hundred pages does not ask the SDK a
        hundred times. An operation begun inside another is part of it.
        Requests outside any operation ask for the token each time.

        **An operation is also given ``OPERATION_TIMEOUTS`` timeouts as a
        whole**, from its start, the waits between tries included: no
        instance can hold a step of the check, or a run's teardown, longer,
        however it paces its answers. A request outside any operation is an
        operation of its own.
        """
        held = self._held
        if getattr(held, "depth", 0):
            held.depth += 1
            try:
                yield
            finally:
                held.depth -= 1
            return
        held.depth, held.token = 1, None
        held.deadline = time.monotonic() + self.operation_s
        try:
            yield
        finally:
            held.depth, held.token, held.deadline = 0, None, None

    @property
    def operation_s(self) -> float:
        """The longest one operation may take, its waits included."""
        return OPERATION_TIMEOUTS * self._timeout

    def _left(self, deadline: float) -> float:
        return deadline - time.monotonic()

    def _out_of_time(self, what: str) -> DataeraiError:
        return DataeraiError(
            f"{self.host} did not answer in time for {what}: nimbus gives one "
            f"operation {self.operation_s:g} s ({OPERATION_TIMEOUTS} times "
            f"{DATAERAI_TIMEOUT_ENV_VAR}), waits included, and it took too "
            "long. Nothing more was sent."
        )

    def _token(self) -> str:
        """The token for the next request: the operation's, asked for once, or a fresh one."""
        held = self._held
        if not getattr(held, "depth", 0):
            return self._asked_token(self.operation_s)
        if held.token is None:
            held.token = self._asked_token(self._left(held.deadline))
        return held.token

    def _asked_token(self, within: float) -> str:
        """Ask for the token, within ``within`` seconds, and have every ``shown`` look for it from now on.

        Dataerai's SDK refreshes a stored sign-in over the network when it is
        asked for its token, with no bound of its own, so ``bearer_token`` is
        told how long the operation has left and gives up there. The token
        is named to ``config.remember_secret`` before anything else is done
        with it: a stored sign-in's is in no variable, and a message made
        anywhere in the process, of anything the instance says from here on,
        must find it.
        """
        if self._token_for is bearer_token:
            token = bearer_token(self._config.host, within=max(0.0, within))
        else:
            token = self._token_for(self._config.host)
        remember_secret(token)
        return token

    def shown(self, text: object, limit: int = MAX_SHOWN_CHARS) -> str:
        """``text`` the instance said, made safe to show, searched for this operation's token too.

        What an operation hands back to be shown after it ends is passed
        through this before it ends: the token is forgotten then, and a
        stored sign-in's token is in no variable that ``config.shown`` could
        look in later.
        """
        return shown(text, limit, token=getattr(self._held, "token", None))

    # --- one request --------------------------------------------------------

    def get(self, path: str, query: dict[str, str] | None = None) -> Answer:
        """``GET`` a path under ``/api/``; see ``request``."""
        return self.request("GET", path, query=query)

    def request(self, method: str, path: str, *,
                query: dict[str, str] | None = None,
                body: Any = None, resend: bool = True) -> Answer:
        """Send one request, with retries, and return the instance's answer.

        **``resend=False`` is for a request that makes something new each
        time the instance takes it**, as a content declaration makes a
        version and a transfer request a transfer. Such a request is tried
        again only where it cannot have arrived: the connection could not be
        made, or the instance said it was busy (429, 503). Once it was sent,
        no answer (no byte, a connection that closed, a gateway's 502 or
        504) raises ``Unanswered`` at once, since the instance may have
        acted on it and a second copy would make a second version, which
        blocks the record for an hour. Every other request may be sent
        again as it is: a read, a ``PATCH`` or a ``DELETE`` changes nothing
        by being repeated, and each other ``POST`` nimbus sends is answered
        by the instance as the first was or with a 409 nimbus reads as done
        (a create of a title held, the folder tree, a write under the
        metadata lock, an identical edge, a completion, an abort).

        Returns any 2xx and the 404 a caller may read as absent. Raises
        ``DataeraiError`` for every other status, for a redirect, for an answer
        that is not strict JSON within ``MAX_ANSWER_BYTES`` and
        ``MAX_ANSWER_VALUES``, and for a connection that could not be made or
        verified. Raises ``dataerai_signin.SignInError``, a
        ``RuntimeError`` naming ``NIMBUS_CATALOG_PAT``, before anything is
        sent when no token can be had.

        **Every failure is raised outside the handler that caught its
        cause**, so it carries no ``__context__``: the cause is often
        ``http.client``'s, quoting a status line or a header the instance
        wrote, and a traceback or a tool that records contexts would show it
        whole.
        """
        if _api_path_refused(path):
            raise ValueError("not an API path nimbus sends: "
                             + self.shown(path, 120))
        token = self._token()  # first: no token, no connection
        if not isinstance(token, str) or not _HEADER_SAFE.fullmatch(token):
            # Checked here because http.client's own refusal quotes the
            # header's value, which would put the token in an error.
            where = (PAT_ENV_VAR if os.environ.get(PAT_ENV_VAR)
                     else "the token of Dataerai's stored sign-in")
            raise DataeraiError(
                f"{where} holds a space, a line break or another "
                "character a token cannot have. Nothing was sent."
            )
        target = quote(path, safe="/-_.~")
        if query:
            target += "?" + urlencode(query)
        if (holds_secret(target, token=token)
                or holds_secret(unquote_plus(target), token=token)):
            # Only the instance could have put it there, as a cursor or an ID
            # it handed back; a URL is written to its access log and to any
            # proxy's, which record URLs and not headers.
            raise DataeraiError(
                f"{self.host} handed back the token as part of the next "
                f"address to ask ({method} {shown(path, 120, token=token)}); "
                "nimbus does not put the token in a URL, and sent nothing. It "
                "is not what the API documents."
            )
        payload = None
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            payload = encode_body(body)
            refuse_large_body(len(payload), f"{method} {shown(path, 120, token=token)}")
            headers["Content-Type"] = "application/json"

        what = f"{method} {shown(path, 120, token=token)}"
        deadline = getattr(self._held, "deadline", None)
        if not getattr(self._held, "depth", 0) or deadline is None:
            deadline = time.monotonic() + self.operation_s
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            failure: DataeraiError | None = None
            again = False
            unreached: BaseException | None = None
            sent = False
            if self._left(deadline) <= 0:
                raise self._out_of_time(what)
            try:
                status, answer_headers, raw = self._exchange(
                    method, target, headers, payload, deadline, token)
            except _OutOfTime:
                failure = self._out_of_time(what)
            except ssl.SSLCertVerificationError as exc:
                failure = DataeraiError(
                    f"the certificate of {self.host} could not be verified "
                    f"({_scrub(exc.verify_message or exc, token)}). If the "
                    f"instance's certificate is signed by your institute's CA, "
                    f"give that CA's file in {CA_BUNDLE_ENV_VAR}."
                )
            except ssl.SSLError as exc:
                failure = DataeraiError(
                    f"a TLS connection to {self.host} could not be made "
                    f"({_scrub(exc, token)}). Check {HOST_ENV_VAR} and "
                    f"{CA_BUNDLE_ENV_VAR}."
                )
            except UnicodeError:
                # The IDNA codec refusing the server's name. config.from_env
                # refuses such a name first; this keeps one that reaches here
                # a failure that says so rather than a traceback.
                failure = DataeraiError(
                    f"the server's name in {HOST_ENV_VAR} cannot be looked up "
                    f"as written. Give https://<server> with a name of letters, "
                    f"digits, hyphens and dots."
                )
            except _AnswerCut as exc:
                # The status line came, so the request reached the instance:
                # not sent again, whatever the method.
                failure = DataeraiError(
                    f"{self.host} stopped partway through its answer to {what} "
                    f"({type(exc.cause).__name__}: {_scrub(exc.cause, token)}): "
                    "the answer was cut short of what it announced, and is not "
                    "what the API documents. The request reached it and was not "
                    "sent again."
                )
            except _Unanswered as exc:
                unreached, sent = exc.cause, True
            except (OSError, http.client.HTTPException) as exc:
                unreached = exc
            except MemoryError:
                failure = _out_of_memory(self.host, what)
            if unreached is not None:
                timed_out = isinstance(unreached, (socket.timeout, TimeoutError))
                if sent and not resend:
                    failure = Unanswered(
                        f"{self.host} gave no answer to {what} ("
                        + (f"no byte within {self._timeout:g} s" if timed_out else
                           f"{type(unreached).__name__}: {_scrub(unreached, token)}")
                        + "). The request was sent, and nimbus does not send this "
                        "one twice: the instance may have acted on it.")
                elif last and timed_out:
                    failure = DataeraiError(
                        f"{self.host} did not answer in time ({self._timeout:g} s "
                        f"per wait, {MAX_ATTEMPTS} tries) for {what}."
                    )
                elif last:
                    failure = DataeraiError(
                        f"could not reach {self.host} for {what} after "
                        f"{MAX_ATTEMPTS} tries: {type(unreached).__name__}: "
                        f"{_scrub(unreached, token)}"
                    )
                again = True
            if failure is not None:
                raise failure
            if again:
                self._wait(self._backoff(attempt), deadline, what)
                continue

            if status in _GATEWAY_STATUSES and not resend:
                # A gateway between answered in the instance's place: whether
                # the instance took the request is not known.
                raise Unanswered(
                    f"{self.host} answered {status} to {what}: a gateway's answer, "
                    "which does not say whether the instance took the request. "
                    "nimbus does not send this one twice: the instance may have "
                    "acted on it.", status=status)
            if status in RETRY_STATUSES:
                asked = _retry_after(answer_headers.get("retry-after"), self._clock())
                if asked is not None and asked > MAX_RETRY_AFTER_S:
                    raise DataeraiError(
                        f"{self.host} answered {status} to {what} and asked "
                        f"to be retried after {asked:.0f} s, longer than nimbus "
                        f"waits ({MAX_RETRY_AFTER_S:.0f} s). Try again later.",
                        status=status,
                    )
                if last:
                    detail = _detail_of(raw, token)
                    raise DataeraiError(
                        f"{self.host} answered {status} to {what}, {MAX_ATTEMPTS} "
                        f"times." + (f" It said: {detail}" if detail else ""),
                        status=status, detail=detail,
                    )
                floor = BACKOFF_S[min(attempt, len(BACKOFF_S)) - 1]
                if asked is not None and asked > self._left(deadline):
                    raise DataeraiError(
                        f"{self.host} answered {status} to {what} and asked to "
                        f"be retried after {asked:.0f} s, longer than the "
                        f"{max(0.0, self._left(deadline)):.1f} s this operation "
                        f"has left of the {self.operation_s:g} s nimbus gives "
                        "it. Try again later.",
                        status=status,
                    )
                self._wait(self._backoff(attempt) if asked is None else max(asked, floor),
                           deadline, what)
                continue

            return self._believe(status, answer_headers, raw, what, token)
        raise AssertionError("unreachable")  # pragma: no cover

    def _wait(self, seconds: float, deadline: float, what: str) -> None:
        """Wait before the next try, or fail now if the operation has not that long left.

        Failing at once, rather than waiting what is left and then failing,
        gives the time back to the run that is waiting on the catalogue.
        """
        if seconds >= self._left(deadline):
            raise self._out_of_time(what)
        self._sleep(seconds)

    def pause(self, attempt: int) -> None:
        """Wait as a request waits before its try ``attempt + 1``, for a caller that tries a step again itself."""
        self._sleep(self._backoff(attempt))

    def _backoff(self, attempt: int) -> float:
        """The wait after try ``attempt``: its floor, plus up to a quarter more.

        The spread keeps many clients that failed together from returning
        together. The floor holds when ``Retry-After`` asks for less, so an
        instance that says it is busy is never asked again at once.
        """
        base = BACKOFF_S[min(attempt, len(BACKOFF_S)) - 1]
        return base * (1.0 + 0.25 * random.random())

    def _believe(self, status: int, headers: dict[str, str], raw: bytes,
                 what: str, token: str) -> Answer:
        """Turn one answer into an ``Answer``, or a failure that says why."""
        repeated = frozenset(n for n in headers.pop(_REPEATED, "").split(", ") if n)
        if 300 <= status < 400:
            raise DataeraiError(
                f"{self.host} answered {what} with a redirect ({status}). nimbus "
                f"does not follow redirects, so the token never reaches a host "
                f"nobody configured. Set {HOST_ENV_VAR} to the address the "
                f"instance is really served from.",
                status=status,
            )
        if status == 404:
            # Only a 404 whose body is JSON means absent. Measured: a path
            # the instance does not route is answered 404 with an HTML page
            # (first live report of 2026-12-08, item 6), and reading that as
            # "no such record" would deposit a second record, or report none,
            # because of a wrong path or a proxy in front of the instance.
            is_json, parsed = _parsed_error(raw)
            if not is_json or not _is_json_type(headers):
                raise DataeraiError(
                    f"{self.host} answered 404 to {what} with a body that is not "
                    "JSON: a path the instance does not route, not an object it "
                    f"lacks. It is not what the API documents. Is {HOST_ENV_VAR} "
                    "the Dataerai instance itself?",
                    status=status,
                )
            return Answer(status, headers, parsed, len(raw), repeated)
        if not 200 <= status < 300:
            detail = _detail_of(raw, token)
            code = _code_of(raw)
            not_json = detail is None and raw.strip() and not _parsed_error(raw)[0]
            raise DataeraiError(
                f"{self.host} answered {status} to {what}."
                + (f" It said: {detail}" if detail else "")
                + (" Its body was not JSON, so nimbus shows none of it." if not_json else "")
                + (TERMS_ADVICE if status == 403 and code == TERMS_CODE else "")
                + (SCOPE_ADVICE if status == 403 and detail and SCOPE_TEXT in detail.lower()
                   else ""),
                status=status, detail=detail, fields=_fields_of(raw), code=code,
            )
        if not raw and status == 204:
            return Answer(status, headers, None, 0, repeated)
        # Compared lowered and cut at its parameters, and shown as it came:
        # the header is the instance's text, and lowering it before it is
        # searched would hide a token with a capital in it.
        given = headers.get("content-type", "")
        if not _is_json_type(headers):
            kind = shown(given, 80, token=token) if given else "no content type"
            raise DataeraiError(
                f"the answer of {self.host} to {what} is not what the API "
                f"documents: {kind}, not JSON. Is {HOST_ENV_VAR} the Dataerai "
                "instance itself?",
                status=status,
            )
        if _values_in(raw) > MAX_ANSWER_VALUES:
            raise DataeraiError(
                f"the answer of {self.host} to {what} holds more than "
                f"{MAX_ANSWER_VALUES} JSON values, the most nimbus reads in one "
                "answer. It is not what the API documents.",
                status=status,
            )

        def _refuse(constant: str) -> Any:
            raise ValueError(f"{constant} is not JSON")

        failure: DataeraiError | None = None
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_refuse)
        except _NOT_JSON:
            failure = DataeraiError(
                f"the answer of {self.host} to {what} is not what the API "
                f"documents: it is not valid JSON.",
                status=status,
            )
        except MemoryError:
            failure = _out_of_memory(self.host, what)
        if failure is not None:
            raise failure
        return Answer(status, headers, body, len(raw), repeated)

    # --- the wire -----------------------------------------------------------

    def _connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            if self._tls is None:
                self._tls = self._trust()
            return _quiet(http.client.HTTPSConnection(
                self._hostname, self._port, timeout=self._timeout, context=self._tls
            ))
        return _quiet(http.client.HTTPConnection(
            self._hostname, self._port, timeout=self._timeout))

    def _trust(self) -> ssl.SSLContext:
        """The CA bundle when one is named, else the system's store; nothing else."""
        bundle = self._config.ca_bundle
        failure: DataeraiError | None = None
        try:
            if not bundle:
                return system_trust()
            context = _client_context()
            context.load_verify_locations(cafile=bundle)
            return context
        except (OSError, ssl.SSLError, ValueError) as exc:
            failure = DataeraiError(
                f"{CA_BUNDLE_ENV_VAR} could not be read as a CA file: "
                f"{shown(exc, 160)}" if bundle else
                f"the system's trust store could not be read: {shown(exc, 160)}"
            )
        raise failure

    def _exchange(self, method: str, target: str, headers: dict[str, str],
                  payload: bytes | None, deadline: float, token: str | None = None,
                  ) -> tuple[int, dict[str, str], bytes]:
        """One connection, one request, one answer read within its bounds.

        **The connection, its TLS handshake included, is bounded by one
        timeout as a whole**, and **the whole answer, from the request sent
        to its last byte, by ``ANSWER_TIMEOUTS``**; each by less when the
        operation has less left (``deadline``). The socket's timeout bounds
        each wait, and a server that sends a byte just inside it, forever,
        never trips it: a handshake given a byte at a time, a status line,
        headers or chunk sizes without end. A check of the clock between
        reads cannot reach what ``ssl`` and ``getresponse`` read in one call.
        So a watchdog shuts the connection down at the deadline, whatever is
        being read, and the read that was waiting ends at once. A failure
        past the deadline is reported as the slow answer it is, whichever
        exception the cut read raised.

        **The watchdog holds a duplicate of the socket**, made the moment
        the connection is opened. Wrapping the socket in TLS detaches the
        object it was made as, and an answer that closes the connection
        (``Connection: close``, HTTP/1.0) takes the socket from the
        connection; a shutdown reaches the connection through any descriptor
        of it, so the duplicate cuts it at every stage. It is shut down
        below TLS, so that no TLS state is changed by a thread other than
        the one reading.

        **A connection that the watchdog cut before any byte of an answer
        came is retried**, as one that timed out is; an answer that began and
        was cut is not, since the instance may have acted on the request.
        A failure after the connection was made and before any byte of an
        answer is raised as ``_Unanswered``, carrying its cause, so that
        ``request`` can tell a request that may have arrived from one that
        cannot have.

        **A header given twice is kept twice**, joined by ``", "`` as HTTP
        joins a repeated field: kept as the last of the two, ``X-Has-More:
        true`` then ``X-Has-More: false`` would end a listing short. The
        names given more than once are returned too, so that a header that
        must be given once can be held to it.
        """
        left = self._left(deadline)
        if left <= 0:
            raise _OutOfTime()
        connection = self._connection()
        held: list[socket.socket] = []

        def opened(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None,
                   *args: Any, **kwargs: Any) -> socket.socket:
            sock = socket.create_connection(address, timeout, source_address, *args, **kwargs)
            held.append(sock.dup())
            return sock

        connection._create_connection = opened  # type: ignore[attr-defined]
        expired = threading.Event()

        def cut() -> None:
            expired.set()
            for sock in held:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # closed already: nothing is left to wait on

        response: http.client.HTTPResponse | None = None
        try:
            # The connection and its handshake.
            by_operation = left < self._timeout
            watchdog = _armed(min(self._timeout, left), cut)
            refused: BaseException | None = None
            try:
                connection.connect()
            except Exception as exc:
                if not expired.is_set():
                    raise
                refused = exc
            finally:
                watchdog.cancel()
            if refused is not None or expired.is_set():
                if by_operation:
                    raise _OutOfTime()
                raise socket.timeout("the connection was not made in time")

            # The request and its answer.
            left = self._left(deadline)
            if left <= 0:
                raise _OutOfTime()
            by_operation = left < self._answer_deadline_s
            watchdog = _armed(min(self._answer_deadline_s, left), cut)
            slow = False
            began = False
            cut_short: BaseException | None = None
            unanswered: BaseException | None = None
            try:
                connection.request(method, target, body=payload, headers=headers)
                response = connection.getresponse()
                began = True
                answer_headers: dict[str, str] = {}
                repeated: set[str] = set()
                for name, value in response.getheaders():
                    name = name.lower()
                    if name in answer_headers:
                        repeated.add(name)
                        answer_headers[name] = f"{answer_headers[name]}, {value}"
                    else:
                        answer_headers[name] = value
                raw = self._read(response, expired, token)
            except Exception as exc:
                if expired.is_set():
                    slow = True  # raised below, outside this handler: no context
                elif began and isinstance(exc, (OSError, http.client.HTTPException)):
                    cut_short = exc  # raised below, outside this handler
                elif (isinstance(exc, (OSError, http.client.HTTPException))
                        and not isinstance(exc, ssl.SSLError)):
                    unanswered = exc  # raised below, outside this handler
                else:
                    raise
            finally:
                watchdog.cancel()
            if slow or expired.is_set():
                # A cut read may end quietly, as the end of the body would,
                # and what was read before it is not the whole answer.
                if by_operation:
                    raise _OutOfTime()
                raise self._too_slow()
            if cut_short is not None:
                raise _AnswerCut(cut_short)
            if unanswered is not None:
                raise _Unanswered(unanswered)
            if repeated:
                answer_headers[_REPEATED] = ", ".join(sorted(repeated))
            return response.status, answer_headers, raw
        finally:
            # The response owns the socket once the answer closes the
            # connection, and connection.close() alone would leave it open.
            if response is not None:
                response.close()
            connection.close()
            for sock in held:
                sock.close()

    @property
    def _answer_deadline_s(self) -> float:
        """The longest one answer may take, from its request sent to its last byte."""
        return ANSWER_TIMEOUTS * self._timeout

    def _too_slow(self) -> DataeraiError:
        return DataeraiError(
            f"{self.host} took longer than {self._answer_deadline_s:g} s to "
            f"send one answer; nimbus stopped reading."
        )

    def _read(self, response: http.client.HTTPResponse,
              expired: threading.Event | None = None,
              token: str | None = None) -> bytes:
        """The body, refused past ``MAX_ANSWER_BYTES`` or the answer's deadline.

        An announced length must be ASCII digits only, as ``_retry_after``
        reads its header, or the answer is refused unread; and a length longer
        than any limit is refused by its digits before ``int`` is asked, which
        past 4300 digits raises.
        """
        declared = (response.getheader("Content-Length") or "").strip()
        if declared and not re.fullmatch(r"[0-9]+", declared):
            # http.client reads "9_9_9" and " +9" as numbers, and two lengths
            # given twice as one joined by a comma it drops; none is a length
            # HTTP allows, and none is read past.
            raise DataeraiError(
                f"{self.host} announced an answer of {shown(declared, 40, token=token)} "
                f"bytes, which is not a length. It is not what the API documents."
            )
        if declared and (len(declared) > 18 or int(declared) > MAX_ANSWER_BYTES):
            raise DataeraiError(
                f"{self.host} announced an answer of {shown(declared, 40, token=token)} "
                f"bytes, over the {MAX_ANSWER_BYTES} nimbus reads. It is not "
                f"what the API documents."
            )
        deadline = time.monotonic() + self._answer_deadline_s
        body = bytearray()
        while True:
            chunk = response.read1(1024 * 1024)
            if not chunk:
                break
            if len(body) + len(chunk) > MAX_ANSWER_BYTES:
                raise DataeraiError(
                    f"{self.host} sent an answer over {MAX_ANSWER_BYTES} bytes; "
                    f"nimbus stopped reading. It is not what the API documents."
                )
            if time.monotonic() > deadline or (expired is not None and expired.is_set()):
                raise self._too_slow()
            body += chunk
        if not response.chunked and response.length:
            # read1 ends quietly when the connection closes before the length
            # announced, as it does at the body's end. What came is not the
            # answer that was announced, even when it parses: a connection
            # cut, retried and reported as one.
            raise http.client.IncompleteRead(bytes(body), response.length)
        return bytes(body)

    # --- a payload, to the storage ---------------------------------------------

    def storage_address(self, url: object) -> StorageAddress:
        """``storage_address`` of ``url``, searched for this operation's token as well as the environment's.

        Plain ``http`` to this machine is taken only where the instance
        configured is itself on this machine.
        """
        return storage_address(url, token=getattr(self._held, "token", None),
                               instance_is_loopback=_is_loopback(self._hostname))

    def put_payload(self, address: StorageAddress, path: str, size: int,
                    sha256: str) -> None:
        """Send the file at ``path`` to the storage by one ``PUT`` to ``address``, as the module says.

        ``size`` and ``sha256`` are what was declared for the file, from a
        read of it made before; the bytes sent are hashed again as they go,
        and where they are not those (the file was changed meanwhile) the
        body is cut short, so the storage holds no object that is not what
        was declared, and ``PayloadChanged`` is raised.

        **Nothing of nimbus's credentials goes there**: no ``Authorization``,
        no cookie, only what the address itself carries, which is the
        instance's signature for this one object. The answer is read to
        ``MAX_STORAGE_ANSWER_BYTES`` at most, and only its status and the
        code of an error document are kept; nothing of it is shown but those,
        since a storage's error repeats the address, signature and all.

        **Tried as a request to the instance is**: at most ``MAX_ATTEMPTS``
        times, on a connection that failed before an answer began and on
        429, 502, 503 and 504, with the same waits. A ``PUT`` may be sent
        again: until the transfer is completed it only replaces the object.
        Every wait for bytes is given one timeout, and the answer, once the
        body is sent, ``ANSWER_TIMEOUTS``; the body itself is not timed as a
        whole, since its bytes on their way are not the instance's delay.
        A redirect is not followed. Raises ``StorageFailed`` otherwise.

        **A storage that stops reading ends the try**: each piece of
        ``PAYLOAD_CHUNK_BYTES`` is given one timeout to be taken whole, so a
        body that stalls is given up within it, and what the storage then
        says, or its silence for one more timeout, is the try's outcome.

        **A large body is not sent four times over.** A try that failed
        after bytes went out is made again only while the tries that failed
        have sent ``MAX_RESENT_BYTES`` or less between them; past that the
        upload fails, saying how much was sent, rather than pushing a
        gigabyte file at a storage that keeps dropping it.
        """
        where = address.shown
        sent = [0]
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            failure: Exception | None = None
            unanswered: str | None = None
            outcome: tuple[int, dict[str, str], bytes] | None = None
            try:
                outcome = self._put_once(address, path, size, sha256, sent)
            except (PayloadChanged, StorageFailed) as exc:
                failure = exc
            except ssl.SSLCertVerificationError as exc:
                failure = StorageFailed(
                    f"the certificate of the storage at {where} could not be verified "
                    f"({self.shown(exc.verify_message or exc, 120)}). It is trusted as the "
                    f"instance is, by the system's store or {CA_BUNDLE_ENV_VAR}.")
            except ssl.SSLError as exc:
                failure = StorageFailed(
                    f"a TLS connection to the storage at {where} could not be made "
                    f"({self.shown(exc, 120)}).")
            except _AnswerCut as exc:
                failure = StorageFailed(
                    f"the storage at {where} stopped partway through its answer to the "
                    f"upload ({type(exc.cause).__name__}).")
            except _OutOfTime:
                failure = StorageFailed(
                    f"the storage at {where} took longer than "
                    f"{self._answer_deadline_s:g} s to answer the upload; nimbus "
                    "stopped waiting.")
            except (socket.timeout, TimeoutError):
                unanswered = f"it did not answer in time ({self._timeout:g} s per wait)"
            except (OSError, http.client.HTTPException) as exc:
                unanswered = f"{type(exc).__name__}: {self.shown(exc, 120)}"
            if failure is not None:
                raise failure
            if unanswered is not None:
                if last:
                    raise StorageFailed(
                        f"could not upload to the storage at {where} after "
                        f"{MAX_ATTEMPTS} tries: {unanswered}. The storage the "
                        "instance names could not be reached from this PC: an "
                        "administrator of the instance must give its storage an "
                        "endpoint a client can reach (REPO_AGENT_PUBLIC_ENDPOINT).")
                self._refuse_resend(where, sent[0], unanswered)
                self._sleep(self._backoff(attempt))
                continue
            assert outcome is not None
            status, headers, raw = outcome
            if 200 <= status < 300:
                return
            if 300 <= status < 400:
                raise StorageFailed(
                    f"the storage at {where} answered the upload with a redirect "
                    f"({status}). nimbus does not follow one: the address the "
                    "instance gave is the one place the file may go.", status=status)
            code = _storage_code(raw, address)
            if status in RETRY_STATUSES and not last:
                asked = _retry_after(headers.get("retry-after"), self._clock())
                if asked is not None and asked > MAX_RETRY_AFTER_S:
                    raise StorageFailed(
                        f"the storage at {where} answered {status} to the upload and "
                        f"asked to be retried after {asked:.0f} s, longer than nimbus "
                        f"waits ({MAX_RETRY_AFTER_S:.0f} s).", status=status, code=code)
                self._refuse_resend(where, sent[0], f"it answered {status}", status=status,
                                    code=code)
                floor = BACKOFF_S[min(attempt, len(BACKOFF_S)) - 1]
                self._sleep(self._backoff(attempt) if asked is None else max(asked, floor))
                continue
            raise StorageFailed(
                f"the storage at {where} answered {status} to the upload"
                + (f" ({code})" if code else "") + ".",
                status=status, code=code,
                too_large=status == 413 or code == "EntityTooLarge")
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _refuse_resend(where: str, sent: int, why: str, *, status: int | None = None,
                       code: str | None = None) -> None:
        """Raise ``StorageFailed`` where the tries that failed have sent more than ``MAX_RESENT_BYTES``."""
        if sent > MAX_RESENT_BYTES:
            raise StorageFailed(
                f"could not upload to the storage at {where}: {why}, after {sent} bytes "
                f"of the file had been sent in tries that failed. nimbus sends a file "
                f"again only while those tries have sent {MAX_RESENT_BYTES} bytes or "
                "less, and stopped. Attach it again once the storage takes uploads.",
                status=status, code=code)

    @staticmethod
    def _send_piece(connection: http.client.HTTPConnection, piece: bytes) -> bool:
        """Send one piece of a body; ``False`` where the connection was closed under it.

        The storage may answer and close before it has read the whole body,
        as one refusing it does: what it said is read after, and where it
        said nothing, the attempt is one that got no answer.
        """
        try:
            connection.send(piece)
        except OSError:
            return False
        return True

    def _storage_connection(self, address: StorageAddress) -> http.client.HTTPConnection:
        if address.scheme == "https":
            if self._tls is None:
                self._tls = self._trust()
            return _quiet(http.client.HTTPSConnection(
                address.hostname, address.port, timeout=self._timeout, context=self._tls))
        return _quiet(http.client.HTTPConnection(
            address.hostname, address.port, timeout=self._timeout))

    def _put_once(self, address: StorageAddress, path: str, size: int,
                  sha256: str, sent: list[int] | None = None,
                  ) -> tuple[int, dict[str, str], bytes]:
        """One connection, one ``PUT`` of the file's bytes, one answer read within its bounds.

        The connection is bounded as ``_exchange`` bounds one, by a watchdog
        that shuts it down, and so is the answer once the body is sent. A
        storage that answers before it has read the whole body (as one
        refusing it may) and closes the connection is read for that answer.
        ``sent[0]`` is added to by each piece handed to the connection, so
        ``put_payload`` knows how much the tries that failed have cost.
        """
        if sent is None:
            sent = [0]
        connection = self._storage_connection(address)
        held: list[socket.socket] = []

        def opened(addr, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None,
                   *args: Any, **kwargs: Any) -> socket.socket:
            sock = socket.create_connection(addr, timeout, source_address, *args, **kwargs)
            held.append(sock.dup())
            return sock

        connection._create_connection = opened  # type: ignore[attr-defined]
        expired = threading.Event()

        def cut() -> None:
            expired.set()
            for sock in held:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # closed already: nothing is left to wait on

        response: http.client.HTTPResponse | None = None
        stream = None
        try:
            watchdog = _armed(self._timeout, cut)
            refused: BaseException | None = None
            try:
                connection.connect()
            except Exception as exc:
                if not expired.is_set():
                    raise
                refused = exc
            finally:
                watchdog.cancel()
            if refused is not None or expired.is_set():
                raise socket.timeout("the connection was not made in time")

            stream = _open_payload(path)
            connection.putrequest("PUT", address.target, skip_accept_encoding=True)
            connection.putheader("Content-Length", str(size))
            connection.putheader("Content-Type", "application/octet-stream")
            connection.putheader("User-Agent", USER_AGENT)
            connection.endheaders()
            # Each piece is sent once the next is read, and the last only
            # once the whole is known to be the bytes declared: a file
            # changed since it was hashed leaves the body short of its
            # length, which the storage does not keep as an object.
            digest = hashlib.sha256()
            read = 0
            held_back = b""
            stopped = False
            while True:
                piece = _read_payload(stream, path)
                if not piece:
                    break
                read += len(piece)
                if read > size:
                    break
                digest.update(piece)
                if held_back:
                    sent[0] += len(held_back)
                    if not self._send_piece(connection, held_back):
                        stopped = True
                        break
                held_back = piece
            whole = read == size and digest.hexdigest() == sha256
            if not stopped and whole and held_back:
                sent[0] += len(held_back)
                stopped = not self._send_piece(connection, held_back)
            if not stopped and not whole:
                raise PayloadChanged(shown(
                    f"the file {path!r} changed while it was uploaded: {read} bytes "
                    f"were read of the {size} declared, or they were not the bytes "
                    "hashed. The upload was cut short; attach it again once the file "
                    "is still.", 2000))

            watchdog = _armed(self._answer_deadline_s, cut)
            began = False
            slow = False
            cut_short: BaseException | None = None
            try:
                response = connection.getresponse()
                began = True
                answer_headers = {name.lower(): value for name, value in response.getheaders()}
                raw = _read_capped(response, MAX_STORAGE_ANSWER_BYTES)
            except Exception as exc:
                if expired.is_set():
                    slow = True
                elif began and isinstance(exc, (OSError, http.client.HTTPException)):
                    cut_short = exc
                else:
                    raise
            finally:
                watchdog.cancel()
            if slow or expired.is_set():
                raise _OutOfTime()
            if cut_short is not None:
                raise _AnswerCut(cut_short)
            return response.status, answer_headers, raw
        finally:
            if stream is not None:
                stream.close()
            if response is not None:
                response.close()
            connection.close()
            for sock in held:
                sock.close()


def _quiet(connection: http.client.HTTPConnection) -> http.client.HTTPConnection:
    """``connection`` with ``http.client``'s debug output off, whatever the process set.

    At a debug level above 0 ``http.client`` prints every request it sends,
    headers and all, to standard output: ``Authorization: Bearer`` with the
    token, and a storage address with its signature. The level is a class
    attribute that a line of someone's debugging (``HTTPConnection.debuglevel
    = 1``) sets for every connection of the process, nimbus's included. It
    is set to 0 on each connection nimbus makes; the answer's reader takes
    its level from the connection.
    """
    connection.set_debuglevel(0)
    return connection


#: The key under which ``_exchange`` lists the names of headers given more
#: than once. Not a header name: HTTP names hold no space.
_REPEATED = " repeated"


def _armed(seconds: float, cut: Callable[[], None]) -> threading.Timer:
    """A watchdog that calls ``cut`` after ``seconds``, started."""
    timer = threading.Timer(max(0.0, seconds), cut)
    timer.daemon = True
    timer.start()
    return timer


class _OutOfTime(Exception):
    """The operation's time ran out during one exchange; reported by ``request``."""


class _Unanswered(Exception):
    """The request went out on a connection that was made, and no byte of an answer came.

    Carries the failure rather than being raised from it, as ``_AnswerCut``
    does. Whether the request is sent again is ``request``'s to decide.
    """

    def __init__(self, cause: BaseException):
        super().__init__(type(cause).__name__)
        self.cause = cause


class _AnswerCut(Exception):
    """An answer whose status line came and whose rest did not: received, so not retried.

    Carries the failure that cut it rather than being raised from it, so the
    ``DataeraiError`` made of it keeps no context that quotes the instance.
    """

    def __init__(self, cause: BaseException):
        super().__init__(type(cause).__name__)
        self.cause = cause


#: The longest storage address taken. A presigned address is some hundreds of
#: characters (measured: its query holds the credential, the session token and
#: the signature); one far longer is not an address the instance means.
MAX_STORAGE_ADDRESS_CHARS = 8192

#: What of the storage's answer to a ``PUT`` is read: an object store answers
#: one with an empty body, or an error document of a few hundred bytes. The
#: rest of a longer one is left unread, never held.
MAX_STORAGE_ANSWER_BYTES = 65536

#: The piece of a payload read, hashed and sent at a time. A file is never
#: held whole: an archive may be gigabytes.
PAYLOAD_CHUNK_BYTES = 1024 * 1024

#: The most bytes of one file that tries of its ``PUT`` that failed may have
#: sent between them, for one more try to be made: 1 GiB. So a file is tried
#: ``MAX_ATTEMPTS`` times, as any request is, only where the tries before the
#: last sent this much or less between them: always for a file of a third of
#: it (some 341 MiB) or less; a file of 600 MiB that fails whole each time is
#: tried twice, and one over 1 GiB that fails whole, once. A larger file is
#: sent again only while what failed was the front of it. The most bytes an
#: upload sends in all is this and the file once more.
MAX_RESENT_BYTES = 1024 * 1024 * 1024


@dataclass(frozen=True)
class StorageAddress:
    """Where one file's bytes go: a storage address the instance gave, held to the rules it must meet.

    ``target`` is the path and query exactly as given, since the query is
    the signature over them and a byte changed would void it. ``shown`` is
    the scheme, server and port only, for a message: the path names the
    object and the query is the signature, and neither is shown.
    """

    scheme: str
    hostname: str
    port: int
    target: str

    @property
    def shown(self) -> str:
        name = f"[{self.hostname}]" if ":" in self.hostname else self.hostname
        return shown(f"{self.scheme}://{name}:{self.port}", 200)


class StorageAddressRefused(ValueError):
    """The address a transfer gave for a file is not one nimbus sends a file to; it says why, never what."""


class StorageFailed(DataeraiError):
    """The storage did not take a file's bytes. ``too_large`` where it said the file is too large for it.

    A ``DataeraiError``, so a caller handles it as any other refusal; its
    ``code`` is the error document's ``<Code>``, where it gave one as a
    word, and is all of the document that is ever shown.
    """

    def __init__(self, message: str, *, status: int | None = None,
                 code: str | None = None, too_large: bool = False):
        super().__init__(message, status=status, code=code)
        self.too_large = too_large


class PayloadChanged(ValueError):
    """The file is not what was declared for it any more: changed, gone, or unreadable, while it was sent."""


def storage_address(url: object, *, token: str | None = None,
                    instance_is_loopback: bool = False) -> StorageAddress:
    """The address a transfer gave for a file's ``PUT``, **held to the rules the instance's host is**.

    The instance names the storage, and what it names is untrusted as
    anything it answers is: a file's bytes are sent there, so an address
    that would send them in clear to another machine, to a server named
    otherwise than a resolver takes it, or through a user and password, is
    refused before a connection is tried (REQ-0001, "Trust" and "Shape").
    ``https`` is verified as the instance is; plain ``http`` is taken only
    to this machine, **and only where the instance itself is on this
    machine** (``instance_is_loopback``, false unless the caller says so).
    A Dataerai that runs on the control PC stores there too, as a developer's
    does. An instance elsewhere that names ``http://127.0.0.1:<port>`` is
    not naming its storage: it is choosing a port of this PC for nimbus to
    send a run's file to, unauthenticated and in clear, and whatever listens
    there is not a storage anyone configured. An address that holds the
    token is refused too: the token is never sent to the storage, in any
    form.

    Raises ``StorageAddressRefused`` saying what is wrong, never quoting the
    address, whose query is a live signature.
    """
    if not isinstance(url, str) or not url:
        raise StorageAddressRefused("it is not text")
    if len(url) > MAX_STORAGE_ADDRESS_CHARS:
        raise StorageAddressRefused(f"it is longer than {MAX_STORAGE_ADDRESS_CHARS} characters")
    if not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        raise StorageAddressRefused(
            "it holds a space, a backslash, or a character that is not printable ASCII")
    if _holds_token(url, token):
        raise StorageAddressRefused("it holds the token, which never goes to the storage")
    parts = None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        parts = None
    if parts is None:
        raise StorageAddressRefused("it is not a URL: its server or its port cannot be read")
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise StorageAddressRefused("it is not an http or https URL with a server")
    if "@" in parts.netloc:
        raise StorageAddressRefused("it holds a user or password")
    if parts.fragment or "#" in url:
        raise StorageAddressRefused("it holds a fragment")
    if port == 0:
        raise StorageAddressRefused("its port is 0")
    if "[" in parts.netloc or "]" in parts.netloc or "%" in parts.hostname:
        if not _is_ipv6_literal(parts.netloc, parts.hostname):
            raise StorageAddressRefused("its server is not a name or an address as written")
    elif not _is_server_name(parts.hostname):
        raise StorageAddressRefused("its server is not a name or an address as written")
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise StorageAddressRefused(
            "it is plain http to another machine, which would send the file in clear; "
            "only https is taken there")
    if parts.scheme == "http" and not instance_is_loopback:
        raise StorageAddressRefused(
            "it is plain http to this PC, where the instance itself is on another "
            "machine: a storage on this PC is taken only for an instance on this PC")
    if not parts.path.startswith("/") or any(
            part in (".", "..") for part in unquote_plus(parts.path).split("/")):
        raise StorageAddressRefused("its path is not absolute, or holds a . or .. part")
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    return StorageAddress(
        scheme=parts.scheme, hostname=parts.hostname,
        port=port if port is not None else (443 if parts.scheme == "https" else 80),
        target=target)


def _holds_token(url: str, token: str | None) -> bool:
    """Whether a storage address holds the token whole, as written or percent-decoded, in any case.

    **The token whole, and not every run of ``config.SECRET_RUN_CHARS`` of
    it** as an address to the instance is searched (``request``). That
    address is nimbus's own path with the instance's IDs in it, where no run
    of the token belongs. A storage address is the instance's text whole:
    a bucket, an allocation, an object's name and a signature, any of which
    may share twelve characters with a token by chance (a bucket named
    for the site, a token that begins with it), and refusing it would refuse
    every upload of that site. The token whole is what the instance could
    only have put there on purpose or by fault. Every token a request of
    this process was given is looked for (``config.remember_secret``), a
    stored sign-in's among them. What is **shown** of an address is another
    matter: ``StorageAddress.shown`` goes through ``config.shown``, which
    hides every run of a token, so a server's name made of a part of one is
    never printed.
    """
    secrets = _secrets(token)
    texts = (url.lower(), unquote_plus(url).lower())
    return any(secret.lower() in text for secret in secrets for text in texts)


def _storage_code(raw: bytes, address: StorageAddress) -> str | None:
    """The ``<Code>`` of an object store's error document, where it is one word that the address does not hold.

    An S3 error is ``<Error><Code>AccessDenied</Code>...``, and the rest of
    it may repeat the address, signature and all (measured of AWS, and
    stood for by AC-0001-66). Only the code is kept; a code that is part of
    the address is not.
    """
    found = re.search(rb"<Code>([A-Za-z]{1,64})</Code>", raw[:MAX_STORAGE_ANSWER_BYTES])
    if found is None:
        return None
    code = found.group(1).decode("ascii")
    return None if code.lower() in address.target.lower() else code


def _open_payload(path: str) -> Any:
    failure: str | None = None
    try:
        return open(path, "rb")
    except OSError as exc:
        failure = exc.strerror or type(exc).__name__
    raise PayloadChanged(shown(
        f"the file {path!r} could not be opened to upload it ({failure}); it was "
        "read a moment before. Nothing of it was sent.", 2000))


def _read_payload(stream: Any, path: str) -> bytes:
    failure: str | None = None
    try:
        return stream.read(PAYLOAD_CHUNK_BYTES)
    except OSError as exc:
        failure = exc.strerror or type(exc).__name__
    raise PayloadChanged(shown(
        f"the file {path!r} could not be read while it was uploaded ({failure}). "
        "The upload was cut short.", 2000))


def _read_capped(response: http.client.HTTPResponse, limit: int) -> bytes:
    """At most ``limit`` bytes of an answer's body; the rest is left unread."""
    body = bytearray()
    while len(body) < limit:
        chunk = response.read1(min(PAYLOAD_CHUNK_BYTES, limit - len(body)))
        if not chunk:
            break
        body += chunk
    return bytes(body)


def _out_of_memory(host: str, what: str) -> DataeraiError:
    """This PC could not hold an answer within nimbus's bounds: a refusal, not a ``MemoryError``."""
    return DataeraiError(
        f"this PC ran out of memory reading the answer of {host} to {what}, "
        f"though it was within the {MAX_ANSWER_BYTES} bytes and "
        f"{MAX_ANSWER_VALUES} values nimbus reads. Nothing was believed."
    )
