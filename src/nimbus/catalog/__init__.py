"""Catalog and ELN seam.

Records are built from the NXem tree and written through a backend protocol,
never by importing a catalog client at the call site.
"""

from .backends.base import CatalogBackend
from .backends.memory import MemoryCatalog
from .config import PAT_ENV_VAR, CatalogConfig
from .record import (
    CatalogRecord,
    extras_from_tree,
    make_identifier,
    record_from_tree,
    term_iri_for,
)

__all__ = [
    "CatalogBackend",
    "CatalogConfig",
    "CatalogRecord",
    "MemoryCatalog",
    "PAT_ENV_VAR",
    "extras_from_tree",
    "make_identifier",
    "record_from_tree",
    "term_iri_for",
]
