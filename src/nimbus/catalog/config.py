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
the project and the collection as UUIDs, the size thresholds and the timeout
as numbers in range, and ``NIMBUS_CATALOG_INSECURE`` refused outright. A fault
is a ``CatalogConfigError`` naming the variable, raised before any connection
is opened, so a person sees which line of their environment to fix rather than
a network error several layers later. **A refusal never repeats the value**: a
person may have pasted a password or the token into it, and a refusal is
printed and written into a run's manifest.
"""

from __future__ import annotations

import functools
import ipaddress
import math
import os
import re
import socket
import threading
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

#: Environment variable holding the personal access token.
#:
#: For Dataerai it may be left unset: the token is then taken from Dataerai's
#: own stored sign-in (``dataerai auth login``), through its SDK, where the
#: ``dataerai`` extra is installed. See ``backends/dataerai_signin.py``.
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
#: Read for every backend when set. **Unset, there is no threshold, for either
#: backend**: every payload is uploaded, and what the storage refuses is
#: reported (the developer's decision D6 of 2026-12-08). A site with a small
#: allocation may still set one.
UPLOAD_MAX_BYTES_ENV_VAR = "NIMBUS_CATALOG_UPLOAD_MAX_BYTES"

#: UUID of the Dataerai project that owns every asset nimbus writes.
#:
#: **A UUID and not a name**, because a UUID survives a rename and needs no
#: guess between two projects of one name. ``nimbus check-catalog --places``
#: lists the projects a token can see, so nobody has to dig one out by hand.
DATAERAI_PROJECT_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_PROJECT"

#: UUID of the Dataerai **parent** collection.
#:
#: Each sample's runs go in a child collection of it, titled with the
#: sample's ID and made at that sample's first deposit (the developer's
#: decision D5 of 2026-12-08); a record with no sample goes in the parent
#: itself. So this names where a site's runs are gathered, not the one
#: collection every record lands in.
DATAERAI_COLLECTION_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_COLLECTION"

#: A file at or above this many bytes goes through Dataerai's daemon, where it
#: can be used (the developer's decision D10 of 2026-12-08). Read and held to
#: its range here, with the rest of a Dataerai configuration, so that a value
#: that is wrong is refused before anything is sent, as every other is.
DATAERAI_DAEMON_MIN_BYTES_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES"

#: The daemon's threshold when unset (1 GiB), and its range: 0 (every file
#: that can go through the daemon does) to 1 TiB.
DATAERAI_DEFAULT_DAEMON_MIN_BYTES = 1073741824
DATAERAI_DAEMON_MIN_BYTES_RANGE = (0, 1099511627776)

#: Longest single wait, in seconds, for the Dataerai instance or its storage.
DATAERAI_TIMEOUT_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_TIMEOUT_S"

#: Dataerai's timeout when ``DATAERAI_TIMEOUT_ENV_VAR`` is unset, and its range.
DATAERAI_DEFAULT_TIMEOUT_S = 30.0
DATAERAI_TIMEOUT_RANGE_S = (1.0, 300.0)

#: Set to ``1`` to turn personal sign-in on for the Dataerai backend (the
#: developer's decisions D15 to D17 of 2026-12-10). **Unset, empty or ``0`` is
#: off, and off is exactly what nimbus did before the switch existed**: one
#: credential and one project for the control PC. On, each person signs in to
#: Dataerai as themselves at ``nimbus login``, into a store of their own, and
#: picks the project from the site's list (``DATAERAI_PROJECTS_FILE_ENV_VAR``);
#: a credential shared by the PC (``PAT_ENV_VAR``, ``SDK_CREDENTIAL_ENV_VARS``)
#: and the PC-wide project and collection are then refused, by name. Any other
#: value is refused, so ``true`` cannot quietly mean off.
DATAERAI_PERSONAL_SIGN_IN_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"

#: The site's list of Dataerai projects a person may pick at ``nimbus login
#: project=<name>``: a JSON file, read only with personal sign-in on. Unset,
#: it is ``DATAERAI_PROJECTS_FILE_NAME`` beside the users file, as
#: ``users.json`` is beside the material list.
DATAERAI_PROJECTS_FILE_ENV_VAR = "NIMBUS_CATALOG_DATAERAI_PROJECTS_FILE"

#: The projects file's name where ``DATAERAI_PROJECTS_FILE_ENV_VAR`` is unset.
DATAERAI_PROJECTS_FILE_NAME = "dataerai-projects.json"

#: The most bytes a projects file may hold: a site has tens of projects.
DATAERAI_PROJECTS_FILE_MAX_BYTES = 1048576

#: The variables from which Dataerai's SDK, command and daemon take a
#: credential before any stored sign-in (measured, second live report of
#: 2026-12-08, D.5f to D.5h and D.20). Each is one credential for the whole
#: control PC, so each is refused, by name, where personal sign-in is on.
SDK_CREDENTIAL_ENV_VARS = (
    "DATAERAI_TOKEN", "DATAERAI_CREDENTIALS_JSON", "DATAERAI_CREDENTIALS_JSON_FILE",
)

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


#: The categories of character ``_printable`` drops: controls, formats (the
#: invisible and the bidirectional overrides), lone surrogates, and the line
#: and paragraph separators.
_UNPRINTABLE = frozenset(("Cc", "Cf", "Cs", "Zl", "Zp"))


def _scanned(most: int) -> int:
    """How many characters are looked at to find ``most`` printable ones.

    Enough for text that is mostly escape sequences and invisible characters
    to still show what it says, and no more: text of nothing but invisible
    characters would otherwise be walked to its end, a character at a time.
    """
    return 16 * most + 4096


def _printable_prefix(text: str, most: int) -> tuple[str, bool]:
    """The first ``most`` printable characters of ``text``, and whether more follow.

    **The cost is that of what is kept and not of the whole text.** At most
    ``_scanned(most)`` characters are looked at, and the walk stops once it
    has ``most``: a name of a megabyte from an instance is looked at as far
    as is shown, and no further. When the walk stops at its bound before it
    has ``most``, what it has is returned and more is said to follow.

    **Each character that cannot be printed is dropped by itself, and no
    character that can be is ever dropped.** An escape sequence is not
    removed whole: its ``ESC`` (and the one-character ``CSI``, U+009B) goes,
    and what followed it stays as the plain text it then is, ``[31m`` or
    ``]0;title``, which no terminal acts on without the ``ESC``. Removing a
    sequence whole meant deciding where it ends, and ``ESC`` followed by a
    capital letter is a whole sequence: the instance could put one ``ESC``
    before a letter of the token and have that letter removed with it, so
    that what was printed was the token but for one character, and found by
    no search. So what this returns is the text with characters taken out
    and none changed but whitespace, and a token that was in the text is
    whole in what it returns.
    """
    scan = _scanned(most)
    cut = len(text) > scan
    text = text[:scan]
    kept: list[str] = []
    category = unicodedata.category
    for ch in text:
        if ch in "\t\r\n":
            ch = " "
        elif category(ch) in _UNPRINTABLE:
            continue
        if len(kept) == most:
            return "".join(kept), True
        kept.append(ch)
    return "".join(kept), cut


def _printable(text: object, limit: int = 300) -> str:
    """``text`` as it is safe to print: no control characters, at most ``limit``.

    **Private, and named so**: it looks for no secret, so nothing outside
    this module shows text through it; ``shown`` is what a message is made
    with. ``tests/test_dataerai_review.py`` reads every module's syntax
    tree and fails on an import of it, an attribute of that name, or the
    bare name, under either spelling.

    Whatever a catalogue or an environment hands back may hold an escape
    sequence that recolours a terminal, moves its cursor or hides the line
    that follows, and bidirectional overrides that make text read other than
    it is. Every control and format character is dropped, the ``ESC`` that
    begins a sequence among them, and what is left is cut to ``limit``
    characters. What followed an ``ESC`` is shown as the text it is; see
    ``_printable_prefix`` for why a sequence is not dropped whole.

    Lone surrogates are dropped too. JSON's ``"\\ud800"`` decodes to one, it
    is no character at all, and no UTF-8 stream can write it, so a name
    holding one would end whatever prints it in a ``UnicodeEncodeError``.

    **This looks for no secret.** Text that someone other than nimbus wrote,
    an instance or a person, is shown through ``shown``, which does.
    """
    kept, more = _printable_prefix(str(text), limit)
    if more:
        kept = kept[: max(0, limit - 1)] + "…"
    return kept


#: What stands in a message where a secret was.
SECRET_SHOWN_AS = "<the token>"


def _as_text(value: object) -> str:
    """``value`` as text, without ``repr`` touching what someone else wrote.

    ``str`` of an exception or a container quotes the strings inside it with
    ``repr``, which doubles a backslash and escapes a quote, so a secret that
    holds either would no longer be found in the result. So an exception's
    own words are taken as they were given, and bytes are decoded leniently,
    which leaves every ASCII character, and so every token, as it was.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, OSError) and isinstance(value.strerror, str):
        filename = value.filename
        return value.strerror + (f": {filename}" if isinstance(filename, str) else "")
    if isinstance(value, BaseException) and len(value.args) == 1 and isinstance(value.args[0], str):
        return value.args[0]
    return str(value)


