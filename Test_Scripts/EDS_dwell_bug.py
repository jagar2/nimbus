# -*- coding: utf-8 -*-
"""
EDS Devices.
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
'''
#print("Properties and methods of EDS")
for attribute in dir(EDS):
 print(attribute)

for ii in range(0,10):
 try:
  print(Acq.SignalNames[ii])
 except:
  print('None')
'''

AcqManager.Reset()

if AcqManager.IsAcquiring:
    AcqManager.Stop()

window_name = 'EDX Window'
winlist = TIA.DisplayWindowNames()
found = False
for ii in range(winlist.count):

 if winlist[ii] == window_name:
  found = True

if found:
  print('Found EDX Window')
  wEDX = TIA.FindDisplayWindow(window_name)
  dEDX = wEDX.FindDisplay('EDX Display')
  TIA.ActivateDisplayWindow(window_name)
#  for attribute in dir(dEDX):
#   print(attribute)
#  if dEDX is not None:
#   pr1 = dEDX.FindObject('EDS Spectrum')
#   print('Found EDS object')
#   print(f'pr1 = {pr1}')
#  else:
  dEDX = wEDX.AddDisplay('EDX Display',2,2,3,1.0)
  pr1 = dEDX.AddSpectrum('EDX Spectrum', 2048, TIA.Calibration1D(0,1,0))
else:
  wEDX = TIA.AddDisplayWindow()
  wEDX.name = 'EDX Window'
  dEDX = wEDX.AddDisplay('EDX Display',2,2,3,1.0)
  pr1 = dEDX.AddSpectrum('EDX Spectrum', 2048, TIA.Calibration1D(0,1,0))

if not AcqManager.DoesSetupExist('EDX Window'):
 AcqManager.AddSetup('EDX Window')

#print(f'pr1 = {pr1}')

AcqManager.SelectSetup('EDX Window')
EDS.AcquireMode = 1
EDS.DwellTime = 130

AcqManager.LinkSignal('EDX',pr1)
AcqManager.Stop()
if (not AcqManager.CanStart):
 print('Cannot Start')
AcqManager.Reset()
pos = TIA.PositionCollection()
pos.AddPosition(0,0)

NumSecs = 1
AcqManager.AcquireSet(pos,NumSecs)


eds0 =np.array(pr1.Data.Array)
print(eds0)


'''

#print("Properties and methods of EDS")
for attribute in dir(eds0):
 print(attribute)
'''
shape = (512,512)
offset =(0,0)
sizeX = shape[0]
sizeY = shape[1]
centerX = offset[0]
centerY = offset[1]


print('Acquiring image with shape = {}, {}, offset = {}, {}'.format(sizeX, sizeY, centerX, centerY))
if AcqManager.IsAcquiring:
    AcqManager.Stop()

window_name = 'Test image'
winlist = TIA.DisplayWindowNames()
found = False
for ii in range(winlist.count):
 print(winlist[ii])
 if winlist[ii] == window_name:
  found = True
  print('Found Test image Window')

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

if not AcqManager.DoesSetupExist('Test image'):
 AcqManager.AddSetup('Test image')


AcqManager.SelectSetup('Test image')
## Can this scan range be used for a window scan?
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

AcqManager.LinkSignal('Analog3', d1.Image)

AcqManager.Start()
while AcqManager.IsAcquiring:
 pass

data = disp.Data
image_data = np.array(data.Array)
unit1 = d1.SpatialUnit # returns SpatialUnit object
unitName = unit1.unitstring # returns a string (such as nm)
AcqManager.unlinkAllSignals()