"""Uploading a large file through Dataerai's daemon, where it can be used.

The developer decided on 2026-12-08 (D10) that a large file may go through
Dataerai's own transfer daemon, the ``dataerai`` command of ``dataerai-cli``,
driven by the SDK's ``DataeraiClient``, both from the ``dataerai`` extra.
This module is the one place that speaks to them, and it is imported by the
backend only when a file at or above ``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES``
is to be uploaded; ``dataerai`` itself is imported here, at that moment, and
nowhere at import time, so a control PC without the extra deposits as before.

What the daemon was measured to do (second live report of 2026-12-08,
section D), and what follows from it:

* **It signs in by itself.** It reads its own stored sign-in, the one
  ``dataerai auth login`` writes, and nimbus gives it nothing: not its token,
  not a variable, not an argument. So before a file is given to it, nimbus
  asks it whom it is signed in as (``auth_status()``) and uses it only where
  that is the configured host, by origin, and the user of nimbus's own token,
  by the ``id`` of ``GET /api/me/``. An upload by another user, or to another
  instance, would put the bytes where the record does not look.
* **Anything about it may fail to answer.** A spawned daemon that exits, a
  socket with nothing behind it, a call that never returns (measured: a
  blocked call is not woken when its daemon dies, D.14j). Every call is made
  in a thread of its own and given a bound (``CALL_TIMEOUT_S``); a daemon
  that does not answer in it is not waited for.
* **Before the upload, a daemon that cannot be used costs a warning, never
  the upload**: the backend sends the file by its presigned ``PUT`` instead
  (Q18). Without the extra at all there is nothing to warn of: that is a
  configuration, not a fault.
* **Once the upload is asked for, it is never sent another way**: bytes may
  have moved, and a second upload beside one the daemon may yet finish is
  two writers of one version. A refusal is reported in nimbus's words, with
  the daemon's code and at most 300 characters of its message.
* **An upload is watched, not trusted to end.** Each finished part is
  reported (``on_progress``); the daemon is asked every ``POLL_S`` how its
  transfers stand. One that finishes no part for ``NO_PART_S`` is cancelled
  through the daemon, which removes the version it made (measured, D.13c),
  and the attach fails; a daemon that stops answering fails the attach
  within ``CALL_TIMEOUT_S`` of the question it did not answer.
* **What it leaves unfinished, it is asked to clear.** Measured: a daemon
  that restarts lists an interrupted transfer as ``paused``, and only
  ``cancel_transfer`` clears it and its version (D.11a, D.14h, D.14i'). Its
  listing names no asset, only the files it reads (``src_paths``), so a
  ``paused`` or ``failed`` transfer of one of the files about to be sent is
  cancelled before the upload (Q20). Any other is left alone.

**Nothing the SDK or the daemon says is shown as it came.** Its messages may
quote a sign-in, a refresh token among it, which nimbus does not know and so
cannot look for by value. What is shown of a message has every run of
``SECRET_RUN_CHARS`` or more characters without white space taken out first
(``said_by_daemon``), and only then goes through ``config.shown``. A code is
shown only where it is a short word of the shape the daemon's codes have. Of
``auth_status()`` nimbus shows the server, as an origin, and the user's ID
where it is a UUID, and nothing else; its email is never read.
"""

from __future__ import annotations

import importlib
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import SECRET_RUN_CHARS, dataerai_server, shown
from .dataerai_signin import _Outcome, named_origin, origin, sign_in_command
from .dataerai_signin import bounded as _bounded

#: The importable name of Dataerai's SDK, and the distribution of its daemon.
SDK_PACKAGE = "dataerai"
DAEMON_DISTRIBUTION = "dataerai-cli"

#: The command the SDK starts as the daemon, where none is running.
DAEMON_COMMAND = "dataerai"

#: The longest nimbus waits for one answer of the daemon (connecting, whom it is
#: signed in as, its transfers, a cancel). AC-0001-96 (f): an attach whose
#: daemon does not say whom it is signed in as moves on within 60 s.
CALL_TIMEOUT_S = 30.0

#: How often a running upload's transfer is looked at. With ``CALL_TIMEOUT_S``,
#: a daemon that stops answering is found within 40 s of its last answer
#: (AC-0001-97 (e): within 60 s).
POLL_S = 10.0

