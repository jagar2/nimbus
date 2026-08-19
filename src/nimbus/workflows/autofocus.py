from __future__ import annotations

from typing import Protocol

import numpy as np

from .._optional import missing
from ..microscopes.types import HAADFFrame

try:
    from scipy.signal import argrelextrema
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern
except ImportError as exc:  # pragma: no cover - covered by a sys.modules test
    raise missing("Autofocus", exc) from exc


class _Focusable(Protocol):
    """The minimal microscope surface the autofocus workflow needs.

    Equivalent to ``STEMImager & FocusControl`` — defined locally to avoid an
    intersection-type at the call site.
    """

    def set_defocus(self, df_m: float) -> float: ...

    def acquire_haadf(
        self,
        dwell: float,
        shape: tuple[int, int],
        offset: tuple[float, float] = (0.0, 0.0),
        park_beam_at: tuple[float, float] | None = None,
    ) -> HAADFFrame: ...


def evaluate_focus_quality(
    microscope: _Focusable,
    defocus: float,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float] = (0.0, 0.0),
) -> float:
    """Set the defocus, acquire a HAADF frame, return its normalised variance.

    Reference: Optical-property objective from
    https://doi.org/10.1016/0304-3991(90)90081-V.
    """
    microscope.set_defocus(float(defocus))
    frame = microscope.acquire_haadf(dwell, shape, offset)
    image = frame.image
    return float(np.var(image) / np.mean(image) ** 2)


def bayesian_optimisation(
    microscope: _Focusable,
    *,
    dwell: float,
    shape: tuple[int, int],
    offset: tuple[float, float] = (0.0, 0.0),
    bounds: tuple[float, float],
    num_iterations: int = 10,
    ucb_factor: float = 2.0,
    early_stop_factor: float = 0.9,
    rng: np.random.Generator | None = None,
) -> float:
    """Bayesian-optimisation autofocus.

    Search defocus over ``bounds`` using a Gaussian-process surrogate of the
    normalised-variance objective with upper-confidence-bound acquisition.
    Returns the defocus at which the last evaluation was made.

    Algorithm ported from
    ``4DSTEM_EDS/microscopeControl/themis_client.py:306-376``; microscope-
    agnostic — any object that satisfies ``set_defocus`` + ``acquire_haadf``
    works (so the same routine runs under ``MockMicroscope`` in tests and
    against a real ``ThemisMicroscope`` in production).

    Reference: https://doi.org/10.1088/1361-6528/acf938
    """
    if rng is None:
        rng = np.random.default_rng()

    kernel = ConstantKernel() * Matern()
    gp = GaussianProcessRegressor(kernel=kernel, alpha=1e-10)

    x_min, x_max = bounds
    X = np.array([[float(rng.uniform(x_min, x_max))]])
    y = np.array(
        [evaluate_focus_quality(microscope, X[0, 0], dwell, shape, offset)]
    )

    for i in range(num_iterations):
        gp.fit(X, y)
        x = np.linspace(x_min, x_max, 1000).reshape(-1, 1)
        mean, std = gp.predict(x, return_std=True)
        ucb = mean + ucb_factor * std
        x_next = x[np.argmax(ucb)]

        if np.any(np.isclose(X, x_next)):
            continue

        y_next = evaluate_focus_quality(
            microscope, float(x_next[0]), dwell, shape, offset
        )
        X = np.vstack((X, x_next))
        y = np.append(y, y_next)

        if i > 2:
            maxima = argrelextrema(ucb, np.greater)[0]
            if len(maxima) > 0:
                max_ucb = float(np.max(ucb))
                if np.all(ucb[maxima] < max_ucb * early_stop_factor):
                    break

    return float(X[-1, 0])
