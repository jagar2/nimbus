"""Who ran the acquisition.

The instrument cannot know this and neither can the catalog. Kadi records who
*deposited* a record, which on a shared control-PC account is whoever happened
to be logged in — so attribution has to be captured where the acquisition
happens, and that is here.

NXem defines ``userID`` (``NXuser``) directly under ``NXentry`` with
``minOccurs="0"``. It is optional, so an archive without one is valid: absence
reads as "nobody said", which is true and harmless.

**``getpass.getuser()`` is deliberately not used, and this is the whole point
of the module.** It is already computed in ``microscopes/tfs/transport.py`` for
the run lock and is right there to reuse. But an institute control PC is a
shared login — ``stemf200`` at FKF — so every archive would be stamped with one
name whoever was actually at the microscope. That is a field present, plausible
and wrong, which no downstream reader could detect and which is precisely the
failure this package has spent its life removing. An empty ``NXuser`` group is
honest; a shared account recorded as a person is not.

Session state, like ``NIMBUS_DATA_ROOT``: set once when you sit down, not
passed through every call. That also means the six experiments need no new
parameter.

    export NIMBUS_OPERATOR="Tara Matsci"
    export NIMBUS_OPERATOR_ORCID="0000-0002-1825-0097"   # optional
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
import warnings
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

#: The person's name, as they would write it.
OPERATOR_ENV_VAR = "NIMBUS_OPERATOR"

#: Optional ORCID. Worth setting: a name alone is ambiguous across an
#: institute and cannot be resolved by anyone outside it, whereas ORCID is a
#: NeXus-registered identifier scheme that survives the person changing
#: affiliation.
ORCID_ENV_VAR = "NIMBUS_OPERATOR_ORCID"

#: Short, stable token naming this operator's directory under the data root.
#:
#: **Separate from NIMBUS_OPERATOR, and that is the point.** The display name
#: is free text — "Tara Matsci" today, "T. Matsci" next month — and deriving a
#: directory from it would silently create a second folder the day somebody
#: typed their own name differently. A run landing somewhere new, with nothing
#: to notice, is precisely what per-user folders are supposed to prevent.
#:
#: Unset keeps the flat ``<root>/<sample_id>/<run_id>`` layout, so existing
#: installs are untouched.
OPERATOR_ID_ENV_VAR = "NIMBUS_OPERATOR_ID"

#: The lab's user registry. Defaults to ``users.json`` beside the material
#: list, so a site that has set ``NIMBUS_MATERIALS_FILE`` needs no further
#: configuration — but it is its own variable, so the two are not welded
#: together and a site can put them in different places.
USERS_FILE_ENV_VAR = "NIMBUS_USERS_FILE"

#: Where the current session lives. Per machine, which on a shared account is
#: exactly right: it describes who is at *this* control PC now, not who exists.
#: Follows the ``~/.nimbus/`` convention the companion already uses.
SESSION_PATH = Path.home() / ".nimbus" / "session.json"

#: Fields a registry entry carries. ``email`` is required because it is the
#: genuinely unique one — two people share a name, and initials collide.
USER_FIELDS = ("name", "email", "orcid")

_WALLTIME_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?$", re.I)


def parse_walltime(text: str) -> timedelta:
    """``4h``, ``90m``, ``2h30m`` -> a duration.

    Required rather than defaulted, at the operator's request and for the
    reason HPC schedulers require it: a booking nobody stated is one nobody
    thought about, and the default would quietly become "forever".
    """
    cleaned = (text or "").strip().lower()
    match = _WALLTIME_RE.match(cleaned)
    if not cleaned or not match or not any(match.groups()):
        raise ValueError(
            f"walltime {text!r} is not a duration. Use hours, minutes or "
            "both: walltime=4h, walltime=90m, walltime=2h30m"
        )
    hours, minutes = (int(g) if g else 0 for g in match.groups())
    total = timedelta(hours=hours, minutes=minutes)
    if total <= timedelta(0):
        raise ValueError("walltime must be greater than zero")
    return total


def normalise_username(name: str) -> str:
    """Lower-cased and validated, because it becomes a directory name.

    Case-insensitive so ``TPM`` and ``tpm`` are one person rather than two
    folders. Checked against the identifier rule the sample id and institute
    code use, so a username that could not be a path fails here with a message
    about the username.
    """
    from .conventions import _CATALOG_IDENTIFIER_RE

    token = (name or "").strip().lower()
    if not token:
        raise ValueError("username must not be empty")
    if not _CATALOG_IDENTIFIER_RE.match(token):
        raise ValueError(
            f"username {name!r} is not usable: valid are lower case "
            "alphanumeric characters, hyphens and underscores. It names the "
            "folder every run of yours lands in."
        )
    return token


def users_path() -> Path | None:
    """Where the registry lives, or ``None`` if no site is configured."""
    explicit = (os.environ.get(USERS_FILE_ENV_VAR) or "").strip()
    if explicit:
        return Path(explicit).expanduser()

    from .conventions import MATERIALS_FILE_ENV_VAR

    materials = (os.environ.get(MATERIALS_FILE_ENV_VAR) or "").strip()
    if materials:
        return Path(materials).expanduser().parent / "users.json"
    return None


def read_users() -> dict[str, dict[str, Any]]:
    """The registry, or empty when there is no file yet.

    A missing file is not an error here, unlike the material list: the first
    ``nimbus login`` at a new site legitimately finds nothing and creates it.
    """
    path = users_path()
    if path is None or not path.exists():
        return {}
    return _read_registry(path)


#: How often a registry that does not parse is read again, and how long is
#: waited between: a write in place (``_write_in_place``) is under way for
#: milliseconds.
REGISTRY_READ_TRIES = 3
REGISTRY_READ_WAIT_S = 0.02


def _backup_path(target: Path) -> Path:
    """Where a write in place keeps the registry as it was, beside the registry's real file."""
    return target.with_name(f".{target.name}.bak")


