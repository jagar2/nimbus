## Author: Tara Mishra For Eunryeols Particle study

import hyperspy.api as hs
import numpy as np
import h5py
import os
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import matplotlib.ticker as ticker

## File paths
DataPath = '/Users/tarawork/Library/CloudStorage/GoogleDrive-tpmishra@lbl.gov/My Drive/LBL_EXP/exp_data_after_2024_May_14/automateEM/drx_1100_NoQ_2025_08_04'
AnalysisPath = 'analysis_figures'

def read_my_hdf5(hdf5_file_path):
    data = {}
    with h5py.File(hdf5_file_path, 'r') as hdf5_file:
        # Read datasets
        data['haadf_image'] = hdf5_file['haadf_image'][()]
        data['haadf_pixel_to_meters'] = hdf5_file['haadf_pixel_to_meters'][()]
        data['beam_position'] = hdf5_file['beam_position'][()]
        data['eds_spectrum'] = hdf5_file['eds_spectrum'][()]
        data['eds_dispersion'] = hdf5_file['eds_dispersion'][()]
        data['Stage_position'] = hdf5_file['Stage_position'][()]
        
        # Read attributes
        data['haadf_pixel_to_meters_unit'] = hdf5_file.attrs['haadf_pixel_to_meters_unit']
        data['ed_pixel_to_inverse_nm_unit'] = hdf5_file.attrs['ed_pixel_to_inverse_nm_unit']
        data['eds_dispersion_unit'] = hdf5_file.attrs['eds_dispersion_unit']
    return data

def process_hdf5_file(hdf5_file_path):
    # Read data from HDF5
    data = read_my_hdf5(hdf5_file_path)
    eds_spectrum = data['eds_spectrum']
    eds_dispersion = data['eds_dispersion']
    # Create the metadata dictionary
    metadata = {
        'General': {
            'title': 'EDS spectrum'
        },
        'Signal': {
            'signal_type': 'EDS_TEM'
        },
        'Acquisition_instrument': {
            'TEM': {
                'Detector': {
                    'EDS': {
                        'azimuth_angle': 0.0,
                        'elevation_angle': 35.0,
                    }
                }
            }
        },
        'Sample': {
            'elements': ['Mn','Ti','Cu','O']  # Edit this if needed!
        }
    }

    # Create HyperSpy Signal1D
    h_data = hs.signals.Signal1D(eds_spectrum, metadata=metadata)
    h_data.axes_manager[0].name = 'Energy'
    h_data.axes_manager[0].scale = eds_dispersion/1000
    h_data.axes_manager[0].units = 'keV'
    h_data.set_signal_type('EDS_TEM')
    h_data.set_lines(['Mn_Ka','Ti_Ka'])

    # Estimate background and integration windows
    bw = h_data.estimate_background_windows(line_width=[1.5,1.5], windows_width=1.0)
    iw = h_data.estimate_integration_windows(windows_width=2.0)

    # Get element intensities
    h_intensities = h_data.get_lines_intensity(background_windows=bw, integration_windows=iw)
    element_intensity = {}
    for h in h_intensities:
        element = h.metadata.Sample.elements[0]
        value = h.data.item()
        element_intensity[element] = value

    return element_intensity

def get_ti_mn_ratios(results, hdf5_files):
    """Return a list of Ti/Mn ratios in the order of hdf5_files."""
    ti_mn_ratios = []
    # Counter of correct particles:
    counter = 0
    for fname in hdf5_files:
        intensities = results.get(fname, {})
        ti = intensities.get('Ti', None)
        mn = intensities.get('Mn', None)
        if ti is not None and mn is not None and mn > 100 and ti > 100:   
            ## Kfactor for Ti  = 1.249 and Mn = 1.396
            ## Possible Kfactor ratio from VELOX = 1.183
            ratio = ti * 1.183 / mn
            counter += 1
        else:
            ratio = np.nan
        ti_mn_ratios.append(ratio)
    return ti_mn_ratios, counter

