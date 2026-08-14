"""The canonical instrument-state field set, and its NXem units.

One list, shared by the mock, the vendor clients, the snapshot and the tests,
so "which fields exist" cannot drift between them. Names and units are taken
from the ratified NXem application definition and its ``NXem_optical_system``
base class (``pynxtools`` 0.15.0) rather than invented, so the Phase 2B writer
maps them across without a translation table.

Adding a field here is the deliberate act: every implementation is expected to
return every key, using ``None`` where the instrument cannot supply it.
"""

from __future__ import annotations

from typing import Final

#: field name -> (NXem unit, short description)
#:
#: The unit column is not decoration. ``defocus`` is NX_LENGTH — metres — which
#: is precisely why a vendor exposing only a raw lens DAC cannot fill it
#: without a calibration, and why writing the DAC integer here would be wrong.
INSTRUMENT_STATE_SCHEMA: Final[dict[str, tuple[str, str]]] = {
    # --- NXem_optical_system ---
    "defocus": ("m", "Defocus. NX_LENGTH: a physical length, never a lens DAC."),
    "magnification": ("", "Magnification, dimensionless."),
    "camera_length": ("m", "Camera length; sets the ADF collection angles."),
    "semi_convergence_angle": ("rad", "Probe semi-convergence angle."),
    "field_of_view": ("m", "Scanned field of view."),
    "probe": ("", "Spot size / probe setting. Often an index, not a physical value."),
    "probe_current": ("A", "Beam current. With dwell time this gives dose."),
    "rotation": ("rad", "Scan raster rotation. NOT rot90_k, NOT rotation_centre."),
    # --- beam / column ---
    "high_tension": ("V", "Accelerating voltage."),
    "screen_current": ("A", "Fluorescent screen current."),
    # --- scan / detector ---
    "dwell_time": ("s", "Per-pixel dwell. With probe current this gives dose."),
    "detector_gain": ("", "HAADF detector gain; often an index."),
    "detector_offset": ("", "HAADF detector offset; often an index."),
    # --- EDS ---
    "eds_dead_time": ("%", "EDS dead time. A spectrum without it cannot be quantified."),
    "eds_input_count_rate": ("1/s", "EDS input count rate."),
    "eds_output_count_rate": ("1/s", "EDS output count rate."),
}

#: Stable ordering, for reproducible snapshots and readable diffs.
INSTRUMENT_STATE_FIELDS: Final[tuple[str, ...]] = tuple(INSTRUMENT_STATE_SCHEMA)


def units_for(field: str) -> str:
    """NXem unit string for *field*, or ``""`` if dimensionless."""
    return INSTRUMENT_STATE_SCHEMA[field][0]


def empty_state() -> dict[str, object]:
    """Every field, all ``None``.

    The starting point for any implementation: fill what the instrument can
    supply and leave the rest, so an unsupported field is an explicit null
    rather than a missing key. Callers can then tell "not supported" from
    "nobody looked".
    """
    return {name: None for name in INSTRUMENT_STATE_FIELDS}
