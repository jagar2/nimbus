"""Instrument-state getters: protocol conformance, and the null contract.

What these prove: the mock and the TFS *client* behave, and every
implementation returns the full field set so a gap is an explicit ``None``
rather than a missing key.

What they cannot prove: that the COM property names in
``servers/tfs/themis_server.py::get_instrument_state`` are correct. Those are
reads against TEM Scripting on the microscope PC — only ``Defocus`` and
``Magnification`` are proven, by virtue of the existing setters already using
them. The rest are marked UNVERIFIED in the server and must be checked on the
scope.
"""

from __future__ import annotations

import pytest

from nimbus.metadata.fields import (
    INSTRUMENT_STATE_FIELDS,
    INSTRUMENT_STATE_SCHEMA,
    empty_state,
    units_for,
)
from nimbus.microscopes.capabilities import FocusControl, InstrumentState
from nimbus.microscopes.mock import MockMicroscope
from nimbus.microscopes.tfs.themis import ThemisMicroscope
from nimbus.microscopes.transport import InProcessTransport

# --- the field set itself ------------------------------------------------


def test_schema_and_field_order_agree():
    assert INSTRUMENT_STATE_FIELDS == tuple(INSTRUMENT_STATE_SCHEMA)


def test_empty_state_has_every_field_and_all_none():
    state = empty_state()
    assert set(state) == set(INSTRUMENT_STATE_FIELDS)
    assert all(value is None for value in state.values())


def test_units_are_declared_for_every_field():
    for field in INSTRUMENT_STATE_FIELDS:
        units_for(field)  # raises KeyError if missing


def test_defocus_is_a_length_not_a_dac():
    """NXem types defocus as NX_LENGTH. A raw lens DAC cannot go here.

    Pinned as a test because this is the constraint that decides the JEOL
    focus design in Phase 3A, and it would otherwise live only in prose.
    """
    assert units_for("defocus") == "m"


def test_server_field_list_cannot_drift_from_the_canonical_one():
    """The server duplicates the list because it must; hold them equal.

    ``themis_server.py`` runs standalone on the microscope PC and imports
    nothing from nimbus, so it cannot share the constant. This test is what
    makes that duplication safe.
    """
    from nimbus.servers.tfs.themis_server import _INSTRUMENT_STATE_FIELDS

    assert _INSTRUMENT_STATE_FIELDS == INSTRUMENT_STATE_FIELDS


# --- mock conformance ----------------------------------------------------


def test_mock_satisfies_both_protocols():
    mic = MockMicroscope()
    assert isinstance(mic, InstrumentState)
    assert isinstance(mic, FocusControl)


def test_mock_returns_every_field():
    state = MockMicroscope().get_instrument_state()
    assert set(state) == set(INSTRUMENT_STATE_FIELDS)


def test_mock_reports_eds_fields_as_explicit_nulls():
    """A gap must be a present key with None, never a missing key.

    The mock has no EDS analyser, which models a real partial case: callers
    must be able to tell "not supported" from "nobody looked".
    """
    state = MockMicroscope().get_instrument_state()
    for field in ("eds_dead_time", "eds_input_count_rate", "eds_output_count_rate"):
        assert field in state
        assert state[field] is None


def test_mock_get_defocus_tracks_the_setters():
    mic = MockMicroscope()
    mic.set_defocus(1.5e-7)
    assert mic.get_defocus() == pytest.approx(1.5e-7)
    mic.change_defocus(-0.5e-7)
    assert mic.get_defocus() == pytest.approx(1.0e-7)
    assert mic.get_instrument_state()["defocus"] == pytest.approx(1.0e-7)


def test_state_read_is_one_call_not_many():
    """The clock-skew argument, enforced.

    One round trip means one moment. If someone later reimplements this as a
    fan-out of individual getters, the snapshot silently starts describing a
    smear of moments instead of an instant.
    """
    mic = MockMicroscope()
    mic.calls.clear()
    mic.get_instrument_state()
    assert [name for name, _ in mic.calls] == ["get_instrument_state"]


# --- TFS client conformance (server still unverified) --------------------


def _themis(handlers):
    return ThemisMicroscope(InProcessTransport(handlers))


def test_tfs_client_get_defocus_parses_the_reply():
    mic = _themis({"get_defocus": lambda msg: -2.5e-9})
    assert mic.get_defocus() == pytest.approx(-2.5e-9)


def test_tfs_client_fills_missing_keys_with_none():
    """A server that answers partially must still yield the full field set.

    Real servers will: ``get_instrument_state`` nulls whatever the COM read
    could not supply, and older servers predate fields added later.
    """
    mic = _themis(
        {"get_instrument_state": lambda msg: {"defocus": -3e-9, "magnification": 91000.0}}
    )
    state = mic.get_instrument_state()

    assert set(state) == set(INSTRUMENT_STATE_FIELDS)
    assert state["defocus"] == pytest.approx(-3e-9)
    assert state["magnification"] == pytest.approx(91000.0)
    assert state["probe_current"] is None


def test_tfs_client_survives_a_server_that_returns_nothing():
    mic = _themis({"get_instrument_state": lambda msg: None})
    state = mic.get_instrument_state()
    assert set(state) == set(INSTRUMENT_STATE_FIELDS)
    assert all(value is None for value in state.values())


def test_tfs_client_passes_through_the_unavailability_reasons():
    """The server explains its nulls; the client must not swallow that.

    'Not supported on this instrument' and 'the property name is wrong' look
    identical without it, and only one of those is worth investigating.
    """
    mic = _themis(
        {
            "get_instrument_state": lambda msg: {
                "defocus": -3e-9,
                "_unavailable": {"probe_current": "COMError: unsupported"},
            }
        }
    )
    state = mic.get_instrument_state()
    assert state["_unavailable"]["probe_current"] == "COMError: unsupported"
