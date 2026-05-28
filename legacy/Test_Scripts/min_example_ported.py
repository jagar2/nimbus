"""Ported from min_example.py.

Old: CreateObject('TEMScripting.Instrument'), add detector 0, set AcqParams
(binning/imsize/dwell), unblank, Acq.AcquireImages(), read AsSafeArray.
New: ThemisMicroscope.connect() + acquire_haadf(). Detector selection,
beam blanking, parameter setup and TIA display all live server-side; the
client just asks for a frame and gets a typed HAADFFrame back.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)
frame = mic.acquire_haadf(dwell=3e-6, shape=(512, 512))
print("Acquired image shape:", frame.image.shape)
print("Pixel size (m):", frame.pixel_size_m, frame.unit)
