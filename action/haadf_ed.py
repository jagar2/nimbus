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

    # # ---- Step 1: Acquire HAADF and move beam ----
    # dwell = 3e-7
    # shape = (512,512)
    # offset = (0, 0)

    # # Beam position in microns (relative to center)
    # beam_x_um = 0.1201
    # beam_y_um = 0.02527

    # # Convert to meters for the API
    # beam_x_m = beam_x_um * 1e-6
    # beam_y_m = beam_y_um * 1e-6

    # # Acquire HAADF and move beam
    # haadf_data = control.get_haadf_beampos(dwell, shape, offset, (beam_x_m, beam_y_m))
    # haadf_image = haadf_data['reply_data'][0]
    # pixel_to_meters = haadf_data['reply_data'][1]  # Pixel to spatial unit scale in meters

    # # --- Marking beam position, origin is image center ---
    # center_x_pix = shape[0] // 2
    # center_y_pix = shape[1] // 2
    # beam_x_pix_offset = beam_x_m / pixel_to_meters
    # beam_y_pix_offset = beam_y_m / pixel_to_meters
    # beam_x_pix = center_x_pix + beam_x_pix_offset
    # beam_y_pix = center_y_pix + beam_y_pix_offset

    # # Save the HAADF Image with a scale bar and cross at beam position
    # fig, ax = plt.subplots(1, 1)
    # im = ax.imshow(haadf_image, cmap='magma')

    # # Mark the beam position with a cross
    # # The HAADF image is rotated so I have to change.
    # ax.plot(beam_y_pix, beam_x_pix, marker='+', color='cyan', markersize=15, markeredgewidth=2)


    # # Set the ticks to be in microns
    # ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e6:.0f}'))
    # ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e6:.0f}'))

    # ax.set_xlabel('Position (µm)')
    # ax.set_ylabel('Position (µm)')

    outfolder = '/home/distillery/distillery_tara/data_storage/molten_salt_2025_04_22'
    # fig.savefig(os.path.join(outfolder, 'HAADF_image_with_beam.pdf'), bbox_inches='tight')
    # plt.close(fig)

    # ---- Step 2: Acquire camera image (electron diffraction) ----
    
    exposure_time = 1  # seconds
    ImageSize = 2 #0 = Full, 1 = Half, 2 = Quarter(512), 3 = Eighth
    binning = 2

    ed_data = control.get_point_ed(exposure_time, ImageSize,binning)
    ed_image = ed_data

    # Save the ED image
    # fig2, ax2 = plt.subplots(1, 1)
    # im2 = ax2.imshow(ed_image, cmap='gray')
    # ax2.set_title('Electron Diffraction Pattern')
    # fig2.savefig(os.path.join(outfolder, 'ED_image.pdf'), bbox_inches='tight')
    # plt.close(fig2)