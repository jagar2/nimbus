"""NXem: a backend-neutral tree IR, and serializers over it.

A third output target alongside quantem and HyperSpy - not a replacement for
either, and neither is modified.
"""

from .build import ELN_REQUIRED, build_nxem_tree
from .hdf5 import validate, validation_findings, write_nxs
from .tree import Field, Group, collection, nxdata

__all__ = [
    "ELN_REQUIRED",
    "Field",
    "Group",
    "build_nxem_tree",
    "collection",
    "nxdata",
    "validate",
    "validation_findings",
    "write_nxs",
]
