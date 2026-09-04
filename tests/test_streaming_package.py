"""Packaging must not hold the run in memory.

`read_store` built the whole tree before `write_nxs` was called, and every array
in it was `np.asarray(array[...])` — so peak memory was the SUM of every array
in the run, not the largest one. For a 256x256 scan of 512x512 uint16
diffraction patterns that is 34 GB before a byte is written.

Nothing nimbus writes today comes close, which is why it survived: it is a
ceiling, not a bug. It is also the only thing between this package and any large
modality.

**The tests here prove the property, not the size.** A 34 GB test is not
runnable, and a test that merely writes a big file would silently stop checking
the day someone raised the threshold.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.nxem import hdf5
from nimbus.nxem.tree import Field, Group

h5py = pytest.importorskip("h5py")


class RefusesToMaterialise:
    """An array-like that can be sliced but never read whole.

    ``__array__`` raising is the entire point: it makes "the writer never
    materialises this" a fact the test can assert, rather than an intention the
    reader has to take on trust.
    """

    def __init__(self, shape, dtype="uint16", chunks=None):
        self.shape = tuple(shape)
        self.dtype = np.dtype(dtype)
        self.chunks = tuple(chunks) if chunks else None
        self.reads: list[tuple[int, int]] = []

    @property
    def size(self):
        return int(np.prod(self.shape))

    @property
    def nbytes(self):
        return self.size * self.dtype.itemsize

    def __array__(self, *args, **kwargs):
        raise AssertionError(
            "the whole array was materialised — that is the defect this "
            "module exists to prevent"
        )

    def __getitem__(self, key):
        if key is Ellipsis:
            raise AssertionError("array[...] materialises the whole array")
        if isinstance(key, slice):
            start, stop, _ = key.indices(self.shape[0])
            self.reads.append((start, stop))
            return np.full((stop - start, *self.shape[1:]), 7, self.dtype)
        raise AssertionError(f"unexpected slice {key!r}")


class LazyButReadable(RefusesToMaterialise):
    """What a real Zarr array is: not yet in memory, but readable on demand.

    The distinction matters. `RefusesToMaterialise` states the property the
    WRITER must satisfy; this one is for paths where reading a small array is
    the correct behaviour, and where the question is what the value turns into.
    """

    def __array__(self, *args, **kwargs):
        return np.full(self.shape, 7, self.dtype)

    def __getitem__(self, key):
        if key is Ellipsis:
            return np.full(self.shape, 7, self.dtype)
        return super().__getitem__(key)


@pytest.fixture
def tiny_threshold(monkeypatch):
    """Force the large-array path on a small array.

    The thresholds are what the property is stated in terms of, so the test
    moves them rather than moving the data — 34 GB of test fixture proves the
    same thing far more slowly.
    """
    monkeypatch.setattr(hdf5, "LARGE_ARRAY_BYTES", 64)
    monkeypatch.setattr(hdf5, "COPY_BUFFER_BYTES", 256)


def tree_with(value, name="big"):
    root = Group(nx_class="NXroot")
    entry = Group(nx_class="NXentry")
    entry.children[name] = Field(value=value)
    root.children["entry"] = entry
    return root


# --- the property ---------------------------------------------------------


def test_a_large_array_is_never_materialised(tmp_path, tiny_threshold):
    """If this fails, the ceiling is back."""
    lazy = RefusesToMaterialise((16, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")

    with h5py.File(tmp_path / "out.nxs") as f:
        assert f["entry/big"].shape == (16, 8, 8)
        assert (f["entry/big"][...] == 7).all()


def test_it_is_copied_in_more_than_one_block(tmp_path, tiny_threshold):
    """Otherwise "streaming" is one big read wearing a disguise."""
    lazy = RefusesToMaterialise((16, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")
    assert len(lazy.reads) > 1, f"read in one go: {lazy.reads}"


def test_every_element_is_copied_exactly_once(tmp_path, tiny_threshold):
    """Block boundaries that overlap would corrupt; ones that skip would
    truncate. Both produce a plausible-looking file."""
    lazy = RefusesToMaterialise((16, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")

    covered = []
    for start, stop in lazy.reads:
        covered.extend(range(start, stop))
    assert covered == list(range(16))


def test_a_leading_axis_that_does_not_divide_evenly(tmp_path, tiny_threshold):
    """17 rows into blocks of 4 leaves a short last block."""
    lazy = RefusesToMaterialise((17, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")
    with h5py.File(tmp_path / "out.nxs") as f:
        assert f["entry/big"].shape == (17, 8, 8)
        assert (f["entry/big"][...] == 7).all()


def test_a_single_row_larger_than_the_buffer_still_progresses(tmp_path, monkeypatch):
    """A 4-D scan row can exceed the buffer on its own. Refusing to make
    progress would be worse than one large block."""
    monkeypatch.setattr(hdf5, "LARGE_ARRAY_BYTES", 8)
    monkeypatch.setattr(hdf5, "COPY_BUFFER_BYTES", 1)   # smaller than one row
    lazy = RefusesToMaterialise((4, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")
    assert lazy.reads == [(0, 1), (1, 2), (2, 3), (3, 4)]


# --- what does NOT change -------------------------------------------------


def test_a_small_array_takes_the_ordinary_path(tmp_path):
    """Below the threshold nothing is chunked or compressed, so existing files
    stay byte-comparable with what earlier nimbus produced."""
    hdf5.write_nxs(tree_with(np.arange(12, dtype="uint16")), tmp_path / "s.nxs")
    with h5py.File(tmp_path / "s.nxs") as f:
        assert f["entry/big"].compression is None
        assert f["entry/big"].chunks is None


def test_a_large_array_is_compressed(tmp_path, tiny_threshold):
    lazy = RefusesToMaterialise((16, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")
    with h5py.File(tmp_path / "out.nxs") as f:
        assert f["entry/big"].compression == "gzip"


def test_gzip_needs_no_plugin_to_read():
    """The reason for gzip over blosc/zstd. An archive that needs hdf5plugin
    installed is a weaker archival artifact, which is the whole reason HDF5 is
    the permanent form and the Zarr store is not."""
    import h5py as _h5

    assert "gzip" in _h5.filters.encode


def test_source_chunking_is_mirrored(tmp_path, tiny_threshold):
    """The sink chose chunks per modality so that packaging is a copy rather
    than a full rechunk. Re-deciding here would undo that."""
    lazy = RefusesToMaterialise((16, 8, 8), chunks=(1, 8, 8))
    hdf5.write_nxs(tree_with(lazy), tmp_path / "out.nxs")
    with h5py.File(tmp_path / "out.nxs") as f:
        assert f["entry/big"].chunks == (1, 8, 8)


def test_attributes_survive_the_streaming_path(tmp_path, tiny_threshold):
    """Including the uint32 dtype of @AXISNAME_indices, which the Zarr round
    trip has already silently broken once."""
    root = Group(nx_class="NXroot")
    entry = Group(nx_class="NXentry")
    entry.children["big"] = Field(
        value=RefusesToMaterialise((16, 8, 8)),
        units="m",
        attrs={"AXISNAME_indices": 1},
    )
    root.children["entry"] = entry
    hdf5.write_nxs(root, tmp_path / "out.nxs")

    with h5py.File(tmp_path / "out.nxs") as f:
        dataset = f["entry/big"]
        assert dataset.attrs["units"] == "m"
        assert dataset.attrs["AXISNAME_indices"].dtype == np.uint32


# --- the partial file -----------------------------------------------------


def test_a_failed_write_leaves_nothing_under_the_real_name(tmp_path):
    """A partially written HDF5 file can be unreadable in its entirety, so one
    sitting under the archive's own name is worse than no file at all."""
    class Explodes(RefusesToMaterialise):
        def __getitem__(self, key):
            raise RuntimeError("disk full")

    target = tmp_path / "out.nxs"
    with pytest.raises(RuntimeError, match="disk full"):
        hdf5.write_nxs(tree_with(Explodes((16, 8, 8))), target)

    assert not target.exists()
    assert not list(tmp_path.glob("*.partial"))


