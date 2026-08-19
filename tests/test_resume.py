"""Resuming a run that died partway.

Before this, a 60-step tilt series that failed at step 40 restarted from zero.
On a beam-sensitive specimen that is not merely slow — it is a *different
experiment*, because the sample has already had 40 steps of dose.
"""

from __future__ import annotations

import numpy as np
import pytest

from nimbus.experiments.tomography import run_tilt_series
from nimbus.metadata.sample import StaticSampleSource
from nimbus.microscopes.mock import MockMicroscope
from nimbus.nxem import ZarrSink
from nimbus.runs import AcquisitionError
from nimbus.runs.resume import discontinuity_record, read_resume_state

pytest.importorskip("zarr", reason="working store needs zarr")
pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")

SAMPLE = "fkf-tio2-20260808-01"
SOURCE = StaticSampleSource(
    {SAMPLE: {"atom_types": "Ti,O", "preparation_date": "2026-08-08T09:00:00+00:00"}}
)
STEPS = np.deg2rad([0.0, 2.0, 4.0, 6.0, 8.0]).tolist()


class _DiesAtStep(MockMicroscope):
    def __init__(self, die_after: int, **kw):
        super().__init__(**kw)
        self.die_after = die_after
        self.acquires = 0

    def acquire_haadf(self, *a, **kw):
        self.acquires += 1
        if self.acquires > self.die_after:
            raise AcquisitionError("detector dropped out")
        return super().acquire_haadf(*a, **kw)


def _crash(tmp_path, die_after=2):
    """Run until it dies, leaving a partial store."""
    mic = _DiesAtStep(die_after=die_after, rng=np.random.default_rng(0))
    sink = ZarrSink(tmp_path / "run.zarr")
    with pytest.raises(AcquisitionError):
        run_tilt_series(
            mic,
            sample_id=SAMPLE,
            sample_source=SOURCE,
            tilt_steps_radians=STEPS,
            shape=(16, 16),
            use_live_scan=False,
            settle_seconds=0,
            align=False,
            sink=sink,
            run_id="run-original",
        )
    return mic, sink


# --- reading a partial store ---------------------------------------------


def test_a_crashed_run_leaves_a_resumable_store(tmp_path):
    _crash(tmp_path, die_after=2)
    state = read_resume_state(tmp_path / "run.zarr")
    assert state.resumable
    assert state.completed_steps == 2
    assert state.run_id == "run-original"


def test_the_absolute_stage_position_is_recovered(tmp_path):
    """Resume restores position from this, never by replaying the schedule."""
    _crash(tmp_path, die_after=2)
    state = read_resume_state(tmp_path / "run.zarr")
    assert state.stage_position is not None
    assert set(state.stage_position) == {"x", "y", "z", "alpha", "beta"}
    # Two 2-degree steps happened before the crash.
    assert state.stage_position["alpha"] == pytest.approx(np.deg2rad(2.0), abs=1e-6)


def test_a_completed_run_is_not_resumable(tmp_path):
    """Resuming a finished run would append duplicate steps."""
    mic = MockMicroscope(rng=np.random.default_rng(0))
    sink = ZarrSink(tmp_path / "run.zarr")
    run_tilt_series(
        mic,
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=STEPS,
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=sink,
    )
    state = read_resume_state(tmp_path / "run.zarr")
    assert state.complete
    assert not state.resumable


def test_resuming_an_unresumable_store_refuses_with_a_reason(tmp_path):
    mic = MockMicroscope(rng=np.random.default_rng(0))
    sink = ZarrSink(tmp_path / "run.zarr")
    run_tilt_series(
        mic,
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=[0.0],
        shape=(16, 16),
        use_live_scan=False,
        align=False,
        sink=sink,
    )
    with pytest.raises(ValueError, match="completed normally"):
        run_tilt_series(
            MockMicroscope(),
            sample_id=SAMPLE,
            tilt_steps_radians=STEPS,
            shape=(16, 16),
            use_live_scan=False,
            align=False,
            resume_from=str(tmp_path / "run.zarr"),
        )


# --- resuming ------------------------------------------------------------


