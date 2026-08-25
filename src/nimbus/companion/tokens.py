"""The shared secret between a companion and the kernel that relays for it.

Small and dependency-free on purpose: the *kernel* half of this pair imports
it (``attend()`` reads the token file so a local notebook stays zero-config),
and the kernel is a scope-PC Python that has never heard of FastAPI.

What this is for, and what it is not. The companion is a single-operator tool,
run on a workstation and reached from a laptop through an SSH port forward —
that is a product decision, not an oversight, and it is why there are no user
accounts here. The residual risk it *does* close is impersonation of the
relay: anything that can reach the HTTP port can otherwise call
``/api/kernel/commands``, be handed the operator's queued moves, and report
them done while the microscope never hears about it. An opaque token, readable
by the same user on the same machine, is exactly proportionate to that: the
kernel needs no configuration, and a host on the LAN cannot pretend to be it.
"""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path
from typing import Optional

# Peers allowed to call /api/kernel/* without presenting the token. The kernel
# normally runs on the same workstation as the companion, and requiring a
# shared secret between two processes one ``python -m`` apart would make the
# common case worse without making the port-forwarded case safer.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

KERNEL_TOKEN_HEADER = "X-Kernel-Token"

# Overrides the default location; both halves read it, so a test (or a second
# companion on one machine) can keep its own.
TOKEN_FILE_ENV = "NIMBUS_COMPANION_TOKEN_FILE"


def generate_kernel_token() -> str:
    return secrets.token_urlsafe(24)


def kernel_token_path() -> Path:
    """Where the kernel looks for the companion's relay token.

    ``~/.nimbus/companion-kernel-token`` when a home directory is writable —
    the kernel and the companion run as the same user on the same workstation,
    so the filesystem *is* the handshake and nobody has to paste a secret into
    a notebook. Falls back to the temp directory for the read-only-home case
    (a locked-down scope PC login, a container).
    """
    override = os.environ.get(TOKEN_FILE_ENV)
    if override:
        return Path(override)
    try:
        home = Path.home() / ".nimbus"
        home.mkdir(parents=True, exist_ok=True)
        return home / "companion-kernel-token"
    except Exception:  # noqa: BLE001 — no writable home; temp is good enough
        return Path(tempfile.gettempdir()) / "nimbus-companion-kernel-token"


def write_kernel_token(token: str, path: Optional[Path] = None) -> Optional[Path]:
    """Publish the token for a same-user kernel to read, mode 0600.

    Returns the path written, or ``None`` if it could not be written — the
    companion still starts, and the operator can paste the token it logged.
    """
    target = kernel_token_path() if path is None else Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Created with the right mode from the start rather than chmod-ed a
        # moment after being world-readable.
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token)
        return target
    except Exception:  # noqa: BLE001
        return None


def read_kernel_token(path: Optional[Path] = None) -> Optional[str]:
    """The token a local companion left for us, or ``None`` if unreadable.

    Never raises: a missing file is the ordinary case (no companion running,
    or one started with ``--no-kernel-auth``), and the loop that calls this is
    inside a microscope session.
    """
    try:
        target = kernel_token_path() if path is None else Path(path)
        token = target.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return None
    return token or None


def is_loopback(host: Optional[str]) -> bool:
    """Is this peer on the same machine?

    A string comparison against the socket's peer address, deliberately not
    anything the caller asserts about itself: a forwarded port presents the
    tunnel's local end, and ``X-Forwarded-For`` is a request body with a fancy
    name.
    """
    if not host:
        return False
    host = host.strip().lower()
    if host.startswith("::ffff:"):  # IPv4-mapped IPv6, as uvicorn reports it
        host = host[len("::ffff:"):]
    return host in LOOPBACK_HOSTS
