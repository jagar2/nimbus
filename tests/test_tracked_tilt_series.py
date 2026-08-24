"""Teach-and-track tilt series: model interpolation + full-loop convergence
against a synthetic scope that couples tilt/stage/beam-shift/focus to the image."""
from __future__ import annotations

import json

import numpy as np
import pytest
from scipy.ndimage import shift as ndshift

from nimbus.experiments.tomography import (
    RecenterModel,
    RecenterSample,
    run_teach_pass,
    run_tracked_tilt_series,
)
from nimbus.microscopes.capabilities import (
    BeamShiftable,
    FocusControl,
    LiveScannable,
    STEMImager,
    Tiltable,
)
from nimbus.microscopes.types import HAADFFrame, StagePosition
from nimbus.workflows.beam_shift import calibrate_beam_shift

SAMPLE = "fkf-test-20260808-01"
PX = 1e-9
M_TRUE = np.eye(2) * 1.05
TRUE_FOCUS = -70e-9


def test_recenter_model_interpolates_and_clamps():
    m = RecenterModel(samples=[
        RecenterSample(alpha_rad=np.deg2rad(-60), x_m=-100e-9, y_m=0.0, defocus_m=-50e-9),
        RecenterSample(alpha_rad=np.deg2rad(0), x_m=0.0, y_m=10e-9, defocus_m=-70e-9),
        RecenterSample(alpha_rad=np.deg2rad(60), x_m=120e-9, y_m=0.0, defocus_m=-40e-9),
    ])
    # midpoint interpolation
    x, y = m.predict_xy(np.deg2rad(-30))
    assert np.isclose(x, -50e-9)
    # clamp beyond taught range
    x2, _ = m.predict_xy(np.deg2rad(90))
    assert np.isclose(x2, 120e-9)
    assert np.isclose(m.predict_defocus(np.deg2rad(0)), -70e-9)


class _SynthScope:
    def __init__(self):
        self.scene = np.random.default_rng(1).standard_normal((256, 256))
        self.x = 0.0; self.y = 0.0; self.z = 0.0
        self.alpha = np.deg2rad(-60); self.beta = 0.0
        self.bsx = 0.0; self.bsy = 0.0; self.df = -40e-9
        self.stage_gain = 0.6; self.h = 300e-9

    def _feat(self):
        swing = self.h * np.sin(self.alpha)
        bx, by = M_TRUE @ np.array([self.bsx, self.bsy])
        return (swing - self.x - bx, 0.2 * swing - self.y - by)

    def get_stage_position(self):
        return StagePosition(x=self.x, y=self.y, z=self.z, alpha=self.alpha, beta=self.beta)

    def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0, speed=None):
        self.x += self.stage_gain * dx; self.y += self.stage_gain * dy; self.z += dz
        self.alpha += da; self.beta += db
        return self.get_stage_position()

    def get_beam_shift(self): return {"X": self.bsx, "Y": self.bsy}
    def set_beam_shift(self, x, y): self.bsx = float(x); self.bsy = float(y); return self.get_beam_shift()
    def add_beam_shift(self, dx, dy): return self.set_beam_shift(self.bsx + dx, self.bsy + dy)
    def set_defocus(self, d): self.df = float(d); return self.df
    def change_defocus(self, d): self.df += float(d); return self.df
    def get_defocus(self): return self.df
    def start_live_scan(self, dwell, shape, offset=(0, 0)): pass
    def stop_live_scan(self): pass

    def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0), park_beam_at=None):
        fx, fy = self._feat()
        sharp = np.exp(-((self.df - TRUE_FOCUS) / 40e-9) ** 2)
        img = ndshift(self.scene, shift=(fy / PX, fx / PX), order=1, mode="nearest")
        return HAADFFrame(image=(10.0 + sharp * 40.0 * np.abs(img)).astype(float),
                          pixel_size_m=PX, unit="m")


def test_synth_scope_satisfies_capabilities():
    m = _SynthScope()
    for cap in (STEMImager, Tiltable, FocusControl, BeamShiftable, LiveScannable):
        assert isinstance(m, cap)


