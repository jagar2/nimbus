"""Personal sign-in: each person deposits into Dataerai as themselves, into the project they picked.

A control PC is one shared OS account. Without this module every deposit goes
with one credential for the PC (``NIMBUS_CATALOG_PAT``, or the account's one
``dataerai auth login``) into one project for the PC, so Dataerai cannot tell
who deposited, one person's access cannot be withdrawn alone, and two projects
cannot share a PC. The developer decided on 2026-12-10 (D15, D16, D17) that,
where a site turns it on (``NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1``):

* **each person signs in to Dataerai as themselves at ``nimbus login``**, into
  a store of their own, and is signed out at ``nimbus logout`` or when the
  booking ends (D15);
* **the project is picked for the session from the site's list**
  (``config.read_dataerai_projects``), and a run's manifest records it (D16);
* **each nimbus user is bound to one Dataerai account**, by its ID, the first
  time they sign in, and a sign-in that is another account's is refused,
  naming both, with nothing sent (D17).

Off, none of this module is imported.

**nimbus runs no sign-in of its own (D10).** It runs Dataerai's:
``dataerai auth login --server <origin>`` (``sign_in``), and
``dataerai auth logout`` (``sign_out``). It never opens, copies, logs or
stores a credential file. The token of a request is asked of Dataerai's SDK,
as it always was (``dataerai_signin``), named to ``config.remember_secret``
the moment it is had, and held for one operation.

**A store of one's own is a folder Dataerai's tools are pointed at**
(``Store``): ``~/.nimbus/dataerai/<username>/``, given to them as
``XDG_CONFIG_HOME``, so the sign-in is the file
``<store>/dataerai/credentials`` (measured: second live report of 2026-12-08,
D.4b, D.4c). Every folder of it is made 0700 and, before each use, shown to
be a real folder of this OS user's that nobody else can enter, under
ancestors nobody else can write; Dataerai's daemon refuses a store whose
ancestors are group- or other-writable (measured, D.9.0), and nimbus refuses
it first, saying which. The username is nimbus's normalised one, a single
path component of lower-case letters, digits, hyphens and underscores, so it
cannot name anything outside the stores' root.

**Nothing earlier in the SDK's order can win.** Measured, the SDK takes an
explicit argument, then ``DATAERAI_TOKEN``, then ``DATAERAI_CREDENTIALS_JSON``,
then the OS keyring, then the file (D.5f to D.5h, D.20); the command and the
daemon take ``DATAERAI_CREDENTIALS_JSON``, the keyring, then the file. A
keyring is one for the OS account, which is to say shared, so it must not be
used. Whatever of Dataerai's runs for a person runs **in a process of its
own, given ``Store.child_env`` outright** (``env=``): every ``DATAERAI_*``
variable removed but the one that allows plain HTTP, ``XDG_CONFIG_HOME`` the
store, and the keyring out of reach, for the command and the daemon by a
session-bus address that names a socket inside the store that is never made
(measured 2026-12-10 with the binary of gamma 7f2045424af: with the bus
unreachable ``auth login`` and ``auth status`` use the file, and ``auth
logout`` removes it), and for the SDK by Python's null keyring. Before the
token is asked for, the SDK is asked where its credentials file is
(``credentials_path()``), and that must be the store's.

**This process's own environment is never changed.** The SDK reads the
environment of the process it is imported into, and until 2026-12-10 nimbus
swapped ``os.environ`` for the person's while it asked. A call of the SDK
that never answers is given up on, though, and a thread given up on inside
such a swap held it for ever, or woke later and read, or refreshed, the OS
account's own sign-in. So the SDK is asked in a child process
(``_sdk_child``) that has the person's environment from its first instruction
and is killed, with its whole process group, when its time is up; the
daemon is started by nimbus itself with that environment
(``start_daemon``), never left to the SDK to start from this process's; and
one lock a store (``_store_lock``) lets one such child at a time ask for a
token, so two never refresh one sign-in at once (measured: a refresh token
used twice revokes every token of that sign-in, D.8d to D.8g).

**Every token is shown to be the bound account's before it is used for
anything else** (``PersonTokens``): the first request of each token is
``GET /api/me/``, and an ID that is not the one the registry binds the
person to ends there, with the store signed out. So a deposit is checked at
the deposit, not only at the login.

**An ended session's credential is never used.** Whatever asks for a
person's token reads the session first; one whose walltime has passed is
signed out of its store there and then, before anything else is done.

**Measured only on Linux.** macOS keeps the sign-in in the Keychain and
Windows in the Credential Manager, both one for the OS account, and neither
honours ``XDG_CONFIG_HOME`` (Dataerai's own documentation of where a client
keeps a sign-in). On any other system personal sign-in is refused.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...metadata import operator
from ..config import (
    DATAERAI_PERSONAL_SIGN_IN_ENV_VAR,
    DATAERAI_PROJECTS_FILE_ENV_VAR,
    PAT_ENV_VAR,
    SDK_CREDENTIAL_ENV_VARS,
    CatalogConfig,
    CatalogConfigError,
    DataeraiProject,
    dataerai_server,
    read_dataerai_projects,
    remember_secret,
    shown,
)
from . import dataerai_signin as signin
from .dataerai_signin import (
    SDK_CALL_TIMEOUT_S,
    SDK_EXTRA,
    SignInError,
    named_origin,
    origin,
    origin_text,
    sign_in_command,
)

#: The folder under ``~/.nimbus`` that holds each person's store.
STORES_DIRNAME = "dataerai"

#: Dataerai's command, as ``dataerai-cli`` installs it.
COMMAND = "dataerai"

#: How a person may sign in at ``nimbus login``: Dataerai's device flow (a
#: code to enter in a browser, on any device), or a personal access token of
#: their own read from nimbus's standard input.
SIGN_IN_METHODS = ("device", "pat")

#: How long Dataerai's sign-in is given, by its own ``--timeout`` and, a
#: little longer, by nimbus: the device flow waits on a person and a browser.
DEVICE_TIMEOUT_S = 300
PAT_TIMEOUT_S = 60

#: How long Dataerai's sign-out is given. Measured, it speaks to no server.
SIGN_OUT_TIMEOUT_S = 30.0

#: How long a daemon left listening on a person's socket is given to stop.
DAEMON_STOP_TIMEOUT_S = 5.0

#: The ``DATAERAI_*`` variables Dataerai's tools keep in a person's
#: environment: the one that lets them reach an instance on plain HTTP, which
#: nimbus itself takes only on this machine.
_KEPT_VARIABLES = frozenset({"DATAERAI_ALLOW_INSECURE_HTTP"})

#: A Unix socket's path may hold 107 bytes; a store deeper than this cannot
#: hold the daemon's.
_MAX_SOCKET_PATH = 100

#: How long a daemon nimbus starts for a person is given to listen: the
#: SDK's own ``start_timeout_s``.
DAEMON_START_TIMEOUT_S = 10.0

#: How long a sign-out waits for another nimbus that is asking the person's
#: SDK for a token, before it removes the sign-in all the same.
SIGN_OUT_LOCK_WAIT_S = 5.0

#: The systemd user unit that signs a person out when their booking ends
#: (``sign_out_unit`` adds which home it is for), and how long after the
#: booking's end it runs: the session must have ended by nimbus's own clock
#: when it looks.
SIGN_OUT_UNIT = "nimbus-dataerai-sign-out"
SIGN_OUT_AFTER_S = 5
SCHEDULER_TIMEOUT_S = 15.0

#: The file under ``~/.nimbus/dataerai`` whose lock says a login is under way
#: on this PC (``login_lock``), and how long each side waits for the other:
#: a login for a sign-out that is being made (bounded: one store after
#: another); the sign-out scheduled for a booking's end for a login, as long
#: as Dataerai's own device flow may take, since nobody waits on that job;
#: and every other sign-out nimbus makes unasked, a moment.
LOGIN_LOCK_NAME = ".login.lock"
LOGIN_LOCK_WAIT_S = 120.0
EXPIRED_LOCK_WAIT_S = DEVICE_TIMEOUT_S + 60.0
UNASKED_LOCK_WAIT_S = 2.0


class PersonalSignInError(SignInError):
    """A person's own sign-in could not be used, and nothing was sent.

    A ``SignInError``, so whatever reports a missing token reports this. The
    message says what the person runs to fix it.
    """


# --- the host, as bindings and messages name it ---------------------------------------


def host_origin(host: str) -> str:
    """``host`` as an origin, ``https://server[:port]``: what a binding and a manifest name it by."""
    server = dataerai_server(host)
    return origin_text(server.scheme, server.hostname.lower(), server.port)


def login_command(username: str = "<you>", project: str = "<project>") -> str:
    """What a person types to sign in, in nimbus's words."""
    return f"nimbus login username={username} walltime=4h project={project}"


def _how_to_log_in(host: str, username: str = "<you>", project: str = "<project>") -> str:
    """The sentence that ends every refusal: the command, and what it runs of Dataerai's."""
    return (f"Log in with `{login_command(username, project)}`, which signs you in to "
            f"Dataerai as yourself with Dataerai's own `{sign_in_command(host)}`, into a "
            "store of your own on this PC")


# --- the store -----------------------------------------------------------------------


def stores_root() -> Path:
    """``~/.nimbus/dataerai``: beside the session, so what moves one moves the other."""
    return operator.SESSION_PATH.parent / STORES_DIRNAME