def plot_ti_mn_ratio(results, hdf5_files, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, hdf5_files)
    file_labels = hdf5_files
    print("Average Ti/Mn ratio:", np.nanmean(ti_mn_ratios))
    fig, ax = plt.subplots(1, 1, figsize=(20, 10))
    ax.plot(file_labels, ti_mn_ratios, marker='o', linestyle='-')
    ax.set_xlabel('Filename')
    ax.set_ylabel('Ti / Mn Intensity Ratio')
    ax.set_title('Ti/Mn Intensity Ratio for Each HDF5 File')
    ax.set_xticks(range(len(file_labels)))
    ax.set_xticklabels(file_labels, rotation=90, fontsize=16)
    ax.grid(True)
    plt.tight_layout()
    if savepath:
        fig.savefig(savepath, dpi=300)

def plot_ti_mn_histogram(results, hdf5_files, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, hdf5_files)
    # Remove negative and nan values
    clean_ratios = [r for r in ti_mn_ratios if (not np.isnan(r)) and (r >= 0)]
    fig, ax = plt.subplots(1, 1, figsize=(9.5, 5))
    ax.hist(clean_ratios, bins=10, color='royalblue', edgecolor='black')
    ax.set_xlabel('Ti / Mn Intensity Ratio',fontsize = 24)
    ax.set_ylabel('Count', fontsize = 24)
    ax.tick_params(axis='both', labelsize=22)
    ax.set_title('Histogram of Ti/Mn Intensity Ratio',fontsize = 24)
    plt.tight_layout()
    if savepath:
        fig.savefig(savepath, dpi=300)

    print("Total Eligible Particles: ", counter)

def plot_eds_spectrum_from_hdf5(
    hdf5_file_path,
    savepath,
    energy_keV_range=(0.0, 12.0),
    logy=False,
    smooth_window=None,   # e.g., 5 (channels) for a light moving-average
    dpi=300
):
    """
    Plot the EDS spectrum from your HDF5 file with Ti/Mn Kα line markers.

    Parameters
    ----------
    hdf5_file_path : str
        Path to the .hdf5 file.
    savepath : str
        Output path for the saved figure (PDF/PNG).
    energy_keV_range : (float, float)
        X-axis range in keV.
    logy : bool
        If True, use a log scale for counts.
    smooth_window : int or None
        Moving-average window (in channels). None disables smoothing.
    dpi : int
        Output DPI.
    """
    # Only Ti and Mn Kα energies (keV)
    ka_lookup_keV = {
    #    'C': 0.277,
   #     'O': 0.525,
  #      'F': 0.677,
   #     'Cu': 0.929,
        'Ti': 4.508,
        'Mn': 5.898,

    }
    # Ti/Mn Kβ1 (keV)
    kb_lookup_keV = {
        'Ti': 4.931,  # Ti Kβ1
        'Mn': 6.490,  # Mn Kβ1
    }

    data = read_my_hdf5(hdf5_file_path)
    edx = np.asarray(data['eds_spectrum']).ravel()
    dispersion_eV_per_ch = float(np.asarray(data['eds_dispersion']))  # eV/channel
    energy_keV = np.arange(edx.size) * (dispersion_eV_per_ch / 1000.0)

    # Optional smoothing
    if smooth_window and smooth_window > 1:
        k = int(smooth_window)
        kernel = np.ones(k, dtype=float) / k
        edx_plot = np.convolve(edx, kernel, mode='same')
    else:
        edx_plot = edx

    # ---- Plot ----
    fig, ax = plt.subplots(1, 1, figsize=(8, 5))
    ax.plot(energy_keV, edx_plot, linewidth=1.0)
    ax.set_xlim(*energy_keV_range)
    ax.set_xlabel('Energy (keV)', fontsize=20)
    ax.set_ylabel('Counts', fontsize=20)
    ax.set_title('EDS Spectrum')
    if logy:
        ax.set_yscale('log')
    # Tick label sizes
    ax.tick_params(axis='both', which='major', labelsize=16)  # major ticks
    ax.tick_params(axis='both', which='minor', labelsize=12)  # minor ticks (if present)

    # Marker y-positions
    ymax = np.nanmax(edx_plot) if not logy else np.nanmax(edx_plot[edx_plot > 0])
    y_alpha = ymax * (0.95 if not logy else 0.6)  # Kα labels a bit higher
    y_beta  = ymax * (0.88 if not logy else 0.45) # Kβ labels slightly lower to reduce overlap

    # --- Add Kα markers ---
    for el, E in ka_lookup_keV.items():
        if energy_keV_range[0] <= E <= energy_keV_range[1]:
            ax.axvline(E, linestyle='--', linewidth=1)
            ax.text(E, y_alpha, f'{el} Kα', rotation=90, va='top', ha='right', fontsize=18)

    # --- Add Kβ markers for Ti and Mn ---
    #for el, E in kb_lookup_keV.items():
    #    if energy_keV_range[0] <= E <= energy_keV_range[1]:
    #        ax.axvline(E, linestyle=':', linewidth=1)  # different style for Kβ
    #        ax.text(E, y_beta, f'{el} Kβ', rotation=90, va='top', ha='right', fontsize=18)

    plt.tight_layout()
    os.makedirs(os.path.dirname(savepath), exist_ok=True)
    fig.savefig(savepath, dpi=dpi, bbox_inches='tight')
    plt.close(fig)