#: An upload that finishes no part for this long is cancelled (AC-0001-97
#: (d)). The daemon sends 64 MiB parts by default (measured, D.14a): 600 s
#: for one is a link of about 110 kB/s, past which a run's deposit is better
#: failed and redone than held.
NO_PART_S = 600.0

#: How long the client is given to close, once nimbus is done with it.
CLOSE_TIMEOUT_S = 5.0

#: The daemon's code of a sign-in it does not hold (measured, D.15e), and of a
#: quota with no room (D.15f).
REAUTH_CODE = "ERR_AUTH_REAUTH_REQUIRED"
QUOTA_CODE = "ERR_QUOTA_EXCEEDED"

#: The transfer states the daemon lists for a transfer that ended well, or was
#: cancelled (measured, D.11b, D.13c).
_ENDED = frozenset({"complete", "completed", "cancelled"})

#: The states of a transfer nimbus may cancel before an upload: what a
#: restarted daemon makes of an interrupted one, and one that failed (Q20).
_STUCK = frozenset({"paused", "failed"})

#: The most of the daemon's message shown in one failure.
MAX_SAID_CHARS = 300

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_LONG_RUN_RE = re.compile(r"[^ ]{%d,}" % SECRET_RUN_CHARS)
_MAX_TRANSFERS = 10000


class DaemonFailed(RuntimeError):
    """The daemon took the upload and did not finish it. Its text is nimbus's own, safe to show.

    ``code`` is the daemon's code, where it gave one nimbus shows.
    """

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


def _sdk() -> Any:
    """Dataerai's SDK, imported now. Raises ``ImportError`` without the extra."""
    return importlib.import_module(SDK_PACKAGE)


# --- what may be shown of what the daemon says ------------------------------------


def said_by_daemon(text: object, limit: int = MAX_SAID_CHARS) -> str:
    """At most ``limit`` characters of a message of the SDK or the daemon, safe to show.

    A message may quote a secret nimbus does not know, the SDK's refresh
    token above all, so it cannot be searched for by value. So every run of
    ``SECRET_RUN_CHARS`` or more characters with no space between is taken
    out, after every character but a plain space that does not print is
    dropped: an escape sequence, U+200B, a line break, a tab. A secret split
    by one of those is joined again first, and taken out whole; only a plain
    space parts it. Words of a sentence are shorter than that; an address,
    an ID or a token is not, and is not needed to say what went wrong.
    """
    raw = text if isinstance(text, str) else ""
    kept = "".join(ch for ch in raw if ch == " " or ch.isprintable())
    kept = _LONG_RUN_RE.sub("[…]", kept)
    return shown(" ".join(kept.split(" ")).strip(), limit)


def code_of(exc: BaseException) -> str | None:
    """The daemon's ``code`` of ``exc``, where it is one nimbus shows: a word of the daemon's shape.

    Its codes are words joined by ``_``, as ``ERR_SERVER_ERROR`` and
    ``storage_error`` (measured, D.15). A code with a part as long as a
    secret's run is not shown.
    """
    code = getattr(exc, "code", None)
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        return None
    if any(len(part) >= SECRET_RUN_CHARS for part in code.split("_")):
        return None
    return code


# --- one call, bounded --------------------------------------------------------------


def bounded(call: Callable[[], Any], seconds: float) -> _Outcome:
    """``call()`` in a thread of its own, waited for ``seconds`` at most (``dataerai_signin.bounded``).

    Measured, a call of the SDK that waits on a daemon that died is not woken
    (D.14j). A thread left blocked is a daemon thread: it holds nothing of
    nimbus's and does not keep the process alive.
    """
    return _bounded(call, seconds, name="nimbus-dataerai-daemon")


# --- whether the daemon can be used -------------------------------------------------


@dataclass
class Reached:
    """The outcome of ``reach``: a daemon to use, or why not (``None`` where there is no extra)."""

    daemon: Daemon | None = None
    why_not: str | None = None


