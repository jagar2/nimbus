'''
Author: Tara Mishra
Class for the different methods for hyperparameter optimization.
'''

from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern
from scipy.signal import argrelextrema

class HyperparameterOptimization:
    def __init__(self):
        