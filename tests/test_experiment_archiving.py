"""Every experiment archives, not just the one written last.

Four of five archived **nothing** until 2026-08-19: their ``sink`` defaulted to
``None``, so calling them produced objects in memory and no NXem at all. The
FAIR loop — the package's whole claim — existed for ``single_frame`` alone.

These assert the property per experiment rather than trusting that a shared
helper is used, because "it imports ``archived_run``" is not the same as "a run
produces an archive with the frame in it". The distinction is exactly the one
that let a sink write metadata and no data for months.
"""

from __future__ import annotations

import json
import math
import warnings

import numpy as np
import pytest

from nimbus.experiments.eds_map import run_eds_map
from nimbus.experiments.multi_modal_particle import run_particle_loop
from nimbus.experiments.point_eds import run_point_eds
from nimbus.experiments.single_frame import run_single_frame
from nimbus.experiments.tomography import run_tilt_series, run_tracked_tilt_series
from nimbus.microscopes.mock import MockMicroscope
from nimbus.runs.storage import ARCHIVE_NAME, MANIFEST_NAME, STORE_NAME

pytest.importorskip("zarr", reason="the working store needs zarr>=3")
pytest.importorskip("h5py")

SAMPLE = "fkf-au-20260819-01"


def _mock():
    return MockMicroscope(rng=np.random.default_rng(0))


#: One call per experiment, kept minimal. Each returns a callable taking the
#: microscope and any extra kwargs, so the shared assertions below can drive
#: all of them without knowing their signatures.
EXPERIMENTS = {
    "single_frame": lambda mic, **kw: run_single_frame(
        mic, sample_id=SAMPLE, shape=(32, 32), **kw
    ),
    "point_eds": lambda mic, **kw: run_point_eds(
        mic, sample_id=SAMPLE, beam_position_m=(0.0, 0.0), shape=(32, 32), **kw, eds_dwell=1.0),
    "eds_map": lambda mic, **kw: run_eds_map(
        mic, sample_id=SAMPLE, scan_shape=(2, 2), haadf_shape=(32, 32), **kw, eds_dwell=1.0),
    "particle_loop": lambda mic, **kw: run_particle_loop(
        mic, sample_id=SAMPLE, shape=(32, 32), **kw, eds_dwell=1.0),
    "tilt_series": lambda mic, **kw: run_tilt_series(
        mic,
        sample_id=SAMPLE,
        tilt_steps_radians=[math.radians(a) for a in (-2, 0, 2)],
        shape=(32, 32),
        **kw
    ),
    "tracked_tilt_series": lambda mic, **kw: run_tracked_tilt_series(
        mic,
        sample_id=SAMPLE,
        tilt_steps_rad=[math.radians(a) for a in (-2, 0, 2)],
        shape=(32, 32),
        autofocus=False,
        use_live_scan=False,
        settle_seconds=0.0,
        **kw
    ),
}


def _only_run(root):
    runs = list((root / SAMPLE).iterdir())
    assert len(runs) == 1, f"expected one run directory, found {[r.name for r in runs]}"
    return runs[0]


# --- the property that was missing ---------------------------------------


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_every_experiment_archives_without_being_asked(name, tmp_path):
    """No sink, no save_dir, no flags — just a run and a data root."""
    EXPERIMENTS[name](_mock(), data_root=tmp_path)

    run = _only_run(tmp_path)
    assert (run / STORE_NAME).is_dir(), f"{name} wrote no working store"
    assert (run / ARCHIVE_NAME).is_file(), f"{name} wrote no .nxs"
    assert (run / MANIFEST_NAME).is_file(), f"{name} wrote no manifest"


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_the_archive_actually_holds_image_data(name, tmp_path):
    """**The defect this package shipped**: metadata and no data.

    An experiment wrote one payload key and the sink read another, so runs
    archived nothing and the ``.nxs`` still validated, because NXem requires no
    modality. Asserting the file exists would not have caught it.
    """
    import h5py

    EXPERIMENTS[name](_mock(), data_root=tmp_path)
    run = _only_run(tmp_path)

    frames = []

    def collect(_name, obj):
        # Materialise here: an h5py Dataset handle is invalid once the file
        # closes, so appending the object and reading it later fails with
        # "Invalid dataset identifier".
        if isinstance(obj, h5py.Dataset) and len(getattr(obj, "shape", ())) >= 2:
            frames.append(obj[...])

    with h5py.File(run / ARCHIVE_NAME, "r") as handle:
        handle.visititems(collect)

    assert frames, f"{name} archived no image data at all"
    assert any(f.size > 1 for f in frames)


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_the_manifest_names_its_experiment_and_completion(name, tmp_path):
    """So a catalog sweep can enumerate runs without opening HDF5."""
    EXPERIMENTS[name](_mock(), data_root=tmp_path)
    manifest = json.loads((_only_run(tmp_path) / MANIFEST_NAME).read_text())

    assert manifest["experiment"] == name
    assert manifest["sample_id"] == SAMPLE
    assert manifest["complete"] is True
    assert manifest["files"]["archive"] == ARCHIVE_NAME


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_an_unset_data_root_stops_the_run(name, tmp_path, monkeypatch):
    """Refused at the start, not after an hour of acquisition.

    A wrong microscope address fails immediately; a wrong or absent data root
    *succeeds* and is discovered when somebody cannot find their data. That
    asymmetry is why this refuses rather than falling back.
    """
    from nimbus.runs.storage import DATA_ROOT_ENV_VAR

    monkeypatch.delenv(DATA_ROOT_ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=DATA_ROOT_ENV_VAR):
        EXPERIMENTS[name](_mock())


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_a_supplied_sink_takes_over_completely(name, tmp_path):
    """Two copies of one acquisition in different places is worse than one."""
    from nimbus.nxem.sink import ZarrSink

    elsewhere = tmp_path / "mine.zarr"
    unused = tmp_path / "unused"
    EXPERIMENTS[name](_mock(), sink=ZarrSink(elsewhere), data_root=unused)

    assert elsewhere.is_dir(), f"{name} ignored the supplied sink"
    assert not unused.exists(), f"{name} wrote to the data root as well"


