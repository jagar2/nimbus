"""
Min example for testing the TIA microscope
"""

import numpy as np


# For connections to FEI TEMScripting and TIA

from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray

# Connect to the microscope

_microscope = CreateObject('TEMScripting.Instrument')
TIA = CreateObject('ESVision.Application')

Acq = _microscope.Acquisition
Proj = _microscope.Projection
Ill = _microscope.Illumination
Stage = _microscope.Stage

#List all properties and methods  of the Ill object

#print("Properties and methods of Illumination")
#for attribute in dir(Ill):
# print(attribute)


# Change Spot Size

Ill.SpotsizeIndex=10



