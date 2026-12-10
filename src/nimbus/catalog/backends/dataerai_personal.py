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
used. Whatever of Dataerai's runs for a person runs in ``Store.environment``:
every ``DATAERAI_*`` variable removed but the one that allows plain HTTP,
``XDG_CONFIG_HOME`` the store, and the keyring out of reach, for the command
and the daemon by a session-bus address that names a socket inside the
store that is never made (measured 2026-12-10 with the binary of gamma
7f2045424af: with the bus unreachable ``auth login`` and ``auth status`` use
the file, and ``auth logout`` removes it), and in this process by Python's
null keyring. Before the token is asked for, the SDK is asked where its
credentials file is (``credentials_path()``), and that must be the store's.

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
import os
import shlex
import shutil
import stat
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
    bounded,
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

_ENVIRONMENT_LOCK = threading.RLock()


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

    def child_env(self) -> dict[str, str]:
        """The environment one of Dataerai's tools is run in for this person.

        This process's, with every ``DATAERAI_*`` variable and
        ``NIMBUS_CATALOG_PAT`` taken out (a credential of the whole PC must
        not reach it, nor a server other than the one it is told),
        ``XDG_CONFIG_HOME`` the store, and no keyring: the session bus is
        named as a socket in the store that does not exist, and Python's
        keyring library is told to use its null backend.
        """
        env = {k: v for k, v in os.environ.items()
               if not (k.startswith("DATAERAI_") and k not in _KEPT_VARIABLES)
               and k != PAT_ENV_VAR}
        env["XDG_CONFIG_HOME"] = str(self.path)
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={self.path / 'no-keyring-bus'}"
        env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
        return env

    @contextlib.contextmanager
    def environment(self) -> Iterator[None]:
        """This process's environment made ``child_env`` for as long as the block runs.

        Dataerai's SDK reads the environment of the process it is imported
        into, and a daemon it starts inherits it, so for the SDK's answer
        the process's own environment is the person's; it is put back at the
        end. One at a time, process-wide. Python's keyring is set to its
        null backend and left so: with personal sign-in on, nothing of
        nimbus's wants the OS account's keyring.
        """
        wanted = self.child_env()
        with _ENVIRONMENT_LOCK:
            touched = {k for k in os.environ if k not in wanted} | {
                k for k, v in wanted.items() if os.environ.get(k) != v}
            saved = {k: os.environ.get(k) for k in touched}
            try:
                for name in touched:
                    if name in wanted:
                        os.environ[name] = wanted[name]
                    else:
                        os.environ.pop(name, None)
                _without_keyring()
                yield
            finally:
                for name, value in saved.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value


