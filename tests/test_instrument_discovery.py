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

import datetime
import json
import os
import pathlib
import traceback

try:
    import pytest

    _HAS_PYTEST = True
except ImportError:  # pragma: no cover - microscope PC may not have pytest
    # Asking for an install on a new instrument, in order to answer questions
    # about that instrument, is backwards. Without pytest the file still runs
    # as a plain script; these stubs are only enough for the decorators and
    # the module to import.
    _HAS_PYTEST = False

    class _PytestStub:
        class mark:
            @staticmethod
            def skipif(condition, reason=""):
                def decorate(func):
                    func._skip_if = (condition, reason)
                    return func

                return decorate

        @staticmethod
        def fixture(*a, **kw):
            def decorate(func):
                return func

            return decorate

        @staticmethod
        def skip(reason=""):
            print(f"    SKIPPED: {reason}")

        @staticmethod
        def importorskip(name, reason=""):
            import importlib

            return importlib.import_module(name)

    pytest = _PytestStub()  # type: ignore[assignment]

# --- findings collector --------------------------------------------------
#
# Every _report call appends here, and the whole lot is written out at the end
# as one file. Scattered prints interleaved with pytest output are awkward to
# copy back accurately; a single file is not.
FINDINGS: list[dict] = []
REPORT_PATH = pathlib.Path(
    os.environ.get("NIMBUS_ONSCOPE_REPORT", "nimbus_onscope_report.txt")
)


def write_report() -> pathlib.Path:
    """Write everything collected so far to one file. Safe to call repeatedly."""
    lines = [
        "nimbus on-scope discovery report",
        f"written: {datetime.datetime.now().astimezone().isoformat()}",
        "=" * 70,
        "",
    ]
    for entry in FINDINGS:
        lines.append(f"[{entry['item']}] {entry['question']}")
        lines.append(f"    -> {entry['value']}")
        for extra in entry.get("detail", []):
            lines.append(f"    {extra}")
        lines.append("")
    lines += [
        "=" * 70,
        f"{len(FINDINGS)} findings.",
        "Paste this whole file back. Failures are results, not problems:",
        "several accessor names were guesses and this is how we learn which.",
    ]
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    return REPORT_PATH

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NIMBUS_ONSCOPE") != "1",
        reason="on-scope only; set NIMBUS_ONSCOPE=1 on the microscope PC",
    ),
    pytest.mark.skipif(
        not globals().get("_HAS_PYJEM", False),
        reason="PyJEM not importable here",
    ),
]

# Probed rather than importorskip'd: that raises at module level, which is
# right under pytest but crashes the plain-script path with a traceback. A
# missing PyJEM is an ordinary condition off-scope, not an error.
try:
    from PyJEM import TEM3 as _TEM3_PROBE  # noqa: F401

    _HAS_PYJEM = True
except Exception:  # pragma: no cover - the off-scope case
    _HAS_PYJEM = False


def _report(item: str, question: str, value) -> None:
    print(f"\n[checklist {item}] {question}\n    -> {value!r}")
    FINDINGS.append(
        {"item": item, "question": question, "value": repr(value), "detail": []}
    )


def _detail(line: str) -> None:
    """A supporting line, attached to the finding it belongs to."""
    print(f"    {line}")
    if FINDINGS:
        FINDINGS[-1].setdefault("detail", []).append(line)


def _try(item: str, label: str, call):
    """Call something that may not exist, and record either way.

    Several accessor names here are guesses; a failure is the finding.
    """
    try:
        value = call()
        _detail(f"{label:28} -> {value!r}")
        return value
    except Exception as exc:
        _detail(f"{label:28} -> FAILED {type(exc).__name__}: {exc}")
        return None


def _is_inserted(state):
    """Interpret whatever ``get_insert_state()`` returned as a boolean.

    **Measured on the F200, 2026-08-17: it returns the STRING ``'True'`` or
    ``'False'``.** Not a bool, not the ``{'Inserted': ...}`` dict this code
    originally assumed. Both readings were captured back to back, with the
    detector physically in and then physically out, so this is not inference.

    That matters because ``bool('False')`` is ``True`` — a non-empty string is
    truthy — so the obvious version of this reports a retracted detector as
    inserted, and reports it confidently. It would have said INSERTED in both
    reports, and the run that inserts before acquiring would have skipped the
    insert and failed exactly as the last two sessions did.

    Every shape is handled rather than only the observed one: the vendor is
    free to change this, and the failure is silent in the direction that
    matters.
    """
    if isinstance(state, dict):
        state = state.get("Inserted", state.get("inserted"))
    if isinstance(state, str):
        return state.strip().lower() in {"true", "1", "yes", "inserted", "in"}
    return bool(state)


