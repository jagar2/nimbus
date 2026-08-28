"""What does FEMTUS call its camera? Run on the JEOL PC.

    # 1. TURN THE CAMERA ON IN THE FEMTUS SOFTWARE FIRST.
    # 2. Then:
    python probe_ed_femtus.py > probe_ed.txt 2>&1

    # Or, to watch the difference the camera makes:
    python probe_ed_femtus.py --wait > probe_ed.txt 2>&1

**THE CAMERA MUST BE ON.** Measured 2026-08-28, in STEM/EDS mode with the
camera off:

    femtus.detector.get_camera_command_names()
        -> HTTP 404, "command name list not found"
    femtus.acquisition.get_detectors()
        -> {'Detectors': ['EDS', 'Image'], 'Versio...

The operator can turn the camera on from the FEMTUS software, so FEMTUS does
know about one. The 404 therefore reads as "no camera *active*", not "no camera
exists" -- but that is an inference, and this script exists to replace it with
a measurement. ``--wait`` enumerates, pauses for you to switch the camera on,
and enumerates again, so the delta is visible rather than argued about.

**Read-only. Safe to run during a live EDS session** -- every call is a getter.
Nothing is started, stopped, set or moved, so it cannot disturb an acquisition
in progress.

Needs only PyJEM. nimbus is NOT required, because it is not installed here.

WHY THIS EXISTS
---------------
nimbus drives FEMTUS for EDS by sending a payload whose detector list is the
hard-coded string ["EDS"] (server.py:1466, :2926). Electron diffraction goes
through the same FEMTUS acquisition path, so point ED is that same call with a
different detector name -- and the name is the one thing that cannot be
guessed. The EDS work turned on exactly this kind of string (LiveTime vs Sweep,
Time vs Count) and guessing each one cost a session.

``'Image'`` in the list above is NOT assumed to be the camera. It is far more
likely the simultaneous STEM signal FEMTUS collects alongside a spectrum.
Whether it appears under get_scan_detector_command_names() settles that, and
this script asks.

Send back the whole output, including the failures. A call that 404s is as
informative as one that does not.
"""

import json
import sys
import traceback


def show(label, fn):
    """Call one getter and report what came back, or why it did not."""
    print(f"\n--- {label} ---")
    try:
        value = fn()
    except Exception:
        print("  FAILED:")
        for line in traceback.format_exc().strip().splitlines()[-3:]:
            print(f"    {line}")
        return None

    print(f"  type: {type(value).__name__}")
    try:
        print("  value: " + json.dumps(value, indent=2, default=str)[:2000])
    except Exception:
        print(f"  value: {value!r}"[:2000])
    return value


print("=" * 70)
print("FEMTUS detector / camera discovery")
print("=" * 70)
print(f"python {sys.version.split()[0]}")

try:
    import PyJEM

    print(f"PyJEM  {getattr(PyJEM, '__version__', 'version not reported')}")
except Exception:
    print("PyJEM could not be imported at all — stop here and say so.")
    raise

# ---------------------------------------------------------------- femtus
try:
    from PyJEM import femtus
except Exception:
    print("\nPyJEM.femtus could not be imported. Everything below depends on it.")
    traceback.print_exc()
    raise SystemExit(1)

# ------------------------------------------------------- instrument state
# Captured FIRST, because the detector list may depend on it. A camera name
# that appears only in DIFF mode is a different finding from one that appears
# always, and without the mode recorded the two are indistinguishable in the
# output afterwards.
print("\n" + "=" * 70)
print("instrument state — the detector list may depend on this")
print("=" * 70)
try:
    from PyJEM import TEM3

    eos = TEM3.EOS3()
    # GetFunctionMode returns [index, name] and neither half is reliable alone,
    # so both are printed verbatim rather than reduced.
    show("TEM3.EOS3().GetFunctionMode()", eos.GetFunctionMode)
    show("TEM3.EOS3().GetMagValue()", eos.GetMagValue)
    show("TEM3.EOS3().GetStemCamValue()", eos.GetStemCamValue)
    show("TEM3.Detector3().GetScreen()", TEM3.Detector3().GetScreen)
except Exception:
    print("TEM3 state unavailable:")
    traceback.print_exc()

show("femtus.get_config()", femtus.get_config)
show("femtus.check_connection(3.0)", lambda: femtus.check_connection(3.0))


def enumerate_detectors(when):
    """The three questions, asked as a set so before/after is comparable."""
    print("\n" + "#" * 70)
    print(f"# DETECTOR ENUMERATION — {when}")
    print("#" * 70)

    cameras = show(
        "femtus.detector.get_camera_command_names()   <<< THE CAMERA NAMES",
        femtus.detector.get_camera_command_names,
    )
    # If 'Image' shows up HERE it is a scan detector -- the simultaneous STEM
    # signal -- and not a camera. That distinction decides whether point ED is
    # "EDS with a different detector" or a separate integration entirely.
    show(
        "femtus.detector.get_scan_detector_command_names()",
        femtus.detector.get_scan_detector_command_names,
    )
    show("femtus.acquisition.get_detectors()", femtus.acquisition.get_detectors)

    # The per-detector command name is the exact string the payload wants.
    for name in list(cameras or [])[:8]:
        show(
            f"femtus.detector.get_detector_command_name({name!r})",
            lambda n=name: femtus.detector.get_detector_command_name(n),
        )
    return cameras


WAIT = "--wait" in sys.argv

if WAIT:
    enumerate_detectors("BEFORE — camera as you found it")
    print("\n" + "!" * 70)
    print("! Turn the camera ON in the FEMTUS software now, then press Enter.")
    print("!" * 70)
    try:
        input()
    except EOFError:
        print("  (no console; continuing)")

enumerate_detectors("camera ON" if WAIT else "as run — CAMERA SHOULD BE ON")

# Current acquisition settings. On an EDS session this shows a WORKING payload
# shape, which is the best available template for the ED one.
show("femtus.acquisition.get_settings()", femtus.acquisition.get_settings)
show("femtus.acquisition.get_status()", femtus.acquisition.get_status)

# ---------------------------------------------------------------- stem4d
# The native 4D-STEM module. nimbus does not reference it at all; if it is
# present and connected, the native raster path is real rather than notional.
print("\n" + "=" * 70)
print("stem4d — the native 4D-STEM path")
print("=" * 70)
try:
    from PyJEM import stem4d

    print("PyJEM.stem4d imported OK")
    show("stem4d.get_config()", stem4d.get_config)
    show("stem4d.check_connection(3.0)", lambda: stem4d.check_connection(3.0))
    show("stem4d.acquisition.get_camera()", stem4d.acquisition.get_camera)
except Exception:
    print("PyJEM.stem4d unavailable:")
    traceback.print_exc()

# ------------------------------------------------------- what else is there
# Printed rather than assumed. If a name below looks like a camera or a
# diffraction control and is not in the lists above, that is worth knowing.
print("\n" + "=" * 70)
print("public names in femtus.detector and femtus.acquisition")
print("=" * 70)
for mod, label in ((femtus.detector, "femtus.detector"),
                   (femtus.acquisition, "femtus.acquisition")):
    names = [n for n in dir(mod) if not n.startswith("_")]
    print(f"\n  {label}:")
    for n in names:
        print(f"    {n}")

print("\n" + "=" * 70)
print("done — send back this whole output, failures included")
print("=" * 70)
