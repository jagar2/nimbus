"""
Check Devices
"""

import numpy as np

# For connections to FEI

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')


Acq = _microscope.Acquisition


#List all properties and methods  of the Acq object

#print("Properties and methods of TIA")
for attribute in dir(TIA.XrayServer()):
 print(attribute)



#List all detectors

num_detectors = Acq.Detectors.Count

print(f"Number OF Acquistion devices: {num_detectors}")
