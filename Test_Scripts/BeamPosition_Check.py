"""
Move beam position
"""

import numpy as np

# For connections to FEI

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')
Ill = _microscope.Illumination
Acq = _microscope.Acquisition

#Setup the scanning server
TIA.ScanningServer().AcquireMode = 1 #0=continuous, 1=single
TIA.ScanningServer().ScanMode = 0 #0=spot, 1=line, 2=frame

"""
# For the Scanning of the beam
totalRange = TIA.ScanningServer().GetTotalScanRange
totalRange = TIA.ScanningServer().GetTotalScanRange
resolutionRange = TIA.ScanningServer().GetScanResolutionRange
dwellRange = TIA.ScanningServer().GetDwellTimeRange
#print(totalRange.StartX)
print("Dwell i: " + str(dwellRange.Start) + ', ' + str(dwellRange.End))
print("Scan range: " + str(TIA.ScanningServer().ScanRange.EndX) + ',' + str(TIA.ScanningServer().ScanRange.StartX))
print('Resolution range: ' + str(resolutionRange.Start) + ', ' + str(resolutionRange.End))

lineStart = TIA.Position2D(totalRange.StartX/5.0, totalRange.StartY/5.0)
lineEnd = TIA.Position2D(0, 0)

TIA.ScanningServer().SetLineScan(lineStart, lineEnd, resolutionRange.Start*5)
TIA.ScanningServer().DwellTime = 10e-3 #seconds

print(TIA.ScanningServer().LineLength)
"""
#Set the beam position.


TIA.ScanningServer().BeamPosition.set(-2e-7, 2e-7)

# Connect to Camera

Camera0 = Acq.Cameras(0)

# Add the Camera

_microscope.Acquisition.AddAcqDevice(Camera0)

Ill.BeamBlanked = False



myStemSearchParams = Acq.Detectors.AcqParams

#myStemSearchParams.Binning = binning

#myStemSearchParams.ImageSize = imsize  #_microscope.ACQIMAGESIZE_FULL

myStemSearchParams.DwellTime = 3e-8

Acq.Detectors.AcqParams = myStemSearchParams


acquiredImageSet = Acq.AcquireImages()
with safearray_as_ndarray:
 image_data = acquiredImageSet(0).AsSafeArray

Ill.BeamBlanked = True