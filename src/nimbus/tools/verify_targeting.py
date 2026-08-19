"""Prove that parking the beam puts it where the image says.

The last thing standing between this package and unattended operation.
``point_eds``, ``eds_map`` and ``particle_loop`` all pick a feature by pixel and
park the beam on it; all three archive correctly, and none has been shown to
*target* correctly on hardware. A sign flip or transpose in the server's
metres→scan-pixel conversion puts the beam somewhere else and every archive
still looks perfect — real frame, real spectrum, wrong place.

    export NIMBUS_MICROSCOPE_HOST=<instrument PC address>
    export NIMBUS_DATA_ROOT=/data/nimbus
    nimbus verify-targeting --sample-id fkf-au-20260819-05

Needs a **holey specimen with a heavy element** — holey carbon with Au is
ideal. The test parks the beam in a hole and on the film and compares total EDS
counts: vacuum is near-silent, film is not. Non-destructive, and it drives
``run_point_eds`` so every probe is archived as NXem rather than existing only
in this terminal.

The EDS detector stays on the no-touch list. If no spectrum comes back this
says so and stops; it will not insert anything.
"""

from __future__ import annotations

import argparse

from ..microscopes.transport import HOST_ENV_VAR
from ..runs.storage import DATA_ROOT_ENV_VAR

MODELS = ("f200", "arm200f")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify the beam-to-image mapping by parking the beam in a hole "
            "and on the film, and comparing EDS counts."
        )
    )
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--model", default="f200", choices=MODELS)
    parser.add_argument("--host", default=None, help=f"defaults to ${HOST_ENV_VAR}")
    parser.add_argument("--port", type=int, default=7002)
    parser.add_argument(
        "--shape", type=int, default=512, help="survey size; square only"
    )
    parser.add_argument("--dwell", type=float, default=7e-6, help="survey s/pixel")
    parser.add_argument(
        "--eds-dwell",
        type=float,
        default=5.0,
        help=(
            "seconds per spectrum. Short on purpose: separating vacuum from "
            "film needs orders of magnitude, not good counting statistics, and "
            "the diagnosis path may take ten spectra"
        ),
    )
    parser.add_argument("--dispersion-index", type=int, default=13)
    parser.add_argument("--spot-size", type=int, default=3)
    parser.add_argument(
        "--window",
        type=int,
        default=9,
        help="box size for the target's local mean; must be odd",
    )
    parser.add_argument(
        "--min-offset",
        type=float,
        default=0.15,
        help=(
            "how far a target must sit from the centre, the axes and the "
            "diagonals, as a fraction of the frame. Targets closer than this "
            "make some candidate transforms coincide"
        ),
    )
    parser.add_argument(
        "--data-root", default=None, help=f"defaults to ${DATA_ROOT_ENV_VAR}"
    )
    args = parser.parse_args(argv)

    from ..experiments.point_eds import run_point_eds
    from ..experiments.single_frame import run_single_frame
    from ..microscopes.capabilities import EDSSpectrometer
    from ..microscopes.geometry import pixel_to_beam_position_m
    from ..microscopes.jeol import ARM200FMicroscope, F200Microscope
    from ..onscope.targeting import (
        Probe,
        TargetingRefusal,
        candidate_transforms,
        diagnose,
        fast_path_verdict,
        pick_targets,
        total_counts,
    )

    client = {"f200": F200Microscope, "arm200f": ARM200FMicroscope}[args.model]
    try:
        microscope = client.connect(args.host, port=args.port)
    except RuntimeError as exc:
        print(exc)
        return 2

    if getattr(microscope, "offline", False):
        print(
            "REFUSING: the server is running with --offline. Every count would "
            "be a stub, and this tool exists to answer a question about real "
            "hardware. Restart the server without --offline."
        )
        return 3

    if not isinstance(microscope, EDSSpectrometer):
        print(f"REFUSING: {args.model} exposes no EDS; this test needs spectra.")
        microscope.close()
        return 2

    try:
        return _run(
            microscope,
            args,
            run_single_frame=run_single_frame,
            run_point_eds=run_point_eds,
            pixel_to_beam_position_m=pixel_to_beam_position_m,
            pick_targets=pick_targets,
            candidate_transforms=candidate_transforms,
            fast_path_verdict=fast_path_verdict,
            diagnose=diagnose,
            total_counts=total_counts,
            Probe=Probe,
            TargetingRefusal=TargetingRefusal,
        )
    finally:
        # Released on every path. A held lease refuses the operator's next run
        # naming a process that is already gone.
        microscope.close()


