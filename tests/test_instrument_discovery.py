"""On-scope discovery: the Phase 3B ``[verify]`` checklist, as runnable blocks.

**These do not run anywhere by accident.** They need PyJEM importable *and*
``NIMBUS_ONSCOPE=1`` in the environment, so a stray ``pytest`` on the microscope
PC does nothing. Everything below is also self-contained — imports inside each
test — so a block can be lifted straight into a scratch script if you would
rather not run pytest on that machine at all.

    # on the JEOL PC, in the environment that already has PyJEM
    set NIMBUS_ONSCOPE=1
    pytest tests/test_instrument_discovery.py -v -s

``-s`` matters: these *report* as much as they assert. The output is the
deliverable — paste it back and it settles the model class, the defocus
decision and the pixel-size accessor.

**Safety.** By default this file only ever *reads*. Nothing calls a setter,
nothing on the ``SAFETY.md`` DO NOT TOUCH list is touched, the stage does not
move and the beam is not blanked or parked. Two checks genuinely need more than
a read — one acquisition, one stage move — and they sit behind a second flag,
``NIMBUS_ONSCOPE_ACTIVE=1``, so first contact with a new instrument stays
passive. Run the read-only set first, read the output, then decide.

Expect some of these to fail. Several accessor names in
``servers/jeol/server.py`` are unverified guesses, and finding out which are
wrong is the point — an error here is a result, not a problem.
"""

from __future__ import annotations

import os

import pytest

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NIMBUS_ONSCOPE") != "1",
        reason="on-scope only; set NIMBUS_ONSCOPE=1 on the microscope PC",
    ),
]

# Import PyJEM once, at collection, so a missing install skips rather than
# erroring on every test.
TEM3 = pytest.importorskip("PyJEM.TEM3", reason="PyJEM not installed here")


def _report(item: str, question: str, value) -> None:
    print(f"\n[checklist {item}] {question}\n    -> {value!r}")


active_only = pytest.mark.skipif(
    os.environ.get("NIMBUS_ONSCOPE_ACTIVE") != "1",
    reason="needs an acquisition or a stage move; set NIMBUS_ONSCOPE_ACTIVE=1",
)


# --- 1. the gun ----------------------------------------------------------


def test_01_gun_type():
    """Which gun does this F200 report?

    The single highest-value read. It settles three things at once: whether
    the declared model matches the instrument, whether
    GUN3.GetEmissionCurrentValue works (and therefore whether dose is
    recordable), and NXem's REQUIRED electron_source/emitter_type.

    Expected: 3 (generic FEG) or an ARM200F-family index (11, 12, 19, 20).
    """
    from PyJEM import TEM3

    gun_type = TEM3.GUN3().GetGunTypeEx()
    _report("1", "GUN3.GetGunTypeEx()", gun_type)

    from nimbus.microscopes.jeol.models import F200, emitter_type_for, gun_name_for

    print(f"    name        : {gun_name_for(int(gun_type))}")
    print(f"    emitter_type: {emitter_type_for(int(gun_type))}")
    print(f"    F200 expects: {sorted(F200.expected_gun_types)}")
    assert isinstance(gun_type, int)


def test_02_emission_current():
    """Does beam current read on this gun? Decides whether dose exists.

    Documented as "works for ARM200F". If this raises or returns something
    meaningless, the JEOL dose path does not exist and Phase 3B records a
    permanent null with the reason rather than a TODO.
    """
    from PyJEM import TEM3

    try:
        value = TEM3.GUN3().GetEmissionCurrentValue()
        _report("2", "GUN3.GetEmissionCurrentValue() [uA]", value)
    except Exception as exc:
        _report("2", "GUN3.GetEmissionCurrentValue() FAILED", f"{type(exc).__name__}: {exc}")
        pytest.skip("emission current unavailable on this gun — a real result")


# --- 4 & 5. defocus ------------------------------------------------------


def test_04_defocus_reads_and_its_relationship_to_the_lens_dacs():
    """What unit does GetDefocus return, and is it tied to the OL DACs?

    Undocumented in both the published docs and the shipped source. The
    vendor's own offline stub comments that the defocus value does *not*
    synchronise with Lens3's OLc/OLf — this checks that on real hardware,
    because it decides which quantity a calibration should target.

    Read-only: it records the numbers as they are. Establishing the *unit*
    needs a known focus change, which is an active step — see test 04b.
    """
    from PyJEM import TEM3

    eos, lens = TEM3.EOS3(), TEM3.Lens3()
    defocus = eos.GetDefocus()
    olc, olf = lens.GetOLc(), lens.GetOLf()
    _report("4", "EOS3.GetDefocus()", defocus)
    print(f"    Lens3.GetOLc(): {olc!r}   Lens3.GetOLf(): {olf!r}")
    print("    Change focus by a known amount and re-run to get the unit.")


