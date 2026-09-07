"""SAED: a diffraction pattern in TEM mode, with no survey and no beam parking.

**Not point ED.** `run_point_ed` rasters a HAADF survey and parks the beam at a
position inside it; the survey is what makes the pattern locatable and the
position is the experiment's variable, which is what 4D-STEM extends.

SAED has neither. Illumination is parallel, nothing is scanned, and the region
comes from the selected-area aperture and the stage — both set by hand before
nimbus is asked for anything. Calling `run_point_ed` here would try to raster a
survey in a mode that has no raster.
"""

from __future__ import annotations

import pytest

from nimbus.experiments.saed import run_saed
from nimbus.microscopes.mock import MockMicroscope


class TEMMock(MockMicroscope):
    """A mock in a diffraction mode, which the plain mock is not."""

    mode = "DIFF"

    def get_instrument_state(self):
        state = super().get_instrument_state()
        state["function_mode"] = self.mode
        return state


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("NIMBUS_MATERIALS_FILE", str(tmp_path / "m.txt"))
    (tmp_path / "m.txt").write_text("magical: Au\n")
    monkeypatch.setenv("NIMBUS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NIMBUS_OPERATOR", "Test")
    monkeypatch.setenv("NIMBUS_INSTITUTE_CODE", "fkf")
    from nimbus.metadata.conventions import reload_materials
    reload_materials()
    yield tmp_path
    reload_materials()


SAMPLE = "fkf-magical-20260907-01"


# --- the mode guard -------------------------------------------------------


def test_it_refuses_outside_a_diffraction_mode(site):
    """A pattern acquired in an imaging mode is an image, and an archive that
    called it diffraction would not be detectably wrong afterwards."""
    scope = TEMMock()
    scope.mode = "SM-MAG"
    with pytest.raises(RuntimeError, match="not a diffraction mode"):
        run_saed(scope, sample_id=SAMPLE, exposure=0.1)


def test_the_refusal_names_the_mode_it_found(site):
    scope = TEMMock()
    scope.mode = "SM-MAG"
    with pytest.raises(RuntimeError) as excinfo:
        run_saed(scope, sample_id=SAMPLE, exposure=0.1)
    assert "SM-MAG" in str(excinfo.value)


def test_the_refusal_says_nimbus_will_not_switch_it(site):
    """Otherwise the obvious next question is "why not just change it?", and
    the answer — that nimbus reads modes and does not set them — is the design
    rule rather than a missing feature."""
    scope = TEMMock()
    scope.mode = "MAG"
    with pytest.raises(RuntimeError, match="does not change it"):
        run_saed(scope, sample_id=SAMPLE, exposure=0.1)


def test_an_instrument_that_does_not_report_a_mode_is_not_blocked(site):
    """State readable, mode absent — a server that predates the mode field, or
    a vendor that does not expose one.

    An honest unknown, not a licence to proceed silently. Refusing on a check
    that could not run is the failure the capability probes already avoid: a
    check that errored is not evidence the mode is wrong.
    """
    scope = TEMMock()
    scope.mode = None            # state comes back, without a function_mode
    run_saed(scope, sample_id=SAMPLE, exposure=0.1)      # must not raise


# --- what it acquires -----------------------------------------------------


def test_it_archives_a_pattern(site):
    result = run_saed(TEMMock(), sample_id=SAMPLE, exposure=0.1)
    assert result.diffraction.image.shape
    assert result.archive


def test_no_beam_position_is_recorded_because_none_was_used(site):
    """The distinguishing fact. A beam position here would be a value nothing
    set and nothing means — and in an archive, indistinguishable from one that
    was deliberately chosen."""
    result = run_saed(TEMMock(), sample_id=SAMPLE, exposure=0.1)
    assert "beam_position_m" not in result.metadata.get("parameters", {})


def test_the_record_says_how_the_region_was_chosen(site):
    """Otherwise "no beam position" reads as a missing field rather than as an
    inapplicable one."""
    result = run_saed(TEMMock(), sample_id=SAMPLE, exposure=0.1)
    assert "aperture" in result.metadata["parameters"]["region_selected_by"]


def test_it_refuses_an_instrument_with_no_camera(site):
    class NoCamera(MockMicroscope):
        acquire_ed = None

    with pytest.raises(TypeError, match="no diffraction camera"):
        run_saed(NoCamera(), sample_id=SAMPLE, exposure=0.1)


# --- the aperture ---------------------------------------------------------


def test_an_operator_supplied_aperture_is_marked_as_such(site):
    """`Apt3.GetSize(kind)` returns a 0-based INDEX into that aperture's
    positions, not micrometres — measured on the F200, 2026-09-07: SA at 50 µm
    reads 2, from [open, 100, 50, 20, 10]. A physical size can therefore only
    come from a person, and the archive must say so."""
    result = run_saed(TEMMock(), sample_id=SAMPLE, exposure=0.1,
                      aperture_um=50.0)
    params = result.metadata["parameters"]
    assert params["sa_aperture_um"] == 50.0
    assert params["sa_aperture_um_provenance"] == "operator"


def test_an_absent_aperture_is_absent_not_guessed(site):
    """Never inferred from the index. Inventing 50 µm from a 2 would put a
    plausible number in the record that nothing downstream could identify as
    fabricated."""
    result = run_saed(TEMMock(), sample_id=SAMPLE, exposure=0.1)
    assert "sa_aperture_um" not in result.metadata["parameters"]