#: The most tokens kept by ``remember_secret``. A stored sign-in is refreshed
#: now and then, and each token it gave is looked for as long as text read
#: with it may still be shown; a process that deposits for days is given a
#: handful, not a list without end.
MAX_REMEMBERED_SECRETS = 16

_remembered: list[str] = []
_remembered_lock = threading.Lock()

#: What ``NIMBUS_CATALOG_PAT`` held when ``_secrets`` last looked.
_pat_seen: str | None = None


def remember_secret(secret: object) -> None:
    """Have ``shown``, ``hidden`` and ``holds_secret`` look for ``secret`` from now on, whoever calls them.

    **What makes showing a token by mistake a thing one call cannot do.** A
    token from Dataerai's stored sign-in is in no environment variable, so
    ``shown`` called without it could not find it: a header's value, a path,
    a storage's error or a file's name that repeated it was printed whole
    wherever one call among dozens left the argument out. So whatever hands
    a request its token (``DataeraiHttp``, ``dataerai_signin.bearer_token``)
    names it here first, and every ``shown`` in the process, with or without
    a token given, hides it and every run of it.

    Kept for the life of the process, the last ``MAX_REMEMBERED_SECRETS``
    of them, and used for nothing but to be looked for: a request still asks
    for its token each operation, since a stored sign-in may be refreshed or
    revoked meanwhile. A message is often made after the operation that read
    its text has ended, which is why this is not forgotten with it.
    """
    if not isinstance(secret, str) or not secret:
        return
    with _remembered_lock:
        known = set(_remembered)
        if secret in _remembered:
            _remembered.remove(secret)
        _remembered.append(secret)
        del _remembered[:-MAX_REMEMBERED_SECRETS]
        changed = set(_remembered) != known
    if changed:
        # The patterns kept are keyed by the secrets they were made of, and
        # hold their runs: one no longer remembered would live on there.
        _pattern_of.cache_clear()


