"""Particle finding methods for HAADF survey images.

Author: Tara Mishra (tpmishra@lbl.gov). Ported into the package as part of
PR 3 with light cleanup (variable shadowing in ``find_centers_of_mass``).
"""

from __future__ import annotations

import numpy as np

from .._optional import missing

try:
    import cv2
    from scipy.ndimage import center_of_mass
    from skimage.feature import blob_log
except ImportError as exc:  # pragma: no cover - covered by a sys.modules test
    raise missing("Particle finding", exc) from exc


class ParticleFinding:
    """Detect particles in a single 2D image. Four methods available:

    * ``log_blob_detection`` — Laplacian of Gaussian (recommended).
    * ``adaptive_thresholding`` — followed by ``find_centers_of_mass``.
    * ``hough_circle_transform`` — for round particles of known radius.
    * ``find_centers_`of_mass`` — on a pre-thresholded mask.
    """

    def __init__(self, image_array: np.ndarray):
        if not isinstance(image_array, np.ndarray):
            raise ValueError("Input must be a NumPy array.")
        if image_array.ndim != 2:
            raise ValueError("Input image must be a single-channel grayscale image.")
        if image_array.dtype != np.uint8:
            image_array = cv2.normalize(
                image_array, None, 0, 255, cv2.NORM_MINMAX
            ).astype(np.uint8)
        self.image = image_array

    def adaptive_thresholding(
        self,
        max_value: int = 255,
        adaptive_method: int = cv2.ADAPTIVE_THRESH_MEAN_C,
        threshold_type: int = cv2.THRESH_BINARY,
        block_size: int = 11,
        C: int = 2,
    ) -> np.ndarray:
        if block_size % 2 == 0 or block_size < 3:
            raise ValueError("block_size must be odd and >= 3.")
        return cv2.adaptiveThreshold(
            self.image, max_value, adaptive_method, threshold_type, block_size, C
        )

    def find_centers_of_mass(self, thresholded_image: np.ndarray) -> list[tuple[float, float]]:
        num_labels, labels_im = cv2.connectedComponents(thresholded_image)
        centers: list[tuple[float, float]] = []
        for component in range(1, num_labels):  # 0 is background
            mask = labels_im == component
            centers.append(center_of_mass(mask))
        return centers

    def hough_circle_transform(
        self,
        dp: float = 1.0,
        min_dist: int = 20,
        param1: int = 50,
        param2: int = 30,
        min_radius: int = 0,
        max_radius: int = 0,
    ) -> list[tuple[int, int, int]]:
        circles = cv2.HoughCircles(
            self.image,
            cv2.HOUGH_GRADIENT,
            dp=dp,
            minDist=min_dist,
            param1=param1,
            param2=param2,
            minRadius=min_radius,
            maxRadius=max_radius,
        )
        if circles is None:
            return []
        return [(x, y, r) for x, y, r in np.round(circles[0, :]).astype("int")]

    def log_blob_detection(
        self,
        min_sigma: float = 1.0,
        max_sigma: float = 50.0,
        num_sigma: int = 10,
        threshold: float = 0.2,
        overlap: float = 0.5,
    ) -> list[tuple[int, int, int]]:
        blobs = blob_log(
            self.image,
            min_sigma=min_sigma,
            max_sigma=max_sigma,
            num_sigma=num_sigma,
            threshold=threshold,
            overlap=overlap,
        )
        return [(int(y), int(x), int(radius)) for y, x, radius in blobs]
