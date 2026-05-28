"""Ported from Camera_check.py (partial).

Old: select Acq.Cameras(0) (the CCD), set Binning/ImageSize/ExposureTime,
unblank, Acq.AcquireImages(), read AsSafeArray. Also poked
camera_object.MainScreen.
New: the abstraction exposes the bottom-mount camera only through the electron
diffraction path: acquire_ed(exposure, image_size, binning) returns a typed
DiffractionFrame. Screen control is screen_up()/screen_down() (see
screen_check_ported.py).

⚠ SAFETY: acquire_ed engages the Ceta CMOS camera. Per SAFETY.md, ED is not to
be run unsupervised until camera-protector / shutter sequencing is verified
end-to-end on this stack. Operate with a scientist present. There is no generic
"plain CCD image" method — a non-diffraction camera capture mode is not exposed
by the abstraction today.
"""

from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

HOST = "192.168.0.24"
PORT = 7001

mic = ThemisMicroscope.connect(HOST, PORT)

# Supervised only — see SAFETY.md.
frame = mic.acquire_ed(exposure=0.1, image_size=2, binning=4)
print("Camera image shape:", frame.image.shape)
print("Pixel calibration (1/nm):", frame.pixel_to_inv_nm)