def _read_registry(path: Path) -> Any:
    """The registry at ``path``; where a write in place has marked it unfinished, read again, and else the copy that write kept.

    Reads take no lock, so one can fall in the middle of a write in place
    (``_write_in_place``), or find what a crash in the middle of one left.
    Such a registry is made unreadable as JSON on purpose for as long as it
    is not whole, **by a NUL as its first byte**, and the registry as it
    was lies beside it (``_backup_path``) until the write is done: so one
    that bears the mark is read again, then the copy is read,
    ``REGISTRY_READ_TRIES`` times. Only then is the fault raised, as it
    always was for a registry that is not JSON: an empty registry in its
    stead would let a login write one entry over everybody's.
    (``current_operator``, which an acquisition calls, catches it.)

    **Only the mark sends a reader to the copy.** A registry that is not
    JSON and does not begin with a NUL is no unfinished write: it is a
    registry somebody edited wrongly, and is reported as that at once.
    Until 2026-12-10 any registry that did not parse was read from a copy
    where one lay beside it, so a copy that had outlived its write was
    silently taken for the registry after a typo, and the next write then
    wrote that older registry back.
    """
    fault: ValueError | None = None
    for attempt in range(REGISTRY_READ_TRIES):
        if attempt:
            time.sleep(REGISTRY_READ_WAIT_S)
        raw = path.read_bytes()
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:  # not JSON, or not UTF-8
            fault = exc
        if raw[:1] != b"\0":
            break
        try:
            backup = _backup_path(Path(os.path.realpath(path)))
            return json.loads(backup.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    assert fault is not None
    raise fault


def write_user(username: str, entry: dict[str, Any]) -> Path:
    """Add or replace one registry entry, returning where it was written.

    **Read, changed and written under one lock** (``_registry_lock``), so two
    logins at once cannot each write the registry without the other's entry:
    the registry also says which Dataerai account each person is bound to
    (``DATAERAI_BINDINGS_KEY``), and a write that lost one would unbind
    somebody, or bind them again after an administrator unbound them.

    **Written through to the file that is there** (``_write_registry``): a
    registry that is a symbolic link stays one and its target is written, and
    the file keeps its owner, its group and its mode, as it did when this was
    one ``write_text``. Raises ``OSError`` where it cannot be written.
    """
    return _change_registry(lambda users: {**users, username: entry})


#: How long a write of the registry waits for another to finish.
REGISTRY_LOCK_WAIT_S = 30.0


def _registry_path() -> Path:
    path = users_path()
    if path is None:
        raise RuntimeError(
            f"No user registry configured. Set {USERS_FILE_ENV_VAR}, or "
            "set the material file so it can sit beside that."
        )
    return path


def _change_registry(change: Any) -> Path:
    """Read the registry, apply ``change`` to it and write it, all under the lock.

    ``change`` is given the registry as read under the lock and returns the
    registry to write, or ``None`` to write nothing; whatever it raises is
    raised, with nothing written. Every write of the registry goes through
    here, so none is a read-modify-write another can slip between.
    """
    path = _registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _registry_lock(path):
        changed = change(read_users())
        if changed is not None:
            _write_registry(path, json.dumps(changed, indent=2, sort_keys=True))
    return path


@contextlib.contextmanager
def _registry_lock(path: Path) -> Iterator[None]:
    """Hold the registry's lock for the block: one writer at a time, across processes.

    An exclusive ``flock`` on ``.<name>.lock`` beside the registry's real
    file, made for the write and removed at its end, so the folder holds no
    file it did not hold before. (Removed while it is held, and a lock got
    on a file since removed is given up and asked for again, which is what
    makes removing it safe.) Where the folder cannot be written, the lock is
    on the registry file itself, which is then written in place and so
    stays the same file. Waits ``REGISTRY_LOCK_WAIT_S`` at most and then
    raises ``TimeoutError``: a registry written without the lock could lose
    a binding.

    Without ``fcntl`` (Windows), or on a file system that has no locks, the
    block runs unlocked, as every write did before there was a lock.
    """
    try:
        import fcntl
    except ImportError:  # pragma: no cover - not POSIX
        yield
        return
    target = Path(os.path.realpath(path))
    lock = target.parent / f".{target.name}.lock"
    deadline = time.monotonic() + REGISTRY_LOCK_WAIT_S
    descriptor: int | None = None
    beside = False
    while descriptor is None:
        beside = True
        try:
            descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            try:
                descriptor = os.open(lock, os.O_RDONLY)
            except OSError:
                beside = False
                try:
                    descriptor = os.open(target, os.O_RDONLY)
                except OSError:
                    break  # nothing to lock: a folder not writable with no registry in it
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            descriptor = None
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"the user registry {path} is being written by another nimbus, and "
                    f"was not free within {REGISTRY_LOCK_WAIT_S:.0f} s") from None
            time.sleep(0.05)
            continue
        except OSError:
            os.close(descriptor)  # a file system with no locks
            descriptor = None
            if beside:
                with contextlib.suppress(OSError):
                    os.unlink(lock)
            break
        if beside:
            try:
                same = os.fstat(descriptor).st_ino == os.stat(lock).st_ino
            except OSError:
                same = False
            if not same:  # removed by the writer before us: lock the one there now
                os.close(descriptor)
                descriptor = None
    try:
        yield
    finally:
        if descriptor is not None:
            if beside:
                with contextlib.suppress(OSError):
                    os.unlink(lock)
            os.close(descriptor)


