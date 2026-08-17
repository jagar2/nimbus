"""Picking a run back up where it stopped.

A 60-step tilt series that dies at step 40 currently restarts from zero, which
on a beam-sensitive specimen is not merely slow — it is a different experiment,
because the sample has already had 40 steps of dose.

**Resume is harder than restoring a coordinate**, and the difference is the
whole point of this module. Between the crash and the restart the stage has
been touched, focus has drifted, and the specimen has moved thermally. Four
things follow:

* **Restore from the recorded absolute position, never by replaying deltas.**
  The tilt schedule is a list of *relative* steps, so replaying them from
  wherever the stage now sits compounds the error that caused the crash. The
  archive records where the stage actually was; go there.
* **Re-align against the stored reference**, because "the same coordinate" and
  "the same field of view" stopped meaning the same thing at the crash.
* **Focus is vendor-dependent.** An instrument with absolute defocus can be
  restored; one with only relative knob steps cannot, and that difference has
  to be recorded rather than papered over.
* **Record the discontinuity at step k.** A later analyst must see the seam,
  not discover it as an artefact halfway through a reconstruction. This is the
  part that is easiest to skip and worst to omit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ResumeState:
    """Where a partial run stopped, and what is needed to continue it."""

    run_id: str
    #: Steps already completed. The resumed run starts at this index.
    completed_steps: int
    #: Absolute stage position at the last completed step, in nimbus units.
    stage_position: dict[str, float] | None = None
    #: Defocus at the last completed step, if the instrument reported one.
    defocus: float | None = None
    #: Whether the store was closed cleanly. A store that was never closed is
    #: the normal case for a crash; one that *was* closed finished its run.
    complete: bool = False
    #: Anything that could not be recovered, for the discontinuity record.
    unrecoverable: list[str] = field(default_factory=list)

    @property
    def resumable(self) -> bool:
        return not self.complete and self.completed_steps > 0


def read_resume_state(store_dir: str | Path) -> ResumeState:
    """Inspect a partial working store and report where it stopped.

    Reads the store rather than a separate checkpoint file on purpose: a
    checkpoint can disagree with the data, and the store is what actually
    exists. The last *written* event group is the last step that completed,
    which is the honest definition — a step interrupted mid-write left no
    group.
    """
    import zarr

    from ..nxem.sink import EVENT_PREFIX

    root = zarr.open_group(str(store_dir), mode="r")
    attrs = dict(root.attrs)

    try:
        # Filtered by prefix, not "everything under measurement": that group
        # also holds ``instrument`` and the static ``event`` template written
        # at open(). Counting those as completed steps would report a resumable
        # run as further along than it is, and resume would skip real work.
        parent = root["entry/measurement"]
        names = sorted(
            name
            for name in parent.group_keys()
            if name.startswith(EVENT_PREFIX)
        )
    except (KeyError, AttributeError):
        names = []

    state = ResumeState(
        run_id=str(attrs.get("run_id", "")),
        completed_steps=len(names),
        complete=bool(attrs.get("complete", False)),
    )

    if not names:
        state.unrecoverable.append("no completed steps in the store")
        return state

    last = parent[names[-1]]

    # Absolute stage position from the last completed step. NXmanipulator
    # stores these as `position` (x, y, z) and `rotation` (alpha, beta)
    # vectors, so they are unpacked back into named axes here.
    try:
        stage = last["instrument/stage"]
        position = list(stage["position"][...])
        state.stage_position = {
            "x": float(position[0]),
            "y": float(position[1]),
            "z": float(position[2]),
            # Scalars, so they ride as attributes in the Zarr store.
            "alpha": float(stage.attrs["_field_tilt1"]),
            "beta": float(stage.attrs["_field_tilt2"]),
        }
    except (KeyError, AttributeError, IndexError):
        state.stage_position = None

    if state.stage_position is None:
        # Without it, resume cannot restore position and must not guess:
        # replaying the tilt schedule from an unknown start compounds error.
        state.unrecoverable.append(
            "stage position not recorded in the last step; cannot restore "
            "absolute position"
        )

    try:
        optics = last["instrument/optics"]
        raw = optics.attrs.get("_field_defocus")
        state.defocus = None if raw is None else float(raw)
    except (KeyError, AttributeError):
        state.defocus = None

    if state.defocus is None:
        state.unrecoverable.append("defocus not recorded; focus cannot be restored")

    return state


def discontinuity_record(
    state: ResumeState,
    *,
    restored_position: bool,
    restored_focus: bool,
    realigned: bool,
) -> dict[str, Any]:
    """What to write into the archive at the seam.

    A resumed run and an uninterrupted one are **different measurements**, and
    nothing downstream can tell them apart from the data alone: the frames look
    the same. So the file has to say so — which step the seam is at, what was
    restored, and specifically what was not.

    ``restored_focus=False`` is expected rather than exceptional on a vendor
    with only relative focus, which is why it is recorded as a fact about the
    run instead of raising.
    """
    return {
        "resumed": True,
        "resumed_at_step": state.completed_steps,
        "original_run_id": state.run_id,
        "restored_stage_position": restored_position,
        "restored_focus": restored_focus,
        "realigned_to_reference": realigned,
        "unrecoverable": list(state.unrecoverable),
        "note": (
            "This run was interrupted and resumed. Steps before and after the "
            "seam were acquired in separate sessions, so drift, focus and "
            "thermal state are not continuous across it. Treat the seam as a "
            "boundary when reconstructing."
        ),
    }
