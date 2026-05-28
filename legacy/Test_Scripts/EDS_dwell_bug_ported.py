"""Ported from EDS_dwell_bug.py.

Old: a repro that set EDS.DwellTime (XrayServer units), AcquireSet at (0,0) to
grab a spectrum, then separately set up a STEM frame scan and acquire a HAADF
image to check the dwell-handling interaction.
New: acquire_eds(..., dwell=...) then acquire_haadf(...). The dwell value is
passed explicitly to each call rather than mutating shared XrayServer/
ScanningServer state, which is what made the original ordering fragile.

Note: 'dwell' for EDS is the per-acquisition integration time routed through
the server's point_edx handler; it is not the same quantity as the raw
XrayServer.DwellTime the original poked directly.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)

spectrum = mic.acquire_eds(beam_position=(0.0, 0.0), dwell=10.0)
print("EDS counts:", spectrum.counts)

frame = mic.acquire_haadf(dwell=3e-6, shape=(512, 512))
print("HAADF shape:", frame.image.shape, "unit:", frame.unit)