def test_tracked_loop_keeps_residual_and_focus_small():
    m = _SynthScope()
    m.x = m.h * np.sin(m.alpha)  # pre-center at start so calibration correlates
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1e-7, y_step=1e-7)

    teach = RecenterModel(samples=[
        RecenterSample(alpha_rad=np.deg2rad(a), x_m=m.h * np.sin(np.deg2rad(a)),
                       y_m=0.2 * m.h * np.sin(np.deg2rad(a)), defocus_m=TRUE_FOCUS)
        for a in (-60, -40, -20, 0, 20, 40, 60)
    ])
    steps = [0.0] + [np.deg2rad(10)] * 12
    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=steps, calibration=cal, model=teach,
        dwell=1e-6, shape=(256, 256), align_dwell=1e-6,
        residual_iters=3, residual_tol_m=2e-9, autofocus=True,
        af_kwargs=dict(coarse_half_range=120e-9, coarse_step=20e-9, fine_step=5e-9),
        use_live_scan=True, settle_seconds=0.0,
    )
    residuals = [np.hypot(*a.residual_m) for a in res.acquisitions if a.residual_m is not None]
    focus_err = [abs(a.defocus_m - TRUE_FOCUS) for a in res.acquisitions if a.defocus_m is not None]
    assert len(res.acquisitions) == 13
    assert max(residuals) < 5e-9
    assert max(focus_err) <= 5e-9
    assert all(a.beam_shift is not None for a in res.acquisitions)


def test_tracked_loop_streams_to_live_view():
    """The optional live= display gets one update per tilt and doesn't perturb
    the loop (headless LiveView under pytest -> counts updates via a spy)."""
    from nimbus.workflows.live_view import LiveView

    class _SpyView(LiveView):
        def __init__(self):
            super().__init__()
            self.updates = 0

        def update(self, image, *, title=None, info=None):
            self.updates += 1

    m = _SynthScope()
    m.x = m.h * np.sin(m.alpha)
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1e-7, y_step=1e-7)
    spy = _SpyView()
    steps = [0.0] + [np.deg2rad(20)] * 3
    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=steps, calibration=cal, model=None,
        dwell=1e-6, shape=(256, 256), align_dwell=1e-6, autofocus=False,
        use_live_scan=False, settle_seconds=0.0, live=spy,
    )
    assert spy.updates == len(res.acquisitions) == 4


def test_tracked_run_records_its_corrections_in_the_step_metadata():
    """The differentiators have to survive into the archive, not just the
    result object: beam shift and residual are what a reconstruction needs to
    undo, and nothing else in the store records them."""
    from nimbus.runs import MemorySink

    m = _SynthScope()
    m.x = m.h * np.sin(m.alpha)
    cal = calibrate_beam_shift(m, dwell=1e-6, shape=(256, 256), x_step=1e-7, y_step=1e-7)
    sink = MemorySink()
    steps = [0.0] + [np.deg2rad(20)] * 2
    run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=steps, calibration=cal, model=None,
        dwell=1e-6, shape=(256, 256), align_dwell=1e-6, autofocus=False,
        use_live_scan=False, settle_seconds=0.0, sink=sink,
    )

    assert sink.closed
    assert sink.snapshot["sample"]["identifier_sample"] == SAMPLE
    assert [index for index, _ in sink.steps] == [0, 1, 2]

    params = [payload["metadata"]["parameters"] for _, payload in sink.steps]
    assert all(p["mode"] == "teach_and_track" for p in params)
    assert all("beam_shift_x" in p and "beam_shift_y" in p for p in params)
    assert params[0]["residual_m"] is None
    assert params[-1]["residual_m"] is not None
    assert all(payload["haadf"].image.shape == (256, 256) for _, payload in sink.steps)


def test_save_dir_is_gone():
    """Removed rather than deprecated: the archive supersedes it, and a shim
    would keep writing a second, weaker copy of every tracked series."""
    m = _SynthScope()
    with pytest.raises(TypeError, match="save_dir"):
        run_tracked_tilt_series(
            m, sample_id=SAMPLE, tilt_steps_rad=[0.0], shape=(32, 32),
            autofocus=False, use_live_scan=False, settle_seconds=0.0,
            save_dir="/tmp/nope",
        )


def _plain_steps(n: int) -> list[float]:
    return [0.0] + [np.deg2rad(20)] * (n - 1)


