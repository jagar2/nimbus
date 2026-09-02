"""Does parking the beam put it where the image says?

`point_eds`, `eds_map` and `particle_loop` all pick a feature by pixel and park
the beam there. They archive correctly, but none of them has ever been shown to
*target* correctly on hardware: what was measured on-scope was **stage**↔image,
while beam parking goes through the scan generator
(``servers/jeol/server.py::_beam_m_to_scan_px``). A sign flip or a transpose
there puts the beam somewhere else entirely, and every archive still looks
perfect — the frame is real, the spectrum is real, and only the *place* is
wrong.

**The test, on a holey-carbon-with-Au specimen:** park the beam and take a
spectrum. In a hole there is vacuum and almost no signal; on the film there is a
lot. Non-destructive, binary, repeatable, and it exercises the real path rather
than a copy of it.

**The metric is total counts, not the Au peak.** ``acquire_eds`` reports that
PyJEM exposes no energy calibration at all, so spectra come back with
``dispersion_ev`` and ``offset_ev`` of ``0.0`` and there is no axis on which to
find a peak. Vacuum and film differ in *total* counts by orders of magnitude,
which needs no calibration — and choosing a metric that does not depend on the
open energy-axis question is what lets this close first.

This module is the arithmetic, kept free of any instrument so it can be tested
against a synthetic field. The tool that drives a microscope is
``tools/verify_targeting.py``.

**Why it sits here.** It answers a question about the *instrument* rather than
about a specimen, so it is not an ``experiments`` module — its output is a
verdict, not a dataset. And it is not in ``tools``, which holds only argument
parsing and the microscope connection, because the arithmetic below must stay
testable with no instrument attached.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

#: Michelson contrast below which the survey cannot settle anything. Holey
#: carbon against vacuum gives well over 0.5; refusing under 0.2 rejects a field
#: with no holes in it, where the darkest point is merely thinner film and a
#: "vacuum" probe would return a confident wrong answer.
MIN_CONTRAST = 0.2

#: How far apart the two probes must be, as a fraction of the survey's own
#: separation between its vacuum and film targets. Below this the readings are
#: not telling the two materials apart and no verdict is available.
MIN_SEPARATION = 0.35


class TargetingRefusal(RuntimeError):
    """The survey cannot support a verdict. Raised before any spectrum."""


@dataclass(frozen=True)
class Target:
    """A pixel to park on, and what is expected there."""

    pixel: tuple[int, int]
    kind: str                 # "vacuum" or "film"
    window_mean: float


@dataclass(frozen=True)
class Probe:
    """One parked spectrum: where it was aimed and what came back."""

    label: str
    beam_m: tuple[float, float]
    total_counts: float


@dataclass(frozen=True)
class Verdict:
    ok: bool
    transform: str | None
    detail: str


def window_means(image: np.ndarray, size: int) -> np.ndarray:
    """Mean over a ``size``×``size`` box centred on each pixel.

    Via a summed-area table rather than a sliding window: a 512² image with a
    9×9 window materialises 21 million elements as a stack of views, and this
    has to run on the control PC alongside an acquisition.

    Edges are excluded rather than padded — a padded edge mean is a fabricated
    value, and a target chosen at the frame edge is one the beam may not reach.
    Returned array is the same shape with edges set to ``nan``.
    """
    if size % 2 == 0:
        raise ValueError("window size must be odd so it has a centre pixel")

    data = np.asarray(image, dtype=np.float64)
    if data.ndim != 2:
        raise ValueError(f"expected a 2-D survey, got shape {data.shape}")
    rows, cols = data.shape
    half = size // 2
    if rows <= size or cols <= size:
        raise TargetingRefusal(
            f"survey is {rows}x{cols}, too small for a {size}x{size} window; "
            "acquire a larger frame or reduce --window"
        )

    padded = np.zeros((rows + 1, cols + 1), dtype=np.float64)
    padded[1:, 1:] = data.cumsum(axis=0).cumsum(axis=1)

    out = np.full_like(data, np.nan)
    # Corners of each box in summed-area coordinates.
    r0, r1 = 0, rows - size + 1
    c0, c1 = 0, cols - size + 1
    total = (
        padded[size:, size:]
        - padded[:r1, size:]
        - padded[size:, :c1]
        + padded[:r1, :c1]
    )
    out[half:rows - half, half:cols - half] = total / float(size * size)
    return out


def _distinct_mask(shape: tuple[int, int], min_offset_frac: float) -> np.ndarray:
    """Pixels whose five candidate transforms land on five different points.

    The diagnosis below distinguishes identity, transpose, and three sign flips
    by parking at each and seeing which reads as vacuum. If the target sits on
    an axis (x≈0 or y≈0) or on a diagonal (|x|≈|y|), some candidates coincide
    and the answer is ambiguous no matter how good the spectra are. Excluding
    those pixels up front is cheaper than discovering it after ten spectra.
    """
    rows, cols = shape
    rr = np.arange(rows)[:, None] - (rows - 1) / 2.0
    cc = np.arange(cols)[None, :] - (cols - 1) / 2.0

    min_off = min_offset_frac * min(rows, cols)
    off_axis = (np.abs(rr) >= min_off) & (np.abs(cc) >= min_off)
    off_diagonal = np.abs(np.abs(rr) - np.abs(cc)) >= min_off
    return off_axis & off_diagonal


def pick_targets(
    survey: np.ndarray,
    *,
    window: int = 9,
    min_offset_frac: float = 0.15,
    min_contrast: float = MIN_CONTRAST,
) -> tuple[Target, Target]:
    """One confidently-vacuum pixel and one confidently-film pixel.

    Chosen on a window mean rather than a single pixel: a lone dark pixel in the
    film is noise, and parking on it would produce a spectrum that argues the
    mapping is broken when it is not.

    Refuses rather than returning a marginal pair. A verdict derived from a
    survey with no holes in it is worse than no verdict — it would be acted on.
    """
    means = window_means(survey, window)
    usable = _distinct_mask(means.shape, min_offset_frac) & np.isfinite(means)
    if not usable.any():
        raise TargetingRefusal(
            "no pixel is far enough from the centre, the axes and the diagonals "
            "for the candidate transforms to be distinguishable; reduce "
            "--min-offset or acquire a larger survey"
        )

    candidates = np.where(usable, means, np.nan)
    dark_index = np.unravel_index(np.nanargmin(candidates), candidates.shape)
    bright_index = np.unravel_index(np.nanargmax(candidates), candidates.shape)

    dark = float(candidates[dark_index])
    bright = float(candidates[bright_index])

    denominator = abs(bright) + abs(dark)
    contrast = 0.0 if denominator == 0 else (bright - dark) / denominator
    if contrast < min_contrast:
        raise TargetingRefusal(
            f"survey contrast is {contrast:.3f}, below {min_contrast}: the "
            "darkest region is not convincingly vacuum. Move to a field with "
            "holes in it — on a uniform film every probe returns signal and the "
            "test cannot distinguish a correct mapping from a broken one"
        )

    return (
        Target(pixel=(int(dark_index[0]), int(dark_index[1])), kind="vacuum",
               window_mean=dark),
        Target(pixel=(int(bright_index[0]), int(bright_index[1])), kind="film",
               window_mean=bright),
    )


def candidate_transforms(beam_m: tuple[float, float]) -> dict[str, tuple[float, float]]:
    """The five ways a row/col convention can be wrong, as beam positions.

    Identity first, so a correct instrument is confirmed by the first probe. The
    names are what gets reported, and each names a specific edit to
    ``_beam_m_to_scan_px`` — the fix belongs at that boundary, not in a
    workflow that happens to notice.
    """
    x, y = float(beam_m[0]), float(beam_m[1])
    return {
        "identity": (x, y),
        "transpose": (y, x),
        "negate_x": (-x, y),
        "negate_y": (x, -y),
        "negate_both": (-x, -y),
    }


def total_counts(spectrum: Any) -> float:
    """Summed counts, the whole metric.

    Deliberately ignores ``dispersion_ev`` and ``offset_ev``: both come back
    ``0.0`` from PyJEM, so any channel-to-energy reasoning here would be built
    on a calibration that does not exist.
    """
    if spectrum is None:
        raise TargetingRefusal(
            "the spectrometer returned no spectrum. The EDS detector is on the "
            "no-touch list and this tool will not insert it — insert it from "
            "the vendor software and run again"
        )
    return float(np.asarray(spectrum.counts, dtype=np.float64).sum())


def classify(signal: float, vacuum_level: float, film_level: float) -> str:
    """Is ``signal`` a vacuum reading or a film one?

    **Against the survey's own two levels, not against zero.** HAADF carries a
    large detector offset — on the F200 vacuum reads seven to nine thousand
    counts, not nothing — so "near-silent" is an EDS notion that does not
    transfer. An earlier version required the vacuum probe to come in under a
    quarter of the film probe, which no correctly-mapped instrument with a
    detector offset could ever satisfy.

    The survey already measured both levels at the two chosen points. Whichever
    a probe sits nearer is what it is looking at.
    """
    return (
        "vacuum"
        if abs(signal - vacuum_level) <= abs(signal - film_level)
        else "film"
    )


def fast_path_verdict(
    vacuum: float,
    film: float,
    *,
    vacuum_level: float | None = None,
    film_level: float | None = None,
    min_separation: float = MIN_SEPARATION,
) -> Verdict:
    """Two probes: did each land on what the image said was there?

    ``vacuum_level`` and ``film_level`` are the survey's own readings at the two
    targets. Without them this falls back to comparing the probes with each
    other, which still catches a beam that is not moving but cannot tell a
    correct mapping from a shifted one.
    """
    if vacuum_level is None or film_level is None:
        vacuum_level, film_level = min(vacuum, film), max(vacuum, film)

    expected_span = abs(film_level - vacuum_level)
    if expected_span <= 0:
        return Verdict(
            ok=False,
            transform=None,
            detail=(
                "the survey reports the same level at both targets "
                f"({vacuum_level:.0f}), so there is nothing to tell them apart"
            ),
        )

    measured_span = abs(film - vacuum)
    if measured_span < expected_span * min_separation:
        return Verdict(
            ok=False,
            transform=None,
            detail=(
                f"the two probes read {vacuum:.0f} and {film:.0f}, a separation "
                f"of {measured_span:.0f} against the {expected_span:.0f} the "
                "survey measured between the same two points. The beam may not "
                "be moving, or the detector may not be responding"
            ),
        )

    at_vacuum = classify(vacuum, vacuum_level, film_level)
    at_film = classify(film, vacuum_level, film_level)

    if at_vacuum == "vacuum" and at_film == "film":
        return Verdict(
            ok=True,
            transform="identity",
            detail=(
                f"vacuum target read {vacuum:.0f} (survey {vacuum_level:.0f}), "
                f"film target read {film:.0f} (survey {film_level:.0f}) — "
                "the beam lands where the image says"
            ),
        )

    return Verdict(
        ok=False,
        transform=None,
        detail=(
            f"the vacuum target read {vacuum:.0f} and looks like {at_vacuum}; "
            f"the film target read {film:.0f} and looks like {at_film}. The "
            f"survey measured {vacuum_level:.0f} and {film_level:.0f} at those "
            "points, so the beam is not landing where the image says"
        ),
    )


def diagnose(
    probes: list[Probe],
    film: float,
    *,
    vacuum_level: float | None = None,
    film_level: float | None = None,
) -> Verdict:
    """Which candidate transform actually reads as vacuum.

    Exactly one should. Two means the candidates were not distinguishable on
    this target — which happens when a mirrored position lands on another hole,
    and on a lacey specimen that is common rather than exotic. Saying so beats
    naming the first.
    """
    if vacuum_level is None or film_level is None:
        values = [p.total_counts for p in probes] + [film]
        vacuum_level, film_level = min(values), max(values)

    if film_level <= vacuum_level:
        return Verdict(False, None, "no usable reference levels; cannot judge")

    quiet = [
        p for p in probes
        if classify(p.total_counts, vacuum_level, film_level) == "vacuum"
    ]
    listing = ", ".join(f"{p.label}={p.total_counts:.0f}" for p in probes)

    if len(quiet) == 1:
        found = quiet[0]
        return Verdict(
            ok=found.label == "identity",
            transform=found.label,
            detail=(
                f"only '{found.label}' reads as vacuum "
                f"({found.total_counts:.0f}, against a survey vacuum of "
                f"{vacuum_level:.0f} and film of {film_level:.0f}). Fix this in "
                "servers/jeol/server.py::_beam_m_to_scan_px, at the boundary "
                "where the convention is decided"
            ),
        )

    if not quiet:
        return Verdict(
            ok=False,
            transform=None,
            detail=(
                f"no candidate reads as vacuum ({listing}; survey vacuum "
                f"{vacuum_level:.0f}, film {film_level:.0f}). The beam may not "
                "be moving at all, or the chosen target is not over a hole"
            ),
        )

    return Verdict(
        ok=False,
        transform=None,
        detail=(
            f"{len(quiet)} candidates read as vacuum ({listing}) — a mirrored "
            "position landed on another hole, which on a lacey specimen is "
            "common. Re-run: a different target, or a field where the holes are "
            "less symmetric, will separate them"
        ),
    )
