"""
Check Devices
"""

import numpy as np
import inspect
# For connections to FEI

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')
Ill = _microscope.Illumination


Acq = _microscope.Acquisition

size = 512

if size <512:
 binning = 8
 imsize = int(np.log2(512)-np.log2(size))
else:
 binning = int(4096/size)
 imsize = 0


#List all properties and methods  of the Acq object

print("Properties and methods of TIA XrayServer")
xray_server_instance = TIA.XrayServer()
# help(xray_server_instance)
# for name, member in inspect.getmembers(xray_server_instance):
#     if not name.startswith('__'):
#         print(name)

# Use comtypes to get the dispatch interface
dispatch = CreateObject(xray_server_instance)

# Print all properties and methods
for attribute in dir(dispatch):
    if not attribute.startswith('__'):
        print(attribute)

#Ill.BeamBlanked = False

print ("Xray Server", TIA.XrayServer().AcquireRange)
#TIA.scanningserver().BeamPosition = (1e-7, 1e-7)

#List all detectors

#num_detectors = Acq.Detectors.Count

#print(f"Number OF Acquistion devices: {num_detectors}")
