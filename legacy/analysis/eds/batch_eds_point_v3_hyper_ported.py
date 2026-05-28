## Author: Tara Mishra
## v3 – generalised element list + configurable reference element
##
## Configure ELEMENTS, REFERENCE_ELEMENT, and optionally XRAY_LINES at the
## top of the file, then run.  The script computes intensity ratios of every
## non-reference element to the reference and produces:
##   • one histogram per ratio  (e.g. Na/Ti, P/Ti, Zr/Ti)
##   • one line-plot showing all ratios vs particle index
##   • a CSV with raw intensities and computed ratios for every file
##
## File layout expected (same as save_hyperspy / batch_eds_point_v2_hyper):
##   <base>_haadf.hspy   – HAADF image  (Signal2D, axis units: nm)
##   <base>_eds.hspy     – EDS spectrum  (EDSTEMSpectrum, axis units: keV)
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

# ---------------------------------------------------------------------------
# *** USER CONFIGURATION ***
# ---------------------------------------------------------------------------

DataPath     = '/home/distillery/distillery_tara/data_storage/DRX_AQ_ELEE_2026_04_01'
AnalysisPath = '/home/distillery/distillery_tara/data_storage/DRX_AQ_ELEE_2026_04_01/analysis_1'

# Elements to quantify (edit freely)
ELEMENTS = ['Mn','Ti','O']

# All ratios are computed as  <element> / REFERENCE_ELEMENT
REFERENCE_ELEMENT = 'Mn'

# X-ray lines to use for integration.
# Set to None to let HyperSpy pick the strongest line for each element
# automatically (recommended for unfamiliar elements such as Zr).
# Or specify explicitly, e.g. ['Na_Ka', 'P_Ka', 'Ti_Ka', 'Zr_La']
XRAY_LINES = None

# Minimum counts threshold: both the element AND the reference must exceed
# this value for a ratio to be considered reliable.
MIN_COUNTS = 50

# ---------------------------------------------------------------------------
# Derived config (do not edit)
# ---------------------------------------------------------------------------

RATIO_ELEMENTS = [el for el in ELEMENTS if el != REFERENCE_ELEMENT]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_from_eds(fname):
    """Strip the _eds.hspy suffix to recover the acquisition base name."""
    return fname[:-len('_eds.hspy')]


def _load_eds(base_path):
    """Load and return a calibrated EDSTEMSpectrum from *base_path*_eds.hspy."""
    from fourdstem_eds.datasave.save import load_hyperspy
    sig = load_hyperspy(base_path).get('eds')
    if sig is None:
        raise FileNotFoundError(base_path + '_eds.hspy')
    sig.set_signal_type('EDS_TEM')
    return sig


def _load_haadf(base_path):
    """Load the HAADF signal. Returns None if the file is missing."""
    from fourdstem_eds.datasave.save import load_hyperspy
    return load_hyperspy(base_path).get('haadf')


# ---------------------------------------------------------------------------
# EDS processing
# ---------------------------------------------------------------------------

def process_hspy_file(base_path):
    """
    Load *base_path*_eds.hspy and return per-element intensities for all
    elements in ELEMENTS.

    Returns
    -------
    dict
        {element_symbol: intensity_float}
    """
    sig = _load_eds(base_path)

    sig.add_elements(ELEMENTS)
    if XRAY_LINES is not None:
        sig.set_lines(XRAY_LINES)

    bw = sig.estimate_background_windows(line_width=[1.5, 1.5], windows_width=1.0)
    iw = sig.estimate_integration_windows(windows_width=2.0)

    h_intensities = sig.get_lines_intensity(background_windows=bw, integration_windows=iw)

    element_intensity = {}
    for h in h_intensities:
        element = h.metadata.Sample.elements[0]
        element_intensity[element] = float(h.data.item())

    return element_intensity


# ---------------------------------------------------------------------------
# Ratio computation
# ---------------------------------------------------------------------------

def compute_ratios(results, zip_paths):
    """
    For each file compute <element> / REFERENCE_ELEMENT for every
    non-reference element.

    Returns
    -------
    dict
        {element: [ratio or nan, ...]}  one entry per file, in zip_paths order
    """
    ratios = {el: [] for el in RATIO_ELEMENTS}

    for zpath in zip_paths:
        intensities = results.get(zpath, {})
        ref_val = intensities.get(REFERENCE_ELEMENT, None)

        for el in RATIO_ELEMENTS:
            el_val = intensities.get(el, None)
            if (
                ref_val is not None and el_val is not None
                and ref_val > MIN_COUNTS and el_val > MIN_COUNTS
            ):
                ratios[el].append(el_val / ref_val)
            else:
                ratios[el].append(np.nan)

    return ratios


