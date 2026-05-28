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
camera_object = microscope.Camera
Acq.RemoveAllAcqDevices()
# Select camera (CCD) device

camera = Acq.Cameras(0)
Acq.AddAcqDevice(camera)
Acqparams = camera.AcqParams
# Set image size and binning
size = 1024  # Change as needed: 128, 256, 512, 1024, etc.


print(camera_object.MainScreen)

## Set screen up  = 2 and screen down = 3. Never 1, 1 is during movement. 
camera_object.MainScreen = 2
# if size < 128:
#     binning = 8
#     imsize = int(np.log2(512) - np.log2(size))
# else:
#     binning = int(1024 / size)
#     imsize = 0

# # Set camera parameters
# Acqparams.Binning = 4
# Acqparams.ImageSize = 2  # 0=full(2048), 1=half(1024), 2=quarter(512), 3 = Eighth(256) etc.
# Acqparams.ExposureTime = 0.1  # seconds, adjust as needed

# # Unblank beam
# Ill.BeamBlanked = False

# # Acquire image
# print(f"Acquiring CCD image: size={size}, binning={binning}, imsize={imsize}")
# acquiredImageSet = Acq.AcquireImages()

# with safearray_as_ndarray:
#     image_data = np.array(acquiredImageSet(0).AsSafeArray)

# Ill.BeamBlanked = True

# print("Acquired image shape:", image_data.shape)
# print("Image dtype:", image_data.dtype)
# print("Image min/max:", image_data.min(), image_data.max())