def forget_secrets() -> None:
    """Forget what ``remember_secret`` was told. For tests, which each start knowing none."""
    global _pat_seen
    with _remembered_lock:
        _remembered.clear()
    _pat_seen = None
    _pattern_of.cache_clear()  # a pattern holds the runs of the secrets it was made of


def _secrets(token: str | None) -> list[str]:
    """The texts never to show: the token given, the environment's, those remembered, and their ``repr`` forms.

    The ``repr`` form is what ``str`` of an exception or a container makes
    of a token holding a backslash or a quote; ``_as_text`` avoids it where
    it can, and this catches it where it cannot. Longest first, so a token
    that holds another is replaced whole.
    """
    global _pat_seen
    with _remembered_lock:
        remembered = tuple(_remembered)
    pat = os.environ.get(PAT_ENV_VAR)
    if pat != _pat_seen:
        # A token the variable no longer holds is no longer looked for, and
        # is not kept either, in the keys of the patterns made while it was.
        _pat_seen = pat
        _pattern_of.cache_clear()
    found = set()
    for secret in (token, pat, *remembered):
        if secret:
            found.add(secret)
            found.add(repr(secret)[1:-1])
    return sorted(found, key=len, reverse=True)


#: How long a part of a secret is never shown, whatever it stands among.
#:
#: Twelve characters of a token are as good as the token to anyone who can
#: try the rest, and an instance that gives the token back with one character
#: put into it, or one taken out by whatever nimbus does to the text, leaves
#: parts longer than this on either side. So every run of this many of a
#: secret's characters in a row is hidden, without regard to letter case, as
#: well as the secret whole. A secret shorter than this is hidden whole.
SECRET_RUN_CHARS = 12


def _secret_pattern(secrets: list[str]) -> re.Pattern[str] | None:
    """Every run of ``SECRET_RUN_CHARS`` of each secret, matched at every place and in any case.

    A lookahead, so runs that overlap are each found: a secret whole is the
    runs that cover it. ``re.IGNORECASE`` and not ``.lower()``, which can
    change a text's length and so where a run stands in it.

    **Made once for each set of secrets, and kept** (``_pattern_of``):
    every ``shown`` asks for it, a deposit calls ``shown`` thousands of
    times, and sixteen long tokens are some eight thousand runs to escape,
    sort and compile (measured in review, 2026-12-10: one upsert went from
    0.34 s to 1.15 s). The secrets known change only when one is named,
    and **every pattern kept is dropped when they do** (a token named, one
    of the oldest forgotten for it, or ``NIMBUS_CATALOG_PAT`` changed): a
    kept pattern and its key hold the secrets they were made of, and until
    2026-12-10 a token no longer remembered stayed in memory there for as
    long as three newer sets had not pushed it out.
    """
    return _pattern_of(tuple(secrets))


