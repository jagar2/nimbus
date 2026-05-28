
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
beamcontrol = TIA.BeamControl()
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

x = 0.2642 *1e-6
y = -0.7990 *1e-6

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
scrange = TIA.ScanningServer().GetTotalScanRange
length = np.maximum(sizeX, sizeY)
startX = scrange.StartX/length*sizeX
endX = scrange.EndX/length*sizeX
startY = scrange.StartY/length*sizeY
endY = scrange.EndY/length*sizeY
resolution = (endX-startX)/sizeX


TIA.ScanningServer().SetFrameScan(TIA.Range2D(startX,startY,endX,endY), resolution) # can resolution be different in x and y?
TIA.ScanningServer().DwellTime = 3e-6

calX = TIA.ScanningServer().ScanResolution
calY = TIA.ScanningServer().ScanResolution

# Needed in case someone runs search between BEACON searches
TIA.ScanningServer().AcquireMode = 1 #0=continuous, 1=single
TIA.ScanningServer().ScanMode = 2 #0=spot, 1=line, 2=frame

Ill.BeamBlanked = False
AcqManager.LinkSignal('Analog3', d1.Image)

AcqManager.Start()
while AcqManager.IsAcquiring:
 pass


Marker = d1.FindObject("wtipBeamMarker");

if Marker is None:
    Marker = d1.AddBeamPositionMarker("wtipBeamMarker", TIA.Position2D(x,y))
else:
    Marker.Position = TIA.Position2D(x,y)

## Place the beam at the Marker Position.
TIA.ScanningServer().BeamPosition = TIA.Position2D(x, y)

## Turn on the beam and check for contamination
Ill.BeamBlanked = True

Acq.RemoveAllAcqDevices()