@dataclass(frozen=True)
class Store:
    """One person's Dataerai sign-in store. Made or verified by ``store_for``; never built by hand."""

    username: str
    #: The folder given to Dataerai's tools as ``XDG_CONFIG_HOME``.
    path: Path

    @property
    def credentials(self) -> Path:
        """The file Dataerai's tools keep the sign-in in (measured, D.4b). nimbus never opens it."""
        return self.path / "dataerai" / "credentials"

    @property
    def socket_path(self) -> Path:
        """Where this person's daemon listens: inside the store, never the account's shared socket."""
        return self.path / "daemon.sock"

    @property
    def pid_path(self) -> Path:
        """Where nimbus records the daemon it started for this person: its PID and when it began."""
        return self.path / "daemon.pid"

    @property
    def lock_path(self) -> Path:
        """The file whose lock lets one process at a time ask the SDK for this person's token."""
        return self.path / "sdk.lock"

    def child_env(self) -> dict[str, str]:
        """The environment one of Dataerai's tools is run in for this person.

        This process's, with every ``DATAERAI_*`` variable and
        ``NIMBUS_CATALOG_PAT`` taken out (a credential of the whole PC must
        not reach it, nor a server other than the one it is told),
        ``XDG_CONFIG_HOME`` the store, and no keyring: the session bus is
        named as a socket in the store that does not exist, and Python's
        keyring library is told to use its null backend. **Given to a child
        process as its ``env``; this process's own environment is never made
        this.**
        """
        env = {k: v for k, v in os.environ.items()
               if not (k.startswith("DATAERAI_") and k not in _KEPT_VARIABLES)
               and k != PAT_ENV_VAR}
        env["XDG_CONFIG_HOME"] = str(self.path)
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={self.path / 'no-keyring-bus'}"
        env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
        return env

    def daemon_env(self) -> dict[str, str]:
        """``child_env`` for this person's daemon: with the socket it listens on, as the SDK names it."""
        return {**self.child_env(), "DATAERAI_SOCKET": str(self.socket_path)}


# --- a process of Dataerai's, run for a person -------------------------------------------


#: What stands between nimbus and one of Dataerai's tools for a moment: it
#: asks the kernel to end this process when nimbus ends (``PR_SET_PDEATHSIG``
#: with ``SIGKILL``, which a program keeps when it becomes another), sees
#: that nimbus is still there, and then becomes the tool. So a nimbus that is
#: killed outright, where no ``finally`` runs, leaves no sign-in under way
#: that could write a credential after nobody is there to sign it out. Run
#: by this Python with ``-I -S``: nothing of a person's environment or
#: folder is imported by it. Where the kernel cannot be asked, the tool is
#: run all the same; whatever started it still ends it.
_DIE_WITH_NIMBUS = (
    "import os, sys\n"
    "try:\n"
    "    import ctypes\n"
    "    ctypes.CDLL(None).prctl(1, 9, 0, 0, 0)\n"
    "except Exception:\n"
    "    pass\n"
    "if os.getppid() != int(sys.argv[1]):\n"
    "    os._exit(1)\n"
    "try:\n"
    "    os.execv(sys.argv[2], sys.argv[2:])\n"
    "except OSError:\n"
    "    os._exit(127)\n"
)


def _spawn(argv: list[str], env: dict[str, str], cwd: Path, **pipes: Any) -> subprocess.Popen:
    """Start one of Dataerai's tools for a person: its environment given outright, in a group of its own.

    ``argv[0]`` is a whole path. Where it is this Python (a helper of
    nimbus's own), the caller starts it isolated (``-I``) and in a folder
    that is not the person's store. A session and process group of its own, so
    the whole of it (a helper it starts, a browser opener) is ended together
    by ``_end``, and a Ctrl-C at the terminal reaches nimbus alone, which
    then ends it; and it dies with nimbus (``_DIE_WITH_NIMBUS``). Status 127
    is a tool that could not be run.
    """
    return subprocess.Popen(  # Dataerai's own tool, arguments nimbus made
        [sys.executable, "-I", "-S", "-c", _DIE_WITH_NIMBUS, str(os.getpid()), *argv],
        env=env, cwd=str(cwd), start_new_session=True, **pipes)