@functools.lru_cache(maxsize=4)
def _pattern_of(secrets: tuple[str, ...]) -> re.Pattern[str] | None:
    """``_secret_pattern`` for one set of secrets, kept: the same secrets give the same pattern."""
    runs = set()
    for secret in secrets:
        if len(secret) <= SECRET_RUN_CHARS:
            runs.add(secret)
        else:
            runs.update(secret[i:i + SECRET_RUN_CHARS]
                        for i in range(len(secret) - SECRET_RUN_CHARS + 1))
    if not runs:
        return None
    alternatives = "|".join(re.escape(run) for run in sorted(runs, key=len, reverse=True))
    return re.compile(f"(?=({alternatives}))", re.IGNORECASE)


def _runs_in(text: str, pattern: re.Pattern[str]) -> list[tuple[int, int]]:
    """Where each run of a secret stands in ``text``, as written and **with its white space taken out**.

    A token given back in pieces, a space or a folded header line between
    them, is no run of twelve as written, and every piece of it is the
    token's all the same. So the text is searched a second time with every
    white-space character left out, and a run found there is given as the
    whole stretch it covers in ``text``, the white space inside it included.
    """
    found = [match.span(1) for match in pattern.finditer(text)]
    places = [i for i, ch in enumerate(text) if not ch.isspace()]
    if len(places) != len(text):
        packed = "".join(text[i] for i in places)
        for match in pattern.finditer(packed):
            start, end = match.span(1)
            if end > start:
                found.append((places[start], places[end - 1] + 1))
    return found


def _marked(text: str, secrets: list[str]) -> str:
    """``text`` with every character of a run of a secret in it turned to ``\\x00``.

    The length is kept, so a cut after this can neither leave a part of a
    secret nor let a later one slide forward into what is shown. A run is
    found across white space too (``_runs_in``).
    """
    pattern = _secret_pattern(secrets)
    if pattern is None:
        return text
    hidden = bytearray(len(text))
    for start, end in _runs_in(text, pattern):
        hidden[start:end] = b"\x01" * (end - start)
    if not any(hidden):
        return text
    return "".join("\x00" if hidden[i] else ch for i, ch in enumerate(text))


def holds_secret(text: str, *, token: str | None = None) -> bool:
    """Whether ``text`` holds a secret, or a run of ``SECRET_RUN_CHARS`` of one, in any case.

    For text that is not shown but sent, as an address is: what is sent is
    refused, not changed. White space between the pieces of a run does not
    hide it (``_runs_in``).
    """
    pattern = _secret_pattern(_secrets(token))
    return pattern is not None and bool(_runs_in(text, pattern))


def hidden(text: str, *, token: str | None = None) -> str:
    """``text``, already shown, with every secret and every run of one in it named again.

    For text that ``shown`` passed and that was then changed for the stream
    it is written to, as ``nimbus check-catalog`` escapes a character its
    output cannot encode: an escape is itself text a token could be made of.
    Nothing is cut or made printable here.
    """
    return re.sub("\x00+", SECRET_SHOWN_AS, _marked(text, _secrets(token)))


def shown(text: object, limit: int = 300, *, token: str | None = None) -> str:
    """Text someone other than nimbus wrote, as it is safe to show. **The one place.**

    Everything an instance answers (a body, a header, a status line, a name,
    an address) and everything a person set in the environment reaches a
    message, an exception, a warning or a file through this, and nothing
    reaches one any other way. The instance holds the token and may repeat
    it anywhere; a person may paste it into the wrong variable. ``token`` is
    the one a request sent; the environment's is looked for as well, and so
    is every token a request of this process was given (``remember_secret``),
    so that a call that names no token still hides a stored sign-in's.

    **The secret is looked for before the text is changed in any way.**
    Lowering it, cutting it, decoding it or making it printable could each
    turn the token into something that is no longer found, and then shown.
    So, in this order:

    1. the text as it came is searched, and every whole token replaced;
    2. it is made printable, up to ``limit`` and one token's length more,
       and searched again, since dropping an invisible character or an
       ``ESC`` joins a token the instance split. Making it printable only
       takes characters out that no token holds (``_printable_prefix``), so
       a token in the text is whole here;
    3. this second search is of every run of ``SECRET_RUN_CHARS`` of a
       token, in any case, and not only of the token whole: a token with a
       character put into it or taken out of it is still hidden; and it is
       made with the white space left out as well, so one given back in
       pieces, a space or a folded line between them, is hidden too;
    4. what was found is held at its own length while the text is cut at
       ``limit``, so a cut can neither leave a part of one nor let a later
       one slide forward into what is shown; then it is named.

    The cost is bounded by ``limit`` and not by the text: what lies past
    what is shown is searched once, by ``str.replace``, and not made
    printable.
    """
    secrets = _secrets(token)
    raw = _as_text(text)
    for secret in secrets:
        raw = raw.replace(secret, SECRET_SHOWN_AS)
    longest = len(secrets[0]) if secrets else 0
    kept, more = _printable_prefix(raw, limit + longest)
    # \x00 cannot survive _printable_prefix, so it marks only a secret.
    kept = _marked(kept, secrets)
    if more and len(kept) < limit + longest:
        # The walk stopped at its bound, not at limit + longest, so the end
        # of what it kept may be the front of a token whose rest it did not
        # reach. That end is dropped.
        kept = kept[: max(0, len(kept) - longest)]
    if more or len(kept) > limit:
        kept, more = kept[:limit], True
    kept = re.sub("\x00+", SECRET_SHOWN_AS, kept)
    if more or len(kept) > limit:
        kept = kept[: max(0, limit - 1)] + "…"
    return kept


