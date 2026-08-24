"""Prove that the beam goes where the image says.

The last thing standing between this package and unattended operation.
``point_eds``, ``eds_map`` and ``particle_loop`` all pick a feature by pixel and
send the beam there; a sign flip or a transpose puts it somewhere else and every
archive still looks perfect — real frame, real spectrum, wrong place.

    export NIMBUS_MICROSCOPE_HOST=<instrument PC address>
    export NIMBUS_DATA_ROOT=/data/nimbus
    nimbus verify-targeting --sample-id fkf-au-20260821-01

**HAADF only.** An earlier version of this took EDS spectra in a hole and on the
film, which was the operator's idea and a good one — but on JEOL the EDS beam is
positioned by FEMTUS's ``Region``, in the MDP's own pixel space. That verdict
would have tested FEMTUS's coordinate system rather than the one
``acquire_signal_at`` and every targeting workflow uses. Two different
questions, and only this one blocks unattended operation.

Needs a specimen with **holes** — holey carbon is ideal. The beam is sent to a
point in vacuum and a point on the film and the detector signal compared:
near-nothing against plenty. Non-destructive, and seconds rather than the
minutes ten spectra cost.
"""

from __future__ import annotations

import argparse

from ..microscopes.transport import HOST_ENV_VAR
from ..runs.storage import DATA_ROOT_ENV_VAR

MODELS = ("f200", "arm200f")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify the beam-to-image mapping by sending the beam into a hole "
            "and onto the film, and comparing the detector signal."
        )
    )
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--model", default="f200", choices=MODELS)
    parser.add_argument("--host", default=None, help=f"defaults to ${HOST_ENV_VAR}")
    parser.add_argument("--port", type=int, default=7002)
    parser.add_argument(
        "--shape", type=int, default=256, help="survey size; square only"
    )
    parser.add_argument("--dwell", type=float, default=3e-5, help="seconds/pixel")
    parser.add_argument(
        "--samples",
        type=int,
        default=16,
        help=(
            "readings per probed position. One sample of a noisy detector is "
            "not a measurement"
        ),
    )
    parser.add_argument(
        "--window", type=int, default=9, help="box for a target's local mean; odd"
    )
    parser.add_argument(
        "--min-offset",
        type=float,
        default=0.15,
        help=(
            "how far a target must sit from the centre, the axes and the "
            "diagonals, as a fraction of the frame"
        ),
    )
    parser.add_argument(
        "--survey-controller",
        default="mdp",
        choices=("mdp", "tem"),
        help=(
            "which raster draws the survey. Defaults to the one that also "
            "positions the beam, so the check stays inside one coordinate "
            "system; 'tem' additionally tests whether the two rasters agree, "
            "which is a different question"
        ),
    )
    parser.add_argument(
        "--data-root", default=None, help=f"defaults to ${DATA_ROOT_ENV_VAR}"
    )
    args = parser.parse_args(argv)

    from ..experiments.single_frame import run_single_frame
    from ..microscopes.geometry import pixel_to_normalised
    from ..microscopes.jeol import ARM200FMicroscope, F200Microscope
    from ..onscope.targeting import (
        Probe,
        TargetingRefusal,
        candidate_transforms,
        diagnose,
        fast_path_verdict,
        pick_targets,
    )

    client = {"f200": F200Microscope, "arm200f": ARM200FMicroscope}[args.model]
    try:
        microscope = client.connect(args.host, port=args.port)
    except RuntimeError as exc:
        print(exc)
        return 2

    if getattr(microscope, "offline", False):
        print(
            "REFUSING: the server is running with --offline, so every value "
            "would be a stub. This exists to answer a question about real "
            "hardware."
        )
        return 3

    if not hasattr(microscope, "acquire_signal_at"):
        print(
            f"REFUSING: {args.model} cannot sample the detector at a given "
            "beam position, so the mapping cannot be probed directly."
        )
        microscope.close()
        return 2

    try:
        return _run(
            microscope,
            args,
            run_single_frame=run_single_frame,
            pixel_to_normalised=pixel_to_normalised,
            pick_targets=pick_targets,
            candidate_transforms=candidate_transforms,
            fast_path_verdict=fast_path_verdict,
            diagnose=diagnose,
            Probe=Probe,
            TargetingRefusal=TargetingRefusal,
        )
    finally:
        # Released on every path, including the failure one.
        microscope.close()


