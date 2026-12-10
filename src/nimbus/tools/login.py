"""Say who is at the microscope, once per session.

    nimbus login username=tpm walltime=4h   # start a session
    nimbus login                            # who is logged in, and how long left
    nimbus logout                           # end it early

**Why this exists.** The control PC is a shared machine account, so every other
way of stating who is acquiring fails on it. A name in ``.bashrc`` is one name
for everybody. A name in the acquisition script travels with the script, so the
day a colleague copies one their archives claim somebody else acquired them.
Exporting by hand works and is forgotten, and a forgotten export is an archive
that cannot be attributed afterwards.

**Walltime is required**, in the HPC sense the operator asked for: you state
your booking. A session that never ends is one where the *next* person's data
is silently credited to the last person who remembered to log in.

Expiry does not kill anything — see ``metadata/operator.current_operator`` for
why an acquisition is never aborted over a bookkeeping value.

**With personal sign-in on** (``NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1``,
the Dataerai backend; the developer's decisions D15 to D17 of 2026-12-10) a
login is also the person's own sign-in to Dataerai, and names the project
their runs go into::

    nimbus login username=tpm walltime=4h project=battery             # Dataerai's device flow
    nimbus login username=tpm walltime=4h project=battery signin=pat  # a token of their own, on stdin
    nimbus login                      # who, which project, how long, and whether the sign-in holds
    nimbus logout                     # sign out of Dataerai on this PC, and end the session
    nimbus logout --expired           # sign out whatever no live session is using (the scheduled job)
    nimbus login unbind=tpm           # an administrator's: forget which Dataerai account tpm is
    nimbus login username=adm walltime=30m   # an administrator's, before the site's list exists

In order, and a failure at any step starts no session: the project must be
one of the site's list; everyone else's sign-in on this PC is signed out,
**and the login is refused while any of it could not be removed**; the
person is signed in with Dataerai's own ``dataerai auth login --server
<host>`` into a store of their own; the instance is asked whose the sign-in
is, and that account must be the one the registry binds the person to, or,
the first time, the person confirms the binding by typing ``yes``; then the
session starts, and the sign-out is scheduled for the booking's end.

**A stored sign-in is used again without a new one only by a login that
extends the same person's session while it is still live.** Any other login
signs the store out and signs in afresh: a sign-in left behind by a logout
that could not remove it, by an ended booking, or with no session at all is
nobody's to pick up by typing a username.

**A login and a sign-out do not cross, and an interrupted login leaves no
sign-in.** From before it signs anyone out until its session is started a
login holds a lock (``dataerai_personal.login_lock``): the sign-out
scheduled for the booking before waits for it and never removes the sign-in
a login has just made, and a second login beside it is refused. Told to end
anywhere between Dataerai's sign-in and its session (Ctrl-C, ``SIGTERM``, a
closed terminal), a login signs its store out again and ends with status 1.

**A logout that could not remove a sign-in says so and ends with status
1**: the session is ended, the credential is named with where it lies, and
no login is taken on this PC until it is gone.

**Before the site's list of projects exists** an administrator cannot name
a project, and needs to be signed in to list the instance's projects and
collections for it: so while that file does not exist, and only then, a
login without ``project=`` signs them in and starts a session that names
none, with which ``nimbus check-catalog --places`` lists and nothing can be
deposited.

See ``catalog/backends/dataerai_personal.py``. Off, this module does what it
always did, and ``project=`` is an unknown setting.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from datetime import timedelta

from ..metadata.operator import (
    USER_FIELDS,
    end_session,
    normalise_username,
    parse_walltime,
    read_session,
    read_users,
    start_session,
    users_path,
    write_user,
)


def _describe(username: str, entry: dict) -> None:
    print(f"  {username} — {entry.get('name', '(no name)')}")
    if entry.get("email"):
        print(f"           {entry['email']}")
    if entry.get("orcid"):
        print(f"           ORCID {entry['orcid']}")


def _remaining(session: dict) -> str:
    seconds = int(session["remaining_s"])
    if seconds <= 0:
        return f"EXPIRED {timedelta(seconds=-seconds)} ago"
    return f"{timedelta(seconds=seconds)} remaining"


def _show_current() -> int:
    session = read_session()
    if session is None:
        print(
            "Nobody is logged in, so archives will not record who acquired "
            "them.\n\n    nimbus login username=<you> walltime=4h"
        )
        return 1

    entry = read_users().get(session["username"], {})
    print(f"session: {_remaining(session)}")
    _describe(session["username"], entry)
    if session["expired"]:
        print(
            "\nThis session has ended. Acquisitions still run, but they will "
            "not be attributed.\n"
            f"    nimbus login username={session['username']} walltime=4h"
        )
        return 1
    return 0


#: How long a question waits for its answer at a terminal while the login
#: that asks it holds the login lock (personal sign-in): a question nobody
#: answers must not hold up every other login and sign-out on the PC, with
#: a sign-in already made lying in the store.
PROMPT_TIMEOUT_S = 120.0


def _answer(prompt: str, within: float | None = None) -> str:
    """``input(prompt)``; with ``within`` given, at a terminal, ``TimeoutError`` where no line is entered in so many seconds.

    Only at a terminal: what a pipe holds may already be read ahead, where
    waiting for the descriptor would wait for nothing, and whatever writes
    a pipe is a program, which ends.
    """
    import select

    try:
        bounded = within is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        bounded = False
    if not bounded:
        return input(prompt)
    print(prompt, end="", flush=True)
    if not select.select([sys.stdin], [], [], within)[0]:
        # What was typed and not entered must not reach the shell after us.
        with contextlib.suppress(Exception):
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        raise TimeoutError(f"no answer within {within:.0f} s")
    return input()


def _prompt_new(username: str, within: float | None = None) -> dict[str, str]:
    """Ask for the fields a new user needs.

    Email is required and ORCID is not: email is the genuinely unique one,
    where two people share a name and initials collide. ORCID is better still
    for anyone outside the institute, but it cannot be made mandatory for
    somebody who does not have one.

    ``within`` bounds each question (``_answer``); ``None``, as without
    personal sign-in, waits as it always did.
    """
    print(f"No user {username!r} in the registry. Creating one.")
    entry: dict[str, str] = {}

    entry["name"] = _answer("  full name: ", within).strip()
    if not entry["name"]:
        raise ValueError("a full name is required")

    entry["email"] = _answer("  email: ", within).strip()
    if "@" not in entry["email"]:
        raise ValueError(f"{entry['email']!r} does not look like an email address")

    orcid = _answer("  ORCID (optional, press enter to skip): ", within).strip()
    if orcid:
        entry["orcid"] = orcid
    return entry


#: The settings ``nimbus login`` takes, and those it takes as well with
#: personal sign-in on.
_SETTINGS = frozenset({"username", "walltime"})
_PERSONAL_SETTINGS = frozenset({"project", "signin", "unbind"})


def _parse_pairs(tokens: list[str], known: frozenset[str] = _SETTINGS) -> dict[str, str]:
    """``username=tpm walltime=4h`` -> a mapping.

    The operator asked for this shape rather than flags, and it reads well at
    a prompt where the two values are always given together.
    """
    pairs: dict[str, str] = {}
    for token in tokens:
        if "=" not in token:
            raise ValueError(
                f"{token!r} is not key=value. Use: "
                "nimbus login username=tpm walltime=4h"
            )
        key, value = token.split("=", 1)
        pairs[key.strip().lower()] = value.strip()

    unknown = set(pairs) - known
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(sorted(unknown))}")
    return pairs


def _personal_sign_in_asked() -> bool:
    """Whether the environment asks for personal sign-in, read without judging the rest of it.

    ``False`` for every site that has not set the switch, whatever else of
    its catalogue's configuration is right or wrong: such a site's login is
    exactly what it was.
    """
    import os

    if not os.environ.get("NIMBUS_CATALOG_HOST"):
        return False
    if os.environ.get("NIMBUS_CATALOG_BACKEND", "") != "dataerai":
        return False
    return os.environ.get("NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN", "") not in ("", "0")


def _personal_config():
    """The catalogue's configuration with personal sign-in on, or ``None`` and the fault said."""
    from ..catalog.config import CatalogConfig, CatalogConfigError

    try:
        config = CatalogConfig.from_env()
    except CatalogConfigError as exc:
        print(f"The catalogue is misconfigured, and nothing was sent.\n  {exc}")
        return None
    return config