def _shown(value: str) -> str:
    """A value a person set, quoted for a message, through ``shown``.

    A refusal is printed by ``nimbus check-catalog`` and written into a run's
    manifest by ``deposit_run``, so a token pasted into the wrong variable
    must not follow the value there. Quoted by hand and not by ``repr``,
    which would change the text after it was searched.
    """
    return f"'{shown(value, 120)}'"


#: One label of a server's name, as DNS and every resolver take it: letters,
#: digits, hyphens (not at either end) and, for the internal names some sites
#: have, underscores; 1 to 63 characters, ASCII only.
_LABEL_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")


def _is_loopback(hostname: str) -> bool:
    """Whether ``hostname`` names this machine, so plain HTTP cannot leave it.

    ``localhost``, ``127.0.0.0/8`` and ``::1``, and nothing else. An IPv4
    address mapped into IPv6 (``::ffff:127.0.0.1``) is not taken: whether it
    reaches the loopback depends on the PC's IPv6 settings, and Python's own
    answer for it changed between versions.
    """
    if hostname.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return address == ipaddress.IPv6Address("::1")
    return address.is_loopback


def _is_server_name(hostname: str) -> bool:
    """Whether ``hostname`` is an IP address, or a name a resolver takes as written.

    Checked here because what fails later fails worse: an empty label
    (``dataerai..example.org``) or one over 63 characters makes the IDNA codec
    raise inside the connection, and a ``%``, a ``;`` or an invisible character
    is a name no server has. A name of other scripts is given in its ``xn--``
    form, so what a person reads in the variable is what is looked up, and
    a look-alike letter cannot send the token elsewhere. A name whose last
    label is all digits (``2130706433``, ``127.1``) is refused: resolvers read
    it as an address in a form nobody writes on purpose, and so is any name
    the C library's ``inet_aton`` reads as an address (``0x7f000001``).
    """
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass
    name = hostname[:-1] if hostname.endswith(".") else hostname
    if not name or len(name) > 253 or not name.isascii():
        return False
    try:
        socket.inet_aton(name)
    except OSError:
        pass
    else:
        # An address in a form nobody writes on purpose, which the C
        # library reads as one: 0x7f000001 and 0177.0.0.1 are 127.0.0.1.
        # The dotted quad itself was taken above, by ipaddress.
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

    **No refusal repeats the value**, whatever is wrong with it: it names
    the variable and says what is wrong. A host may hold a password, a token
    pasted into its path or its server, or a name nobody outside the site
    should read, and a refusal is printed and written into a run's manifest.
    No host nimbus accepts holds an ``@`` anywhere, so any ``@`` is taken as
    a user or password, and said to be one.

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
    # The value is never quoted. A message about it goes into a run's
    # manifest and a person's terminal, and whatever is wrong with it, it may
    # also hold a password, a token pasted into its path or its server, or a
    # name nobody should see: AC-0001-80 asks that no refusal repeat it. The
    # variable is named and the fault described; the person has the value.
    shown = "the value"
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in host):
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} holds a space, a control character or an invisible one.",
        )
    # Raised outside the handler: ``urlsplit``'s ValueError quotes the port
    # as written, which may be a token pasted there, and ``from None`` only
    # hides a context from a traceback; it still keeps it as __context__.
    parts = None
    try:
        parts = urlsplit(host)
        port = parts.port
    except ValueError:
        parts = None
    if parts is None:
        raise CatalogConfigError(
            HOST_ENV_VAR, f"{shown} is not a URL: its port is not a number from 1 "
            "to 65535, or its server is not written as a URL's is."
        )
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
    if "\\" in host:
        # Said for what it is: the quote above stops at the backslash, so a
        # refusal of the server's name would quote one that looks right.
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} is followed by a backslash, which no server's URL holds. "
            "Give https://<server> only.",
        )
    if "%" in parts.hostname and "[" not in parts.netloc:
        raise CatalogConfigError(
            HOST_ENV_VAR,
            f"{shown} holds a %, which no server's name does: a name is given "
            "as it is written, never percent-encoded.",
        )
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
            "the value is not a UUID (8-4-4-4-12 hexadecimal digits). Give "
            "the ID itself, as nimbus check-catalog --places prints it.",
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
            "the value is not a whole number of bytes above 0 (ASCII "
            "digits, at most 19 of them).",
        )
    return int(value)