def reach(host: str, user_id: Callable[[], str], *, personal: Any = None) -> Reached:
    """Dataerai's daemon, where it can be used for ``host`` as the user ``user_id()`` gives.

    The SDK not importable is no daemon and no reason: that control PC has
    not installed the extra (Q18). Every other reason is a text for a
    warning, in nimbus's words.

    **With personal sign-in the daemon is the person's own** (``personal``,
    a ``dataerai_personal.Person``): the client is told the socket in their
    store (``socket_path``), never the OS account's shared one, where a
    daemon the last person left running may listen. **nimbus starts that
    daemon itself** (``personal.start_daemon``), as a process given the
    person's environment outright, and records it in their store; the SDK's
    client is made with ``auto_start=False``, so the SDK starts nothing: a
    daemon it started would get this process's environment, which is the OS
    account's, and nimbus never makes its own environment a person's (a
    call given up on would be left holding it). ``user_id`` then gives the
    account the registry binds them to, so a daemon signed in as anyone
    else, on any socket, is refused before a file is handed over. A daemon
    nimbus started is ended when the client is closed.
    """
    try:
        sdk = _sdk()
    except ImportError:
        return Reached()
    except Exception as exc:  # noqa: BLE001 - an SDK that will not load is reported
        return Reached(why_not=f"Dataerai's SDK could not be loaded ({type(exc).__name__})")
    client_type = getattr(sdk, "DataeraiClient", None)
    if not callable(client_type):
        return Reached(why_not="Dataerai's SDK has no DataeraiClient, which nimbus drives the "
                               "daemon with; the dataerai extra may be of another version")

    binary = shutil.which(DAEMON_COMMAND)
    started = None
    if personal is not None:
        begun = personal.start_daemon(binary)
        if begun.why_not is not None:
            return Reached(why_not=(
                f"Dataerai's daemon could not be started for {personal.username} "
                f"({begun.why_not}). It is the `{DAEMON_COMMAND}` command of "
                f"{DAEMON_DISTRIBUTION}, which the dataerai extra installs (pip install "
                "'nimbus[dataerai]'); it needs its own sign-in on this PC, "
                f"{_sign_in_with(host, personal)}"))
        started = begun.process

    def stop_started() -> None:
        if started is not None:
            personal.stop_daemon(started)

    # A client that is made only after nimbus stopped waiting for it is one
    # nobody holds: it would keep its connection, and a daemon it started,
    # for the life of the process. So whichever side learns last that it was
    # given up closes it: the thread that made it, or this one.
    lock = threading.Lock()
    state: dict[str, Any] = {"given_up": False, "client": None}

    def make() -> Any:
        if personal is not None:
            # The daemon is there already, started by nimbus with the
            # person's environment; the SDK is told to start none.
            client = client_type(socket_path=personal.socket_path, auto_start=False)
        else:
            client = client_type(binary_path=binary) if binary else client_type()
        with lock:
            if not state["given_up"]:
                state["client"] = client
                return client
        Daemon(sdk, client).close()
        return None

    made = bounded(make, CALL_TIMEOUT_S)
    if not made.answered:
        with lock:
            state["given_up"] = True
            late = state["client"]
        if late is not None:
            Daemon(sdk, late).close()
    if not made.answered or made.error is not None:
        stop_started()
        how = (f"it gave no answer within {CALL_TIMEOUT_S:.0f} s" if not made.answered
               else type(made.error).__name__)
        return Reached(why_not=(
            f"Dataerai's daemon could not be started or reached ({how}). It is the "
            f"`{DAEMON_COMMAND}` command of {DAEMON_DISTRIBUTION}, which the dataerai extra "
            "installs (pip install 'nimbus[dataerai]'); it needs its own sign-in on this PC, "
            f"{_sign_in_with(host, personal)}"))
    daemon = Daemon(sdk, made.value, personal=personal, started=started)
    why = daemon.signed_in_as(host, user_id)
    if why is not None:
        daemon.close()
        return Reached(why_not=why)
    return Reached(daemon=daemon)


def _sign_in_with(host: str, personal: Any) -> str:
    """The command that signs the daemon's user in, quoted: Dataerai's, or with personal sign-in nimbus's.

    With personal sign-in a person who ran Dataerai's command themselves
    would sign in to the OS account's store, which nimbus then does not
    read; they are told ``nimbus login``, and what it runs of Dataerai's.
    """
    if personal is None:
        return f"`{sign_in_command(host)}`"
    return (f"`nimbus login username={personal.username} walltime=4h "
            f"project={personal.project.name}` (which runs Dataerai's own "
            f"`{sign_in_command(host)}` into that person's own store)")


