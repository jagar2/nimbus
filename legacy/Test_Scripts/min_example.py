"""
Min example for testing the TIA microscope
"""

import numpy as np


# For connections to FEI TEMScripting and TIA

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')

Acq = _microscope.Acquisition
Proj = _microscope.Projection
Ill = _microscope.Illumination
Stage = _microscope.Stage

# Connect to STEM

detector0 = Acq.Detectors(0)

# Add the first detector

_microscope.Acquisition.AddAcqDevice(detector0)


size = 512

if size <512:
 binning = 8
 imsize = int(np.log2(512)-np.log2(size))
else:
 binning = int(4096/size)
 imsize = 0

#Acquistion Parameters

myStemSearchParams = Acq.Detectors.AcqParams

myStemSearchParams.Binning = binning

myStemSearchParams.ImageSize = imsize  #_microscope.ACQIMAGESIZE_FULL

myStemSearchParams.DwellTime = 3e-6

Acq.Detectors.AcqParams = myStemSearchParams

Ill.BeamBlanked = False

#Acquire an Image

acquiredImageSet = Acq.AcquireImages()
with safearray_as_ndarray:
 image_data = acquiredImageSet(0).AsSafeArray

Ill.BeamBlanked = True
