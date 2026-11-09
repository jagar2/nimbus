"""Condenser optics on the JEOL server: lenses through FLC, alignment deflectors.

The fakes reproduce what the F200 did on 2026-11-09: every setter returns
``None``; ``GetFLCInfo`` returns ``[state, value]``; ``SetFLCAbs`` puts the lens
under free control; ``SetFLCSw(id, 0)`` returns it to its preset. Function mode
names are the ones the instrument itself reported.
"""

from __future__ import annotations

import pytest


class _FakeLens:
    PRESET = {0: 0xE000, 1: 0x6AFA, 2: 0xB6C0, 3: 0x0000, 7: 0x8017}

    def __init__(self, drop=False):
        self.flc = {i: [0, v] for i, v in self.PRESET.items()}
        self.drop = drop
        self.writes = []

    def GetFLCInfo(self, lens_id):  # noqa: N802 - vendor spelling
        if lens_id not in self.flc:
            raise RuntimeError("TEMError: [Lens] An error was returned")
        return list(self.flc[lens_id])

    def SetFLCAbs(self, lens_id, value):  # noqa: N802
        self.writes.append(("SetFLCAbs", lens_id, value))
        if not self.drop:
            self.flc[lens_id] = [1, value]

    def SetFLCSw(self, lens_id, sw):  # noqa: N802
        self.writes.append(("SetFLCSw", lens_id, sw))
        if not self.drop and sw == 0:
            self.flc[lens_id] = [0, self.PRESET[lens_id]]


class _FakeDef:
    def __init__(self, drop=False):
        self.regs = {
            "CLA1": [0x7800, 0x7EE0], "CLA2": [0x6A90, 0x854C],
            "CLs": [0x8BE0, 0x80C0], "PLA": [0x8000, 0x8000], "SpotA": [0x93B8, 0x78E9],
        }
        self.drop = drop
        self.writes = []

    def __getattr__(self, attr):
        if attr.startswith("Get") and attr[3:] in self.regs:
            return lambda: list(self.regs[attr[3:]])
        if attr.startswith("Set") and attr[3:] in self.regs:
            def setter(x, y, reg=attr[3:]):
                self.writes.append((attr, x, y))
                if not self.drop:
                    self.regs[reg] = [x, y]
            return setter
        raise AttributeError(attr)


class _FakeEOS:
    _NAMES = {0: "Alignment", 2: "MAG"}  # what the F200 reports in STEM

    def __init__(self):
        self.index = 2

    def GetTemStemMode(self):  # noqa: N802
        return 1

    def GetFunctionMode(self):  # noqa: N802
        return [self.index, self._NAMES.get(self.index, "?")]

    def SelectFunctionMode(self, index):  # noqa: N802
        self.index = int(index)

    def GetSpotSize(self):  # noqa: N802
        return 9


def _server(lens=None, def3=None, eos=None):
    from nimbus.servers.jeol.server import JEOLControl

    control = JEOLControl.__new__(JEOLControl)
    control._lens = lens or _FakeLens()
    control._def3 = def3 or _FakeDef()
    control._eos = eos or _FakeEOS()
    control.get_detector_inserted = lambda: False
    return control


# --- reading ----------------------------------------------------------------


def test_optics_state_carries_flc_state_and_raw_dac_values():
    state = _server().get_optics_state()
    assert state["lenses"]["CL3"] == {"value": 0xB6C0, "flc": False}
    assert state["deflectors"]["BA1"] == [0x7800, 0x7EE0]
    assert state["deflectors"]["SPOT_A"] == [0x93B8, 0x78E9]
    assert state["spot_size_index"] == 9
    assert state["function_mode"]["name"] == "MAG"


def test_an_unreadable_lens_is_recorded_with_its_reason_not_dropped_silently():
    state = _server().get_optics_state()
    # The fake knows only five lens ids; the rest fail like the instrument.
    assert "lens:IL1" in state["unavailable"]
    assert "IL1" not in state["lenses"]
    assert "CL1" in state["lenses"]


# --- deflectors -------------------------------------------------------------


def test_a_deflector_write_is_proven_by_read_back():
    reply = _server().set_deflector("BA1", 0x7801, 0x7EE0)
    assert reply == {"name": "BA1", "before": [0x7800, 0x7EE0], "after": [0x7801, 0x7EE0]}


def test_a_dropped_deflector_write_raises_because_the_setter_says_nothing():
    with pytest.raises(RuntimeError, match="did not take"):
        _server(def3=_FakeDef(drop=True)).set_deflector("BA2", 0x6A91, 0x854C)


@pytest.mark.parametrize("name", ["SPOT_A", "SCAN1", "STEM_IS", "OLf", "ba1"])
def test_only_identified_deflectors_are_writable(name):
    def3 = _FakeDef()
    with pytest.raises(ValueError, match="not a writable deflector"):
        _server(def3=def3).set_deflector(name, 0x8000, 0x8000)
    assert def3.writes == []


@pytest.mark.parametrize("value", [-1, 0x10000, 1.5, True])
def test_values_outside_the_dac_range_are_refused_before_writing(value):
    def3 = _FakeDef()
    with pytest.raises(ValueError):
        _server(def3=def3).set_deflector("PLA", value, 0x8000)
    assert def3.writes == []


# --- lenses -----------------------------------------------------------------


def test_setting_a_lens_puts_it_under_free_control():
    reply = _server().set_lens_flc("CM", 0x0010)
    assert reply["before"] == {"value": 0x0000, "flc": False}
    assert reply["after"] == {"value": 0x0010, "flc": True}


def test_releasing_a_lens_returns_it_to_its_preset():
    server = _server()
    server.set_lens_flc("CL3", 0xB6F0)
    reply = server.release_lens_flc("CL3")
    assert reply["after"] == {"value": 0xB6C0, "flc": False}


def test_a_dropped_lens_write_raises():
    with pytest.raises(RuntimeError, match="did not take"):
        _server(lens=_FakeLens(drop=True)).set_lens_flc("CM", 0x0010)


@pytest.mark.parametrize("name", ["OLf", "OLc", "IL1", "PL1", "cl3"])
def test_only_condenser_lenses_are_writable(name):
    lens = _FakeLens()
    with pytest.raises(ValueError, match="not a lens this server writes"):
        _server(lens=lens).set_lens_flc(name, 0x8000)
    assert lens.writes == []


# --- function mode names the F200 actually reports ---------------------------


def test_alignment_is_accepted_by_the_name_the_instrument_reports():
    eos = _FakeEOS()
    reply = _server(eos=eos).select_function_mode("Alignment")
    assert eos.index == 0
    assert reply["name"] == "Alignment"


def test_mag_in_stem_resolves_to_index_two():
    eos = _FakeEOS()
    eos.index = 0
    _server(eos=eos).select_function_mode("MAG")
    assert eos.index == 2


def test_no_name_mismatch_warning_for_a_known_alias(capsys):
    eos = _FakeEOS()
    _server(eos=eos).select_function_mode("Align")
    assert "[WARN]" not in capsys.readouterr().out


def test_optics_reads_are_read_only_on_the_wire():
    from nimbus.servers.jeol.server import _READ_ONLY

    assert "get_optics_state" in _READ_ONLY
    for write in ("set_deflector", "set_lens_flc", "release_lens_flc"):
        assert write not in _READ_ONLY
