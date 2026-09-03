"""Selecting a camera length — the first optics setter in this package.

Everything else on ``EOS3`` is a getter, deliberately: nimbus reads the column
and refuses rather than driving it. This is the exception, because a
camera-length calibration is an experiment whose independent variable *is* the
camera length.

``SetSelector`` is documented as "Mag or camera length or rocking angle number
value" — the same call moves a different quantity depending on function mode —
so most of what is asserted here is about not moving the wrong one.
"""

from __future__ import annotations

import json

import pytest

from nimbus.metadata import camera_lengths as CL


@pytest.fixture(autouse=True)
def site_file(tmp_path, monkeypatch):
    monkeypatch.setenv("NIMBUS_CAMERA_LENGTHS_FILE", str(tmp_path / "cl.json"))
    yield tmp_path / "cl.json"


TABLE = [
    {"index": 10, "value": 250, "unit": "mm", "label": "250 mm"},
    {"index": 11, "value": 300, "unit": "mm", "label": "300 mm"},
    {"index": 14, "value": 1500, "unit": "mm", "label": "1500 mm"},
]


# --- the stored table -----------------------------------------------------


def test_a_table_round_trips(site_file):
    CL.write_table("f200", TABLE, note="TEM DIFF, 200 kV")
    assert CL.index_for_mm("f200", 300) == 11
    assert CL.index_for_mm("f200", 1500) == 14

    stored = json.loads(site_file.read_text())["f200"]
    assert stored["note"] == "TEM DIFF, 200 kV"
    assert stored["measured_utc"]


def test_the_instrument_reply_is_kept_verbatim(site_file):
    """Index, value, unit and label, not a reduced mapping. If a unit is ever
    not millimetres, or a label disagrees with its value, the evidence has to
    still be on file."""
    CL.write_table("f200", TABLE)
    entry = json.loads(site_file.read_text())["f200"]["entries"][0]
    assert set(entry) == {"index", "value", "unit", "label"}


def test_a_length_the_instrument_does_not_offer_is_refused():
    """Never rounded to a neighbour. Camera lengths are discrete lens
    configurations, and a substituted one puts the pattern at the wrong scale
    with nothing in the archive to say so."""
    CL.write_table("f200", TABLE)
    with pytest.raises(ValueError, match="no camera length of 400"):
        CL.index_for_mm("f200", 400)


def test_the_refusal_lists_what_is_available():
    """That is the question the caller is really asking."""
    CL.write_table("f200", TABLE)
    with pytest.raises(ValueError) as excinfo:
        CL.index_for_mm("f200", 400)
    for offered in ("250mm", "300mm", "1500mm"):
        assert offered in str(excinfo.value)


def test_no_table_says_how_to_measure_one():
    """It cannot be derived: nothing on the API reports the mapping."""
    with pytest.raises(RuntimeError, match="camera-lengths discover"):
        CL.index_for_mm("f200", 300)


def test_another_model_does_not_match():
    """The table is a property of the column."""
    CL.write_table("f200", TABLE)
    with pytest.raises(RuntimeError, match="No camera-length table"):
        CL.index_for_mm("arm200f", 300)


def test_a_damaged_file_is_refused_not_ignored(site_file):
    site_file.write_text("{not json")
    with pytest.raises(ValueError, match="not readable as JSON"):
        CL.read_tables()


# --- the walk -------------------------------------------------------------


class _FakeEOS:
    """An EOS3 whose selector has a real range and real limits.

    The limits are what matters: the walk uses Up/DownSelector precisely so it
    never sends an index the instrument does not have, and it detects each end
    by the index refusing to change.
    """

    def __init__(self, values, start=2):
        self._values = values          # index -> millimetres
        # Clamped, so a short table in one test cannot start out of range.
        self._index = max(0, min(start, len(values) - 1))
        self.mode = [4, "DIFF"]
        self.set_calls = []

    def GetFunctionMode(self):
        return self.mode

    def GetCurrentMagSelectorID(self):
        return [self._index, self._values[self._index]]

    def GetMagValue(self):
        v = self._values[self._index]
        return [v, "mm", f"{v} mm"]

    def UpSelector(self):
        self._index = min(self._index + 1, len(self._values) - 1)

    def DownSelector(self):
        self._index = max(self._index - 1, 0)

    def SetSelector(self, index):
        self.set_calls.append(index)
        self._index = max(0, min(int(index), len(self._values) - 1))