def _run(microscope, args, **deps) -> int:
    """The sequence, with its collaborators injected so the ordering is testable
    without an instrument."""
    TargetingRefusal = deps["TargetingRefusal"]

    print("survey ...")
    survey = deps["run_single_frame"](
        microscope,
        sample_id=args.sample_id,
        note="targeting check: survey",
        dwell=args.dwell,
        shape=(args.shape, args.shape),
        data_root=args.data_root,
    )
    frame = survey.haadf

    if not frame.pixel_size_m:
        print(
            "REFUSING: the survey reports no pixel size, so a pixel cannot be "
            "converted to a beam position at all. That is the same refusal the "
            "server makes when asked to park the beam, and it has to be fixed "
            "before targeting can be tested."
        )
        return 1

    try:
        vacuum, film = deps["pick_targets"](
            frame.image, window=args.window, min_offset_frac=args.min_offset
        )
    except TargetingRefusal as exc:
        print(f"REFUSING: {exc}")
        return 1

    print(f"  vacuum target {vacuum.pixel}  (local mean {vacuum.window_mean:.1f})")
    print(f"  film   target {film.pixel}  (local mean {film.window_mean:.1f})")

    def to_beam(pixel):
        return deps["pixel_to_beam_position_m"](
            pixel, frame.image.shape, frame.pixel_size_m, getattr(frame, "rot90_k", 0)
        )

    def probe(beam_m, label):
        result = deps["run_point_eds"](
            microscope,
            sample_id=args.sample_id,
            note=f"targeting check: {label}",
            beam_position_m=beam_m,
            haadf_dwell=args.dwell,
            shape=(128, 128),      # small: the survey already chose the target
            eds_dwell=args.eds_dwell,
            dispersion_index=args.dispersion_index,
            spot_size=args.spot_size,
            data_root=args.data_root,
        )
        return deps["total_counts"](result.eds)

    try:
        print("probing the film ...")
        film_counts = probe(to_beam(film.pixel), "film reference")
        print(f"  {film_counts:.0f} counts")

        print("probing the hole ...")
        vacuum_beam = to_beam(vacuum.pixel)
        vacuum_counts = probe(vacuum_beam, "identity")
        print(f"  {vacuum_counts:.0f} counts")
    except TargetingRefusal as exc:
        print(f"REFUSING: {exc}")
        return 1

    verdict = deps["fast_path_verdict"](vacuum_counts, film_counts)
    if verdict.ok:
        print(f"\nPASS: {verdict.detail}")
        return 0

    print(f"\n{verdict.detail}")
    if film_counts <= 0:
        return 1

    print("\nthe beam is not where the image says; testing which convention it is")
    candidates = deps["candidate_transforms"](vacuum_beam)
    probes = [deps["Probe"]("identity", vacuum_beam, vacuum_counts)]
    try:
        for label, position in candidates.items():
            if label == "identity":
                continue                       # already measured; do not repeat
            print(f"  {label} ...")
            probes.append(deps["Probe"](label, position, probe(position, label)))
            print(f"    {probes[-1].total_counts:.0f} counts")
    except TargetingRefusal as exc:
        print(f"REFUSING: {exc}")
        return 1

    diagnosis = deps["diagnose"](probes, film_counts)
    print(f"\nFAIL: {diagnosis.detail}")
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