def _haadf_detector(item: str, *, insert: bool = False):
    """The HAADF, chosen **by name**, optionally inserted first.

    ``detector.get_attached_detector()[0]`` was used before, which is whatever
    the service happens to list first — on this instrument that has never been
    verified to be the HAADF, and acquiring through the wrong detector produces
    a frame that looks entirely plausible and answers a different question.

    ``insert`` moves the detector, so only pass it from an active check.
    Returns ``(detector, name)`` or ``(None, None)``, having already reported
    why if it could not.
    """
    from PyJEM import detector as detector_mod

    names = detector_mod.get_attached_detector()
    _detail(f"{'attached detectors':28} -> {names!r}")

    name = next((n for n in ("HAADF", "ADF", "DF") if n in names), None)
    if name is None:
        _detail(f"no HAADF-like detector among {names!r} — cannot continue")
        return None, None

    det = detector_mod.Detector(name)
    _detail(f"{'using detector':28} -> {name!r}")

    if insert:
        state = _try(item, f"{name}.get_insert_state()", det.get_insert_state)
        inserted = _is_inserted(state)
        if not inserted:
            _detail(f"{name} is retracted — inserting it")
            _try(item, f"{name}.insert()", det.insert)
        else:
            _detail(f"{name} already inserted")

    return det, name


def _save_array(name, arr):
    """Write an array as .npy, and a PNG beside it when PIL is available."""
    import numpy as np

    try:
        np.save(REPORT_PATH.parent / f"{name}.npy", arr)
        _detail(f"saved {name}.npy")
    except Exception as exc:
        _detail(f"could not save {name}.npy: {type(exc).__name__}: {exc}")
    try:
        from PIL import Image

        scaled = arr.astype(np.float64)
        span = scaled.max() - scaled.min()
        scaled = (scaled - scaled.min()) / (span if span else 1.0) * 255.0
        Image.fromarray(scaled.astype(np.uint8)).save(REPORT_PATH.parent / f"{name}.png")
        _detail(f"saved {name}.png")
    except Exception as exc:
        _detail(f"no PNG ({type(exc).__name__}) - the .npy is the record")


_active_skipif = pytest.mark.skipif(
    os.environ.get("NIMBUS_ONSCOPE_ACTIVE") != "1",
    reason="needs an acquisition or a stage move; set NIMBUS_ONSCOPE_ACTIVE=1",
)


def active_only(func):
    """Mark a check that does more than read, and gate it under **both** runners.

    The pytest mark alone is not enough. The plain-script path in ``_main`` is
    the one actually used on the microscope PC — the vjem environment may have
    no pytest — and it cannot see pytest marks, so it used to recognise active
    checks by matching substrings of their names.

    A new active check therefore ran **unguarded** as a script unless someone
    remembered to extend that list. For a check that moves the stage, forgetting
    means an uncommanded move on a machine holding someone's specimen. Setting
    an attribute the runner reads makes the gate travel with the decorator,
    which is the only version of this that stays true as checks are added.
    """
    func._onscope_active = True
    return _active_skipif(func)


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

    # Inlined rather than imported from nimbus: this file must run on a
    # microscope PC where nothing is installed but PyJEM.
    known = {
        1: "W", 2: "LaB6", 3: "FEG",
        11: "TFEG (ARM200F)", 12: "CFEG (ARM200F)",
        13: "TFEG (ARM300F)", 14: "CFEG (ARM300F)",
        19: "TFEG (ARM200F Slim)", 20: "CFEG (ARM200F Slim)",
    }
    _detail(f"name        : {known.get(int(gun_type), 'UNKNOWN — report this')}")
    _detail("F200 expects: [3, 11, 12, 19, 20]")
    if int(gun_type) in (11, 12, 19, 20):
        _detail("ARM200F-family gun: emission current expected to work, so dose")
    elif int(gun_type) == 3:
        _detail("generic FEG: emission current UNCONFIRMED — see checklist 2")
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
    _detail(f"{'Lens3.GetOLc()':28} -> {olc!r}")
    _detail(f"{'Lens3.GetOLf()':28} -> {olf!r}")
    _detail("unit still unknown; needs the active check 04b")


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
    _detail(f"{'delta per 10 knob steps':28} -> {after - before!r}")
    _detail(f"{'restored exactly?':28} -> {restored == before}")


# --- 6. pixel size -------------------------------------------------------


