## Author: Tara Mishra
## v2 – reads data from HyperSpy (.hspy) files saved by save_hyperspy()
##
## Expected file layout produced by save_hyperspy():
##   <base>_haadf.hspy   – HAADF image  (Signal2D, axis units: nm)
##   <base>_eds.hspy     – EDS spectrum  (EDSTEMSpectrum, axis units: keV)
##
## DataPath should contain files matching *_eds.hspy.
## Each base name (everything before _eds.hspy) is used to locate the
## companion _haadf.hspy file.
##
## PORTED: the _eds.hspy / _haadf.hspy siblings are now located and loaded via
## the package helper fourdstem_eds.datasave.save.load_hyperspy (symmetric with
## save_hyperspy), instead of hand-building paths and calling hs.load directly.
## The quantification / plotting logic is unchanged.

import hyperspy.api as hs
import numpy as np
import os
import csv
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

## File paths
DataPath     = '/Users/tarawork/Library/CloudStorage/GoogleDrive-tpmishra@lbl.gov/My Drive/LBL_EXP/exp_data_after_2024_May_14/automateEM/drx_1100_NoQ_2025_08_04'
AnalysisPath = 'analysis_figures'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_from_eds(fname):
    """Strip the _eds suffix to recover the acquisition base name."""
    return fname[:-len('_eds.hspy')]


def _load_eds(base_path):
    """Load the EDS HyperSpy signal for *base_path* via the package helper."""
    from fourdstem_eds.datasave.save import load_hyperspy
    sig = load_hyperspy(base_path).get('eds')
    if sig is None:
        raise FileNotFoundError(base_path + '_eds.hspy')
    # Ensure correct signal type and energy axis
    sig.set_signal_type('EDS_TEM')
    return sig


def _load_haadf(base_path):
    """Load the HAADF HyperSpy signal for *base_path*. Returns None if missing."""
    from fourdstem_eds.datasave.save import load_hyperspy
    return load_hyperspy(base_path).get('haadf')


# ---------------------------------------------------------------------------
# EDS processing
# ---------------------------------------------------------------------------

def process_hspy_file(base_path):
    """
    Load an EDS .hspy file and return per-element intensities.

    The signal is already calibrated (keV axis, EDSTEMSpectrum type) – no
    manual axis setup required.

    Returns
    -------
    dict
        {element_symbol: intensity_float}, e.g. {'Ti': 883.1, 'Mn': 14117.0}
    """
    sig = _load_eds(base_path)

    # Set elements of interest – edit if needed
    sig.add_elements(['Mn', 'Ti', 'Cu', 'O'])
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
# Ti/Mn ratio helpers  (identical logic to v1)
# ---------------------------------------------------------------------------

def get_ti_mn_ratios(results, base_names):
    """Return a list of Ti/Mn ratios in the order of base_names."""
    ti_mn_ratios = []
    counter = 0
    for bname in base_names:
        intensities = results.get(bname, {})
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


def plot_ti_mn_ratio(results, base_names, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, base_names)
    file_labels = [os.path.basename(b) for b in base_names]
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


def plot_ti_mn_histogram(results, base_names, savepath=None):
    ti_mn_ratios, counter = get_ti_mn_ratios(results, base_names)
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