def _server(eos):
    from nimbus.servers.jeol.server import JEOLControl

    control = JEOLControl.__new__(JEOLControl)
    control._eos = eos
    return control


def test_the_walk_finds_every_setting_and_stops_at_the_limits():
    eos = _FakeEOS([150, 200, 250, 300, 400, 600, 1000, 1500])
    result = _server(eos).discover_camera_lengths()

    assert [e["value"] for e in result["table"]] == [
        150, 200, 250, 300, 400, 600, 1000, 1500
    ]
    assert [e["index"] for e in result["table"]] == list(range(8))
    assert result["started_at_index"] == 2
    # The whole point of stepping: no index is ever sent to the instrument.
    assert eos.set_calls == []


def test_the_walk_records_the_unit_the_instrument_reported():
    """`set_camera_length_mm` assumes millimetres; if the instrument says
    otherwise that has to be visible rather than silently assumed."""
    eos = _FakeEOS([250, 300])
    table = _server(eos).discover_camera_lengths()["table"]
    assert {e["unit"] for e in table} == {"mm"}


# --- the mode guard -------------------------------------------------------


def test_discovery_refuses_outside_a_diffraction_mode():
    eos = _FakeEOS([250, 300])
    eos.mode = [0, "MAG"]
    with pytest.raises(RuntimeError, match="requires a diffraction mode"):
        _server(eos).discover_camera_lengths()


def test_setting_refuses_outside_a_diffraction_mode():
    """SetSelector in MAG changes the magnification. A sweep run in the wrong
    mode would archive images that are not diffraction patterns."""
    eos = _FakeEOS([250, 300])
    eos.mode = [0, "MAG"]
    with pytest.raises(RuntimeError, match="requires a diffraction mode"):
        _server(eos).set_camera_length_index(1)
    assert eos.set_calls == [], "nothing may reach the optics after a refusal"


def test_the_refusal_names_the_mode_it_found():
    eos = _FakeEOS([250, 300])
    eos.mode = [0, "MAG"]
    with pytest.raises(RuntimeError) as excinfo:
        _server(eos).set_camera_length_index(1)
    assert "MAG" in str(excinfo.value)


# --- setting --------------------------------------------------------------


def test_setting_reports_the_value_read_back_not_the_request():
    """The archive wants millimetres and SetSelector takes an index, so the
    value comes from the instrument afterwards — the discipline the exposure
    ladder forced, where the setter's reply was an index."""
    eos = _FakeEOS([250, 300, 1500])
    reply = _server(eos).set_camera_length_index(2)
    assert reply["index"] == 2
    assert reply["value"] == 1500
    assert reply["unit"] == "mm"


def test_the_settle_time_is_recorded():
    """Whether the lens needs one is unmeasured, so a pattern taken too soon
    has to be identifiable afterwards."""
    eos = _FakeEOS([250, 300])
    reply = _server(eos).set_camera_length_index(1, settle_s=0.01)
    assert reply["settle_s"] == 0.01


def test_a_clamped_index_is_reported_rather_than_assumed():
    """If the instrument does not go where it was asked, the reply says where
    it actually is."""
    eos = _FakeEOS([250, 300])
    reply = _server(eos).set_camera_length_index(99)
    assert reply["requested_index"] == 99
    assert reply["index"] == 1, "clamped by the instrument"


def test_the_camera_length_is_not_restored_afterwards():
    """Unlike spot size and dispersion, which nimbus changes incidentally and
    hands back. Here it IS the experiment's variable, and resetting after each
    step would undo the sweep."""
    eos = _FakeEOS([250, 300, 1500], start=0)
    _server(eos).set_camera_length_index(2)
    assert eos.GetCurrentMagSelectorID()[0] == 2


# --- the limit, as the instrument actually signals it ----------------------
#
# Measured 2026-09-03 on the F200. The first walk died with a bare
# `TEMError: [EOS] An error was returned from the equipment`; TEM Center's GUI
# showed the real thing:
#
#   Kind=65538, MethodName=SetMagCamLenghtRel, Message=Limit and Rounded
#
# SetMagCamLenghtRel is the relative move Up/DownSelector perform, so the
# instrument RAISES at the end of the range rather than declining to move. That
# is a better signal than an unchanging index — it is unambiguous — but the walk
# was written expecting silence and died at the one place it was meant to stop.


