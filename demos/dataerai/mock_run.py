"""One acquisition on nimbus's simulated microscope, as a person's own script would make it.

nimbus's command line acquires from a real instrument only; anything else is
a Python script importing from ``nimbus.experiments``. This is such a script,
with ``MockMicroscope`` in place of the instrument. Everything after the
microscope is nimbus's own code: the run directory, the NXem archive, and the
deposit a finished run makes of itself where a catalogue is configured.

    python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-tio2-20260808-01
"""

from __future__ import annotations

import argparse
import os
import warnings
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--experiment", choices=("single_frame", "eds_map"),
                        default="single_frame")
    parser.add_argument("--sample-id", required=True)
    args = parser.parse_args(argv)
    # No progress bar: its rate differs from run to run and says nothing here.
    os.environ.setdefault("TQDM_DISABLE", "1")

    import numpy as np

    from nimbus.microscopes.mock import MockMicroscope

    microscope = MockMicroscope(rng=np.random.default_rng(0))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if args.experiment == "single_frame":
            from nimbus.experiments.single_frame import run_single_frame

            result = run_single_frame(microscope, sample_id=args.sample_id,
                                      shape=(16, 16), dwell=1e-5)
        else:
            from nimbus.experiments.eds_map import run_eds_map

            result = run_eds_map(microscope, sample_id=args.sample_id, method="rastered",
                                 scan_shape=(4, 4), eds_dwell=0.001)
    # Not every experiment's result names its run directory; the newest one
    # of the sample under the data root is the run just made.
    directory = getattr(result, "directory", None) or max(
        (Path(os.environ["NIMBUS_DATA_ROOT"]) / args.sample_id).glob("run-*"),
        key=lambda path: path.stat().st_mtime_ns)
    print(f"experiment: {args.experiment} on MockMicroscope")
    print(f"directory : {directory}")
    for warning in caught:
        # zarr's own note about its format is not nimbus's and says nothing of the run.
        if "Consolidated metadata" not in str(warning.message):
            print(f"warning   : {warning.message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
