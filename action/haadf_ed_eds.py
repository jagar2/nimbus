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
    # Define the output directory and base path for saved files
    outdir = '/home/distillery/distillery_tara/data_storage/drx_regheating_2025_05_09'
    save_base = os.path.join(outdir, 'beam15')
    
    # Initialize the client
    control = run_themis_client()

    # Ensure the output directory exists
    os.makedirs(outdir, exist_ok=True)

    # Define the parameters for the get_haadf function
    haadf_dwell = 3e-5
    shape = (512, 512)
    offset = (0, 0)

    # Beam position in microns (relative to center)
    beam_x_um = -3.196
    beam_y_um = -1.095

    # Convert to meters for the API
    beam_x_m = beam_x_um * 1e-6
    beam_y_m = beam_y_um * 1e-6

    # Acquire HAADF and move beam
    haadf_data = control.get_haadf_beampos(haadf_dwell, shape, offset, (beam_x_m, beam_y_m))
    haadf_image = haadf_data['reply_data'][0]
    pixel_to_meters = haadf_data['reply_data'][1]  # Pixel to spatial unit scale in meters

    # --- Marking beam position, origin is image center ---
    center_x_pix = shape[0] // 2
    center_y_pix = shape[1] // 2
    beam_x_pix_offset = beam_x_m / pixel_to_meters
    beam_y_pix_offset = beam_y_m / pixel_to_meters
    beam_x_pix = center_x_pix + beam_x_pix_offset
    beam_y_pix = center_y_pix + beam_y_pix_offset

    # Save the HAADF Image with a scale bar and cross at beam position
    fig, ax = plt.subplots(1, 1)
    im = ax.imshow(haadf_image, cmap='magma')

    # Mark the beam position with a cross
    ax.plot(beam_y_pix, beam_x_pix, marker='+', color='cyan', markersize=15, markeredgewidth=2)

    # Set the ticks to be in microns
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * pixel_to_meters * 1e9:.0f}'))

    ax.set_xlabel('Position (nm)')
    ax.set_ylabel('Position (nm)')

    fig.savefig(os.path.join(outdir, 'HAADF_image_14.pdf'), bbox_inches='tight')
    plt.close(fig)

    # ---- Step 2: Acquire camera image (electron diffraction) ----
    exposure_time = 0.5  # seconds
    ImageSize = 2  # 0 = Full, 1 = Half, 2 = Quarter(512), 3 = Eighth
    binning = 2

    ed_data = control.get_point_ed_without_window(exposure_time, ImageSize, binning)
    ed_image = ed_data['reply_data'][0]
    pixel_to_meters_inverse = ed_data['reply_data'][1]
    unit = ed_data['reply_data'][2]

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

    fig2.savefig(os.path.join(outdir, 'ed_pattern_14.pdf'), bbox_inches='tight')
    plt.close(fig2)

    # Define the parameters for the get_edx function
    beamposition = (beam_x_m, beam_y_m)  # Beam position in meters
    eds_dwell = 50  # Example dwell time for EDS
    dispersion_number = 13 # TO do add in the dispersion number values. 
    # Call the get_edx function and store the result in a variable
    edx_data = control.get_point_edx(beamposition, eds_dwell, dispersion_number,spotnumber=3)

    edx_spectrum, dispersion = edx_data['reply_data']  # Assuming the EDS spectrum is returned in 'reply_data'
    

    # Save the EDS Spectrum as a PDF
    # Save the EDS Spectrum as a PDF
    fig, ax = plt.subplots(1, 1)
    energy_scale_keV = np.arange(len(edx_spectrum)) * dispersion / 1000  # Convert energy scale to keV
    ax.plot(energy_scale_keV, edx_spectrum)
    ax.set_xlabel('Energy (keV)')
    ax.set_ylabel('Counts')
    ax.set_title('EDS Spectrum')
    fig.savefig(os.path.join(outdir, 'EDS_beam15.pdf'), bbox_inches='tight')
    plt.close(fig)

    # --- Save all data ---
    acq_meta = {
        'dwell_s':          haadf_dwell,
        'eds_dwell_s':      eds_dwell,
        'beam_x_m':         beam_x_m,
        'beam_y_m':         beam_y_m,
        'ed_exposure_s':    exposure_time,
        'ed_binning':       binning,
        'dispersion_number': dispersion_number,
    }

    # --- quantem (Zarr) – primary format ---
    save_quantem(
        save_base + '.zip',
        haadf_image=haadf_image,
        pixel_to_m=pixel_to_meters,
        ed_image=ed_image,
        pixel_to_inv_nm=pixel_to_inverse_nm,
        eds_spectrum=edx_spectrum,
        dispersion_ev=dispersion,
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
    #     eds_spectrum=edx_spectrum,
    #     dispersion_ev=dispersion,
    #     metadata=acq_meta,
    # )