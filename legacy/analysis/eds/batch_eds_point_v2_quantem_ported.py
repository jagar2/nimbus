## Author: Tara Mishra
## v2 – reads data from quantem Zarr archives (.zip) saved by save_quantem()
##
## Expected file layout produced by save_quantem():
##   <name>.zip   – single archive containing all modalities:
##                    acq.haadf  – Dataset2d  (sampling in m/pixel)
##                    acq.eds    – Dataset    (sampling in eV/channel)
##                    acq.metadata – dict with beam_x_m, beam_y_m, stage_pos, …
##
## DataPath should contain *.zip quantem archives.
## HyperSpy is still used for EDS peak integration (Signal1D built from raw data).
##
## PORTED: data loading now goes through the package helper
##   fourdstem_eds.datasave.save.load_quantem  (symmetric with save_quantem)
## instead of importing quantem.core.io.load directly. Importing that module
## also registers the ThemisAcquisition class + legacy aliases so archives
## written by any prior layout still deserialise. The acq.haadf / acq.eds
## accessors below are unchanged.

import numpy as np
import os
import csv
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import hyperspy.api as hs

## File paths
DataPath     = '/Users/tarawork/Library/CloudStorage/GoogleDrive-tpmishra@lbl.gov/My Drive/LBL_EXP/exp_data_after_2024_May_14/automateEM/drx_1100_NoQ_2025_08_04'
AnalysisPath = 'analysis_figures'


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def load_acquisition(zip_path):
    """
    Load a quantem Zarr archive and return the acquisition container.

    The returned object exposes (when present):
        acq.haadf        – Dataset2d  (data in counts, sampling in m)
        acq.eds          – Dataset    (data in counts, sampling in eV/ch)
        acq.ed           – Dataset2d  (data in counts, sampling in 1/nm)
        acq.metadata     – dict       (beam_x_m, beam_y_m, stage_pos, …)
    """
    from fourdstem_eds.datasave.save import load_quantem
    return load_quantem(zip_path)


# ---------------------------------------------------------------------------
# EDS processing  (HyperSpy analysis on raw spectrum from quantem)
# ---------------------------------------------------------------------------

def process_quantem_file(zip_path):
    """
    Load a quantem archive and return per-element EDS intensities.

    Builds a calibrated HyperSpy Signal1D from the raw EDS array so that
    the same background-subtraction / integration pipeline as v1 is used.

    Returns
    -------
    dict
        {element_symbol: intensity_float}, e.g. {'Ti': 883.1, 'Mn': 14117.0}
    """
    acq = load_acquisition(zip_path)

    eds_spectrum  = np.asarray(acq.eds.data).ravel()
    dispersion_ev = float(acq.eds.sampling[0])   # eV per channel

    metadata_hs = {
        'General': {'title': 'EDS spectrum'},
        'Signal':  {'signal_type': 'EDS_TEM'},
        'Acquisition_instrument': {
            'TEM': {
                'Detector': {
                    'EDS': {'azimuth_angle': 0.0, 'elevation_angle': 35.0}
                }
            }
        },
        'Sample': {'elements': ['Mn', 'Ti', 'Cu', 'O']}   # edit if needed
    }

    sig = hs.signals.Signal1D(eds_spectrum, metadata=metadata_hs)
    sig.set_signal_type('EDS_TEM')
    sig.axes_manager[0].name  = 'Energy'
    sig.axes_manager[0].scale = dispersion_ev / 1000.0   # eV → keV
    sig.axes_manager[0].units = 'keV'

    sig.set_lines(['Mn_Ka', 'Ti_Ka'])

    bw = sig.estimate_background_windows(line_width=[1.5, 1.5], windows_width=1.0)
    iw = sig.estimate_integration_windows(windows_width=2.0)

    h_intensities = sig.get_lines_intensity(background_windows=bw, integration_windows=iw)

    element_intensity = {}
    for h in h_intensities:
        element = h.metadata.Sample.elements[0]
        element_intensity[element] = float(h.data.item())

    return element_intensity


# ---------------------------------------------------------------------------
# Ti/Mn ratio helpers  (identical logic to v1/v2_hyper)
# ---------------------------------------------------------------------------

def get_ti_mn_ratios(results, zip_paths):
    """Return a list of Ti/Mn ratios in the order of zip_paths."""
    ti_mn_ratios = []
    counter = 0
    for zpath in zip_paths:
        intensities = results.get(zpath, {})
        ti = intensities.get('Ti', None)
        mn = intensities.get('Mn', None)
        if ti is not None and mn is not None and mn > 100 and ti > 100:
            ## Kfactor for Ti = 1.249 and Mn = 1.396
            ## Possible Kfactor ratio from VELOX = 1.183
            ratio = ti * 1.183 / mn
            counter += 1
        else:
            ratio = np.nan
        ti_mn_ratios.append(ratio)
    return ti_mn_ratios, counter