def test_05_detector_insertion_state():
    """Is the HAADF actually in the beam path?

    **The check that should have existed two sessions ago.** ``test_07`` has
    failed twice with ``Select Detector is not Active!``, and the cause was
    assumed to be a retracted detector — never established. That string admits
    at least four readings: retracted; inserted but not selected; selected but
    not enabled; or a scan-mode problem (the settings dump showed
    ``scanMode = 1``, Spot).

    This is a read. ``get_insert_state()`` was never called by anything, which
    is why the question stayed open through two instrument sessions.

    **If this reports Inserted: True, insertion was never the problem** and the
    real cause is still unfound — which is the more valuable outcome, because
    it falsifies the standing hypothesis instead of confirming it.
    """
    from PyJEM import detector

    _report("5", "HAADF insertion state", "see detail below")

    names = _try("5", "get_attached_detector()", detector.get_attached_detector)
    if not names:
        _detail("no detectors attached — nothing to check")
        return

    for wanted in ("HAADF", "ADF", "DF"):
        if wanted in names:
            det = detector.Detector(wanted)
            state = _try("5", f"{wanted}.get_insert_state()", det.get_insert_state)

            # Guarded on the dict shape alone until 2026-08-17, so on the real
            # instrument — which returns the string 'True' or 'False' — this
            # branch never ran and the check produced no verdict at all. The
            # raw value from _try above is the only reason the run was still
            # useful. Interpret every shape, and say which one arrived.
            _detail(f"{'returned type':28} -> {type(state).__name__}")
            inserted = _is_inserted(state)
            _detail(f"{'=> INSERTED' if inserted else '=> RETRACTED':28} ({wanted})")
            if not inserted:
                _detail("test_07 will fail unless this is inserted; the active")
                _detail("checks now insert it themselves before acquiring.")
            else:
                _detail("insertion is NOT the cause of the test_07 failures —")
                _detail("look at detector SELECTION or scanMode instead")
            break
    else:
        _detail(f"no HAADF-like detector among {names!r}")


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
    _report("6", "candidates for field of view / scan size", "see detail below")
    for label, call in [
        ("EOS3.GetMagValue()", lambda: eos.GetMagValue()),
        ("EOS3.GetStemCamValue()", lambda: eos.GetStemCamValue()),
        ("EOS3.GetFunctionMode()", lambda: eos.GetFunctionMode()),
    ]:
        _try("6", label, call)

    try:
        names = detector.get_attached_detector()
        _detail(f"{'attached detectors':28} -> {names!r}")
        det = detector.Detector(names[0])
        settings = det.get_detectorsetting()
        # EVERY value, not a hand-picked subset. Twice now a key has been named
        # as the thing to check and then not actually dumped, because the list
        # of interesting keys was decided before the settings were seen. The
        # dump is ~36 lines; that is cheaper than another session.
        _detail(f"{'detector settings (all)':28} ->")
        for key in sorted(settings):
            _detail(f"    {key:34} = {settings[key]!r}")

        # OutputImageInformation.PixelsPerMeter is the scale PyJEM does expose.
        # The open question is WHICH PLANE it refers to. Taken as a specimen
        # scale, 2560 px/m would mean 390 um pixels, which is absurd for STEM -
        # so it is almost certainly the IMAGE-PLANE (print/display) resolution,
        # and the specimen scale is that divided by the magnification:
        #
        #     specimen_pixel_m = 1 / (PixelsPerMeter * magnification)
        #
        # Both candidates are printed so one FEMTUS scale bar settles it.
        try:
            ppm = (settings.get("OutputImageInformation") or {}).get("PixelsPerMeter")
            mag = float(eos.GetMagValue()[0])
            if ppm:
                horiz = float(ppm.get("Horizontal"))
                naive = 1.0 / horiz
                derived = naive / mag if mag else None
                _detail(f"{'PixelsPerMeter.Horizontal':28} -> {horiz!r}")
                _detail(f"{'if SPECIMEN scale':28} -> {naive:.3e} m/px  (sanity-check this)")
                _detail(f"{'if IMAGE-PLANE scale':28} -> {derived:.3e} m/px at {mag:g}x")
                if derived:
                    _detail(f"{'=> FOV across 512 px':28} -> {derived * 512:.3e} m")
                _detail("COMPARE AGAINST A FEMTUS SCALE BAR AT THIS MAGNIFICATION")
        except Exception as exc:
            _detail(f"PixelsPerMeter arithmetic failed: {type(exc).__name__}: {exc}")
    except Exception as exc:
        _detail(f"{'detector settings':28} -> FAILED {type(exc).__name__}: {exc}")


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

    _report("7", "frame orientation: width-first or height-first", "see detail")

    # By name, and inserted if it is not. Two sessions were lost to
    # "Select Detector is not Active!" with the cause never established;
    # inserting first removes one of the four candidate explanations before
    # the acquisition rather than after it. Permitted since 4736d53.
    det, _name = _haadf_detector("7", insert=True)
    if det is None:
        return

    det.set_imaging_area(Width=256, Height=128)
    det.set_scanmode(0)
    raw = det.snapshot_rawdata()

    # Documented to return bytes. On the F200 in TEM mode it returned a *dict*
    # (recorded 2026-08-11), which is why this reports the type before assuming
    # it. servers/jeol/server.py::_decode_frame has the same assumption and the
    # same bug; the keys captured here are what it needs to be written against.
    _detail(
        f"snapshot_rawdata() returned {type(raw).__name__}: "
        + (repr(sorted(raw)) if isinstance(raw, dict) else f"{len(raw)} bytes")
    )
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        if isinstance(raw, dict):
            for key, value in raw.items():
                _detail(f"  {key:24} -> {type(value).__name__}  {str(value)[:60]}")
        _detail("not a buffer — the server's decode path must handle this shape")
        return

    flat = np.frombuffer(raw, dtype=np.dtype("<i2"))
    _detail(f"{'raw element count':28} -> {flat.size}")

    # Both reshapes are VALID for 256x128 - 32768 elements either way - so the
    # shape proves nothing and this has to be decided on content.
    #
    # Score each candidate by ISOTROPY: real micrographs are roughly as rough
    # across as down, while a mis-folded buffer is strongly anisotropic.
    #
    # **This is a screen, not a proof, and it is asymmetric.** Folding a
    # (256,128) buffer into (128,256) merges *adjacent* scan lines, which stays
    # locally smooth and scores almost as well as the truth (validated offline:
    # ~19x separation in one direction, ~1.1x in the other). So a large ratio
    # is trustworthy and a ratio near 1 is NOT an answer - that is what the
    # saved images are for.
    def roughness(arr, axis):
        return float(np.abs(np.diff(arr.astype(np.float64), axis=axis)).mean())

    def isotropy(arr):
        vert, horiz = roughness(arr, 0), roughness(arr, 1)
        return max(vert, horiz) / max(min(vert, horiz), 1e-9)

    as_wh = flat.reshape((256, 128))   # width-first, JEOL's own convention
    as_hw = flat.reshape((128, 256))   # height-first, row-major (rows, cols)
    iso_wh, iso_hw = isotropy(as_wh), isotropy(as_hw)

    _detail(f"{'isotropy (256,128) w-first':28} -> {iso_wh:.2f}  (1.0 = image-like)")
    _detail(f"{'isotropy (128,256) h-first':28} -> {iso_hw:.2f}")

    ratio = max(iso_wh, iso_hw) / max(min(iso_wh, iso_hw), 1e-9)
    winner = "(width, height)" if iso_wh < iso_hw else "(height, width)"
    if ratio >= 3.0:
        _detail(f"VERDICT: {winner} - separation {ratio:.1f}x, trustworthy")
        if winner == "(height, width)":
            _detail("=> server _decode_frame's width-first reshape is WRONG")
        else:
            _detail("=> JEOL's width-first convention holds; server is correct")
    else:
        _detail(f"VERDICT: INCONCLUSIVE - separation only {ratio:.2f}x")
        _detail("leans " + winner + ", but decide from the saved images, not this")

    # Saved so the verdict can be checked by eye, and so the arrays can be
    # looked at off-instrument if the measure is ambiguous.
    _save_array("frame_width_first", as_wh)
    _save_array("frame_height_first", as_hw)