def _run(microscope, args, **deps) -> int:
    """The sequence, with its collaborators injected so it is testable."""
    TargetingRefusal = deps["TargetingRefusal"]

    # THE SURVEY COMES FROM THE CONTROLLER THAT WILL BE PROBED.
    #
    # Otherwise the check conflates two questions. ``acquire_signal_at`` sends
    # the beam through the external controller in *its* normalised field; a
    # survey drawn by the TEM raster is a picture of a possibly different
    # field, and a mismatch would look like a mapping error when it is two
    # rasters disagreeing about where the edges are. Same controller both
    # sides, and a failure means what it says.
    print(f"survey ({args.survey_controller}) ...")
    survey = deps["run_single_frame"](
        microscope,
        sample_id=args.sample_id,
        note=f"targeting check: survey ({args.survey_controller})",
        dwell=args.dwell,
        shape=(args.shape, args.shape),
        controller=args.survey_controller,
        data_root=args.data_root,
    )
    frame = survey.haadf

    try:
        vacuum, film = deps["pick_targets"](
            frame.image, window=args.window, min_offset_frac=args.min_offset
        )
    except TargetingRefusal as exc:
        print(f"REFUSING: {exc}")
        return 1

    print(f"  vacuum target {vacuum.pixel}  (local mean {vacuum.window_mean:.1f})")
    print(f"  film   target {film.pixel}  (local mean {film.window_mean:.1f})")

    rot90_k = getattr(frame, "rot90_k", 0)

    def to_beam(pixel):
        return deps["pixel_to_normalised"](pixel, frame.image.shape, rot90_k)

    vacuum_beam = to_beam(vacuum.pixel)
    film_beam = to_beam(film.pixel)

    # Both in one call. Two calls would take the beam through two MDP sessions
    # with the specimen drifting between them, and the whole comparison is
    # between the two readings.
    print("probing ...")
    try:
        readings = microscope.acquire_signal_at(
            [vacuum_beam, film_beam],
            dwell=args.dwell,
            samples_per_point=args.samples,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"probe failed: {exc}")
        return 1

    vacuum_signal, film_signal = readings[0], readings[1]
    print(f"  vacuum {vacuum_signal:.1f}   film {film_signal:.1f}")

    # The survey's own readings at the two points are the reference. HAADF
    # carries a detector offset, so "vacuum is near zero" is false — on the
    # F200 vacuum reads seven to nine thousand counts.
    verdict = deps["fast_path_verdict"](
        vacuum_signal,
        film_signal,
        vacuum_level=vacuum.window_mean,
        film_level=film.window_mean,
    )
    if verdict.ok:
        print(f"\nPASS: {verdict.detail}")
        return 0

    print(f"\n{verdict.detail}")
    if film_signal <= 0:
        return 1

    print("\nthe beam is not where the image says; testing which convention it is")
    candidates = deps["candidate_transforms"](vacuum_beam)
    labels = [name for name in candidates if name != "identity"]

    try:
        # One call again, so every candidate is measured under the same
        # conditions. Sampling them across separate sessions would let drift
        # decide the verdict.
        more = microscope.acquire_signal_at(
            [candidates[name] for name in labels],
            dwell=args.dwell,
            samples_per_point=args.samples,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"probe failed: {exc}")
        return 1

    probes = [deps["Probe"]("identity", vacuum_beam, vacuum_signal)]
    for name, value in zip(labels, more):
        print(f"  {name}: {value:.1f}")
        probes.append(deps["Probe"](name, candidates[name], value))

    diagnosis = deps["diagnose"](
        probes,
        film_signal,
        vacuum_level=vacuum.window_mean,
        film_level=film.window_mean,
    )
    print(f"\nFAIL: {diagnosis.detail}")
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