def _write_registry(path: Path, text: str) -> None:
    """Write ``text`` as the registry ``path``: through a link, keeping owner, group and mode.

    **Whole or not at all where that can be had**: a temporary file beside
    the registry's real file (a symbolic link is followed, and stays),
    flushed, given the mode, owner and group the registry has, then renamed
    over it; so a reader never finds half a registry and a crash leaves the
    old one. A new registry gets the mode any new file gets.

    **Otherwise in place** (``_write_in_place``): where the folder cannot
    be written (a registry the site made writable in a folder that is not),
    where the file's owner or group cannot be given to a new file, or where
    the file has other names (hard links) a rename would leave behind. It
    keeps the same file, so nothing about it changes but its content; it is
    not whole-or-nothing, and what holds in its stead is said there.

    A copy left by a write in place that did not finish is removed once the
    registry has been written whole, by either way: it is the registry as
    it was before that write, and must not be read for it later.
    """
    import tempfile

    target = Path(os.path.realpath(path))
    try:
        held: os.stat_result | None = target.stat()
    except OSError:
        held = None
    in_place = held is not None and held.st_nlink > 1
    temporary: str | None = None
    if not in_place:
        try:
            descriptor, temporary = tempfile.mkstemp(dir=target.parent,
                                                     prefix=f".{target.name}.")
        except OSError:
            in_place = True
    if not in_place and temporary is not None:
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if held is None:
                # mkstemp makes the file 0600; a new registry gets what
                # write_text gave it before: the process's umask decides.
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(temporary, 0o666 & ~umask)
            else:
                made = os.stat(temporary)
                if (made.st_uid, made.st_gid) != (held.st_uid, held.st_gid):
                    try:
                        os.chown(temporary, held.st_uid, held.st_gid)
                    except (OSError, AttributeError):
                        in_place = True  # only the file itself keeps its owner
                if not in_place:
                    os.chmod(temporary, held.st_mode & 0o7777)
            if not in_place:
                os.replace(temporary, target)
                temporary = None
        finally:
            if temporary is not None:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
    if in_place:
        _write_in_place(target, text)
    else:
        with contextlib.suppress(OSError):
            os.unlink(_backup_path(target))