def _sign_out_leftovers(keep: str | None, *, keep_live: bool = False) -> list:
    """Sign out whoever else holds a Dataerai sign-in on this PC, and an ended session's own.

    What was done, for each (``dataerai_personal.SignedOut``), said as it is
    done; the caller looks at ``clean`` to know whether anything is still
    there. Only where a store exists at all, so a site that never turned
    personal sign-in on imports nothing here.
    """
    from ..metadata import operator

    if not (operator.SESSION_PATH.parent / "dataerai").is_dir():
        return []
    from ..catalog.backends import dataerai_personal

    results = []
    # Not while a login is under way in another process: the sign-in it is
    # making is no live session's yet. This login's own lock is held already.
    with dataerai_personal.login_lock(dataerai_personal.UNASKED_LOCK_WAIT_S) as free:
        if not free:
            return results
        ended = dataerai_personal.end_expired_session()
        if ended is not None:
            print(f"The earlier session had ended. {ended.said()}")
            results.append(ended)
        if keep is None and keep_live:
            # A live session's own sign-in is that session's, and stays.
            session = read_session()
            if session is not None and not session["expired"]:
                keep = session.get("username")
        for done in dataerai_personal.sign_out_others(keep):
            print(done.said())
            results.append(done)
    return results


def _still_there(results: list) -> list:
    """Those of ``results`` whose sign-in is still on this PC: a file, or a daemon holding it."""
    return [done for done in results if not done.clean]