def test_an_interrupted_write_leaves_nothing_either(tmp_path):
    """KeyboardInterrupt during a multi-minute copy is the likeliest
    interruption there is, and it is not an Exception."""
    class Interrupted(RefusesToMaterialise):
        def __getitem__(self, key):
            raise KeyboardInterrupt

    target = tmp_path / "out.nxs"
    with pytest.raises(KeyboardInterrupt):
        hdf5.write_nxs(tree_with(Interrupted((16, 8, 8))), target)

    assert not target.exists()
    assert not list(tmp_path.glob("*.partial"))


def test_an_existing_archive_survives_a_failed_repackage(tmp_path):
    """Repackaging after a schema fix must not destroy the good file it was
    meant to replace."""
    class Explodes(RefusesToMaterialise):
        def __getitem__(self, key):
            raise RuntimeError("disk full")

    target = tmp_path / "out.nxs"
    hdf5.write_nxs(tree_with(np.arange(4, dtype="uint16")), target)
    before = target.read_bytes()

    with pytest.raises(RuntimeError):
        hdf5.write_nxs(tree_with(Explodes((16, 8, 8))), target)

    assert target.read_bytes() == before


# --- the catalog record, which the lazy tree exposed ----------------------
#
# `extras_from_tree` includes small arrays (a stage position is three floats)
# and skips large ones. The two ways of building a tree disagreed about what a
# small array IS: `build_nxem_tree` gives a Python list, `read_store` gave a
# numpy array before this change and a Zarr handle after it. So the same run
# produced a different catalog record depending on which path deposited it —
# latent before, and about to become `<Array file://... shape=(3,)>` as the
# recorded value of the stage position.


