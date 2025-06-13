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

window_name = 'STEMEDS'
winlist = TIA.DisplayWindowNames()
found = False
for ii in range(winlist.count):

 if winlist[ii] == window_name:
  found = True

if found:
  print('Found STEM EDS window')
  wEDX = TIA.FindDisplayWindow(window_name)
  dEDX = wEDX.FindDisplay('EDX Map Display')
  TIA.ActivateDisplayWindow(window_name)
  dEDX = wEDX.AddDisplay('EDX Map Display',2,2,3,1.0)
  pr1 = dEDX.AddSpectrum('EDX Map', 2048, TIA.Calibration1D(0,1,0))
else:
  wEDX = TIA.AddDisplayWindow()
  wEDX.name = 'STEMEDS'
  dSTEM = wEDX.AddDisplay('STEMDisplay',0,0,3,1.0)
  dEDX = wEDX.AddDisplay('EDXDisplay', 2,2,3,1.0)

TIA.ScanningServer().AcquireMode = 1
TIA.ScanningServer().ScanMode = 2

totalRange = TIA.ScanningServer().GetTotalScanRange
resolutionRange = TIA.ScanningServer().GetScanResolutionRange
dwellRange = TIA.ScanningServer().GetDwellTimeRange

print("Allowed resolution range: " + str(resolutionRange.Start) + ', ' + str(resolutionRange.End))
print("Allowed dwell times: " + str(dwellRange.Start) + ', ' + str(dwellRange.End))
print("Allowed X scan range: " + str(TIA.ScanningServer().GetTotalScanRange.StartX) + ',' + str(TIA.ScanningServer().GetTotalScanRange.EndX))
print("Allowed Y scan range: " + str(TIA.ScanningServer().GetTotalScanRange.StartY) + ',' + str(TIA.ScanningServer().GetTotalScanRange.EndY))

fullRange = TIA.ScanningServer().GetTotalScanRange
fullRangeDeltaX = (TIA.ScanningServer().ScanRange.EndX - TIA.ScanningServer().ScanRange.StartX)
fullRangeDeltaY = (TIA.ScanningServer().ScanRange.EndY - TIA.ScanningServer().ScanRange.StartY)

#Set EDS Map parameters


TIA.ScanningServer().SetFrameScan(TIA.Range2D(-1e-7, -1e-7, 1e-7, 1e-7),1e-8) ## Range and resolution.


scanRange = TIA.ScanningServer().ScanRange

EDSspectra = TIA.FindDisplayObject("STEMEDS/EDXDisplay/Spectrum")
sizeX = 64
sizeY =64
if EDSspectra is None:
    EDSspectra = dEDX.AddImage("SI",sizeX, sizeY, TIA.Calibration2D(0,0,1,1,0,0))