def _without_keyring() -> None:
    """Make Python's keyring library, where it is installed, hold nothing: its null backend.

    The SDK asks the keyring before the file (D.20), and a keyring is the OS
    account's. Without the library the SDK has no keyring to ask.
    """
    failure: str | None = None
    try:
        import keyring
        from keyring.backends import null
    except ImportError:
        return
    except Exception as exc:  # noqa: BLE001 - a keyring that will not load is not trusted
        failure = type(exc).__name__
    if failure is None:
        try:
            keyring.set_keyring(null.Keyring())
            if not isinstance(keyring.get_keyring(), null.Keyring):
                failure = "it kept another backend"
        except Exception as exc:  # noqa: BLE001
            failure = type(exc).__name__
    if failure is not None:
        raise PersonalSignInError(
            "Python's keyring library could not be set to hold nothing "
            f"({failure}), so Dataerai's SDK could take a sign-in from the OS "
            "account's keyring, which everyone at this PC shares. Nothing was sent.")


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
        child = subprocess.Popen(  # Dataerai's own command, arguments nimbus made
            argv, env=store.child_env(), cwd=str(store.path),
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
            for line in child.stdout:
                text = shown(line.rstrip("\r\n"), 500)
                lines.append(text)
                if method == "device" and text:
                    say(f"  {text}")

        reader = threading.Thread(target=relay, name="nimbus-dataerai-sign-in", daemon=True)
        reader.start()
        try:
            if method == "pat":
                assert child.stdin is not None
                try:
                    child.stdin.write(pat or "")
                    child.stdin.close()
                except OSError:
                    pass
            code = child.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            failure = f"it did not end within {limit:.0f} s, and was stopped"
        reader.join(timeout=5.0)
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
    #: Whether a daemon was found listening on the person's socket and asked to stop.
    daemon: str = "none"
    #: Why the store could not be cleared, where it could not.
    fault: str | None = None

    def said(self) -> str:
        """One sentence for a person: what was done of the two, and what was not."""
        if not self.held and self.fault is None:
            return f"{self.username}: no Dataerai sign-in was stored on this PC."
        if not self.removed:
            return (f"{self.username}: the Dataerai sign-in could NOT be removed from this PC "
                    f"({self.fault or 'it is still there'}). Remove the folder "
                    f"{stores_root() / self.username} by hand.")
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
        daemon = {"none": "", "stopped": " A Dataerai daemon left running for them was stopped.",
                  "left": " A Dataerai daemon left running for them did not answer; its "
                          "socket was removed, and nimbus will not use it."}[self.daemon]
        return (f"{self.username}: signed out of Dataerai on this PC: {how}; the sign-in is "
                "gone from this PC. It was not revoked on the server: Dataerai's sign-out "
                "removes the stored sign-in only, so a token copied elsewhere works until it "
                "expires or is revoked in Dataerai's web app (Settings, Security)."
                + daemon)


def sign_out(username: str) -> SignedOut:
    """Sign ``username`` out of Dataerai on this PC: Dataerai's own sign-out, then the file itself.

    **The stored sign-in is removed whatever else fails**: without the
    command, with the instance unreachable, with the command's failing
    (measured 2026-12-10: where no keyring can be reached ``auth logout``
    removes the file and still ends with status 1). Measured the same day,
    and as Dataerai's documentation says: ``auth logout`` speaks to no
    server and revokes nothing there. So ``removed`` is what nimbus checks
    by looking, and what ``said`` reports.

    A daemon found listening on the person's socket is asked to stop
    (the SDK's ``shutdown_daemon``, read in its code, not measured) and the
    socket removed. Raises nothing: a sign-out is asked for in places that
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
    if store is not None:
        done.daemon = _stop_daemon(store)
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
        ended = subprocess.run(  # Dataerai's own command, no argument of a person's
            [binary, "auth", "logout"], env=store.child_env(), cwd=str(store.path),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=SIGN_OUT_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return "no answer"
    except OSError:
        return "failed"
    return "ran" if ended.returncode == 0 else "failed"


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


def _stop_daemon(store: Store) -> str:
    """Ask a daemon listening on the person's socket to stop, and remove the socket."""
    if not os.path.lexists(store.socket_path):
        return "none"
    outcome = "left"
    try:
        from . import dataerai_daemon

        sdk = dataerai_daemon._sdk()
        client_type = getattr(sdk, "DataeraiClient", None)
        if callable(client_type):
            def stop() -> None:
                with store.environment():
                    client = client_type(socket_path=str(store.socket_path), auto_start=False)
                stopper = getattr(client, "shutdown_daemon", None) or client.close
                stopper()

            asked = bounded(stop, DAEMON_STOP_TIMEOUT_S, name="nimbus-dataerai-daemon-stop")
            if asked.answered and asked.error is None:
                outcome = "stopped"
    except Exception:  # noqa: BLE001 - a sign-out goes on
        outcome = "left"
    try:
        if stat.S_ISSOCK(os.lstat(store.socket_path).st_mode):
            os.unlink(store.socket_path)
    except OSError:
        pass
    return outcome


def sign_out_others(keep: str | None) -> list[SignedOut]:
    """Sign out every store on this PC but ``keep``'s that holds a sign-in. What was done, for each."""
    done = []
    for name in stored_usernames():
        if name != keep and holds_sign_in(name):
            done.append(sign_out(name))
    return done


def end_expired_session() -> SignedOut | None:
    """Where the session's walltime has passed, sign its person out of their store.

    Called before anything that would use the session, so an ended
    booking's sign-in is never used. ``None`` where there is no session, it
    is live, or its store holds no sign-in already.
    """
    session = operator.read_session()
    if session is None or not session.get("expired"):
        return None
    username = session.get("username")
    if not isinstance(username, str) or not holds_sign_in(username):
        return None
    return sign_out(username)


# --- the token of a store, and whose it is ----------------------------------------------


def store_token(store: Store, host: str, within: float = SDK_CALL_TIMEOUT_S) -> str:
    """The token of the sign-in in ``store``, once the SDK is shown to read that store and it is for ``host``.

    Asked of Dataerai's SDK in ``store.environment``. In order: the sign-in
    file must be a private regular file (not opened); the SDK must say its
    credentials file is the store's (``credentials_path``); the server it
    is signed in to must be ``host``, by origin; only then is the token
    asked for, and named to ``config.remember_secret`` before it is
    returned. Each call of the SDK is bounded by what is left of ``within``.
    Every failure is nimbus's own words, the SDK's exception named by its
    type only.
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

    failure: PersonalSignInError | None = None
    rest = None
    try:
        rest = signin._sdk_rest()
    except ImportError:
        failure = no(f"the '{SDK_EXTRA}' extra, whose SDK reads a stored sign-in, is not "
                     f"installed (pip install 'nimbus[{SDK_EXTRA}]')")
    except Exception as exc:  # noqa: BLE001 - an SDK that will not load is reported
        failure = no(f"Dataerai's SDK could not be loaded ({type(exc).__name__})")
    if failure is not None:
        raise failure

    def asked(call: Any, what: str) -> Any:
        answer = bounded(call, deadline - time.monotonic())
        if not answer.answered:
            raise no(f"Dataerai's SDK did not {what} within the {within:g} s nimbus gives it")
        return answer

    with store.environment():
        ambient = [name for name in (*SDK_CREDENTIAL_ENV_VARS, signin.SDK_SERVER_ENV_VAR,
                                     "DATAERAI_AUTH_MODE") if os.environ.get(name)]
        if ambient:
            raise no(f"{ambient[0]} is set, and would be taken before the store")
        where = getattr(rest, "credentials_path", None)
        if not callable(where):
            raise no("this version of Dataerai's SDK does not say where it reads a "
                     "sign-in from (credentials_path), so it cannot be shown to read "
                     "the person's own store")
        answer = asked(where, "say where it reads a sign-in from")
        said: object = answer.value
        same = False
        if answer.error is None and isinstance(said, (str, os.PathLike)):
            try:
                same = os.path.realpath(said) == os.path.realpath(store.credentials)
            except (OSError, ValueError):
                same = False
        if not same:
            raise no("Dataerai's SDK does not read its sign-in from the person's own "
                     "store, so whose token it would give is not known")

        answer = asked(rest.resolve_server_url, "say which server it is signed in to")
        if answer.error is not None:
            raise no(f"Dataerai's SDK found no sign-in in their store "
                     f"({type(answer.error).__name__})")
        server: object = answer.value
        configured = dataerai_server(host)
        want = (configured.scheme, configured.hostname.lower(), configured.port)
        if not isinstance(server, str) or origin(server) != want:
            made_for = named_origin(server) or "a server it does not name as an origin"
            raise no(f"the sign-in in their store is for another server ({made_for}), and "
                     "nimbus sends a sign-in's token only to the server it was made for")

        answer = asked(rest.resolve_token, "give the sign-in's token")
        if answer.error is not None:
            raise no(f"Dataerai's SDK could not give the sign-in's token "
                     f"({type(answer.error).__name__}); it may have expired")
        token: object = answer.value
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
    project: DataeraiProject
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

    def environment(self) -> contextlib.AbstractContextManager[None]:
        return self.store.environment()

    def place(self) -> dict[str, str]:
        """Where this deposit goes, as a manifest records it."""
        return {"host": self.origin, "project_name": self.project.name,
                "project": self.project.project, "collection": self.project.collection}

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
        return {
            "deposited_by": {"username": self.username, "dataerai_user_id": self.user_id},
            "acquired_by": {k: v for k, v in acquired.items() if v},
            "project": self.project.name,
        }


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
        done = sign_out(username) if holds_sign_in(username) else None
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
        "project and collection IDs. nimbus deposits only into a place the site lists, "
        "and never into the session's project in its stead; an administrator adds the "
        "project back to the list. Nothing was sent.")


def person_for(config: CatalogConfig, placement: dict[str, Any] | None = None) -> Person:
    """The logged-in person and where their deposit goes, every check short of the network made.

    ``placement`` is what a run's manifest records (``acquired_by`` and
    ``dataerai``); its place wins over the session's, and a difference is
    noted. Raises ``PersonalSignInError`` for: no session; an ended one
    (signed out first); a person the registry does not bind to a Dataerai
    account at this host; a store that is not private; no project.
    ``CatalogConfigError`` for a projects file that is wrong.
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
    projects = read_dataerai_projects()
    named = session.get("project")
    session_project = projects.get(named) if isinstance(named, str) else None
    notes: list[str] = []
    project = _place_of_manifest(placement, origin_now, projects)
    if project is None:
        if session_project is None:
            raise PersonalSignInError(
                f"the session of {username!r} names no Dataerai project of the site's "
                f"list ({DATAERAI_PROJECTS_FILE_ENV_VAR}), so there is nowhere to "
                f"deposit. {_how_to_log_in_bare(username)}, with project= one of: "
                f"{', '.join(sorted(projects))}. Nothing was sent.")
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
    """``config`` with the person's project and parent collection as its place."""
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
    run begins. Raises nothing a run could not survive: a configuration
    that is wrong gives ``None``, and the deposit reports it.
    """
    try:
        config = CatalogConfig.from_env()
    except CatalogConfigError:
        return None
    if config is None or config.backend != "dataerai" or not config.dataerai_personal:
        return None
    end_expired_session()
    session = operator.read_session()
    if session is None or session.get("expired") or not isinstance(session.get("username"), str):
        return None
    try:
        username = operator.normalise_username(session["username"])
    except ValueError:
        return None
    found: dict[str, Any] = {"acquired_by": username}
    try:
        project = read_dataerai_projects().get(session.get("project") or "")
    except CatalogConfigError:
        project = None
    if project is not None:
        found["dataerai"] = {"host": host_origin(config.host), "project_name": project.name,
                             "project": project.project, "collection": project.collection}
    return found