def _dataerai_daemon_min_bytes() -> int:
    value = os.environ.get(DATAERAI_DAEMON_MIN_BYTES_ENV_VAR, "")
    if not value:
        return DATAERAI_DEFAULT_DAEMON_MIN_BYTES
    low, high = DATAERAI_DAEMON_MIN_BYTES_RANGE
    # Digits counted before int() is asked, as for the upload threshold: the
    # top of the range has 13, and int() of 5000 digits raises a ValueError
    # no caller of from_env catches.
    if not re.fullmatch(r"[0-9]{1,13}", value) or not low <= int(value) <= high:
        raise CatalogConfigError(
            DATAERAI_DAEMON_MIN_BYTES_ENV_VAR,
            f"the value is not a whole number of bytes from {low} to {high} "
            "(ASCII digits).",
        )
    return int(value)


def _dataerai_timeout() -> float:
    value = os.environ.get(DATAERAI_TIMEOUT_ENV_VAR, "")
    if not value:
        return DATAERAI_DEFAULT_TIMEOUT_S
    low, high = DATAERAI_TIMEOUT_RANGE_S
    # ASCII digits and one point only, as the threshold beside it: float()
    # also takes "1_0", " 5 ", "1e2" and digits of other scripts, and a value
    # read other than it reads is not what the person meant to set.
    seconds = float(value) if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,6})?", value) else math.nan
    if not math.isfinite(seconds) or not low <= seconds <= high:
        raise CatalogConfigError(
            DATAERAI_TIMEOUT_ENV_VAR,
            f"the value is not a number of seconds from {low:g} to {high:g}, "
            "written in ASCII digits with at most one point.",
        )
    return seconds


def dataerai_personal_sign_in() -> bool:
    """Whether ``DATAERAI_PERSONAL_SIGN_IN_ENV_VAR`` turns personal sign-in on. Reads nothing else.

    ``1`` is on; unset, empty and ``0`` are off. Anything else is refused,
    as ``NIMBUS_CATALOG_INSECURE`` is for Dataerai: a switch that decides
    whose credential a deposit goes with is not guessed at.
    """
    value = os.environ.get(DATAERAI_PERSONAL_SIGN_IN_ENV_VAR, "")
    if value in ("", "0"):
        return False
    if value == "1":
        return True
    raise CatalogConfigError(
        DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
        "the value is neither 1 (each person signs in to Dataerai as "
        "themselves at nimbus login) nor 0 or unset (one credential for this "
        "control PC). Nothing was sent.",
    )


def _refuse_what_personal_sign_in_replaces() -> None:
    """With personal sign-in on: no credential of the whole PC, and no PC-wide place.

    A token in ``NIMBUS_CATALOG_PAT``, or one Dataerai's own tools would
    take from their environment, is the same for whoever sits down, which is
    what personal sign-in exists to end; a deposit that went with it would
    be recorded as its owner's whoever made it. **Refused, not ignored**, so
    that a site that turned the switch on and left the old token in a
    profile is told, by the variable's name, rather than believing both
    hold. The PC-wide project and collection are refused the same way: the
    place is the session's, from the site's list, and a variable that named
    another would be read by a person as where their runs go.
    """
    for variable in (PAT_ENV_VAR, *SDK_CREDENTIAL_ENV_VARS):
        if os.environ.get(variable):
            raise CatalogConfigError(
                variable,
                f"is set while {DATAERAI_PERSONAL_SIGN_IN_ENV_VAR} is 1. It is one "
                "credential for everyone at this control PC, and with personal "
                "sign-in each deposit goes with the signed-in person's own. Unset "
                "it (its value is not repeated here); each person signs in with "
                "nimbus login. Nothing was sent.",
            )
    for variable in (DATAERAI_PROJECT_ENV_VAR, DATAERAI_COLLECTION_ENV_VAR):
        if os.environ.get(variable):
            raise CatalogConfigError(
                variable,
                f"is set while {DATAERAI_PERSONAL_SIGN_IN_ENV_VAR} is 1. With "
                "personal sign-in the project and its parent collection are the "
                "ones a person picks at nimbus login project=<name>, from the "
                f"site's list ({DATAERAI_PROJECTS_FILE_ENV_VAR}). Unset it, and "
                "put the place in that list. Nothing was sent.",
            )