def test_06b_pixel_size_scales_with_magnification():
    """Read-only. Does the pixel size vary as **1/magnification**?

    ``1/(PixelsPerMeter x magnification)`` was confirmed against a FEMTUS scale
    bar to 0.11% — at **one** magnification, 50 000x. Agreement at a single
    point confirms the constant, not the *form*: any model of the shape
    ``C/mag**n`` can be made to fit one measurement by choosing C.

    That distinction is not academic here. The last pixel-size error came from
    reading a ratio of 1.998 as a physical factor of two, inventing a 0.100 m
    reference plane to explain it, and "correcting" a model that was right. The
    missing information was the image size. A second magnification is the
    cheapest possible guard against repeating that: this is a read, it needs no
    beam, and if PixelsPerMeter is constant across magnifications then the
    1/mag form holds and no scale bar is needed to check it.

    Purely a read of reported values — it changes no instrument setting. To
    sample a second magnification, change it **by hand** and run this again;
    the two reports can then be compared.
    """
    from PyJEM import TEM3

    eos = TEM3.EOS3()
    _report("6b", "pixel-size scaling with magnification", "see detail below")

    mag = _try("6b", "EOS3.GetMagValue()", eos.GetMagValue)
    det, _name = _haadf_detector("6b")
    if det is None:
        return

    settings = _try("6b", "get_detectorsetting()", det.get_detectorsetting) or {}
    info = settings.get("OutputImageInformation") or {}
    ppm = info.get("PixelsPerMeter") or {}

    _detail(f"{'magnification':28} -> {mag!r}")
    _detail(f"{'PixelsPerMeter':28} -> {ppm!r}")
    _detail(f"{'ImagingArea':28} -> {settings.get('ImagingArea')!r}")

    try:
        horizontal = float(ppm.get("Horizontal"))
        magnitude = float(mag[0]) if isinstance(mag, (list, tuple)) else float(mag)
        pixel_m = 1.0 / (horizontal * magnitude)
        _detail(f"{'=> pixel size':28} -> {pixel_m:.4e} m/px at {magnitude:g}x")
        _detail(f"{'=> FOV across 512 px':28} -> {pixel_m * 512:.4e} m")
        _detail("")
        _detail("RUN THIS AT TWO MAGNIFICATIONS (e.g. 50k and 100k).")
        _detail("If PixelsPerMeter is IDENTICAL at both, the 1/mag form holds")
        _detail("and the model is confirmed as a form, not only at a point.")
        _detail("If it CHANGES with magnification, the form is wrong and the")
        _detail("single-point agreement at 50k was a coincidence of fitting.")
    except (TypeError, ValueError, KeyError, ZeroDivisionError) as exc:
        _detail(f"could not compute: {type(exc).__name__}: {exc}")


# --- 7b. which way is up -------------------------------------------------


