# -*- coding: utf-8 -*-
"""
Built by @ Tara Mishra. 
Capabilities currently include:
- Get stage position
- Acquire HAADF image
- Acquire EDS spectrum

Modified from the Beacon client. Originally created for BEACON by @Alexander Pattison. 
"""

import zmq
import pickle
import argparse


class ThemisClient:
    def __init__(self, host, port):
        try:
            context = zmq.Context()
            self.client_socket = context.socket(zmq.REQ)
            self.client_socket.connect(f"tcp://{host}:{port}")
            print(f'Connected to themis server at {host}:{port}')
        except ConnectionRefusedError:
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
        self.client_socket.send(pickle.dumps(message))
        response = pickle.loads(self.client_socket.recv())
        return response
    
    def socket_test(self):
        '''
        Performs a socket test by sending a ping message to the server.
        '''
        d = {'type': 'ping'}
        response = self.send_traffic(d)
        qval = response['reply_data']
        print(qval)
        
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

    def get_edx(self, acqsecs, beam_pos,eds_dwell):
        '''
        Acquire EDS spectrum
        
        Parameters
        ----------
        eds_dwell : float
            The dwell time for the EDS acquisition.
        '''
        # Create the message dictionary
        d = {
            'type': 'point_edx',
            'acqsecs': acqsecs,
            'beam_pos': beam_pos,
            'eds_dwell': eds_dwell,

        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def get_point_ed(self,shape,ExposureTime,ImageSize=3):
        '''
        Acquire electron diffraction pattern
        Parameters
        ----------
            shape : int
                The shape of the diffraction to be acquired. 
                ED pattern is a square of size shape x shape.
                It can take the values 4096, 1024, 512, 256, 128.
                Depending on the size, the binning is set to 2, 4, 8 or 16.
            ExposureTime : float
                The dwell time for the image acquisition.
            ImageSize : int
                The size of the detector used for the acquisition.
                Note this is different than the shape of the image.
                I will exlain this in the future when I understand it better.
                0 = full, 1 = half, 2 = quarterm 3 = eighth.
                Recommended values are 1 or 2. 
                I need to check if 3 is valid since it is the avialable in the TIA GUI.
            
        '''
        # Create the message dictionary
        d = {
            'type': 'point_ed',
            'shape': shape,
            'ExposureTime': ExposureTime,
            'ImageSize': ImageSize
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
        '''
        # Create the message dictionary
        d = {
            'type': 'move_stage_delta',
            'dX': dX,
            'dY': dY,
            'dZ': dZ,
            'dA': dA,
            'dB': dB
        }
        # Send the message and return the response
        return self.send_traffic(d)
    
    def auto_focus(self,dwell, shape, offset):
        '''
        Make the optimal C1 focus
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
        pass
    



if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--serverhost', action='store', type=str, default='localhost', help='server host')
    parser.add_argument('--serverport', action='store', type=int, default=7001, help='server port')
    
    args = parser.parse_args()
    
    host = args.serverhost
    port = args.serverport
    
    client = ThemisClient(host, port)