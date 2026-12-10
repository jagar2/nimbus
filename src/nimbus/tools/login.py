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
    nimbus login unbind=tpm           # an administrator's: forget which Dataerai account tpm is

In order, and a failure at any step starts no session: the project must be
one of the site's list; everyone else's sign-in on this PC is signed out; the
person is signed in with Dataerai's own ``dataerai auth login --server
<host>`` into a store of their own, unless a sign-in that still holds is
there; the instance is asked whose the sign-in is, and that account must be
the one the registry binds the person to, or, the first time, the person
confirms the binding by typing ``yes``; then the session starts. See
``catalog/backends/dataerai_personal.py``. Off, this module does what it
always did, and ``project=`` is an unknown setting.
"""

from __future__ import annotations

import argparse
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


def _prompt_new(username: str) -> dict[str, str]:
    """Ask for the fields a new user needs.

    Email is required and ORCID is not: email is the genuinely unique one,
    where two people share a name and initials collide. ORCID is better still
    for anyone outside the institute, but it cannot be made mandatory for
    somebody who does not have one.
    """
    print(f"No user {username!r} in the registry. Creating one.")
    entry: dict[str, str] = {}

    entry["name"] = input("  full name: ").strip()
    if not entry["name"]:
        raise ValueError("a full name is required")

    entry["email"] = input("  email: ").strip()
    if "@" not in entry["email"]:
        raise ValueError(f"{entry['email']!r} does not look like an email address")

    orcid = input("  ORCID (optional, press enter to skip): ").strip()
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


def _sign_out_leftovers(keep: str | None, *, keep_live: bool = False) -> None:
    """Sign out whoever else holds a Dataerai sign-in on this PC, and an ended session's own.

    Only where a store exists at all, so a site that never turned personal
    sign-in on imports nothing here.
    """
    from ..metadata import operator

    if not (operator.SESSION_PATH.parent / "dataerai").is_dir():
        return
    from ..catalog.backends import dataerai_personal

    ended = dataerai_personal.end_expired_session()
    if ended is not None:
        print(f"The earlier session had ended. {ended.said()}")
    if keep is None and keep_live:
        # A live session's own sign-in is that session's, and stays.
        session = read_session()
        if session is not None and not session["expired"]:
            keep = session.get("username")
    for done in dataerai_personal.sign_out_others(keep):
        print(done.said())


def main(argv: list[str] | None = None) -> int:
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
    if personal:
        config = _personal_config()
        if config is None:
            return 2
        project = _chosen_project(pairs)
        if project is None:
            return 2
    # Whoever was here before is signed out of Dataerai before anything
    # else is done, whether or not this login then succeeds. A person's own
    # stored sign-in is kept only where their own session is still live (a
    # login that extends a booking): one left behind with no session, or
    # with an ended one, is nobody's to pick up by typing a username.
    current = read_session()
    extends = (current is not None and not current["expired"]
               and current.get("username") == username)
    _sign_out_leftovers(username if extends else None)

    users = read_users()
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
            entry = _prompt_new(username)
        except (ValueError, EOFError, KeyboardInterrupt) as exc:
            print(f"\nnot created: {exc or 'cancelled'}")
            return 1
        where = write_user(username, entry)
        print(f"registered in {where}")

    if personal:
        account = _sign_in_personal(config, username, entry, pairs.get("signin", "device"))
        if account is None:
            return 1
        session = start_session(username, walltime, project=project.name)
    else:
        session = start_session(username, walltime)
    print(f"\nlogged in for {timedelta(seconds=session['walltime_s'])}")
    _describe(username, entry)
    if personal:
        from ..catalog.config import shown

        print(f"  Dataerai: signed in as {shown(account.said(), 200)}")
        print(f"  project → {project.name} (project {project.project}, parent "
              f"collection {project.collection})")

    from ..runs.storage import DATA_ROOT_ENV_VAR
    import os

    root = os.environ.get(DATA_ROOT_ENV_VAR)
    if root:
        print(f"  data →   {root}/{username}/")
    return 0


# --- personal sign-in ----------------------------------------------------------------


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


def _read_pat() -> str:
    """The person's own token from standard input: not echoed at a terminal, one line from a pipe.

    Never an argument and never a variable: either is read by anyone who can
    list this PC's processes, and a shell keeps both in its history.
    """
    import getpass

    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("  your Dataerai personal access token (not shown): ").strip()
    return (sys.stdin.readline() if sys.stdin is not None else "").strip()


def _sign_in_personal(config, username: str, entry: dict, method: str):
    """Sign ``username`` in to Dataerai as themselves, and hold the sign-in to their binding.

    The account the sign-in is (``dataerai_personal.Account``), or ``None``
    with the reason said and no session to be started. A sign-in refused
    here is signed out of the store again before this returns.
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
            print(personal.sign_out(username).said())

    try:
        store = personal.store_for(username, create=True)
    except (SignInError, OSError) as exc:
        refused(exc, sign_out=False)
        return None

    # A sign-in that still holds is kept: the person is not asked again.
    account = None
    if personal.holds_sign_in(username):
        try:
            account = personal.account_of(config, personal.store_token(store, config.host))
        except (SignInError, DataeraiError, CatalogConfigError):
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
            personal.sign_in(store, config.host, method, pat=pat)
            pat = None
            account = personal.account_of(config, personal.store_token(store, config.host))
        except (SignInError, DataeraiError, CatalogConfigError) as exc:
            refused(exc, sign_out=True)
            return None
        except (EOFError, KeyboardInterrupt):
            refused("cancelled", sign_out=True)
            return None

    bound = dataerai_binding(entry, origin)
    if bound is not None:
        if bound["user_id"] != account.id:
            # D17: nothing is sent with it, both are named, and it is signed out.
            print("\nnot logged in: " + personal.mismatch(username, bound, account, origin))
            print(personal.sign_out(username).said())
            return None
        return account

    # The first sign-in: trust on first use, in the open, and never two
    # nimbus users for one Dataerai account.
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
    try:
        answer = input("  Bind them? Type yes to bind: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer != "yes":
        refused("the binding was not confirmed, so nothing was bound.", sign_out=True)
        return None
    try:
        where = bind_dataerai(username, origin, account.id, account.name)
    except (RuntimeError, OSError) as exc:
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

    _sign_out_leftovers(None, keep_live=True)
    code = _show_current()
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
    try:
        person = personal.person_for(config)
        account = personal.account_of(config, personal.store_token(person.store, config.host))
        if account.id != person.user_id:
            raise SignInError(personal.mismatch(
                person.username, {"user_id": person.user_id, "name": person.account_name},
                account, person.origin))
    except (SignInError, DataeraiError, CatalogConfigError) as exc:
        print(f"  Dataerai: the sign-in is NOT valid: {shown(str(exc), 2000)}")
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
    unbind_dataerai(username, origin)
    print(f"unbound {username} at {origin}.")
    print(personal.sign_out(username).said())
    session = read_session()
    if session is not None and session.get("username") == username:
        end_session()
        print(f"logged out {username}")
    return 0


def logout(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="End the current session. With personal sign-in, sign the person "
        "out of Dataerai on this PC first."
    )
    parser.parse_args(argv)

    session = read_session()
    _sign_out_at_logout(session)
    if end_session():
        print(f"logged out {session['username'] if session else ''}".strip())
        return 0
    print("nobody was logged in")
    return 0


def _sign_out_at_logout(session: dict | None) -> None:
    """Sign out of Dataerai whoever holds a sign-in on this PC: the session's person, and any left over.

    Whatever the configuration says now, and whether or not the instance
    can be reached: a sign-in made for a session does not outlive it. Only
    where a store exists, so a site without personal sign-in imports
    nothing here.
    """
    from ..metadata import operator

    if not (operator.SESSION_PATH.parent / "dataerai").is_dir():
        return
    from ..catalog.backends import dataerai_personal

    username = session.get("username") if session else None
    if isinstance(username, str) and dataerai_personal.holds_sign_in(username):
        print(dataerai_personal.sign_out(username).said())
    for done in dataerai_personal.sign_out_others(None):
        print(done.said())


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
