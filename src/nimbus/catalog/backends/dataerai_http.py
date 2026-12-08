"""HTTP to a Dataerai instance, with Python's standard library and nothing else.

Dataerai is reached through its documented REST API and nothing else of
Dataerai's: no SDK, no command-line tool, no daemon. nimbus is GPL-3.0-only and
Dataerai's software is proprietary, and a control PC should not need a client
library to deposit a run. So the HTTP is ``http.client``, and everything a
library would do by default is decided here instead, on purpose:

* **The token goes in ``Authorization: Bearer`` to the configured host, and
  nowhere else.** It is read from the environment for each request, never
  kept on an object, and never put in a URL, a body, a log line or an error;
  a request whose URL would hold it, because the instance handed it back as
  a cursor or an ID, is not sent. Anything the instance says is scrubbed of
  it before it is shown, an error's detail and a name in a 2xx answer alike
  (``shown``).
* **The host is held to its rules here, not only in ``from_env``.**
  ``config.dataerai_server`` is asked again when a ``DataeraiHttp`` is made,
  so a configuration built by hand cannot send the token in clear or to a
  server other than the one written, and the port is always passed to
  ``http.client``, which would otherwise read the last group of an IPv6
  address as one.
* **TLS is verified.** ``NIMBUS_CATALOG_CA_BUNDLE`` replaces the system trust
  store with one named file; nothing switches verification off, and a
  configuration that asks for it is refused. Plain HTTP is allowed only to
  this machine.
* **A redirect is never followed.** A ``Location`` the instance names is a host
  nobody configured, and following it would hand that host the token.
  ``http.client`` follows nothing, which is one reason it is used rather than
  ``urllib.request``; the other is that ``urllib`` reads proxy settings from
  the environment and would route the token through them.
* **No proxy, no cookie, no connection reuse.** Each attempt is one fresh
  connection, so a half-read answer cannot poison the next request.
* **Every wait is bounded** by ``NIMBUS_CATALOG_DATAERAI_TIMEOUT_S``, and the
  whole of one answer, from its status line to its last byte, by four times
  that, however slowly it trickles in.
* **Retries are few and polite.** At most ``MAX_ATTEMPTS`` tries, on a
  connection that failed or timed out and on 429, 502, 503 and 504. A
  ``Retry-After`` of up to ``MAX_RETRY_AFTER_S`` is honoured; a longer one
  fails at once rather than holding a run's teardown for an hour. With no
  ``Retry-After`` the waits are at least 0.5 s, 1 s and 2 s.
* **An answer is untrusted.** It must be JSON, at most ``MAX_ANSWER_BYTES``,
  strict (no ``NaN``), and the caller then checks its shape. Only a 404 means
  absent; any other status is a failure that says which.
"""

from __future__ import annotations

import email.utils
import http.client
import json
import random
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote, unquote_plus, urlencode

from ... import __version__
from ..config import (
    CA_BUNDLE_ENV_VAR,
    HOST_ENV_VAR,
    INSECURE_ENV_VAR,
    PAT_ENV_VAR,
    CatalogConfig,
    CatalogConfigError,
    dataerai_server,
    printable,
)

#: Tries of one request, the first included.
MAX_ATTEMPTS = 4

#: Statuses worth another try: the instance said it is busy or a gateway
#: between failed. Anything else is an answer, and repeating it changes nothing.
RETRY_STATUSES = frozenset({429, 502, 503, 504})

#: The longest ``Retry-After`` honoured. Longer means the instance is down for
#: maintenance, and waiting it out inside a run's teardown would hold the
#: microscope's next acquisition hostage to the catalogue.
MAX_RETRY_AFTER_S = 60.0

#: Waits before the second, third and fourth try when no ``Retry-After`` came.
BACKOFF_S = (0.5, 1.0, 2.0)

#: The largest answer read. Nothing nimbus asks Dataerai for is near this; an
#: answer that is larger is broken or hostile, and reading it whole would let
#: the instance choose how much memory the control PC spends.
MAX_ANSWER_BYTES = 32 * 1024 * 1024

