
"""
Set Magnification and Move stage.
"""

import numpy as np


# For connections to FEI

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')
EDS = TIA.XrayServer()
AcqManager = TIA.AcquisitionManager()
Acq = _microscope.Acquisition
Proj = _microscope.Projection
Ill = _microscope.Illumination
Stage = _microscope.Stage
beamcontrol = TIA.BeamControl()
detector0 = Acq.Detectors(0)
Acq.AddAcqDevice(detector0)


AcqManager.Reset()

if AcqManager.IsAcquiring:
    AcqManager.Stop()

# MagnificationNames = TIA.ScanningServer().MagnifcationNames(esImagingMode)
# Scanning server would add a calibration magnification
# But doesn't change the magnification
Ill.StemMagnification = 6700
print("Magnification Names:",Ill.StemMagnification)
#Print all properties and methods
# for attribute in dir(TIA.ScanningServer):
#     print(attribute)

## Check move stage
dX=-50e-6
dY=100e-6
dZ=0
dA=0
dB=0
axis=3

stageObj = Stage.Position
stageObj.X += float(dX)
stageObj.Y += float(dY)
stageObj.Z += float(dZ)
stageObj.A += float(dA)
stageObj.B += float(dB)
Stage.GoTo(stageObj,axis)