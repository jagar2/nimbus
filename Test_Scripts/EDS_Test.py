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
Acq = TIA.AcquisitionManager()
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
#Acq.Reset()
wEDX = TIA.FindDisplayWindow('EDX Window')

#print('wEDX:',wEDX)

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
EDS.DwellTime = 100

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