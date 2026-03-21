import sys
import os
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

# Ensure the parent directory is in the system path so we can import themis_client
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'microscopeControl')))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from themis_client import ThemisClient
from datasave.save import save_quantem, save_hyperspy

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
    dwell = 3e-7
    shape = (512, 512)
    offset = (0, 0)
    
    # Call the get_haadf function and store the result in a variable
    haadf_data = control.get_haadf(dwell, shape, offset)
    haadf_image = haadf_data['reply_data'][0]
    pixel_to_meters = haadf_data['reply_data'][1]  # Pixel to spatial unit scale in meters


    # Calculate the length of the scale bar in pixels
    scale_length_meters = 1e-9  # 1 nm
    scale_length_pixels = scale_length_meters / pixel_to_meters

    # Save the HAADF Image with a scale bar
    fig, ax = plt.subplots(1, 1)
    im = ax.imshow(haadf_image, cmap='magma')  # Adding a colormap for better visualization

    #Add scale bar
    ax.plot([0, scale_length_pixels], [0, 0], color="white", linewidth=2)
    ax.text(scale_length_pixels / 2, -0.5, '1 µm', color="white", ha="center", va="center")

    # Set the ticks to be in microns
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))

    ax.set_xlabel('Position (nm)')
    ax.set_ylabel('Position (nm)')
    saveDir = '/home/distillery/distillery_tara/data_storage/drx_regheating_2025_05_09'
    fig.savefig(os.path.join(saveDir, 'HAADF_image_1.pdf'), bbox_inches='tight')

    # --- Save data ---
    acq_meta = {'dwell_s': dwell, 'img_shape': shape, 'offset': offset}

    # --- quantem (Zarr) – primary format ---
    save_quantem(
        os.path.join(saveDir, 'haadf_1.zip'),
        haadf_image=haadf_image,
        pixel_to_m=pixel_to_meters,
        metadata=acq_meta,
        mode='o',
    )

    # --- HyperSpy (.hspy) – optional format ---
    # save_hyperspy(
    #     os.path.join(saveDir, 'haadf_1'),
    #     haadf_image=haadf_image,
    #     pixel_to_m=pixel_to_meters,
    #     metadata=acq_meta,
    # )

    ## Test the autofocus:
    Focus = control.auto_focus_bo(dwell, shape, offset,bounds=(-1000*1e-6, 1000*1e-6),num_iterations=10,ucb_factor=2.0,plot_uncertainty=True,saveDir=saveDir)
    # Stagepos = control.get_stage_pos()
    # print('Stage Position is:', Stagepos)
    # # Change defocus:
    # defocus = 100e-9
    # defocus = control.set_defocus(100e-9)
