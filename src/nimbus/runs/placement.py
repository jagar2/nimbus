"""Where a run belongs in Dataerai by its manifest, and when it is not deposited.

**A run already deposited somewhere is not deposited somewhere else**, in
either mode. The rule is stated whole in ``tools/deposit.py`` (the command
that applies it for a person) and is held here because a resumed run's own
teardown applies it too (``runs/storage.py``): this module is imported by
both and imports neither, so neither binds the other's names. Nothing of the
catalogue is imported until a function is called.
"""

from __future__ import annotations

from collections.abc import Callable


def _manifest_place(manifest: dict) -> object:
    """The Dataerai place a manifest names: its ``dataerai``, or else where its own deposit says the record was made.

    Whether or not that deposit failed: an outcome names a place beside an
    error only where the record was made there before the failure
    (``runs.storage.deposit_run``).
    """
    place = manifest.get("dataerai")
    if place is None:
        deposit = manifest.get("deposit")
        if isinstance(deposit, dict):
            place = deposit.get("dataerai")
    return place


def _was_deposited(manifest: dict) -> bool:
    """Whether the manifest's own deposit says a record of the run exists: it names one.

    An outcome names a record beside an error where the record was made
    before the failure, or by an earlier deposit of a run since resumed.
    """
    deposit = manifest.get("deposit")
    return bool(isinstance(deposit, dict) and deposit.get("identifier"))


def _placement(manifest: dict, project: str | None = None, *,
               say: Callable[..., object] | None = print) -> tuple[dict | None, str | None]:
    """Whom the manifest says the run belongs to and where, and why it is not deposited, where it is not.

    The first is what ``deposit_run`` is given with personal sign-in on
    (``acquired_by``, ``dataerai``), and ``None`` with it off. The second is
    a refusal made here, before anything is sent, by the rule of
    ``tools/deposit.py``'s docstring: **a run already deposited somewhere is
    not deposited somewhere else.**

    Says, before anything is sent, how the place was chosen where that is
    not the obvious way: a session whose project is another, a run someone
    else acquired, a manifest that names no project. What else stops the
    deposit is not said here; ``deposit_run`` reports it as the failure it
    is. ``say`` is what says it. A resumed run's own teardown asks for the
    refusal alone (``say=None``): the manifest and the configuration decide
    that, so the session is not read, nobody is signed out and no lock is
    waited for.
    """
    import os

    place = _manifest_place(manifest)
    if os.environ.get("NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN", "") in ("", "0"):
        if project is not None:
            return None, ("--project names a project of the site's list, for a deposit with "
                          "personal sign-in to Dataerai, which is not on "
                          "(NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN). Nothing was sent.")
        return None, _refusal_of_another_place(place)
    placement = {key: manifest[key] for key in ("acquired_by",) if key in manifest}
    if place is not None:
        placement["dataerai"] = place
    try:
        from ..catalog import CatalogConfig
        from ..catalog.backends import dataerai_personal
        from ..catalog.config import (
            DATAERAI_PROJECTS_FILE_ENV_VAR,
            read_dataerai_projects,
            shown,
        )

        config = CatalogConfig.from_env()
        if config is None or not config.dataerai_personal:
            if project is not None:
                return None, ("--project is for a deposit into Dataerai with personal "
                              "sign-in, which this configuration is not. Nothing was sent.")
            return None, _refusal_of_another_place(place)
        if project is not None:
            named = read_dataerai_projects().get(project)
            if named is None:
                return placement, (
                    f"--project {shown(project, 64)} is not in the site's list of Dataerai "
                    "projects. Nothing was sent.")
            asked = {"host": dataerai_personal.host_origin(config.host),
                     "project_name": named.name, "project": named.project,
                     "collection": named.collection}
            if place is None:
                placement["dataerai"] = asked
                if say is not None:
                    say(f"  into the project {named.name}, as --project says; the manifest "
                        "named none, and records it from now on")
            elif not (isinstance(place, dict)
                      and str(place.get("project", "")).lower() == named.project
                      and str(place.get("collection", "")).lower() == named.collection):
                return placement, (
                    "the run's manifest already names the Dataerai place it belongs in, and "
                    f"it is not the project {named.name} that --project names. nimbus does "
                    "not deposit a run a second time somewhere else; a record is moved in "
                    "Dataerai itself. Nothing was sent.")
        elif place is None and _was_deposited(manifest):
            return placement, (
                "this run was deposited before (as "
                f"{shown(str(manifest['deposit']['identifier']), 120)}) and its manifest "
                "does not say into which Dataerai project: it was deposited with this PC's "
                "shared credential (personal sign-in off), or into another catalogue. The "
                "session's project may not be where it lies, and nimbus does not deposit a "
                "run a second time somewhere else. Say where it belongs, by a name of the "
                "site's list: nimbus deposit <run> --project <name>. If it lies in the "
                "project and parent collection this PC deposited into then "
                "(NIMBUS_CATALOG_DATAERAI_PROJECT and NIMBUS_CATALOG_DATAERAI_COLLECTION as "
                "they were set), that place has to be in the site's list "
                f"({DATAERAI_PROJECTS_FILE_ENV_VAR}) under a name first: an administrator "
                "adds it. If it was never deposited into this Dataerai instance, name the "
                "project it is to go into. Nothing was sent.")
        if say is None:
            return placement, None
        ended = dataerai_personal.end_expired_session()
        if ended is not None:
            say(f"  The session had ended. {ended.said()}")
        person = dataerai_personal.person_for(config, placement)
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return placement, None
    say(f"  as {person.username}, into the project {person.project.name} (project "
        f"{person.project.project}, parent collection {person.project.collection})")
    for note in person.notes:
        say(f"  note: {note}")
    return placement, None