def _write_in_place(target: Path, text: str) -> None:
    """Write ``text`` into the registry's own file, so that what is half written is never taken for a registry.

    Until 2026-12-10 this was ``open(target, "w")``, which empties the file
    first: a crash then left an empty registry, and a reader at that moment
    (reads take no lock, and an acquisition reads it for the operator) found
    nothing, or half of it.

    Now, in order: the registry as it is, where it parses, is copied beside
    it (``_backup_path``) and flushed to the disk; the file's first byte is
    made a NUL, so that **from then until the last step it is not JSON,
    whatever of the old and the new it holds**; the rest of the new text is
    written over the old, the file cut to its length and flushed; and last
    the first byte is written, and the copy removed. ``_read_registry``
    reads the copy for as long as the file begins with that NUL, and never
    otherwise. So a reader finds the registry as it was or as it is, and
    after a crash the registry as it was, which the next write then makes
    whole again. A copy this write made is removed again where the write
    fails before the registry could be opened for it, so none outlives a
    write that never began.

    **Where the copy cannot be made** (the folder cannot be written, which
    is one reason to be here at all, and no copy lies there already) the
    write goes on without it; an older copy that lies there and can be
    neither written afresh nor removed stops the write, with ``OSError``,
    before the registry is touched: a reader in the middle of it waits and reads
    again, and a crash in the middle of it leaves a registry that does not
    parse, said as that by whatever reads it, never an empty one.
    """
    data = text.encode("utf-8")
    backup = _backup_path(target)
    try:
        before: bytes | None = target.read_bytes()
        json.loads(before.decode("utf-8"))
    except FileNotFoundError:
        before = None
    except ValueError:
        # Not whole: the copy a write that did not finish left is the
        # registry, and is kept as it is.
        before = None
    copied = False
    try:
        if before is not None:
            try:
                descriptor: int | None = os.open(
                    backup,
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
                    os.stat(target).st_mode & 0o777)
            except OSError:
                descriptor = None  # the folder cannot be written: there is no copy
                # An older copy that lies there and could not be made fresh
                # must not be what a reader takes for the registry once the
                # mark is down: it goes first, or nothing is written.
                with contextlib.suppress(OSError):
                    os.unlink(backup)
                if os.path.lexists(backup):
                    raise
            if descriptor is not None:
                # A copy that can be begun and not finished (a full disk) stops
                # the write here, with the registry itself not yet touched.
                copied = True
                with os.fdopen(descriptor, "wb") as kept:
                    kept.write(before)
                    kept.flush()
                    os.fsync(kept.fileno())
        handle = open(target, "r+b" if target.exists() else "wb")  # noqa: SIM115 - used below
    except OSError:
        # Nothing of the registry was touched, so the copy made for this
        # write is of no use to anyone and must not lie there later.
        if copied:
            with contextlib.suppress(OSError):
                os.unlink(backup)
        raise
    with handle:
        handle.write(b"\0")
        handle.flush()
        os.fsync(handle.fileno())
        handle.write(data[1:])
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())
        handle.seek(0)
        handle.write(data[:1])
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.unlink(backup)
    except FileNotFoundError:
        pass
    except OSError:
        # It cannot be removed (it lay there before, in a folder that
        # cannot be written): it is made the registry as it is now, so it
        # is never an older one.
        with contextlib.suppress(OSError), open(backup, "wb") as kept:
            kept.write(data)


# --- which Dataerai account a person is ------------------------------------

#: The key of a registry entry that holds the person's Dataerai accounts, one
#: for each instance they have signed in to through ``nimbus login``, by that
#: instance's origin (``https://dataerai.example.org``): ``user_id`` (the
#: instance's ID of the account), ``name`` (its display name when bound,
#: never an email) and ``bound_utc``. Written the first time a person signs
#: in, once they have confirmed it, and compared at every sign-in and every
#: deposit after (the developer's decision D17 of 2026-12-10). Plain data
#: here; ``catalog/backends/dataerai_personal.py`` is what reads and decides.
DATAERAI_BINDINGS_KEY = "dataerai"