def _peak_shift(first, second):
    """Displacement of ``second`` relative to ``first``, in pixels.

    Plain-numpy phase correlation. ``skimage.registration`` does this better,
    but nothing outside PyJEM and numpy may be assumed on the microscope PC,
    and adding an install to a locked-down instrument machine in order to run
    one measurement is how a session gets spent on packaging.

    Whole-pixel precision only, which is ample: the shift is deliberately made
    tens of pixels wide.
    """
    import numpy as np

    a = first.astype(np.float64)
    b = second.astype(np.float64)
    a -= a.mean()
    b -= b.mean()

    spectrum = np.fft.fft2(a) * np.conj(np.fft.fft2(b))
    magnitude = np.abs(spectrum)
    correlation = np.fft.ifft2(spectrum / np.where(magnitude == 0, 1.0, magnitude))
    peak = np.unravel_index(np.argmax(np.abs(correlation)), correlation.shape)

    # Wrap to a signed shift: a peak near the far edge is a small negative one.
    rows, cols = a.shape
    row = peak[0] - rows if peak[0] > rows // 2 else peak[0]
    col = peak[1] - cols if peak[1] > cols // 2 else peak[1]
    return int(row), int(col), float(np.abs(correlation).max())


@active_only
def test_07b_orientation_by_stage_shift():
    """ACTIVE: two acquisitions and a stage move. **Which image axis is stage X?**

    This is the measurement that produces ``ModelSpec.haadf_rot90_k``, and it
    is the last thing blocking automated targeting: every experiment that picks
    a feature and points the beam at it — particle_loop, point_eds,
    eds_map_scan — converts image pixels to beam coordinates through
    ``geometry.pixel_to_beam_position_m``, which needs to know how the frame is
    oriented relative to the instrument.

    Method: acquire, move the stage a known distance in +X, acquire again, and
    phase-correlate. The feature moves by a known amount in a known direction,
    so the axis it moves along and the sign it moves in are read straight off
    the result.

    Why not the asymmetric-feature method the brief proposed: that needs a
    specimen which happens to have an unambiguous asymmetric feature, it is
    judged by eye, and it answers "which way does this look" rather than "where
    will the beam go". This answers the second question, which is the one the
    code asks. It also works on a featureless-looking region, provided there is
    enough texture to correlate.

    **Interpretation** (stage +X, so the image content moves by -X):

    * shift mostly in **rows** -> stage X runs down the image
    * shift mostly in **cols** -> stage X runs across the image
    * the **sign** distinguishes k=0 from k=2, and k=1 from k=3

    Needs a region with visible texture. A blank area correlates to nothing and
    the confidence figure will say so.
    """
    import time

    import numpy as np
    from PyJEM import TEM3

    _report("7b", "which image axis does stage +X move along", "see detail below")

    det, _name = _haadf_detector("7b", insert=True)
    if det is None:
        return

    # Square here on purpose. test_07 settles the reshape with a non-square
    # frame; mixing both questions into one acquisition means neither answer
    # is clean if the reshape turns out to be wrong.
    size = 256
    det.set_imaging_area(Width=size, Height=size)
    det.set_scanmode(0)

    def grab(label):
        raw = det.snapshot_rawdata()
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            _detail(f"{label}: snapshot_rawdata returned {type(raw).__name__}: {raw!r}")
            return None
        return np.frombuffer(raw, dtype=np.dtype("<i2")).reshape((size, size))

    before = grab("before")
    if before is None:
        _detail("no frame — resolve test_07 first, this check depends on it")
        return

    # 1 micron, in nanometres. Large enough to be unambiguous against
    # correlation noise, small enough to keep most of the field in common.
    shift_nm = 1000.0
    stage = TEM3.Stage3()
    start = list(stage.GetPos())
    stage.SetXRel(shift_nm)
    time.sleep(3.0)
    moved = list(stage.GetPos())
    actual_nm = moved[0] - start[0]
    _detail(f"{'commanded dX':28} -> {shift_nm} nm")
    _detail(f"{'actual dX (GetPos)':28} -> {actual_nm} nm")

    after = grab("after")

    # Move back before anything else can fail, so the stage is left where it
    # was found even if the analysis below raises.
    stage.SetXRel(-shift_nm)
    time.sleep(3.0)
    _detail(f"{'returned to':28} -> {list(stage.GetPos())!r}")

    if after is None:
        return

    _save_array("orientation_before", before)
    _save_array("orientation_after", after)

    row, col, confidence = _peak_shift(before, after)
    _detail(f"{'image shift (row, col)':28} -> ({row}, {col}) px")
    _detail(f"{'correlation confidence':28} -> {confidence:.4f}  (>0.05 is usable)")

    if confidence < 0.05:
        _detail("TOO WEAK — featureless region? Move to somewhere with texture")
        _detail("and re-run. Do not read the axis result below.")
        return

    if abs(row) < 3 and abs(col) < 3:
        _detail("no detectable shift: was the stage move too small, or blocked?")
        return

    axis = "ROWS (down the image)" if abs(row) > abs(col) else "COLS (across the image)"
    magnitude = abs(row) if abs(row) > abs(col) else abs(col)
    sign = "+" if (row if abs(row) > abs(col) else col) > 0 else "-"
    _detail(f"=> stage +X moves image content along {axis}, sign {sign}")

    # A pixel size falls out for free, and it is an independent check on
    # test_06's PixelsPerMeter arithmetic — a different route to the same
    # number, from a physical displacement rather than a reported constant.
    if magnitude:
        implied_m = (abs(actual_nm) * 1e-9) / magnitude
        _detail(f"{'implied pixel size':28} -> {implied_m:.3e} m/px over {magnitude} px")
        _detail("CROSS-CHECK this against check 6's value; they are independent")

    _detail("")
    _detail("To turn this into haadf_rot90_k, report the axis and sign above.")
    _detail("The number goes in ONE place: ModelSpec.haadf_rot90_k in")
    _detail("microscopes/jeol/models.py. Setting it on the client class raises.")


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
    _detail(f"{'position before':28} -> {before!r}")
    _detail(f"{'position after':28} -> {after!r}")
    _detail(f"{'delta X':28} -> {after[0] - before[0]!r}")
    # THE UNIT ANSWER. SetXRel(1000.0) is documented as 1000 nm = 1 um. If the
    # delta is ~1000 the axis is in nm as documented; if it is ~1 the axis is
    # in um and every stage coordinate nimbus writes is out by 1000x.
    _detail("delta ~1000 => nm (as documented);  delta ~1 => um (conversion bug)")
    _detail("a '1' right after the command means non-blocking, so the "
            "server's poll loop is required")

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
        _detail(f"{'GetPosEx() [6-axis]':28} -> {list(stage.GetPosEx())!r}")
    except Exception as exc:
        _detail(
            f"{'GetPosEx() [6-axis]':28} -> FAILED {type(exc).__name__}: {exc}"
            "  (expected on a 5-axis stage)"
        )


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
        _detail("SpectrumEnergyRange is a CHANNEL COUNT, not a calibration")
    except Exception as exc:
        _report("10", "EDS settings FAILED", f"{type(exc).__name__}: {exc}")
        pytest.skip("EDS service unreachable — check the detector is enabled")