# ---------------------------------------------------------------------------
# Plots
# ---------------------------------------------------------------------------

def plot_ratio_histograms(ratios, savedir, dpi=300):
    """
    One histogram per ratio element saved to *savedir*.

    Parameters
    ----------
    ratios : dict   {element: [ratio or nan, ...]}
    savedir : str   directory for output PDFs
    dpi : int
    """
    os.makedirs(savedir, exist_ok=True)

    for el, vals in ratios.items():
        clean = [v for v in vals if not np.isnan(v) and v >= 0]
        n_eligible = len(clean)
        mean_val   = np.nanmean(clean) if clean else np.nan

        fig, ax = plt.subplots(1, 1, figsize=(9.5, 5))
        if clean:
            ax.hist(clean, bins=2000, color='royalblue', edgecolor='black')
        ax.set_xlabel(f'{el} / {REFERENCE_ELEMENT} Intensity Ratio', fontsize=24)
        ax.set_ylabel('Count', fontsize=24)
        ax.set_xlim(0,1)
        ax.set_title(
            f'{el}/{REFERENCE_ELEMENT}  (n={n_eligible}, mean={mean_val:.3f})',
            fontsize=20
        )
        ax.tick_params(axis='both', labelsize=22)
        plt.tight_layout()

        outpath = os.path.join(savedir, f'{el}_{REFERENCE_ELEMENT}_ratio_hist.pdf')
        fig.savefig(outpath, dpi=dpi)
        plt.close(fig)
        print(f"  Histogram saved → {outpath}  (n={n_eligible}, mean={mean_val:.3f})")


def plot_ratio_lineplots(ratios, zip_paths, savedir, dpi=300):
    """
    One line plot per ratio element (ratio vs particle index).

    Parameters
    ----------
    ratios : dict      {element: [ratio or nan, ...]}
    zip_paths : list   file paths in order
    savedir : str      directory for output PDFs
    dpi : int
    """
    os.makedirs(savedir, exist_ok=True)
    file_labels = [os.path.basename(z) for z in zip_paths]

    for el, vals in ratios.items():
        fig, ax = plt.subplots(1, 1, figsize=(20, 6))
        ax.plot(file_labels, vals, marker='o', linestyle='-')
        ax.set_xlabel('Filename', fontsize=16)
        ax.set_ylabel(f'{el} / {REFERENCE_ELEMENT} Ratio', fontsize=16)
        ax.set_title(f'{el}/{REFERENCE_ELEMENT} per Particle', fontsize=18)
        ax.set_xticks(range(len(file_labels)))
        ax.set_xticklabels(file_labels, rotation=90, fontsize=12)
        ax.grid(True)
        plt.tight_layout()

        outpath = os.path.join(savedir, f'{el}_{REFERENCE_ELEMENT}_ratio_lineplot.pdf')
        fig.savefig(outpath, dpi=dpi)
        plt.close(fig)
        print(f"  Line plot saved → {outpath}")