@dataclass(frozen=True, slots=True)
class DataeraiProject:
    """One entry of the site's projects file: a short name, and where its runs go."""

    #: The name a person gives at ``nimbus login project=<name>``.
    name: str
    #: The Dataerai project's UUID, lower case.
    project: str
    #: The UUID, lower case, of the parent collection under which each
    #: sample's runs get a collection of their own.
    collection: str


def dataerai_projects_path() -> str:
    """Where the site's projects file is: the variable, or beside the users file.

    Raises ``CatalogConfigError`` naming the variable where neither says.
    """
    explicit = (os.environ.get(DATAERAI_PROJECTS_FILE_ENV_VAR) or "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    from ..metadata.operator import users_path

    users = users_path()
    if users is None:
        raise CatalogConfigError(
            DATAERAI_PROJECTS_FILE_ENV_VAR,
            "is not set, and there is no users file to look beside "
            "(NIMBUS_USERS_FILE or NIMBUS_MATERIALS_FILE). Give the path of the "
            "site's list of Dataerai projects.",
        )
    return str(users.parent / DATAERAI_PROJECTS_FILE_NAME)


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object's members as a mapping; a name given twice is refused, not let overwrite."""
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise _DuplicateKey(key)
        found[key] = value
    return found


class _DuplicateKey(ValueError):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def read_dataerai_projects() -> dict[str, DataeraiProject]:
    """The site's projects, by name, **validated whole**: one fault refuses the file.

    The file is one JSON object, each member a project a person may pick::

        {"battery": {"project": "<UUID>", "collection": "<UUID>"},
         "catalysis": {"project": "<UUID>", "collection": "<UUID>"}}

    Held as tightly as the variables are: a name by the rule a username
    follows (lower-case letters, digits, hyphens and underscores, at most 64
    characters), since a person types it and a manifest records it; each
    entry exactly ``project`` and ``collection``, each a UUID, any other key
    refused; no name twice, and no two names for one project and collection,
    which is what a copied entry whose IDs nobody changed looks like, and
    would send one group's runs into another's collection. A refusal names
    ``DATAERAI_PROJECTS_FILE_ENV_VAR`` and the entry, and never repeats an ID.
    """
    import json

    from ..metadata.operator import normalise_username

    variable = DATAERAI_PROJECTS_FILE_ENV_VAR
    path = dataerai_projects_path()

    def refused(why: str) -> CatalogConfigError:
        return CatalogConfigError(variable, f"the projects file {_shown(path)} {why}")

    failure: CatalogConfigError | None = None
    raw = b""
    try:
        if not os.path.isfile(path):
            failure = refused(
                "is not a file. It lists the Dataerai projects a person may pick at "
                'nimbus login: {"<name>": {"project": "<UUID>", "collection": "<UUID>"}}.')
        elif os.path.getsize(path) > DATAERAI_PROJECTS_FILE_MAX_BYTES:
            failure = refused(f"is larger than {DATAERAI_PROJECTS_FILE_MAX_BYTES} bytes.")
        else:
            with open(path, "rb") as fh:
                raw = fh.read(DATAERAI_PROJECTS_FILE_MAX_BYTES + 1)
    except OSError as exc:
        failure = refused(f"could not be read ({type(exc).__name__}).")
    if failure is not None:
        raise failure

    listed: object = None
    try:
        listed = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except _DuplicateKey as exc:
        failure = refused(f"gives {_shown(exc.key)} twice.")
    except (ValueError, RecursionError):
        failure = refused("is not JSON in UTF-8.")
    if failure is not None:
        raise failure
    if not isinstance(listed, dict) or not listed:
        raise refused('is not a JSON object of projects, or names none: '
                      '{"<name>": {"project": "<UUID>", "collection": "<UUID>"}}.')

    projects: dict[str, DataeraiProject] = {}
    places: dict[tuple[str, str], str] = {}
    for name, entry in listed.items():
        normal: str | None = None
        try:
            normal = normalise_username(name)
        except ValueError:
            normal = None
        if normal is None or normal != name or len(name) > 64:
            raise refused(
                f"names a project {_shown(name)}, which is not a name nimbus takes: "
                "lower-case letters, digits, hyphens and underscores, at most 64 "
                "characters, written exactly so.")
        if not isinstance(entry, dict):
            raise refused(f"gives {_shown(name)} something other than an object with "
                          "'project' and 'collection'.")
        unknown = sorted(set(entry) - {"project", "collection"})
        if unknown:
            raise refused(f"gives {_shown(name)} a key nimbus does not know, "
                          f"{_shown(unknown[0])}: an entry holds 'project' and "
                          "'collection' and nothing else.")
        ids = []
        for key in ("project", "collection"):
            value = entry.get(key)
            if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
                raise refused(
                    f"gives {_shown(name)} a '{key}' that is not a UUID (8-4-4-4-12 "
                    "hexadecimal digits): give the ID itself, as nimbus "
                    "check-catalog --places prints it.")
            ids.append(value.lower())
        place = (ids[0], ids[1])
        if place in places:
            raise refused(
                f"gives {_shown(places[place])} and {_shown(name)} the same project and "
                "collection. Two names for one place is what a copied entry whose "
                "IDs were not changed looks like; give each project its own.")
        places[place] = name
        projects[name] = DataeraiProject(name=name, project=ids[0], collection=ids[1])
    return projects


@dataclass(frozen=True, slots=True, repr=False)
class CatalogConfig:
    """Where records go and how large payloads are handled.

    Its ``repr`` shows each text through ``shown``: a configuration is what a
    traceback or a log line prints, and every value in it is one a person
    set, into which a token may have been pasted.
    """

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
    #: Dataerai only: the size from which a file goes through Dataerai's daemon.
    daemon_min_bytes: int = DATAERAI_DEFAULT_DAEMON_MIN_BYTES
    #: Dataerai only: whether each person signs in as themselves
    #: (``DATAERAI_PERSONAL_SIGN_IN_ENV_VAR``). The project and the
    #: collection are then ``None`` here: they are the session's.
    dataerai_personal: bool = False

    def __repr__(self) -> str:
        fields = []
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            # A field built by hand may hold anything, bytes or a list of
            # text among it: its repr goes through shown as well, which looks
            # for the repr form of a token too.
            text = _shown(value) if isinstance(value, str) else shown(repr(value), 120)
            fields.append(f"{name}={text}")
        return f"{type(self).__name__}({', '.join(fields)})"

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
        personal = dataerai_personal_sign_in()
        if personal:
            _refuse_what_personal_sign_in_replaces()
        ca_bundle = os.environ.get(CA_BUNDLE_ENV_VAR) or None
        if ca_bundle is not None and not os.path.isfile(ca_bundle):
            raise CatalogConfigError(
                CA_BUNDLE_ENV_VAR, f"{_shown(ca_bundle)} is not a file."
            )
        return cls(
            host=host,
            external_base_uri=os.environ.get(EXTERNAL_BASE_URI_ENV_VAR),
            upload_max_bytes=_upload_max_bytes(DEFAULT_UPLOAD_MAX_BYTES),
            ca_bundle=ca_bundle,
            insecure=False,
            backend="dataerai",
            dataerai_project=_uuid_variable(DATAERAI_PROJECT_ENV_VAR),
            dataerai_collection=_uuid_variable(DATAERAI_COLLECTION_ENV_VAR),
            timeout_s=_dataerai_timeout(),
            daemon_min_bytes=_dataerai_daemon_min_bytes(),
            dataerai_personal=personal,
        )

    def require_dataerai_place(self) -> tuple[str, str]:
        """The Dataerai project and collection, or an error naming the unset one.

        Separate from ``from_env`` because listing what a token can see
        (``nimbus check-catalog --places``) is how a person finds the two
        UUIDs, and must work before they are set. Anything that writes, or
        says where a deposit will land, needs both.

        **Each is held to a UUID's shape here as well as in ``from_env``**,
        so a configuration built by hand cannot put ``../../admin`` into the
        path of a request that carries the token. Returned lower-cased, as
        ``from_env`` gives them.
        """
        if self.dataerai_personal and not (self.dataerai_project and self.dataerai_collection):
            raise CatalogConfigError(
                DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
                "is 1, so the project and its parent collection are the ones "
                "the logged-in person picked at nimbus login project=<name>, and "
                "this configuration was not given them. A backend for a deposit "
                "is made by nimbus.catalog.backend_for, which reads the session.",
            )
        if not self.dataerai_project:
            raise CatalogConfigError(
                DATAERAI_PROJECT_ENV_VAR,
                "is not set. Give the UUID of the project that will own the "
                "records; nimbus check-catalog --places lists them.",
            )
        if not self.dataerai_collection:
            raise CatalogConfigError(
                DATAERAI_COLLECTION_ENV_VAR,
                "is not set. Give the UUID of the parent collection: each "
                "sample's runs go in a collection of the sample's name under "
                "it. nimbus check-catalog --places lists a project's.",
            )
        for variable, value in ((DATAERAI_PROJECT_ENV_VAR, self.dataerai_project),
                                (DATAERAI_COLLECTION_ENV_VAR, self.dataerai_collection)):
            if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
                raise CatalogConfigError(
                    variable, "the value is not a UUID (8-4-4-4-12 hexadecimal "
                    "digits). Give the ID itself, as nimbus check-catalog "
                    "--places prints it.")
        return self.dataerai_project.lower(), self.dataerai_collection.lower()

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
