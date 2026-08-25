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

from nimbus.microscopes.capabilities import (
    CapabilityUnavailableError,
    has_capability,
    require_capability,
)
from nimbus.microscopes.jeol import F200Microscope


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


def test_the_shared_functions_answer_for_any_object_not_just_jeol():
    class _Scope:
        declared_capabilities = {"beam_shift": False, "eds": True}
        undetermined_capabilities = {"beam_shift": "no Illumination.Shift"}

    scope = _Scope()
    assert has_capability(scope, "eds") is True
    assert has_capability(scope, "beam_shift") is False
    assert has_capability(scope, "never_probed") is None

    require_capability(scope, "eds", "point EDS")
    require_capability(scope, "never_probed", "point EDS")

    with pytest.raises(CapabilityUnavailableError) as excinfo:
        require_capability(scope, "beam_shift", "beam-shift calibration")
    assert "beam-shift calibration" in str(excinfo.value)
    assert "no Illumination.Shift" in str(excinfo.value)


def test_an_object_that_declares_nothing_at_all_is_unknown_not_absent():
    assert has_capability(object(), "eds") is None
    require_capability(object(), "eds", "point EDS")


def test_the_jeol_methods_are_the_shared_functions():
    scope = _scope(capabilities={"eds": False})

    assert scope.has_capability("eds") is has_capability(scope, "eds")
    with pytest.raises(CapabilityUnavailableError):
        require_capability(scope, "eds", "point EDS")


def test_the_error_is_the_same_class_from_either_import_path():
    from nimbus.microscopes.jeol.base import (
        CapabilityUnavailableError as FromJEOL,
    )

    assert FromJEOL is CapabilityUnavailableError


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


# --- decoding the EDS detector position ----------------------------------
#
# The codes are PyJEM's: -1 Unknown, 0 Bake, 1 SampleChanged, 2 Retract,
# 3 Insert, across four detector slots. **The decoding stays in the JEOL
# server.** What crosses the protocol is a plain true/false/unknown, so a TFS
# server can answer the same question from a different encoding without
# anything above the vendor layer learning that JEOL numbers detector states.


def _probe(position, moving=None, errors=None):
    """Run the real probe against a status dict."""
    import sys
    import types

    zmq = pytest.importorskip("zmq")
    from nimbus.servers.jeol.server import JEOLControl

    status = {
        "Position": position,
        "MovingPosition": moving if moving is not None else [0] * len(position),
        "DetectorErrorCode": errors or [[] for _ in position],
    }

    module = types.ModuleType("PyJEM")
    module.eds = types.SimpleNamespace(
        acquisition=types.SimpleNamespace(get_detector_status=lambda: status)
    )
    saved = sys.modules.get("PyJEM")
    sys.modules["PyJEM"] = module
    try:
        return JEOLControl._probe_eds_inserted(JEOLControl.__new__(JEOLControl))
    finally:
        if saved is None:
            sys.modules.pop("PyJEM", None)
        else:
            sys.modules["PyJEM"] = saved


def test_the_f200s_own_reading_is_inserted():
    """[3, -1, -1, -1]: detector 1 Insert, the other three slots empty."""
    assert _probe([3, -1, -1, -1]) is True


@pytest.mark.parametrize(
    "code,state", [(0, "Bake"), (1, "SampleChanged"), (2, "Retract")]
)
def test_only_insert_counts_as_inserted(code, state):
    """The bug this fixes, and it was wrong in the direction that costs a run.

    The first version asked whether the position was >= 0, which is true for
    Bake, SampleChanged and Retract — so a retracted detector would have been
    declared present and the capability check would have waved through exactly
    the acquisition it exists to stop.
    """
    assert _probe([code, -1, -1, -1]) is False, f"{state} is not inserted"


def test_a_moving_detector_is_undetermined_not_guessed():
    """Mid-travel it is neither in nor out, and saying either is a guess about
    where it will end up."""
    with pytest.raises(RuntimeError, match="moving"):
        _probe([2, -1, -1, -1], moving=[1, 0, 0, 0])


def test_all_slots_unknown_is_undetermined_not_absent():
    """Unknown means the question was not answered. Reporting False would
    refuse a good acquisition on no evidence."""
    with pytest.raises(RuntimeError, match="Unknown"):
        _probe([-1, -1, -1, -1])


def test_an_error_code_makes_the_position_meaningless():
    with pytest.raises(RuntimeError, match="error codes"):
        _probe([3, -1, -1, -1], errors=[["E01"], [], [], []])


def test_any_slot_may_hold_the_detector():
    """Four slots; the reference does not promise which one is populated."""
    assert _probe([-1, -1, 3, -1]) is True
