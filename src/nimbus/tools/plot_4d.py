"""Average diffraction pattern of a 4D-STEM archive, with the survey and virtual images.

    nimbus plot-4d <run dir or acquisition.nxs>
    nimbus plot-4d <run dir> --vmax-percentile 99 --mask-centre 60
    nimbus plot-4d <run dir> --linear --no-show

Reads the cube pattern by pattern (a 10x10 scan of 2048^2 frames is ~840 MB,
so it is never loaded whole), averages only the points that were taken, and
plots: the average pattern (log scale by default, the colour scale capped at a
percentile so the transmitted disc does not swallow the Bragg discs), the
survey with the scan points, and the virtual bright- and dark-field maps
stored with the cube. Saves ``average_pattern.png`` and ``.npy`` (the raw,
unmasked average) beside the archive.

Written at the microscope on 2026-11-20 for the first LUT 4D-STEM run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np

#: Where ``DatacubeWriter`` puts the cube (event 0).
CUBE = "entry/measurement/event_00000/diffraction_4d"


def _archive(path: str | Path) -> Path:
    path = Path(path)
    if path.is_dir():
        path = path / "acquisition.nxs"
    if not path.exists():
        raise FileNotFoundError(f"no archive at {path}")
    return path


def average_pattern(path: str | Path) -> dict[str, Any]:
    """The mean of the taken patterns, plus what the plot shows beside it."""
    import h5py

    path = _archive(path)
    with h5py.File(path, "r") as h:
        if f"{CUBE}/image_4d/real" not in h:
            raise ValueError(f"{path} holds no 4D-STEM cube at {CUBE}")
        cube = h[f"{CUBE}/image_4d/real"]
        acq = h[f"{CUBE}/acquisition"]
        rows, cols = cube.shape[:2]
        done = (np.asarray(acq["points_done"][()], dtype=bool) if "points_done" in acq
                else np.ones((rows, cols), bool))
        total = np.zeros(cube.shape[2:], dtype=np.float64)
        peak = np.zeros(cube.shape[2:], dtype=np.float64)
        n = 0
        for r in range(rows):
            for c in range(cols):
                if done[r, c]:
                    frame = cube[r, c]
                    total += frame
                    np.maximum(peak, frame, out=peak)
                    n += 1

        def get(name):
            return acq[name][()] if name in acq else None

        out = {
            "path": path, "mean": total / max(n, 1), "max": peak, "n": n,
            "scan_shape": (rows, cols),
            "frame_shape": tuple(cube.shape[2:]), "dtype": str(cube.dtype), "done": done,
            "survey": get("reference_survey"), "rows_px": get("grid_rows_px"),
            "cols_px": get("grid_cols_px"), "vbf": get("virtual_bright_field"),
            "vdf": get("virtual_dark_field"), "hold": None, "params": None,
            "geometry": None,
        }
        if "hold_correlation" in acq:
            out["hold"] = float(acq["hold_correlation"][()])
        for key in ("run_parameters", "pattern_geometry"):
            raw = acq[key][()] if key in acq else acq.attrs.get(f"_field_{key}")
            if raw is None:
                continue
            try:
                out["params" if key == "run_parameters" else "geometry"] = json.loads(
                    raw.decode() if isinstance(raw, bytes) else str(raw))
            except ValueError:
                pass
    return out


def display_range(mean: np.ndarray, *, vmax_percentile: float = 99.5,
                  mask_centre: float = 0.0) -> tuple[np.ndarray, float, float]:
    """The image to show and its colour limits: centre masked, top capped."""
    shown = np.asarray(mean, dtype=float).copy()
    if mask_centre > 0:
        cy, cx = np.unravel_index(np.argmax(shown), shown.shape)
        yy, xx = np.mgrid[0:shown.shape[0], 0:shown.shape[1]]
        shown[np.hypot(yy - cy, xx - cx) <= mask_centre] = np.nan
    vmax = float(np.nanpercentile(shown, vmax_percentile))
    vmin = max(float(np.nanpercentile(shown, 1)), 1e-3)
    return shown, vmin, max(vmax, vmin * 1.001)


def plot(d: dict[str, Any], *, linear: bool = False, vmax_percentile: float = 99.5,
         mask_centre: float = 0.0, out: str | Path | None = None, show: bool = True) -> Path:
    try:
        import matplotlib
    except ImportError as exc:
        raise SystemExit("nimbus plot-4d needs matplotlib: pip install 'nimbus[plot]' "
                         f"(or conda install matplotlib) -- {exc}") from exc

    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LogNorm

    fig, axes = plt.subplots(2, 2, figsize=(11, 10))
    ax = axes[0, 0]
    shown, vmin, vmax = display_range(d["mean"], vmax_percentile=vmax_percentile,
                                      mask_centre=mask_centre)
    if linear:
        im = ax.imshow(shown, cmap="inferno", vmin=vmin, vmax=vmax)
    else:
        im = ax.imshow(shown, cmap="inferno", norm=LogNorm(vmin=vmin, vmax=vmax))
    ax.set_title(f"average of {d['n']} patterns ({'linear' if linear else 'log'}, "
                 f"capped at {vmax_percentile:g} %)")
    fig.colorbar(im, ax=ax, shrink=0.8, label="counts / pattern")

    ax = axes[0, 1]
    if d["survey"] is not None:
        ax.imshow(d["survey"], cmap="gray")
        if d["rows_px"] is not None and d["cols_px"] is not None:
            rr, cc = np.meshgrid(d["rows_px"], d["cols_px"], indexing="ij")
            ax.scatter(cc[d["done"]], rr[d["done"]], s=10, c="cyan", label="taken")
            if (~d["done"]).any():
                ax.scatter(cc[~d["done"]], rr[~d["done"]], s=10, c="red", label="not taken")
            ax.legend(loc="lower right", fontsize=8)
        ax.set_title("survey and scan points")
    else:
        ax.set_title("no survey stored")

    for ax, key, title in ((axes[1, 0], "vbf", "virtual bright field"),
                           (axes[1, 1], "vdf", "virtual dark field")):
        if d[key] is not None:
            im = ax.imshow(np.where(d["done"], d[key], np.nan), cmap="viridis")
            fig.colorbar(im, ax=ax, shrink=0.8)
        ax.set_title(title)

    hold = d.get("hold")
    fig.suptitle(d["path"].parent.name + (f" — hold correlation {hold:.2f}"
                                          if hold is not None and np.isfinite(hold) else ""))
    fig.tight_layout()
    target = Path(out) if out else d["path"].with_name("average_pattern.png")
    fig.savefig(target, dpi=150)
    np.save(target.with_suffix(".npy"), d["mean"])
    if show:
        plt.show()
    plt.close(fig)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nimbus plot-4d", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", help="run directory or acquisition.nxs")
    parser.add_argument("--linear", action="store_true", help="linear intensity scale")
    parser.add_argument("--vmax-percentile", type=float, default=99.5,
                        help="cap the colour scale at this percentile (centre saturates)")
    parser.add_argument("--mask-centre", type=float, default=0.0,
                        help="blank a disc of this radius (px) around the brightest spot")
    parser.add_argument("--out", default=None, help="PNG path (default: beside the archive)")
    parser.add_argument("--no-show", action="store_true", help="save only, open no window")
    args = parser.parse_args(argv)

    d = average_pattern(args.path)
    print(f"{d['path']}: {d['n']} of {d['done'].size} patterns averaged, frame "
          f"{d['frame_shape']} {d['dtype']}; mean max {d['mean'].max():.1f}")
    target = plot(d, linear=args.linear, vmax_percentile=args.vmax_percentile,
                  mask_centre=args.mask_centre, out=args.out, show=not args.no_show)
    print(f"saved {target} and {target.with_suffix('.npy')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