class Daemon:
    """A client of Dataerai's daemon that was shown to be signed in as nimbus's user, on nimbus's host."""

    def __init__(self, sdk: Any, client: Any, *, personal: Any = None, started: Any = None):
        self._sdk = sdk
        self._client = client
        self._personal = personal
        #: The daemon's process, where nimbus started it for ``personal``.
        self._started = started

    def close(self) -> None:
        """Close the client, waiting a moment at most. The SDK stops a daemon it started (D.9e).

        A daemon nimbus started itself, for a person, is ended here and seen
        to be gone, and its socket and record are removed from their store.
        """
        close = getattr(self._client, "close", None)
        if callable(close):
            bounded(close, CLOSE_TIMEOUT_S)
        started, self._started = self._started, None
        if started is not None and self._personal is not None:
            self._personal.stop_daemon(started)

    def signed_in_as(self, host: str, user_id: Callable[[], str]) -> str | None:
        """``None`` where the daemon is signed in to ``host`` as the user ``user_id()``; else why not."""
        personal = self._personal
        asked = bounded(self._client.auth_status, CALL_TIMEOUT_S)
        if not asked.answered:
            return (f"Dataerai's daemon did not answer, within {CALL_TIMEOUT_S:.0f} s, whom it "
                    "is signed in as")
        if asked.error is not None:
            code = code_of(asked.error)
            if code is not None and code.startswith("ERR_AUTH"):
                return (f"Dataerai's daemon is not signed in ({code}): its sign-in is missing, "
                        f"expired or revoked. Sign in on this PC with {_sign_in_with(host, personal)}; the "
                        "daemon uses its own sign-in, never nimbus's token")
            return (f"Dataerai's daemon could not say whom it is signed in as "
                    f"({code or type(asked.error).__name__}). Sign in on this PC with "
                    f"{_sign_in_with(host, personal)}")
        status = asked.value
        server = getattr(status, "server_url", None)
        configured = dataerai_server(host)
        want = (configured.scheme, configured.hostname.lower(), configured.port)
        if not isinstance(server, str) or origin(server) != want:
            said = named_origin(server) or "a server it does not name as an origin"
            return (f"Dataerai's daemon is signed in to another server: {said}, where "
                    f"NIMBUS_CATALOG_HOST is {shown(host, 200)}. Sign it in to this host with "
                    f"{_sign_in_with(host, personal)}")
        theirs = getattr(status, "user_id", None)
        failure: str | None = None
        ours = ""
        try:
            ours = user_id()
        except Exception as exc:  # noqa: BLE001 - a daemon not shown to be ours is not used
            failure = shown(str(exc), 300)
        if failure is not None:
            return (f"the user of nimbus's token could not be read, so the daemon's user "
                    f"cannot be shown to be it: {failure}")
        if not (isinstance(theirs, str) and _UUID_RE.fullmatch(theirs)):
            return ("Dataerai's daemon is signed in as a user it does not name by an ID nimbus "
                    "can read, so it cannot be shown to be the user of nimbus's token")
        if theirs.lower() != ours.lower():
            return (f"Dataerai's daemon is signed in as another user ({theirs.lower()}) than "
                    f"the user of nimbus's token ({shown(ours, 40)}); an upload by it would be "
                    f"another user's. Sign it in as this user with {_sign_in_with(host, personal)}")
        return None

    # --- the daemon's transfers ---------------------------------------------------

    def _transfers(self) -> _Outcome:
        """The daemon's transfers, each a mapping, or what it said instead."""
        listed = bounded(self._client.list_transfers, CALL_TIMEOUT_S)
        if listed.answered and listed.error is None:
            value = listed.value
            if not isinstance(value, (list, tuple)) or len(value) > _MAX_TRANSFERS:
                listed.error = ValueError("not a list of transfers")
            else:
                listed.value = [_transfer_fields(t) for t in value]
        return listed

    def _cancel(self, transfer_id: str) -> str | None:
        """Cancel one transfer; ``None`` where it is cancelled, or gone; else why not."""
        asked = bounded(lambda: self._client.cancel_transfer(transfer_id), CALL_TIMEOUT_S)
        if not asked.answered:
            return f"the daemon gave no answer within {CALL_TIMEOUT_S:.0f} s"
        if asked.error is not None:
            code = code_of(asked.error)
            if code == "ERR_TRANSFER_NOT_FOUND":
                return None
            return code or type(asked.error).__name__
        return None

    def clear_stuck(self, paths: list[str]) -> tuple[set[str], str | None]:
        """Cancel each ``paused`` or ``failed`` transfer that reads one of ``paths`` (Q20).

        Returns the IDs of every transfer the daemon held before the upload,
        so the upload's own can be told from them, and why the daemon cannot
        be used, where it cannot: before the upload is asked for, that sends
        the file another way.
        """
        listed = self._transfers()
        if not listed.answered:
            return set(), (f"Dataerai's daemon did not list its transfers within "
                           f"{CALL_TIMEOUT_S:.0f} s")
        if listed.error is not None:
            return set(), (f"Dataerai's daemon did not list its transfers "
                           f"({code_of(listed.error) or type(listed.error).__name__})")
        held = {t["transfer_id"] for t in listed.value if t["transfer_id"]}
        for transfer in listed.value:
            if (transfer["status"] in _STUCK and transfer["transfer_id"]
                    and _reads_any(transfer, paths)):
                refused = self._cancel(transfer["transfer_id"])
                if refused is not None:
                    return held, (f"Dataerai's daemon holds a {transfer['status']} transfer of "
                                  f"this file, and it could not be cancelled ({refused}); "
                                  "nimbus does not upload beside it")
        return held, None

    # --- the upload ---------------------------------------------------------------

    def upload(self, asset_id: str, paths: list[str], held: set[str]) -> str:
        """Give the daemon ``paths`` for a new version of ``asset_id``'s content, watch it, and return that version's ID.

        ``held`` are the transfers the daemon listed before, which are not
        this upload's. Raises ``DaemonFailed`` where the daemon refuses, stalls
        or stops answering; a transfer of this upload that is left unfinished
        is cancelled where the daemon still answers.
        """
        state = {"last_part": time.monotonic(), "transfer": None, "bytes": -1}
        lock = threading.Lock()

        def on_progress(event: Any) -> None:
            with lock:
                state["last_part"] = time.monotonic()
                found = _field(event, "transfer_id")
                if isinstance(found, str) and found and state["transfer"] is None:
                    state["transfer"] = found

        done = threading.Event()
        box = _Outcome(answered=False)

        def run() -> None:
            try:
                box.value = self._client.update_content(asset_id, list(paths),
                                                        on_progress=on_progress)
            except BaseException as exc:  # noqa: BLE001 - judged below
                box.error = exc
            finally:
                done.set()

        threading.Thread(target=run, name="nimbus-dataerai-upload", daemon=True).start()
        while not done.wait(POLL_S):
            listed = self._transfers()
            if done.is_set():
                break
            if not listed.answered:
                raise DaemonFailed(
                    f"Dataerai's daemon stopped answering during the upload: it gave no "
                    f"answer within {CALL_TIMEOUT_S:.0f} s when asked how the upload stands. "
                    "nimbus did not send the file another way, since bytes may have moved; "
                    "the daemon's transfer may be left paused, and is cancelled at the next "
                    "attach of this file where the daemon lists it so")
            with lock:
                if listed.error is None:
                    mine = self._mine(listed.value, paths, held, state["transfer"])
                    if mine is not None:
                        state["transfer"] = mine["transfer_id"]
                        done_bytes = mine["bytes_done"]
                        if isinstance(done_bytes, int) and done_bytes > state["bytes"]:
                            if state["bytes"] >= 0:
                                state["last_part"] = time.monotonic()
                            state["bytes"] = done_bytes
                quiet = time.monotonic() - state["last_part"]
                transfer = state["transfer"]
            if quiet >= NO_PART_S:
                note = self._end(transfer, paths, held)
                raise DaemonFailed(
                    f"Dataerai's daemon finished no part of the upload for {NO_PART_S:.0f} s, "
                    f"so nimbus cancelled it{note}. nimbus did not send the file another "
                    "way; attach it again")
        if box.error is not None:
            note = self._end(None, paths, held)
            raise self._refusal(box.error, note)
        return _content_id(box.value)

    def _mine(self, transfers: list[dict[str, Any]], paths: list[str], held: set[str],
              known: str | None) -> dict[str, Any] | None:
        """This upload's transfer among ``transfers``: the one known, or a new one that reads these files."""
        for transfer in transfers:
            if known is not None and transfer["transfer_id"] == known:
                return transfer
        if known is not None:
            return None
        new = [t for t in transfers if t["transfer_id"] and t["transfer_id"] not in held
               and _reads_any(t, paths)]
        return new[0] if len(new) == 1 else None

    def _end(self, transfer: str | None, paths: list[str], held: set[str]) -> str:
        """Cancel this upload's transfer where it is unfinished; a note for the failure where that could not be done."""
        listed = self._transfers()
        if not listed.answered or listed.error is not None:
            if transfer is None:
                return ("; whether the daemon left a transfer unfinished could not be read "
                        "from it")
            refused = self._cancel(transfer)
            return "" if refused is None else f" (the cancel was not done: {refused})"
        ids = {transfer} if transfer is not None else {
            t["transfer_id"] for t in listed.value
            if t["transfer_id"] and t["transfer_id"] not in held and _reads_any(t, paths)}
        notes = []
        for t in listed.value:
            if t["transfer_id"] in ids and t["status"] not in _ENDED:
                refused = self._cancel(t["transfer_id"])
                if refused is not None:
                    notes.append(refused)
        return f" (the cancel was not done: {notes[0]})" if notes else ""

    def _refusal(self, exc: BaseException, note: str) -> DaemonFailed:
        """The daemon's refusal of the upload, said for what it is."""
        code = code_of(exc)
        message = getattr(exc, "message", None)
        text = message if isinstance(message, str) else (str(exc) if code else "")
        said = said_by_daemon(text)
        gave = f"{code or type(exc).__name__}" + (f": {said}" if said else "")
        if code == QUOTA_CODE:
            why = ("The project's storage quota in Dataerai has no room for it; an "
                   "administrator must free or grant quota")
        elif re.search(r"\b403\b", text) or code == "ERR_PERMISSION_DENIED":
            why = ("The daemon's user may not upload content to this record: the collection "
                   "role that lets a user make records does not let them upload to one; an "
                   "administrator must grant it")
        elif code == "storage_error":
            why = ("The storage refused the file or could not be reached from this PC; the "
                   "daemon also refuses a storage endpoint over plain http")
        else:
            why = "The daemon did not finish the upload"
        return DaemonFailed(
            f"Dataerai's daemon refused the upload ({gave}). {why}. nimbus did not send the "
            f"file another way, since bytes may have moved{note}.", code=code)


