"""Image processing, exported lazily.

``ParticleFinding`` needs the optional ``analysis`` dependencies (opencv,
scipy, scikit-image). Re-exporting it eagerly made ``import nimbus.processing``
fail on a machine without them — which is every machine that only acquires.
"""

from __future__ import annotations

from typing import Any

_LAZY: dict[str, str] = {
    "ParticleFinding": "particle_finding",
    "StackAlignment": "tilt_stack",
    "align_tilt_stack": "tilt_stack",
    "align_tracked_result": "tilt_stack",
    "save_aligned_stack": "tilt_stack",
}

__all__ = sorted(_LAZY)


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return __all__
