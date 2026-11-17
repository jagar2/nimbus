"""The guided session, rehearsed against the detector-aware mock."""

from __future__ import annotations

import json

import pytest

from nimbus.microscopes.mock import DetectorMockMicroscope
from nimbus.microscopes.specimen_sim import SpecimenPhantom
from nimbus.tools.nbd_session import STEPS, run_session


@pytest.fixture(autouse=True)
def _no_catalog(monkeypatch):
    for name in ("NIMBUS_CATALOG_HOST", "NIMBUS_CATALOG_PAT"):
        monkeypatch.delenv(name, raising=False)


def _operator(answers=None):
    """Answers by keyword: run every step, agree to everything, take defaults."""
    asked = []

    def ask(prompt):
        asked.append(prompt)
        for key, reply in (answers or {}).items():
            if key in prompt:
                return reply
        if "run / skip / quit" in prompt:
            return "run"
        if "[y/n]" in prompt:
            return "y"
        if "'done'" in prompt:
            return "done"
        if "Sample id" in prompt:
            return "fkf-au-20261111-01"
        if "Target CM" in prompt:
            return "1000"
        return ""  # take the default
    return ask, asked


def _scope():
    scope = DetectorMockMicroscope()
    scope.specimen = SpecimenPhantom()
    scope.select_function_mode("Alignment")
    return scope


def test_a_full_rehearsal_answers_every_step(tmp_path):
    scope = _scope()
    ask, _ = _operator()
    session = run_session(scope, ask=ask, out=tmp_path)
    results = json.loads((tmp_path / "session.json").read_text())
    assert [k for k in results] == [s[0] for s in STEPS]
    failed = {k: v for k, v in results.items() if v["status"] != "done"}
    assert not failed, failed
    assert results["s07_flc_per_mode"]["model"] == "shared"  # as on the F200, 2026-11-16
    # Each mode switch records what the archive would say about the
    # mode-dependent readouts (ALIGN guard, GetProbeMode in STEM).
    trips = results["s05_mode_switch"]["switches"]
    assert [t["to"] for t in trips] == ["Alignment", "MAG", "Alignment"]
    assert all({"probe_mode", "magnification", "camera_length"} <= set(t["readouts"])
               for t in trips)
    assert results["s06_flc_writes"]["CL3"]["back_to_start"] is True
    assert results["s06_flc_writes"]["OLf"]["release_returns_to_panel_value"] is True
    assert results["s10_haadf"]["ended_as_started"] is True
    assert results["s13_tiny_scan"]["done"] == 16
    assert (tmp_path / "screen_camera_frame.npy").exists()
    assert (tmp_path / "alignment_decisions.jsonl").exists()
    assert list(session.results) == list(results)


def test_answered_steps_are_not_asked_again(tmp_path):
    scope = _scope()
    first, _ = _operator({"[s02_screen_index]": "quit"})
    run_session(scope, ask=first, out=tmp_path)
    done = json.loads((tmp_path / "session.json").read_text())
    assert set(done) == {"s00_server", "s01_snapshot"}
    again, asked = _operator({"[s04_camera_frame]": "quit"})
    run_session(scope, ask=again, out=tmp_path)
    assert not any("[s01_snapshot]" in p for p in asked)
    assert "s02_screen_index" in json.loads((tmp_path / "session.json").read_text())


def test_a_skipped_write_step_writes_nothing(tmp_path):
    scope = _scope()
    ask, _ = _operator({"[s06_flc_writes]": "skip"})
    steps = [s for s in STEPS if s[0] in ("s01_snapshot", "s06_flc_writes")]
    run_session(scope, ask=ask, out=tmp_path, steps=steps)
    assert not any(c[0] == "set_lens_flc" for c in scope.calls)
    assert json.loads((tmp_path / "session.json").read_text())["s06_flc_writes"]["status"] == "skipped"


def test_a_stale_server_stops_the_session_before_anything_else(tmp_path):
    from nimbus.microscopes.server_build import read_server_build

    scope = _scope()
    scope.server_build = read_server_build({"server_build": {"revision": "old"},
                                            "routes": ["identify", "get_optics_state"]})
    ask, asked = _operator()
    run_session(scope, ask=ask, out=tmp_path)
    results = json.loads((tmp_path / "session.json").read_text())
    assert results["s00_server"]["status"] == "stale"
    assert "park_beam" in results["s00_server"]["missing_routes"]
    assert set(results) == {"s00_server"}


def test_an_error_in_one_step_is_recorded_and_the_session_goes_on(tmp_path):
    scope = _scope()

    def broken():
        raise RuntimeError("camera not answering")

    scope.get_beam_camera_settings = broken
    ask, _ = _operator({"[s04_camera_frame]": "quit"})
    run_session(scope, ask=ask, out=tmp_path)
    results = json.loads((tmp_path / "session.json").read_text())
    assert results["s03_camera_settings"]["status"] == "error"
    assert "camera not answering" in results["s03_camera_settings"]["error"]


def test_the_cli_knows_the_command():
    from nimbus.tools.__main__ import COMMANDS

    assert COMMANDS["nbd-session"][0] == "nimbus.tools.nbd_session"
