"""Point-by-point 4D-STEM on a JEOL, with the beam placed by the MDP lookup table.

    nimbus lut-4dstem --sample-id fkf-au-20261120-01 --scan-shape 4x4 \\
        --step-m 10e-9 --exposure 0.0172

One MDP survey (the HAADF in), a targeting check on it, the HAADF out once, a
TVCAM_B pattern per point, the HAADF put back. See
``experiments.lut_4dstem`` for the checks and what is archived.

**This fires the bottom camera at every point.** Run it with a scientist
present (SAFETY.md). The plan is printed and nothing moves until the operator
types ``scan``. Set the camera length and raise the screen first; nimbus does
neither.
"""

from __future__ import annotations

import argparse
from typing import Any, Callable

import numpy as np


def _pair(text: str, sep: str = "x") -> tuple[int, int]:
    a, b = text.lower().split(sep)
    return int(a), int(b)


def _region(text: str) -> tuple[int, int, int, int]:
    parts = [int(v) for v in text.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--region is top,left,height,width in survey pixels")
    return tuple(parts)  # type: ignore[return-value]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nimbus lut-4dstem", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=7002)
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--scan-shape", type=_pair, default=(4, 4), help="ROWSxCOLS, e.g. 4x4")
    grid = parser.add_mutually_exclusive_group()
    grid.add_argument("--step-m", type=float, default=None,
                      help="grid step in metres (the MDP survey's pixel size converts it)")
    grid.add_argument("--region", type=_region, default=None,
                      help="top,left,height,width of the scan in survey pixels")
    parser.add_argument("--centre-m", type=float, nargs=2, default=(0.0, 0.0),
                        metavar=("X", "Y"), help="grid centre in metres, with --step-m")
    parser.add_argument("--exposure", type=float, required=True,
                        help="TVCAM_B exposure per pattern, seconds; start at the shortest")
    parser.add_argument("--survey-dwell", type=float, default=2e-5)
    parser.add_argument("--survey-shape", type=_pair, default=(256, 256))
    parser.add_argument("--binning", type=int, default=None)
    parser.add_argument("--image-size", type=int, default=None)
    parser.add_argument("--min-targeting-ratio", type=float, default=2.0)
    parser.add_argument("--allow-failed-targeting", action="store_true")
    parser.add_argument("--max-saturated-fraction", type=float, default=1e-4)
    parser.add_argument("--resume-from", default=None, help="the store of an interrupted scan")
    parser.add_argument("--no-mdp-hold", action="store_true",
                        help="open and release the MDP at every point (the 2026-11-20 way, "
                             "~3 s per point) instead of holding one session for the scan")
    parser.add_argument("--point-settle", type=float, default=0.1, metavar="SECONDS",
                        help="wait after livestart at each held point (default 0.1 s; the "
                             "server's own 0.5 s, kept for surveys, was idle time for an "
                             "8-sample table). Held session only")
    parser.add_argument("--setup-every-point", action="store_true",
                        help="set the MDP dwell and scan mode at every point, as on "
                             "2026-11-26, instead of once per hold")
    parser.add_argument("--note", default=None)
    return parser


def plan_text(args: argparse.Namespace) -> str:
    rows, cols = args.scan_shape
    grid = (f"step {args.step_m:.3g} m, centre {tuple(args.centre_m)} m" if args.step_m
            else f"region {args.region} px" if args.region else "the whole survey field")
    return "\n".join([
        f"LUT 4D-STEM for {args.sample_id}: {rows}x{cols} = {rows * cols} patterns, {grid}",
        f"  survey      : MDP, {args.survey_shape[0]}x{args.survey_shape[1]}, "
        f"{args.survey_dwell:g} s dwell, HAADF IN",
        f"  targeting   : bright >= {args.min_targeting_ratio:g} x dark, else "
        + ("continue (override)" if args.allow_failed_targeting else "STOP before any pattern"),
        f"  patterns    : TVCAM_B {args.exposure:g} s each, HAADF OUT once; stop above "
        f"{args.max_saturated_fraction:.2%} saturated",
        "  MDP         : " + ("one session per point" if getattr(args, "no_mdp_hold", False)
                               else "one session held across the scan (released on every path); "
                               f"point settle {getattr(args, 'point_settle', 0.1):g} s, dwell/scan "
                               "mode " + ("every point" if getattr(args, "setup_every_point", False)
                                          else "set once")),
        "  drift       : not measured on this route",
        "  before 'scan': camera length set, screen UP, a scientist present",
    ])


def progress_line(done: int, total: int, seconds_per_point: float | None,
                  width: int = 30) -> str:
    """``  37/100 [###########...................]  3.2 s/pt  ETA 3m21s``"""
    filled = int(round(width * done / total)) if total else width
    bar = "#" * filled + "." * (width - filled)
    tail = f"{seconds_per_point:.1f} s/pt" if seconds_per_point else ""
    if seconds_per_point and done < total:
        eta = int(round((total - done) * seconds_per_point))
        tail += f"  ETA {eta // 60}m{eta % 60:02d}s"
    return f"  {done:>{len(str(total))}}/{total} [{bar}]  {tail}".rstrip()


def _print_progress(done: int, total: int, seconds_per_point: float | None) -> None:
    import sys

    sys.stdout.write("\r" + progress_line(done, total, seconds_per_point) + "   ")
    if done >= total:
        sys.stdout.write("\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None, *, microscope: Any = None,
         ask: Callable[[str], str] = input) -> int:
    args = build_parser().parse_args(argv)
    # Before the plan, not after "scan" (2026-11-20: a DDMMYYYY date was only
    # noticed by eye). The same check the archive applies.
    from ..metadata.conventions import validate_sample_id

    try:
        validate_sample_id(args.sample_id)
    except ValueError as exc:
        print(f"refused: {exc}\nSample ids are <institute>-<material>-<YYYYMMDD>-<nn>, the "
              "date being the PREPARATION date; a new material needs "
              "`nimbus materials add <name> --elements <symbols>`.")
        return 2
    print(plan_text(args))
    if str(ask("Type 'scan' to start, anything else to stop: ")).strip().lower() != "scan":
        print("nothing moved")
        return 1

    from ..experiments.lut_4dstem import run_lut_4dstem

    own = microscope is None
    if own:
        from ..microscopes.jeol import F200Microscope

        microscope = F200Microscope.connect(host=args.host, port=args.port)
    try:
        result = run_lut_4dstem(
            microscope, sample_id=args.sample_id, scan_shape=tuple(args.scan_shape),
            step_m=args.step_m, centre_m=tuple(args.centre_m), region_px=args.region,
            ed_exposure=args.exposure, survey_dwell=args.survey_dwell,
            survey_shape=tuple(args.survey_shape), ed_binning=args.binning,
            ed_image_size=args.image_size, min_targeting_ratio=args.min_targeting_ratio,
            allow_failed_targeting=args.allow_failed_targeting,
            max_saturated_fraction=args.max_saturated_fraction,
            resume_from=args.resume_from, note=args.note, progress=_print_progress,
            hold_mdp=not args.no_mdp_hold, point_settle_s=args.point_settle,
            setup_once=not args.setup_every_point,
        )
    finally:
        if own:
            microscope.close()

    t = result.targeting_before
    seconds = result.seconds_per_point[np.isfinite(result.seconds_per_point)]
    print(f"\n{int(result.done.sum())}/{result.done.size} patterns, cube {result.cube_shape}")
    print(f"targeting before: bright {t['signal_bright']:.0f} / dark {t['signal_dark']:.0f} "
          f"= {t['ratio']:.1f} ({'pass' if t['passed'] else 'FAIL'})")
    if result.targeting_after is not None:
        print(f"targeting after : ratio {result.targeting_after['ratio']:.1f} "
              f"({'pass' if result.targeting_after['passed'] else 'FAIL'})")
    hold = result.hold_correlation
    print(f"hold correlation: {'n/a' if hold is None else f'{hold:.2f}'}; "
          f"LUT moved during {int(result.lut_moved.sum())} exposure(s)")
    if seconds.size:
        print(f"time per point  : median {np.median(seconds):.2f} s, max {seconds.max():.2f} s")
    for note in result.notes:
        print(f"note: {note}")
    print(f"archive: {result.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
