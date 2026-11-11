"""A deterministic model of what the camera sees during the nanobeam alignment.

Not physics: a small, explicit model whose *behaviour* matches what was logged
on the F200 on 2026-11-05 and 2026-11-09, so the alignment controllers can be
developed and tested without the instrument. Every coefficient below names the
log entry it came from, and every one is a guess about magnitude even where the
direction is measured. Replace them with fitted values once a recorded manual
alignment exists.

What it reproduces, in the camera's own pixels (frame centre = optical axis):

**ALIGN** (real-space image of the probe):

- **Beam Align 1 moves the probe.** The BA1 value that centres it is not
  fixed: it walks as CM rises (BA1 Y fell about 0x3A0 per 0x1000 of CM) and
  jumps when CL1 changes (67C0 -> 8000 needed BA1 +0x1D40 / -0x2D30).
- **Focus is set by CL3, and its best value follows CM**: B6C0 at CM 0, A410
  at 3000, A3B0 at 5000, A210 at 8000. OLf also defocuses (it was the focus
  knob in plain STEM).
- **The focused probe grows with CM, and grows less through focus**: lower
  convergence, larger crossover. CM 8000 was too blurry to find an Au particle.
- **Above about CM 6000 the probe turns elliptical**, and the CL stigmator
  corrects it.
- **A tilt error (BA2 away from its ideal) makes the probe move when OLf is
  rocked**; at focus it hardly moves ("a bright core stays where the dot was").
- **An off-centre condenser aperture makes the probe move when CL3 is
  rocked** (SOP 6.6). The aperture is set only by the operator, so its offset
  is a model attribute, never a writable knob.

The last two are kept apart on purpose: they are how SOP 6.6 tells a tilt
error from an aperture error, and a controller that cannot tell them apart
would centre the wrong thing.

**MAG** (the camera sees the transmitted disc): PLA moves the disc, and its
diameter follows the convergence, so it shrinks as CM rises.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np


def _interp(x: float, points: tuple[tuple[float, float], ...]) -> float:
    xs, ys = zip(*points)
    return float(np.interp(x, xs, ys))


@dataclass
class ProbeOpticsModel:
    frame: int = 256

    # --- centring: Beam Align 1 -----------------------------------------
    #: BA1 that centres the probe at CM 0 with the ALIGN preset CL1 (F200,
    #: 2026-11-09).
    ideal_ba1: tuple[int, int] = (0x7800, 0x7EE0)
    #: Image pixels per BA1 count, and the rotation between BA1 axes and the
    #: camera's. Magnitude guessed; the rotation exists on every column.
    ba1_px_per_count: float = 1.0 / 16.0
    ba1_rotation_deg: float = 12.0
    #: Change in the centring BA1 per CM count (2026-11-05: X +0xA0, Y -0x3A0
    #: per 0x1000 while focus was chased with OLf).
    cm_ba1_drift: tuple[float, float] = (0xA0 / 0x1000, -0x3A0 / 0x1000)
    #: Change in the centring BA1 per CL1 count (67C0 -> 8000 needed
    #: +0x1D40 / -0x2D30).
    cl1_ba1_drift: tuple[float, float] = (0x1D40 / 0x1840, -0x2D30 / 0x1840)
    cl1_ref: int = 0xE000

    # --- tilt: Beam Align 2 -----------------------------------------------
    ideal_ba2: tuple[int, int] = (0x6A90, 0x854C)
    #: Sideways pixels per BA2 count per unit of OLf defocus.
    tilt_px_per_count_per_defocus: float = 1.0 / 64.0

    # --- focus -------------------------------------------------------------
    #: Best-focus CL3 against CM, as logged (OLf at its reference).
    cl3_focus_points: tuple[tuple[float, float], ...] = (
        (0x0000, 0xB6C0), (0x3000, 0xA410), (0x5000, 0xA3B0), (0x8000, 0xA210),
    )
    olf_ref: int = 0x8017
    #: Counts of CL3 (or OLf) that make one unit of defocus.
    defocus_counts: float = 0x200
    #: OLf is a stronger focus than CL3 per count; guessed.
    olf_weight: float = 2.0
    #: Focused probe size (sigma, px) at CM 0, and how it grows with CM.
    sigma0_px: float = 2.0
    sigma0_growth_per_cm: float = 1.0 / 0x3000
    #: Growth of the probe per unit defocus at CM 0, and how CM reduces it.
    convergence0: float = 6.0
    convergence_halving_cm: float = 0x1000

    # --- astigmatism ---------------------------------------------------------
    ideal_cls: tuple[int, int] = (0x8BE0, 0x80C0)
    astig_onset_cm: int = 0x5000
    #: Astigmatism per CM count above the onset, along ``astig_angle_deg``.
    astig_per_cm: float = 0.6 / 0x3000
    astig_angle_deg: float = 35.0
    #: Correction per CL stig count.
    astig_per_cls_count: float = 1.0 / 0x400

    # --- the condenser aperture (operator-only) ------------------------------
    #: Sideways pixels per unit of CL3 defocus. (0, 0) = centred.
    aperture_offset: tuple[float, float] = (0.0, 0.0)

    # --- MAG: the transmitted disc ------------------------------------------
    ideal_pla: tuple[int, int] = (0x8010, 0x7FB0)
    pla_px_per_count: float = 1.0 / 8.0
    disc_radius0_px: float = 40.0

    # --- intensity -------------------------------------------------------------
    #: Counts per second in the whole probe or disc, and the dark level.
    flux_per_s: float = 4.0e6
    background: float = 20.0
    full_scale: int = 65535

    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(0))

    # --- the model ---------------------------------------------------------------

    def _lens(self, optics: dict, name: str) -> int:
        return int(optics["lenses"][name]["value"])

    def cl3_focus(self, cm: float) -> float:
        return _interp(cm, self.cl3_focus_points)

    def centring_ba1(self, optics: dict) -> tuple[float, float]:
        """The BA1 that would put the probe on the optical axis right now."""
        cm = self._lens(optics, "CM")
        cl1 = self._lens(optics, "CL1")
        return (
            self.ideal_ba1[0] + self.cm_ba1_drift[0] * cm + self.cl1_ba1_drift[0] * (cl1 - self.cl1_ref),
            self.ideal_ba1[1] + self.cm_ba1_drift[1] * cm + self.cl1_ba1_drift[1] * (cl1 - self.cl1_ref),
        )

    def truth(self, optics: dict) -> dict[str, Any]:
        """The probe (ALIGN) or disc (MAG) the camera would see, without noise."""
        mode = optics.get("function_mode") or {}
        cm = self._lens(optics, "CM")
        cl3 = self._lens(optics, "CL3")
        olf = self._lens(optics, "OLf")
        defl = optics["deflectors"]
        centre = (self.frame - 1) / 2.0

        defocus_cl3 = (cl3 - self.cl3_focus(cm)) / self.defocus_counts
        defocus_olf = self.olf_weight * (olf - self.olf_ref) / self.defocus_counts
        defocus = defocus_cl3 + defocus_olf

        convergence = self.convergence0 / (1.0 + cm / self.convergence_halving_cm)

        if mode.get("index") != 0:
            dx = (defl["PLA"][0] - self.ideal_pla[0]) * self.pla_px_per_count
            dy = (defl["PLA"][1] - self.ideal_pla[1]) * self.pla_px_per_count
            radius = self.disc_radius0_px * convergence / self.convergence0
            return {"kind": "disc", "x": centre + dx, "y": centre + dy, "radius": radius}

        # Shift: BA1 away from the value that centres it, rotated into the frame.
        want = self.centring_ba1(optics)
        bx = (defl["BA1"][0] - want[0]) * self.ba1_px_per_count
        by = (defl["BA1"][1] - want[1]) * self.ba1_px_per_count
        rot = math.radians(self.ba1_rotation_deg)
        sx = math.cos(rot) * bx - math.sin(rot) * by
        sy = math.sin(rot) * bx + math.cos(rot) * by

        # Tilt shows only through OLf defocus; an off-centre aperture only
        # through CL3 defocus. That separation is SOP 6.6's diagnostic.
        tx = (defl["BA2"][0] - self.ideal_ba2[0]) * self.tilt_px_per_count_per_defocus * defocus_olf
        ty = (defl["BA2"][1] - self.ideal_ba2[1]) * self.tilt_px_per_count_per_defocus * defocus_olf
        ax = self.aperture_offset[0] * defocus_cl3
        ay = self.aperture_offset[1] * defocus_cl3

        sigma0 = self.sigma0_px * (1.0 + cm * self.sigma0_growth_per_cm)
        sigma = math.hypot(sigma0, convergence * defocus)

        # Astigmatism as a 2-vector: CM adds it above the onset, CL stig removes it.
        theta = math.radians(2.0 * self.astig_angle_deg)
        amount = max(0.0, cm - self.astig_onset_cm) * self.astig_per_cm
        ax2 = amount * math.cos(theta) - (defl["CL_STIG"][0] - self.ideal_cls[0]) * self.astig_per_cls_count
        ay2 = amount * math.sin(theta) - (defl["CL_STIG"][1] - self.ideal_cls[1]) * self.astig_per_cls_count
        astig = math.hypot(ax2, ay2)
        angle = 0.5 * math.atan2(ay2, ax2)

        return {
            "kind": "probe",
            "x": centre + sx + tx + ax,
            "y": centre + sy + ty + ay,
            "sigma_major": sigma * (1.0 + astig),
            "sigma_minor": sigma / (1.0 + astig),
            "angle_rad": angle,
            "ellipticity": 1.0 - 1.0 / (1.0 + astig) ** 2,
            "defocus": defocus,
            "defocus_cl3": defocus_cl3,
            "defocus_olf": defocus_olf,
        }

    def render(self, optics: dict, exposure_s: float) -> np.ndarray:
        """The camera frame: Poisson counts, clipped at full scale, uint16."""
        t = self.truth(optics)
        n = self.frame
        yy, xx = np.mgrid[0:n, 0:n].astype(float)
        total = self.flux_per_s * float(exposure_s)
        if t["kind"] == "disc":
            r = np.hypot(xx - t["x"], yy - t["y"])
            shape = 1.0 / (1.0 + np.exp((r - t["radius"]) / 0.8))
        else:
            dx, dy = xx - t["x"], yy - t["y"]
            c, s = math.cos(t["angle_rad"]), math.sin(t["angle_rad"])
            u, v = c * dx + s * dy, -s * dx + c * dy
            shape = np.exp(-0.5 * ((u / t["sigma_major"]) ** 2 + (v / t["sigma_minor"]) ** 2))
        norm = shape.sum()
        # A beam entirely off the camera leaves a frame of background, not
        # nothing: that is what the real camera shows, and what a controller
        # has to recognise as "no probe".
        expected = np.full((n, n), self.background) + (total * shape / norm if norm > 0 else 0.0)
        counts = self.rng.poisson(expected)
        return np.minimum(counts, self.full_scale).astype(np.uint16)
