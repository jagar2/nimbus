"""Ports that other tests in the same session cannot steal.

Three test files have now hit the same race, in two forms:

* a helper binds to ``tcp://127.0.0.1:*``, reads the OS-assigned port, closes
  the socket and rebinds that number later — between the close and the rebind,
  another test's ``*`` bind can be handed the same port;
* a helper wants a port that is *definitely closed*, to prove a connection is
  refused, and another test binds it during the window.

Both come from drawing on the **ephemeral range**, which is exactly the range
``bind("*")`` allocates from. Choosing outside it makes the collision
impossible rather than unlikely: nothing in this suite binds a fixed port, so
if the OS will never assign a number, no other test can hold it.

This matters more than it looks. A flaky test teaches people to re-run rather
than read, and the next real failure gets the same treatment.
"""

from __future__ import annotations

import random
import socket

#: Below the ephemeral range on every platform this runs on (Linux starts at
#: 32768, macOS and Windows at 49152), and above the privileged range and the
#: ports nimbus itself uses for microscope servers (7001, 7002).
_LOW, _HIGH = 20000, 30000


def _is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def reserved_port() -> int:
    """A free port the OS will not hand to anybody else's ``bind("*")``.

    Verified free at the moment of return. That check is not what makes it
    safe — being outside the ephemeral range is — but it catches a port some
    unrelated process on the machine already holds.
    """
    for _ in range(100):
        port = random.randint(_LOW, _HIGH)
        if _is_free(port):
            return port
    raise RuntimeError(
        "no free port in %d-%d after 100 tries; something on this machine is "
        "holding an implausible number of them" % (_LOW, _HIGH)
    )


def closed_port() -> int:
    """A port nothing is listening on, for proving a connection is refused.

    **Do not use this to choose a server's port.** It is free *now*; the point
    is that it stays that way, which only holds because it is outside the
    range ``bind("*")`` draws from. A server should call `reserved_port` and
    keep its binding.
    """
    return reserved_port()
