"""What the instrument says it has, against what its class implies.

Capabilities were structural: the JEOL client defines ``acquire_eds``, so
``isinstance(mic, EDSSpectrometer)`` was ``True`` on every F200 whether or not
a spectrometer was fitted — let alone inserted. That is why "EDS detector is
not ready" arrived in the middle of an acquisition, after the beam had been
taken and a survey rastered, rather than at connect.

A class cannot know what is bolted to a particular column. Only the instrument
can say, and now it does.
"""

from __future__ import annotations

import pytest

from nimbus.microscopes.jeol import F200Microscope
from nimbus.microscopes.jeol.base import CapabilityUnavailableError


class _Transport:
    def __init__(self, capabilities=None, undetermined=None):
        self.identify = {
            "model": "f200",
            "gun_type": 3,
            "offline": False,
            "capabilities": {
                "present": capabilities if capabilities is not None else {},
                "undetermined": undetermined or {},
            },
        }
        self.sent: list[str] = []

    def send(self, message):
        kind = message.get("type")
        self.sent.append(kind)
        if kind == "identify":
            return {"reply_message": "ok", "reply_data": self.identify}
        return {"reply_message": "ok", "reply_data": None}


def _scope(**kw):
    return F200Microscope(_Transport(**kw))


# --- what the instrument declares ----------------------------------------


def test_a_declared_capability_is_readable():
    scope = _scope(capabilities={"eds": True, "external_scan_controller": False})

    assert scope.has_capability("eds") is True
    assert scope.has_capability("external_scan_controller") is False


def test_an_undeclared_capability_is_unknown_not_absent():
    """A server too old to declare anything must not start refusing.

    Unknown and absent are different claims, and collapsing them would make
    this change break every deployment that has not been updated yet.
    """
    scope = _scope(capabilities={})

    assert scope.has_capability("eds") is None


def test_a_declared_absence_refuses_before_the_beam_is_touched():
    """The whole point is *when* it fails.

    "EDS detector is not ready" arrived after a survey had been rastered.
    Asked at connect it costs nothing, and the operator can go and insert it.
    """
    scope = _scope(capabilities={"eds_inserted": False})

    with pytest.raises(CapabilityUnavailableError, match="eds_inserted"):
        scope.acquire_eds_with_survey((0.0, 0.0), dwell=5.0)

    assert "acquire_eds" not in scope._transport.sent, "reached the instrument"


def test_an_unknown_capability_proceeds():
    """A probe that failed is not evidence of absent hardware.

    Blocking an acquisition because a *check* errored would be worse than the
    silence this replaces.
    """
    scope = _scope(capabilities={"eds": None})
    scope.require_capability("eds", "point EDS")     # must not raise


def test_the_refusal_carries_the_reason_the_probe_gave():
    scope = _scope(
        capabilities={"external_scan_controller": False},
        undetermined={"external_scan_controller": "ImportError: no detectorext"},
    )

    with pytest.raises(CapabilityUnavailableError) as excinfo:
        scope.acquire_haadf_mdp(dwell=3e-5)

    assert "no detectorext" in str(excinfo.value)


# --- each gated path -----------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            lambda s: s.acquire_haadf_mdp(dwell=3e-5), id="mdp_raster"
        ),
        pytest.param(
            lambda s: s.acquire_signal_at([(0.0, 0.0)]), id="signal_probe"
        ),
        pytest.param(
            lambda s: s.acquire_eds_with_survey((0.0, 0.0), dwell=5.0),
            id="point_eds",
        ),
        pytest.param(
            lambda s: s.acquire_eds_map((4, 4), 5.0, 3e-5, (64, 64)),
            id="eds_map",
        ),
    ],
)
def test_every_mdp_path_refuses_without_a_scan_controller(call):
    """All four run through the external controller. An instrument without one
    should say so at the call, not fail somewhere inside PyJEM."""
    scope = _scope(capabilities={"external_scan_controller": False})

    with pytest.raises(CapabilityUnavailableError, match="external_scan"):
        call(scope)


def test_a_fully_equipped_instrument_is_not_blocked():
    """The guard must not become the thing that stops good acquisitions."""
    scope = _scope(capabilities={
        "eds": True, "eds_inserted": True, "external_scan_controller": True,
    })

    # Reaches the transport, which returns None, so the *next* failure is the
    # honest one about no data rather than a capability refusal.
    with pytest.raises(RuntimeError, match="no data|returned no"):
        scope.acquire_haadf_mdp(dwell=3e-5)


def test_structural_checks_still_pass_where_they_always_did():
    """isinstance gating is unchanged; this is an additional question, not a
    replacement. Removing it would break every experiment's capability check."""
    from nimbus.microscopes.capabilities import EDSSpectrometer, STEMImager

    scope = _scope(capabilities={"eds": False})
    assert isinstance(scope, STEMImager)
    assert isinstance(scope, EDSSpectrometer), (
        "the class still declares the method; that is the point — only the "
        "instrument can say whether the hardware is there"
    )
