import sys
import os
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import h5py

# Ensure the parent directory is in the system path so we can import themis_client
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'microscopeControl')))

from themis_client import ThemisClient

def run_themis_client():
    server_host = '192.168.0.24'
    server_port = 7001
    control = ThemisClient(server_host, server_port)
    return control

if __name__ == "__main__":
    # Define the output directory
    outdir = '/home/distillery/distillery_tara/data_storage/drx_regheating_2025_05_09'
    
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
    
    # Save the EDS Spectrum as a NumPy file
    edx_spectrum_file_path = os.path.join(outdir, 'EDS_beam15.npy')
    np.save(edx_spectrum_file_path, edx_spectrum)
    print(f"EDS spectrum saved to {edx_spectrum_file_path}")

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

    # --- Save all data to an HDF5 file ---
    hdf5_file_path = os.path.join(outdir, 'beam3.hdf5')
    with h5py.File(hdf5_file_path, 'w') as hdf5_file:
        # Save HAADF data
        hdf5_file.create_dataset('haadf_image', data=haadf_image)
        hdf5_file.create_dataset('haadf_pixel_to_meters', data=pixel_to_meters)
        
        # Beam position
        hdf5_file.create_dataset('beam_position', data=(beam_x_pix, beam_y_pix))

        # Save ED data
        hdf5_file.create_dataset('ed_image', data=ed_image)
        hdf5_file.create_dataset('ed_pixel_to_inverse_nm', data=pixel_to_inverse_nm)

        # Save EDS data and dispersion
        hdf5_file.create_dataset('eds_spectrum', data=edx_spectrum)
        hdf5_file.create_dataset('eds_dispersion', data=dispersion)

        # Save conversion units as attributes
        hdf5_file.attrs['haadf_pixel_to_meters_unit'] = 'meters'
        hdf5_file.attrs['ed_pixel_to_inverse_nm_unit'] = '1/nm'
        hdf5_file.attrs['eds_dispersion_unit'] = 'eV'

    print(f"All data saved to {hdf5_file_path}")