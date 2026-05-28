"""Ported from EDS_map.py — NO EQUIVALENT YET (note-only).

Old: drive TIA.ScanningServer() directly to set up a frame scan + an
'EDX Map Display', then build a scanned EDS spectrum-image (SI) over a 2D
range.

New: there is no EDS-map experiment in fourdstem_eds yet. Point EDS at a single
beam position is available today via:

    mic.acquire_eds(beam_position=(x, y), dwell=...)

A scanned EDS map is a planned experiment. The sprintboard flags
TIA.AcquisitionManager.AcquireSet(PositionCollection, N) as the native
multi-position primitive that a future workflow/experiment should wrap, rather
than re-implementing the client-side scan loop. Until that lands, this script
has no ported form; the original is preserved beside this file for reference.
"""