@active_only
def test_04b_defocus_unit_via_a_known_change():
    """ACTIVE: nudges focus to calibrate the unit.

    Uses SetObjFocus, which is a *relative* knob step and the gentlest focus
    control available. Small value, and it steps back afterwards. Still an
    active change — run only when you are watching.
    """
    from PyJEM import TEM3

    eos = TEM3.EOS3()
    before = eos.GetDefocus()
    eos.SetObjFocus(10)
    after = eos.GetDefocus()
    eos.SetObjFocus(-10)  # step back
    restored = eos.GetDefocus()
    _report("4b", "GetDefocus before / after SetObjFocus(10) / restored",
            (before, after, restored))
    print(f"    delta per 10 knob steps: {after - before!r}")


# --- 6. pixel size -------------------------------------------------------


def test_06_pixel_size_inputs():
    """Metres per scan pixel. Currently the biggest blocker.

    _pixel_size_m returns None, so beam parking refuses and point EDS cannot
    run on JEOL at all. This looks for the inputs: a field of view and the
    scan width.

    The accessor name is a guess. If it raises, that is the finding — try the
    alternatives printed below and report which works.
    """
    from PyJEM import TEM3, detector

    eos = TEM3.EOS3()
    print(f"\n[checklist 6] candidates for field of view / scan size")
    for label, call in [
        ("EOS3.GetMagValue()", lambda: eos.GetMagValue()),
        ("EOS3.GetStemCamValue()", lambda: eos.GetStemCamValue()),
        ("EOS3.GetFunctionMode()", lambda: eos.GetFunctionMode()),
    ]:
        try:
            print(f"    {label:28} -> {call()!r}")
        except Exception as exc:
            print(f"    {label:28} -> FAILED {type(exc).__name__}: {exc}")

    try:
        names = detector.get_attached_detector()
        print(f"    attached detectors           -> {names!r}")
        det = detector.Detector(names[0])
        settings = det.get_detectorsetting()
        print(f"    detector settings keys       -> {sorted(settings)}")
        print(f"    ImagingArea                  -> {settings.get('ImagingArea')!r}")
        print(f"    ScanRotation                 -> {settings.get('ScanRotation')!r}")
        print(f"    ExposureTimeValue [us]       -> {settings.get('ExposureTimeValue')!r}")
    except Exception as exc:
        print(f"    detector settings            -> FAILED {type(exc).__name__}: {exc}")


# --- 7. frame orientation ------------------------------------------------


@active_only
def test_07_frame_orientation():
    """ACTIVE: one acquisition. Is the width-first reshape a transpose?

    JEOL's own shipped detector code reshapes (width, height). For a
    NON-SQUARE scan that is a transpose relative to the (rows, cols) nimbus
    assumes everywhere else, and it decides whether the beam lands on the
    feature you picked or its neighbour.

    Deliberately non-square (256x128) — a square scan cannot answer this.
    Use a specimen with an ASYMMETRIC recognisable feature and look at the
    saved array, or the shape alone may already tell you.
    """
    import numpy as np
    from PyJEM import detector

    names = detector.get_attached_detector()
    det = detector.Detector(names[0])
    det.set_imaging_area(Width=256, Height=128)
    det.set_scanmode(0)
    raw = det.snapshot_rawdata()

    flat = np.frombuffer(raw, dtype=np.dtype("<i2"))
    _report("7", "raw element count", flat.size)
    print(f"    as (width=256, height=128): {flat.reshape((256, 128)).shape}")
    print(f"    as (height=128, width=256): {flat.reshape((128, 256)).shape}")
    print("    Save both and see which is upright; that sets HAADF_ROT90_K.")


# --- 8. stage blocking ---------------------------------------------------


@active_only
def test_08_do_stage_setters_block():
    """ACTIVE: a small stage move. Do setters return before the move finishes?

    The JEOL server polls GetStatus to completion on the assumption they do
    not block. If they do block, that poll is harmless; if they do not and we
    removed it, acquisitions would happen mid-move.

    1 micron in X. Confirm the holder is safe to move before running.
    """
    import time

    from PyJEM import TEM3

    stage = TEM3.Stage3()
    before = list(stage.GetPos())
    status_immediately_after = list(stage.GetStatus())
    stage.SetXRel(1000.0)  # nanometres
    status_after_command = list(stage.GetStatus())
    time.sleep(2.0)
    settled = list(stage.GetStatus())
    after = list(stage.GetPos())

    _report("8", "GetStatus before / right after SetXRel / settled",
            (status_immediately_after, status_after_command, settled))
    print(f"    position before: {before!r}")
    print(f"    position after : {after!r}")
    print("    A '1' right after the command means non-blocking, so the "
          "server's poll loop is required.")

    stage.SetXRel(-1000.0)  # put it back