def _say_still_there(left: list, then: str) -> None:
    from ..catalog.backends import dataerai_personal

    print(f"\n{then}")
    for done in left:
        where = dataerai_personal.stores_root() / done.username
        what = ("its stored sign-in" if not done.removed else "a Dataerai daemon holding it"
                + (f" (PID {done.daemon_pid})" if done.daemon_pid is not None else ""))
        print(f"  {done.username}: {what} is STILL on this PC, in {where}")


def main(argv: list[str] | None = None) -> int:
    # Whatever a login holds while it is under way (the lock of
    # ``dataerai_personal.login_lock``) is let go however it ends.
    with contextlib.ExitStack() as held:
        return _main(argv, held)


def _main(argv: list[str] | None, held: contextlib.ExitStack) -> int:
    parser = argparse.ArgumentParser(
        description="Say who is at the microscope for this session."
    )
    parser.add_argument(
        "settings", nargs="*",
        help="username=<you> walltime=4h; omit both to show the current session. "
        "With personal sign-in on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1) also "
        "project=<name of the site's list>, and signin=device (Dataerai's device "
        "flow, the default) or signin=pat (a personal access token read from "
        "standard input, not shown); unbind=<username> forgets which Dataerai "
        "account that user is",
    )
    args = parser.parse_args(argv)

    personal = _personal_sign_in_asked()
    if not args.settings:
        if personal:
            return _show_current_personal()
        _sign_out_leftovers(None, keep_live=True)
        return _show_current()

    try:
        pairs = _parse_pairs(args.settings,
                             _SETTINGS | _PERSONAL_SETTINGS if personal else _SETTINGS)
        if personal and "unbind" in pairs:
            if len(pairs) != 1:
                raise ValueError("unbind=<username> is given alone: nimbus login unbind=tpm")
            return _unbind(normalise_username(pairs["unbind"]))
        if "username" not in pairs:
            raise ValueError("username is required: nimbus login username=tpm ...")
        if "walltime" not in pairs:
            raise ValueError(
                "walltime is required, so a session ends rather than quietly "
                "crediting the next person's data to you: "
                "nimbus login username=tpm walltime=4h"
            )
        username = normalise_username(pairs["username"])
        walltime = parse_walltime(pairs["walltime"])
    except ValueError as exc:
        print(f"{exc}")
        return 2

    project = None
    config = None
    setting_up = False
    if personal:
        config = _personal_config()
        if config is None:
            return 2
        setting_up = _setting_up(pairs)
        if not setting_up:
            project = _chosen_project(pairs)
            if project is None:
                return 2
    if personal:
        # From here until the session is started, or this login is refused
        # and its sign-in removed again, no other nimbus on this PC signs
        # out "what no live session is using": between the sign-in and the
        # session that is this login's own (the sign-out scheduled for the
        # booking before removed it), and no second login runs beside it.
        from ..catalog.backends import dataerai_personal

        free = held.enter_context(dataerai_personal.login_lock(
            dataerai_personal.LOGIN_LOCK_WAIT_S, create=True))
        if not free:
            print("not logged in: another nimbus login, or a sign-out of Dataerai, is under "
                  "way on this PC and did not finish within "
                  f"{dataerai_personal.LOGIN_LOCK_WAIT_S:.0f} s. Nothing was changed. Let it "
                  "finish (or end it), and log in again.")
            return 1
    # Whoever was here before is signed out of Dataerai before anything
    # else is done, whether or not this login then succeeds. A person's own
    # stored sign-in is kept only where their own session is still live (a
    # login that extends a booking): one left behind with no session, or
    # with an ended one, is nobody's to pick up by typing a username.
    current = read_session()
    extends = (current is not None and not current["expired"]
               and current.get("username") == username)
    left = _still_there(_sign_out_leftovers(username if extends else None))
    if left and personal:
        # Somebody's credential is still on this PC and nimbus could not
        # remove it: nobody is logged in beside it.
        _say_still_there(left, "not logged in: a Dataerai sign-in that is not this "
                               "login's could not be removed from this PC.")
        print("  Remove what is named above by hand, and log in again.")
        return 1

    try:
        users = read_users()
    except ValueError as exc:
        # A registry that cannot be read (not JSON, or the mark of an
        # unfinished write with no copy beside it) is said by name.
        print(f"not logged in: the user registry {users_path()} could not be read "
              f"({type(exc).__name__}). No session was started.")
        return 1
    entry = users.get(username)

    if entry is None:
        if users_path() is None:
            print(
                "No user registry is configured, so a new user cannot be "
                "created. Set NIMBUS_USERS_FILE, or set NIMBUS_MATERIALS_FILE "
                "so the registry can sit beside it."
            )
            return 2
        try:
            # With personal sign-in this login holds the login lock: a
            # question nobody answers ends it.
            entry = _prompt_new(username, PROMPT_TIMEOUT_S if personal else None)
        except (ValueError, EOFError, KeyboardInterrupt, TimeoutError) as exc:
            print(f"\nnot created: {exc or 'cancelled'}")
            return 1
        try:
            where = write_user(username, entry)
        except OSError as exc:
            # A registry that cannot be written is said for what it is: the
            # file, and the system's own reason, never a traceback.
            print(f"not created: the user registry {users_path()} could not be written "
                  f"({type(exc).__name__}: {exc.strerror or exc}). Nothing was changed.")
            return 1
        print(f"registered in {where}")

    if personal:
        # One way out for a login that is told to end, at any point from
        # before the sign-in until the session is written: Ctrl-C, SIGTERM
        # or the terminal closing (SIGHUP) at Dataerai's sign-in, while the
        # SDK or the instance is asked, at the question about the binding.
        # The store is signed out, and the status is not zero. Without it a
        # sign-in just made was left with no session and no sign-out
        # scheduled. All of it inside the one block: told once, nothing
        # more is told until the sign-out that answers it is done
        # (``ended_when_told``).
        account = session = None
        fresh: list[bool] = []
        with dataerai_personal.ended_when_told():
            try:
                account = _sign_in_personal(config, username, entry,
                                            pairs.get("signin", "device"), extends=extends,
                                            fresh=fresh)
                if account is not None:
                    session = start_session(username, walltime,
                                            project=None if setting_up else project.name)
            except BaseException as exc:
                if extends and not fresh:
                    # A login that extends a live session and had begun no
                    # sign-in of its own: what is in the store is that
                    # session's, and is not this login's to remove.
                    if not isinstance(exc, KeyboardInterrupt):
                        raise
                    with contextlib.suppress(OSError, ValueError):
                        print(f"\nnot logged in again: interrupted. {_not_extended(username)}")
                    return 1
                # Whatever it was (an interruption, a terminal that is gone
                # and cannot be written to, a session that cannot be
                # written), no sign-in this login made outlives it where it
                # started no session.
                done = dataerai_personal.sign_out_whatever_is_told(username)
                if not isinstance(exc, KeyboardInterrupt):
                    raise
                with contextlib.suppress(OSError, ValueError):
                    print(f"\nnot logged in: interrupted. {done.said()}"
                          + (f" {_holds_nothing(username)}" if extends else ""))
                return 1
        if account is None or session is None:
            return 1
    else:
        session = start_session(username, walltime)
    print(f"\nlogged in for {timedelta(seconds=session['walltime_s'])}")
    _describe(username, entry)
    if personal:
        from ..catalog.backends import dataerai_personal
        from ..catalog.config import dataerai_projects_path, shown

        print(f"  Dataerai: signed in as {shown(account.said(), 200)}")
        if setting_up:
            print("  project → none: the site's list of projects "
                  f"({shown(str(dataerai_projects_path()), 300)}) does not exist yet. This "
                  "session is for writing it: `nimbus check-catalog --places` lists the "
                  "projects you can see, and `--places --project <ID>` a project's "
                  "collections. Nothing can be deposited with it.")
        else:
            print(f"  project → {project.name} (project {project.project}, parent "
                  f"collection {project.collection})")
        # D15: signed out when the booking ends, whether or not anybody runs
        # nimbus then.
        why_not = dataerai_personal.schedule_sign_out(session["walltime_s"])
        if why_not is None:
            print("  sign-out → scheduled for the end of the booking, in "
                  f"{timedelta(seconds=session['walltime_s'])} (a timer of this OS account's "
                  f"systemd, {dataerai_personal.sign_out_unit()}; it counts time the PC "
                  "is running, so a PC that is suspended signs out that much later)")
        else:
            print(f"  sign-out → NOT scheduled for the end of the booking: {why_not}. The "
                  "sign-in stays on this PC after the booking ends until the next nimbus "
                  "command, which removes it before doing anything else; it is not used "
                  "meanwhile. Run `nimbus logout` when you leave.")

    from ..runs.storage import DATA_ROOT_ENV_VAR
    import os

    root = os.environ.get(DATA_ROOT_ENV_VAR)
    if root:
        print(f"  data →   {root}/{username}/")
    return 0


