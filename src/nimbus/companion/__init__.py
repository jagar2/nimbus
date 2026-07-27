"""Browser live view for a remotely driven STEM.

``CompanionView`` is a ``LiveView``-compatible sink that publishes acquired
frames out of the kernel over ZMQ; the companion server (``python -m
nimbus.companion``) picks them up and serves them to a browser. ``mirror`` is
the standalone acquire-and-publish loop.

The server half needs the optional extra: ``pip install nimbus[companion]``.
"""

from .mirror import mirror
from .publisher import CompanionView

__all__ = ["CompanionView", "mirror"]
