"""
Minimal Camera Test Script for FEI TEMScripting + TIA
"""

import numpy as np
from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to microscope and TIA
microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')

Acq = microscope.Acquisition
Ill = microscope.Illumination
Acq.RemoveAllAcqDevices()
# Select camera (CCD) device

camera = Acq.Cameras(0)
Acq.AddAcqDevice(camera)
Acqparams = camera.AcqParams
# Set image size and binning
size = 4096  # Change as needed: 128, 256, 512, 1024, etc.

if size < 512:
    binning = 8
    imsize = int(np.log2(512) - np.log2(size))
else:
    binning = int(4096 / size)
    imsize = 0

# Set camera parameters
Acqparams.Binning = binning
Acqparams.ImageSize = 2  # 0=full, 1=half, 2=quarter, etc.
Acqparams.ExposureTime = 0.1  # seconds, adjust as needed

# Unblank beam
Ill.BeamBlanked = False

# Acquire image
print(f"Acquiring CCD image: size={size}, binning={binning}, imsize={imsize}")
acquiredImageSet = Acq.AcquireImages()

with safearray_as_ndarray:
    image_data = np.array(acquiredImageSet(0).AsSafeArray)

Ill.BeamBlanked = True

print("Acquired image shape:", image_data.shape)
print("Image dtype:", image_data.dtype)
print("Image min/max:", image_data.min(), image_data.max())