# --- personal sign-in ----------------------------------------------------------------


def _setting_up(pairs: dict[str, str]) -> bool:
    """Whether this login is an administrator's before the site's list of projects exists.

    Only where no ``project=`` was given **and the file is not there**: a
    list that exists, right or wrong, is the site's, and a login then names
    a project of it.
    """
    import os

    from ..catalog.config import CatalogConfigError, dataerai_projects_path

    if "project" in pairs:
        return False
    try:
        path = dataerai_projects_path()
    except CatalogConfigError:  # _chosen_project says what is wrong with it
        return False
    return not os.path.lexists(path)


def _chosen_project(pairs: dict[str, str]):
    """The site's project ``project=`` names, or ``None`` and the fault said. Nothing is sent."""
    from ..catalog.backends.dataerai_personal import SIGN_IN_METHODS
    from ..catalog.config import CatalogConfigError, read_dataerai_projects, shown

    if pairs.get("signin", "device") not in SIGN_IN_METHODS:
        print(f"signin={shown(pairs['signin'], 40)} is not a way to sign in: use "
              "signin=device (Dataerai's device flow, the default) or signin=pat (a "
              "personal access token of your own, read from standard input).")
        return None
    try:
        projects = read_dataerai_projects()
    except CatalogConfigError as exc:
        print(f"The site's list of Dataerai projects is wrong, and nothing was sent.\n  {exc}")
        return None
    listed = ", ".join(sorted(projects))
    if "project" not in pairs:
        print("project is required with personal sign-in, so a run goes into the "
              "project it belongs to: nimbus login username=tpm walltime=4h "
              f"project=<name>. The site's projects: {listed}")
        return None
    project = projects.get(pairs["project"])
    if project is None:
        print(f"project={shown(pairs['project'], 64)} is not in the site's list. "
              f"The site's projects: {listed}")
    return project


