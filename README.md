# NIMBUS

NIMBUS a package for Next-gen infrastructure for Microscopy and Built-in Unified Solutions for Analysis.

**Original author:** Tara Mishra — t.mishra@fkf.mpg.de
**Core collaborators:** Cedric Lim, Alexander Pattison, Karen Bustillo, Peter Ercius, Mary Scott

Multi-modal acquisition (HAADF, EDS, electron diffraction) and tomography
workflows for TFS (Thermo Fisher / FEI) electron microscopes. Originally
written for the FEI Themis at NCEM; refactored into a vendor-abstracted
package layout to support the full TFS family (Themis, Spectra, Titan, …)
with JEOL planned as a future sibling.

See `SAFETY.md` for routines that require a scientist present and for the
DO NOT TOUCH list of COM operations the abstraction deliberately does not
expose.

---

## Architecture in one paragraph

The package separates **microscope control** (what the instrument *can do*)
from **workflows** (algorithms that compose microscope ops) from
**experiments** (end-to-end science protocols). A per-instrument server
runs on the microscope PC and talks the vendor COM stack; clients on the
analysis PC speak to it over ZMQ. Workflows and experiments bind to
capability `Protocol`s, not concrete instrument classes, so any conforming
microscope can run them. See `docs/adr/0001-microscope-vendor-abstraction.md`
at the workspace level for the full design rationale.

## Package layout

```
src/fourdstem_eds/
├── microscopes/
│   ├── capabilities.py      Protocols: STEMImager, EDSSpectrometer,
│   │                                   Diffractor, Tiltable, …
│   ├── transport.py         Transport Protocol + InProcessTransport (for tests)
│   ├── types.py             StagePosition, HAADFFrame, EDSSpectrum,
│   │                        DiffractionFrame, ScreenPosition
│   ├── mock.py              MockMicroscope (no hardware)
│   └── tfs/
│       ├── base.py          TFSMicroscopeBase (concrete, transport-based)
│       ├── themis.py        ThemisMicroscope (Themis-specific constants)
│       └── transport.py     ZMQTransport
├── servers/tfs/
│   └── themis_server.py     Runs on the microscope PC; touches COM
├── workflows/
│   ├── autofocus.py         Bayesian optimisation defocus search
│   ├── grid_scan.py         Tiled HAADF mosaic
│   └── stage_alignment.py   Cross-correlation refinement (backlash fix)
├── experiments/
│   ├── point_eds/           Single-position multi-modal
│   ├── multi_modal_particle/ Particle-finding loop with multi-modal acquire
│   └── tomography/          Tilt series with automated alignment
├── processing/
│   └── particle_finding.py  LoG / Hough / threshold / CoM blob detection
├── datasave/
│   └── save.py              quantem (.zip) + HyperSpy (.hspy) writers
└── config/
    └── kfacs_Titan_300_keV.csv
```

## Quick start

### Install

```bash
pip install -e ".[dev]"           # core + pytest
pip install -e ".[dev,quantem]"   # add quantem support
pip install -e ".[dev,hyperspy]"  # add HyperSpy support
```

### Run the server (microscope PC)

```cmd
python -m fourdstem_eds.servers.tfs.themis_server --port 7001
```

### Connect from the analysis PC

```python
from fourdstem_eds.microscopes.tfs.themis import ThemisMicroscope

mic = ThemisMicroscope.connect('192.168.0.24', port=7001)

# atomic ops
pos = mic.get_stage_position()
frame = mic.acquire_haadf(dwell=3e-6, shape=(512, 512))
spectrum = mic.acquire_eds(beam_position=(0.0, 0.0), dwell=5.0)
```

### Run a workflow

```python
from fourdstem_eds.workflows.autofocus import bayesian_optimisation

best_df = bayesian_optimisation(
    mic, dwell=1e-6, shape=(256, 256),
    bounds=(current_df - 2e-7, current_df + 2e-7),
    num_iterations=10,
)
```

### Run an experiment

```python
import numpy as np
from fourdstem_eds.experiments.tomography import run_tilt_series

result = run_tilt_series(
    mic,
    tilt_steps_radians=np.deg2rad([0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, -65]),
    haadf_dwell=3e-6,
    align=True,             # cross-correlation alignment after each tilt
    save_dir='./tilt_run',
)
```

### Tests (no hardware needed)

```bash
pytest tests/ -v
```

Workflows and experiments are exercised against `MockMicroscope`; the
ZMQ transport is exercised against a local thread-spawned REP socket.

## Architecture references

- Vendor-abstraction design: `EDS_tomo_top/docs/adr/0001-microscope-vendor-abstraction.md`
- Phase plan + active sprint state: `EDS_tomo_top/.scratch/microscope-abstraction/sprintboard.md`
- COM surface reference: `EDS_tomo_top/wiki/entities/themis-com-scripting.md`
- Safety constraints: `SAFETY.md`