def _refusal_of_another_place(place: object) -> str | None:
    """With personal sign-in off: why a run whose manifest names another Dataerai place is not deposited; else ``None``.

    The manifest's place was recorded with personal sign-in on. With it off
    a deposit goes to the PC-wide place, and where that is not the
    manifest's the run would be deposited a second time, there, with the
    manifest still naming the first. A configuration that is not Dataerai's,
    or is wrong, is not judged here: ``deposit_run`` says what it does.
    """
    if not isinstance(place, dict):
        return None
    try:
        from ..catalog import CatalogConfig
        from ..catalog.backends.dataerai_signin import origin, origin_text
        from ..catalog.config import dataerai_server, shown

        config = CatalogConfig.from_env()
        if config is None or config.backend != "dataerai" or config.dataerai_personal:
            return None
        server = dataerai_server(config.host)
        here = (server.scheme, server.hostname.lower(), server.port)
        there = origin(place["host"]) if isinstance(place.get("host"), str) else None
        same_host = place.get("host") is None or here == there
        same_place = (
            str(place.get("project", "")).lower() == (config.dataerai_project or "").lower()
            and str(place.get("collection", "")).lower()
            == (config.dataerai_collection or "").lower())
    except Exception:  # noqa: BLE001 - the deposit itself reports what is wrong
        return None
    if same_host and same_place:
        return None
    name = place.get("project_name")
    named = f" {shown(name, 64)!r}" if isinstance(name, str) and name else ""
    where = shown(origin_text(*here), 200)
    belongs = (
        f"the run's manifest says it belongs in the Dataerai project{named} "
        f"({shown(str(place.get('project')), 40)}, parent collection "
        f"{shown(str(place.get('collection')), 40)})")
    if not same_host:
        # Another instance: no setting of the project and collection alone
        # sends it there.
        instance = (shown(origin_text(*there), 200) if there is not None
                    else "an instance its manifest does not name as an address")
        return (
            f"{belongs} of the Dataerai instance {instance}, recorded with personal "
            f"sign-in on, and NIMBUS_CATALOG_HOST is {where}. Depositing it here would make "
            "a second record of the run, in another instance. Deposit it with "
            "NIMBUS_CATALOG_HOST set to the manifest's instance, and there either with "
            "personal sign-in on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1 and nimbus "
            "login) or with NIMBUS_CATALOG_DATAERAI_PROJECT and "
            "NIMBUS_CATALOG_DATAERAI_COLLECTION set to the manifest's project and parent "
            "collection. Nothing was sent.")
    return (
        f"{belongs}, recorded with personal sign-in on, "
        f"and this PC now deposits into another place ({where}, "
        "NIMBUS_CATALOG_DATAERAI_PROJECT and NIMBUS_CATALOG_DATAERAI_COLLECTION). Depositing "
        "it there would make a second record of the run. Deposit it with personal sign-in "
        "on (NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN=1 and nimbus login), or set the two "
        "variables to the manifest's project and parent collection, which are given above. "
        "Nothing was sent.")
