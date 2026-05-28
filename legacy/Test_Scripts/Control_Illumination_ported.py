"""Ported from Control_Illumination.py — NO DIRECT EQUIVALENT (note-only).

Old: Ill.SpotsizeIndex = 10 — set the illumination spot size directly on the
COM Illumination object.

New: spot size is not a standalone, free-standing setter in the abstraction.
It is passed per acquisition where it is actually used:

    mic.acquire_eds(beam_position=(0, 0), dwell=1.0, spot_size=3)
    mic.acquire_ed(exposure=0.1, spot_size=9)

Rationale: a bare "set spot size" call mutates shared column state out of band.
SAFETY.md also lists Illumination.Normalize(nmAll) mid-experiment as a
DO-NOT-TOUCH operation. The public API therefore scopes spot size to the call
that needs it rather than exposing the raw Illumination setter. The original
script is preserved beside this file for reference.
"""