# --- the deprecated path -------------------------------------------------


@pytest.mark.parametrize(
    # single_frame never had it; tracked_tilt_series never grew one
    "name", sorted(set(EXPERIMENTS) - {"single_frame", "tracked_tilt_series"})
)
def test_save_dir_still_works_but_warns(name, tmp_path):
    """Kept working, because something outside this repo may depend on it.

    The warning names what replaced it. A quantem .zip carries no sample
    identity, no conventions block and no per-event instrument state, so it
    cannot be deposited in a catalog or opened by a NeXus tool.

    Skipped where quantem cannot be imported — it is an optional extra and its
    dependency chain does not always survive a NumPy 2 environment. The
    warning itself is covered unconditionally below, so the deprecation is
    tested even where the legacy path cannot run.
    """
    pytest.importorskip("quantem", reason="save_dir writes a quantem archive")

    with pytest.warns(DeprecationWarning, match="save_dir is deprecated"):
        EXPERIMENTS[name](
            _mock(), data_root=tmp_path / "data", save_dir=str(tmp_path / "legacy")
        )

    # Both outputs exist: the deprecation does not remove the old behaviour.
    assert (tmp_path / "legacy").is_dir()
    assert (tmp_path / "data" / SAMPLE).is_dir()


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_no_warning_when_save_dir_is_not_used(name, tmp_path):
    """The common path must stay quiet, or the warning trains people to ignore it."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        EXPERIMENTS[name](_mock(), data_root=tmp_path)


# --- multi-event experiments ---------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("tilt_series", 3),
        ("tracked_tilt_series", 3),
        ("single_frame", 1),
        ("point_eds", 1),
        ("eds_map", 1),
    ],
)
def test_events_are_one_per_step(name, expected, tmp_path):
    """A series writes one event per angle into a single archive.

    ``single_frame`` only ever wrote event zero, which is why the archiving
    logic had to be extracted before the others could use it.
    """
    import zarr

    EXPERIMENTS[name](_mock(), data_root=tmp_path)
    root = zarr.open_group(str(_only_run(tmp_path) / STORE_NAME), mode="r")
    events = [
        k for k in root["entry/measurement"].group_keys() if k.startswith("event_")
    ]

    assert len(events) == expected
    # Zero-padded, so lexical order is acquisition order — unpadded, step 10
    # would sort before step 2 and a resumed run would misread its last step.
    assert sorted(events) == sorted(events, key=lambda k: int(k.split("_")[1]))


def test_the_deprecation_warning_names_its_replacement():
    """Covered directly, so it holds even where quantem cannot be imported.

    A deprecation that does not say what to do instead is just noise.
    """
    from nimbus.runs.storage import warn_save_dir_deprecated

    with pytest.warns(DeprecationWarning) as caught:
        warn_save_dir_deprecated("point_eds")

    message = str(caught[0].message)
    assert "point_eds" in message
    assert "NIMBUS_DATA_ROOT" in message and "NXem" in message
    assert "data_root=" in message, "must name the replacement, not just the removal"


# --- what the archive must be able to identify ---------------------------
#
# Both found on 2026-08-19, both shipped: the manifest read a field only
# single_frame set, and three experiments opened their sink before taking a
# snapshot so the static half of the NXem tree was built from nothing.


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_the_archive_knows_which_sample_it_came_from(name, tmp_path):
    """``entry/sample/identifier_sample``, in the file itself.

    Three of five wrote it nowhere: they passed no snapshot to ``run_context``,
    so the entry was built from ``{}``. The frames were real and the file
    validated — NXem requires no sample identifier — but nothing could tie the
    archive to the sample it came from, which is the whole basis of depositing
    it in a catalog.
    """
    import h5py

    EXPERIMENTS[name](_mock(), data_root=tmp_path)

    with h5py.File(_only_run(tmp_path) / ARCHIVE_NAME, "r") as handle:
        assert "entry/sample/identifier_sample" in handle, (
            f"{name} archived a frame that names no sample"
        )
        stored = handle["entry/sample/identifier_sample"][()]
        assert (stored.decode() if isinstance(stored, bytes) else stored) == SAMPLE
        assert "entry/start_time" in handle, f"{name} archived no start time"


@pytest.mark.parametrize("name", sorted(EXPERIMENTS))
def test_the_manifest_identifies_the_instrument(name, tmp_path):
    """Null vendor and model read as "an instrument nobody identified".

    ``write_manifest`` took these from a field each experiment had to remember
    to assign, and only one did. It now derives them from what the sink wrote,
    so forgetting is no longer possible.
    """
    EXPERIMENTS[name](_mock(), data_root=tmp_path)
    manifest = json.loads((_only_run(tmp_path) / MANIFEST_NAME).read_text())

    assert manifest["instrument_model"] == "mock"
    assert manifest["vendor"], f"{name} archived under no vendor conventions"
    assert manifest["started_utc"], "a run with no start time cannot be ordered"
