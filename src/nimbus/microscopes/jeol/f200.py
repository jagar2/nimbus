"""JEOL JEM-F200.

Instrument-specific knowledge lives here as class constants; behaviour comes
from ``JEOLMicroscopeBase``. Same shape as ``tfs/themis.py``.
"""

from __future__ import annotations

from ..transport import Transport, resolve_host
from ..tfs.transport import ZMQTransport
from .base import JEOLMicroscopeBase
from .models import F200


class F200Microscope(JEOLMicroscopeBase):
    """JEM-F200: field-emission, 5-axis stage.

    Which *kind* of FEG this instrument reports is not yet known — it may be a
    generic type 3 or an ARM200F-family index, and that answer decides whether
    ``GUN3.GetEmissionCurrentValue()`` works and therefore whether dose is
    recordable. ``MODEL.expected_gun_types`` accepts both for now; narrow it
    once the instrument has been read, so a genuinely wrong gun is caught.
    """

    MODEL = F200

    #: Unmeasured. JEOL's detector code reshapes width-first, so a transpose
    #: is likely — but the value must be established by acquiring a frame with
    #: a known feature, not guessed. Phase 3B.
    HAADF_ROT90_K: int = 0

    @classmethod
    def connect(cls, host: str | None = None, port: int = 7002) -> "F200Microscope":
        """Connect to a running JEOL server and verify it is an F200.

        Raises ``GunMismatchError`` if the server was started with a different
        ``--model``, or if the instrument reports a gun this model does not
        expect.
        """
        return cls(ZMQTransport(host=resolve_host(host), port=port))

    def __init__(self, transport: Transport, *, verify_gun: bool = True):
        super().__init__(transport, verify_gun=verify_gun)
