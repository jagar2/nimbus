"""Catalog backends. Only ``memory`` needs no instance.

``backend_for`` is the one place a configuration becomes a backend, so the
choice ``NIMBUS_CATALOG_BACKEND`` makes is made once, the same way for a run's
own deposit and for ``nimbus deposit``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import CatalogBackend
from .memory import MemoryCatalog

if TYPE_CHECKING:
    from ..config import CatalogConfig

__all__ = ["CatalogBackend", "MemoryCatalog", "backend_for"]


def backend_for(config: "CatalogConfig") -> CatalogBackend:
    """The backend ``config.backend`` names, constructed and not yet used.

    Never a fallback: a name that is not ``kadi`` or ``dataerai`` cannot reach
    here, since ``CatalogConfig.from_env`` refuses it, and a configuration built
    by hand with another name is refused here rather than sent to Kadi.
    """
    if config.backend == "kadi":
        from .kadi import KadiCatalog

        return KadiCatalog(config)
    if config.backend == "dataerai":
        if config.dataerai_personal:
            # A person's backend: their own sign-in, into their session's
            # project (``dataerai_personal``). Raises where nobody is logged
            # in with one; nothing is sent then.
            from . import dataerai_personal

            return dataerai_personal.backend(config)
        from .dataerai import DataeraiCatalog

        return DataeraiCatalog(config)
    raise ValueError(f"no catalogue backend is called {config.backend!r}")