def _field(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _transfer_fields(item: Any) -> dict[str, Any]:
    """The measured fields of one listed transfer (D.11b), each of the type nimbus reads, else empty."""
    tid = _field(item, "transfer_id")
    status = _field(item, "status")
    done = _field(item, "bytes_done")
    sources = _field(item, "src_paths")
    return {
        "transfer_id": tid if isinstance(tid, str) and 0 < len(tid) <= 128 else "",
        "status": status if isinstance(status, str) else "",
        "bytes_done": done if isinstance(done, int) and not isinstance(done, bool) else None,
        "src_paths": [p for p in sources if isinstance(p, str)][:_MAX_TRANSFERS]
        if isinstance(sources, (list, tuple)) else [],
    }


def _same_file(a: str, b: str) -> bool:
    if os.path.abspath(a) == os.path.abspath(b):
        return True
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except (OSError, ValueError):
        return False


def _reads_any(transfer: dict[str, Any], paths: list[str]) -> bool:
    return any(_same_file(src, path) for src in transfer["src_paths"] for path in paths)


def _content_id(answer: Any) -> str:
    """The content version the daemon says it made, a UUID in lower case."""
    found = _field(answer, "content_id")
    if not (isinstance(found, str) and _UUID_RE.fullmatch(found)):
        raise DaemonFailed(
            "Dataerai's daemon said the upload finished and named no content version nimbus "
            "can read (a UUID), so the upload cannot be checked against the record's "
            "content. nimbus records nothing of it; attach it again")
    return found.lower()
