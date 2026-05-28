# Safety notes — `fourdstem_eds`

Operational constraints captured from live testing on the NCEM Themis.

## Routines that require a scientist present

The following are not to be run unsupervised — operate them only with a
scientist nearby who can confirm hardware state and intervene if needed.

### Real autofocus (`workflows/autofocus.py::bayesian_optimisation`)

Drives `set_defocus` over the search range. A wide `bounds` parameter
allows the algorithm to probe very out-of-focus regions, which can stress
the C1 lens loop and waste session time. Always:

- Keep `bounds` tight (±100–300 nm around current defocus typically).
- Verify the search range is acceptable for the current alignment.
- Restore the original defocus afterwards if not satisfied with the result.

### Real electron diffraction (`acquire_ed` and any `run_ed=True` flag)

Engages the bottom-mount Ceta camera. CMOS protector / shutter sequencing
must be correct. Until camera-protector interactions are verified end-to-end
on this stack, operate ED only with supervision:

- `experiments.point_eds.run_point_eds(..., run_ed=False)` by default
- `experiments.multi_modal_particle.run_particle_loop(..., run_ed=False)` by default
- Notebook smoke test (`Notebooks/PR1_PR2_Testing.ipynb`) gates ED behind
  `RUN_ED = False`

When enabling these flags, also confirm the holder / aperture / spot-size
combination doesn't put excess flux on the CMOS sensor.

## Operations the abstraction never performs

Per the DO NOT TOUCH list in `wiki/entities/themis-com-scripting.md`,
the public API does not expose these COM operations:

- `Gun.HTValue` / `HTState` setters
- `BlankerShutter.ShutterOverrideOn` setter
- `Vacuum.RunBufferCycle()`
- `AutoLoader.*` movement commands
- `TemperatureControl.ForceRefill()`
- `ApertureMechanism.Retract / Enable / Disable`, aperture absolute position
- `Stage.GotoWithSpeed` at extreme speeds (the API accepts `speed` but the
  caller is responsible for picking sane values; tilt speeds in particular
  carry pole-piece-collision risk on tilt holders)
- `Illumination.Normalize(nmAll)` / `Projection.Normalize(pnmAll)` /
  `NormalizeAll()` mid-experiment
- `InstrumentModeControl.InstrumentMode` setter mid-acquisition
- `tia.XrayServer().Insert(...)` (SuperX physical insertion)
- `tia.XrayServer().Dxp().SetParameter(...)` (DPP firmware parameters)
- `tia.XrayServer().CreateDispersion / DeleteDispersion / ChangeDispersion`
- `tia.XrayServer().SegmentSelection` setter (disabling SuperX segments)
- `Camera.MainScreen` setter during high beam current (phosphor damage)

If you need one of these for an experiment, surface it explicitly to a
scientist first.