def _not_extended(username: str) -> str:
    """What a login says that was to extend a live session and was ended before it began a sign-in of its own."""
    return (f"The booking was not extended: the session of {username}, its Dataerai sign-in "
            "and the sign-out scheduled for its end are as they were.")


def _holds_nothing(username: str) -> str:
    """What a login says that was to extend a live session and signed out the store under it."""
    return (f"The booking was not extended. The session of {username} is still live and holds "
            "no Dataerai sign-in now: log in again to deposit.")


def _read_pat() -> str:
    """The person's own token from standard input: not echoed at a terminal, one line from a pipe.

    Never an argument and never a variable: either is read by anyone who can
    list this PC's processes, and a shell keeps both in its history.
    """
    import getpass

    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("  your Dataerai personal access token (not shown): ").strip()
    return (sys.stdin.readline() if sys.stdin is not None else "").strip()


def _sign_in_personal(config, username: str, entry: dict, method: str, *,
                      extends: bool = False, fresh: list[bool] | None = None):
    """Sign ``username`` in to Dataerai as themselves, and hold the sign-in to their binding.

    The account the sign-in is (``dataerai_personal.Account``), or ``None``
    with the reason said and no session to be started. A sign-in refused
    here is signed out of the store again before this returns.

    ``extends`` is whether this login extends the same person's session
    while it is still live; only then may a sign-in already in the store be
    used again. Without it the store was signed out before this was called,
    and anything found in it now is refused, not used.

    ``fresh`` is how the caller learns, also where this is cut short by an
    exception, whether a sign-in of this login's own was begun: it is
    appended to at that moment. Until then, with ``extends``, what is in
    the store is the live session's sign-in, and an interruption leaves it,
    the session and its scheduled sign-out as they were (until 2026-12-10
    the store was signed out under a session that stayed live).

    With ``extends``, a sign-in of this login's own is begun only where the
    stored one gives no token, or the instance refuses it (401 or 403).
    Where the instance could not be asked (not reached, or any other
    answer) nothing says the live session's sign-in no longer holds: the
    login is refused, and store, session and timer are left as they were.
    And wherever the store is signed out under the session that was to be
    extended, the refusal says that it now holds no sign-in.
    """
    from ..catalog.backends import dataerai_personal as personal
    from ..catalog.backends.dataerai_http import DataeraiError
    from ..catalog.backends.dataerai_signin import SignInError
    from ..catalog.config import CatalogConfigError, remember_secret, shown
    from ..metadata.operator import bind_dataerai, dataerai_binding

    origin = personal.host_origin(config.host)

    def refused(why: object, *, sign_out: bool) -> None:
        print(f"\nnot logged in: {shown(str(why), 2000)}")
        if sign_out:
            signed_out()

    def signed_out() -> None:
        print(personal.sign_out(username).said())
        if extends:
            print(_holds_nothing(username))

    try:
        store = personal.store_for(username, create=True)
    except (SignInError, OSError) as exc:
        refused(exc, sign_out=False)
        return None

    # A sign-in that still holds is kept, for a login that extends the
    # person's own live session and for no other: the person is not asked
    # again. Any other login found the store signed out, or was refused.
    account = None
    began = fresh if fresh is not None else []
    if not extends and personal.holds_anything(username):
        refused(f"a Dataerai sign-in is still in the store of {username!r} "
                f"({store.path}) that this login did not make", sign_out=True)
        return None
    if extends and personal.holds_sign_in(username):
        try:
            account = personal.account_of(config, personal.store_token(store, config.host))
        except SignInError:
            account = None
        except (DataeraiError, CatalogConfigError) as exc:
            if getattr(exc, "status", None) not in (401, 403):
                print(f"\nnot logged in again: {shown(str(exc), 2000)}\n"
                      f"{_not_extended(username)}")
                return None
            account = None
    if account is None:
        try:
            pat = None
            if method == "pat":
                pat = _read_pat()
                remember_secret(pat)
            else:
                print(f"Signing {username} in to Dataerai at {origin}, with Dataerai's own "
                      "sign-in:")
            began.append(True)
            personal.sign_in(store, config.host, method, pat=pat)
            pat = None
            account = personal.account_of(config, personal.store_token(store, config.host))
        except (SignInError, DataeraiError, CatalogConfigError) as exc:
            refused(exc, sign_out=True)
            return None
        except (EOFError, KeyboardInterrupt):
            if extends and not began:
                print(f"\nnot logged in again: cancelled. {_not_extended(username)}")
                return None
            refused("cancelled", sign_out=True)
            return None

    bound = dataerai_binding(entry, origin)
    if bound is not None:
        if bound["user_id"] != account.id:
            # D17: nothing is sent with it, both are named, and it is signed out.
            print("\nnot logged in: " + personal.mismatch(username, bound, account, origin))
            signed_out()
            return None
        return account

    # The first sign-in: trust on first use, in the open, and never two
    # nimbus users for one Dataerai account (said here before the person is
    # asked; bind_dataerai judges it again under the registry's lock).
    for other, theirs in read_users().items():
        held = dataerai_binding(theirs, origin)
        if other != username and held is not None and held["user_id"] == account.id:
            refused(f"the Dataerai account {account.said()} is already bound to the nimbus "
                    f"user {other!r} at {origin}. Each nimbus user is one Dataerai account, "
                    "or a deposit could not be traced to a person. Sign in as yourself.",
                    sign_out=True)
            return None
    print(f"\nFirst Dataerai sign-in of nimbus user {username!r} "
          f"({shown(entry.get('name', '(no name)'), 120)}) at {origin}.")
    print(f"  The sign-in is the Dataerai account {shown(account.said(), 200)}.")
    print(f"  Binding it means: from now on only that account may deposit as {username!r} "
          "from this site, and any other is refused.")
    unconfirmed = "the binding was not confirmed, so nothing was bound."
    try:
        answer = _answer("  Bind them? Type yes to bind: ", PROMPT_TIMEOUT_S).strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    except TimeoutError:
        # This login holds the login lock, with the sign-in it made in the store.
        answer = ""
        unconfirmed = (f"the binding was not confirmed within {PROMPT_TIMEOUT_S:.0f} s, so "
                       "nothing was bound.")
    if answer != "yes":
        refused(unconfirmed, sign_out=True)
        return None
    try:
        where = bind_dataerai(username, origin, account.id, account.name)
    except RuntimeError as exc:
        refused(f"the binding was not written: {exc}.", sign_out=True)
        return None
    except OSError as exc:
        refused(f"the binding could not be written ({type(exc).__name__}).", sign_out=True)
        return None
    print(f"  bound, in {where}")
    return account


