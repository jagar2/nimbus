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

import os
import warnings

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


def operator_directory() -> str | None:
    """The operator's directory token, or ``None`` for the flat layout.

    Validated against the identifier rule the rest of the package uses, so a
    token that would be refused as a path component fails here with a message
    about the token rather than later with one about a directory.
    """
    from .conventions import _CATALOG_IDENTIFIER_RE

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