def plot_haadf_image_from_hdf5(
    hdf5_file_path,
    savepath,
    label_nm=100,
    cmap='viridis',
    show_ticks_nm=False,  # show axes in nm instead of hiding them
    dpi=300
):
    """
    Plot HAADF image with a scale bar and beam-position marker.

    The beam position stored in data['beam_position'] is assumed to be in meters,
    relative to the image center (x to rows/vertical, y to columns/horizontal),
    matching your usage. Rotation and flips are applied to both the image and
    the beam marker so they stay aligned.

    Parameters
    ----------
    hdf5_file_path : str
        Path to the .hdf5 file to read.
    savepath : str
        Output path for the saved figure (e.g., 'analysis_figures/sample_haadf.pdf').
    label_nm : float
        Labeled length of the scale bar in nanometers.
    cmap : str
        Matplotlib colormap for the HAADF image.
    show_ticks_nm : bool
        If True, show axes in nanometers (like your example). Otherwise axes are hidden.
    dpi : int
        DPI for saved figure.
    """
    data = read_my_hdf5(hdf5_file_path)

    # Image and pixel size (meters per pixel)
    haadf = np.array(data['haadf_image'])
    print("HAADF shape:", haadf.shape)
    px_m = data['haadf_pixel_to_meters']
    if np.ndim(px_m) != 0:
        px_m = float(np.mean(px_m))

    beam_x_plot = data['beam_position'][0]
    beam_y_plot = data['beam_position'][1]
    height, width = haadf.shape

    # Scale bar length in pixels for `label_nm`
    scalebar_px = label_nm / (px_m * 1e9)


    # ---- Plot ----
    fig, ax = plt.subplots(1, 1, figsize=(6, 6))
    im = ax.imshow(haadf, cmap=cmap)

    if show_ticks_nm:
        # Show axes with ticks in nm
        ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * px_m * 1e9:.0f}'))
        ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda y, pos: f'{y * px_m * 1e9:.0f}'))
        ax.set_xlabel('Position (nm)')
        ax.set_ylabel('Position (nm)')
    else:
        ax.axis('off')

    # Scale bar placement (bottom-right, like your example)
    margin = max(10, int(0.05 * min(height, width)))
    thickness = max(2, int(0.01 * height))

    x_end = width - margin
    x_start = x_end - scalebar_px
    y = height - margin

    # Clamp within image bounds
    x_start = max(margin, x_start)
    if x_end <= x_start:  # if label too long, shrink to fit
        x_start = margin
        x_end = width - margin

    ax.plot([x_start, x_end], [y, y], color="white", linewidth=thickness)

    # Format label string based on value
    if label_nm >= 1000:
        label_str = f"{int(label_nm/1000)} µm"  # convert to microns
    else:
        label_str = f"{int(label_nm)} nm"       # keep in nanometers

    # Use formatted label
    ax.text((x_start + x_end) / 2,
            y - max(5, int(0.01 * height)),
            label_str,
            color="white", ha="center", va="bottom", fontsize=20)

    # Beam marker
    ax.plot(beam_x_plot, beam_y_plot, marker='+', color='red', markersize=50, markeredgewidth=5)

    fig.tight_layout()
    os.makedirs(os.path.dirname(savepath), exist_ok=True)
    fig.savefig(savepath, dpi=dpi, bbox_inches='tight')
    plt.close(fig)



