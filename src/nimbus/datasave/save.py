"""Data saving utilities for multi-modal TEM acquisitions.

One output format: quantem (Zarr). The HyperSpy (.hspy) savers were removed
on 2026-11-30 as not worth their dependency weight; the validated archive of
every run is the NXem ``acquisition.nxs``.

Ported from ``datasave/save.py`` at the repo root. Behaviour preserved;
class lookup paths updated for the new module location.
"""

from __future__ import annotations

import sys as _sys
from typing import Optional


# ---------------------------------------------------------------------------
# Internal helpers — convert raw acquisition data to quantem Dataset objects
# ---------------------------------------------------------------------------


def _haadf_to_dataset2d(haadf_image, pixel_to_m, name="HAADF", metadata=None):
    from quantem.core.datastructures import Dataset2d

    ds = Dataset2d.from_array(
        array=haadf_image.astype(float),
        name=name,
        origin=[0.0, 0.0],
        sampling=[pixel_to_m, pixel_to_m],
        units=["m", "m"],
        signal_units="counts",
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


def _ed_to_dataset2d(ed_image, pixel_to_inv_nm, name="ElectronDiffraction", metadata=None):
    from quantem.core.datastructures import Dataset2d

    ds = Dataset2d.from_array(
        array=ed_image.astype(float),
        name=name,
        origin=[0.0, 0.0],
        sampling=[pixel_to_inv_nm, pixel_to_inv_nm],
        units=["1/nm", "1/nm"],
        signal_units="counts",
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


def _eds_to_dataset(spectrum, dispersion_ev, name="EDS", metadata=None):
    from quantem.core.datastructures import Dataset

    ds = Dataset.from_array(
        array=spectrum.astype(float),
        name=name,
        origin=[0.0],
        sampling=[dispersion_ev],
        units=["eV"],
        signal_units="counts",
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


def _eds_cube_to_dataset(cube, pixel_to_m, dispersion_ev, name="EDS_map", metadata=None):
    """3D spectrum image ``(rows, cols, channels)`` → quantem Dataset.

    Two spatial axes (metres, from the companion HAADF sampling) plus one
    energy axis (eV, from the EDS dispersion). Mirrors ``_eds_to_dataset``
    but for the hyperspectral cube produced by EDS mapping.
    """
    from quantem.core.datastructures import Dataset

    ds = Dataset.from_array(
        array=cube.astype(float),
        name=name,
        origin=[0.0, 0.0, 0.0],
        sampling=[pixel_to_m, pixel_to_m, dispersion_ev],
        units=["m", "m", "eV"],
        signal_units="counts",
    )
    if metadata:
        ds.metadata.update(metadata)
    return ds


# ---------------------------------------------------------------------------
# Container class — must be module-level so quantem's deserialiser can locate
# it by the fully qualified name.
# ---------------------------------------------------------------------------

try:
    from quantem.core.io.serialize import AutoSerialize as _AutoSerialize

    class ThemisAcquisition(_AutoSerialize):
        """Multi-modal TEM acquisition container (quantem-compatible)."""

except Exception:  # quantem not installed
    class ThemisAcquisition:  # type: ignore[no-redef]
        """Placeholder when quantem is not installed."""


# Backward compatibility — archives written with previous module layouts
# encode a fully-qualified class path. Register the legacy aliases so old
# archives are still loadable.
_LEGACY_ALIASES = (
    "_make_acquisition_class.<locals>.ThemisAcquisition",  # very old: factory function
)
for _alias in _LEGACY_ALIASES:
    setattr(_sys.modules[__name__], _alias, ThemisAcquisition)

# Old archives may also reference ``datasave.save.ThemisAcquisition`` (the
# module path before the package was reorganised). Register the legacy
# module name so quantem can resolve it.
_legacy_module_name = "datasave.save"
if _legacy_module_name not in _sys.modules:
    _sys.modules[_legacy_module_name] = _sys.modules[__name__]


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
    eds_cube=None,
    eds_cube_pixel_to_m=None,
    eds_cube_dispersion_ev=None,
    metadata: Optional[dict] = None,
    mode: str = "w",
    store: str = "auto",
    compression_level: int = 4,
):
    """Save acquisition data as a quantem-compatible Zarr archive.

    See module docstring for usage. All modality kwargs are optional;
    those omitted are not written. Pixel calibrations are required when
    their modality is given.
    """
    acq = ThemisAcquisition()
    acq.metadata = metadata or {}

    if haadf_image is not None:
        if pixel_to_m is None:
            raise ValueError("pixel_to_m is required when haadf_image is provided")
        acq.haadf = _haadf_to_dataset2d(
            haadf_image, pixel_to_m, name="HAADF", metadata=metadata
        )

    if mosaic_image is not None:
        if mosaic_pixel_to_m is None:
            raise ValueError(
                "mosaic_pixel_to_m is required when mosaic_image is provided"
            )
        acq.mosaic = _haadf_to_dataset2d(
            mosaic_image, mosaic_pixel_to_m, name="HAADF_mosaic", metadata=metadata
        )

    if ed_image is not None:
        if pixel_to_inv_nm is None:
            raise ValueError("pixel_to_inv_nm is required when ed_image is provided")
        acq.ed = _ed_to_dataset2d(
            ed_image, pixel_to_inv_nm, name="ElectronDiffraction", metadata=metadata
        )

    if eds_spectrum is not None:
        _disp = dispersion_ev if dispersion_ev is not None else 1.0
        acq.eds = _eds_to_dataset(
            eds_spectrum, _disp, name="EDS", metadata=metadata
        )
        if dispersion_ev is None:
            acq.eds.units = ["channel"]

    if eds_cube is not None:
        if eds_cube_pixel_to_m is None:
            raise ValueError(
                "eds_cube_pixel_to_m is required when eds_cube is provided"
            )
        _disp = (
            eds_cube_dispersion_ev if eds_cube_dispersion_ev is not None else 1.0
        )
        acq.eds_map = _eds_cube_to_dataset(
            eds_cube,
            eds_cube_pixel_to_m,
            _disp,
            name="EDS_map",
            metadata=metadata,
        )
        if eds_cube_dispersion_ev is None:
            acq.eds_map.units = ["m", "m", "channel"]

    acq.save(str(path), mode=mode, store=store, compression_level=compression_level)
    print(f"Saved quantem archive → {path}")


# ---------------------------------------------------------------------------
# Loader — symmetric with the saver above. Reading data back for analysis.
# ---------------------------------------------------------------------------


def load_quantem(path):
    """Load a quantem Zarr archive written by :func:`save_quantem`.

    Returns the deserialised :class:`ThemisAcquisition` container, whose
    ``.haadf`` / ``.ed`` / ``.eds`` / ``.mosaic`` attributes are quantem
    ``Dataset`` objects (present only for the modalities that were saved).
    Importing this module registers ``ThemisAcquisition`` and the legacy
    class aliases, so archives written by older layouts still resolve.
    """
    from quantem.core.io import load

    return load(str(path))
