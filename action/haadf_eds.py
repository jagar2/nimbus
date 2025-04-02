"""
# Code to take an haadf image.
The code passes the control of the client to the control variable.
Then the control is used to communicate with the client.
"""
import sys
import os
import matplotlib.pyplot as plt
import numpy as np

# Ensure the parent directory is in the system path so we can import themis_client
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'microscopeControl')))

import client

def run_themis_client():
    server_host = '192.168.0.24'
    server_port = 7001
    control = client.themis_client(server_host, server_port)
    return control

# Initialize the client
control = run_themis_client()

# Get the stage position
stage_pos = control.get_stage_pos()
print('Stage Position is:', stage_pos)

# Define the parameters for the get_haadf function
dwell = 3e-6
shape = (512, 512)
offset = (0, 0)
eds_dwell = 3e10
    
# Call the get_haadf function and store the result in a variable
haadf_data = control.get_haadf(dwell, shape, offset)

haadf_image = haadf_data['reply_data'][0]

# Save the HAADF Image

fig, ax = plt.subplots(1, 1)
ax.imshow(haadf_image)
fig.savefig(os.path.join('data', 'HAADF_image.pdf'))
print('HAADF Image acquired')

# Acquire EDS data
eds_data = control.get_eds(eds_dwell)
if eds_data is not None:
    print('EDS Data:', eds_data)
    # Save the EDS data as a text file
    eds_spectrum = eds_data['reply_data']
    print(eds_spectrum)
    np.savetxt(os.path.join('data', 'eds_spectrum.txt'), eds_spectrum)
else:
    print('Failed to acquire EDS data')

if __name__ == "__main__":
    pass