def plot_eds_spectrum_from_hspy(
    base_path,
    savepath,
    energy_keV_range=(0.0, 12.0),
    logy=False,
    smooth_window=None,
    dpi=300
):
    """
    Plot the EDS spectrum with Kα markers for all elements in ELEMENTS.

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
    sig = _load_eds(base_path)

    # Ask HyperSpy which lines it selects for ELEMENTS — exactly the same
    # lines used during integration — and look up their energies from the
    # built-in element database.
    sig.add_elements(ELEMENTS)
    if XRAY_LINES is not None:
        sig.set_lines(XRAY_LINES)

    # {line_name: (element, energy_keV, display_label)}  e.g. 'Hf_La': ('Hf', 7.899, 'Hf Lα')
    line_markers = {}
    _greek = {'K': 'Kα', 'L': 'Lα', 'M': 'Mα'}
    try:
        for line in sig.metadata.Sample.xray_lines:
            el, ltype = line.split('_')
            try:
                energy = float(
                    hs.material.elements[el].Atomic_properties.Xray_lines[ltype]['energy (keV)']
                )
                label = f'{el} {_greek.get(ltype[0], ltype)}'
                line_markers[line] = (energy, label)
            except Exception:
                pass
    except Exception:
        pass

    ax_e = sig.axes_manager.signal_axes[0]
    edx        = np.asarray(sig.data).ravel()
    scale_keV  = ax_e.scale
    offset_keV = ax_e.offset
    energy_keV = offset_keV + np.arange(edx.size) * scale_keV

    if smooth_window and smooth_window > 1:
        k = int(smooth_window)
        edx_plot = np.convolve(edx, np.ones(k) / k, mode='same')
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

    for _line, (E, lbl) in line_markers.items():
        if energy_keV_range[0] <= E <= energy_keV_range[1]:
            ax.axvline(E, linestyle='--', linewidth=1)
            ax.text(E, y_alpha, lbl, rotation=90, va='top', ha='right', fontsize=14)

    plt.tight_layout()
    os.makedirs(os.path.dirname(savepath), exist_ok=True)
    fig.savefig(savepath, dpi=dpi, bbox_inches='tight')
    plt.close(fig)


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

    Parameters
    ----------
    base_path : str
        Acquisition base path (without _haadf.hspy suffix).
    savepath : str
        Output path for the saved figure.
    label_nm : float
        Labeled length of the scale bar in nanometers.
    cmap : str
        Matplotlib colormap.
    show_ticks_nm : bool
        If True, show axes in nanometers. Otherwise axes are hidden.
    dpi : int
        DPI for saved figure.
    """
    sig = _load_haadf(base_path)
    if sig is None:
        print(f"  [skip] no _haadf.hspy found for {os.path.basename(base_path)}")
        return

    haadf    = np.asarray(sig.data)
    print("HAADF shape:", haadf.shape)
    scale_nm = sig.axes_manager.signal_axes[0].scale
    px_m     = scale_nm * 1e-9
    height, width = haadf.shape

    try:
        tem_meta    = sig.metadata.Acquisition_instrument.TEM
        beam_x_m    = float(tem_meta.beam_x_m)
        beam_y_m    = float(tem_meta.beam_y_m)
        beam_x_plot = (height // 2) + beam_x_m / px_m
        beam_y_plot = (width  // 2) - beam_y_m / px_m
        show_beam   = True
    except Exception:
        show_beam = False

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
    if REFERENCE_ELEMENT not in ELEMENTS:
        raise ValueError(
            f"REFERENCE_ELEMENT '{REFERENCE_ELEMENT}' must be in ELEMENTS {ELEMENTS}"
        )

    all_files  = sorted(f for f in os.listdir(DataPath) if f.endswith('_eds.hspy'))
    base_names = [os.path.join(DataPath, _base_from_eds(f)) for f in all_files]
    print(f"Found {len(base_names)} EDS files.")
    print(f"Elements : {ELEMENTS}")
    print(f"Reference: {REFERENCE_ELEMENT}")
    print(f"Ratios   : {[f'{el}/{REFERENCE_ELEMENT}' for el in RATIO_ELEMENTS]}")

    results = {}

    for bname in base_names:
        label = os.path.basename(bname)
        print(f"Processing {label}...")
        try:
            element_intensity = process_hspy_file(bname)
            results[bname] = element_intensity
            print(f"  Intensities: {element_intensity}")

            # HAADF figure
            haadf_out = os.path.join(AnalysisPath, 'batch_haadf', f"{label}_haadf_batch.pdf")
            plot_haadf_image_from_hspy(
                bname,
                savepath=haadf_out,
                label_nm=5000,
                cmap='gray',
                show_ticks_nm=False,
            )
            print(f"  HAADF saved to {haadf_out}")

            # EDS figure
            eds_out = os.path.join(AnalysisPath, 'batch_eds', f"{label}_eds.pdf")
            plot_eds_spectrum_from_hspy(
                bname,
                savepath=eds_out,
                energy_keV_range=(0.0, 10.0),
                logy=False,
                smooth_window=5,
            )
            print(f"  EDS saved to {eds_out}")

        except Exception as e:
            print(f"  Error processing {label}: {e}")

    # Compute all ratios
    ratios = compute_ratios(results, base_names)

    # Histograms — one per ratio element
    hist_dir = os.path.join(AnalysisPath, 'ratio_histograms')
    plot_ratio_histograms(ratios, savedir=hist_dir)

    # Line plots — ratio vs particle index
    line_dir = os.path.join(AnalysisPath, 'ratio_lineplots')
    plot_ratio_lineplots(ratios, base_names, savedir=line_dir)

    # CSV — raw intensities + ratios
    output_csv = os.path.join(AnalysisPath, 'element_intensities_and_ratios.csv')
    ratio_cols = [f'{el}/{REFERENCE_ELEMENT}' for el in RATIO_ELEMENTS]

    with open(output_csv, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['filename'] + ELEMENTS + ratio_cols)
        for bname in base_names:
            intensities = results.get(bname, {})
            intensity_row = [intensities.get(el, '') for el in ELEMENTS]
            ratio_row = [
                ratios[el][base_names.index(bname)] for el in RATIO_ELEMENTS
            ]
            writer.writerow([os.path.basename(bname)] + intensity_row + ratio_row)

    print(f"Results saved to {output_csv}")


if __name__ == '__main__':
    main()
