"""Image processing, exported lazily.

``ParticleFinding`` needs the optional ``analysis`` dependencies (opencv,
scipy, scikit-image). Re-exporting it eagerly made ``import nimbus.processing``
fail on a machine without them — which is every machine that only acquires.
"""

from __future__ import annotations

from typing import Any

__all__ = ["ParticleFinding"]


def __getattr__(name: str) -> Any:
    if name == "ParticleFinding":
        from .particle_finding import ParticleFinding

        globals()[name] = ParticleFinding
        return ParticleFinding
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return __all__