def main():
    # Find all .hdf5 files in DataPath
    hdf5_files = [f for f in os.listdir(DataPath) if f.endswith('.hdf5')]
    hdf5_files.sort()
    print(f"Found {len(hdf5_files)} hdf5 files.")
    
    results = {}

    for fname in hdf5_files:
        fpath = os.path.join(DataPath, fname)
        print(f"Processing {fname}...")
        try:
            element_intensity = process_hdf5_file(fpath)
            results[fname] = element_intensity
            print(f"  Intensities: {element_intensity}")

            # Save HAADF images with scale bars
            haadf_out = os.path.join(
            AnalysisPath,'batch_haadf',
            f"{os.path.splitext(fname)[0]}_haadf_batch.pdf"
            )
            plot_haadf_image_from_hdf5(
                os.path.join(fpath),
                savepath=haadf_out,
                label_nm=5000,      # change if you want a different labeled length
                cmap='gray',
                show_ticks_nm=False,
            )
            print(f"  HAADF saved to {haadf_out}")
            eds_out = os.path.join(
                AnalysisPath, 'batch_eds',
                f"{os.path.splitext(fname)[0]}_eds.pdf"
            )
            plot_eds_spectrum_from_hdf5(
                os.path.join(fpath),
                savepath=eds_out,
                energy_keV_range=(0.0, 7.5),
                logy=False,
                smooth_window=5
            )
            print(f"  EDS saved to {eds_out}")
        except Exception as e:
            print(f"  Error processing {fname}: {e}")

    # Optionally, save results as a CSV or in another format
    import csv
    output_csv = os.path.join(AnalysisPath, "element_intensities.csv")
    all_elements = set()
    for d in results.values():
        all_elements.update(d.keys())
    all_elements = sorted(all_elements)

    with open(output_csv, "w", newline='') as f:
        writer = csv.writer(f)
        header = ["filename"] + all_elements
        writer.writerow(header)
        for fname in hdf5_files:
            row = [fname]
            for el in all_elements:
                row.append(results.get(fname, {}).get(el, ""))
            writer.writerow(row)
    print(f"Results saved to {output_csv}")


    # Plot Ti/Mn ratio (line plot)
    plot_savepath = os.path.join(AnalysisPath, "Ti_Mn_ratio.pdf")
    plot_ti_mn_ratio(results, hdf5_files, savepath=plot_savepath)
    print(f"Plot saved to {plot_savepath}")

    # Plot Ti/Mn histogram (ignore negative)
    hist_savepath = os.path.join(AnalysisPath, "Ti_Mn_ratio_hist.pdf")
    plot_ti_mn_histogram(results, hdf5_files, savepath=hist_savepath)
    print(f"Histogram saved to {hist_savepath}")

    

if __name__ == "__main__":
    main()