# 4DSTEM_EDS

**Author:** Tara Mishra — tpmishra@lbl.gov
**Core collaborators:** Alexander Pattinson, Karen Bustillo, Peter Ercius, Mary Scott

Automated acquisition of HAADF images, EDS spectra, and electron diffraction patterns on the FEI Themis TEM. Uses a **client–server** architecture: control logic runs on an analysis PC; the microscope-facing server runs on the TIA support PC.

---

## Repository Structure

```
4DSTEM_EDS/
├── microscopeControl/
│   └── themis_client.py          # ThemisClient — all acquisition calls
├── action/                       # Acquisition scripts and notebooks
│   ├── haadf.py                  # Single HAADF image
│   ├── haadf_ed.py               # HAADF + electron diffraction
│   ├── haadf_eds.py              # HAADF + EDS
│   ├── haadf_ed_eds.py           # HAADF + ED + EDS (full multi-modal)
│   ├── haadf_grid_scan.py        # Tiled HAADF mosaic
│   ├── haadf_eds_ed.ipynb        # Interactive: particle finding → multi-modal loop
│   ├── haadf_eds_ed_decision.ipynb  # Same + Ti/Mn ratio decision gate
│   └── filever_0p2_reader.ipynb  # Reader for legacy v0.2 HDF5 files
├── datasave/
│   └── save.py                   # save_quantem(), save_hyperspy()
├── processing/
│   └── particle_finding.py       # ParticleFinding class
├── analysis/
│   └── eds/eds_point.ipynb       # EDS analysis with HyperSpy
├── Test_Scripts/                 # Hardware-check and diagnostic scripts
├── themis_server_new.py          # Server (runs on TIA PC) — primary
├── Server.py / Client.py         # BEACON aberration-correction system
```

---

## Dependencies

**Analysis PC:**
`pyzmq`, `numpy`, `matplotlib`, `scikit-learn`, `scikit-image`, `scipy`, `opencv-python`, `h5py`, `tqdm`, `quantem`, `hyperspy`

**TIA support PC (server only):** FEI TIA COM interfaces (`TEMScripting`, `ESVision`)

---

## Setup and SOP

1. **Start the server** on the TIA support PC:
   ```
   python themis_server_new.py
   ```
2. **Connect from the analysis PC** using `ThemisClient('192.168.0.24', 7001)`. A successful ping prints `The server is now connected and ready`.
3. **Run** an action script or open a notebook from `action/`.

---

## Acquisition Capabilities

All calls go through `ThemisClient`. Key methods:

| Method | Description |
|---|---|
| `get_haadf(dwell, shape, offset)` | Acquire a HAADF image. Returns image array and pixel size (m/px). |
| `get_haadf_beampos(dwell, shape, offset, beampos)` | HAADF with beam moved to `(x_m, y_m)` before acquisition. |
| `get_haadf_grid_scan(...)` | Tiled mosaic over a stage area defined by `bounds`, `n_tiles_x`, `n_tiles_y`. |
| `get_point_ed_without_window(ExposureTime, ImageSize, binning, spotnumber)` | Electron diffraction pattern. Returns image, reciprocal-space calibration, and unit string. |
| `get_point_edx(beamposition, eds_dwell, dispersion_number, spotnumber)` | EDS spectrum. Returns counts array and dispersion (eV/channel). |
| `get_stage_pos()` | Returns `(X, Y, Z, A, B)` stage position. |
| `move_stage_delta(dX, dY, dZ, dA, dB)` | Move stage by delta (XY currently supported). |
| `set_defocus(defocus)` | Set objective lens defocus in metres. |
| `auto_focus_bo(...)` | Bayesian optimisation autofocus using normalised variance of HAADF. |

**Key calibration notes:**
- Image origin is the **centre** of the frame. Beam positions are in metres relative to centre.
- The microscope X/Y axes are inverted relative to image rows/columns — apply `np.rot90` where needed.
- ED calibration is returned in `1/m` or `1/nm` depending on the server; check `reply_data[2]` for the unit string.

---

## Typical Workflows

### Single-position multi-modal
Use `action/haadf_ed_eds.py`. Edit the `USER PARAMETERS` block (output directory, beam position, dwell times) and run. Saves HAADF, ED, and EDS to a single quantem Zarr archive.

### Automated particle loop (recommended interactive workflow)
Open `action/haadf_eds_ed.ipynb`:
1. Acquire a survey HAADF image.
2. `ParticleFinding.log_blob_detection()` detects particles and returns their pixel coordinates.
3. Coordinates are converted to metres and the loop moves the beam to each particle, collecting HAADF + EDS (+ ED) at every position.
4. Data is saved per particle.

The `haadf_eds_ed_decision.ipynb` variant adds a Ti/Mn intensity ratio gate: ED is only collected when the ratio exceeds a threshold, reducing acquisition time on chemically uniform areas.

### Grid scan / large-area survey
Use `action/haadf_grid_scan.py`. Set `bounds`, `n_tiles_x`, `n_tiles_y`, and `wait_after_move`. The full mosaic and the single calibration frame are both saved.

---

## Saving Data

Data saving is handled by `datasave/save.py`. Two formats are available.

### quantem (primary)

Saves a [quantem](https://github.com/electronmicroscopy/quantem)-compatible Zarr archive (`.zip`). Each modality is a calibrated `Dataset` with correct axis units.

| Modality | quantem class | Axis units |
|---|---|---|
| HAADF / mosaic | `Dataset2d` | `m` |
| Electron diffraction | `Dataset2d` | `1/nm` |
| EDS spectrum | `Dataset` (1D) | `eV` |

```python
from datasave.save import save_quantem

save_quantem('acquisition.zip',
             haadf_image=..., pixel_to_m=...,
             eds_spectrum=..., dispersion_ev=...,
             ed_image=..., pixel_to_inv_nm=...,
             metadata={'dwell_s': 3e-6, 'stage_pos': [...]},
             mode='o')
```

Reload with `from quantem.core.io import load; acq = load('acquisition.zip')`.

### HyperSpy (optional)

One `.hspy` file per modality with calibrated axes. Uncomment the `save_hyperspy(...)` block in any action script to activate.

| File | HyperSpy type | Axis units |
|---|---|---|
| `*_haadf.hspy` | `Signal2D` | `nm` |
| `*_ed.hspy` | `Signal2D` | `1/nm` |
| `*_eds.hspy` | `EDSTEMSpectrum` | `keV` |

---

## Analysis

### EDS peak integration (`analysis/eds/eds_point.ipynb`)
Loads an EDS spectrum, wraps it in a HyperSpy `EDSTEMSpectrum`, and uses `estimate_background_windows` + `get_lines_intensity` for background-subtracted peak integration. Used to quantify elements such as Ti and Mn.

### Particle finding (`processing/particle_finding.py`)
`ParticleFinding(image_array)` supports four methods:
- `log_blob_detection` — Laplacian of Gaussian (recommended)
- `adaptive_thresholding` — OpenCV adaptive threshold
- `hough_circle_transform` — Hough circle detector
- `find_centers_of_mass` — centre-of-mass for labelled regions

### Reading legacy HDF5 files (`action/filever_0p2_reader.ipynb`)
Contains a `read_hdf5_v02` dataclass-based reader for files produced by older scripts, plus a `to_hyperspy_signal` helper for immediate EDS plotting.