def test_hooks_are_optional_and_absent_changes_nothing():
    m = _SynthScope()
    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=_plain_steps(3), model=None,
        dwell=1e-6, shape=(64, 64), autofocus=False, use_live_scan=False,
        settle_seconds=0.0,
    )
    assert len(res.acquisitions) == 3
    assert res.aborted is False


def test_on_tilt_reports_every_completed_tilt():
    m = _SynthScope()
    seen: list[tuple[int, float]] = []
    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=_plain_steps(3), model=None,
        dwell=1e-6, shape=(64, 64), autofocus=False, use_live_scan=False,
        settle_seconds=0.0, on_tilt=lambda i, a: seen.append((i, a)),
    )
    assert [i for i, _ in seen] == [1, 2, 3]
    assert [a for _, a in seen] == [a.alpha_rad for a in res.acquisitions]


def test_should_stop_breaks_at_the_tilt_boundary():
    from nimbus.runs import MemorySink

    m = _SynthScope()
    sink = MemorySink()
    calls = {"n": 0}

    def stop() -> bool:
        calls["n"] += 1
        return calls["n"] > 2

    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=_plain_steps(5), model=None,
        dwell=1e-6, shape=(64, 64), autofocus=False, use_live_scan=False,
        settle_seconds=0.0, sink=sink, should_stop=stop,
    )
    assert res.aborted is True
    assert len(res.acquisitions) == 2
    assert [index for index, _ in sink.steps] == [0, 1]
    assert sink.closed


def test_stopping_before_the_first_tilt_acquires_nothing():
    m = _SynthScope()
    res = run_tracked_tilt_series(
        m, sample_id=SAMPLE, tilt_steps_rad=_plain_steps(3), model=None,
        dwell=1e-6, shape=(64, 64), autofocus=False, use_live_scan=False,
        settle_seconds=0.0, should_stop=lambda: True,
    )
    assert res.aborted is True
    assert res.acquisitions == []


# --- the unattended teach pass -------------------------------------------


class _RecordingScope(_SynthScope):
    def __init__(self):
        super().__init__()
        self.dwells: list[float] = []
        self.xy_moves: list[tuple[float, float]] = []

    def acquire_haadf(self, dwell, shape, offset=(0.0, 0.0), park_beam_at=None):
        self.dwells.append(float(dwell))
        return super().acquire_haadf(dwell, shape, offset, park_beam_at)

    def move_stage_by(self, dx=0.0, dy=0.0, dz=0.0, da=0.0, db=0.0, speed=None):
        if dx or dy:
            self.xy_moves.append((float(dx), float(dy)))
        return super().move_stage_by(dx=dx, dy=dy, dz=dz, da=da, db=db, speed=speed)


def _teach_alphas(*degrees: float) -> list[float]:
    return [np.deg2rad(d) for d in degrees]


def _centered_scope(cls=_SynthScope):
    m = cls()
    m.x = m.h * np.sin(m.alpha)
    m.y = 0.2 * m.h * np.sin(m.alpha)
    return m


def test_teach_pass_learns_the_synthetic_recentering_trajectory():
    """The point of the pass: the model it hands back predicts where the stage
    must sit at tilts it never visited."""
    m = _centered_scope()
    model, res = run_teach_pass(
        m, sample_id=SAMPLE,
        teach_alphas_rad=_teach_alphas(*range(-60, 61, 10)),
        dwell=1e-6, shape=(256, 256), settle_seconds=0.0, recenter_iters=4,
    )

    assert res.aborted is False
    assert len(model.samples) == 13
    assert all(a["correlated"] is True for a in res.anchors[1:])
    for deg in (-55, -35, -15, 5, 25, 45):
        a = np.deg2rad(deg)
        x, y = model.predict_xy(a)
        assert abs(x - m.h * np.sin(a)) < 20e-9
        assert abs(y - 0.2 * m.h * np.sin(a)) < 20e-9


def test_teach_pass_focuses_at_its_own_dwell_and_acquires_at_the_other():
    """The operator sets acquisition dwell and focusing dwell independently:
    autofocus burns a dozen frames per anchor and must not spend the long one."""
    m = _centered_scope(_RecordingScope)
    model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40),
        dwell=4e-6, shape=(64, 64), af_dwell=5e-7, settle_seconds=0.0,
        autofocus=True,
        autofocus_kwargs=dict(coarse_half_range=60e-9, coarse_step=30e-9,
                              fine_step=None),
    )

    assert 4e-6 in m.dwells and 5e-7 in m.dwells
    assert set(m.dwells) == {4e-6, 5e-7}
    assert all(s.defocus_m is not None for s in model.samples)
    assert all(a["defocus_m"] is not None for a in res.anchors)


