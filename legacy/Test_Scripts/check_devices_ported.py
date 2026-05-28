"""Ported from check_devices.py — NO CLIENT EQUIVALENT (note-only).

Old: introspect the COM device tree from the analysis side —
TIA.CCDServer().cameraNames, Acq.Detectors, XrayServer members — to discover
what hardware is attached.

New: device discovery is a server-side concern. The abstraction deliberately
keeps COM introspection on the microscope PC (servers/tfs/themis_server.py) and
does not expose a raw device-listing call to clients. Per-instrument facts that
clients need are class constants on ThemisMicroscope today
(HAADF_DETECTOR_NAME, DIFFRACTION_CAMERA_NAME, STEM_MAGNIFICATIONS, …).

Runtime probing of detector/camera names (Acq.Detectors.Item(i).Info.Name,
Acq.Cameras.Item(i).Info.Name) via a server 'probe_spec' route is a planned
Phase 1.5 item; once it exists this script's intent maps to a single
microscope.spec lookup. Until then there is no ported form; the original is
preserved beside this file for reference.
"""
