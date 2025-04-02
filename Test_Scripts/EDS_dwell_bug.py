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
wEDX = TIA.FindDisplayWindow('EDX Window')

#print(wEDX)

if wEDX == None:
 wEDX = TIA.AddDisplayWindow()
 wEDX.name = 'EDX Window'
 dEDX = wEDX.AddDisplay('EDX Display',2,2,3,1.0)
 pr1 = dEDX.AddSpectrum('EDX Spectrum', 2048, TIA.Calibration1D(0,1,0))
else:
 dEDX = wEDX.FindDisplay('EDX Display')
 pr1 = dEDX.FindObject('EDX Spectrum')

if not Acq.DoesSetupExist('EDX Window'):
 Acq.AddSetup('EDX Window')

#print(f'pr1 = {pr1}')

Acq.SelectSetup('EDX Window')
EDS.AcquireMode = 1
EDS.DwellTime = 130

Acq.LinkSignal('EDX',pr1)
Acq.Stop()
if (not Acq.CanStart):
 print('Cannot Start')
Acq.Reset()
pos = TIA.PositionCollection()
pos.AddPosition(0,0)

NumSecs = 1
Acq.AcquireSet(pos,NumSecs)


eds0 =np.array(pr1.Data.Array)
print(eds0)
'''

#print("Properties and methods of EDS")
for attribute in dir(eds0):
 print(attribute)
'''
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

