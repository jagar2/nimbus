"""Optional dependencies, and how their absence is reported.

nimbus splits into two halves that run in different places. **Acquisition** —
client, transport, snapshot, Zarr sink — needs numpy and pyzmq and nothing
else. **Analysis** — particle finding, autofocus fitting, cross-correlation
alignment — needs opencv, scikit-learn, scikit-image and scipy, and decides
*where to point the beam* rather than doing any pointing.

The split is a deployment constraint. A microscope PC is frequently a machine
you cannot pip-install onto freely: offline, locked down, or simply not yours
to change. Making the sklearn stack mandatory in order to move one HAADF frame
put the package out of reach of exactly the machines it exists to talk to.

Absence must be *named*. A bare ``ModuleNotFoundError: No module named 'cv2'``
on an instrument PC, mid-session, is a puzzle; ``pip install nimbus[analysis]``
is an instruction.

The analysis split is the founding case, but the mechanism is generic: any
optional extra (``companion``, and eventually dependencies that are not
pip-installable at all, where ``install_hint`` replaces the pip line) reports
its absence the same way.
"""

from __future__ import annotations

EXTRA = "analysis"


class MissingOptionalDependency(ImportError):
    """An optional dependency is not installed."""


class MissingAnalysisDependency(MissingOptionalDependency):
    """An analysis-only dependency is not installed.

    Subclasses ``ImportError`` so existing ``except ImportError`` handlers
    keep working, and so the failure still reads as what it is.
    """


def missing(
    feature: str,
    exc: BaseException,
    *,
    extra: str = EXTRA,
    install_hint: str | None = None,
) -> MissingOptionalDependency:
    """Build the error for an optional import that failed.

    ``feature`` names what the caller was trying to do, so the message says
    which capability is unavailable rather than only which module is absent.
    ``extra`` picks the pyproject extra to blame; ``install_hint`` replaces
    the default pip line for dependencies that cannot be pip-installed. The
    ``analysis`` extra keeps its dedicated exception class and message tail
    so existing handlers and operator habits are undisturbed.
    """
    if install_hint is None:
        install_hint = f"Install them with:\n\n    pip install 'nimbus[{extra}]'"

    parts = [
        f"{feature} needs the optional '{extra}' dependencies, which are not "
        f"installed ({exc}). {install_hint}"
    ]
    if extra == EXTRA:
        parts.append(
            "Acquisition does not need them — they are only required to analyse "
            "images, so they can be installed on a different machine from the one "
            "attached to the instrument."
        )

    error = MissingAnalysisDependency if extra == EXTRA else MissingOptionalDependency
    return error("\n\n".join(parts))
