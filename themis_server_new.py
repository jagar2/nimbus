"""
Created by @Tara Mishra for ThemIS 4DSTEM EDX Measurements.
tpmishra@lbl.gov
Built upon the original code by @Alexander Pattison for BEACON.
"""
'''
Help on Common Methods
--------------------------------
TIA.Calibration2D
    object = TIA.Calibration2D(offsetX, offsetY, deltaX, deltaY, calIndexX, calIndexY)
    Creates a Calibration 2D Object.
    Usage Example Cal = TIA.Calibration2D(0,0,1,1,0,0).

TIA.Calibration1D
    object = TIA.Calibration1D(offset, delta, calIndex)
    Creates 1D Calibration Object.
    
retobject = object.AddDisplay(name, type, subtype, splitdirection, newsplitproprotion[,splitdisplay])
    Adds a new Display or can split another display window.
    type: 0: Image, 1: Profile, 2: Spectrum
    subtype: 0: Image, 1: Reciprocal Image, 2: EDX Spectrum, 3: Reciprocal EDX spectrum, 4: PEELS SPectrum, 5: Reciprocal PEELS SPectrum, 6: Profile, 7: Reciprocal Profile
    splitdirection:
        0: Splits Pane Vertically new pane on right
        1: Splits Pane Veritcally new pane on left
        2: Splits Pane Horizontally new pane on top
        3: Splits Pane Horizontally new pane on bottom
    newsplitproprotion: 0.0-1.0: Optional. 

    '''

import zmq
import pickle
import numpy as np
import argparse
import json
import sys
import signal


# For connections to FEI TEMScripting and TIA
from comtypes.client import CreateObject
from comtypes.safearray import safearray_as_ndarray