def plot_eds_spectrum_from_hspy(
    base_path,
    savepath,
    energy_keV_range=(0.0, 12.0),
    logy=False,
    smooth_window=None,
    dpi=300
):
    """
    Plot the EDS spectrum from a HyperSpy .hspy file.

    Parameters
    ----------
    base_path : str
        Acquisition base path (without _eds.hspy suffix).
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

    sig = _load_eds(base_path)
    ax_e = sig.axes_manager.signal_axes[0]

    # Build energy axis in keV from the calibrated HyperSpy axis
    edx        = np.asarray(sig.data).ravel()
    scale_keV  = ax_e.scale   # already in keV (save_hyperspy stores eV/1000)
    offset_keV = ax_e.offset
    energy_keV = offset_keV + np.arange(edx.size) * scale_keV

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

def plot_haadf_image_from_hspy(
    base_path,
    savepath,
    label_nm=100,
    cmap='viridis',
    show_ticks_nm=False,
    dpi=300
):
    """
    Plot the HAADF image with a scale bar and beam-position marker.

    Beam position is read from metadata saved by save_hyperspy():
        signal.metadata.Acquisition_instrument.TEM.beam_x_m
        signal.metadata.Acquisition_instrument.TEM.beam_y_m
    and converted to pixel coordinates using the calibrated axis scale.

    Parameters
    ----------
    base_path : str
        Acquisition base path (without _haadf.hspy suffix).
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
    sig = _load_haadf(base_path)
    if sig is None:
        print(f"  [skip] no _haadf.hspy found for {os.path.basename(base_path)}")
        return

    haadf  = np.asarray(sig.data)
    print("HAADF shape:", haadf.shape)

    # Pixel size from calibrated HyperSpy axis (stored in nm by save_hyperspy)
    scale_nm = sig.axes_manager.signal_axes[0].scale
    px_m     = scale_nm * 1e-9

    height, width = haadf.shape

    # Beam position from metadata (metres, relative to image centre)
    try:
        tem_meta  = sig.metadata.Acquisition_instrument.TEM
        beam_x_m  = float(tem_meta.beam_x_m)
        beam_y_m  = float(tem_meta.beam_y_m)
        beam_x_plot = (height // 2) + beam_x_m / px_m
        beam_y_plot = (width  // 2) - beam_y_m / px_m
        show_beam = True
    except Exception:
        show_beam = False

    # Scale bar
    scalebar_px = label_nm / scale_nm
    margin    = max(10, int(0.05 * min(height, width)))
    thickness = max(2, int(0.01 * height))
    x_end   = width - margin
    x_start = max(margin, x_end - scalebar_px)

    y_bar = height - margin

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
    # Discover all _eds.hspy files and derive base names
    all_files  = sorted(f for f in os.listdir(DataPath) if f.endswith('_eds.hspy'))
    base_names = [os.path.join(DataPath, _base_from_eds(f)) for f in all_files]
    print(f"Found {len(base_names)} EDS files.")

    results = {}

    for bname in base_names:
        label = os.path.basename(bname)
        print(f"Processing {label}...")
        try:
            element_intensity = process_hspy_file(bname)
            results[bname] = element_intensity
            print(f"  Intensities: {element_intensity}")

            # HAADF figure
            haadf_out = os.path.join(
                AnalysisPath, 'batch_haadf',
                f"{label}_haadf_batch.pdf"
            )
            plot_haadf_image_from_hspy(
                bname,
                savepath=haadf_out,
                label_nm=5000,
                cmap='gray',
                show_ticks_nm=False,
            )
            print(f"  HAADF saved to {haadf_out}")

            # EDS figure
            eds_out = os.path.join(
                AnalysisPath, 'batch_eds',
                f"{label}_eds.pdf"
            )
            plot_eds_spectrum_from_hspy(
                bname,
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
        for bname in base_names:
            row = [os.path.basename(bname)]
            for el in all_elements:
                row.append(results.get(bname, {}).get(el, ''))
            writer.writerow(row)
    print(f"Results saved to {output_csv}")

    # Ti/Mn ratio line plot
    plot_savepath = os.path.join(AnalysisPath, 'Ti_Mn_ratio.pdf')
    plot_ti_mn_ratio(results, base_names, savepath=plot_savepath)
    print(f"Plot saved to {plot_savepath}")

    # Ti/Mn histogram
    hist_savepath = os.path.join(AnalysisPath, 'Ti_Mn_ratio_hist.pdf')
    plot_ti_mn_histogram(results, base_names, savepath=hist_savepath)
    print(f"Histogram saved to {hist_savepath}")


if __name__ == '__main__':
    main()