class _LimitingEOS(_FakeEOS):
    """Raises at the ends, the way the F200 does."""

    def UpSelector(self):
        if self._index >= len(self._values) - 1:
            raise RuntimeError(
                "[EOS] [TEMExceptionInfo]Kind=65538, "
                "MethodName=SetMagCamLenghtRel, Message=Limit and Rounded"
            )
        self._index += 1

    def DownSelector(self):
        if self._index <= 0:
            raise RuntimeError(
                "[EOS] [TEMExceptionInfo]Kind=65538, "
                "MethodName=SetMagCamLenghtRel, Message=Limit and Rounded"
            )
        self._index -= 1


def test_the_walk_completes_when_the_limit_raises():
    eos = _LimitingEOS([150, 200, 250, 300, 400, 600, 1000, 1500])
    table = _server(eos).discover_camera_lengths()["table"]
    assert [e["value"] for e in table] == [
        150, 200, 250, 300, 400, 600, 1000, 1500
    ]


def test_the_top_of_the_range_is_recorded_before_the_step_that_fails():
    """The entry is appended before stepping, or the longest camera length —
    the one a calibration most wants — would be missing from the table."""
    eos = _LimitingEOS([250, 300, 1500])
    table = _server(eos).discover_camera_lengths()["table"]
    assert table[-1]["value"] == 1500


def test_a_step_that_raises_without_moving_ends_the_walk_whatever_it_says():
    """The message cannot be used, so it is not consulted.

    Keying on the text was tried first and failed on the instrument: the walk
    reported "DownSelector() failed ... and not with a range limit" for what was
    unambiguously the bottom of the range.

    Starting at index 0 mirrors the F200, which was already at its shortest
    camera length (60 mm) when this was run — so the very first step was
    downward into the floor.
    """
    eos = _LimitingEOS([250, 300], start=0)

    def refuses_without_moving():
        raise RuntimeError("[EOS] An error was returned from the equipment.")

    eos.DownSelector = refuses_without_moving
    result = _server(eos).discover_camera_lengths()
    assert [e["value"] for e in result["table"]] == [250, 300]


def test_a_step_that_raises_but_moves_does_not_end_the_walk():
    """"Rounded" means the instrument may move you to a real setting AND
    complain about it. Treating any raise as the end would truncate the table
    at the first rounded step."""
    eos = _LimitingEOS([250, 300, 1500])
    moved = []

    real_up = eos.UpSelector

    def moves_and_complains():
        real_up()
        moved.append(1)
        raise RuntimeError("[EOS] An error was returned from the equipment.")

    eos.UpSelector = moves_and_complains
    result = _server(eos).discover_camera_lengths()
    assert len(result["table"]) > 1, "a rounded step must not end the walk"


def test_what_the_selector_said_is_reported_with_the_table():
    """A short table and a broken selector look identical otherwise."""
    eos = _LimitingEOS([250, 300])
    notes = _server(eos).discover_camera_lengths()["selector_notes"]
    assert notes, "the end-of-range messages are the only evidence there is"
    assert any("stopped at index" in n for n in notes)


def test_a_failing_selector_read_names_itself():
    eos = _LimitingEOS([250, 300])

    def broken():
        raise RuntimeError("[EOS] equipment fault")

    eos.GetCurrentMagSelectorID = broken
    with pytest.raises(RuntimeError, match="GetCurrentMagSelectorID"):
        _server(eos).discover_camera_lengths()


def test_the_mode_read_names_itself_when_the_equipment_refuses():
    """`GetFunctionMode` and `GetMagValue` were the two calls left unwrapped,
    and between them they account for every bare TEMError the walk can still
    produce. Both cost a session to identify by hand."""
    eos = _LimitingEOS([250, 300])

    def broken():
        raise RuntimeError("[EOS] An error was returned from the equipment.")

    eos.GetFunctionMode = broken
    with pytest.raises(RuntimeError, match="GetFunctionMode.. failed"):
        _server(eos).discover_camera_lengths()


def test_the_value_read_names_itself_when_the_equipment_refuses():
    eos = _LimitingEOS([250, 300])

    def broken():
        raise RuntimeError("[EOS] An error was returned from the equipment.")

    eos.GetMagValue = broken
    with pytest.raises(RuntimeError, match="GetMagValue.. failed"):
        _server(eos).discover_camera_lengths()
