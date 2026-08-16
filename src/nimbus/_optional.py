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
"""

from __future__ import annotations

EXTRA = "analysis"


class MissingAnalysisDependency(ImportError):
    """An analysis-only dependency is not installed.

    Subclasses ``ImportError`` so existing ``except ImportError`` handlers
    keep working, and so the failure still reads as what it is.
    """


def missing(feature: str, exc: BaseException) -> MissingAnalysisDependency:
    """Build the error for an analysis import that failed.

    ``feature`` names what the caller was trying to do, so the message says
    which capability is unavailable rather than only which module is absent.
    """
    return MissingAnalysisDependency(
        f"{feature} needs the optional '{EXTRA}' dependencies, which are not "
        f"installed ({exc}). Install them with:\n\n"
        f"    pip install 'nimbus[{EXTRA}]'\n\n"
        "Acquisition does not need them — they are only required to analyse "
        "images, so they can be installed on a different machine from the one "
        "attached to the instrument."
    )
