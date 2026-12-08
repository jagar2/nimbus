"""Catalog configuration: which catalogue, host, credentials, size policy.

**The token is read from the environment and never written down here.** Not a
default, not a placeholder, not an example that someone edits and commits. A
personal access token in a repository is a credential leak whether or not the
repository is private today.

**Two backends, chosen by name.** ``NIMBUS_CATALOG_BACKEND`` is ``kadi`` or
``dataerai``, and unset means ``kadi``, so a Kadi deployment that sets nothing
new reads exactly what it read before. Any other value is refused rather than
guessed at: ``Dataerai`` or ``datarai`` is a typo, and routing a deposit to
the other catalogue because of one would put a run where nobody looks for it.

**A Dataerai configuration is checked whole before anything is sent.** Kadi's
variables are taken as given, as they always were. Dataerai's are new, so
they are validated here: the host's shape, plain HTTP only to this machine,
the project and the collection as UUIDs, the size threshold and the timeout as
numbers in range, and ``NIMBUS_CATALOG_INSECURE`` refused outright. A fault is
a ``CatalogConfigError`` naming the variable, raised before any connection is
opened, so a person sees which line of their environment to fix rather than a
network error several layers later.
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

#: Environment variable holding the personal access token.
PAT_ENV_VAR = "NIMBUS_CATALOG_PAT"

#: Environment variable naming the catalog instance.
#:
#: **Its absence is what turns deposition off**, rather than a flag. A lab
#: without a catalog should be able to run acquisitions and get archives
#: without configuring something it does not have, and every existing test
#: runs in exactly that state.
HOST_ENV_VAR = "NIMBUS_CATALOG_HOST"

#: Environment variable for the base URI of externally held payloads.
EXTERNAL_BASE_URI_ENV_VAR = "NIMBUS_CATALOG_EXTERNAL_BASE_URI"

#: Path to a CA bundle that signs the catalog's certificate.
#:
#: **This is the supported way to reach an instance behind an institute CA or
#: a self-signed certificate.** Trust is widened to one named file rather than
#: switched off, so the connection is still authenticated and a reader of the
#: configuration can see exactly what is trusted.
CA_BUNDLE_ENV_VAR = "NIMBUS_CATALOG_CA_BUNDLE"

#: Set to ``1`` to disable TLS verification entirely. **Demonstration only.**
#:
#: A self-signed certificate issued for an IP address cannot be trusted through
#: ``ca_bundle`` when the host is reached by name, because the name is not in
#: the certificate — which is the situation this exists for. It is deliberately
#: an environment variable rather than a config field with a default, it warns
#: on every use, and it must never be set on an instance whose records are
#: cited: an unauthenticated connection cannot establish that the deposit
#: reached the catalog it names.
INSECURE_ENV_VAR = "NIMBUS_CATALOG_INSECURE"

#: Payloads at or above this size are left outside the catalog and referenced.
#: **Unset until MinIO exists** — Phase 0 item 4 left it open, and guessing a
#: threshold would mean either uploading something that should be external or
#: externalising something that could simply have been uploaded.
DEFAULT_UPLOAD_MAX_BYTES: int | None = None

#: Which catalogue receives deposits: one of ``BACKEND_NAMES``.
#:
#: **Unset or empty means ``kadi``**, so every deployment that predates the
#: second backend keeps doing what it did. Matched exactly, case included.
BACKEND_ENV_VAR = "NIMBUS_CATALOG_BACKEND"

#: The backends ``BACKEND_ENV_VAR`` may name, the default first.
BACKEND_NAMES = ("kadi", "dataerai")

#: Payloads at or above this many bytes are referenced, not uploaded.
#:
#: Read for every backend when set. Unset, Kadi keeps ``DEFAULT_UPLOAD_MAX_BYTES``
#: (no threshold) and Dataerai takes ``DATAERAI_DEFAULT_UPLOAD_MAX_BYTES``.
UPLOAD_MAX_BYTES_ENV_VAR = "NIMBUS_CATALOG_UPLOAD_MAX_BYTES"

#: UUID of the Dataerai project that owns every asset nimbus writes.
#:
#: **A UUID and not a name**, because a UUID survives a rename and needs no
#: guess between two projects of one name. ``nimbus check-catalog --places``
#: lists the projects a token can see, so nobody has to dig one out by hand.
DATAERAI_PROJECT_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_PROJECT"

#: UUID of the Dataerai collection every asset nimbus writes is put in.
DATAERAI_COLLECTION_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_COLLECTION"

#: Longest single wait, in seconds, for the Dataerai instance or its storage.
DATAERAI_TIMEOUT_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_TIMEOUT_S"

#: Dataerai's threshold when ``UPLOAD_MAX_BYTES_ENV_VAR`` is unset: 4 GiB.
#:
#: One presigned upload is the only protocol nimbus speaks to Dataerai's
#: storage, and its ceiling is understood to be about 5 GiB (inferred from
#: Dataerai's code by the survey, not measured). An archive under 4 GiB stays
#: clear of it; one above is referenced by path, size and SHA-256 instead of
#: failing at the storage after the bytes were sent.
DATAERAI_DEFAULT_UPLOAD_MAX_BYTES = 4 * 1024**3

#: Dataerai's timeout when ``DATAERAI_TIMEOUT_ENV_VAR`` is unset, and its range.
DATAERAI_DEFAULT_TIMEOUT_S = 30.0
DATAERAI_TIMEOUT_RANGE_S = (1.0, 300.0)

#: A UUID as Dataerai writes one: 8-4-4-4-12 hex digits. Braces, a ``urn:``
#: prefix or missing hyphens are refused rather than repaired, so what a
#: person pasted is what nimbus uses, visibly.
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


class CatalogConfigError(ValueError):
    """The catalogue's configuration is wrong, and nothing was sent.

    ``variable`` names the environment variable at fault, and the message
    names it too, so the fix is a line of the environment and not a search.
    A ``ValueError`` because it is one: a value a person set is unusable.
    """

    def __init__(self, variable: str, message: str):
        super().__init__(f"{variable}: {message}")
        self.variable = variable


def printable(text: object, limit: int = 300) -> str:
    """``text`` as it is safe to print: no control characters, at most ``limit``.

    Whatever a catalogue or an environment hands back may hold an escape
    sequence that recolours a terminal, moves its cursor or hides the line
    that follows, and bidirectional overrides that make text read other than
    it is. Escape sequences are dropped whole; every other control or format
    character is dropped; what is left is cut to ``limit`` characters.

    Lone surrogates are dropped too. JSON's ``"\\ud800"`` decodes to one, it
    is no character at all, and no UTF-8 stream can write it, so a name
    holding one would end whatever prints it in a ``UnicodeEncodeError``.
    """
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text))
    text = re.sub(r"\x1b[@-_]", "", text)
    kept = "".join(
        " " if ch in "\t\r\n" else ch
        for ch in text
        if ch in "\t\r\n"
        or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp")
    )
    if len(kept) > limit:
        kept = kept[: max(0, limit - 1)] + "…"
    return kept


def _shown(value: str) -> str:
    """A value a person set, quoted for a message, never with the token in it.

    A refusal is printed by ``nimbus check-catalog`` and written into a run's
    manifest by ``deposit_run``, so a token pasted into the wrong variable
    must not follow the value there.
    """
    shown = printable(value, 10_000)
    token = os.environ.get(PAT_ENV_VAR)
    if token:
        shown = shown.replace(token, "<the token>")
    return repr(printable(shown, 120))


#: One label of a server's name, as DNS and every resolver take it: letters,
#: digits, hyphens (not at either end) and, for the internal names some sites
#: have, underscores; 1 to 63 characters, ASCII only.
_LABEL_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")


def _server_of(host: str) -> str:
    """``host`` cut to its scheme and server, for a message about it.

    A path, a query or a fragment can carry a secret as readily as a password
    can, and a refusal is written into a run's manifest, so what a message
    quotes of the host stops where the server does. Called only once a user
    and password are ruled out.
    """
    scheme, sep, rest = host.partition("://")
    if not sep:
        scheme, rest = "", host
    return scheme + sep + re.split(r"[/?#\\]", rest, maxsplit=1)[0]


def _is_loopback(hostname: str) -> bool:
    """Whether ``hostname`` names this machine, so plain HTTP cannot leave it."""
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _is_server_name(hostname: str) -> bool:
    """Whether ``hostname`` is an IP address, or a name a resolver takes as written.

    Checked here because what fails later fails worse: an empty label
    (``dataerai..example.org``) or one over 63 characters makes the IDNA codec
    raise inside the connection, and a ``%``, a ``;`` or an invisible character
    is a name no server has. A name of other scripts is given in its ``xn--``
    form, so what a person reads in the variable is what is looked up, and
    a look-alike letter cannot send the token elsewhere. A name whose last
    label is all digits (``2130706433``, ``127.1``) is refused: resolvers read
    it as an address in a form nobody writes on purpose.
    """
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass
    name = hostname[:-1] if hostname.endswith(".") else hostname
    if not name or len(name) > 253 or not name.isascii():
        return False
    labels = name.split(".")
    if not all(_LABEL_RE.fullmatch(label) for label in labels):
        return False
    return not labels[-1].isdigit()


@dataclass(frozen=True, slots=True)
class DataeraiServer:
    """Where a Dataerai host connects: its scheme, its server and its port.

    **The port is always given**, the scheme's own when the host names none.
    ``http.client`` given no port takes whatever follows the server's last
    colon as one, so an IPv6 address passed to it without brackets and
    without a port is cut at its last group: ``2001:db8::5`` would connect
    to ``2001:db8:`` port 5, and ``::1:8443`` to ``::1`` port 8443, another
    machine than the one configured, with the token.
    """

    scheme: str
    #: A name, an IPv4 address, or an IPv6 address without its brackets.
    hostname: str
    port: int


def dataerai_server(host: str) -> DataeraiServer:
    """Where a Dataerai ``host`` connects; refused unless ``https://<server>`` or loopback HTTP.

    Asked by ``from_env`` and again by whatever is about to send the token
    there (``DataeraiHttp``), so a configuration built by hand, as a site's
    own script may build one, is held to the same rules rather than trusted
    for having been checked somewhere else.

    The token goes to this host on every request, so its shape is held
    tightly: a scheme, a server and an optional port, nothing more. A user
    and password in the URL would be a second credential in the environment;
    a path, a query or a fragment means the value is not the instance's root
    and some request would go where it was not meant to. Plain ``http://``
    would send the token in clear, which is tolerable only when it never
    leaves this machine.

    **A user or password is looked for first, before anything quotes the
    value**, and is refused without repeating it: with a second fault in the
    same value (a wrong scheme, no scheme, a bad port, a trailing space) the
    refusal for that fault would otherwise carry the password into a run's
    manifest. No host nimbus accepts holds an ``@`` anywhere, so any ``@`` is
    taken as one. Every later message quotes the scheme and server only.

    **Brackets hold an IPv6 address and nothing else**, without a zone:
    ``urlsplit`` hands back what is between them as the server, so
    ``https://[v1.x]`` would otherwise be looked up as the name ``v1.x``,
    and a zone (``%eth0``) names an interface of this machine, which no
    certificate can vouch for and which the same address reaches differently
    on another PC. Returns where the host connects, its port always given.
    """
    if "@" in host:
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"the URL holds a user or password (an '@'), so it is not repeated "
            f"here. Give https://<server> only; the token goes in "
            f"{PAT_ENV_VAR}, and nothing else is a credential.",
        )
    shown = _shown(_server_of(host))
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in host):
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} holds a space, a control character or an invisible one.",
        )
    try:
        parts = urlsplit(host)
        port = parts.port
    except ValueError:
        raise CatalogConfigError(
            HOST_ENV_VAR, f"{shown} is not a URL: its port is not a number from 1 "
            "to 65535, or its server is not written as a URL's is."
        ) from None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} must be https://<server> (or http:// to this machine), "
            "with the scheme written.",
        )
    if parts.query or parts.fragment or "?" in host or "#" in host:
        raise CatalogConfigError(
            HOST_ENV_VAR, f"{shown} is followed by a query or a fragment; give "
            "the server only."
        )
    if parts.path not in ("", "/"):
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} is followed by a path. Dataerai's API is at the server's "
            "root; give https://<server> only.",
        )
    if not parts.hostname or (port is not None and port == 0):
        raise CatalogConfigError(HOST_ENV_VAR, f"{shown} names no server.")
    if "[" in parts.netloc or "]" in parts.netloc or "%" in parts.hostname:
        if not _is_ipv6_literal(parts.netloc, parts.hostname):
            raise CatalogConfigError(
                HOST_ENV_VAR,
                f"{shown} has brackets around something other than an IPv6 "
                "address, or an address with a zone (%). Write an IPv6 "
                "address as https://[2001:db8::1] or https://[2001:db8::1]:8443, "
                "without a zone.",
            )
    elif not _is_server_name(parts.hostname):
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} is neither a server's name nor an IP address as a "
            "resolver takes it: each part of a name is 1 to 63 ASCII "
            "letters, digits, hyphens and underscores, with no empty part, "
            "and a name in another script is written in its xn-- form.",
        )
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} is plain HTTP to another machine, which would "
            "send the token in clear. Use https://, or http:// only to "
            "localhost.",
        )
    return DataeraiServer(
        scheme=parts.scheme,
        hostname=parts.hostname,
        port=port if port is not None else (443 if parts.scheme == "https" else 80),
    )


def _is_ipv6_literal(netloc: str, hostname: str) -> bool:
    """Whether ``netloc`` holds one bracketed IPv6 address, with no zone, as its server."""
    if "%" in hostname or netloc.count("[") != 1 or netloc.count("]") != 1:
        return False
    if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]*)?", netloc):
        return False
    try:
        ipaddress.IPv6Address(hostname)
    except ValueError:
        return False
    return True


def _uuid_variable(name: str) -> str | None:
    """A UUID from the environment, lower-cased, or ``None`` when unset."""
    value = os.environ.get(name, "")
    if not value:
        return None
    if not _UUID_RE.fullmatch(value):
        raise CatalogConfigError(
            name,
            f"{_shown(value)} is not a UUID. Give the ID itself, as "
            "nimbus check-catalog --places prints it.",
        )
    return value.lower()


def _upload_max_bytes(default: int | None) -> int | None:
    value = os.environ.get(UPLOAD_MAX_BYTES_ENV_VAR, "")
    if not value:
        return default
    # At most 19 digits, checked before int() is asked: past 4300 digits
    # int() raises a plain ValueError, which no caller of from_env catches,
    # and no file is larger than 19 digits of bytes.
    if not re.fullmatch(r"[0-9]{1,19}", value) or int(value) <= 0:
        raise CatalogConfigError(
            UPLOAD_MAX_BYTES_ENV_VAR,
            f"{_shown(value)} is not a whole number of bytes above 0 "
            "(at most 19 digits).",
        )
    return int(value)


def _dataerai_timeout() -> float:
    value = os.environ.get(DATAERAI_TIMEOUT_ENV_VAR, "")
    if not value:
        return DATAERAI_DEFAULT_TIMEOUT_S
    low, high = DATAERAI_TIMEOUT_RANGE_S
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not math.isfinite(seconds) or not low <= seconds <= high:
        raise CatalogConfigError(
            DATAERAI_TIMEOUT_ENV_VAR,
            f"{_shown(value)} is not a number of seconds from {low:g} to {high:g}.",
        )
    return seconds


@dataclass(frozen=True, slots=True)
class CatalogConfig:
    """Where records go and how large payloads are handled."""

    host: str
    #: Base URI for payloads held outside the catalog. Self-hosted MinIO, per
    #: Phase 0 item 4 — which means *we* are the guarantor that objects do not
    #: move, and the SHA-256 in each external reference is the only integrity
    #: check in the system.
    external_base_uri: str | None = None
    upload_max_bytes: int | None = DEFAULT_UPLOAD_MAX_BYTES
    #: A CA bundle that signs the catalog's certificate, or ``None`` for the
    #: system trust store.
    ca_bundle: str | None = None
    #: ``True`` disables TLS verification. Demonstration only; see
    #: ``INSECURE_ENV_VAR``. Never ``True`` for Dataerai.
    insecure: bool = False
    #: Which catalogue: one of ``BACKEND_NAMES``.
    backend: str = "kadi"
    #: Dataerai only: the project's and the collection's UUIDs, lower-cased.
    #: ``None`` when unset; a backend that writes refuses to start without
    #: them, and ``nimbus check-catalog --places`` does not need them.
    dataerai_project: str | None = None
    dataerai_collection: str | None = None
    #: Dataerai only: the longest single wait, in seconds.
    timeout_s: float = DATAERAI_DEFAULT_TIMEOUT_S

    @property
    def token(self) -> str:
        """The PAT, from the environment. Raises if absent.

        Read on access rather than stored on the instance so a config object
        can be logged, repr'd or pickled without carrying the credential.
        """
        token = os.environ.get(PAT_ENV_VAR)
        if not token:
            raise RuntimeError(
                f"{PAT_ENV_VAR} is not set. The catalog token is read from the "
                "environment and never stored in configuration or source."
            )
        return token

    @classmethod
    def from_env(cls) -> "CatalogConfig | None":
        """Configuration from the environment, or ``None`` if there is none.

        **``None`` is not an error.** It is how a lab with no catalog runs:
        acquisitions complete, archives are written, and nothing is deposited
        because nothing was asked for. Raising here would make a catalog
        mandatory, which it is not — it would also break every existing test,
        none of which has an instance.

        The token is deliberately *not* checked. It is read on access from
        ``token`` so a config object can be logged or pickled without carrying
        a credential, and a host set with no token should fail at the deposit
        with a message about the token rather than here with a message about
        the host.

        **The host is read first, and its absence still wins.** With no host
        there is no catalogue, whatever else is set, so a stray
        ``NIMBUS_CATALOG_BACKEND`` cannot make a lab without one fail.

        Raises ``CatalogConfigError``, naming the variable, for a backend that
        is not one of ``BACKEND_NAMES`` and for a Dataerai configuration that
        is wrong. The Dataerai project and collection may be unset here; the
        backend that writes refuses without them (``require_dataerai_place``).
        """
        host = os.environ.get(HOST_ENV_VAR)
        if not host:
            return None
        backend = os.environ.get(BACKEND_ENV_VAR, "") or BACKEND_NAMES[0]
        if backend not in BACKEND_NAMES:
            raise CatalogConfigError(
                BACKEND_ENV_VAR,
                f"{_shown(backend)} is not a catalogue nimbus knows. It must "
                f"be {' or '.join(repr(b) for b in BACKEND_NAMES)}, written "
                f"exactly; unset means {BACKEND_NAMES[0]!r}. Nothing was sent.",
            )
        if backend == "kadi":
            # Exactly as before the second backend existed, but for the
            # threshold, which is read only when a site sets it.
            return cls(
                host=host,
                external_base_uri=os.environ.get(EXTERNAL_BASE_URI_ENV_VAR),
                upload_max_bytes=_upload_max_bytes(DEFAULT_UPLOAD_MAX_BYTES),
                ca_bundle=os.environ.get(CA_BUNDLE_ENV_VAR),
                insecure=os.environ.get(INSECURE_ENV_VAR, "") == "1",
            )

        # Dataerai. Refused, not warned: an unverified connection cannot
        # establish that a deposit reached the instance it names, and the
        # CA bundle covers every certificate a site can legitimately have.
        # Any value but "0" is refused, so "true" cannot quietly mean
        # something other than what its writer hoped.
        insecure = os.environ.get(INSECURE_ENV_VAR, "")
        if insecure not in ("", "0"):
            raise CatalogConfigError(
                INSECURE_ENV_VAR,
                "the Dataerai backend never turns TLS verification off. "
                f"Unset it, and give the CA that signs the instance's "
                f"certificate in {CA_BUNDLE_ENV_VAR}.",
            )
        dataerai_server(host)
        ca_bundle = os.environ.get(CA_BUNDLE_ENV_VAR) or None
        if ca_bundle is not None and not os.path.isfile(ca_bundle):
            raise CatalogConfigError(
                CA_BUNDLE_ENV_VAR, f"{_shown(ca_bundle)} is not a file."
            )
        return cls(
            host=host,
            external_base_uri=os.environ.get(EXTERNAL_BASE_URI_ENV_VAR),
            upload_max_bytes=_upload_max_bytes(DATAERAI_DEFAULT_UPLOAD_MAX_BYTES),
            ca_bundle=ca_bundle,
            insecure=False,
            backend="dataerai",
            dataerai_project=_uuid_variable(DATAERAI_PROJECT_ENV_VAR),
            dataerai_collection=_uuid_variable(DATAERAI_COLLECTION_ENV_VAR),
            timeout_s=_dataerai_timeout(),
        )

    def require_dataerai_place(self) -> tuple[str, str]:
        """The Dataerai project and collection, or an error naming the unset one.

        Separate from ``from_env`` because listing what a token can see
        (``nimbus check-catalog --places``) is how a person finds the two
        UUIDs, and must work before they are set. Anything that writes, or
        says where a deposit will land, needs both.
        """
        if not self.dataerai_project:
            raise CatalogConfigError(
                DATAERAI_PROJECT_ENV_VAR,
                "is not set. Give the UUID of the project that will own the "
                "records; nimbus check-catalog --places lists them.",
            )
        if not self.dataerai_collection:
            raise CatalogConfigError(
                DATAERAI_COLLECTION_ENV_VAR,
                "is not set. Give the UUID of the collection the records go "
                "in; nimbus check-catalog --places lists a project's.",
            )
        return self.dataerai_project, self.dataerai_collection

    def is_external(self, size_bytes: int) -> bool:
        """Whether a payload of this size goes outside the catalog.

        With no threshold configured, nothing is externalised: uploading is the
        conservative default, because a payload inside the catalog is one the
        catalog can account for. Externalising by guess would put objects
        somewhere nothing yet guarantees.
        """
        if self.upload_max_bytes is None:
            return False
        return size_bytes >= self.upload_max_bytes