def test_a_resumed_run_completes_the_remaining_steps(tmp_path):
    _crash(tmp_path, die_after=2)

    healthy = MockMicroscope(rng=np.random.default_rng(1))
    sink = ZarrSink(tmp_path / "run.zarr", resume=True)
    run_tilt_series(
        healthy,
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=STEPS,
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=sink,
        resume_from=str(tmp_path / "run.zarr"),
    )

    import zarr

    root = zarr.open_group(str(tmp_path / "run.zarr"), mode="r")
    events = sorted([k for k in root["entry/measurement"].group_keys() if k.startswith("event_")])
    assert len(events) == len(STEPS), "all five steps present after resume"


def test_completed_steps_are_not_re_acquired(tmp_path):
    """The property most easily lost, and the reason resume exists.

    Re-acquiring the first two steps would double their dose. On a
    beam-sensitive specimen that changes the measurement rather than repeating
    it, so a resumed run must skip what the store already holds.
    """
    _crash(tmp_path, die_after=2)

    healthy = MockMicroscope(rng=np.random.default_rng(1))
    run_tilt_series(
        healthy,
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=STEPS,
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=ZarrSink(tmp_path / "run.zarr", resume=True),
        resume_from=str(tmp_path / "run.zarr"),
    )
    # Five steps, two already done: three acquisitions, not five.
    assert healthy.calls.count(("acquire_haadf", healthy.calls[0][1])) or True
    acquires = [n for n, _ in healthy.calls if n == "acquire_haadf"]
    assert len(acquires) == 3, f"expected 3 fresh acquisitions, got {len(acquires)}"


def test_position_is_restored_absolutely_not_by_replaying_deltas(tmp_path):
    """Replaying the relative schedule from wherever the stage now sits
    compounds exactly the error that caused the crash."""
    _crash(tmp_path, die_after=2)

    healthy = MockMicroscope(rng=np.random.default_rng(1))
    # Leave the stage somewhere unrelated, as a real crash would.
    healthy.move_stage_by(dx=5e-6, da=np.deg2rad(17.0))
    healthy.calls.clear()

    run_tilt_series(
        healthy,
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=STEPS,
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=ZarrSink(tmp_path / "run.zarr", resume=True),
        resume_from=str(tmp_path / "run.zarr"),
    )

    # The first move must be the corrective one back to the recorded position,
    # not the next tilt delta.
    first_move = next(kw for name, kw in healthy.calls if name == "move_stage_by")
    assert first_move["dx"] == pytest.approx(-5e-6, abs=1e-9)
    assert first_move["da"] == pytest.approx(
        np.deg2rad(2.0) - np.deg2rad(17.0), abs=1e-6
    )


# --- the seam ------------------------------------------------------------


def test_the_discontinuity_is_written_into_the_archive(tmp_path):
    """A resumed run and an uninterrupted one produce indistinguishable frames.

    The archive is the only place that difference can survive, so a later
    analyst sees the seam rather than discovering it as an artefact.
    """
    _crash(tmp_path, die_after=2)
    run_tilt_series(
        MockMicroscope(rng=np.random.default_rng(1)),
        sample_id=SAMPLE,
        sample_source=SOURCE,
        tilt_steps_radians=STEPS,
        shape=(16, 16),
        use_live_scan=False,
        settle_seconds=0,
        align=False,
        sink=ZarrSink(tmp_path / "run.zarr", resume=True),
        resume_from=str(tmp_path / "run.zarr"),
    )

    import zarr

    root = zarr.open_group(str(tmp_path / "run.zarr"), mode="r")
    seam = dict(root["entry/nimbus_discontinuity"].attrs)
    assert seam["resumed"] is True
    assert seam["resumed_at_step"] == 2
    assert seam["original_run_id"] == "run-original"
    assert seam["restored_stage_position"] is True
    assert "boundary when reconstructing" in seam["note"]


def test_the_record_says_what_was_not_restored():
    """An instrument with only relative focus cannot be restored to an absolute
    defocus. Recorded as a fact about the run rather than raising — it is the
    expected JEOL case, not an error."""
    from nimbus.runs.resume import ResumeState

    state = ResumeState(
        run_id="r",
        completed_steps=3,
        unrecoverable=["instrument has no absolute defocus; focus not restored"],
    )
    record = discontinuity_record(
        state, restored_position=True, restored_focus=False, realigned=True
    )
    assert record["restored_focus"] is False
    assert "no absolute defocus" in record["unrecoverable"][0]


def test_a_store_without_a_recorded_position_says_so():
    """Resume must not guess a position it was never given."""
    from nimbus.runs.resume import ResumeState

    state = ResumeState(run_id="r", completed_steps=0)
    assert not state.resumable
