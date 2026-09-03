"""Which nimbus wrote this file.

    program_name = "nimbus"
        @version = "2.0.0"
    nimbus/source_revision = "e4824e7-dirty"

**Found missing 2026-09-03**, by looking for it in a real archive while
deciding whether to tag the repository for the paper. Nothing in any archive
named the software that produced it — only ``conventions_version``, which is the
*schema* version and does not move when the code does. So "this dataset was
produced by nimbus 2.0.0" was unprovable from the dataset, which is the one
place it needs to be provable.

``program_name`` with a ``@version`` attribute is where NeXus already puts this,
in the ``NXentry`` base class. NXem does not mention it, so it is inherited
rather than required — which is why nothing complained.

**The revision includes a dirty flag, and that is the point.** nimbus is run
from an editable install on both control PCs, so uncommitted changes are normal
during development. A bare commit hash from a dirty tree is a false statement
about what produced the file: it names code that is not what ran.
"""

from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path


def program_version() -> str:
    """The package version. Always available -- it is a module constant."""
    from .. import __version__

    return __version__


@lru_cache(maxsize=1)
def source_revision() -> str | None:
    """Short git revision of the source tree, ``-dirty`` if modified.

    ``None`` when it cannot be determined -- an installed wheel with no
    repository, or no git. Absent is correct there; a guess would be worse than
    silence, because a wrong revision cannot be detected downstream.

    Cached: it cannot change within a process, and this is on the archiving
    path.
    """
    try:
        package_root = Path(__file__).resolve().parent.parent
    except OSError:
        return None

    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(
                ("git", "-C", str(package_root), *args),
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    revision = git("rev-parse", "--short", "HEAD")
    if not revision:
        return None

    # `status --porcelain` covers staged, unstaged and untracked. Untracked
    # files are included deliberately: a module that exists only in the working
    # tree still shapes what ran.
    dirty = git("status", "--porcelain")
    if dirty is None:
        return f"{revision}+unknown"
    return f"{revision}-dirty" if dirty else revision