class TIA_control():
    def __init__(self):
        #Connect to the microscope
        self._microscope = CreateObject('TEMScripting.Instrument')
        self.TIA = CreateObject('ESVision.Application')
        self.Acq = self._microscope.Acquisition
        self.Ill = self._microscope.Illumination
        self.Proj = self._microscope.Projection
        self.Stage = self._microscope.Stage
        self.AcqManager = self.TIA.AcquisitionManager()
        self.spectroscope = self.TIA.XrayServer()
        self.Stage = self._microscope.Stage
        self.ccdserver = self.TIA.CCDServer()
        
        #Initialize the acquistion devices
        self.Acq.RemoveAllAcqDevices()

    def get_stage_pos(self):
        ''' Get stage position '''
        stageObj = self.Stage.Position
        return stageObj.X, stageObj.Y, stageObj.Z, stageObj.A, stageObj.B

    def create_or_set_display_window(self, sizeX, sizeY, window_name):
        '''
        Create or set the display window with given size and name.
        Parameters
        ----------
        sizeX : int
            width of the image.
        sizeY : int
            height of the image.
        window_name : str
            name of the display window.

        Returns
        -------
        None
        '''

        winlist = self.TIA.DisplayWindowNames()
        found = False
        for ii in range(winlist.count):
            if winlist[ii] == window_name:
                found = True
        
        if found:
            self.w2D = self.TIA.FindDisplayWindow(window_name)
            self.d1 = self.w2D.FindDisplay('Image 1 Display')
            self.TIA.ActivateDisplayWindow(window_name)
            if self.d1 is not None:
                self.disp = self.d1.Image
            else:
                self.d1 = self.w2D.addDisplay('Image 1 Display', 0,0,3,1)
                self.disp = self.d1.AddImage('Image 1', sizeX, sizeY, self.TIA.Calibration2D(0,0,1,1,0,0))
        else:
            self.w2D = self.TIA.AddDisplayWindow()
            self.w2D.name = window_name
            self.d1 = self.w2D.addDisplay('Image 1 Display', 0,0,3,1)
            self.disp = self.d1.AddImage('Image 1', sizeX, sizeY, self.TIA.Calibration2D(0,0,1,1,0,0))
        self.TIA.ActivateDisplayWindow(window_name)
    
    def create_or_set_display_ed_window(self, shape, window_name):
        '''
        Create or set the display window with given name.
        Parameters
        ----------
        window_name : str
            name of the display window.

        Returns
        -------
        None
        -------
        w2Dr : object for reciprocal display window
        d2 : object for reciprocal display
        '''
        winlist = self.TIA.DisplayWindowNames()
        found = False
        for ii in range(winlist.count):
            if winlist[ii] == window_name:
                found = True
        if found:
            self.w2Dr = self.TIA.FindDisplayWindow(window_name)
            self.d2 = self.w2Dr.FindDisplay('ED 1 Display')
            self.TIA.ActivateDisplayWindow(window_name)
            if self.d2 is not None:
                self.recidisp = self.d2.Image
            else:
                self.d2= self.d2.addDisplay('ED 1 Display', 0,1,0) 
                self.recidisp = self.d2.AddImage('ED 1', shape, shape, self.TIA.Calibration2D(0,0,1,1,0,0))
        else:
            self.w2Dr = self.TIA.AddDisplayWindow()
            self.w2Dr.name = window_name
            self.d2 = self.w2Dr.addDisplay('ED 1 Display', 0,1,0)
            self.recidisp = self.d2.AddImage('ED 1', shape, shape, self.TIA.Calibration2D(0,0,1,1,0,0))
        self.TIA.ActivateDisplayWindow(window_name)
        

    def create_or_set_EDX_window(self, window_name):
        '''
        Create or set the EDX window with given name.
        Parameters
        ----------
        window_name : str
            name of the EDX window.

        Returns
        -------
        None
        '''
        '''
        Check the number of channels in the ThemIS spectrometer.
        '''

        winlist = self.TIA.DisplayWindowNames()
        found = False
        for ii in range(winlist.count):
            if winlist[ii] == window_name:
                found = True
        if found:
            self.wEDX = self.TIA.FindDisplayWindow(window_name)
            self.dEDX = self.wEDX.FindDisplay('EDX Display')
            self.TIA.ActivateDisplayWindow(window_name)
            if self.dEDX is not None:
                self.pr1 = self.dEDX.FindObject('EDX Spectrum')
            else:
                self.dEDX = self.wEDX.addDisplay('EDX Display', 2,2,3,1)
                self.pr1 = self.dEDX.AddSpectrum('EDX Spectrum',4000, self.TIA.Calibration1D(0,1,0))
        else:
            self.wEDX = self.TIA.AddDisplayWindow()
            self.wEDX.name = window_name
            self.dEDX = self.wEDX.addDisplay('EDX Display', 2,2,3,1)
            self.pr1 = self.dEDX.AddSpectrum('EDX Spectrum', 4000, self.TIA.Calibration1D(0,1,0))
        self.TIA.ActivateDisplayWindow(window_name)
       

    def acquire_point_EDX(self, beamposition, eds_dwell=0.1,dispersion_number=14,spotnumber=3):
        '''
        Acquire EDX spectrum at given beam position.
        Parameters
        ----------
        acqsecs : float
            acquisition time in seconds.
        eds_dwell : float
            dwell time in seconds.
            
            I need to figure out what does the difference between acqsecs and dwell time mean 
            for a point spectrum acquisition.

        Returns
        -------
        edx_data : array
            EDX spectrum.
        '''
        
        self.AcqManager.Reset()
        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        current_spotnumber =self.Ill.SpotsizeIndex
        self.Ill.SpotSizeIndex = spotnumber
        window_name = 'EDX Window'

        ## Might have to pass in specific dispersion value to create the EDX window.
        self.create_or_set_EDX_window(window_name)

        if not self.AcqManager.DoesSetupExist(window_name):
            self.AcqManager.AddSetup(window_name)

        self.AcqManager.SelectSetup(window_name)

        ## Set Spectroscope Parameters
        self.spectroscope.AcquireMode = 1 #0=continuous, 1=single (Indicates adding of spectra)
        self.spectroscope.DwellTime = eds_dwell
        self.spectroscope.Dispersion = self.spectroscope.DispersionNames[dispersion_number]
        ## Make a check if the dispersion provided by the user is actually available and can be set.
        # for ii in range(self.spectroscope.DispersionNames.count):
        #     print(self.spectroscope.DispersionNames[ii])
        self.AcqManager.LinkSignal('EDX', self.pr1)
        self.AcqManager.Stop()
        if (not self.AcqManager.CanStart):
            print('EDX Cannot Start')

        self.AcqManager.Reset()
        pos = self.TIA.PositionCollection()
        ## Fix this
        pos.AddPosition(beamposition[0],beamposition[1])
        self.Ill.BeamBlanked = False
        self.AcqManager.AcquireSet(pos, eds_dwell)
        while self.AcqManager.IsAcquiring:
            pass
        self.Ill.BeamBlanked = True    
        edx_spectrum = np.array(self.pr1.Data.Array)
        specSize = (self.spectroscope.AcquireRange.End-self.spectroscope.AcquireRange.Start) / self.pr1.Calibration.Delta
        Offset = self.pr1.Calibration.Offset
        Calindex = self.pr1.Calibration.CalIndex
        Acquired_Dispersion = self.pr1.Calibration.Delta
        print('Acquired_Dispersion',Acquired_Dispersion)

        # Set the previous spotsize back
        self.Ill.SpotSizeIndex = current_spotnumber
        
        #print('Pr1 Spec Size:', specSize)
        #print('Pr1 Calibration Offset:',Offset)
        #print('Pr1 Calibration CalIndex:',Calindex)
        return edx_spectrum, Acquired_Dispersion

    def acquire_haadf(self, dwell, shape, offset=(0,0)):
        '''
        Acquire HAADF image with given dwell time and shape.
        Parameters
        ----------
        dwell : float
            dwell time in seconds.
        shape : tuple,array
            shape of the image.
        offset : tuple,array
            offset of the image from the current center (might have issues if more than one value is non-zero)

        Returns
        -------
        haadf_data : array
            HAADF image.
        '''

        ## Add the haadf detector to the acquistion manager
        detector_haadf = self.Acq.Detectors(0)
        self.Acq.AddAcqDevice(detector_haadf)

        sizeX = shape[0]
        sizeY = shape[1]
        centerX = offset[0]
        centerY = offset[1]

        print('Acquiring image with shape = {}, {}, offset = {}, {}'.format(sizeX, sizeY, centerX, centerY))

        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        window_name = 'HAADF'
        self.create_or_set_display_window(sizeX,sizeY,window_name)
        if not self.AcqManager.DoesSetupExist(window_name):
            self.AcqManager.AddSetup(window_name)
        self.AcqManager.SelectSetup(window_name)
        scrange = self.TIA.ScanningServer().GetTotalScanRange
        length = np.maximum(sizeX, sizeY)
        startX = scrange.StartX/length*sizeX
        endX = scrange.EndX/length*sizeX
        startY = scrange.StartY/length*sizeY
        endY = scrange.EndY/length*sizeY
        resolution = (endX-startX)/sizeX

        self.TIA.ScanningServer().SetFrameScan(self.TIA.Range2D(startX,startY,endX,endY), resolution) # can resolution be different in x and y?
        self.TIA.ScanningServer().DwellTime = dwell

        calX = self.TIA.ScanningServer().ScanResolution
        calY = self.TIA.ScanningServer().ScanResolution

        # Needed in case someone runs search between Automation searches
        self.TIA.ScanningServer().AcquireMode = 1 #0=continuous, 1=single
        self.TIA.ScanningServer().ScanMode = 2 #0=spot, 1=line, 2=frame

        self.AcqManager.LinkSignal('Analog3', self.d1.Image)
        self.Ill.BeamBlanked = False
        self.AcqManager.Start()
        while self.AcqManager.IsAcquiring:
            pass
        self.Ill.BeamBlanked = True

        data = self.disp.Data
        image_data = np.array(data.Array)
        unit1 = self.d1.SpatialUnit  # Returns the spatial unit of the image
        unitName = unit1.unitString # returns the unit of the scale
        self.AcqManager.unlinkAllSignals()
        ## Remove the acqusition device from the acquisition manager
        # Important to remove since we will use the camera to acquire the ED
        # However removing and adding the device might be time consuming so may need refactoring into separate function. (Check)
        self.Acq.RemoveAllAcqDevices()
        return image_data, calX, calY, unitName

    def acquire_haadf_live_scan(self, dwell, shape, offset=(0,0)):
        detector_haadf = self.Acq.Detectors(0)
        self.Acq.AddAcqDevice(detector_haadf)

        sizeX = shape[0]
        sizeY = shape[1]
        centerX = offset[0]
        centerY = offset[1]

        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        window_name = 'HAADF Live Scan'
        self.create_or_set_display_window(sizeX,sizeY,window_name)

        if not self.AcqManager.DoesSetupExist(window_name):
            self.AcqManager.AddSetup(window_name)
        self.AcqManager.SelectSetup(window_name)
        scrange = self.TIA.ScanningServer().GetTotalScanRange
        length = np.maximum(sizeX, sizeY)
        startX = scrange.StartX/length*sizeX
        endX = scrange.EndX/length*sizeX
        startY = scrange.StartY/length*sizeY
        endY = scrange.EndY/length*sizeY
        resolution = (endX-startX)/sizeX
        self.TIA.ScanningServer().SetFrameScan(self.TIA.Range2D(startX,startY,endX,endY), resolution) # can resolution be different in x and y?
        self.TIA.ScanningServer().DwellTime = dwell

        calX = self.TIA.ScanningServer().ScanResolution
        calY = self.TIA.ScanningServer().ScanResolution

        # Needed in case someone runs search between Automation searches
        self.TIA.ScanningServer().AcquireMode = 0 #0=continuous, 1=single
        self.TIA.ScanningServer().ScanMode = 2 #0=spot, 1=line, 2=frame

        self.AcqManager.LinkSignal('Analog3', self.d1.Image)
        self.Ill.BeamBlanked = False
        self.AcqManager.Start()
    
    def stop_haadf_live_scan(self):
        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        self.Ill.BeamBlanked = True
        self.AcqManager.unlinkAllSignals()
        self.Acq.RemoveAllAcqDevices()

    def acquire_point_ed(self, ExposureTime=0.1, ImageSize=2,binning=2):
        '''
        Acquire electron diffraction pattern.
        Parameters
        ----------
            shape : tuple,array
                shape of the image.
            ExposureTime : float
                The ExposureTime of the camera in seconds.
            ImageSize : int
                The size of the detector used for the acquisition.
                Note this is different than the shape of the image.
                I will exlain this in the future when I understand it better.
                0 = full, 1 = half, 2 = quarterm 3 = eighth.
                Recommended values are 1 or 2. 
                I need to check if 3 is valid since it is the avialable in the TIA GUI.
        Returns
        -------
        ed_data : array
            electron diffraction pattern.
        '''
        self.TIA.ActivateDisplayWindow('CCD Search')
        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        self.Acq.RemoveAllAcqDevices()
        
        # Set the Ceta camera to the ccdserver
        # self.ccdserver.camera = self.ccdserver.cameraNames[0]
        # self.ccdserver.AcquireMode = 1
        # self.ccdserver.IntegrationTime = ExposureTime
        # self.ccdserver.Binning = binning

        ceta_camera = self.Acq.Cameras(0)
        Acqparams = ceta_camera.AcqParams
        Acqparams.Binning = binning
        Acqparams.ImageSize = ImageSize
        Acqparams.ExposureTime = ExposureTime
        self.Acq.AddAcqDevice(ceta_camera)
        if ImageSize == 0:
            shape = 2048
        elif ImageSize == 1:
            shape = 1024
        elif ImageSize == 2:
            shape = 512
        elif ImageSize == 3:
            shape = 256
        
        #self.ccdserver.ImageSize = ImageSize #0 = full, 1 = half, 2 = quarterm 3 = eighth.
        # window_name = 'ED'
        # self.create_or_set_display_edwindow(shape,window_name)
        # if not self.AcqManager.DoesSetupExist(window_name):
        #     self.AcqManager.AddSetup(window_name)
        # self.AcqManager.SelectSetup(window_name)
        acquired_image=self.Acq.AcquireImages()

        with safearray_as_ndarray:
            image_data = np.array(acquired_image(0).AsSafeArray)
        while self.AcqManager.IsAcquiring:
            pass
        self.Ill.BeamBlanked = True
        
        CCD_window = self.TIA.ActiveDisplayWindow().Name
        Im1 = CCD_window.FindDisplay(CCD_window.DisplayNames[1])
        unit = Im1.SpatialUnit
        
    


        
        # ed_disp = CCD_window.addDisplay('ED Display', 0,1,3,1)
        # recidisp = ed_disp.AddImage('Image 1', shape, shape, self.TIA.Calibration2D(0,0,1,1,0,0))
        # acquired_image=self.Acq.AcquireImages()
        self.AcqManager.unlinkAllSignals()
        self.Acq.RemoveAllAcqDevices()
        #print('SPatial Unit:',ed_disp.SpatialUnit)
        # unit1 =self.ED1.SpatialUnit  # Returns the spatial unit of the image
        # print('Spatial Unit:',unit1.unitString)

        return image_data
    
    def acquire_point_ed_without_Window(self, ExposureTime=0.1, ImageSize=2,binning=2,spotnumber=9):
        '''
        Acquire electron diffraction pattern without creating a new window. 
        This splits the HAADF into into two windows and then acquires the ED in the second window.
        Parameters are taken from the second window.
        Parameters
        ----------
            shape : tuple,array
                shape of the image.
            ExposureTime : float
                The ExposureTime of the camera in seconds.
            ImageSize : int
                The size of the detector used for the acquisition.
                Note this is different than the shape of the image.
                I will exlain this in the future when I understand it better.
                0 = full, 1 = half, 2 = quarter, 3 = eighth.
                Recommended values are 1 or 2. 
                I need to check if 3 is valid since it is the avialable in the TIA GUI.
        Returns
        -------
        ed_data : array
            electron diffraction pattern.
        '''
        ## Check if we have to activate new display window or not.

        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        self.Acq.RemoveAllAcqDevices()
        self.Ill.SpotSizeIndex = spotnumber
        ceta_camera = self.Acq.Cameras(0)
        self.Acq.AddAcqDevice(ceta_camera)

        Acqparams = ceta_camera.AcqParams
        Acqparams.Binning = binning
        Acqparams.ImageSize = ImageSize
        Acqparams.ExpsosureTime = ExposureTime

        ceta_camera.AcqParams = Acqparams
        self.Ill.BeamBlanked = False

        ED_patternsAcquired = self.Acq.AcquireImages()
        self.Ill.BeamBlanked = True

        with safearray_as_ndarray:
            ED_data = np.array(ED_patternsAcquired(0).AsSafeArray)

        current_ed_window = self.TIA.ActiveDisplayWindow()
        print('Current ED Window:', current_ed_window.Name)
        ed_display = current_ed_window.FindDisplay(current_ed_window.DisplayNames[1])
        ed_Image = ed_display.Image
        unit = ed_display.SpatialUnit
        unitName = unit.unitString
        ed_Image_calibration = ed_Image.Calibration
        pixel_to_meters = ed_Image_calibration.DeltaX
        print('Pixel to meters:', pixel_to_meters)
        ## I need to add a check here to see if the image calibration changes with the magnification.
        self.AcqManager.unlinkAllSignals()
        return ED_data, pixel_to_meters, unitName
        

    def acquire_haadf_move_beam(self, dwell, shape, offset=(0,0), beam_posX=0, beam_posY=0):
        '''
        Acquire HAADF image with given dwell time and shape.
        Parameters
        ----------
        dwell : float
            dwell time in seconds.
        shape : tuple,array
            shape of the image.
        offset : tuple,array
            offset of the image from the current center (might have issues if more than one value is non-zero)
        beam_pos : tuple,array
            Set the position of the beam in m.

        Returns
        -------
        haadf_data : array
            HAADF image.
        '''
        ## Add the haadf detector to the acquistion manager
        detector_haadf = self.Acq.Detectors(0)
        self.Acq.AddAcqDevice(detector_haadf)

        sizeX = shape[0]
        sizeY = shape[1]
        centerX = offset[0]
        centerY = offset[1]

        print('Acquiring image with shape = {}, {}, offset = {}, {}'.format(sizeX, sizeY, centerX, centerY))

        if self.AcqManager.IsAcquiring:
            self.AcqManager.Stop()
        window_name = 'HAADF'
        self.create_or_set_display_window(sizeX,sizeY,window_name)
        if not self.AcqManager.DoesSetupExist(window_name):
            self.AcqManager.AddSetup(window_name)
        self.AcqManager.SelectSetup(window_name)
        scrange = self.TIA.ScanningServer().GetTotalScanRange
        length = np.maximum(sizeX, sizeY)
        startX = scrange.StartX/length*sizeX
        endX = scrange.EndX/length*sizeX
        startY = scrange.StartY/length*sizeY
        endY = scrange.EndY/length*sizeY
        resolution = (endX-startX)/sizeX

        self.TIA.ScanningServer().SetFrameScan(self.TIA.Range2D(startX,startY,endX,endY), resolution) # can resolution be different in x and y?
        self.TIA.ScanningServer().DwellTime = dwell

        calX = self.TIA.ScanningServer().ScanResolution
        calY = self.TIA.ScanningServer().ScanResolution

        # Needed in case someone runs search between Automation searches
        self.TIA.ScanningServer().AcquireMode = 1 #0=continuous, 1=single
        self.TIA.ScanningServer().ScanMode = 2 #0=spot, 1=line, 2=frame

        self.AcqManager.LinkSignal('Analog3', self.d1.Image)
        self.Ill.BeamBlanked = False
        self.AcqManager.Start()
        while self.AcqManager.IsAcquiring:
            pass
        self.Ill.BeamBlanked = True

        data = self.disp.Data
        image_data = np.array(data.Array)
        unit1 = self.d1.SpatialUnit  # Returns the spatial unit of the image
        unitName = unit1.unitString # returns the unit of the scale

        # --- Scan range check ---
        # Make sure beam_posX and beam_posY are within the scan range
        if ((beam_posX < scrange.StartX or beam_posX > scrange.EndX) or
            (beam_posY < scrange.StartY or beam_posY > scrange.EndY)):
            print(f"[ERROR] Beam position ({beam_posX}, {beam_posY}) is outside scan range X:[{scrange.StartX}, {scrange.EndX}], Y:[{scrange.StartY}, {scrange.EndY}]. Returning HAADF only.")
            self.AcqManager.unlinkAllSignals()
            self.Acq.RemoveAllAcqDevices()
            return image_data, calX, calY, unitName

        ## Set the beam position to required position
        Marker = self.d1.FindObject("wtipBeamMarker")
        if Marker is None:
            Marker = self.d1.AddBeamPositionMarker("wtipBeamMarker", self.TIA.Position2D(beam_posX, beam_posY))
        else:
            Marker.Position = self.TIA.Position2D(beam_posX, beam_posY)
        self.TIA.ScanningServer().BeamPosition = self.TIA.Position2D(beam_posX, beam_posY)

        self.AcqManager.unlinkAllSignals()
        ## Remove the acqusition device from the acquisition manager
        self.Acq.RemoveAllAcqDevices()
        return image_data, calX, calY, unitName
    
    def move_stage_delta(self, dX=0, dY=0, dZ=0, dA=0, dB=0,axis=3):
        '''
        Move the stage by given delta values.
        Parameters
        ----------
        dX : float
            delta x in m.
        dY : float
            delta y in m.
        dZ: float
            delta z in m.
        dA: float
            delta in alpha tilt in radians.
        dB: float   
            delta in beta tilt in radians.
        axis: int
            axis to move axisX = 1, axisY = 2, axisXY = 3, axisZ = 4, axisA = 8, axisB = 16
        Returns
        -------
        Stage position: 
        '''                                                 

        #n = int('{}{}{}{}{}'.format(int(dB==1), int(dA==1), int(dZ==1), int(dY==1), int(dX==1)), 2)
        
        print('Moving by {}, {}, {}, {}, {}'.format(dX, dY, dZ, dA, dB))
        stageObj = self.Stage.Position
        stageObj.X += float(dX)
        stageObj.Y += float(dY)
        stageObj.Z += float(dZ)
        stageObj.A += float(dA)
        stageObj.B += float(dB)
        self.Stage.GoTo(stageObj, axis) # n =15 is not present in the documentation if it doesn't work then another number.

        currentStagePos = self.Stage.Position
        return currentStagePos.X, currentStagePos.Y, currentStagePos.Z, currentStagePos.A, currentStagePos.B

    def change_defocus(self, df):
        '''
        Changes the defocus
        
        Parameters
        ----------
        df : float
            Amount of defocus to change (in metres)
        '''
        print('Changing defocus by {}'.format(df))
        currentDF = self.Proj.Defocus
        self.Proj.Defocus = currentDF + df
        return self.Proj.Defocus
    
    def set_stem_mangification(self, setMag):
        '''
        Set the magnification of the STEM mode using the illumination mode
        
        Parameters
        ----------
        magIndex : int the magnification to set
            
        '''
        availMag = [2500,5000,7100,10000]
        if setMag in availMag:
            self.Ill.StemMagnification = setMag
        else:
            print("Available Magnficiation Values are:", availMag)

        return self.Proj.Magnification
    def rotation_center(self, new_center=None):
        """
        Get or set the rotation center of the microscope.
        new_center: tuple or list of (x, y)
        """
        rc = self.Ill.RotationCenter  # get the current rotation center object

        if new_center is None:
        # Read mode: return the current X and Y
            return {"X": rc.X, "Y": rc.Y}

        else:
            # Write mode: set new X and Y values
            rc.X = new_center[0]
            rc.Y = new_center[1]
            return {"X": rc.X, "Y": rc.Y}  # return updated values for confirmation

    # microscope.Camera.MainScreen values (verified on instrument):
    #   1 = screen in motion (never set)
    #   2 = screen UP
    #   3 = screen DOWN
    _SCREEN_UP   = 2
    _SCREEN_DOWN = 3

    def screen_up(self):
        """Raise the fluorescent screen (MainScreen = 2)."""
        self._microscope.Camera.MainScreen = self._SCREEN_UP

    def screen_down(self):
        """Lower the fluorescent screen (MainScreen = 3)."""
        self._microscope.Camera.MainScreen = self._SCREEN_DOWN

    def get_screen_position(self):
        """Return current screen position as a string: 'up', 'down', or 'moving'."""
        pos = self._microscope.Camera.MainScreen
        return {self._SCREEN_UP: 'up', self._SCREEN_DOWN: 'down', 1: 'moving'}.get(pos, 'unknown')



