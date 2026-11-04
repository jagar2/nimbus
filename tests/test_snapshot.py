"""The acquisition snapshot: one moment, explicit nulls, nothing invented."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from nimbus.metadata.fields import INSTRUMENT_STATE_FIELDS
from nimbus.metadata.sample import (
    NullSampleSource,
    REQUIRED_SAMPLE_FIELDS,
    SampleSource,
    StaticSampleSource,
)
from nimbus.metadata.snapshot import acquisition_snapshot, null_report
from nimbus.microscopes.mock import MockMicroscope

SAMPLE = "fkf-tio2-20260808-01"


def snap(microscope=None, **kwargs):
    return acquisition_snapshot(
        microscope if microscope is not None else MockMicroscope(),
        sample_id=kwargs.pop("sample_id", SAMPLE),
        **kwargs,
    )


# --- identity and validation ---------------------------------------------


def test_malformed_sample_id_fails_before_the_instrument_is_touched():
    """Fail before an acquisition is paid for, not after."""
    mic = MockMicroscope()
    with pytest.raises(ValueError):
        acquisition_snapshot(mic, sample_id="Not A Valid Id")
    assert mic.calls == [], "instrument was touched despite an invalid id"


def test_identifier_parent_is_the_nexus_string_for_a_toplevel_sample():
    """NXem specifies the literal 'None', which is NOT a null.

    If this became a real None it would show up in the null list as a missing
    field, and Phase 2B would write a null where NXem wants a string.
    """
    block = snap()["sample"]
    assert block["identifier_parent"] == "None"
    assert block["identifier_parent"] is not None


def test_identifier_parent_of_a_subsample_is_its_stem():
    block = snap(sample_id="fkf-tio2-20260808-01-l3")["sample"]
    assert block["identifier_parent"] == "fkf-tio2-20260808-01"


def test_sample_id_type_is_recorded():
    """NXem requires identifier_sample/@type; record which scheme we used."""
    assert snap()["sample"]["identifier_sample_type"] == "local"


# --- one moment ----------------------------------------------------------


def test_timestamp_is_utc_and_timezone_aware():
    """A naive timestamp is wrong by an unknown offset once the host is gone."""
    parsed = datetime.fromisoformat(snap()["timestamp_utc"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_state_is_read_in_a_single_round_trip():
    """The clock-skew constraint, enforced at the snapshot level too."""
    mic = MockMicroscope()
    mic.calls.clear()
    acquisition_snapshot(mic, sample_id=SAMPLE)
    state_reads = [n for n, _ in mic.calls if n == "get_instrument_state"]
    assert len(state_reads) == 1


# --- explicit nulls ------------------------------------------------------


def test_every_instrument_field_is_present_even_when_unknown():
    state = snap()["instrument_state"]
    assert set(state) == set(INSTRUMENT_STATE_FIELDS)


def test_nulls_are_listed_not_omitted():
    s = snap()
    # The mock has no EDS analyser; those must be visible as nulls.
    for field in ("eds_dead_time", "eds_input_count_rate", "eds_output_count_rate"):
        assert f"instrument_state.{field}" in s["nulls"]


def test_the_sample_id_supplies_what_it_already_states():
    """Both NXem-required sample fields, read out of the identifier.

    The id format *defines* its date field as the preparation date, and its
    material token is often an unambiguous formula. Both were being written as
    null anyway, so every archive failed validation on two counts for want of
    information sitting three fields away in its own sample id.
    """
    s = snap()  # fkf-tio2-20260808-01
    assert s["sample"]["preparation_date"] == "2026-08-08T00:00:00+00:00"
    assert s["sample"]["atom_types"] == ["Ti", "O"]
    for field in REQUIRED_SAMPLE_FIELDS:
        assert f"sample.{field}" not in s["nulls"]


def test_an_ambiguous_material_is_left_for_the_sample_source():
    """The gap that remains, and must stay loud.

    ``steel`` is an alloy whose composition varies by grade, so it gets no
    expansion — a wrong composition is worse than an absent one, because
    nothing downstream can tell it is wrong. The date is structural, so it is
    still available.
    """
    s = snap(sample_id="fkf-steel-20260808-01")
    assert s["sample"]["atom_types"] is None
    assert "sample.atom_types" in s["nulls"]
    assert s["sample"]["preparation_date"] == "2026-08-08T00:00:00+00:00"


def test_a_sample_source_closes_that_gap():
    source = StaticSampleSource(
        {SAMPLE: {"atom_types": "Ti,O", "preparation_date": "2026-08-08T09:00:00+00:00"}}
    )
    s = snap(sample_source=source)
    assert s["sample"]["atom_types"] == "Ti,O"
    for field in REQUIRED_SAMPLE_FIELDS:
        assert f"sample.{field}" not in s["nulls"]


def test_unknown_sample_still_yields_the_full_shape():
    source = StaticSampleSource({"fkf-au-20260101-01": {"atom_types": "Au"}})
    block = snap(sample_id="fkf-steel-20260808-01", sample_source=source)["sample"]
    assert set(REQUIRED_SAMPLE_FIELDS) <= set(block)
    # The source has no entry for this id, and steel has no derivable
    # composition, so the field stays absent rather than being invented.
    assert block["atom_types"] is None


def test_null_source_and_protocol_conformance():
    assert isinstance(NullSampleSource(), SampleSource)
    assert isinstance(StaticSampleSource({}), SampleSource)


# --- degraded instruments ------------------------------------------------


class _BareMicroscope:
    """Implements nothing. The snapshot must still describe it honestly."""


def test_a_microscope_without_the_protocols_produces_reasons_not_a_crash():
    s = acquisition_snapshot(_BareMicroscope(), sample_id=SAMPLE)

    assert set(s["instrument_state"]) == set(INSTRUMENT_STATE_FIELDS)
    assert all(v is None for v in s["instrument_state"].values())
    assert s["screen_position"] is None
    assert s["stage_position"]["_unavailable"] == (
        "microscope does not implement Tiltable"
    )
    reasons = s["unavailable_reasons"]
    assert reasons["defocus"] == "microscope does not implement InstrumentState"
    assert reasons["screen_position"] == (
        "microscope does not implement ScreenReadable"
    )


def test_server_supplied_reasons_are_preserved():
    """'Unsupported here' and 'wrong property name' must stay distinguishable."""

    class _PartialMicroscope(MockMicroscope):
        def get_instrument_state(self):
            state = super().get_instrument_state()
            state["probe_current"] = None
            state["_unavailable"] = {"probe_current": "COMError: unsupported"}
            return state

    s = acquisition_snapshot(_PartialMicroscope(), sample_id=SAMPLE)
    assert s["unavailable_reasons"]["probe_current"] == "COMError: unsupported"
    assert "instrument_state.probe_current" in s["nulls"]


# --- dose ----------------------------------------------------------------


def test_dose_rate_is_not_invented():
    """NXem dose_rate is per unit area; the snapshot has no area to use."""
    dose = snap()["dose"]
    assert dose["dose_rate"] is None
    assert "beam area" in dose["dose_management"]


def test_electron_rate_is_derived_where_current_is_known():
    dose = snap()["dose"]
    # 5e-11 A / 1.602176634e-19 C ~= 3.12e8 electrons/s
    assert dose["electron_rate_per_s"] == pytest.approx(3.12e8, rel=1e-2)


def test_missing_current_is_explained_rather_than_left_bare():
    """The JEOL FEG case: no beam-current getter exists at all."""

    class _NoCurrent(MockMicroscope):
        def get_instrument_state(self):
            state = super().get_instrument_state()
            state["probe_current"] = None
            return state

    dose = acquisition_snapshot(_NoCurrent(), sample_id=SAMPLE)["dose"]
    assert dose["electron_rate_per_s"] is None
    assert "beam current unavailable" in dose["dose_management"]


# --- conventions carried through -----------------------------------------


def test_snapshot_carries_the_conventions_version_and_open_questions():
    s = snap()
    assert s["conventions_version"] == s["conventions"]["conventions_version"]
    assert "rotation_conventions.rotation_handedness" in s["unverified_conventions"]


def test_unverified_conventions_are_not_counted_as_nulls():
    """They are open questions with a marker, not absent values.

    Conflating the two would bury eight real hardware questions inside a null
    list that Phase 3A reads as 'fields to map'.
    """
    s = snap()
    assert s["unverified_conventions"]
    assert not any(path.startswith("conventions.") for path in s["nulls"])


def test_null_report_renders_both_lists():
    text = null_report(snap())
    assert "field(s) with no value" in text
    assert "convention(s) not yet validated on hardware" in text
    assert "instrument_state.eds_dead_time" in text


def test_filling_the_dose_refreshes_the_null_list():
    """The null list must describe the archive it ships with.

    ``_collect_nulls`` runs inside ``acquisition_snapshot``, before the pixel
    size exists — a frame has not been acquired yet. Without a refresh,
    ``add_fluence`` fills ``dose_rate`` and the list goes on reporting it as
    missing, so the archive contains a value its own summary denies.
    """
    from nimbus.metadata.snapshot import add_fluence

    s = snap()
    assert "dose.dose_rate" in s["nulls"], "precondition: unfilled at snapshot time"

    add_fluence(s, 6.510416666666667e-09)

    assert s["dose"]["dose_rate"] is not None
    assert "dose.dose_rate" not in s["nulls"], (
        "the null list still claims dose_rate is missing after it was filled"
    )


def test_a_pixel_size_that_cannot_help_leaves_the_list_alone():
    """No pixel size, no area, no dose — and the list must still say so."""
    from nimbus.metadata.snapshot import add_fluence

    s = snap()
    add_fluence(s, None)

    assert s["dose"]["dose_rate"] is None
    assert "dose.dose_rate" in s["nulls"]


# --- reasons for nulls ---------------------------------------------------


def test_every_null_has_a_reason():
    """The archive says why, not only what — and never an empty string."""
    from nimbus.metadata.snapshot import unavailable_reason

    s = snap()
    assert s["nulls"]
    for path in s["nulls"]:
        assert unavailable_reason(s, path), path


def test_server_reasons_are_found_by_leaf_name():
    from nimbus.metadata.snapshot import unavailable_reason

    class _PartialMicroscope(MockMicroscope):
        def get_instrument_state(self):
            state = super().get_instrument_state()
            state["probe_current"] = None
            state["_unavailable"] = {"probe_current": "COMError: unsupported"}
            return state

    s = acquisition_snapshot(_PartialMicroscope(), sample_id=SAMPLE)
    assert unavailable_reason(s, "instrument_state.probe_current") == (
        "COMError: unsupported"
    )


def test_block_reasons_are_used_for_their_own_fields():
    from nimbus.metadata.snapshot import unavailable_reason

    s = acquisition_snapshot(_BareMicroscope(), sample_id=SAMPLE)
    assert unavailable_reason(s, "stage_position.alpha") == (
        "microscope does not implement Tiltable"
    )


def test_an_unconfigured_location_says_so(monkeypatch):
    from nimbus.metadata.conventions import INSTRUMENT_LOCATION_ENV_VAR
    from nimbus.metadata.snapshot import unavailable_reason

    monkeypatch.delenv(INSTRUMENT_LOCATION_ENV_VAR, raising=False)
    s = snap()
    assert "instrument_location" in s["nulls"]
    assert INSTRUMENT_LOCATION_ENV_VAR in unavailable_reason(s, "instrument_location")


def test_a_sample_declared_unknown_is_distinguished_from_one_not_supplied():
    from nimbus.metadata.sample import UNKNOWN
    from nimbus.metadata.snapshot import unavailable_reason

    source = StaticSampleSource({SAMPLE: {"preparation_date": UNKNOWN}})
    s = snap(sample_source=source)
    assert unavailable_reason(s, "sample.preparation_date") == (
        "declared unknown by the sample source"
    )


def test_dose_rate_borrows_the_dose_explanation():
    from nimbus.metadata.snapshot import unavailable_reason

    s = snap()
    assert unavailable_reason(s, "dose.dose_rate") == s["dose"]["dose_management"]


def test_the_null_report_shows_each_reason():
    text = null_report(acquisition_snapshot(_BareMicroscope(), sample_id=SAMPLE))
    assert "microscope does not implement InstrumentState" in text