def plot_ti_mn_ratio(results, zip_paths, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, zip_paths)
    file_labels = [os.path.basename(z) for z in zip_paths]
    print("Average Ti/Mn ratio:", np.nanmean(ti_mn_ratios))
    fig, ax = plt.subplots(1, 1, figsize=(20, 10))
    ax.plot(file_labels, ti_mn_ratios, marker='o', linestyle='-')
    ax.set_xlabel('Filename')
    ax.set_ylabel('Ti / Mn Intensity Ratio')
    ax.set_title('Ti/Mn Intensity Ratio for Each File')
    ax.set_xticks(range(len(file_labels)))
    ax.set_xticklabels(file_labels, rotation=90, fontsize=16)
    ax.grid(True)
    plt.tight_layout()
    if savepath:
        fig.savefig(savepath, dpi=300)


def plot_ti_mn_histogram(results, zip_paths, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, zip_paths)
    clean_ratios = [r for r in ti_mn_ratios if (not np.isnan(r)) and (r >= 0)]
    fig, ax = plt.subplots(1, 1, figsize=(9.5, 5))
    ax.hist(clean_ratios, bins=10, color='royalblue', edgecolor='black')
    ax.set_xlabel('Ti / Mn Intensity Ratio', fontsize=24)
    ax.set_ylabel('Count', fontsize=24)
    ax.tick_params(axis='both', labelsize=22)
    ax.set_title('Histogram of Ti/Mn Intensity Ratio', fontsize=24)
    plt.tight_layout()
    if savepath:
        fig.savefig(savepath, dpi=300)
    print("Total Eligible Particles:", counter)


# ---------------------------------------------------------------------------
# EDS spectrum plot
# ---------------------------------------------------------------------------

def plot_eds_spectrum_from_quantem(
    zip_path,
    savepath,
    energy_keV_range=(0.0, 12.0),
    logy=False,
    smooth_window=None,
    dpi=300
):
    """
    Plot the EDS spectrum from a quantem archive.

    Parameters
    ----------
    zip_path : str
        Path to the .zip quantem archive.
    savepath : str
        Output path for the saved figure.
    energy_keV_range : (float, float)
        X-axis range in keV.
    logy : bool
        If True, use a log scale for counts.
    smooth_window : int or None
        Moving-average window (channels). None disables smoothing.
    dpi : int
        Output DPI.
    """
    ka_lookup_keV = {
        'Ti': 4.508,
        'Mn': 5.898,
    }

    acq = load_acquisition(zip_path)
    edx           = np.asarray(acq.eds.data).ravel()
    dispersion_ev = float(acq.eds.sampling[0])
    energy_keV    = np.arange(edx.size) * (dispersion_ev / 1000.0)

    # Optional smoothing
    if smooth_window and smooth_window > 1:
        k = int(smooth_window)
        kernel = np.ones(k, dtype=float) / k
        edx_plot = np.convolve(edx, kernel, mode='same')
    else:
        edx_plot = edx

    fig, ax = plt.subplots(1, 1, figsize=(8, 5))
    ax.plot(energy_keV, edx_plot, linewidth=1.0)
    ax.set_xlim(*energy_keV_range)
    ax.set_xlabel('Energy (keV)', fontsize=20)
    ax.set_ylabel('Counts', fontsize=20)
    ax.set_title('EDS Spectrum')
    if logy:
        ax.set_yscale('log')
    ax.tick_params(axis='both', which='major', labelsize=16)
    ax.tick_params(axis='both', which='minor', labelsize=12)

    ymax = np.nanmax(edx_plot) if not logy else np.nanmax(edx_plot[edx_plot > 0])
    y_alpha = ymax * (0.95 if not logy else 0.6)

    for el, E in ka_lookup_keV.items():
        if energy_keV_range[0] <= E <= energy_keV_range[1]:
            ax.axvline(E, linestyle='--', linewidth=1)
            ax.text(E, y_alpha, f'{el} Kα', rotation=90, va='top', ha='right', fontsize=18)

    plt.tight_layout()
    os.makedirs(os.path.dirname(savepath), exist_ok=True)
    fig.savefig(savepath, dpi=dpi, bbox_inches='tight')
    plt.close(fig)


# ---------------------------------------------------------------------------
# HAADF image plot
# ---------------------------------------------------------------------------

