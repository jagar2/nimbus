# -*- coding: utf-8 -*-
"""
Built by @ Tara Mishra. 
Capabilities currently include:
- Get stage position
- Acquire HAADF image
- Acquire EDS spectrum
- Acquire electron diffraction pattern
- Move stage by delta value

Modified from the Beacon client. Originally created for BEACON by @Alexander Pattison. 
"""

import zmq
import pickle
import argparse
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern
from scipy.signal import argrelextrema
import numpy as np
import time
import matplotlib.pyplot as plt
import os
from tqdm import tqdm


class ThemisClient:
    def __init__(self, host, port):
        try:
            context = zmq.Context()
            self.client_socket = context.socket(zmq.REQ)
            self.client_socket.connect(f"tcp://{host}:{port}")
            print(f'Connecting to themis server at {host}:{port}')
        except Exception:
            print('Start the themis server')
            exit()
        
        self.socket_test()
    
    def send_traffic(self, message):
        '''
        Sends and receives messages from the server.
        
        Parameters
        ----------
        message : dict
            Message for the server.
        
        Returns
        -------
        response : dict
            Response from the server.
        '''
        try:
            self.client_socket.send(pickle.dumps(message))
            response = pickle.loads(self.client_socket.recv())
            return response
        except zmq.error.Again:
            # Possible during timeout;
            return None
    
    def socket_test(self):
        '''
        Performs a socket test by sending a ping message to the server.
        Waits 5 seconds for a reply before checking.
        '''
        # Set a 2s time out for the initial ping
        self.client_socket.setsockopt(zmq.RCVTIMEO, 2000)
        d = {'type': 'ping'}
        response = self.send_traffic(d)

        qval = response.get('reply_message') if response else None

        if qval == "pinged":
            print(qval)
            print("The server is now connected and ready")
            # Reset to blocking mode for all future calls
            self.client_socket.setsockopt(zmq.RCVTIMEO, -1)
        else:
            print("Please make sure the server in the support PC is running.")
        
    def get_stage_pos(self):
        '''
        Gets the stage position by sending a request to the server.
        '''
        d = {'type': 'get_stage_pos'}
        response = self.send_traffic(d)
        return response['reply_data']

    def get_haadf(self, dwell, shape, offset):
        '''
        Acquire HAADF image
        
        Parameters
        ----------
        dwell : float
            The dwell time for the image acquisition.
        shape : tuple
            The shape of the image to be acquired.
        offset : tuple
            The offset for the image acquisition.
        '''
        # Create the message dictionary
        d = {
            'type': 'HAADF',
            'dwell': dwell,
            'shape': shape,
            'offset': offset,
        }
        # Send the message and return the response
        return self.send_traffic(d)

    def acquire_haadf_live_scan(self, dwell, shape, offset):
        '''
        Start HAADF live scan
        
        Parameters
        ----------
        dwell : float
            The dwell time for the image acquisition.
        shape : tuple
            The shape of the image to be acquired.
        offset : tuple
            The offset for the image acquisition.
        '''
        # Create the message dictionary
        d = {
            'type': 'acquire_haadf_live_scan',
            'dwell': dwell,
            'shape': shape,
            'offset': offset,
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def stop_haadf_live_scan(self):
        '''
        Stop HAADF live scan
        '''
        # Create the message dictionary
        d = {
            'type': 'stop_haadf_live_scan',
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def get_haadf_beampos(self, dwell, shape, offset,beampos):
        '''
        Acquire HAADF image
        
        Parameters
        ----------
        dwell : float
            The dwell time for the image acquisition.
        shape : tuple
            The shape of the image to be acquired.
        offset : tuple
            The offset for the image acquisition.
        beampos : tuple
            Position to setup the beam in meters 
        '''
        # Create the message dictionary
        d = {
            'type': 'HAADF_beampos',
            'dwell': dwell,
            'shape': shape,
            'offset': offset,
            'x': beampos[0],
            'y': beampos[1],
        }
        # Send the message and return the response
        return self.send_traffic(d)

    def get_point_edx(self, beamposition,eds_dwell,dispersion_number=14,spotnumber=3):
        '''
        Acquire EDS spectrum
        
        Parameters
        ----------
        eds_dwell : float
            The dwell time for the EDS acquisition.
        '''

        """
        Add a dispersion check here. in the server you can check using XrayServer.DispersionNames()
        """
        print("Spot number is set to:", spotnumber)
        # Create the message dictionary
        d = {
            'type': 'point_edx',
            'beamposition': beamposition,
            'eds_dwell': eds_dwell,
            'dispersion_number': dispersion_number,
            'spotnumber': spotnumber,
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def get_point_ed_without_window(self,ExposureTime,ImageSize=2,binning=2,spotnumber=9):
        '''
        Acquire electron diffraction pattern
        Parameters
        ----------
            ExposureTime : float
                The exposure time for the image acquisition.
            ImageSize : int
                The size of the image to be acquired. 0 = Full (2048), 1 = Half(1024), 2 = Quarter(512), 3 = Eighth (256)
            binning : int
                The binning factor for the image acquisition. 0 = 1x1, 1 = 2x2, 2 = 4x4 
        
        '''
        # Create the message dictionary
        d = {
            'type': 'point_ed_without_window',
            'ExposureTime': ExposureTime,
            'ImageSize': ImageSize,
            'binning': binning,
            'spotnumber': spotnumber,
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def move_stage_delta(self, dX,dY,dZ,dA,dB):
        '''
        Move stage by a delta value
        Parameters
        ----------
            dX : float
                The delta X value for the stage movement.
            dY : float
                The delta Y value for the stage movement.
            dZ : float
                The delta Z value for the stage movement.
            dA : float
                The delta A value for the stage movement.
            dB : float
                The delta B value for the stage movement.
        
        axis {determined internally}
        axis to move axisX = 1, axisY = 2, axisXY = 3, axisZ = 4, axisA = 8, axisB = 16
        Alex's code has axis = 15 however, this is not in the documentation; check this in the scope
        '''
        
        # Now only xy axis is operational
        
        if not any([dX, dY, dZ, dA, dB]):
            print("No movement done")
            return "No movement done"

        if dX != 0 or dY!=0:
            axis = 3

        elif dA != 0:
            axis = 8
        else:
            print("This movement has not been coded yet")
            return "This movement has not been coded yet"
        d = {
            'type': 'move_stage_delta',
            'dX': dX,
            'dY': dY,
            'dZ': dZ,
            'dA': dA,
            'dB': dB,
            'axis': axis,
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def set_defocus(self, defocus):
        '''
        Set the defocus value 
        Parameters:
        ---------
        defocus : float
            The defocus value to be set.
        '''
        try: 
            d = {
                'type': 'set_defocus',
                'df': defocus
            }
            return self.send_traffic(d)
        except Exception as e:
            logging.error(f"Error setting defocus: {e}")
            return None
        
    
    def evaluate_focus_quality(self,defocus,dwell,shape,offset):
        '''
        Evaluate the quality of the focus using the HAADF image
        '''
        
    
        self.set_defocus(float(defocus))
        print('Set defocus to:', defocus)
        # Acquire the HAADF image with the set defocus
        haadf_data = self.get_haadf(dwell,shape,offset)

        haadf_image = haadf_data['reply_data'][0]
        # Calculate the normalized variance of the HAADF image
        normalized_variance = np.var(haadf_image) / np.mean(haadf_image)**2
        return normalized_variance


    def auto_focus_bo(self,dwell, shape, offset,bounds, num_iterations=10,ucb_factor=2.0, plot_uncertainty=False,saveDir=None):
        '''
        Make the optimal C1 focus. Using Bayesian optimization;
        Based on: https://doi.org/10.1088/1361-6528/acf938; https://doi.org/10.1016/0304-3991(90)90081-V
        Implemented using the scikit-learn package. 
        Parameters
        ----------
        Following are for the HAADF imaging conditions
            dwell : float
                The dwell time for the image acquisition.
            shape : tuple
                The shape of the image to be acquired.
            offset : tuple
                The offset for the image acquisition.
        Following parameters are for the defocus search.
    
        '''
        '''
        Make the autofocus using the maximal variance of the HAADF image'''
    
        ### Implement the objective function 
            
    
        ## Define the kernel; Matern(nu->infinty) = RBF
        kernel = ConstantKernel() * Matern()
    
        ## Intilialize the GP regressor
        gp = GaussianProcessRegressor(kernel=kernel, alpha=1e-10)
    
        # Intialize the data
    
        x_min, x_max = bounds
        # Generate an initial random point from a uniform distribution
        X = np.array([[np.random.uniform(x_min, x_max)]])
        y = np.array([self.evaluate_focus_quality(X[0, 0],dwell, shape, offset)])
        for i in range(num_iterations):
                # Fit the GP regressor
                gp.fit(X, y)
    
                # Get the mean and uncertainty at the current points
                x = np.linspace(x_min, x_max, 1000).reshape(-1, 1)
                mean, std = gp.predict(x, return_std=True)
    
                # Select the next point using the acquisition function
                ucb = mean + ucb_factor * std
                x_next = x[np.argmax(ucb)]
    
                # Check if x_next is already in X
                if np.any(np.isclose(X, x_next)):
                    continue
                
                # Evaluate the focus quality at the new point
                y_next = self.evaluate_focus_quality(x_next[0],dwell,shape, offset)
    
                # Append the new data
                X = np.vstack((X, x_next))
                y = np.append(y, y_next)
    
                # Early stopping check
                if i > 2:
                    maxima_ucb = argrelextrema(ucb, np.greater)[0]
                    if len(maxima_ucb) > 0:
                        max_ucb = np.max(ucb)
                        max_ucb_index = np.argmax(ucb)
                        if np.all(ucb[maxima_ucb] < max_ucb * 0.9):
                            break
                        
                if plot_uncertainty:
                    self.plot_uncertainty(X, y, x, mean, ucb_factor, std, x_min=x_min, x_max=x_max,saveDir=saveDir)
    
        return X[-1, 0]

    def plot_uncertainty(self,X, y_mod, x, y_pred, ucb_factor, sigma, x_min=None, x_max=None,saveDir=None):
        # Plot the function, the prediction and the confidence interval
        fig, ax = plt.subplots()
        ax.plot(X, y_mod, 'r.', markersize=10, label=u'Observations')
        ax.plot(x, y_pred, 'b-', label=u'Prediction')
        ax.fill(np.concatenate([x, x[::-1]]),
                 np.concatenate([y_pred - ucb_factor * sigma,
                                (y_pred + ucb_factor * sigma)[::-1]]),
                 alpha=.5, fc='b', ec='None', label='99.7% confidence interval')
        ax.set_xlabel('$x$')
        ax.set_ylabel('$f(x)$')
        if x_min is not None and x_max is not None:
            ax.set_xlim(x_min, x_max)
        ax.legend(loc='upper left')
        fig.savefig(os.path.join(saveDir, f'uncertainty_{time.time()}.pdf'), bbox_inches='tight')
        return fig, ax

    def eucentric_height(self):
        '''
        TO BE IMPLEMENTED:
        Set the eucentric height of the stage by moving Z.
        
        Parameters
        ----------
        '''
        pass
    
    def set_stem_magnification(self, magIndex):
        '''
        Set the magnifcation of the microscope.
        Parameters
        ----------
        mag : int
            The discrete magnification index to be set.
            magIndex:
                0 = 5kX,

        '''
        d = {
            'type': 'set_stem_magnification',
            'magIndex': magIndex
        }
        return self.send_traffic(d)
    
    def get_haadf_grid_scan(self, magnification, dwell, shape, offset, bounds, n_tiles_x=3, n_tiles_y=3, wait=1.0):
        '''
        Acquire a scan of the grid of the sample by moving the stage.

        Parameters
        ----------
        magnification: int
            Magnification of the HAADF Image (unused, for user reference).
            ### I will use this later to set the correct magnification.
        dwell: float
            Dwell time for each HAADF image.
        shape: tuple
            Shape of each HAADF image (ny, nx). Usually (512, 512).
        offset: tuple
            Offset for the HAADF image.
        bounds: tuple
            ((x_min, x_max), (y_min, y_max)) in meters for the grid scan area.
        n_tiles_x: int
            Number of tiles in X (columns).
        n_tiles_y: int
            Number of tiles in Y (rows).
        wait: float
            Wait time (in seconds) after each stage move.

        Returns
        -------
        mosaic : np.ndarray
            The tiled HAADF image.
        '''
        ## Add TQMD progress bar here.
        # Get initial stage position
        stage_pos = self.get_stage_pos()
        x0, y0 = stage_pos[0], stage_pos[1]
        # Compute grid positions
        (x_min, x_max), (y_min, y_max) = bounds
        x_grid = np.linspace(x0 + x_min, x0 + x_max, n_tiles_x)
        y_grid = np.linspace(y0 + y_min, y0 + y_max, n_tiles_y)


        # Prepare storage for images
        img_shape = shape
        mosaic = np.zeros((n_tiles_y * img_shape[0], n_tiles_x * img_shape[1]), dtype=np.float32)

        total_tiles = n_tiles_x * n_tiles_y
        with tqdm(total=total_tiles, desc="HAADF Grid Scan") as pbar:
            for i, y in enumerate(y_grid):
                for j, x in enumerate(x_grid):
                    # Move stage to (x, y)
                    dx = float(x - self.get_stage_pos()[0])
                    dy = float(y - self.get_stage_pos()[1])
                    print('dx:', dx, ' dy:', dy)
                    self.move_stage_delta(dx, dy, 0, 0, 0)
                    time.sleep(wait)  # Wait for the stage to settle
    
                    # Acquire HAADF image
                    haadf_data = self.get_haadf(dwell, shape, offset)
                    haadf_img = haadf_data['reply_data'][0]
    
                    # Place the image in the correct tile
                    y_start = i * img_shape[0]
                    y_end = y_start + img_shape[0]
                    x_start = j * img_shape[1]
                    x_end = x_start + img_shape[1]
                    mosaic[y_start:y_end, x_start:x_end] = haadf_img
    
                    pbar.update(1)  # Update progress bar

        # Move stage back to original position
        final_pos = self.get_stage_pos()
        dx_back = x0 - final_pos[0]
        dy_back = y0 - final_pos[1]
        self.move_stage_delta(dx_back, dy_back, 0, 0, 0)
        time.sleep(wait)

        return mosaic   
    def get_rotation_center(self, new_center=None):
        '''
        Get or set the rotation center of the microscope.

        Parameters
        ----------
        new_center : tuple or list, optional
            The new rotation center to set, given as (X, Y). 
            If not provided, the current rotation center is returned.
            Range is +/- 0.2 mrad

        Returns
        -------
        dict
            A dictionary containing the current or updated rotation center:
            {
                'type': 'RotationCenter',
                'X': float,
                'Y': float
            }
        '''
        # If new_center is provided, set the new rotation center
        if new_center is not None:
            self.Ill.RotationCenter.X = new_center[0]
            self.Ill.RotationCenter.Y = new_center[1]

        # Always read the current values
        rc = self.Ill.RotationCenter
        d = {
            'type': 'RotationCenter',
            'X': rc.X,
            'Y': rc.Y,
        }

        # Send the message and return the response
        return self.send_traffic(d)


    def screen_up(self):
        '''Raise the fluorescent screen.'''
        d = {'type': 'screen_up'}
        return self.send_traffic(d)

    def screen_down(self):
        '''Lower the fluorescent screen.'''
        d = {'type': 'screen_down'}
        return self.send_traffic(d)

    def get_screen_position(self):
        '''Return current screen position: "up", "down", or "unknown".'''
        d = {'type': 'get_screen_position'}
        response = self.send_traffic(d)
        return response['reply_data']


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--serverhost', action='store', type=str, default='localhost', help='server host')
    parser.add_argument('--serverport', action='store', type=int, default=7001, help='server port')
    
    args = parser.parse_args()
    
    host = args.serverhost
    port = args.serverport
    
    client = ThemisClient(host, port)