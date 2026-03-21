import sys
import os
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np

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

    # # ---- Step 1: Acquire HAADF and move beam ----
    dwell = 3e-5
    shape = (512, 512)
    offset = (0, 0)

    # Beam position in microns (relative to center)
    beam_x_um = 0.6544
    beam_y_um = 0.6532

    # Convert to meters for the API
    beam_x_m = beam_x_um * 1e-6
    beam_y_m = beam_y_um * 1e-6

    # Acquire HAADF and move beam
    haadf_data = control.get_haadf_beampos(dwell, shape, offset, (beam_x_m, beam_y_m))
    haadf_image = haadf_data['reply_data'][0]
    pixel_to_meters = haadf_data['reply_data'][1]  # Pixel to spatial unit scale in meters

    # # --- Marking beam position, origin is image center ---
    center_x_pix = shape[0] // 2
    center_y_pix = shape[1] // 2
    beam_x_pix_offset = beam_x_m / pixel_to_meters
    beam_y_pix_offset = beam_y_m / pixel_to_meters
    beam_x_pix = center_x_pix + beam_x_pix_offset
    beam_y_pix = center_y_pix + beam_y_pix_offset

    # # Save the HAADF Image with a scale bar and cross at beam position
    fig, ax = plt.subplots(1, 1)
    im = ax.imshow(haadf_image, cmap='magma')

    # # Mark the beam position with a cross
    # # The HAADF image is rotated so I have to change.
    ax.plot(beam_y_pix, beam_x_pix, marker='+', color='cyan', markersize=15, markeredgewidth=2)

    # # Set the ticks to be in microns
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))

    ax.set_xlabel('Position (nm)')
    ax.set_ylabel('Position (nm)')

    outfolder = '/home/distillery/distillery_tara/data_storage/drx_graphene_2025_04_29'
    fig.savefig(os.path.join(outfolder, 'haadf_image_beam1.pdf'), bbox_inches='tight')  # Updated file name
    plt.close(fig)

    # ---- Step 2: Acquire camera image (electron diffraction) ----
    
    exposure_time = 0.2  # seconds
    ImageSize = 2 #0 = Full, 1 = Half, 2 = Quarter(512), 3 = Eighth
    binning = 2

    ed_data = control.get_point_ed_without_window(exposure_time, ImageSize, binning)
    ed_image = ed_data['reply_data'][0]
    pixel_to_meters_inverse = ed_data['reply_data'][1]
    unit = ed_data['reply_data'][2]
    print(ed_data)

    # Convert pixel_to_meters_inverse to 1/nm
    pixel_to_inverse_nm = pixel_to_meters_inverse * 1e-9

    # Save the ED image with a scale bar
    fig2, ax2 = plt.subplots(1, 1)
    im2 = ax2.imshow(ed_image, cmap='gray')
    ax2.set_title('Electron Diffraction Pattern')

    # Set the ticks to be in 1/nm
    ax2.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_inverse_nm:.2f}'))
    ax2.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_inverse_nm:.2f}'))

    ax2.set_xlabel('Position (1/nm)')
    ax2.set_ylabel('Position (1/nm)')

    fig2.savefig(os.path.join(outfolder, 'ed_pattern_beam1.pdf'), bbox_inches='tight')  # Updated file name
    plt.close(fig2)

    # --- Save data ---
    acq_meta = {
        'dwell_s':       dwell,
        'beam_x_m':      beam_x_m,
        'beam_y_m':      beam_y_m,
        'ed_exposure_s': exposure_time,
        'ed_binning':    binning,
    }
    save_base = os.path.join(outfolder, 'beam1')

    # --- quantem (Zarr) – primary format ---
    save_quantem(
        save_base + '.zip',
        haadf_image=haadf_image,
        pixel_to_m=pixel_to_meters,
        ed_image=ed_image,
        pixel_to_inv_nm=pixel_to_inverse_nm,
        metadata=acq_meta,
        mode='o',
    )

    # --- HyperSpy (.hspy) – optional format ---
    # save_hyperspy(
    #     save_base,
    #     haadf_image=haadf_image,
    #     pixel_to_m=pixel_to_meters,
    #     ed_image=ed_image,
    #     pixel_to_inv_nm=pixel_to_inverse_nm,
    #     metadata=acq_meta,
    # )