def test_a_small_array_is_recorded_as_plain_data():
    from nimbus.catalog.record import extras_from_tree

    tree = Group(nx_class="NXroot")
    entry = Group(nx_class="NXentry")
    entry.children["position"] = Field(value=LazyButReadable((3,), "float64"))
    tree.children["entry"] = entry

    value = extras_from_tree(tree)["entry.position"]["value"]
    assert isinstance(value, list), f"a catalog record holds data, not {value!r}"
    assert value == [7.0, 7.0, 7.0]


def test_the_record_is_json_serialisable():
    """It is sent to the catalog as JSON. An object that only survives
    `default=str` is deposited as its own repr."""
    import json

    from nimbus.catalog.record import extras_from_tree

    tree = Group(nx_class="NXroot")
    entry = Group(nx_class="NXentry")
    entry.children["position"] = Field(value=LazyButReadable((3,), "float64"))
    tree.children["entry"] = entry

    json.dumps(extras_from_tree(tree))     # no default= hook


def test_a_large_array_is_still_kept_out_of_the_record():
    """And is never materialised to decide that — the refusing fake proves it.

    `_is_bulk` used `getattr(value, "size", 0)`, defaulting to ZERO, which reads
    as "tiny": an array-like without a `.size` was declared small and read into
    the record. numpy and Zarr both have it, so nothing hit it.
    """
    from nimbus.catalog.record import extras_from_tree

    tree = Group(nx_class="NXroot")
    entry = Group(nx_class="NXentry")
    entry.children["frame"] = Field(value=RefusesToMaterialise((64, 64)))
    tree.children["entry"] = entry

    assert "entry.frame" not in extras_from_tree(tree)


# --- end to end, through a real store -------------------------------------


def test_streaming_and_eager_produce_the_same_values(tmp_path, monkeypatch):
    """The same store, packaged both ways, byte for byte.

    Everything above uses a fake. This is the one that says the fake resembles
    a Zarr array closely enough for the rest to mean anything.
    """
    pytest.importorskip("zarr")

    from nimbus.metadata.sample import StaticSampleSource
    from nimbus.metadata.snapshot import acquisition_snapshot
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.nxem import build_nxem_tree, package, write_zarr

    monkeypatch.setenv("NIMBUS_MATERIALS_FILE", str(tmp_path / "m.txt"))
    (tmp_path / "m.txt").write_text("au: Au\n")

    microscope = MockMicroscope()
    source = StaticSampleSource({"fkf-au-20260903-01": {
        "atom_types": ["Au"],
        "preparation_date": "2026-09-03T00:00:00+00:00",
    }})
    snapshot = acquisition_snapshot(
        microscope, sample_id="fkf-au-20260903-01", sample_source=source
    )
    frame = microscope.acquire_haadf(dwell=1e-5, shape=(64, 64))
    write_zarr(build_nxem_tree(snapshot, haadf=frame), tmp_path / "s.zarr")

    eager = package(tmp_path / "s.zarr", tmp_path / "eager.nxs")

    monkeypatch.setattr(hdf5, "LARGE_ARRAY_BYTES", 1024)
    monkeypatch.setattr(hdf5, "COPY_BUFFER_BYTES", 4096)
    streamed = package(tmp_path / "s.zarr", tmp_path / "streamed.nxs")

    path = "entry/measurement/event/image/image_2d/real"
    with h5py.File(eager) as a, h5py.File(streamed) as b:
        assert np.array_equal(a[path][...], b[path][...])
        assert np.array_equal(b[path][...], frame.image)
        assert a[path].compression is None
        assert b[path].compression == "gzip"


