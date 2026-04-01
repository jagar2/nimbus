"""
Data saving utilities for 4DSTEM_EDS acquisition data.

Supports two output formats:

  - quantem (Zarr)  -- primary format, fully compatible with the quantem
                       analysis package (https://github.com/electronmicroscopy/quantem).
                       Each modality is stored as a calibrated Dataset with proper
                       axis units, bundled in a single Zarr archive.

  - HyperSpy (.hspy) -- each modality saved as a separate HyperSpy Signal
                        with calibrated axes so it can be opened directly in
                        HyperSpy / HyperSpy-GUI.

Usage
-----
from datasave.save import save_quantem, save_hyperspy

# quantem Zarr archive
save_quantem(
    'my_acquisition.zip',
    haadf_image=haadf_img, pixel_to_m=pixel_to_m,
    eds_spectrum=eds, dispersion_ev=dispersion,
    metadata={'dwell_s': 3e-7, 'beam_pos_m': (beam_x_m, beam_y_m)},
)

# HyperSpy files (one per modality)
save_hyperspy(
    'my_acquisition',          # base path; suffixes are added automatically
    haadf_image=haadf_img, pixel_to_m=pixel_to_m,
    eds_spectrum=eds, dispersion_ev=dispersion,
)
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Internal helpers – convert raw acquisition data to quantem Dataset objects
# ---------------------------------------------------------------------------

def _haadf_to_dataset2d(haadf_image, pixel_to_m, name='HAADF', metadata=None):
    """Return a quantem Dataset2d for a HAADF image."""
    from quantem.core.datastructures import Dataset2d

    ds = Dataset2d.from_array(
        array=haadf_image.astype(float),
        name=name,
        origin=[0.0, 0.0],
        sampling=[pixel_to_m, pixel_to_m],
        units=['m', 'm'],
        signal_units='counts',
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


def _ed_to_dataset2d(ed_image, pixel_to_inv_nm, name='ElectronDiffraction', metadata=None):
    """Return a quantem Dataset2d for an electron diffraction pattern."""
    from quantem.core.datastructures import Dataset2d

    ds = Dataset2d.from_array(
        array=ed_image.astype(float),
        name=name,
        origin=[0.0, 0.0],
        sampling=[pixel_to_inv_nm, pixel_to_inv_nm],
        units=['1/nm', '1/nm'],
        signal_units='counts',
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


def _eds_to_dataset(spectrum, dispersion_ev, name='EDS', metadata=None):
    """Return a quantem Dataset for an EDS spectrum."""
    from quantem.core.datastructures import Dataset

    ds = Dataset.from_array(
        array=spectrum.astype(float),
        name=name,
        origin=[0.0],
        sampling=[dispersion_ev],
        units=['eV'],
        signal_units='counts',
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


# ---------------------------------------------------------------------------
# Container class for multi-modal acquisitions
# ---------------------------------------------------------------------------
# Must be at module level so quantem's deserialiser can locate it by the
# fully-qualified name  'datasave.save.ThemisAcquisition'.

try:
    from quantem.core.io.serialize import AutoSerialize as _AutoSerialize

    class ThemisAcquisition(_AutoSerialize):
        """Multi-modal TEM acquisition container (quantem-compatible)."""

except Exception:
    # quantem not installed — define a plain placeholder so the rest of the
    # module can be imported without error.
    class ThemisAcquisition:  # type: ignore[no-redef]
        """Placeholder when quantem is not installed."""

# Backward compatibility: files saved with the old factory function have
#   class_name = '_make_acquisition_class.<locals>.ThemisAcquisition'
# quantem resolves the class via getattr(module, class_name), so registering
# the old name as a module-level alias makes old archives loadable.
import sys as _sys
setattr(_sys.modules[__name__],
        '_make_acquisition_class.<locals>.ThemisAcquisition',
        ThemisAcquisition)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def save_quantem(
    path,
    *,
    haadf_image=None,
    pixel_to_m=None,
    mosaic_image=None,
    mosaic_pixel_to_m=None,
    ed_image=None,
    pixel_to_inv_nm=None,
    eds_spectrum=None,
    dispersion_ev=None,
    metadata: Optional[dict] = None,
    mode: str = 'w',
    store: str = 'auto',
    compression_level: int = 4,
):
    """
    Save acquisition data as a quantem-compatible Zarr archive.

    All supplied modalities are bundled into a single file so that
    ``quantem.core.io.load(path)`` reconstructs the full acquisition.
    Each modality is stored as a calibrated Dataset with axis units and
    a copy of *metadata* in ``dataset.metadata``.

    Parameters
    ----------
    path : str or Path
        Output path.  End with ``.zip`` for a compressed single-file archive
        (recommended) or omit the extension for a Zarr directory store.
    haadf_image : ndarray (2D), optional
        HAADF image.
    pixel_to_m : float, optional
        HAADF pixel size in metres.  Required when *haadf_image* is given.
    mosaic_image : ndarray (2D), optional
        Tiled HAADF mosaic.
    mosaic_pixel_to_m : float, optional
        Mosaic pixel size in metres.  Required when *mosaic_image* is given.
    ed_image : ndarray (2D), optional
        Electron diffraction pattern.
    pixel_to_inv_nm : float, optional
        ED pixel size in 1/nm.  Required when *ed_image* is given.
    eds_spectrum : ndarray (1D), optional
        EDS counts spectrum.
    dispersion_ev : float, optional
        EDS energy dispersion in eV/channel.  Required when *eds_spectrum*
        is given.
    metadata : dict, optional
        Acquisition metadata (dwell time, beam position, stage position …).
        Stored verbatim in every Dataset and in the container object.
    mode : {'w', 'o'}
        ``'w'`` – fail if *path* already exists (default).
        ``'o'`` – overwrite silently.
    store : {'auto', 'zip', 'dir'}
        Zarr storage backend (passed to ``AutoSerialize.save``).
    compression_level : int
        Zstandard compression level 0–9 (0 = none, 4 = default).
    """
    acq = ThemisAcquisition()
    acq.metadata = metadata or {}

    if haadf_image is not None:
        if pixel_to_m is None:
            raise ValueError("pixel_to_m is required when haadf_image is provided")
        acq.haadf = _haadf_to_dataset2d(haadf_image, pixel_to_m,
                                        name='HAADF', metadata=metadata)

    if mosaic_image is not None:
        if mosaic_pixel_to_m is None:
            raise ValueError("mosaic_pixel_to_m is required when mosaic_image is provided")
        acq.mosaic = _haadf_to_dataset2d(mosaic_image, mosaic_pixel_to_m,
                                         name='HAADF_mosaic', metadata=metadata)

    if ed_image is not None:
        if pixel_to_inv_nm is None:
            raise ValueError("pixel_to_inv_nm is required when ed_image is provided")
        acq.ed = _ed_to_dataset2d(ed_image, pixel_to_inv_nm,
                                  name='ElectronDiffraction', metadata=metadata)

    if eds_spectrum is not None:
        _disp = dispersion_ev if dispersion_ev is not None else 1.0
        _units = 'eV' if dispersion_ev is not None else 'channel'
        acq.eds = _eds_to_dataset(eds_spectrum, _disp, name='EDS',
                                  metadata=metadata)
        if dispersion_ev is None:
            acq.eds.units = ['channel']

    acq.save(str(path), mode=mode, store=store,
             compression_level=compression_level)
    print(f"Saved quantem archive → {path}")


def save_hyperspy(
    path,
    *,
    haadf_image=None,
    pixel_to_m=None,
    mosaic_image=None,
    mosaic_pixel_to_m=None,
    ed_image=None,
    pixel_to_inv_nm=None,
    eds_spectrum=None,
    dispersion_ev=None,
    metadata: Optional[dict] = None,
):
    """
    Save acquisition data in HyperSpy format (.hspy).

    One ``.hspy`` file is written per modality, with calibrated axes:

    * ``<base>_haadf.hspy``        – HAADF image (Signal2D, axis units: nm)
    * ``<base>_haadf_mosaic.hspy`` – Mosaic image (Signal2D, axis units: nm)
    * ``<base>_ed.hspy``           – Diffraction pattern (Signal2D, units: 1/nm)
    * ``<base>_eds.hspy``          – EDS spectrum (EDSTEMSpectrum, units: keV)

    Parameters
    ----------
    path : str or Path
        Base output path (extension is ignored; modality suffix is appended).
    haadf_image : ndarray (2D), optional
        HAADF image.
    pixel_to_m : float, optional
        HAADF pixel size in metres.  Required when *haadf_image* is given.
    mosaic_image : ndarray (2D), optional
        Tiled HAADF mosaic.
    mosaic_pixel_to_m : float, optional
        Mosaic pixel size in metres.  Required when *mosaic_image* is given.
    ed_image : ndarray (2D), optional
        Electron diffraction pattern.
    pixel_to_inv_nm : float, optional
        ED pixel size in 1/nm.  Required when *ed_image* is given.
    eds_spectrum : ndarray (1D), optional
        EDS counts spectrum.
    dispersion_ev : float, optional
        EDS energy dispersion in eV/channel.  Required when *eds_spectrum*
        is given.
    metadata : dict, optional
        Acquisition metadata written to ``signal.metadata.Acquisition_instrument.TEM``.
    """
    import hyperspy.api as hs

    # HyperSpy v2 moved EDS signals to the separate `exspy` package.
    # Fall back to a plain Signal1D if exspy is not installed.
    try:
        import exspy
        EDSTEMSpectrum = exspy.signals.EDSTEMSpectrum
    except Exception:
        try:
            EDSTEMSpectrum = hs.signals.EDSTEMSpectrum
        except AttributeError:
            EDSTEMSpectrum = hs.signals.Signal1D

    base = str(Path(path).with_suffix(''))
    meta = metadata or {}

    def _apply_metadata(sig):
        for k, v in meta.items():
            try:
                sig.metadata.set_item(f'Acquisition_instrument.TEM.{k}', v)
            except Exception:
                pass  # non-serialisable values are silently skipped

    if haadf_image is not None:
        if pixel_to_m is None:
            raise ValueError("pixel_to_m is required when haadf_image is provided")
        sig = hs.signals.Signal2D(haadf_image.astype(float))
        sig.metadata.General.title = 'HAADF'
        scale_nm = pixel_to_m * 1e9
        for ax in sig.axes_manager.signal_axes:
            ax.name = 'Position'
            ax.scale = scale_nm
            ax.units = 'nm'
            ax.offset = 0.0
        _apply_metadata(sig)
        out = f'{base}_haadf.hspy'
        sig.save(out, overwrite=True)
        print(f"Saved HyperSpy HAADF → {out}")

    if mosaic_image is not None:
        if mosaic_pixel_to_m is None:
            raise ValueError("mosaic_pixel_to_m is required when mosaic_image is provided")
        sig = hs.signals.Signal2D(mosaic_image.astype(float))
        sig.metadata.General.title = 'HAADF_mosaic'
        scale_nm = mosaic_pixel_to_m * 1e9
        for ax in sig.axes_manager.signal_axes:
            ax.name = 'Position'
            ax.scale = scale_nm
            ax.units = 'nm'
            ax.offset = 0.0
        _apply_metadata(sig)
        out = f'{base}_haadf_mosaic.hspy'
        sig.save(out, overwrite=True)
        print(f"Saved HyperSpy mosaic → {out}")

    if ed_image is not None:
        if pixel_to_inv_nm is None:
            raise ValueError("pixel_to_inv_nm is required when ed_image is provided")
        sig = hs.signals.Signal2D(ed_image.astype(float))
        sig.metadata.General.title = 'ElectronDiffraction'
        for ax in sig.axes_manager.signal_axes:
            ax.name = 'Scattering vector'
            ax.scale = pixel_to_inv_nm
            ax.units = '1/nm'
            ax.offset = 0.0
        _apply_metadata(sig)
        out = f'{base}_ed.hspy'
        sig.save(out, overwrite=True)
        print(f"Saved HyperSpy ED → {out}")

    if eds_spectrum is not None:
        sig = EDSTEMSpectrum(eds_spectrum.astype(float))
        sig.metadata.General.title = 'EDS'
        ax = sig.axes_manager.signal_axes[0]
        ax.name = 'Energy'
        if dispersion_ev is not None:
            ax.scale = dispersion_ev / 1000.0   # eV → keV
            ax.units = 'keV'
        else:
            ax.scale = 1.0
            ax.units = 'channel'
        ax.offset = 0.0
        _apply_metadata(sig)
        out = f'{base}_eds.hspy'
        sig.save(out, overwrite=True)
        print(f"Saved HyperSpy EDS → {out}")
