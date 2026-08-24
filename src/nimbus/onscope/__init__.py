"""Measurements that answer questions about the instrument itself.

Distinct from ``experiments``, which acquire data *about a specimen*. These
establish what the package is allowed to assume — whether parking the beam puts
it where the image says, what the probe current actually is — and their output
is a verdict rather than a dataset.

They live here rather than in ``tools`` because the arithmetic must be testable
against a synthetic field with no instrument attached; ``tools`` holds only the
argument parsing and the microscope connection.
"""

from .targeting import (
    Probe,
    Target,
    TargetingRefusal,
    Verdict,
    candidate_transforms,
    diagnose,
    fast_path_verdict,
    pick_targets,
    total_counts,
)

__all__ = [
    "Probe",
    "Target",
    "TargetingRefusal",
    "Verdict",
    "candidate_transforms",
    "diagnose",
    "fast_path_verdict",
    "pick_targets",
    "total_counts",
]