#: How much of what an instance says is shown in an error.
MAX_SHOWN_CHARS = 300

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
    """

    def __init__(self, message: str, *, status: int | None = None,
                 detail: str | None = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class Answer:
    """What the instance answered: status, headers, and the parsed JSON body."""

    status: int
    headers: dict[str, str]
    body: Any

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def shown(text: object, token: str | None, limit: int = MAX_SHOWN_CHARS) -> str:
    """Text from the instance as it is safe to show: no token, no control, cut short.

    Everything the instance says is shown through this, an error's ``detail``
    and a 2xx answer's names alike: the instance holds the token and may
    repeat it anywhere, and what is shown reaches a terminal, a log of it and
    a report it is pasted into. Made printable first and scrubbed second, so
    a token split by an escape sequence or an invisible character is whole
    again when it is looked for; cut last, so no part of it survives a cut.
    """
    text = printable(text, 100_000)
    if token:
        text = text.replace(token, "<the token>")
    return printable(text, limit)


def _scrub(text: str, token: str | None) -> str:
    """``text`` without the token, then made printable and cut short."""
    return shown(text, token)


#: What parsing an untrusted body may raise, besides a ``ValueError`` for text
#: that is not JSON: ``RecursionError`` for arrays nested past what the parser
#: takes, which 200,000 ``[`` are.
_NOT_JSON = (UnicodeDecodeError, ValueError, RecursionError)


def _detail_of(raw: bytes, token: str | None) -> str | None:
    """The ``detail`` (or ``message``) of an error answer, made safe to show."""
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except _NOT_JSON:
        return None
    if isinstance(parsed, dict):
        for key in ("detail", "message", "error"):
            if isinstance(parsed.get(key), str):
                return _scrub(parsed[key], token)
    return None


def _retry_after(value: str | None, now: float) -> float | None:
    """Seconds a ``Retry-After`` asks for, or ``None`` if absent or unreadable.

    Both of its documented forms: a number of seconds, and an HTTP date.
    Seconds are ASCII digits only: ``str.isdigit`` is true for ``²`` and
    other digits ``float`` refuses, and a header is the instance's to write.
    Anything else that cannot be read is ``None``, never an exception.
    """
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        return float(value)  # far past any limit is inf, which fails at once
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
    not wait in real time.
    """

    def __init__(self, config: CatalogConfig, *,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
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
        self._config = config
        self._scheme = server.scheme
        self._hostname = server.hostname
        self._port = server.port
        self._timeout = float(config.timeout_s)
        self._sleep = sleep
        self._clock = clock
        self._tls: ssl.SSLContext | None = None

    @property
    def host(self) -> str:
        """The instance, as the person configured it."""
        return self._config.host

    # --- one request --------------------------------------------------------

    def get(self, path: str, query: dict[str, str] | None = None) -> Answer:
        """``GET`` a path under ``/api/``; see ``request``."""
        return self.request("GET", path, query=query)

    def request(self, method: str, path: str, *,
                query: dict[str, str] | None = None,
                body: Any = None) -> Answer:
        """Send one request, with retries, and return the instance's answer.

        Returns any 2xx and the 404 a caller may read as absent. Raises
        ``DataeraiError`` for every other status, for a redirect, for an answer
        that is not strict JSON within ``MAX_ANSWER_BYTES``, and for a
        connection that could not be made or verified. Raises the config's
        ``RuntimeError`` naming ``NIMBUS_CATALOG_PAT`` before anything is sent
        when the token is unset.
        """
        if not path.startswith("/api/") or "?" in path or "#" in path:
            raise ValueError(f"not an API path: {path!r}")
        token = self._config.token  # first: no token, no connection
        if not _HEADER_SAFE.fullmatch(token):
            # Checked here because http.client's own refusal quotes the
            # header's value, which would put the token in an error.
            raise DataeraiError(
                f"{PAT_ENV_VAR} holds a space, a line break or another "
                "character a token cannot have. Copy the token again."
            )
        target = quote(path, safe="/-_.~")
        if query:
            target += "?" + urlencode(query)
        if token in target or token in unquote_plus(target):
            # Only the instance could have put it there, as a cursor or an ID
            # it handed back; a URL is written to its access log and to any
            # proxy's, which record URLs and not headers.
            raise DataeraiError(
                f"{self.host} handed back the token as part of the next "
                f"address to ask ({method} {path}); nimbus does not put the "
                "token in a URL, and sent nothing. It is not what the API "
                "documents."
            )
        payload = None
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if body is not None:
            payload = json.dumps(body, allow_nan=False, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        what = f"{method} {path}"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                status, answer_headers, raw = self._exchange(method, target, headers, payload)
            except ssl.SSLCertVerificationError as exc:
                raise DataeraiError(
                    f"the certificate of {self.host} could not be verified "
                    f"({_scrub(str(exc.verify_message or exc), token)}). If the "
                    f"instance's certificate is signed by your institute's CA, "
                    f"give that CA's file in {CA_BUNDLE_ENV_VAR}."
                ) from None
            except ssl.SSLError as exc:
                raise DataeraiError(
                    f"a TLS connection to {self.host} could not be made "
                    f"({_scrub(str(exc), token)}). Check {HOST_ENV_VAR} and "
                    f"{CA_BUNDLE_ENV_VAR}."
                ) from None
            except UnicodeError:
                # The IDNA codec refusing the server's name. config.from_env
                # refuses such a name first; this keeps one that reaches here
                # a failure that says so rather than a traceback.
                raise DataeraiError(
                    f"the server's name in {HOST_ENV_VAR} cannot be looked up "
                    f"as written. Give https://<server> with a name of letters, "
                    f"digits, hyphens and dots."
                ) from None
            except (socket.timeout, TimeoutError):
                if last:
                    raise DataeraiError(
                        f"{self.host} did not answer in time ({self._timeout:g} s "
                        f"per wait, {MAX_ATTEMPTS} tries) for {what}."
                    ) from None
                self._sleep(self._backoff(attempt))
                continue
            except (OSError, http.client.HTTPException) as exc:
                if last:
                    raise DataeraiError(
                        f"could not reach {self.host} for {what} after "
                        f"{MAX_ATTEMPTS} tries: {type(exc).__name__}: "
                        f"{_scrub(str(exc), token)}"
                    ) from None
                self._sleep(self._backoff(attempt))
                continue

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
                self._sleep(asked if asked is not None else self._backoff(attempt))
                continue

            return self._believe(status, answer_headers, raw, what, token)
        raise AssertionError("unreachable")  # pragma: no cover

    def _backoff(self, attempt: int) -> float:
        """The wait after try ``attempt``: its floor, plus up to a quarter more.

        The spread keeps many clients that failed together from returning
        together.
        """
        base = BACKOFF_S[min(attempt, len(BACKOFF_S)) - 1]
        return base * (1.0 + 0.25 * random.random())

    def _believe(self, status: int, headers: dict[str, str], raw: bytes,
                 what: str, token: str) -> Answer:
        """Turn one answer into an ``Answer``, or a failure that says why."""
        if 300 <= status < 400:
            raise DataeraiError(
                f"{self.host} answered {what} with a redirect ({status}). nimbus "
                f"does not follow redirects, so the token never reaches a host "
                f"nobody configured. Set {HOST_ENV_VAR} to the address the "
                f"instance is really served from.",
                status=status,
            )
        if status == 404:
            return Answer(status, headers, None)
        if not 200 <= status < 300:
            detail = _detail_of(raw, token)
            raise DataeraiError(
                f"{self.host} answered {status} to {what}."
                + (f" It said: {detail}" if detail else ""),
                status=status, detail=detail,
            )
        if not raw and status == 204:
            return Answer(status, headers, None)
        content_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise DataeraiError(
                f"the answer of {self.host} to {what} is not what the API "
                f"documents: {shown(content_type or 'no content type', token, 80)}, "
                f"not JSON. Is {HOST_ENV_VAR} the Dataerai instance itself?",
                status=status,
            )

        def _refuse(constant: str) -> Any:
            raise ValueError(f"{constant} is not JSON")

        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_refuse)
        except _NOT_JSON:
            raise DataeraiError(
                f"the answer of {self.host} to {what} is not what the API "
                f"documents: it is not valid JSON.",
                status=status,
            ) from None
        return Answer(status, headers, body)

    # --- the wire -----------------------------------------------------------

    def _connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            if self._tls is None:
                try:
                    self._tls = ssl.create_default_context(
                        cafile=self._config.ca_bundle or None
                    )
                except (OSError, ssl.SSLError) as exc:
                    raise DataeraiError(
                        f"{CA_BUNDLE_ENV_VAR} could not be read as a CA file: "
                        f"{printable(exc, 120)}"
                    ) from None
                self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
            return http.client.HTTPSConnection(
                self._hostname, self._port, timeout=self._timeout, context=self._tls
            )
        return http.client.HTTPConnection(self._hostname, self._port, timeout=self._timeout)

    def _exchange(self, method: str, target: str, headers: dict[str, str],
                  payload: bytes | None) -> tuple[int, dict[str, str], bytes]:
        """One connection, one request, one answer read within its bounds.

        **The whole answer, its status line and headers included, is bounded
        by four timeouts.** The socket's timeout bounds each wait, and a
        server that sends a byte just inside it, forever, never trips it; a
        check of the clock between reads of the body cannot reach the status
        line and headers, which ``getresponse`` reads in one call. So a
        watchdog shuts the socket down at the deadline, whatever is being
        read, and the read that was waiting ends at once. It shuts the socket
        itself down, below TLS, so that no TLS state is changed by a thread
        other than the one reading. A failure past the deadline is reported
        as the slow answer it is, whichever exception the cut read raised.

        **The watchdog holds the socket itself**, taken once the request is
        sent, and not ``connection.sock``: for an answer that closes the
        connection (``Connection: close``, or HTTP/1.0) ``getresponse`` hands
        the socket to the response and sets ``connection.sock`` to ``None``,
        and a watchdog that looked there at the deadline would find nothing
        to cut while a chunk's size, or trailer lines without end, held the
        read. What comes before the answer is bounded by the socket's own
        timeout: the connection per address tried, the TLS handshake and the
        sending of the request each as a whole.
        """
        connection = self._connection()
        response: http.client.HTTPResponse | None = None
        try:
            connection.request(method, target, body=payload, headers=headers)
            sock = connection.sock
            expired = threading.Event()

            def cut() -> None:
                expired.set()
                if sock is not None:
                    try:
                        socket.socket.shutdown(sock, socket.SHUT_RDWR)
                    except OSError:
                        pass  # closed already: nothing is left to wait on

            watchdog = threading.Timer(self._answer_deadline_s, cut)
            watchdog.daemon = True
            watchdog.start()
            try:
                response = connection.getresponse()
                answer_headers = {k.lower(): v for k, v in response.getheaders()}
                raw = self._read(response, expired)
            except Exception:
                if expired.is_set():
                    raise self._too_slow() from None
                raise
            finally:
                watchdog.cancel()
            if expired.is_set():
                # A cut read may end quietly, as the end of the body would,
                # and what was read before it is not the whole answer.
                raise self._too_slow()
            return response.status, answer_headers, raw
        finally:
            # The response owns the socket once the answer closes the
            # connection, and connection.close() alone would leave it open.
            if response is not None:
                response.close()
            connection.close()

    @property
    def _answer_deadline_s(self) -> float:
        """The longest one answer may take, from its request sent to its last byte."""
        return 4 * self._timeout

    def _too_slow(self) -> DataeraiError:
        return DataeraiError(
            f"{self.host} took longer than {self._answer_deadline_s:g} s to "
            f"send one answer; nimbus stopped reading."
        )

    def _read(self, response: http.client.HTTPResponse,
              expired: threading.Event | None = None) -> bytes:
        """The body, refused past ``MAX_ANSWER_BYTES`` or the answer's deadline.

        An announced length is read as ASCII digits only, as ``_retry_after``
        reads its header, and a length longer than any limit is refused by its
        digits before ``int`` is asked, which past 4300 digits raises.
        """
        declared = (response.getheader("Content-Length") or "").strip()
        if re.fullmatch(r"[0-9]+", declared) and (
                len(declared) > 18 or int(declared) > MAX_ANSWER_BYTES):
            raise DataeraiError(
                f"{self.host} announced an answer of {printable(declared, 40)} "
                f"bytes, over the {MAX_ANSWER_BYTES} nimbus reads. It is not "
                f"what the API documents."
            )
        deadline = time.monotonic() + self._answer_deadline_s
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = response.read1(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_ANSWER_BYTES:
                raise DataeraiError(
                    f"{self.host} sent an answer over {MAX_ANSWER_BYTES} bytes; "
                    f"nimbus stopped reading. It is not what the API documents."
                )
            if time.monotonic() > deadline or (expired is not None and expired.is_set()):
                raise self._too_slow()
            chunks.append(chunk)
        if not response.chunked and response.length:
            # read1 ends quietly when the connection closes before the length
            # announced, as it does at the body's end. What came is not the
            # answer that was announced, even when it parses: a connection
            # cut, retried and reported as one.
            raise http.client.IncompleteRead(b"".join(chunks), response.length)
        return b"".join(chunks)
