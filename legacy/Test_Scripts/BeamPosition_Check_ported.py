"""Ported from BeamPosition_Check.py.

Old: build a 'HAADF' TIA display, frame-scan setup, AcqManager.Start(), then
add a 'wtipBeamMarker' and set TIA.ScanningServer().BeamPosition to a marker
position given in metres.
New: acquire_haadf(park_beam_at=(x, y)) acquires a survey and parks the beam at
the given (beam_x_m, beam_y_m). If you instead pick the target by pixel in the
displayed image, convert it first with pixel_to_beam_position_m().
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

# Marker position in metres (server coordinate system).
x = 0.2642e-6
y = -0.7990e-6

mic = ThemisMicroscope.connect(HOST, PORT)
frame = mic.acquire_haadf(dwell=3e-6, shape=(512, 512), park_beam_at=(x, y))
print("HAADF shape:", frame.image.shape)
print("Beam parked at (m):", (x, y))

# Alternatively, target a pixel in the displayed frame:
# beam_xy = mic.pixel_to_beam_position_m((row, col), frame.image.shape, frame.pixel_size_m)
# mic.acquire_haadf(dwell=3e-6, shape=(512, 512), park_beam_at=beam_xy)
