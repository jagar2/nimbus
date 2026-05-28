## Ported from batch_eds_point_v1.py — SUPERSEDED FORMAT (note-only).
##
## v1 reads a bespoke raw-HDF5 layout (datasets 'haadf_image', 'eds_spectrum',
## 'eds_dispersion', 'beam_position', 'Stage_position' + matching attrs) that
## predates the package. The acquisition saver no longer writes this layout —
## fourdstem_eds.datasave.save now emits quantem Zarr archives (.zip) and/or
## HyperSpy .hspy files.
##
## There is therefore no 1:1 "new call" port of v1. Use the current variants
## instead, both of which load through the package helpers:
##   - batch_eds_point_v2_quantem_ported.py  (load_quantem  → acq.haadf/.eds)
##   - batch_eds_point_v2_hyper_ported.py     (load_hyperspy → _haadf/_eds.hspy)
##   - batch_eds_point_v3_hyper_ported.py     (generalised element/ratio version)
##
## The original v1 is preserved beside this file for reference.