class themis_server():
    def __init__(self, port, rpchost, rpcport, SIM=False, Test=False, TIA=True):
        self.microscope = TIA_control()

        # --- Set up ZMQ context and socket ---
        self.context = zmq.Context()
        self.serverSocket = self.context.socket(zmq.REP)
        self.serverSocket.setsockopt(zmq.LINGER, 0)

        address = f"tcp://*:{port}"
        try:
            self.serverSocket.bind(address)
            print(f"[INFO] Themis server online at {address}")
        except zmq.ZMQError as e:
            if getattr(e, "errno", None) in (zmq.EADDRINUSE, 98, 10048):
                print(f"[ERROR] Port {port} is still in use.\n"
                      f"➡  Close the conflicting process manually or pick another port.")
                self.serverSocket.close(0)
                self.context.term()
                sys.exit(1)
            else:
                raise

        # --- Graceful shutdown handler ---
        def shutdown_handler(signum, frame):
            print("\n[INFO] Shutting down Themis server...")
            try:
                self.serverSocket.close(0)
                self.context.term()
            finally:
                sys.exit(0)

        signal.signal(signal.SIGINT, shutdown_handler)
        signal.signal(signal.SIGTERM, shutdown_handler)

        self.refImage = None

        # --- Main server loop ---
        try:
            while True:
                data = self.serverSocket.recv()
                self.d = pickle.loads(data)
                instruction = self.d.get('type', None)
                print(f"[INFO] Received instruction: {instruction}")

                reply_message = 'ok'
                reply_data = None

                if instruction == 'ping':
                    reply_message = 'pinged'
                elif instruction == 'get_stage_pos':
                    reply_message = 'stage position obtained'
                    reply_data = self.microscope.get_stage_pos()
                elif instruction == 'HAADF':
                    reply_message = 'HAADF acquired'
                    reply_data = self.microscope.acquire_haadf(
                        self.d['dwell'], self.d['shape'], self.d['offset']
                    )
                elif instruction == 'point_edx':
                    reply_message = 'EDX acquired'
                    reply_data = self.microscope.acquire_point_EDX(
                        self.d['beamposition'], self.d['eds_dwell'],
                        self.d['dispersion_number'], self.d['spotnumber']
                    )
                elif instruction == 'point_ed_without_window':
                    reply_message = 'ED acquired (no window)'
                    reply_data = self.microscope.acquire_point_ed_without_Window(
                        self.d['ExposureTime'], self.d['ImageSize'],
                        self.d['binning'], self.d['spotnumber']
                    )
                elif instruction == 'HAADF_beampos':
                    reply_message = 'HAADF acquired with beam position'
                    reply_data = self.microscope.acquire_haadf_move_beam(
                        self.d['dwell'], self.d['shape'], self.d['offset'],
                        self.d['x'], self.d['y']
                    )
                elif instruction == 'move_stage_delta':
                    self.microscope.move_stage_delta(
                        self.d['dX'], self.d['dY'], self.d['dZ'],
                        self.d['dA'], self.d['dB'], self.d['axis']
                    )
                    reply_message = 'stage moved'
                    reply_data = self.microscope.get_stage_pos()
                elif instruction == 'change_defocus':
                    new_df = self.microscope.change_defocus(self.d['df'])
                    reply_message = f'Defocus changed to {new_df}'
                elif instruction == 'set_stem_magnification':
                    self.microscope.set_stem_mangification(self.d['magIndex'])
                    reply_message = f'Magnification set to {self.microscope.Ill.StemMagnification}'
                elif instruction == 'RotationCenter':
                    if 'new_center' in self.d and self.d['new_center'] is not None:
                        reply_data = self.microscope.rotation_center(self.d['new_center'])
                        reply_message = 'RotationCenter updated'
                    else:
                        reply_data = self.microscope.rotation_center()
                        reply_message = 'RotationCenter read'
                elif instruction == 'screen_up':
                    self.microscope.screen_up()
                    reply_message = 'screen up'
                elif instruction == 'screen_down':
                    self.microscope.screen_down()
                    reply_message = 'screen down'
                elif instruction == 'get_screen_position':
                    reply_data = self.microscope.get_screen_position()
                    reply_message = f'screen position: {reply_data}'
                elif instruction == 'acquire_haadf_live_scan':
                    reply_data = self.microscope.acquire_haadf_live_scan(self.d['dwell'], self.d['shape'], self.d['offset'])
                    reply_message = 'HAADF live scan acquiring'
                elif instruction == 'stop_haadf_live_scan':
                    reply_data = self.microscope.stop_haadf_live_scan()
                    reply_message = 'HAADF live scan stopped'
                else:
                    reply_message = f'Unknown instruction: {instruction}'

                reply_d = {'reply_message': reply_message, 'reply_data': reply_data}
                self.serverSocket.send(pickle.dumps(reply_d))

        except Exception as e:
            print(f"[ERROR] Unexpected server error: {e}")
            self.serverSocket.close(0)
            self.context.term()
            raise



if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Themis server for 4DSTEM EDX measurements')
    parser.add_argument('--serverport', action='store', type=int, default=7001, help='server port')
    parser.add_argument('--rpchost', action='store', type=str, default='localhost', help='rpc host')
    parser.add_argument('--rpcport', action='store', type=int, default=7072, help='rpc port')
    parser.add_argument('--tia', action='store', type=bool, default=True, help='set TIA control')

    args = parser.parse_args()

    serverport = args.serverport
    rpchost = args.rpchost
    rpcport = args.rpcport
    ## If we were to add a CEOS control in the future we can build upon this by adding another flag for CEOS
    tia = True
    
    server = themis_server(serverport, rpchost, rpcport, TIA=tia)

        