# --- 11. FEMTUS calibration ----------------------------------------------


def test_11_femtus_calibration_coefficients():
    """Where the scale bar comes from — and possibly the EDS energy axis.

    ``PyJEM.eds`` IS femtus: ``eds/__init__.py`` sets ``name = 'femtus'`` and
    connects to the same service ``uri.json`` registers under that name. So the
    server already depends on it for EDS, and its worksheet API costs nothing
    extra. (Addresses come from PyJEM's own config, never from here.)

    ``MeasurementInformation.CalibrationCoefficients`` is a list of
    ``{Offset, Scale, Unit}``, one per axis. For an image that is nm/pixel —
    literally what draws the scale bar. **For a spectrum it should be the
    energy axis**, which would overturn the earlier "PyJEM exposes no EDS
    energy calibration" finding.

    Read-only, and defensive at every step: this walks a document tree that may
    simply be empty if nothing has been acquired into a worksheet yet. An empty
    result is a finding, not a failure.
    """
    from PyJEM import femtus

    _report("11", "femtus worksheet calibration", "see detail below")

    sheets = _try("11", "get_worksheets()", lambda: femtus.worksheet.get_worksheets())
    if not sheets:
        _detail("no worksheets — acquire something in FEMTUS first, then re-run")
        return

    # Walk the first worksheet down to whatever carries a calibration. Names
    # differ by content type, so try each accessor rather than assuming.
    for sheet in list(sheets)[:2]:
        sheet_id = sheet.get("Id") if isinstance(sheet, dict) else sheet
        _detail(f"worksheet {sheet_id!r}")
        detail = _try("11", "  get_worksheet()",
                      lambda: femtus.worksheet.get_worksheet(str(sheet_id)))
        if not isinstance(detail, dict):
            continue
        # The children key is ``Children``, not ``WorksheetElements`` — the
        # first version guessed the latter, found nothing, and silently never
        # reached a calibration on the 2026-08-13 run. Structure confirmed from
        # that report:
        #
        #   get_worksheets() -> [{Id, Title, Children: [...]}]
        #   child            -> {Id, Title, ContentSummary: {Id, ContentType}}
        #   ContentSummary.Id -> get_image_content() / get_graph_content()
        #
        # The content id is what carries MeasurementInformation, so the child's
        # own Id is the wrong thing to ask about.
        for child in (detail.get("Children") or [])[:4]:
            if not isinstance(child, dict):
                continue
            summary = child.get("ContentSummary") or {}
            content_id = summary.get("Id")
            content_type = summary.get("ContentType", "")
            title = child.get("Title", "")
            if not content_id:
                _detail(f"  child {title!r} has no ContentSummary — skipped")
                continue

            # Images and graphs take different accessors; a spectrum is a
            # graph, and the spectrum is where an ENERGY axis would appear.
            getters = [("get_image_content", femtus.worksheet.get_image_content)]
            if "Graph" in content_type or "Spectrum" in content_type:
                getters.insert(
                    0, ("get_graph_content", femtus.worksheet.get_graph_content)
                )

            for getter_name, getter in getters:
                content = _try(
                    "11",
                    f"  {title!r} [{content_type}] {getter_name}",
                    lambda g=getter, i=content_id: g(str(i)),
                )
                if not isinstance(content, dict):
                    continue
                found = _find_calibration(content)
                if found:
                    for path, coeffs in found:
                        _detail(f"    CALIBRATION at {path}: {coeffs!r}")
                else:
                    _detail(f"    no CalibrationCoefficients; keys = {sorted(content)}")
                break