# --- 9. stage axes -------------------------------------------------------


def test_09_is_the_stage_five_or_six_axis():
    """GetPosEx is documented "ARM200F or later, 6-axis". Expected to fail here.

    A failure confirms HAS_SIX_AXIS_STAGE=False for the F200 model class.
    """
    from PyJEM import TEM3

    stage = TEM3.Stage3()
    _report("9", "Stage3.GetPos() [5-axis]", list(stage.GetPos()))
    try:
        print(f"    GetPosEx() [6-axis] -> {list(stage.GetPosEx())!r}")
    except Exception as exc:
        print(f"    GetPosEx() -> FAILED {type(exc).__name__}: {exc}  (expected on a 5-axis stage)")


# --- 10. EDS calibration -------------------------------------------------


def test_10_eds_energy_calibration_is_absent():
    """Confirms what the source already showed: PyJEM exposes no energy axis.

    dispersion_ev and offset_ev have to come from the EDS vendor software or a
    measured calibration. This checks the acquisition settings for anything
    that might serve, so the search can stop being re-run.
    """
    from PyJEM import eds

    try:
        settings = eds.acquisition.get_acquisition_settings()
        _report("10", "eds.acquisition.get_acquisition_settings()", settings)
        print("    SpectrumEnergyRange is a CHANNEL COUNT, not a calibration.")
    except Exception as exc:
        _report("10", "EDS settings FAILED", f"{type(exc).__name__}: {exc}")
        pytest.skip("EDS service unreachable — check the detector is enabled")


# --- 12. index-only fields -----------------------------------------------


def test_12_detector_gain_and_offset_are_indices():
    """Are contrast/brightness indices, or physical quantities?

    NXem wants physical values. If these are bare indices they are recorded as
    indices and not dressed up as something they are not.
    """
    from PyJEM import TEM3

    det3 = TEM3.Detector3()
    for label, call in [
        ("GetCont(0)", lambda: det3.GetCont(0)),
        ("GetBrt(0)", lambda: det3.GetBrt(0)),
        ("GetScreen()", lambda: det3.GetScreen()),
    ]:
        try:
            print(f"    Detector3.{label:14} -> {call()!r}")
        except Exception as exc:
            print(f"    Detector3.{label:14} -> FAILED {type(exc).__name__}: {exc}")


# --- the whole state sweep ----------------------------------------------


def test_99_full_instrument_state_sweep():
    """Every accessor the JEOL server tries, each isolated.

    The one that most directly closes the loop: it exercises exactly what
    servers/jeol/server.py::get_instrument_state does and reports which
    accessors are real and which were guesses. Whatever fails here becomes an
    explicit null with a reason rather than a wrong value.
    """
    from PyJEM import TEM3

    eos, ht, gun, scan, det3, lens = (
        TEM3.EOS3(), TEM3.HT3(), TEM3.GUN3(),
        TEM3.Scan3(), TEM3.Detector3(), TEM3.Lens3(),
    )
    checks = [
        ("magnification", lambda: eos.GetMagValue()),
        ("probe (spot size)", lambda: eos.GetSpotSize()),
        ("alpha", lambda: eos.GetAlpha()),
        ("probe mode", lambda: eos.GetProbeMode()),
        ("function mode", lambda: eos.GetFunctionMode()),
        ("TEM/STEM mode", lambda: eos.GetTemStemMode()),
        ("high tension [V]", lambda: ht.GetHtValue()),
        ("camera length", lambda: eos.GetStemCamValue()),
        ("defocus (raw)", lambda: eos.GetDefocus()),
        ("OL coarse", lambda: lens.GetOLc()),
        ("OL fine", lambda: lens.GetOLf()),
        ("emission current [uA]", lambda: gun.GetEmissionCurrentValue()),
        ("scan rotation [deg]", lambda: scan.GetRotationAngleEx()),
        ("detector contrast", lambda: det3.GetCont(0)),
        ("detector brightness", lambda: det3.GetBrt(0)),
        ("screen position", lambda: det3.GetScreen()),
    ]
    print("\n[checklist 99] full state sweep")
    working, failed = [], []
    for label, call in checks:
        try:
            print(f"    {label:24} -> {call()!r}")
            working.append(label)
        except Exception as exc:
            print(f"    {label:24} -> FAILED {type(exc).__name__}: {exc}")
            failed.append(label)
    print(f"\n    {len(working)} readable, {len(failed)} unavailable")
    if failed:
        print(f"    unavailable: {failed}")
