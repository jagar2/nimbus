"""JEOL ARM200F.

Exists so the model abstraction has more than one implementation. A capability
layer with a single model is not a capability layer — it is hardcoding with
extra steps — and the differences below are exactly the ones that would
otherwise have been baked into the F200 path as assumptions.
"""

from __future__ import annotations

from ..transport import Transport, resolve_host
from ..tfs.transport import ZMQTransport
from .base import JEOLMicroscopeBase
from .models import ARM200F


class ARM200FMicroscope(JEOLMicroscopeBase):
    """ARM200F: field-emission, 6-axis stage.

    Covers both the thermal and cold FEG variants deliberately. The gun is
    reported by the instrument (``GUN3.GetGunTypeEx()`` → 11/12, or 19/20 for
    the Slim), so cold versus thermal is never a configuration question — and
    the answer feeds NXem's required ``emitter_type`` directly.

    Two documented differences from the F200:

    * **6-axis stage.** ``GetPosEx``/``GetStatusEx``/``SetRotation`` are noted
      "ARM200F or later, 6-axis compatible". nimbus's ``StagePosition`` is
      5-axis, so the rotation axis is read but has nowhere to go yet; recording
      it needs a types change, which is not this phase's business.
    * **Gun current getters work.** ``GetEmissionCurrentValue`` is documented
      for ARM200F, so dose is expected to be available here even where it may
      not be on the F200.
    """

    MODEL = ARM200F

    # HAADF_ROT90_K is derived from ``ARM200F.haadf_rot90_k`` in models.py;
    # setting it here raises. See JEOLMicroscopeBase.__init_subclass__.

    @classmethod
    def connect(cls, host: str | None = None, port: int = 7002) -> "ARM200FMicroscope":
        return cls(ZMQTransport(host=resolve_host(host), port=port))

    def __init__(self, transport: Transport, *, verify_gun: bool = True):
        super().__init__(transport, verify_gun=verify_gun)