def test_packaging_is_still_idempotent(tmp_path, monkeypatch):
    """A schema fix is applied by repackaging, not by re-acquiring, so the
    same store must keep producing the same file."""
    pytest.importorskip("zarr")

    from nimbus.metadata.snapshot import acquisition_snapshot
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.nxem import build_nxem_tree, package, write_zarr

    monkeypatch.setenv("NIMBUS_MATERIALS_FILE", str(tmp_path / "m.txt"))
    (tmp_path / "m.txt").write_text("au: Au\n")

    microscope = MockMicroscope()
    snapshot = acquisition_snapshot(microscope, sample_id="fkf-au-20260903-01")
    frame = microscope.acquire_haadf(dwell=1e-5, shape=(32, 32))
    write_zarr(build_nxem_tree(snapshot, haadf=frame), tmp_path / "s.zarr")

    monkeypatch.setattr(hdf5, "LARGE_ARRAY_BYTES", 1024)
    first = package(tmp_path / "s.zarr", tmp_path / "a.nxs")
    second = package(tmp_path / "s.zarr", tmp_path / "a.nxs")   # same target

    assert first == second
    path = "entry/measurement/event/image/image_2d/real"
    with h5py.File(first) as f:
        assert np.array_equal(f[path][...], frame.image)


# --- chunking is what makes streaming possible ----------------------------
#
# Measured 2026-09-04. `_chunks_for` gave fine chunks only to 4-D arrays;
# everything else got `chunks = shape`, ONE chunk covering the whole array. So
# packaging a 1.05 GB EDS cube peaked at 2.17 GB — twice the array — because
# zarr must decompress the entire chunk to serve any slice of it. The same
# writer packaged a 21 GB 4-D array at 0.31 GB.
#
# That mattered more than the 4-D case: nimbus cannot acquire 4-D data at all,
# while a 128x128 EDS map at 4000 channels is 262 MB and both vendors acquire
# one today. The only large array reachable in practice was the one the
# chunking rule made unstreamable.
#
# After chunking per scan row: 0.54 GB peak, and 36 s instead of 210 s.


def test_a_spectrum_image_is_chunked_per_scan_row():
    from nimbus.nxem.zarr_store import _chunks_for

    assert _chunks_for((256, 256, 4000)) == (1, 256, 4000)


def test_a_spectrum_image_chunk_is_a_small_fraction_of_the_cube():
    """The property that matters, stated independently of the shape rule: a
    chunk the size of the array makes streaming impossible however carefully
    the writer asks for blocks."""
    from nimbus.nxem.zarr_store import _chunks_for

    for shape in [(64, 64, 4000), (128, 128, 4000), (256, 256, 4000)]:
        chunk = int(np.prod(_chunks_for(shape)))
        assert chunk / int(np.prod(shape)) < 0.05, shape


def test_a_frame_and_a_spectrum_are_still_written_whole():
    """Unchanged. One chunk is right when the array IS the unit of
    acquisition — an append stays chunk-aligned."""
    from nimbus.nxem.zarr_store import _chunks_for

    assert _chunks_for((512, 512)) == (512, 512)
    assert _chunks_for((4000,)) == (4000,)


def test_a_diffraction_stack_is_still_one_frame_per_position():
    from nimbus.nxem.zarr_store import _chunks_for

    assert _chunks_for((200, 200, 512, 512)) == (1, 1, 512, 512)


def test_an_eds_cube_round_trips_through_the_streaming_path(tmp_path, monkeypatch):
    """End to end on the shape that is actually reachable today."""
    pytest.importorskip("zarr")
    import zarr

    from nimbus.nxem import package
    from nimbus.nxem.zarr_store import _chunks_for

    shape = (8, 8, 512)
    root = zarr.open_group(str(tmp_path / "c.zarr"), mode="w")
    group = (root.require_group("entry").require_group("measurement")
             .require_group("event").require_group("eds")
             .require_group("spectrum_2d"))
    group.attrs["NX_class"] = "NXdata"
    array = group.require_array(
        "intensity", shape=shape, dtype="float32", chunks=_chunks_for(shape)
    )
    data = np.arange(int(np.prod(shape)), dtype="float32").reshape(shape)
    array[:] = data

    monkeypatch.setattr(hdf5, "LARGE_ARRAY_BYTES", 1024)
    monkeypatch.setattr(hdf5, "COPY_BUFFER_BYTES", 8192)
    out = package(tmp_path / "c.zarr", tmp_path / "c.nxs")

    with h5py.File(out) as f:
        stored = f["entry/measurement/event/eds/spectrum_2d/intensity"]
        assert np.array_equal(stored[...], data)
        assert stored.chunks == (1, 8, 512), "HDF5 mirrors the source chunking"
