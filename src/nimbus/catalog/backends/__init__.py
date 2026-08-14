"""Catalog backends. Only ``memory`` needs no instance."""

from .base import CatalogBackend
from .memory import MemoryCatalog

__all__ = ["CatalogBackend", "MemoryCatalog"]
