"""NXem: the tree IR, and what the validator actually says about our output.

The IR tests run everywhere. The validation test needs ``pynxtools``, an
optional extra, and skips without it.

**On "valid":** the Phase 2B deliverable is not a green tick, it is an honest
gap list — which required fields we cannot fill, split into those an instrument
could supply and those only the ELN can. Two of the validator's current
complaints are artifacts of ``pynxtools`` 0.15.0 rather than defects in the
file, and are pinned below as a known baseline so a *new* complaint is visible
rather than lost in noise.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.metadata.sample import StaticSampleSource
from nimbus.metadata.snapshot import acquisition_snapshot
from nimbus.microscopes.mock import MockMicroscope
from nimbus.nxem import build_nxem_tree, collection, nxdata
from nimbus.nxem.tree import Field, Group

SAMPLE = "fkf-tio2-20260808-01"


def _snapshot(with_eln: bool = True):
    source = (
        StaticSampleSource(
            {SAMPLE: {"atom_types": "Ti,O", "preparation_date": "2026-08-08T09:00:00+00:00"}}
        )
        if with_eln
        else None
    )
    mic = MockMicroscope(rng=np.random.default_rng(0))
    snap = acquisition_snapshot(mic, sample_id=SAMPLE, sample_source=source)
    return snap, mic


# --- the IR --------------------------------------------------------------


def test_the_ir_imports_no_storage_library():
    """The whole point of the IR: one tree, two backends, no drift.

    If h5py or zarr appears here, the HDF5 and Zarr writers stop being two
    views of one structure.
    """
    import pathlib

    import nimbus.nxem.tree as tree_module

    source = pathlib.Path(tree_module.__file__).read_text()
    assert "import h5py" not in source
    assert "import zarr" not in source


def test_none_valued_fields_are_omitted_not_written_as_null():
    """A null in a numeric field is a value that looks real.

    An absent required field is reported clearly by the validator; a null is
    not. What we know we do not know is recorded separately.
    """
    group = Group("NXcollection")
    group.field("present", 1.0)
    group.field("absent", None)
    assert "present" in group.children
    assert "absent" not in group.children


def test_groups_are_idempotent_so_builders_read_as_assertions():
    root = Group("NXroot")
    first = root.group("entry", "NXentry")
    second = root.group("entry", "NXentry")
    assert first is second


def test_walk_yields_every_path():
    """Phase 5 builds its catalog record by walking this rather than carrying
    a field list, so a field that stops being emitted cannot go unnoticed."""
    root = Group("NXroot")
    entry = root.group("entry", "NXentry")
    entry.field("definition", "NXem")
    entry.group("sample", "NXsample").field("atom_types", "Ti,O")
    assert set(root.paths()) == {
        "/entry",
        "/entry/definition",
        "/entry/sample",
        "/entry/sample/atom_types",
    }


def test_nxdata_wires_the_attributes_the_validator_checks():
    """Signal, axes, per-axis indices and long_name — all attributes, all easy
    to omit, all invisible until something validates."""
    data = nxdata(
        "real",
        np.zeros((4, 5)),
        {"axis_j": np.arange(4.0), "axis_i": np.arange(5.0)},
        axis_units="m",
    )
    assert data.attrs["signal"] == "real"
    assert data.attrs["axes"] == ["axis_j", "axis_i"]
    assert data.attrs["axis_j_indices"] == 0
    assert data.attrs["axis_i_indices"] == 1
    # NX_UINT, not a Python int: a plain int lands as int64 and is rejected.
    assert data.attrs["axis_j_indices"].dtype == np.uint32
    assert data.children["real"].attrs["long_name"]


# --- the mapping ---------------------------------------------------------


def test_required_nxem_fields_are_present():
    """The eight NXem actually requires, from Phase 0 item 2."""
    snap, mic = _snapshot()
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    for path in (
        "/entry/definition",
        "/entry/start_time",
        "/entry/sample/is_simulation",
        "/entry/sample/preparation_date",
        "/entry/sample/atom_types",
        "/entry/measurement/instrument/fabrication/vendor",
        "/entry/measurement/instrument/fabrication/model",
        "/entry/measurement/instrument/ebeam_column/electron_source/emitter_type",
    ):
        assert tree.get(path) is not None, f"required field missing: {path}"


def test_the_eln_gap_is_visible_without_a_sample_source():
    """Without the ELN seam the file cannot validate, and that must be obvious."""
    snap, mic = _snapshot(with_eln=False)
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    assert tree.get("/entry/sample/atom_types") is None
    assert tree.get("/entry/sample/preparation_date") is None


def test_a_local_identifier_scheme_declares_itself_custom():
    """NeXus @type is an open enumeration; anything outside it needs custom=True.

    Our scheme is deliberately local rather than a DOI — minting one per
    specimen would put a network round trip in an automated loop and publish an
    identifier for data that must stay on institute infrastructure — so
    custom=True is the correct declaration, not a workaround.
    """
    snap, mic = _snapshot()
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    identifier = tree.get("/entry/sample/identifier_sample")
    assert identifier.attrs["type"] == "local"
    assert identifier.attrs["custom"] is True


def test_the_image_signal_is_named_real():
    """The validator asks for it by that name; 'intensity' draws a complaint."""
    snap, mic = _snapshot()
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    image = tree.get("/entry/measurement/event/image/image_2d")
    assert image.attrs["signal"] == "real"
    assert isinstance(image.children["real"], Field)


def test_an_uncalibrated_energy_axis_is_channels_not_fabricated_eV():
    """On JEOL there is no calibration to be had, so a spectrum gets channel
    numbers and no units rather than an invented energy scale. A wrong energy
    axis is worse than an absent one: it looks usable."""

    class _Uncalibrated:
        counts = np.arange(8)
        dispersion_ev = 0.0
        offset_ev = 0.0

    snap, _ = _snapshot()
    tree = build_nxem_tree(snap, eds_spectrum=_Uncalibrated())
    axis = tree.get("/entry/measurement/event/spectrum/spectrum_0d/axis_energy")
    assert axis.units is None
    assert list(axis.value) == list(range(8))


def test_custom_fields_live_in_an_nxcollection():
    """Verified silent to the validator, unlike the same fields loose in a
    group. Not suppressed with --ignore-undocumented, which hides the signal
    that a field is in the wrong place."""
    snap, mic = _snapshot()
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    nimbus_group = tree.get("/entry/nimbus")
    assert nimbus_group.nx_class == "NXcollection"
    assert nimbus_group.get("conventions_version") is not None
    assert nimbus_group.get("unavailable_fields") is not None


def test_the_per_event_instrument_group_is_only_created_when_filled():
    """Creating it obliges you to supply ebeam_column inside it, so an empty
    shell built just to hold optics fails where writing nothing passes."""
    snap, mic = _snapshot()
    tree = build_nxem_tree(snap, haadf=mic.acquire_haadf(3e-6, (16, 16)))
    event_instrument = tree.get("/entry/measurement/event/instrument")
    assert event_instrument is not None
    assert event_instrument.get("ebeam_column") is not None


def test_collection_helper_skips_nones():
    assert "b" not in collection(a=1, b=None).children


# --- against the real validator ------------------------------------------

#: Complaints from ``pynxtools`` 0.15.0 that are artifacts, not defects.
#: Both were checked against the written file with h5py: the attributes the
#: validator asks for are present and correctly typed.
#:
#: * ``custom=True`` is written (h5py reports ``np.True_``) and still reported
#:   missing.
#: * ``AXISNAME_indices`` is a NeXus *placeholder* — the convention is
#:   ``axis_i_indices`` — and writing the literal template name would corrupt
#:   the file to satisfy a broken check.
#:
#: Pinned so a *new* complaint is visible rather than lost in the noise. Revisit
#: on the next pynxtools bump; if these disappear, delete them from here.
KNOWN_VALIDATOR_ARTIFACTS = ("custom=True", "AXISNAME_indices")


def test_validates_apart_from_known_validator_artifacts(tmp_path):
    pytest.importorskip("pynxtools", reason="optional extra; not installed here")
    from nimbus.nxem import validate, validation_findings, write_nxs

    snap, mic = _snapshot()
    tree = build_nxem_tree(
        snap,
        haadf=mic.acquire_haadf(3e-6, (16, 16)),
        eds_spectrum=mic.acquire_eds((0.0, 0.0), 1.0),
    )
    path = write_nxs(tree, tmp_path / "mock.nxs")

    _valid, report = validate(path)
    unexplained = [
        finding
        for finding in validation_findings(report)
        if not any(artifact in finding for artifact in KNOWN_VALIDATOR_ARTIFACTS)
        and "is NOT valid" not in finding
    ]
    assert not unexplained, "new validator findings:\n" + "\n".join(unexplained)


def test_the_exit_code_is_not_trusted():
    """Measured in Phase 0: the validator returns 0 for an invalid file.

    Anything asserting on the return code passes on broken output, so
    ``validate`` parses the report instead.
    """
    import inspect

    from nimbus.nxem import hdf5

    source = inspect.getsource(hdf5.validate)
    assert "is NOT valid" in source
    assert "returncode" not in source