def _find_calibration(node, path=""):
    """Every CalibrationCoefficients in a nested structure, with its path.

    Searched rather than indexed: the key sits at a different depth for images,
    graphs, datasets and clumps, and guessing one shape would find nothing on
    the other four.
    """
    out = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else key
            if key == "CalibrationCoefficients":
                out.append((here, value))
            else:
                out.extend(_find_calibration(value, here))
    elif isinstance(node, list):
        for i, value in enumerate(node[:4]):
            out.extend(_find_calibration(value, f"{path}[{i}]"))
    return out


# --- 12. index-only fields -----------------------------------------------


def test_12_detector_gain_and_offset_are_indices():
    """Are contrast/brightness indices, or physical quantities?

    NXem wants physical values. If these are bare indices they are recorded as
    indices and not dressed up as something they are not.
    """
    from PyJEM import TEM3

    det3 = TEM3.Detector3()
    _report("12", "are contrast/brightness indices or physical values?", "see detail below")
    for label, call in [
        ("GetCont(0)", lambda: det3.GetCont(0)),
        ("GetBrt(0)", lambda: det3.GetBrt(0)),
        ("GetScreen()", lambda: det3.GetScreen()),
    ]:
        _try("12", f"Detector3.{label}", call)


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
    _report("99", "full instrument state sweep", "see detail below")
    working, failed = [], []
    for label, call in checks:
        try:
            value = call()
            _detail(f"{label:24} -> {value!r}")
            working.append(label)
        except Exception as exc:
            _detail(f"{label:24} -> FAILED {type(exc).__name__}: {exc}")
            failed.append(label)
    _detail(f"{len(working)} readable, {len(failed)} unavailable")
    if failed:
        _detail(f"unavailable: {failed}")


# --- 98. the capture, for archiving off-instrument ------------------------

#: Where the capture lands. The importer on the analysis machine reads this.
CAPTURE_PATH = pathlib.Path(
    os.environ.get("NIMBUS_ONSCOPE_CAPTURE", "nimbus_onscope_capture.json")
)


@active_only
def test_98_capture_for_offline_archiving():
    """ACTIVE: one acquisition, recorded so it can be archived elsewhere.

    **This is how a first real acquisition happens on a PC that cannot have
    nimbus installed.** Rather than running the package here, this records
    exactly what the nimbus JEOL *server* would have replied — same field
    names, same vendor units — and saves the frame beside it. On the analysis
    machine, ``tools/import_capture.py`` replays those replies through the real
    client, the real snapshot builder, the real Zarr sink and the real NXem
    packager. Every layer is genuine except the socket.

    So the acquisition is real, the metadata is real, and the resulting `.nxs`
    is a real JEOL archive — without installing anything here beyond what PyJEM
    already needs.

    Two files are written: ``nimbus_onscope_capture.json`` and
    ``capture_haadf.npy``. Send back both, along with the report.
    """
    import numpy as np
    from PyJEM import TEM3

    _report("98", "capture for offline archiving", "see detail below")

    eos, ht, gun = TEM3.EOS3(), TEM3.HT3(), TEM3.GUN3()
    scan, det3 = TEM3.Scan3(), TEM3.Detector3()

    # Field names and units are the JEOL server's wire contract, NOT nimbus
    # units — magnification unitless, camera length nm, rotation degrees,
    # defocus raw, emission current microamps. Deviating here would mean the
    # importer converts differently from the real client, so the archive would
    # not be the one a live run produces, which is the entire point.
    state, unavailable = {}, {}

    def read(field, getter):
        try:
            state[field] = getter()
        except Exception as exc:
            unavailable[field] = f"{type(exc).__name__}: {exc}"

    read("magnification", lambda: float(eos.GetMagValue()[0]))
    read("probe", lambda: int(eos.GetSpotSize()))
    read("high_tension", lambda: float(ht.GetHtValue()))
    read("imaging_mode", lambda: ("TEM", "STEM")[int(eos.GetTemStemMode())])
    read("function_mode", lambda: str(eos.GetFunctionMode()[1]))
    read("camera_length_nm", lambda: float(eos.GetStemCamValue()[0]) * 1e6)
    read("rotation_deg", lambda: float(scan.GetRotationAngleEx()))
    read("defocus_raw", lambda: int(eos.GetDefocus()))
    read("probe_current_ua", lambda: float(gun.GetEmissionCurrentValue()))
    read("detector_gain", lambda: int(det3.GetCont(0)))
    read("detector_offset", lambda: int(det3.GetBrt(0)))

    for field, value in sorted(state.items()):
        _detail(f"{field:28} -> {value!r}")
    if unavailable:
        _detail(f"{'unavailable':28} -> {sorted(unavailable)}")

    capture = {
        "captured_at": datetime.datetime.now().astimezone().isoformat(),
        "note": "replies as the nimbus JEOL server would send them (vendor units)",
        "identify": {},
        "get_instrument_state": dict(state, _unavailable=unavailable),
        "stage": None,
        # Raw angle index (0 = 0 deg, 1 = 7 deg, 2 = 90 deg), converted by the
        # client exactly as the server's route would be. Left null if it cannot
        # be read, which the client maps to UNKNOWN rather than to a position.
        "screen_position": None,
        "haadf": None,
    }

    read_gun = _try("98", "GUN3.GetGunTypeEx()", gun.GetGunTypeEx)
    capture["identify"] = {"model": "f200", "gun_type": read_gun, "offline": False}

    stage = _try("98", "Stage3.GetPos()", TEM3.Stage3().GetPos)
    if stage is not None:
        capture["stage"] = [float(v) for v in stage]

    screen = _try("98", "Detector3.GetScreen()", det3.GetScreen)
    if screen is not None:
        capture["screen_position"] = int(screen)

    # The frame.
    det, name = _haadf_detector("98", insert=True)
    if det is not None:
        size = 512
        det.set_imaging_area(Width=size, Height=size)
        det.set_scanmode(0)
        raw = det.snapshot_rawdata()
        if isinstance(raw, (bytes, bytearray, memoryview)):
            image = np.frombuffer(raw, dtype=np.dtype("<i2")).reshape((size, size))
            _save_array("capture_haadf", image)

            pixel_size_m = None
            try:
                settings = det.get_detectorsetting()
                ppm = (settings.get("OutputImageInformation") or {}).get(
                    "PixelsPerMeter"
                )
                horizontal = float(ppm["Horizontal"])
                pixel_size_m = 1.0 / (horizontal * float(state["magnification"]))
            except Exception as exc:
                _detail(f"pixel size unavailable: {type(exc).__name__}: {exc}")

            capture["haadf"] = {
                "array_file": "capture_haadf.npy",
                "shape": [size, size],
                "dtype": "<i2",
                "pixel_size_m": pixel_size_m,
                "detector": name,
            }
            _detail(f"{'captured frame':28} -> {size}x{size}, {pixel_size_m!r} m/px")
        else:
            _detail(f"no frame: snapshot_rawdata returned {type(raw).__name__}")
            _detail(f"  {raw!r}")

    CAPTURE_PATH.write_text(json.dumps(capture, indent=2, default=str), encoding="utf-8")
    _detail(f"wrote {CAPTURE_PATH.resolve()}")
    _detail("SEND BACK: this JSON, capture_haadf.npy, and the report")