def dataerai_binding(entry: dict[str, Any] | None, origin: str) -> dict[str, str] | None:
    """The Dataerai account ``entry`` is bound to at ``origin``, or ``None``.

    ``None`` for anything that is not a binding as ``bind_dataerai`` writes
    one, so a registry edited into another shape reads as unbound, and is
    then refused or bound again in the open, never half believed.
    """
    if not isinstance(entry, dict):
        return None
    bindings = entry.get(DATAERAI_BINDINGS_KEY)
    if not isinstance(bindings, dict):
        return None
    bound = bindings.get(origin)
    if not isinstance(bound, dict) or not isinstance(bound.get("user_id"), str) \
            or not bound["user_id"]:
        return None
    name = bound.get("name")
    return {"user_id": bound["user_id"].lower(),
            "name": name if isinstance(name, str) else ""}


def bind_dataerai(username: str, origin: str, user_id: str, name: str) -> Path:
    """Record that ``username`` is the Dataerai account ``user_id`` at ``origin``.

    Refuses to write over a binding to another account: re-binding is
    ``unbind_dataerai`` first, a step of its own that a person asks for.
    Refuses, too, an account another nimbus user is bound to at ``origin``:
    each nimbus user is one Dataerai account, or a deposit could not be
    traced to a person. **Both are judged on the registry as read under the
    lock that the write is made under**, so two first sign-ins at once
    cannot both pass a check made before either wrote. Raises
    ``RuntimeError`` for either, with nothing written.
    """
    wanted = user_id.lower()

    def bound(users: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        entry = users.get(username)
        if entry is None or not isinstance(entry, dict):
            raise RuntimeError(f"no user {username!r} in the registry to bind")
        held = dataerai_binding(entry, origin)
        if held is not None and held["user_id"] != wanted:
            raise RuntimeError(
                f"{username!r} is already bound to another Dataerai account at {origin}")
        for other, theirs in users.items():
            taken = dataerai_binding(theirs, origin)
            if other != username and taken is not None and taken["user_id"] == wanted:
                raise RuntimeError(
                    f"that Dataerai account is already bound to the nimbus user {other!r} "
                    f"at {origin}")
        bindings = entry.get(DATAERAI_BINDINGS_KEY)
        bindings = dict(bindings) if isinstance(bindings, dict) else {}
        bindings[origin] = {
            "user_id": wanted,
            "name": name,
            "bound_utc": datetime.now(timezone.utc).isoformat(),
        }
        return {**users, username: {**entry, DATAERAI_BINDINGS_KEY: bindings}}

    return _change_registry(bound)


def unbind_dataerai(username: str, origin: str) -> bool:
    """Forget ``username``'s Dataerai account at ``origin``. ``True`` if there was one."""
    found = []

    def unbound(users: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]] | None:
        entry = users.get(username)
        if dataerai_binding(entry, origin) is None:
            return None
        bindings = dict(entry[DATAERAI_BINDINGS_KEY])
        del bindings[origin]
        changed = {k: v for k, v in entry.items() if k != DATAERAI_BINDINGS_KEY}
        if bindings:
            changed[DATAERAI_BINDINGS_KEY] = bindings
        found.append(True)
        return {**users, username: changed}

    if users_path() is None:
        return False
    _change_registry(unbound)
    return bool(found)


# --- the session ---------------------------------------------------------


def start_session(username: str, walltime: timedelta, *,
                  project: str | None = None) -> dict[str, Any]:
    """Record who is at this machine, and for how long.

    ``project`` is the name of the Dataerai project the person picked from
    the site's list, where personal sign-in is on (the developer's decision
    D16 of 2026-12-10); without it the session is what it always was.
    """
    session: dict[str, Any] = {
        "username": username,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "walltime_s": int(walltime.total_seconds()),
    }
    if project is not None:
        session["project"] = project
    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    SESSION_PATH.write_text(json.dumps(session, indent=2), encoding="utf-8")
    return session


def end_session() -> bool:
    """Forget the current session. ``True`` if there was one."""
    if SESSION_PATH.exists():
        SESSION_PATH.unlink()
        return True
    return False


def read_session() -> dict[str, Any] | None:
    """The raw session, with ``expired`` and ``remaining_s`` filled in.

    ``None`` when nobody has logged in. A corrupt file is treated the same
    way rather than raising: a session is bookkeeping, and a malformed one
    must not stop an acquisition.
    """
    if not SESSION_PATH.exists():
        return None
    try:
        session = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
        started = datetime.fromisoformat(session["started_utc"])
        walltime = int(session["walltime_s"])
    except Exception:  # noqa: BLE001 - unreadable state is no state
        return None

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    session["remaining_s"] = walltime - elapsed
    session["expired"] = session["remaining_s"] <= 0
    return session


