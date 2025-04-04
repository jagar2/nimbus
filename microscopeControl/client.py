# -*- coding: utf-8 -*-
"""
Built by @ Tara Mishra. 
Modified from the Beacon client. Originally created for BEACON by @Alexander Pattison. 
"""

import zmq
import pickle
import argparse


class themis_client():
    def __init__(self, host, port):
        try:
            context = zmq.Context()
            self.ClientSocket = context.socket(zmq.REQ)
            self.ClientSocket.connect(f"tcp://{host}:{port}")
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
        self.ClientSocket.send(pickle.dumps(message))
        response = pickle.loads(self.ClientSocket.recv())
        return response
    
    def socket_test(self):
        '''
        Performs a socket test by sending a ping message to the server.
        '''
        d = {'type': 'ping'}
        Response = self.send_traffic(d)
        qval = Response['reply_data']
        print(qval)
        
    def get_stage_pos(self):
        '''
        Gets the stage position by sending a request to the server.
        '''
        d = {'type': 'get_stage_pos'}
        Response = self.send_traffic(d)
        return(Response['reply_data'])

    def get_haadf(self, dwell, shape, offset):
        '''
        Acquire haadf image
        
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
        d = {'type': 'image',
            'dwell': dwell,
            'shape': shape,
            'offset': offset,
            }
        # Send the message and return the response
        return self.send_traffic(d)

    def get_eds(self, eds_dwell):
        '''
        Acquire haadf image
        
        Parameters
        ----------
        dwell : float
            The dwell time for the EDS acquisition.
        
        '''
        # Create the message dictionary
        d = {'type': 'eds',
            'eds_dwell': eds_dwell,
            }
        # Send the message and return the response
        return self.send_traffic(d)
        


if __name__ == "__main__":
    
    parser = argparse.ArgumentParser()
    parser.add_argument('--serverhost', action='store', type=str, default='localhost', help='server host')
    parser.add_argument('--serverport', action='store', type=int, default=7001, help='server port')
    
    args = parser.parse_args()
    
    host = args.serverhost
    port = args.serverport
    
    client = themis_client(host, port)