# --- writing the report --------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def _write_report_at_the_end():
    """Write the collected findings once, after every test in this module."""
    yield
    path = write_report()
    print(f"\n\n=== report written to {path.resolve()} ===")
    print("Send that file back — it is the deliverable.")


# --- running without pytest ----------------------------------------------


def _main() -> int:
    """Run every check directly, no pytest needed.

    The vjem environment on a microscope PC may not have pytest, and asking
    for an install on a new instrument to answer questions about that
    instrument is backwards. This runs the same checks with the standard
    library alone:

        set NIMBUS_ONSCOPE=1
        python test_instrument_discovery.py

    Active checks still require NIMBUS_ONSCOPE_ACTIVE=1; they are skipped
    otherwise, exactly as under pytest.
    """
    if os.environ.get("NIMBUS_ONSCOPE") != "1":
        print("Refusing to touch the instrument without NIMBUS_ONSCOPE=1.")
        return 1
    if not _HAS_PYJEM:
        print("PyJEM is not importable here. Run this on the microscope PC,")
        print("in the environment where PyJEM is installed (e.g. vjem).")
        return 1

    active = os.environ.get("NIMBUS_ONSCOPE_ACTIVE") == "1"
    checks = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]

    for name, func in checks:
        # The decorator sets this; no name matching. See ``active_only``.
        is_active = getattr(func, "_onscope_active", False)
        if is_active and not active:
            print(f"\n--- {name}: SKIPPED (needs NIMBUS_ONSCOPE_ACTIVE=1)")
            continue
        print(f"\n--- {name}")
        try:
            func()
        except (KeyboardInterrupt, SystemExit):
            # Ctrl-C must ABORT, not advance to the next check. Catching
            # BaseException here would swallow it and move on — and in active
            # mode the next check may nudge focus or move the stage, so "stop"
            # has to mean stop. The report is written before re-raising, so an
            # interrupted run still yields everything gathered up to that point.
            print("\n    !! interrupted — aborting remaining checks")
            write_report()
            raise
        except BaseException as exc:  # noqa: BLE001 - a failure is a finding
            print(f"    !! {type(exc).__name__}: {exc}")
            FINDINGS.append(
                {
                    "item": name,
                    "question": "raised",
                    "value": f"{type(exc).__name__}: {exc}",
                    "detail": traceback.format_exc().strip().splitlines()[-3:],
                }
            )

    path = write_report()
    print(f"\n\n=== report written to {path.resolve()} ===")
    print("Send that file back — it is the deliverable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