def _show_current_personal() -> int:
    """``nimbus login`` with personal sign-in on: who, which project, how long, and whether the sign-in holds.

    An ended session is signed out of Dataerai first. Never a token: of the
    sign-in, the account's display name and ID are shown, and where the
    store is.
    """
    from ..catalog.backends import dataerai_personal as personal
    from ..catalog.backends.dataerai_http import DataeraiError
    from ..catalog.backends.dataerai_signin import SignInError
    from ..catalog.config import CatalogConfigError, shown

    left = _still_there(_sign_out_leftovers(None, keep_live=True))
    code = _show_current()
    if left:
        _say_still_there(left, "A Dataerai sign-in that no live session is using could "
                               "not be removed from this PC.")
        code = 1
    session = read_session()
    if session is None:
        return code
    config = _personal_config()
    if config is None:
        return 2
    print(f"  project: {shown(session.get('project') or '(none picked)', 64)}")
    if session["expired"]:
        print("  Dataerai: signed out, as the session has ended.")
        return 1
    mismatched = None
    try:
        person = personal.person_for(config, need_project=False)
        account = personal.account_of(config, personal.store_token(person.store, config.host))
        if account.id != person.user_id:
            # D17: another account's sign-in is signed out wherever it is
            # met, and this is one of the places.
            mismatched = personal.mismatch(
                person.username, {"user_id": person.user_id, "name": person.account_name},
                account, person.origin) + " " + personal.sign_out(person.username).said()
    except (SignInError, DataeraiError, CatalogConfigError) as exc:
        print(f"  Dataerai: the sign-in is NOT valid: {shown(str(exc), 2000)}")
        return 1
    if mismatched is not None:
        print(f"  Dataerai: the sign-in is NOT valid: {shown(mismatched, 3000)}")
        return 1
    print(f"  Dataerai: signed in at {person.origin} as {shown(account.said(), 200)}, the "
          f"account {person.username} is bound to")
    print(f"           sign-in store {person.store.path}")
    return code