def _end(child: subprocess.Popen, grace: float = 0.0) -> None:
    """End ``child`` and its whole process group, and wait for it. Raises nothing.

    ``SIGTERM`` first where ``grace`` is given, then ``SIGKILL``. Its group
    is its PID (``_spawn`` starts it in a session of its own); once it has
    been waited for, nothing is signalled, since the number may be another
    process's by then.
    """
    def signalled(sig: int) -> None:
        if child.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(child.pid, sig)

    if grace > 0:
        signalled(signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            child.wait(timeout=grace)
    signalled(signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        child.wait(timeout=10.0)
    for pipe in (child.stdin, child.stdout, child.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError, ValueError):
                pipe.close()


@contextlib.contextmanager
def ended_when_told() -> Iterator[None]:
    """Within the block, being told to end (``SIGTERM``) or losing the terminal (``SIGHUP``) is a ``KeyboardInterrupt``.

    Left to their default those two end the process at once, and no
    ``finally`` runs: a tool started for a person would be ended by the
    kernel alone (``_DIE_WITH_NIMBUS``) and whatever it had started left
    running. As an exception they unwind like Ctrl-C, so whoever started a
    tool ends its whole group. Only in the main thread, only where nothing
    else has claimed the signal, and put back as the block is left.

    **Told once, and the rest wait until the block is left**: the first of
    Ctrl-C, ``SIGTERM`` and ``SIGHUP`` is the one ``KeyboardInterrupt`` of
    the block, and any that follows does nothing. What answers the first
    (the sign-out of the sign-in just made, which whoever catches it makes
    inside the block) is then not cut short by a second, and there is no
    moment between the two at which a signal has its default again.
    Ctrl-C is taken for that reason, where it is Python's own.
    """
    claimed: dict[int, Any] = {}
    heard: list[int] = []

    def told(signum: int, frame: Any) -> None:
        if not heard:
            heard.append(signum)
            raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with contextlib.suppress(OSError, ValueError):
                if signal.getsignal(sig) in (signal.SIG_DFL, signal.default_int_handler):
                    claimed[sig] = signal.signal(sig, told)
    try:
        yield
    finally:
        for sig, before in claimed.items():
            with contextlib.suppress(OSError, ValueError):
                signal.signal(sig, before)


def sign_out_whatever_is_told(username: str) -> SignedOut:
    """``sign_out`` that being told to end cannot cut short: Ctrl-C, ``SIGTERM`` and ``SIGHUP`` wait for it.

    For the one place a sign-out is itself the answer to being told to end
    (a login that is interrupted): a second Ctrl-C, or the terminal closing
    after ``SIGTERM``, would otherwise end the sign-out half way and leave
    the sign-in it was removing. The three are taken by a handler that does
    nothing, for as long as the sign-out runs (it is bounded), and put back
    after; a handler and not ``SIG_IGN``, which Dataerai's own sign-out
    would inherit. Only in the main thread. ``SIGKILL`` cannot be waited
    out: what is left then is removed by the next nimbus command.
    """
    before: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with contextlib.suppress(OSError, ValueError):
                before[sig] = signal.signal(sig, lambda signum, frame: None)
    try:
        return sign_out(username)
    finally:
        for sig, handler in before.items():
            with contextlib.suppress(OSError, ValueError, TypeError):
                signal.signal(sig, handler)


#: How many blocks of this process hold the login lock (``login_lock``), and
#: the open file it is held on; both changed under ``_login_lock_guard``.
_login_lock_depth = 0
_login_lock_descriptor: int | None = None
_login_lock_guard = threading.Lock()


@contextlib.contextmanager
def login_lock(wait: float, *, create: bool = False) -> Iterator[bool]:
    """Hold this PC's "a login is under way" lock for the block; ``False``, nothing held, where another process holds it.

    An exclusive ``flock`` on ``LOGIN_LOCK_NAME`` in the stores' folder.
    **A login holds it from before it signs anybody out until its session
    is started, or it is refused and its own sign-in removed again**; and
    every sign-out nimbus makes unasked, of a sign-in "no live session is
    using", is made under it, with the session read again once it is held
    (``sign_out_expired``, ``end_expired_session``, ``sign_out_others``).
    Between a login's sign-in and the start of its session the sign-in it
    has just made belongs to no live session, and without the lock the
    sign-out scheduled for the booking before (or any command that finds
    that booking ended) removed it.

    Waits ``wait`` seconds for another process and then yields ``False``;
    the caller decides what that means (a login is refused; a sign-out is
    left to the login under way, which has signed everybody else out
    itself). A lock is the kernel's and ends with the process that holds
    it, however it ends, so a login that dies leaves none. Asked for again
    by the process that holds it already (a login's own sign-outs), it is
    simply held. ``True`` with nothing held where there is no stores folder
    (and ``create`` is not given: nothing is signed in then), the file
    system has no locks, or there is no ``fcntl``: as it was before there
    was a lock.
    """
    global _login_lock_depth, _login_lock_descriptor
    with _login_lock_guard:
        again = _login_lock_depth > 0
        if again:
            _login_lock_depth += 1
    descriptor: int | None = None
    if not again:
        free = True
        try:
            import fcntl

            if create:
                _make_private(stores_root().parent, [stores_root()])
            descriptor = os.open(stores_root() / LOGIN_LOCK_NAME,
                                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            deadline = time.monotonic() + max(0.0, float(wait))
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        free = False
                        break
                    time.sleep(0.05)
        except (OSError, ImportError):
            if descriptor is not None:
                os.close(descriptor)
                descriptor = None
        if not free:
            if descriptor is not None:
                os.close(descriptor)
            yield False
            return
        with _login_lock_guard:
            if _login_lock_depth == 0:
                _login_lock_descriptor, descriptor = descriptor, None
            _login_lock_depth += 1
        if descriptor is not None:
            # Another thread of this process took it meanwhile on a file of
            # its own (a file system that lets both): one is enough.
            os.close(descriptor)
    try:
        yield True
    finally:
        with _login_lock_guard:
            _login_lock_depth -= 1
            closing = None
            if _login_lock_depth == 0:
                closing, _login_lock_descriptor = _login_lock_descriptor, None
        if closing is not None:
            os.close(closing)


def _refuse_unless_measured() -> None:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise PersonalSignInError(
            f"{DATAERAI_PERSONAL_SIGN_IN_ENV_VAR} is 1, and personal sign-in is measured "
            "on Linux only: there Dataerai's tools keep a sign-in in a file nimbus can "
            "give each person their own of. On this system they keep it in the OS "
            "account's keychain, which everyone at this PC shares. Nothing was sent.")


def _fault_of_private_dir(path: Path) -> str | None:
    """Why ``path`` is not a folder only this OS user can enter; ``None`` where it is one."""
    try:
        found = os.lstat(path)
    except OSError as exc:
        return f"it could not be read ({type(exc).__name__})"
    if stat.S_ISLNK(found.st_mode):
        return "it is a symbolic link"
    if not stat.S_ISDIR(found.st_mode):
        return "it is not a folder"
    if found.st_uid != os.getuid():
        return "it belongs to another OS user"
    if found.st_mode & 0o077:
        return (f"its mode is {stat.S_IMODE(found.st_mode):04o}, which lets the group or "
                "others in (chmod 700 it)")
    return None


def _fault_of_ancestors(path: Path) -> str | None:
    """Why a folder above ``path`` lets someone else replace what is under it; ``None`` where none does.

    Dataerai's daemon's own rule (measured and read, D.9.0): each ancestor
    belongs to this user or to root, and is not writable by the group or by
    others unless it is sticky, as ``/tmp`` is.
    """
    real = Path(os.path.realpath(path))
    for ancestor in real.parents:
        try:
            found = os.stat(ancestor)
        except OSError as exc:
            return f"{ancestor} could not be read ({type(exc).__name__})"
        if found.st_uid not in (0, os.getuid()):
            return f"{ancestor} belongs to another OS user"
        if found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX:
            return (f"{ancestor} is writable by its group or by others (mode "
                    f"{stat.S_IMODE(found.st_mode):04o}; chmod go-w it)")
    return None


def _store_path(username: str) -> tuple[str, Path]:
    """The normalised username and its store's path; refuses a name that is not one path component."""
    name: str | None = None
    try:
        name = operator.normalise_username(username)
    except (ValueError, TypeError, AttributeError):
        name = None
    if (name is None or not name.isascii() or len(name) > 64
            or not all(ch.isalnum() or ch in "-_" for ch in name)):
        raise PersonalSignInError(
            "the session's username is not one nimbus takes (lower-case letters, "
            "digits, hyphens and underscores), so it names no sign-in store. "
            "Nothing was sent.")
    return name, stores_root() / name


def store_for(username: str, *, create: bool = False) -> Store:
    """``username``'s store, shown to be private; made 0700 first where ``create``.

    Raises ``PersonalSignInError``, naming the folder and the fault, for a
    store, or a folder of it, that is a symbolic link, is another OS user's,
    or lets the group or others in; and for a folder above it that someone
    else can write. A store that does not exist is refused too unless
    ``create``: there is then no sign-in in it.
    """
    _refuse_unless_measured()
    name, path = _store_path(username)
    home = stores_root().parent
    chain = [stores_root(), path, path / "dataerai"]
    if create:
        _make_private(home, chain)
    for folder in chain:
        if not create and not os.path.lexists(folder):
            raise PersonalSignInError(
                f"{name!r} has no Dataerai sign-in on this PC. "
                f"{_how_to_log_in_bare(name)}. Nothing was sent.")
        fault = _fault_of_private_dir(folder)
        if fault is not None:
            raise PersonalSignInError(
                f"the Dataerai sign-in store of {name!r} is not private: {folder}: "
                f"{fault}. nimbus keeps a person's sign-in only in a folder nobody "
                "else can enter. Nothing was sent.")
    fault = _fault_of_ancestors(stores_root())
    if fault is not None:
        raise PersonalSignInError(
            f"the Dataerai sign-in store of {name!r} lies under a folder someone "
            f"else could replace it through: {fault}. Dataerai's own daemon refuses "
            "such a store too. Nothing was sent.")
    store = Store(username=name, path=path)
    if len(os.fsencode(str(store.socket_path))) > _MAX_SOCKET_PATH:
        raise PersonalSignInError(
            f"the Dataerai sign-in store of {name!r} is at a path too long to hold "
            f"the daemon's socket ({store.path}). Nothing was sent.")
    return store


def _make_private(home: Path, chain: list[Path]) -> None:
    """Make nimbus's own folder ``home`` and each folder of ``chain`` beneath it, 0700 where it makes one."""
    made_home = False
    if not home.exists():
        home.mkdir(parents=True, exist_ok=True)
        made_home = True
    if made_home:
        os.chmod(home, 0o700)
    else:
        # nimbus's own folder, made earlier under a permissive umask:
        # nobody else needs to write to it, and Dataerai's daemon would
        # refuse a store beneath one others can write.
        with contextlib.suppress(OSError):
            found = os.lstat(home)
            if (stat.S_ISDIR(found.st_mode) and found.st_uid == os.getuid()
                    and found.st_mode & 0o022):
                os.chmod(home, stat.S_IMODE(found.st_mode) & ~0o022)
    for folder in chain:
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            continue
        os.chmod(folder, 0o700)


def _how_to_log_in_bare(username: str) -> str:
    return (f"Log in with `{login_command(username)}`, which runs Dataerai's own "
            "sign-in into a store of your own")


def _fault_of_credential(store: Store) -> str | None:
    """Why the store's sign-in file is not one to use; ``None`` where it is. The file is not opened."""
    try:
        found = os.lstat(store.credentials)
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        return f"it could not be read ({type(exc).__name__})"
    if stat.S_ISLNK(found.st_mode) or not stat.S_ISREG(found.st_mode):
        return "it is not a regular file"
    if found.st_uid != os.getuid():
        return "it belongs to another OS user"
    if found.st_mode & 0o077:
        return f"its mode is {stat.S_IMODE(found.st_mode):04o}, which lets the group or others read it"
    return None


def holds_sign_in(username: str) -> bool:
    """Whether a sign-in file lies in ``username``'s store, private or not. Raises nothing."""
    try:
        _, path = _store_path(username)
    except PersonalSignInError:
        return False
    return os.path.lexists(path / "dataerai" / "credentials")


def holds_anything(username: str) -> bool:
    """Whether anything of a sign-in lies in ``username``'s store: the file, or what a daemon left.

    A sign-in file, a file a refresh left half written beside it, a daemon's
    socket or the record of a daemon nimbus started: a daemon holds the
    sign-in in its memory whether or not the file is still there, so a store
    with only a socket in it is not a store with nothing to sign out.
    Raises nothing.
    """
    try:
        _, path = _store_path(username)
    except PersonalSignInError:
        return False
    if os.path.lexists(path / "daemon.sock") or os.path.lexists(path / "daemon.pid"):
        return True
    try:
        return any(n == "credentials" or n.startswith(".credentials.")
                   for n in os.listdir(path / "dataerai"))
    except OSError:
        return os.path.lexists(path / "dataerai" / "credentials")


def stored_usernames() -> list[str]:
    """The names of the stores on this PC, sorted. Raises nothing."""
    try:
        return sorted(entry.name for entry in os.scandir(stores_root())
                      if entry.is_dir(follow_symlinks=False))
    except OSError:
        return []


# --- Dataerai's own sign-in and sign-out -----------------------------------------------


def _command() -> str:
    """Dataerai's command on this PC, or a refusal that says how to install it."""
    found = shutil.which(COMMAND)
    if not found:
        raise PersonalSignInError(
            f"Dataerai's command `{COMMAND}` is not installed on this PC, and nimbus "
            "signs a person in with it and no other way: pip install "
            f"'nimbus[{SDK_EXTRA}]'. Nothing was sent.")
    return found


def sign_in_argv(host: str, method: str) -> list[str]:
    """Dataerai's sign-in as it is run: ``sign_in_command(host)``, and the flag of ``method``.

    Made from ``sign_in_command`` itself, so the command a message tells a
    person and the one nimbus runs cannot come to differ.
    """
    if method not in SIGN_IN_METHODS:
        raise ValueError(f"no sign-in method {method!r}")
    argv = shlex.split(sign_in_command(host))
    if argv[:3] != [COMMAND, "auth", "login"] or len(argv) != 5 or argv[3] != "--server":
        raise PersonalSignInError(
            "NIMBUS_CATALOG_HOST is not an address Dataerai's sign-in can be given. "
            "Nothing was sent.")
    seconds = DEVICE_TIMEOUT_S if method == "device" else PAT_TIMEOUT_S
    flag = "--device" if method == "device" else "--pat-stdin"
    return [*argv, flag, "--timeout", f"{seconds}s"]


def sign_in(store: Store, host: str, method: str, *, pat: str | None = None,
            say: Any = print) -> None:
    """Run Dataerai's own sign-in for ``host`` into ``store``. Raises where it did not sign in.

    ``device``: what the command prints (an address and a code to enter
    there) is passed on a line at a time, through ``config.shown``.
    ``pat``: the token is written to the command's standard input and
    nowhere else, never an argument and never a variable (measured, D.4a:
    ``--pat-stdin``); the command validates it against the instance itself
    (D.4h). Bounded by the command's own ``--timeout`` and, a little past
    it, by nimbus, which then ends it.
    """
    argv = sign_in_argv(host, method)
    argv[0] = _command()
    limit = (DEVICE_TIMEOUT_S if method == "device" else PAT_TIMEOUT_S) + 30.0
    if method == "pat":
        if not pat:
            raise PersonalSignInError("no personal access token was given. Nothing was sent.")
        remember_secret(pat)
    failure: str | None = None
    code: int | None = None
    try:
        child = _spawn(
            argv, store.child_env(), store.path,
            stdin=subprocess.PIPE if method == "pat" else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace")
    except OSError as exc:
        child = None
        failure = f"it could not be started ({type(exc).__name__})"
    if child is not None:
        lines: list[str] = []

        def relay() -> None:
            assert child.stdout is not None
            with contextlib.suppress(OSError, ValueError):
                for line in child.stdout:
                    text = shown(line.rstrip("\r\n"), 500)
                    lines.append(text)
                    if method == "device" and text:
                        say(f"  {text}")

        reader = threading.Thread(target=relay, name="nimbus-dataerai-sign-in", daemon=True)
        reader.start()
        # However this block is left (its time is up, Ctrl-C, nimbus told
        # to end), the command and everything it started is ended and
        # waited for before anything else is done: a sign-in still under
        # way could otherwise write a credential after the store was
        # signed out, with no session it belongs to.
        try:
            with ended_when_told():
                if method == "pat":
                    assert child.stdin is not None
                    try:
                        child.stdin.write(pat or "")
                        child.stdin.close()
                    except OSError:
                        pass
                code = child.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            failure = f"it did not end within {limit:.0f} s, and was stopped"
        finally:
            reader.join(timeout=5.0 if child.poll() is not None else 0.0)
            _end(child)
        if failure is None and code != 0:
            said = signin_said(lines)
            failure = f"it ended with status {code}" + (f": {said}" if said else "")
    if failure is not None:
        raise PersonalSignInError(
            f"Dataerai's sign-in (`{sign_in_command(host)}`) did not sign "
            f"{store.username!r} in: {failure}. No session was started.")


def signin_said(lines: list[str]) -> str:
    """The last thing Dataerai's command said, as it may be shown: at most 300 characters."""
    from .dataerai_daemon import said_by_daemon

    for line in reversed(lines):
        if line.strip():
            return said_by_daemon(line)
    return ""


@dataclass
class SignedOut:
    """What ``sign_out`` did for one person."""

    username: str
    #: Whether a sign-in lay in the store when it was asked.
    held: bool = False
    #: Dataerai's own ``auth logout``: ``"ran"``, ``"failed"``, ``"not installed"``,
    #: ``"no answer"`` or ``"not run"``.
    command: str = "not run"
    #: Whether no sign-in lies in the store now.
    removed: bool = True
    #: The person's daemon: ``"none"`` (none was found), ``"stopped"`` (its
    #: process was ended and seen to be gone), ``"stale"`` (a socket or a
    #: record with no process behind it, removed) or ``"left"`` (a process
    #: nimbus could not end, which still holds the sign-in in its memory).
    daemon: str = "none"
    #: The daemon's process, where one was found.
    daemon_pid: int | None = None
    #: Why the store could not be cleared, where it could not.
    fault: str | None = None

    @property
    def clean(self) -> bool:
        """Whether nothing of the person's sign-in is left on this PC: no file, and no daemon holding it."""
        return self.removed and self.daemon != "left"

    def _daemon_said(self) -> str:
        pid = f" (PID {self.daemon_pid})" if self.daemon_pid is not None else ""
        return {
            "none": "",
            "stopped": f" A Dataerai daemon left running for them{pid} was stopped, and is "
                       "gone.",
            "stale": " A Dataerai daemon had left its socket in their store with no process "
                     "behind it; it was removed.",
            "left": f" A Dataerai daemon of theirs{pid} is STILL RUNNING and holds their "
                    "sign-in in its memory: nimbus could not stop it. Stop it by hand"
                    + (f" (kill {self.daemon_pid})." if self.daemon_pid is not None else "."),
        }[self.daemon]

    def said(self) -> str:
        """One sentence or two for a person: what was done, and what is still there, each said for what it is."""
        if not self.held and self.fault is None and self.daemon == "none":
            return f"{self.username}: no Dataerai sign-in was stored on this PC."
        if not self.removed:
            return (f"{self.username}: the Dataerai sign-in could NOT be removed from this PC "
                    f"({self.fault or 'it is still there'}). It is still in "
                    f"{stores_root() / self.username}: remove that folder by hand."
                    + self._daemon_said())
        if not self.held:
            return (f"{self.username}: no Dataerai sign-in file was stored on this PC."
                    + self._daemon_said())
        how = {
            "ran": "Dataerai's own sign-out (`dataerai auth logout`) ran",
            "failed": "Dataerai's own sign-out (`dataerai auth logout`) reported a failure, "
                      "and nimbus removed the stored sign-in itself",
            "not installed": "Dataerai's command is not installed, so nimbus removed the "
                             "stored sign-in itself",
            "no answer": "Dataerai's own sign-out gave no answer in time, so nimbus removed "
                         "the stored sign-in itself",
            "not run": "nimbus removed the stored sign-in itself",
        }[self.command]
        return (f"{self.username}: signed out of Dataerai on this PC: {how}; the sign-in is "
                "gone from this PC. It was not revoked on the server: Dataerai's sign-out "
                "removes the stored sign-in only, so a token copied elsewhere works until it "
                "expires or is revoked in Dataerai's web app (Settings, Security)."
                + self._daemon_said())


def sign_out(username: str) -> SignedOut:
    """Sign ``username`` out of Dataerai on this PC: their daemon, Dataerai's own sign-out, then the file itself.

    **The stored sign-in is removed whatever else fails**: without the
    command, with the instance unreachable, with the command's failing
    (measured 2026-12-10: where no keyring can be reached ``auth logout``
    removes the file and still ends with status 1). Measured the same day,
    and as Dataerai's documentation says: ``auth logout`` speaks to no
    server and revokes nothing there. So ``removed`` is what nimbus checks
    by looking, and what ``said`` reports.

    **A daemon of the person's is ended first, and seen to be gone**
    (``_stop_daemon``): it holds the sign-in in its memory, so a store with
    no file and a daemon still running is not signed out. That is done
    whether or not a sign-in file is there and whether or not the store
    passes for private, and what could not be ended is said (``daemon ==
    "left"``, and ``clean`` is then false).

    The store's lock is taken for the removal where it is free within
    ``SIGN_OUT_LOCK_WAIT_S``, so another nimbus is not refreshing the
    sign-in while it is removed; where it is not free the sign-in is removed
    all the same. Raises nothing: a sign-out is asked for in places that
    must go on.
    """
    done = SignedOut(username=str(username))
    try:
        name, path = _store_path(username)
    except PersonalSignInError:
        done.fault = "the username names no store"
        return done
    done.username = name
    credentials = path / "dataerai" / "credentials"
    done.held = os.path.lexists(credentials)
    if not os.path.lexists(path):
        return done
    # Nothing is removed through a link: each folder on the way is a real one.
    for folder in (stores_root(), path):
        try:
            found = os.lstat(folder)
        except OSError:
            return done
        if not stat.S_ISDIR(found.st_mode):
            done.removed = not done.held
            done.fault = f"{folder} is not a folder (it may be a link)"
            return done
    store: Store | None = None
    try:
        store = store_for(name)
    except (PersonalSignInError, OSError):
        store = None
    done.daemon, done.daemon_pid = _stop_daemon(path)
    with _store_lock(path, time.monotonic() + SIGN_OUT_LOCK_WAIT_S):
        if done.held and store is not None:
            done.command = _run_sign_out(store)
        done.removed, fault = _remove_credentials(path / "dataerai")
    if fault is not None:
        done.fault = fault
    return done


def _run_sign_out(store: Store) -> str:
    """Dataerai's ``auth logout`` for ``store``; how it went, in ``SignedOut.command``'s words."""
    binary = shutil.which(COMMAND)
    if not binary:
        return "not installed"
    try:
        child = _spawn([binary, "auth", "logout"], store.child_env(), store.path,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except OSError:
        return "failed"
    try:
        code = child.wait(timeout=SIGN_OUT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "no answer"
    finally:
        _end(child)
    return "ran" if code == 0 else "failed"


def _remove_credentials(folder: Path) -> tuple[bool, str | None]:
    """Remove the sign-in file, and what a refresh may have left beside it; whether none is left."""
    fault: str | None = None
    try:
        if os.path.lexists(folder) and not stat.S_ISDIR(os.lstat(folder).st_mode):
            return False, f"{folder} is not a folder (it may be a link)"
        names = [n for n in os.listdir(folder)
                 if n == "credentials" or n.startswith(".credentials.")]
    except FileNotFoundError:
        return True, None
    except OSError as exc:
        return False, f"{folder} could not be read ({type(exc).__name__})"
    for name in names:
        try:
            os.unlink(folder / name)
        except FileNotFoundError:
            pass
        except OSError as exc:
            fault = f"{folder / name} could not be removed ({type(exc).__name__})"
    return not os.path.lexists(folder / "credentials"), fault


# --- the person's daemon: started by nimbus, recorded, and ended at sign-out -------------------


def _process_began(pid: int) -> str | None:
    """When the process ``pid`` began, as the kernel counts it; ``None`` where it does not run.

    Field 22 of ``/proc/<pid>/stat``, which with the PID names one process
    and no later one that was given the same number. A process that has
    ended and not yet been waited for (state ``Z``) does not run.
    """
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            fields = handle.read().rpartition(b")")[2].split()
    except OSError:
        return None
    if len(fields) < 20 or fields[0] == b"Z":
        return None
    return fields[19].decode("ascii", "replace")


def _recorded_daemon(store_path: Path) -> int | None:
    """The daemon nimbus recorded for this store, where that very process still runs as this OS user."""
    try:
        record = json.loads((store_path / "daemon.pid").read_text(encoding="utf-8"))
        pid, began = int(record["pid"]), str(record["began"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if pid <= 1 or pid == os.getpid() or _process_began(pid) != began:
        return None
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return None
    except OSError:
        return None
    return pid


def _listening_daemon(store_path: Path) -> int | None:
    """The process listening on the store's socket, asked of the kernel (``SO_PEERCRED``); ``None`` where none is.

    For a daemon nimbus has no record of. Only a process of this OS user's
    is named.
    """
    path = store_path / "daemon.sock"
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            return None
    except OSError:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as asked:
            asked.settimeout(1.0)
            asked.connect(str(path))
            pid, uid, _ = struct.unpack("3i", asked.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    except (OSError, struct.error, AttributeError):
        return None
    if pid <= 1 or pid == os.getpid() or uid != os.getuid():
        return None
    return pid


def live_daemon(store_path: Path) -> int | None:
    """The PID of the daemon serving this store, by nimbus's record or else by who listens; ``None`` where none runs."""
    return _recorded_daemon(store_path) or _listening_daemon(store_path)


def _ended(pid: int, began: str | None, within: float) -> bool:
    """Whether the process ``pid`` that began at ``began`` is gone by ``within`` seconds from now."""
    deadline = time.monotonic() + within
    while True:
        now = _process_began(pid)
        if now is None or (began is not None and now != began):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _stop_daemon(store_path: Path) -> tuple[str, int | None]:
    """End the daemon of this store and see that it is gone; how it went, and its PID where one ran.

    The process is the one nimbus recorded when it started it
    (``daemon.pid``: the PID, and when that process began, so a number
    since given to another process is never signalled), or else the one the
    kernel says listens on the store's socket. It is sent ``SIGTERM``,
    given ``DAEMON_STOP_TIMEOUT_S``, then ``SIGKILL``, and **reported
    stopped only once it no longer runs**. The socket and the record are
    removed. ``"none"`` where there was neither, ``"stale"`` where they
    were there with no process behind them, ``"left"`` where a process
    could not be ended.
    """
    socket_path, record = store_path / "daemon.sock", store_path / "daemon.pid"
    if not os.path.lexists(socket_path) and not os.path.lexists(record):
        return "none", None
    outcome, found = "stale", None
    for _ in range(4):  # a daemon recorded, and another that listens: each in its turn
        pid = live_daemon(store_path)
        if pid is None:
            break
        found = pid
        began = _process_began(pid)
        gone = began is None
        for sig, wait in ((signal.SIGTERM, DAEMON_STOP_TIMEOUT_S), (signal.SIGKILL, 2.0)):
            if gone:
                break
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                gone = True
                break
            except OSError:
                break
            gone = _ended(pid, began, wait)
        if not gone:
            return "left", pid
        outcome = "stopped"
    for left, is_kind in ((socket_path, stat.S_ISSOCK), (record, stat.S_ISREG)):
        try:
            if is_kind(os.lstat(left).st_mode):
                os.unlink(left)
        except OSError:
            pass
    return outcome, found


@dataclass
class StartedDaemon:
    """What ``start_daemon`` gives: the process nimbus started, or ``None`` with one already running, or why not."""

    process: subprocess.Popen | None = None
    why_not: str | None = None


def start_daemon(store: Store, binary: str | None) -> StartedDaemon:
    """See that a daemon of ``store``'s person listens on their socket, starting one where none does.

    **nimbus starts it itself, with the person's environment given
    outright** (``Store.daemon_env``): as Dataerai's SDK starts one (read in
    ``dataerai-sdk`` 0.3.1, ``_daemon.spawn_daemon``: the command with
    ``--socket <path>`` and ``DATAERAI_SOCKET``), but never from this
    process's environment, which is the OS account's and may hold its
    credentials; the SDK's client is then made with ``auto_start=False``, so
    it starts nothing. The PID, and when that process began, is recorded in
    the store (``daemon.pid``), so a sign-out can end that very process.

    A daemon already running for the store (recorded, or listening) is
    left to serve: the caller still asks it whom it is signed in as. A
    socket or record with no process behind it is cleared first. The daemon
    is started in a group of its own and dies with nimbus
    (``_DIE_WITH_NIMBUS``); whoever started it ends it (``stop_started``).
    """
    if live_daemon(store.path) is not None:
        return StartedDaemon()
    _stop_daemon(store.path)  # clears a socket or a record nothing stands behind
    if not binary:
        return StartedDaemon(why_not=f"the `{COMMAND}` command is not installed")
    try:
        process = _spawn([binary, "--socket", str(store.socket_path)], store.daemon_env(),
                         store.path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError as exc:
        return StartedDaemon(why_not=f"it could not be started ({type(exc).__name__})")
    why: str | None = None
    try:
        _write_private(store.pid_path, json.dumps(
            {"pid": process.pid, "began": _process_began(process.pid) or ""}))
        deadline = time.monotonic() + DAEMON_START_TIMEOUT_S
        while not os.path.lexists(store.socket_path):
            code = process.poll()
            if code is not None:
                why = f"it ended as it was started (status {code})"
                break
            if time.monotonic() >= deadline:
                why = f"it did not listen within {DAEMON_START_TIMEOUT_S:.0f} s"
                break
            time.sleep(0.05)
    except OSError as exc:
        why = f"it could not be recorded in the store ({type(exc).__name__})"
    if why is not None:
        stop_started(store, process)
        return StartedDaemon(why_not=why)
    return StartedDaemon(process=process)


def stop_started(store: Store, process: subprocess.Popen) -> None:
    """End a daemon ``start_daemon`` started, and remove its socket and its record. Raises nothing."""
    _end(process, grace=DAEMON_STOP_TIMEOUT_S)
    try:
        record = json.loads(store.pid_path.read_text(encoding="utf-8"))
        ours = int(record["pid"]) == process.pid
    except (OSError, ValueError, TypeError, KeyError):
        ours = False
    if ours:
        for left in (store.socket_path, store.pid_path):
            with contextlib.suppress(OSError):
                os.unlink(left)


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` as ``path``, a file of this user's alone, replacing whatever is there."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


# --- who is signed out, and when ---------------------------------------------------------------


def sign_out_others(keep: str | None) -> list[SignedOut]:
    """Sign out every store on this PC but ``keep``'s that holds anything of a sign-in. What was done, for each.

    A store with no sign-in file and a daemon's socket in it is signed out
    too (``holds_anything``): the daemon holds the sign-in. **None is
    signed out while a login is under way in another process**
    (``login_lock``): that login has signed out everybody but its own
    person already, and what is left is the sign-in it is making.
    """
    done = []
    with login_lock(UNASKED_LOCK_WAIT_S) as free:
        if free:
            for name in stored_usernames():
                if name != keep and holds_anything(name):
                    done.append(sign_out(name))
    return done


def end_expired_session(wait: float | None = None) -> SignedOut | None:
    """Where the session's walltime has passed, sign its person out of their store.

    Called before anything that would use the session, so an ended
    booking's sign-in is never used. ``None`` where there is no session, it
    is live, or its store holds nothing of a sign-in already; and where a
    login is under way in another process (``login_lock``), which has
    signed the ended session's person out itself, or is signing that very
    person in again.

    **The session is read first, with no lock, and that is all that is
    done where there is nothing to sign out**: this is called as every run
    begins, and until 2026-12-10 it took the lock before it looked, so
    every run waited ``UNASKED_LOCK_WAIT_S`` while anyone was logging in.
    Only for an ended session whose store holds something is the lock
    taken, waited for ``wait`` seconds (``UNASKED_LOCK_WAIT_S`` where none
    is given; ``0`` from a run, which never waits: what is not signed out
    here is signed out by the login under way, or by the next command),
    and the session read again once it is held: one a login started
    meanwhile is live, and is left alone.
    """
    def ended() -> str | None:
        session = operator.read_session()
        if session is None or not session.get("expired"):
            return None
        username = session.get("username")
        if not isinstance(username, str) or not holds_anything(username):
            return None
        return username

    if ended() is None:
        return None
    with login_lock(UNASKED_LOCK_WAIT_S if wait is None else wait) as free:
        if not free:
            return None
        username = ended()
        return sign_out(username) if username is not None else None


def sign_out_expired(wait: float | None = None) -> list[SignedOut] | None:
    """Sign out every store on this PC that no live session is using. What was done, for each.

    What the job scheduled for a booking's end runs (``nimbus logout
    --expired``), and safe to run at any time by anyone: the store of a
    session that is still live is left alone, whoever's it is, so a job
    that fires after its booking was extended, or after another person
    logged in, signs out only what has really ended.

    **And never the sign-in of a login that is under way**, which belongs
    to no session yet: the whole of it is done under ``login_lock``, waited
    for ``wait`` seconds (``EXPIRED_LOCK_WAIT_S`` where none is given: as
    long as a sign-in may take, since a login that dies lets go of the lock
    at once and what it left is then signed out here), with the session
    read once the lock is held. ``None``, with nothing done, where a login
    still holds it then: that login signed out everyone but its own person
    before it signed them in, and it either starts their session, which
    schedules this again, or signs them out itself.
    """
    with login_lock(EXPIRED_LOCK_WAIT_S if wait is None else wait) as free:
        if not free:
            return None
        session = operator.read_session()
        keep: str | None = None
        if session is not None and not session.get("expired"):
            username = session.get("username")
            if isinstance(username, str):
                with contextlib.suppress(PersonalSignInError):
                    keep = _store_path(username)[0]
        return sign_out_others(keep)


def _scheduler(command: str) -> str | None:
    return shutil.which(command)


def _run_scheduler(argv: list[str]) -> int | None:
    """One command of systemd's, bounded and with nothing of it shown; its status, or ``None`` where it gave none."""
    try:
        return subprocess.run(  # systemd's own command, arguments nimbus made
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=SCHEDULER_TIMEOUT_S, check=False).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


def _import_path() -> list[str]:
    """This process's import path, as a helper interpreter is given it: whole paths, and none a person's state.

    A helper (the child that asks Dataerai's SDK, the job that signs out at
    a booking's end) is started isolated (``-I``) and must find what this
    process finds, the SDK and nimbus itself, so it is given this list
    outright. Left out of it: the folder nimbus happened to be started in,
    where Python put it first (``""``, or that folder by name: ``python -c``
    and ``python -m``), since what a helper imports must not depend on where
    a person stood, or stands later; nimbus's own folder of state itself
    (``~/.nimbus``, where the session lies); and anything inside the
    stores (``~/.nimbus/dataerai``), which Dataerai's tools write to by
    design. Any other folder under ``~/.nimbus`` stays: until 2026-12-10
    all of them were left out, so a virtual environment installed there
    lost its site-packages and every sign-in said the SDK was missing.
    """
    state = os.path.realpath(stores_root().parent)
    stores = os.path.realpath(stores_root())
    here = os.path.realpath(os.getcwd())
    found: list[str] = []
    for index, entry in enumerate(sys.path):
        if not isinstance(entry, str):
            continue
        real = os.path.realpath(entry) if entry else here
        if index == 0 and real == here:
            continue
        if real in (state, stores) or real.startswith(stores + os.sep):
            continue
        whole = os.path.abspath(entry)
        if whole not in found:
            found.append(whole)
    # nimbus itself, by the folder this very module was loaded from, last:
    # found by an import hook in this process (an editable install in the
    # user's site folder), it would be on no path a helper is given.
    own = str(Path(__file__).resolve().parents[3])
    if own not in found:
        found.append(own)
    return found


#: What the scheduled job runs (``python -I -c``): the import path it is
#: given, as so many arguments after their count, then nimbus's own command
#: line with the rest. No ``-m``, which would put the unit's working folder
#: (the account's home, by systemd's default) first on the path, where a
#: file named ``nimbus.py`` would be run in the package's stead.
#: One line, of letters, digits and plain punctuation: it is an argument of a
#: systemd unit, where a line break, ``$`` or ``%`` may mean something.
_RUN_NIMBUS = (
    "import sys; n = int(sys.argv[1]); sys.path[:] = sys.argv[2:2 + n]; "
    "sys.argv[1:] = sys.argv[2 + n:]; from nimbus.tools.__main__ import main; "
    "sys.exit(main())"
)


def expiry_command() -> list[str]:
    """What the scheduled job runs: nimbus's own sign-out of whatever has ended, by this Python.

    Isolated (``-I``: no ``PYTHON*`` variable, no user site, and neither the
    working folder nor a script's on the path), with the import path this
    process has (``_import_path``), so it runs the nimbus that scheduled it
    wherever systemd starts it.
    """
    path = _import_path()
    return [sys.executable, "-I", "-c", _RUN_NIMBUS, str(len(path)), *path,
            "logout", "--expired"]


def sign_out_unit() -> str:
    """The name of the systemd user unit that signs out at a booking's end, for this home.

    ``SIGN_OUT_UNIT`` and ten hexadecimal digits of the SHA-256 of the home
    folder's real path. One OS account has one systemd and may run nimbus
    with more than one home (``HOME`` set apart for a second instrument, or
    for a test): under one fixed name the login of one would take back and
    replace the sign-out scheduled for the other.
    """
    home = os.path.realpath(os.path.expanduser("~"))
    return f"{SIGN_OUT_UNIT}-{hashlib.sha256(os.fsencode(home)).hexdigest()[:10]}"


def schedule_argv(seconds: float) -> list[str]:
    """``systemd-run`` as nimbus runs it to sign a person out ``seconds`` from now, less the program's own path.

    A transient timer of the OS account's own systemd (``--user``), named
    ``sign_out_unit()`` so there is one at a time for a home and a new
    login replaces it; it runs ``expiry_command`` once, ``SIGN_OUT_AFTER_S``
    after the booking's end, in the root folder (``WorkingDirectory=/``:
    not the account's home, which is where anyone at the PC keeps files),
    and is forgotten whether that succeeds or not (``--collect``). The job
    is given this process's ``HOME`` and ``PATH``, which is all it needs to
    find the session, the stores and Dataerai's command; no credential and
    no ``NIMBUS_*`` variable is passed.

    **The timer counts time the PC is running** (``--on-active``,
    systemd's monotonic clock, which stands still while a PC is
    suspended): on a PC that sleeps through the booking's end the job runs
    that much later after it wakes. Until it has run the sign-in is still
    on the PC and still not used: the first nimbus command after the
    booking's end signs out before anything else, as it does where no
    timer could be scheduled.
    """
    after = max(1, int(seconds) + SIGN_OUT_AFTER_S)
    argv = ["systemd-run", "--user", "--quiet", "--collect", f"--unit={sign_out_unit()}",
            f"--on-active={after}s", "--timer-property=AccuracySec=1s",
            "--property=WorkingDirectory=/",
            "--description=nimbus: sign out of Dataerai at the booking's end"]
    for name in ("HOME", "PATH"):
        if os.environ.get(name):
            argv.append(f"--setenv={name}={os.environ[name]}")
    return [*argv, "--", *expiry_command()]


def cancel_scheduled_sign_out() -> None:
    """Take back the sign-out scheduled for a booking's end, where one is. Raises nothing.

    The timer, and then the job itself where it is running: a job that has
    fired may still be waiting for a login to finish (``sign_out_expired``),
    and while its service exists no timer of the same name can be scheduled.
    The timer first, so it cannot start the job after the job was stopped.
    """
    systemctl = _scheduler("systemctl")
    if systemctl:
        unit = sign_out_unit()
        for kind in ("timer", "service"):
            _run_scheduler([systemctl, "--user", "--quiet", "stop", f"{unit}.{kind}"])


def schedule_sign_out(seconds: float) -> str | None:
    """Schedule the sign-out for the booking's end, ``seconds`` from now; ``None``, or why it is not scheduled.

    D15 says a person is signed out when the booking ends, and nimbus is
    not running then: so the OS account's own systemd is asked to run
    nimbus's sign-out of whatever has ended (``schedule_argv``). One
    already scheduled is taken back first, so a login that extends a
    booking moves the sign-out to the new end. Where there is no
    ``systemd-run``, or the account has no systemd of its own to ask (no
    user session), the reason is returned for the login to say, and the
    sign-out is what it was before: made by the next nimbus command after
    the booking's end.
    """
    program = _scheduler("systemd-run")
    if not program:
        return "this PC has no systemd-run to schedule it with"
    cancel_scheduled_sign_out()
    argv = schedule_argv(seconds)
    code = _run_scheduler([program, *argv[1:]])
    if code != 0:
        return ("the OS account's systemd did not take the job (systemd-run --user "
                + ("gave no answer" if code is None else f"ended with status {code}")
                + "; it needs a systemd user session)")
    return None


# --- the token of a store, and whose it is ----------------------------------------------


#: What the child that asks Dataerai's SDK runs (``python -I -B -c``, in the
#: root folder). Isolated, so nothing is imported from the folder it runs in,
#: from a ``PYTHON*`` variable or from the user's site folder, and the
#: standard library it imports first is Python's own; then it is given this
#: process's import path (``_import_path``), so it finds the SDK this process
#: would, and never a file in the person's store, which Dataerai's tools
#: write to. Its
#: environment is the person's from its first instruction; and it answers one
#: JSON line for each word it is sent on its standard input (``where``,
#: ``server``, ``token``). Whatever the SDK prints goes nowhere: the answers
#: are written to a copy of standard output made before the SDK is imported.
#: Of a failure only the exception's type is said, never its words.
_SDK_CHILD = r"""
import json, os, sys
sys.path[:] = json.loads(sys.argv[1])
answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
os.dup2(os.open(os.devnull, os.O_WRONLY), 1)


def say(**answer):
    answers.write(json.dumps(answer) + "\n")
    answers.flush()


try:
    try:
        import keyring
        from keyring.backends import null
    except ImportError:
        keyring = None
    if keyring is not None:
        keyring.set_keyring(null.Keyring())
        if not isinstance(keyring.get_keyring(), null.Keyring):
            raise RuntimeError("it kept another backend")
except Exception as exc:
    say(ready=False, keyring=type(exc).__name__)
    sys.exit(0)
try:
    import importlib
    rest = importlib.import_module("dataerai.rest")
except ImportError:
    say(ready=False, missing=True)
    sys.exit(0)
except Exception as exc:
    say(ready=False, error=type(exc).__name__)
    sys.exit(0)
calls = {"where": getattr(rest, "credentials_path", None),
         "server": getattr(rest, "resolve_server_url", None),
         "token": getattr(rest, "resolve_token", None)}
say(ready=True, says_where=callable(calls["where"]))
for line in sys.stdin:
    call = calls.get(line.strip())
    if not callable(call):
        say(error="AttributeError")
        continue
    try:
        value = call()
    except BaseException as exc:
        say(error=type(exc).__name__)
        continue
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    say(value=value if isinstance(value, str) else None)
"""

#: The longest answer of the child that is read: a token is some hundreds of
#: characters, a path fewer.
_MAX_SDK_ANSWER_BYTES = 65536


class _NoAnswer(Exception):
    """The child that asks the SDK gave no answer in the time it had, or ended without one."""


class _SdkChild:
    """A child process in which Dataerai's SDK is asked for one person's sign-in.

    ``with _sdk_child(store) as sdk``: the child is started with
    ``store.child_env()`` as its environment, isolated (``-I -B``) and in
    the root folder, never the store (until 2026-12-10 it ran ``python -c``
    in the store, where Python looks first for every module: a file named
    ``json.py`` there was run with the person's sign-in in reach), and **is
    killed, with its process group, when the block is
    left**, answered or not. So a call of the SDK that never returns ends
    with the block that asked, holding nothing of this process's, and can
    neither read nor refresh any sign-in afterwards; and nothing of this
    process's environment is changed for it.
    """

    def __init__(self, store: Store):
        self._store = store
        self._child: subprocess.Popen | None = None
        self._buffer = b""

    def start(self) -> None:
        self._child = _spawn(
            [sys.executable, "-I", "-B", "-c", _SDK_CHILD, json.dumps(_import_path())],
            self._store.child_env(), Path("/"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def end(self) -> None:
        if self._child is not None:
            _end(self._child)
            self._child = None

    def read(self, deadline: float) -> dict[str, Any]:
        """The child's next answer, one JSON object; ``_NoAnswer`` where none comes by ``deadline``."""
        child = self._child
        assert child is not None and child.stdout is not None
        descriptor = child.stdout.fileno()
        while b"\n" not in self._buffer:
            left = deadline - time.monotonic()
            if left <= 0 or len(self._buffer) > _MAX_SDK_ANSWER_BYTES:
                raise _NoAnswer
            ready, _, _ = select.select([descriptor], [], [], left)
            if not ready:
                raise _NoAnswer
            piece = os.read(descriptor, 65536)
            if not piece:
                raise _NoAnswer
            self._buffer += piece
        line, _, self._buffer = self._buffer.partition(b"\n")
        try:
            answer = json.loads(line.decode("utf-8"))
        except ValueError:
            raise _NoAnswer from None
        if not isinstance(answer, dict):
            raise _NoAnswer
        return answer

    def ask(self, what: str, deadline: float) -> dict[str, Any]:
        """Send the child one word and read its answer."""
        child = self._child
        assert child is not None and child.stdin is not None
        try:
            child.stdin.write(f"{what}\n".encode())
            child.stdin.flush()
        except (OSError, ValueError):
            raise _NoAnswer from None
        return self.read(deadline)


@contextlib.contextmanager
def _sdk_child(store: Store) -> Iterator[_SdkChild]:
    """A started ``_SdkChild``, ended however the block is left."""
    child = _SdkChild(store)
    try:
        child.start()
        yield child
    finally:
        child.end()


@contextlib.contextmanager
def _store_lock(store_path: Path, deadline: float) -> Iterator[bool]:
    """Hold the store's lock for the block; whether it was got by ``deadline``.

    An exclusive ``flock`` on ``sdk.lock`` in the store. Whoever asks the
    SDK for the person's token holds it while the SDK answers, so **one
    process at a time, on this PC, can refresh that sign-in**: two refreshes
    at once would each send the same refresh token, and the instance, which
    was measured to revoke every token of a sign-in whose refresh token is
    used twice, would sign the person out everywhere. A sign-out takes it
    too, so no refresh is under way when the sign-in is removed. Yields
    ``False``, with nothing held, where it was not free in time or cannot be
    taken at all; the caller decides what that means.
    """
    import fcntl

    descriptor: int | None = None
    held = False
    try:
        descriptor = os.open(store_path / "sdk.lock",
                             os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
    except OSError:
        held = False
    try:
        yield held
    finally:
        if descriptor is not None:
            os.close(descriptor)


def store_token(store: Store, host: str, within: float = SDK_CALL_TIMEOUT_S) -> str:
    """The token of the sign-in in ``store``, once the SDK is shown to read that store and it is for ``host``.

    Asked of Dataerai's SDK **in a child process that has the person's
    environment** (``_sdk_child``), under the store's lock (``_store_lock``).
    In order: the sign-in file must be a private regular file (not opened);
    the SDK must say its credentials file is the store's
    (``credentials_path``); the server it is signed in to must be ``host``,
    by origin; only then is the token asked for, and named to
    ``config.remember_secret`` before it is returned. All of it is given
    ``within`` seconds, and the child is killed when they are up or the
    token is had, whichever is first. Every failure is nimbus's own words,
    the SDK's exception named by its type only.
    """
    deadline = time.monotonic() + max(0.0, float(within))
    username = store.username

    def no(why: str) -> PersonalSignInError:
        return PersonalSignInError(
            f"{username!r} has no Dataerai sign-in nimbus can use: {why}. "
            f"{_how_to_log_in(host, username)}. Nothing was sent.")

    fault = _fault_of_credential(store)
    if fault == "missing":
        raise no("none is stored on this PC for them (they have not signed in, or were "
                 "signed out)")
    if fault is not None:
        raise no(f"the stored sign-in is not a private file of this OS user ({fault})")
    env = store.child_env()
    ambient = [name for name in (*SDK_CREDENTIAL_ENV_VARS, signin.SDK_SERVER_ENV_VAR,
                                 "DATAERAI_AUTH_MODE") if env.get(name)]
    if ambient:
        raise no(f"{ambient[0]} is set, and would be taken before the store")

    def unanswered(what: str) -> PersonalSignInError:
        return no(f"Dataerai's SDK did not {what} within the {within:g} s nimbus gives it")

    failure: PersonalSignInError | None = None
    token: object = None
    with _store_lock(store.path, deadline) as locked:
        if not locked:
            raise no("another nimbus on this PC is asking Dataerai's SDK for their token, and "
                     f"did not finish within the {within:g} s nimbus gives it; two at once "
                     "could spend one refresh token twice")
        asking = "start"
        try:
            with _sdk_child(store) as sdk:
                ready = sdk.read(deadline)
                if ready.get("missing"):
                    failure = no(f"the '{SDK_EXTRA}' extra, whose SDK reads a stored sign-in, "
                                 f"is not installed (pip install 'nimbus[{SDK_EXTRA}]')")
                elif isinstance(ready.get("keyring"), str):
                    failure = no("Python's keyring library could not be set to hold nothing "
                                 f"({shown(ready['keyring'], 60)}), so Dataerai's SDK could "
                                 "take a sign-in from the OS account's keyring, which everyone "
                                 "at this PC shares")
                elif ready.get("ready") is not True:
                    failure = no("Dataerai's SDK could not be loaded "
                                 f"({shown(str(ready.get('error')), 60)})")
                elif ready.get("says_where") is not True:
                    failure = no("this version of Dataerai's SDK does not say where it reads a "
                                 "sign-in from (credentials_path), so it cannot be shown to read "
                                 "the person's own store")
                if failure is None:
                    asking = "say where it reads a sign-in from"
                    said = sdk.ask("where", deadline).get("value")
                    same = False
                    if isinstance(said, str):
                        try:
                            same = os.path.realpath(said) == os.path.realpath(store.credentials)
                        except (OSError, ValueError):
                            same = False
                    if not same:
                        failure = no("Dataerai's SDK does not read its sign-in from the "
                                     "person's own store, so whose token it would give is not "
                                     "known")
                if failure is None:
                    asking = "say which server it is signed in to"
                    answer = sdk.ask("server", deadline)
                    if isinstance(answer.get("error"), str):
                        failure = no("Dataerai's SDK found no sign-in in their store "
                                     f"({shown(answer['error'], 60)})")
                    else:
                        server = answer.get("value")
                        configured = dataerai_server(host)
                        want = (configured.scheme, configured.hostname.lower(), configured.port)
                        if not isinstance(server, str) or origin(server) != want:
                            made_for = (named_origin(server)
                                        or "a server it does not name as an origin")
                            failure = no(
                                f"the sign-in in their store is for another server ({made_for}), "
                                "and nimbus sends a sign-in's token only to the server it was "
                                "made for")
                if failure is None:
                    asking = "give the sign-in's token"
                    answer = sdk.ask("token", deadline)
                    token = answer.get("value")
                    if isinstance(token, str) and token:
                        remember_secret(token)
                    if isinstance(answer.get("error"), str):
                        failure = no("Dataerai's SDK could not give the sign-in's token "
                                     f"({shown(answer['error'], 60)}); it may have expired")
        except _NoAnswer:
            if time.monotonic() < deadline:
                failure = no("the process nimbus asks Dataerai's SDK in ended without an "
                             "answer" + ("" if asking == "start" else f" when asked to {asking}"))
            else:
                failure = unanswered("answer" if asking == "start" else asking)
        except OSError as exc:
            failure = no(f"Dataerai's SDK could not be asked ({type(exc).__name__})")
    if failure is not None:
        raise failure
    if not isinstance(token, str) or not token:
        raise no("Dataerai's SDK gave no token for it")
    remember_secret(token)
    return token


@dataclass(frozen=True)
class Account:
    """A Dataerai account as ``GET /api/me/`` names it: its ID, and its display name, never an email."""

    id: str
    name: str

    def said(self) -> str:
        return f"{self.name or '(no display name)'} ({self.id})"


def account_of(config: CatalogConfig, token: str) -> Account:
    """Whose ``token`` is, asked of the instance through nimbus's own HTTP: ``GET /api/me/``."""
    from .dataerai import DataeraiInstance
    from .dataerai_http import DataeraiHttp

    remember_secret(token)
    http = DataeraiHttp(config, token_for=lambda host: token)
    place = DataeraiInstance(config, http).account()
    return Account(id=place.id, name=place.name)


def mismatch(username: str, bound: dict[str, str], found: Account, where: str) -> str:
    """The refusal of D17: both accounts, each by its ID and display name, and nothing else of either."""
    was = Account(id=bound["user_id"], name=bound.get("name", ""))
    return (f"the Dataerai sign-in is not the account of {username!r}. nimbus user {username!r} "
            f"is bound to the Dataerai account {shown(was.said(), 200)} at {where}, and the "
            f"sign-in in their store is the account {shown(found.said(), 200)}. Nothing was "
            "sent with it. Sign in as the bound account; if the binding itself is wrong, an "
            f"administrator removes it with `nimbus login unbind={username}`.")


# --- who is depositing, and where ------------------------------------------------------


@dataclass
class Person:
    """The logged-in person, as a deposit needs them: shown to be bound, with a store and a place."""

    username: str
    #: The Dataerai account the registry binds them to at ``origin``.
    user_id: str
    account_name: str
    origin: str
    store: Store
    #: Where the deposit goes: the manifest's place, or the session's.
    #: ``None`` only for a person asked for without a project
    #: (``person_for(..., need_project=False)``), who can list places and
    #: deposit nothing.
    project: DataeraiProject | None
    #: The session's own project, where it names one in the site's list.
    session_project: DataeraiProject | None = None
    #: The nimbus username that acquired the run, where the manifest says.
    acquired_by: str | None = None
    #: What a person should be told of how the place was chosen.
    notes: list[str] = field(default_factory=list)

    # What ``dataerai_daemon.reach`` asks of whoever a daemon is started for.
    @property
    def socket_path(self) -> str:
        return str(self.store.socket_path)

    def start_daemon(self, binary: str | None) -> StartedDaemon:
        """See that this person's own daemon listens, started with their environment (``start_daemon``)."""
        return start_daemon(self.store, binary)

    def stop_daemon(self, process: subprocess.Popen) -> None:
        """End a daemon ``start_daemon`` started for them."""
        stop_started(self.store, process)

    def _placed(self) -> DataeraiProject:
        if self.project is None:
            raise PersonalSignInError(
                f"the session of {self.username!r} names no Dataerai project of the site's "
                f"list ({DATAERAI_PROJECTS_FILE_ENV_VAR}), so there is nowhere to deposit. "
                f"{_how_to_log_in_bare(self.username)}. Nothing was sent.")
        return self.project

    def place(self) -> dict[str, str]:
        """Where this deposit goes, as a manifest records it."""
        project = self._placed()
        return {"host": self.origin, "project_name": project.name,
                "project": project.project, "collection": project.collection}

    def deposit_block(self, extras: dict[str, Any]) -> dict[str, Any]:
        """What the asset's metadata records of who deposited and who acquired (``nimbus_deposit``).

        The depositor by nimbus username and Dataerai user ID; the acquirer
        by nimbus username, where the manifest names one, and by the name
        and ORCID the archive itself holds (its ``NXuser``), read from the
        record's extras and never from the session, so a deposit made weeks
        later by someone else still says who acquired.
        """
        from ...nxem.build import USER_GROUP_NAME

        def of(key: str) -> str | None:
            held = extras.get(f"entry.{USER_GROUP_NAME}.{key}")
            value = held.get("value") if isinstance(held, dict) else None
            return value if isinstance(value, str) and value else None

        acquired = {"username": self.acquired_by, "name": of("name"),
                    "orcid": of("identifier_orcid")}
        depositor = {"username": self.username, "dataerai_user_id": self.user_id}
        return {
            "deposited_by": depositor,
            # Everyone who deposited this record, in order; the backend
            # carries the earlier ones over from the asset (N21).
            "depositors": [{**depositor, "utc": _now_utc()}],
            "acquired_by": {k: v for k, v in acquired.items() if v},
            "project": self._placed().name,
        }


def _now_utc() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _session_person() -> tuple[dict[str, Any], str]:
    """The live session and its username; an ended one is signed out and refused."""
    session = operator.read_session()
    if session is None:
        raise PersonalSignInError(
            "nobody is logged in, and with personal sign-in a deposit goes with the "
            f"logged-in person's own Dataerai sign-in. {_how_to_log_in_bare('<you>')}. "
            "Nothing was sent.")
    username = session.get("username")
    if not isinstance(username, str):
        raise PersonalSignInError("the session names no user. Nothing was sent.")
    if session.get("expired"):
        # Under the login lock, and not while a login is under way: that
        # login may be signing this very person in again.
        done = end_expired_session()
        over = int(-float(session.get("remaining_s", 0)) // 60)
        raise PersonalSignInError(
            f"the session of {username!r} ended {over} minutes ago, and an ended "
            "session's Dataerai sign-in is never used"
            + (f" ({done.said()})" if done is not None else "")
            + f". {_how_to_log_in_bare(username)}. Nothing was sent.")
    return session, _store_path(username)[0]


def _place_of_manifest(placement: dict[str, Any] | None, origin_now: str,
                       projects: dict[str, DataeraiProject]) -> DataeraiProject | None:
    """The project a run's manifest names, found in the site's list by its two IDs; ``None`` where it names none."""
    from ..config import _UUID_RE

    place = placement.get("dataerai") if isinstance(placement, dict) else None
    if place is None:
        return None
    ids = [place.get(key) if isinstance(place, dict) else None
           for key in ("project", "collection")]
    if not all(isinstance(value, str) and _UUID_RE.fullmatch(value) for value in ids):
        raise PersonalSignInError(
            "the run's manifest names a Dataerai project that is not two UUIDs "
            "('project' and 'collection' under 'dataerai'), so where the run belongs "
            "is not known. Nothing was sent.")
    host = place.get("host")
    if host is not None and host != origin_now:
        raise PersonalSignInError(
            f"the run's manifest says it belongs in the Dataerai instance "
            f"{named_origin(host) or 'it names'}, and NIMBUS_CATALOG_HOST is "
            f"{origin_now}. nimbus does not deposit a run into another instance than "
            "the one it was acquired for. Nothing was sent.")
    wanted = (ids[0].lower(), ids[1].lower())
    for project in projects.values():
        if (project.project, project.collection) == wanted:
            return project
    named = place.get("project_name")
    raise PersonalSignInError(
        "the run's manifest names a Dataerai project"
        + (f" ({shown(named, 64)!r})" if isinstance(named, str) and named else "")
        + f" that is not in the site's list ({DATAERAI_PROJECTS_FILE_ENV_VAR}) by its "
        f"project and collection IDs (project {wanted[0]}, parent collection {wanted[1]}): "
        "the project was taken off the list, or is listed with another parent collection. "
        "nimbus deposits only into a place the site lists, and never into the session's "
        "project in its stead; an administrator adds an entry to the list with that "
        "project and that parent collection, under any name (a project may be listed "
        "once for each parent collection). Nothing was sent.")


def person_for(config: CatalogConfig, placement: dict[str, Any] | None = None, *,
               need_project: bool = True) -> Person:
    """The logged-in person and where their deposit goes, every check short of the network made.

    ``need_project=False`` is for what only reads the instance as the
    person (``nimbus check-catalog --places``, which an administrator runs
    to write the site's list of projects before there is one): a session
    that names no project of the list, or a list that does not exist yet,
    then gives a person whose ``project`` is ``None``, who can deposit
    nothing.

    ``placement`` is what a run's manifest records (``acquired_by`` and
    ``dataerai``); its place wins over the session's, and a difference is
    noted. Raises ``PersonalSignInError`` for: no session; an ended one
    (signed out first); a person the registry does not bind to a Dataerai
    account at this host; a store that is not private; no project.
    ``CatalogConfigError`` for a projects file that is wrong.

    **A session that names no project of the site's list deposits
    nothing, whatever the manifest says** (``need_project``): such a
    session is an administrator's, begun before the list existed to write
    it, or one whose project has since left the list, and neither was
    given a place to deposit into by the site. Until 2026-12-10 a manifest
    that named a place, or ``nimbus deposit --project``, let it deposit
    there all the same.
    """
    if not config.dataerai_personal:
        raise ValueError("personal sign-in is not on in this configuration")
    session, username = _session_person()
    origin_now = host_origin(config.host)
    entry = operator.read_users().get(username)
    bound = operator.dataerai_binding(entry, origin_now)
    if bound is None:
        raise PersonalSignInError(
            f"nimbus user {username!r} is not bound to a Dataerai account at "
            f"{origin_now}: they have not signed in to it through nimbus login. "
            f"{_how_to_log_in(config.host, username)}. Nothing was sent.")
    store = store_for(username)
    try:
        projects = read_dataerai_projects()
    except CatalogConfigError:
        if need_project:
            raise
        projects = {}
    named = session.get("project")
    session_project = projects.get(named) if isinstance(named, str) else None
    notes: list[str] = []
    if need_project and session_project is None:
        raise PersonalSignInError(
            f"the session of {username!r} names no Dataerai project of the site's "
            f"list ({DATAERAI_PROJECTS_FILE_ENV_VAR}), so there is nowhere to "
            f"deposit. {_how_to_log_in_bare(username)}, with project= one of: "
            f"{', '.join(sorted(projects))}. Nothing was sent.")
    project = _place_of_manifest(placement, origin_now, projects)
    if project is None and session_project is None:
        pass  # only without need_project: a person who lists places and deposits nothing
    elif project is None:
        project = session_project
        if isinstance(placement, dict):
            notes.append(f"the run's manifest names no project, so it is deposited into "
                         f"the session's, {project.name!r}.")
    elif session_project != project:
        notes.append(
            f"the run was acquired for the project {project.name!r} and is deposited "
            "there; the session's project is "
            + (f"{session_project.name!r}" if session_project else "none of the site's list")
            + ", and is not used for it.")
    acquired = placement.get("acquired_by") if isinstance(placement, dict) else None
    acquired_by: str | None = None
    if isinstance(acquired, str):
        try:
            acquired_by = operator.normalise_username(acquired)
        except ValueError:
            acquired_by = None
    if acquired_by is not None and acquired_by != username:
        notes.append(f"the run was acquired by {acquired_by!r} and is deposited by "
                     f"{username!r}; the record says both.")
    return Person(username=username, user_id=bound["user_id"], account_name=bound["name"],
                  origin=origin_now, store=store, project=project,
                  session_project=session_project, acquired_by=acquired_by, notes=notes)


class PersonTokens:
    """The token source of a person's deposit: their store's, and nothing else.

    Given to ``DataeraiHttp`` as ``token_for``. At each asking the session
    is read again (an ended one is signed out and refused), the token is
    asked of the SDK for the person's store (``store_token``), and **a
    token not yet shown to be the bound account's is shown to be, by
    ``GET /api/me/``, before it is handed to any other request**. One that
    is another account's is never handed over: the store is signed out and
    the refusal names both accounts. Only a digest of a token already
    shown is kept, to know it again.
    """

    def __init__(self, config: CatalogConfig, person: Person):
        self._config = config
        self._person = person
        self._shown_to_be_theirs: str | None = None

    def __call__(self, host: str) -> str:
        person = self._person
        _, username = _session_person()
        if username != person.username:
            raise PersonalSignInError(
                f"{person.username!r} is no longer the person logged in ({username!r} "
                "is), so their Dataerai sign-in is not used. Nothing more was sent.")
        token = store_token(person.store, host, self._config.timeout_s)
        digest = hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()
        if digest != self._shown_to_be_theirs:
            found = account_of(self._config, token)
            if found.id != person.user_id:
                done = sign_out(person.username)
                raise PersonalSignInError(mismatch(
                    person.username, {"user_id": person.user_id, "name": person.account_name},
                    found, person.origin) + " " + done.said())
            self._shown_to_be_theirs = digest
        return token


def placed(config: CatalogConfig, person: Person) -> CatalogConfig:
    """``config`` with the person's project and parent collection as its place; as it is where they have none."""
    if person.project is None:
        return config
    return dataclasses.replace(config, dataerai_project=person.project.project,
                               dataerai_collection=person.project.collection)


def backend(config: CatalogConfig, placement: dict[str, Any] | None = None,
            person: Person | None = None) -> Any:
    """The Dataerai backend of the logged-in person's deposit, into the manifest's or the session's project.

    Constructed and not yet used; the first request it makes is the
    ``GET /api/me/`` that shows the sign-in to be the bound account's.
    """
    from .dataerai import DataeraiCatalog
    from .dataerai_http import DataeraiHttp

    if person is None:
        person = person_for(config, placement)
    person.place()  # a person with no project deposits nothing
    where = placed(config, person)
    http = DataeraiHttp(where, token_for=PersonTokens(where, person))
    return DataeraiCatalog(where, http, person=person)


def instance(config: CatalogConfig, person: Person) -> Any:
    """Read access to the instance as ``person``, for ``nimbus check-catalog``."""
    from .dataerai import DataeraiInstance
    from .dataerai_http import DataeraiHttp

    where = placed(config, person)
    return DataeraiInstance(where, DataeraiHttp(where, token_for=PersonTokens(where, person)))


def placement_now() -> dict[str, Any] | None:
    """What a run beginning now records of whom it belongs to and where: for its manifest.

    ``None`` where personal sign-in is off, no catalogue is configured, or
    nobody is logged in with a live session. With a live session, the nimbus
    username (``acquired_by``) and, where the session's project is in the
    site's list, the place (``dataerai``: the host's origin, the project's
    name and the two UUIDs). An ended session is signed out here, before the
    run begins, where that needs no waiting: the lock of a login under way
    is not waited for (``end_expired_session(0)``). Where the lock is free
    the sign-out is made here, before the run begins, and the run waits for
    it: bounded, about 50 s at worst, 4 s measured with a slow command of
    Dataerai's. Raises nothing a run could not survive: a
    configuration that is wrong gives ``None``, and the deposit reports it.
    """
    try:
        config = CatalogConfig.from_env()
    except CatalogConfigError:
        return None
    if config is None or config.backend != "dataerai" or not config.dataerai_personal:
        return None
    end_expired_session(0)
    session = operator.read_session()
    if session is None or session.get("expired") or not isinstance(session.get("username"), str):
        return None
    try:
        username = operator.normalise_username(session["username"])
    except ValueError:
        return None
    found: dict[str, Any] = {"acquired_by": username}
    # A session is a file a person can edit: a project that is not text
    # names none, and is never used as a key.
    named = session.get("project")
    project = None
    if isinstance(named, str) and named:
        try:
            project = read_dataerai_projects().get(named)
        except (CatalogConfigError, OSError, ValueError):
            project = None
    if project is not None:
        found["dataerai"] = {"host": host_origin(config.host), "project_name": project.name,
                             "project": project.project, "collection": project.collection}
    return found
