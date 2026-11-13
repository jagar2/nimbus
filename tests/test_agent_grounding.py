"""The model is told what the coordinator enforces, generated from the registry."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import nimbus.agent.control as control_module
import nimbus.agent.registry as registry_module
from nimbus.agent.control import AgentError, Principal, SimulatorCoordinator
from nimbus.agent.grounding import REFUSALS
from nimbus.agent.registry import EXCLUDED, EXPERIMENTS, PROFILES

SCIENTIST = Principal("scientist", frozenset({"read", "acquire", "workflow"}))
OBSERVER = Principal("observer", frozenset({"read"}))


@pytest.fixture
def control(tmp_path):
    with SimulatorCoordinator(tmp_path / "s", (SCIENTIST, OBSERVER)) as coordinator:
        yield coordinator


def test_every_experiment_and_its_request_route_is_named(control):
    text = control.instructions()
    for entry in EXPERIMENTS.values():
        assert f"- {entry.id}, via {' or '.join(entry.tools)}: {entry.doc}" in text


def test_every_withheld_experiment_is_named_with_its_reason(control):
    text = control.instructions()
    for name, reason in EXCLUDED.items():
        assert f"- {name}: {reason}" in text


def test_the_instrument_ceiling_and_its_measurement_are_stated(control):
    (limit,) = PROFILES["jeol-f200"].limits
    text = control.instructions()
    assert f"{limit.parameter} is at most 0.09 s ({limit.source})" in text


def test_an_unprofiled_session_states_no_ceiling(tmp_path):
    with SimulatorCoordinator(tmp_path / "s", (SCIENTIST,), profile="unprofiled") as control:
        text = control.instructions()
    assert "at most 0.09" not in text and "Instrument limits profile: unprofiled" in text


def test_the_session_budget_is_the_one_enforced(tmp_path):
    with SimulatorCoordinator(tmp_path / "s", (SCIENTIST,), max_scan_seconds=42) as control:
        text = control.instructions()
    assert f"{control.MAX_FRAMES} frames and 42 s of simulated beam time" in text
    assert f"expires {control.APPROVAL_TTL_S:g} s after" in text


def test_every_stated_refusal_code_is_one_the_coordinator_raises():
    source = (Path(control_module.__file__).read_text()
              + Path(registry_module.__file__).read_text())
    raised = set(re.findall(r'(?:_deny\([^,]+,|AgentError\(|Refusal\()\s*"([a-z_]+)"', source))
    assert set(REFUSALS) <= raised


def test_the_text_fits_what_the_agent_app_forwards(control):
    pytest.importorskip("mcp")
    from nimbus.agent_app.bridge import MAX_INSTRUCTIONS

    assert len(control.instructions()) < MAX_INSTRUCTIONS


def test_describing_an_experiment_gives_its_full_entry(control):
    described = control.describe_experiment(SCIENTIST, "eds_map")
    assert described == {"simulation": True, "available": True,
                         **EXPERIMENTS["eds_map"].public(control.profile)}
    assert described["instrument_limits"][0]["maximum"] == 0.09
    assert control.describe_experiment(OBSERVER, "eds_map")["available"] is False


def test_describing_a_withheld_experiment_gives_the_reason(control):
    assert control.describe_experiment(SCIENTIST, "point_ed") == {
        "simulation": True, "id": "point_ed", "available": False,
        "reason": EXCLUDED["point_ed"]}


def test_describing_an_unknown_experiment_is_refused(control):
    with pytest.raises(AgentError, match="unknown_experiment"):
        control.describe_experiment(SCIENTIST, "anything")


def test_describing_touches_no_instrument(control):
    before = list(control._scope.calls)
    control.describe_experiment(SCIENTIST, "point_eds")
    assert control._scope.calls == before
