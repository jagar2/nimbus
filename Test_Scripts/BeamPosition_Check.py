
"""
Check Beam position movement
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
detector0 = Acq.Detectors(0)
Acq.AddAcqDevice(detector0)


AcqManager.Reset()

if AcqManager.IsAcquiring:
    AcqManager.Stop()

## Haadf image parameters

shape = (512, 512)
offset = (0,0)
sizeX = shape[0]
sizeY = shape[1]
centerX = offset[0]
centerY = offset[1]

## Marker position: Can be changed later

x = 2e-7
y = -2e-7

print('Acquiring image with shape = {}, {}, offset = {}, {}'.format(sizeX, sizeY, centerX, centerY))

window_name = 'HAADF'

winlist = TIA.DisplayWindowNames()
found = False
for ii in range(winlist.count):
    if winlist[ii] == window_name:
        found = True
        print('Found window {}'.format(window_name))
if found:
    w2D = TIA.FindDisplayWindow(window_name)
    d1 = w2D.FindDisplay('Image 1 Display')
    TIA.ActivateDisplayWindow(window_name)
    if d1 is not None:
        disp = d1.Image
    else:
        d1 = w2D.addDisplay('Image 1 Display', 0,0,3,1)
        disp = d1.AddImage('Image 1', sizeX, sizeY, TIA.Calibration2D(0,0,1,1,0,0))
else:
    w2D = TIA.AddDisplayWindow()
    w2D.name = window_name
    d1 = w2D.addDisplay('Image 1 Display', 0,0,3,1)
    disp = d1.AddImage('Image 1', sizeX, sizeY, TIA.Calibration2D(0,0,1,1,0,0))

if not AcqManager.DoesSetupExist(window_name):
    AcqManager.AddSetup(window_name)

AcqManager.SelectSetup(window_name)

Marker = disp.FindObject("wtipBeamMarker");

if Marker is None:
    Marker = disp.AddBeamPositionMarker("wtipBeamMarker", TIA.Position2D(x,y))
else:
    Marker.Position = TIA.Position2D(x,y)

## Place the beam at the Marker Position.

TIA.ScanningServer().BeamPosition = TIA.Position2D(x,y)

## Turn on the beam and check for contamination
Ill.BeamBlanked = False