"""Replaying an on-scope capture into a real archive.

The importer is the half of tomorrow's acquisition that runs here, and its
whole purpose is to not be debugged during beam time. So it is exercised
against a **synthetic capture built to the same contract** the on-scope check
writes — same keys, same vendor units — before it ever meets a real one.

The values below are the ones the F200 actually reported on 2026-08-11 and
2026-08-13 (gun type 3, 119.8 uA emission, 200 kV, 50 000x, STEM/MAG), so the
code meets realistic magnitudes rather than round numbers that hide unit
errors.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from nimbus.tools.import_capture import (
    CaptureError,
    import_capture,
    load_capture,
    replay_transport,
)

pytest.importorskip("zarr", reason="the working store needs zarr>=3")

#: A capture as ``test_98_capture_for_offline_archiving`` writes it.
#: Vendor units throughout — this is the server's wire contract, not nimbus's.
CAPTURE = {
    "captured_at": "2026-08-16T11:04:33+02:00",
    "note": "replies as the nimbus JEOL server would send them (vendor units)",
    "identify": {"model": "f200", "gun_type": 3, "offline": False},
    "get_instrument_state": {
        "magnification": 50000.0,
        "probe": 3,
        "high_tension": 200000.0,
        "imaging_mode": "STEM",
        "function_mode": "MAG",
        "camera_length_nm": 200000000.0,  # 200 mm
        "rotation_deg": 0.0,
        "defocus_raw": 0,
        "emission_current_ua": 119.8,
        "detector_gain": 12,
        "detector_offset": 8,
        "_unavailable": {
            "semi_convergence_angle": "not exposed by PyJEM",
            "eds_dead_time": "no EDS acquisition running",
        },
    },
    "stage": [49000.0, -12000.0, 3000.0, 0.5, -0.25],
    "screen_position": 2,  # 90 deg — screen up
    "haadf": {
        "array_file": "capture_haadf.npy",
        "shape": [512, 512],
        "dtype": "<i2",
        "pixel_size_m": 7.8125e-09,
        "detector": "HAADF",
    },
}

SAMPLE_ID = "fkf-test-20260816-01"


def _write_capture(tmp_path: Path, capture=None, image=None) -> Path:
    capture = CAPTURE if capture is None else capture
    path = tmp_path / "nimbus_onscope_capture.json"
    path.write_text(json.dumps(capture), encoding="utf-8")
    if capture.get("haadf") is not None:
        if image is None:
            rng = np.random.default_rng(0)
            shape = tuple(capture["haadf"]["shape"])
            image = rng.integers(-2000, 2000, size=shape, dtype=np.int16)
        np.save(tmp_path / capture["haadf"]["array_file"], image)
    return path


# --- the end-to-end path -------------------------------------------------


def test_a_capture_becomes_a_real_archive(tmp_path):
    """The whole point: capture in, validated-shape .nxs out."""
    capture_path = _write_capture(tmp_path)

    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )

    assert result["nxs"].exists(), "no .nxs was written"
    assert result["store"].exists(), "no working store was written"
    assert result["had_frame"]


def test_the_archive_actually_contains_the_frame(tmp_path):
    """Not just written — *populated*.

    This is the exact defect that made every real run archive nothing: the
    experiment sent one key and the sink read another, so the store filled with
    metadata and no data, and the ``.nxs`` still validated because NXem
    requires no modality. Checking the file exists would not have caught it.
    Checking an array is in it does.
    """
    import h5py

    rng = np.random.default_rng(7)
    image = rng.integers(-2000, 2000, size=(512, 512), dtype=np.int16)
    capture_path = _write_capture(tmp_path, image=image)

    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )

    found = {}

    def collect(name, obj):
        if isinstance(obj, h5py.Dataset) and getattr(obj, "shape", None):
            if len(obj.shape) == 2:
                found[name] = obj[...]

    with h5py.File(result["nxs"], "r") as handle:
        handle.visititems(collect)
        assert found, "the .nxs holds no 2D image dataset — the frame was lost"
        path, stored = next(iter(found.items()))

    assert "image" in path, f"the frame landed somewhere unexpected: {path}"
    assert stored.shape == (512, 512)
    np.testing.assert_array_equal(stored, image)


def test_the_recorded_instrument_state_reaches_the_snapshot(tmp_path):
    """Vendor units in, nimbus units out — through the real client conversion.

    Camera length 200 mm arrives as 2e8 nm and must land as 0.2 m; emission
    current 119.8 uA must land as 1.198e-4 A. If the importer converted these
    itself the archive would differ from the one a live run produces, which
    would make the whole exercise a rehearsal of the wrong thing.
    """
    capture_path = _write_capture(tmp_path)

    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )
    snapshot = result["snapshot"]
    flat = json.dumps(snapshot, default=str)

    assert "50000" in flat, "magnification did not reach the snapshot"
    # NXem field name, not the nimbus argument name: the sample block is
    # written in the application definition's vocabulary.
    assert snapshot["sample"]["identifier_sample"] == SAMPLE_ID

    def find(node, key):
        if isinstance(node, dict):
            if key in node:
                return node[key]
            for value in node.values():
                found = find(value, key)
                if found is not None:
                    return found
        return None

    assert find(snapshot, "camera_length") == pytest.approx(0.2), "nm -> m failed"
    assert find(snapshot, "emission_current") == pytest.approx(119.8e-6), "uA -> A"
    # probe_current is the model's stated value, never derived from emission.
    assert find(snapshot, "probe_current") == pytest.approx(0.04e-9)


def test_emission_current_survives_but_is_not_called_probe_current(tmp_path):
    """The correction of 2026-08-19, asserted so it cannot regress.

    Emission current reads on this F200 (119.8 uA) and is worth recording — it
    tracks gun health. It is **not** the beam current at the specimen:
    condenser apertures, spot-size selection and the objective aperture sit in
    between, so emission exceeds probe current by orders of magnitude.

    It filled ``probe_current`` for months, in a field the schema documents as
    "with dwell time this gives dose". Nothing flagged it because 119.8 uA is a
    perfectly plausible current — a field present, correctly typed, and wrong.
    """
    capture_path = _write_capture(tmp_path)
    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )

    assert "emission_current" not in result["nulls"]

    # probe_current now carries the operator's stated 0.04 nA — four orders of
    # magnitude below emission, which is the point. It must never be derived
    # from emission, and it must never appear without its conditions.
    state = result["snapshot"]["instrument_state"]
    assert state["probe_current"] == pytest.approx(0.04e-9)
    assert state["probe_current"] != pytest.approx(119.8e-6)

    provenance = result["snapshot"]["dose"].get("probe_current_provenance") or ""
    assert "PROVISIONAL" in provenance and "40 um" in provenance, (
        "a stated value without its conditions is the mistake this replaces"
    )


def test_it_is_labelled_a_jeol_acquisition(tmp_path):
    """vendor='jeol' selects the conventions block written into the archive.

    A JEOL run labelled tfs would carry the wrong sign conventions for every
    direction field in it, and nothing downstream could detect that.
    """
    capture_path = _write_capture(tmp_path)
    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )
    assert "jeol" in json.dumps(result["snapshot"], default=str).lower()


# --- what it refuses to do -----------------------------------------------


def test_a_missing_array_file_is_named(tmp_path):
    """Both files have to travel together; say so rather than crashing."""
    capture_path = _write_capture(tmp_path)
    (tmp_path / "capture_haadf.npy").unlink()

    with pytest.raises(CaptureError, match="travel together"):
        load_capture(capture_path)


def test_a_frame_disagreeing_with_its_record_is_refused(tmp_path):
    """Refuse, do not reshape.

    A frame whose shape contradicts its own record has an unknown orientation,
    and orientation is precisely what the session set out to measure. Silently
    reshaping would produce an archive that looks fine and is wrong — the same
    failure mode as the pixel-size episode, where two numbers were compared
    without their pixel counts.
    """
    capture_path = _write_capture(tmp_path, image=np.zeros((256, 256), dtype=np.int16))

    with pytest.raises(CaptureError, match="orientation"):
        load_capture(capture_path)


def test_a_capture_with_no_frame_still_archives_its_metadata(tmp_path):
    """An acquisition that failed still produced a full instrument state.

    That state is the metadata half of the run and says *why* the frame is
    missing. Given two sessions were lost to "Select Detector is not Active!",
    refusing the whole import would discard the only record of the attempt.
    """
    capture = dict(CAPTURE, haadf=None)
    capture_path = _write_capture(tmp_path, capture=capture)

    result = import_capture(
        capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out"
    )

    assert result["nxs"].exists()
    assert not result["had_frame"]


def test_a_frame_without_a_pixel_size_is_refused(tmp_path):
    """An image with no scale is not an archive, it is a picture."""
    haadf = dict(CAPTURE["haadf"], pixel_size_m=None)
    capture = dict(CAPTURE, haadf=haadf)
    capture_path = _write_capture(tmp_path, capture=capture)

    _, image = load_capture(capture_path)
    transport = replay_transport(capture, image)

    with pytest.raises(CaptureError, match="no pixel size"):
        transport.send({"type": "acquire_haadf"})


def test_an_unknown_model_names_the_known_ones(tmp_path):
    capture = dict(CAPTURE, identify={"model": "titan", "gun_type": 3})
    capture_path = _write_capture(tmp_path, capture=capture)

    with pytest.raises(CaptureError, match="arm200f"):
        import_capture(capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out")


def test_a_gun_the_model_does_not_expect_still_refuses(tmp_path):
    """The client's own guard must survive replay.

    ``GunMismatchError`` exists because a session that believes it is on a
    different instrument writes subtly wrong metadata into every archive it
    produces. Replaying a capture must not become a way around that.
    """
    from nimbus.microscopes.jeol.base import GunMismatchError

    capture = dict(CAPTURE, identify={"model": "f200", "gun_type": 1})  # tungsten
    capture_path = _write_capture(tmp_path, capture=capture)

    with pytest.raises(GunMismatchError):
        import_capture(capture_path, sample_id=SAMPLE_ID, out_dir=tmp_path / "out")


def test_a_missing_capture_says_so(tmp_path):
    with pytest.raises(CaptureError, match="no capture at"):
        load_capture(tmp_path / "nothing.json")


# --- the contract with the on-scope check --------------------------------


def test_the_importer_and_the_onscope_check_agree_on_the_keys():
    """The two halves run on different machines and can drift apart silently.

    The checklist writes the capture on the JEOL PC; this reads it here. There
    is no shared module between them — deliberately, since the checklist must
    import nothing from nimbus — so the only thing holding the contract
    together is this test.
    """
    import ast
    import pathlib

    checklist = pathlib.Path(__file__).parent / "test_instrument_discovery.py"
    tree = ast.parse(checklist.read_text(encoding="utf-8"))

    check = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "test_98_capture_for_offline_archiving"
    )

    # Every string key the check writes into its capture dict or its state.
    written = {
        node.value
        for node in ast.walk(check)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    for key in ("identify", "get_instrument_state", "haadf", "stage", "captured_at"):
        assert key in written, f"the on-scope check no longer writes {key!r}"

    for key in ("array_file", "shape", "pixel_size_m", "detector"):
        assert key in written, f"the capture's haadf block lost {key!r}"

    # And the vendor-unit field names the client converts. Renaming one on the
    # checklist side without renaming it here yields a silently emptier archive.
    for field in (
        "camera_length_nm",
        "rotation_deg",
        "emission_current_ua",
        "defocus_raw",
    ):
        assert field in written, f"the capture no longer records {field!r}"
        assert field in CAPTURE["get_instrument_state"], (
            f"this test's synthetic capture is missing {field!r}, so it is no "
            "longer representative of what the instrument writes"
        )