def plot_haadf_image_from_quantem(
    zip_path,
    savepath,
    label_nm=100,
    cmap='viridis',
    show_ticks_nm=False,
    dpi=300
):
    """
    Plot the HAADF image with a scale bar and beam-position marker.

    Pixel size is read from acq.haadf.sampling[0] (metres).
    Beam position is read from acq.metadata keys 'beam_x_m' / 'beam_y_m'
    (metres, relative to image centre) and converted to pixel coordinates.

    Parameters
    ----------
    zip_path : str
        Path to the .zip quantem archive.
    savepath : str
        Output path for the saved figure.
    label_nm : float
        Labeled length of the scale bar in nanometers.
    cmap : str
        Matplotlib colormap for the HAADF image.
    show_ticks_nm : bool
        If True, show axes in nanometers. Otherwise axes are hidden.
    dpi : int
        DPI for saved figure.
    """
    acq = load_acquisition(zip_path)

    if not hasattr(acq, 'haadf'):
        print(f"  [skip] no HAADF modality in {os.path.basename(zip_path)}")
        return

    haadf    = np.asarray(acq.haadf.data)
    print("HAADF shape:", haadf.shape)
    px_m     = float(acq.haadf.sampling[0])   # metres per pixel
    scale_nm = px_m * 1e9                      # nm per pixel

    height, width = haadf.shape

    # Beam position from acquisition metadata (metres, image-centre origin)
    try:
        beam_x_m    = float(acq.metadata['beam_x_m'])
        beam_y_m    = float(acq.metadata['beam_y_m'])
        beam_x_plot = (height // 2) + beam_x_m / px_m
        beam_y_plot = (width  // 2) - beam_y_m / px_m
        show_beam   = True
    except (KeyError, TypeError):
        show_beam = False

    # Scale bar geometry
    scalebar_px = label_nm / scale_nm
    margin    = max(10, int(0.05 * min(height, width)))
    thickness = max(2, int(0.01 * height))
    x_end   = width - margin
    x_start = max(margin, x_end - scalebar_px)
    y_bar   = height - margin

    fig, ax = plt.subplots(1, 1, figsize=(6, 6))
    ax.imshow(haadf, cmap=cmap)

    if show_ticks_nm:
        ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, pos: f'{x * scale_nm:.0f}'))
        ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda y, pos: f'{y * scale_nm:.0f}'))
        ax.set_xlabel('Position (nm)')
        ax.set_ylabel('Position (nm)')
    else:
        ax.axis('off')

    ax.plot([x_start, x_end], [y_bar, y_bar], color='white', linewidth=thickness)

    label_str = f'{int(label_nm / 1000)} µm' if label_nm >= 1000 else f'{int(label_nm)} nm'
    ax.text(
        (x_start + x_end) / 2,
        y_bar - max(5, int(0.01 * height)),
        label_str,
        color='white', ha='center', va='bottom', fontsize=20
    )

    if show_beam:
        ax.plot(beam_x_plot, beam_y_plot, marker='+', color='red', markersize=50, markeredgewidth=5)

    fig.tight_layout()
    os.makedirs(os.path.dirname(savepath), exist_ok=True)
    fig.savefig(savepath, dpi=dpi, bbox_inches='tight')
    plt.close(fig)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    # Discover all quantem archives in DataPath
    zip_paths = sorted(
        os.path.join(DataPath, f)
        for f in os.listdir(DataPath)
        if f.endswith('.zip')
    )
    print(f"Found {len(zip_paths)} quantem archives.")

    results = {}

    for zpath in zip_paths:
        label = os.path.basename(zpath)
        print(f"Processing {label}...")
        try:
            element_intensity = process_quantem_file(zpath)
            results[zpath] = element_intensity
            print(f"  Intensities: {element_intensity}")

            # HAADF figure
            stem = os.path.splitext(label)[0]
            haadf_out = os.path.join(AnalysisPath, 'batch_haadf', f"{stem}_haadf_batch.pdf")
            plot_haadf_image_from_quantem(
                zpath,
                savepath=haadf_out,
                label_nm=5000,
                cmap='gray',
                show_ticks_nm=False,
            )
            print(f"  HAADF saved to {haadf_out}")

            # EDS figure
            eds_out = os.path.join(AnalysisPath, 'batch_eds', f"{stem}_eds.pdf")
            plot_eds_spectrum_from_quantem(
                zpath,
                savepath=eds_out,
                energy_keV_range=(0.0, 7.5),
                logy=False,
                smooth_window=5,
            )
            print(f"  EDS saved to {eds_out}")

        except Exception as e:
            print(f"  Error processing {label}: {e}")

    # Save element intensities to CSV
    output_csv = os.path.join(AnalysisPath, 'element_intensities.csv')
    all_elements = sorted({el for d in results.values() for el in d})

    with open(output_csv, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['filename'] + all_elements)
        for zpath in zip_paths:
            row = [os.path.basename(zpath)]
            for el in all_elements:
                row.append(results.get(zpath, {}).get(el, ''))
            writer.writerow(row)
    print(f"Results saved to {output_csv}")

    # Ti/Mn ratio line plot
    plot_savepath = os.path.join(AnalysisPath, 'Ti_Mn_ratio.pdf')
    plot_ti_mn_ratio(results, zip_paths, savepath=plot_savepath)
    print(f"Plot saved to {plot_savepath}")

    # Ti/Mn histogram
    hist_savepath = os.path.join(AnalysisPath, 'Ti_Mn_ratio_hist.pdf')
    plot_ti_mn_histogram(results, zip_paths, savepath=hist_savepath)
    print(f"Histogram saved to {hist_savepath}")


if __name__ == '__main__':
    main()