def test_teach_pass_without_autofocus_records_no_defocus():
    m = _centered_scope(_RecordingScope)
    model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0, autofocus=False,
    )
    assert set(m.dwells) == {1e-6}
    assert all(s.defocus_m is None for s in model.samples)
    assert all(a["defocus_m"] is None for a in res.anchors)


def test_the_first_anchor_needs_no_reference():
    """Nothing to correlate against at the first tilt: it settles, acquires and
    anchors where it stands."""
    m = _centered_scope(_RecordingScope)
    model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0,
    )
    assert len(model.samples) == 1
    assert res.anchors[0]["measured_shift_m"] is None
    assert res.anchors[0]["correlated"] is None
    assert m.xy_moves == []


def test_an_uncorrelatable_anchor_leaves_the_stage_alone_and_the_pass_running():
    """A shift beyond the gate means the frames do not overlap enough to trust
    the estimate, and driving on it is how a teach pass loses the feature."""
    m = _centered_scope(_RecordingScope)
    model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40, -20),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0,
        correlation_max_m=1e-12,
    )

    assert len(res.anchors) == len(model.samples) == 3
    assert [a["correlated"] for a in res.anchors] == [None, False, False]
    assert all(a["measured_shift_m"] is not None for a in res.anchors[1:])
    assert m.xy_moves == []


def test_teach_pass_aborts_at_an_anchor_boundary_and_says_so_in_the_archive(tmp_path):
    m = _centered_scope()
    calls = {"n": 0}

    def stop() -> bool:
        calls["n"] += 1
        return calls["n"] > 2

    model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40, -20, 0, 20),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0, should_stop=stop,
        data_root=tmp_path,
    )

    assert res.aborted is True
    assert len(res.anchors) == len(model.samples) == 2
    assert calls["n"] == 3

    runs = list((tmp_path / SAMPLE).iterdir())
    assert len(runs) == 1
    manifest = json.loads((runs[0] / "run.json").read_text())
    assert manifest["experiment"] == "teach_pass"
    assert manifest["complete"] is False


def test_a_completed_teach_pass_archives_as_complete(tmp_path):
    m = _centered_scope()
    _model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0, data_root=tmp_path,
    )
    assert res.aborted is False
    runs = list((tmp_path / SAMPLE).iterdir())
    manifest = json.loads((runs[0] / "run.json").read_text())
    assert manifest["complete"] is True


def test_on_anchor_reports_every_landed_anchor():
    m = _centered_scope()
    seen: list[tuple[int, int, float, float]] = []
    _model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40, -20),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0,
        on_anchor=lambda i, n, a, pos: seen.append((i, n, a, pos.x)),
    )
    assert [i for i, _, _, _ in seen] == [0, 1, 2]
    assert {n for _, n, _, _ in seen} == {3}
    assert [a for _, _, a, _ in seen] == [x["alpha_rad"] for x in res.anchors]
    assert [x for _, _, _, x in seen] == [a["stage_x_m"] for a in res.anchors]


def test_teach_pass_streams_each_anchor_to_the_live_view():
    from nimbus.workflows.live_view import LiveView

    class _SpyView(LiveView):
        def __init__(self):
            super().__init__()
            self.updates = 0

        def update(self, image, *, title=None, info=None):
            self.updates += 1

    m = _centered_scope()
    spy = _SpyView()
    _model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -40, -20),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0, live=spy,
    )
    assert spy.updates == len(res.anchors) == 3


def test_teach_pass_writes_an_anchor_per_step_into_the_archive(tmp_path):
    m = _centered_scope()
    _model, res = run_teach_pass(
        m, sample_id=SAMPLE, teach_alphas_rad=_teach_alphas(-60, -50, -40),
        dwell=1e-6, shape=(64, 64), settle_seconds=0.0, data_root=tmp_path,
    )
    assert [a["anchor_index"] for a in res.anchors] == [0, 1, 2]
    assert all(a["correlated"] is True for a in res.anchors[1:])
    assert all(a["measured_shift_m"] is not None for a in res.anchors[1:])