def operator_directory() -> str | None:
    """The operator's directory token, or ``None`` for the flat layout.

    Validated against the identifier rule the rest of the package uses, so a
    token that would be refused as a path component fails here with a message
    about the token rather than later with one about a directory.
    """
    from .conventions import _CATALOG_IDENTIFIER_RE

    # The session names the folder when there is one, so `nimbus login
    # username=tpm` puts the data in tpm/ without a second variable to set.
    # An expired session still names it: the run is happening on that booking
    # even if attribution has lapsed, and moving the data somewhere else
    # halfway through a session would be worse than a stale folder name.
    session = read_session()
    if session and session.get("username"):
        return session["username"]

    token = (os.environ.get(OPERATOR_ID_ENV_VAR) or "").strip()
    if not token:
        return None
    if not _CATALOG_IDENTIFIER_RE.match(token):
        raise ValueError(
            f"{OPERATOR_ID_ENV_VAR}={token!r} is not usable as a directory "
            "name: valid are lower case alphanumeric characters, hyphens and "
            "underscores. Keep it short and stable — it names the folder every "
            "run of yours lands in, and changing it starts a second one."
        )
    return token


#: Whether the "no operator configured" warning has already been issued.
#: **Once per process, not once per run.** A tilt series is fifty
#: acquisitions; fifty identical warnings is noise nobody reads, and the
#: person who needs to see it needs to see it at the first one.
_WARNED = False


def reset_warning_state() -> None:
    """Forget that the warning was issued. For tests exercising both paths."""
    global _WARNED
    _WARNED = False


def current_operator() -> dict[str, str] | None:
    """Who is acquiring: the session if there is a live one, else the
    environment, else nobody.

    **An expired session is treated as logged out, not as a killed job.** That
    is a deliberate departure from the HPC semantics this borrows from:
    ``acquisition_metadata`` is called *per particle* in ``particle_loop`` and
    per frame in a tilt series, so refusing on expiry would abort a six-hour
    acquisition over a bookkeeping value. Losing attribution is bad; losing
    the run is worse.

    What walltime still buys is the thing it exists for — **the next person's
    data is never attributed to the previous one.**
    """
    global _WARNED

    session = read_session()
    if session is not None and session.get("expired"):
        if not _WARNED:
            _WARNED = True
            over = int(-session["remaining_s"] // 60)
            warnings.warn(
                f"the session for {session['username']!r} ended {over} minutes "
                "ago, so this archive will not record who acquired it. Log in "
                "again:\n\n    nimbus login username="
                f"{session['username']} walltime=4h",
                RuntimeWarning,
                stacklevel=3,
            )
        session = None

    if session is not None:
        try:
            entry = read_users().get(session["username"])
        except (OSError, ValueError, AttributeError) as exc:
            # A registry that cannot be read (not JSON, or half written by
            # a write that was cut short, with no copy beside it) is
            # bookkeeping too: the run goes on, and says who acquired it
            # only where the environment does.
            warnings.warn(
                f"the user registry could not be read ({type(exc).__name__}), so this "
                "archive records who acquired it only where NIMBUS_OPERATOR says. "
                "The run goes on.", RuntimeWarning, stacklevel=3)
            entry = None
        if entry:
            operator = {k: entry[k] for k in USER_FIELDS if entry.get(k)}
            if operator.get("name"):
                return operator

    return operator_from_env()


def operator_from_env() -> dict[str, str] | None:
    """The operator, or ``None`` if nobody said who they are.

    ``None`` is not an error. It means the ``NXuser`` group is not written,
    which is valid NXem and an honest silence — unlike a name guessed from the
    login, which would be a claim.
    """
    global _WARNED

    name = (os.environ.get(OPERATOR_ENV_VAR) or "").strip()
    if not name:
        if not _WARNED:
            _WARNED = True
            warnings.warn(
                f"{OPERATOR_ENV_VAR} is not set, so this archive will not "
                "record who acquired it. On a shared instrument that makes a "
                "run untraceable to a person afterwards. Set it once per "
                f'session:\n\n    export {OPERATOR_ENV_VAR}="Your Name"\n'
                f'    export {ORCID_ENV_VAR}="0000-0000-0000-0000"   # optional'
                "\n\nWarned once per process, not per acquisition.",
                RuntimeWarning,
                stacklevel=3,
            )
        return None

    operator = {"name": name}

    orcid = (os.environ.get(ORCID_ENV_VAR) or "").strip()
    if orcid:
        operator["orcid"] = orcid
    return operator