def _unbind(username: str) -> int:
    """``nimbus login unbind=<username>``: forget which Dataerai account ``username`` is, at this host.

    A step of its own, asked for by name and confirmed by typing the
    username: a binding is never replaced as a side effect of a sign-in.
    The person's sign-in is signed out of this PC, and their next login
    binds again, in the open.
    """
    from ..catalog.backends import dataerai_personal as personal
    from ..catalog.config import shown
    from ..metadata.operator import dataerai_binding, unbind_dataerai

    config = _personal_config()
    if config is None:
        return 2
    origin = personal.host_origin(config.host)
    bound = dataerai_binding(read_users().get(username), origin)
    if bound is None:
        print(f"{username} is not bound to a Dataerai account at {origin}; nothing to unbind.")
        return 1
    was = personal.Account(id=bound["user_id"], name=bound["name"])
    print(f"nimbus user {username!r} is bound to the Dataerai account "
          f"{shown(was.said(), 200)} at {origin}.")
    print("  Unbinding lets the next account that signs in as them be bound in its place.")
    try:
        answer = input(f"  Type the username ({username}) to unbind: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer != username:
        print("not unbound.")
        return 1
    try:
        unbind_dataerai(username, origin)
    except OSError as exc:
        print(f"not unbound: the user registry could not be written ({type(exc).__name__}).")
        return 1
    print(f"unbound {username} at {origin}.")
    done = personal.sign_out(username)
    print(done.said())
    session = read_session()
    if session is not None and session.get("username") == username:
        end_session()
        personal.cancel_scheduled_sign_out()
        print(f"logged out {username}")
    return 0 if done.clean else 1


def logout(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="End the current session. With personal sign-in, sign the person "
        "out of Dataerai on this PC first. Status 1 where a sign-in could not be removed."
    )
    parser.add_argument(
        "--expired", action="store_true",
        help="sign out of Dataerai whatever no live session is using, and end nothing "
        "that is live: what the job scheduled at login runs when the booking ends",
    )
    args = parser.parse_args(argv)
    if args.expired:
        return _sign_out_expired()

    session = read_session()
    left = _still_there(_sign_out_at_logout(session))
    if end_session():
        print(f"logged out {session['username'] if session else ''}".strip())
    else:
        print("nobody was logged in")
    if left:
        # The session is ended; the credential is not gone, and that is
        # said as what it is, with where it lies, and by the status.
        _say_still_there(left, "NOT signed out of Dataerai: the session is ended, but a "
                               "sign-in could not be removed from this PC.")
        print("  Remove what is named above by hand. No login is taken on this PC until it "
              "is gone.")
        return 1
    return 0


def _stores_exist() -> bool:
    from ..metadata import operator

    return (operator.SESSION_PATH.parent / "dataerai").is_dir()


def _sign_out_at_logout(session: dict | None) -> list:
    """Sign out of Dataerai whoever holds a sign-in on this PC: the session's person, and any left over.

    Whatever the configuration says now, and whether or not the instance
    can be reached: a sign-in made for a session does not outlive it. The
    session's person is signed out whether or not a sign-in file is in
    their store: a daemon left running for them holds the sign-in too. The
    sign-out scheduled for the booking's end is taken back, **before the
    others are signed out and not after**: taking it back stops the job
    where it is running, and a job stopped in the middle held the login
    lock, so the stores it had not come to were skipped here as a login's
    and then left by the job too, with status 0. Stopped first, its lock is
    gone with it and this logout signs out what it left. (The session's own
    person first of all, so that the timer is still there if this logout
    is ended before it has done that.) What was done, for each. Only where
    a store exists, so a site without personal sign-in imports nothing here.
    """
    if not _stores_exist():
        return []
    from ..catalog.backends import dataerai_personal

    results = []
    username = session.get("username") if session else None
    if isinstance(username, str):
        results.append(dataerai_personal.sign_out(username))
        if results[-1].held or not results[-1].clean or results[-1].daemon != "none":
            print(results[-1].said())
    dataerai_personal.cancel_scheduled_sign_out()
    for done in dataerai_personal.sign_out_others(None):
        print(done.said())
        results.append(done)
    return results


def _sign_out_expired() -> int:
    """``nimbus logout --expired``: sign out every store no live session is using. 1 where one could not be.

    Ends no session and touches no live one's sign-in, so it is safe
    whenever it runs: after the booking it was scheduled for was extended,
    or after another person logged in, it finds nothing of theirs to do.
    """
    if not _stores_exist():
        return 0
    from ..catalog.backends import dataerai_personal

    results = dataerai_personal.sign_out_expired()
    if results is None:
        # A login is under way and has been for longer than a sign-in
        # takes: it signed everyone else out before it began, and what is
        # in its person's store is its own to keep or to remove.
        print("Nothing was signed out: a nimbus login is under way on this PC, and the "
              "sign-in it is making is not an ended session's. That login signed out "
              "everyone else before it began.")
        return 1
    for done in results:
        print(done.said())
    left = _still_there(results)
    if left:
        _say_still_there(left, "A Dataerai sign-in that no live session is using could "
                               "not be removed from this PC.")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
