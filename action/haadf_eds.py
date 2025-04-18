import sys
import os
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np

# Ensure the parent directory is in the system path so we can import themis_client
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'microscopeControl')))

from themis_client import ThemisClient

def run_themis_client():
    server_host = '192.168.0.24'
    server_port = 7001
    control = ThemisClient(server_host, server_port)
    return control

if __name__ == "__main__":
    # Initialize the client
    control = run_themis_client()

    # Check connection by pinging the server
    # control.socket_test()
    # Get the stage position
    # stage_pos = control.get_stage_pos()
    # print('Stage Position is:', stage_pos)

    # Define the parameters for the get_haadf function
    haadf_dwell = 3e-7
    shape = (512, 512)
    offset = (0, 0)
    
    # Call the get_haadf function and store the result in a variable
    haadf_data = control.get_haadf(haadf_dwell, shape, offset)

    haadf_image = haadf_data['reply_data'][0]
    pixel_to_meters = haadf_data['reply_data'][1]  # Pixel to spatial unit scale in meters

    # Calculate the length of the scale bar in pixels
    scale_length_meters = 1e-6  # 1 micron
    scale_length_pixels = scale_length_meters / pixel_to_meters

    # Save the HAADF Image with a scale bar
    fig, ax = plt.subplots(1, 1)
    im = ax.imshow(haadf_image, cmap='magma')  # Adding a colormap for better visualization

    # Add scale bar
    ax.plot([0, scale_length_pixels], [0, 0], color="white", linewidth=2)
    ax.text(scale_length_pixels / 2, -0.5, '1 µm', color="white", ha="center", va="center")

    # Set the ticks to be in microns
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e6:.0f}'))
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e6:.0f}'))

    ax.set_xlabel('Position (µm)')
    ax.set_ylabel('Position (µm)')

    fig.savefig(os.path.join('/home/distillery/distillery_tara/data_storage/molten_salt_2025_04_17', 'HAADF_image_2.pdf'), bbox_inches='tight')

    # Define the parameters for the get_edx function
    acqsecs = 10  # Example acquisition time in seconds
    beam_pos = (0, 0)  # Example beam position
    eds_dwell = 0.1  # Example dwell time for EDS

    # Call the get_edx function and store the result in a variable
    edx_data = control.get_edx(acqsecs, beam_pos, eds_dwell)

    edx_spectrum = edx_data['reply_data']  # Assuming the EDS spectrum is returned in 'reply_data'
    
    # Save the EDS Spectrum as a NumPy file
    edx_spectrum_file_path = os.path.join('/home/distillery/distillery_tara/data_storage/molten_salt_2025_04_17', 'EDS_spectrum_2.npy')
    np.save(edx_spectrum_file_path, edx_spectrum)
    print(f"EDS spectrum saved to {edx_spectrum_file_path}")

    # Save the EDS Spectrum as a PDF
    fig, ax = plt.subplots(1, 1)
    ax.plot(edx_spectrum)
    ax.set_xlabel('Channel')
    ax.set_ylabel('Counts')
    ax.set_title('EDS Spectrum')
    fig.savefig(os.path.join('/home/distillery/distillery_tara/data_storage/molten_salt_2025_04_17', 'EDS_spectrum_2.pdf'), bbox_inches='tight')