# Scripts that run where nimbus is not installed

The JEOL PC cannot have nimbus installed, so anything that has to run *there*
is a standalone file depending only on PyJEM and the standard library. Copy the
one you need across; do not import from `nimbus`.

The server bundle built by `nimbus stage-server` is the other thing that lives
on that machine, and it is built rather than copied by hand.

## `probe_ed_femtus.py`

Asks FEMTUS what it calls its camera, so the electron-diffraction detector name
can be measured rather than guessed. **Read-only** — every call is a getter, so
it is safe to run during a live acquisition.

**The camera must be ON in the FEMTUS software before running it.** Measured
2026-08-28 in STEM/EDS mode with the camera off:

    femtus.detector.get_camera_command_names() -> HTTP 404, no command name list
    femtus.acquisition.get_detectors()         -> {'Detectors': ['EDS', 'Image'], ...}

The camera can be switched on from the FEMTUS software, so FEMTUS does know
about one — the 404 reads as "none active" rather than "none exists". Use
`--wait` to enumerate before and after switching it on, which measures that
rather than assuming it.
