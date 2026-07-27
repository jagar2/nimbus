"""Browser live view for a remotely driven STEM.

``CompanionView`` is a ``LiveView``-compatible sink that publishes acquired
frames out of the kernel over ZMQ; the companion server (``python -m
nimbus.companion``) picks them up and serves them to a browser.

Two loops drive it from the kernel:

* ``mirror`` — acquire and publish, one way. No command path at all; the
  fallback when you want a live view and nothing else.
* ``attend`` — the same loop plus the command relay: between frames it pulls
  whatever the browser has queued and executes it here, on the one thread that
  owns the microscope.

The server half needs the optional extra: ``pip install nimbus[companion]``.
"""

from .attend import attend
from .mirror import mirror
from .publisher import CompanionView

__all__ = ["CompanionView", "attend", "mirror"]
