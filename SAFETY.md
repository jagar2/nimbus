# Safety notes

Operational constraints for both instrument families this package drives.
Where a constraint came from live testing, the instrument is named — a limit
measured on one column is not automatically a limit on another, and several
of these were found the expensive way.

Adding a vendor does not create an exception to anything here.

## Agent interface

The `nimbus agent-simulator` command is **simulation only**. It constructs a
mock client internally; it accepts no instrument address, vendor method,
hardware client, Python expression or stage-movement parameter. Its artifacts
are synthetic NumPy arrays, not NXem acquisitions from an instrument.

Agents authenticate independently but share one coordinator, execution thread
and session scan-time budget. Acquisition requires a separate local operator
approval. No approval or ownership-override tool is exposed to agents.

This milestone is **not a certification of unattended microscope control**.
Before enabling hardware, require positive capability and prepared-state
checks, authenticated instrument ownership with lease renewal/fencing,
execution-time approval/state checks, measured exposure limits, verified beam
cleanup and review of alternative network/control paths. The existing
companion pen and vendor RPC interfaces must not be exposed as agent tools.

See [the simulator guide](src/nimbus/agent/README.md) for the current boundary.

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

Engages a bottom-mount camera — the Ceta on the Thermo Fisher columns,
`TVCAM_B` on the JEM-F200. CMOS protector and shutter sequencing must be
correct, and that sequencing is **not verified end to end on this stack**.
Until it is, operate ED only with supervision:

- `experiments.point_eds.run_point_eds(..., run_ed=False)` by default
- `experiments.multi_modal_particle.run_particle_loop(..., run_ed=False)` by
  default
- `experiments.saed.run_saed` engages the camera whenever it is called

When enabling these flags, confirm the holder / aperture / spot-size
combination does not put excess flux on the sensor. On Thermo Fisher columns
note that a *lower* spot number is *more* current, which is why the
diffraction default is spot 9 rather than the spot 3 used for STEM and
spectroscopy.

## Operations the abstraction never performs

### Thermo Fisher — COM calls not exposed

This list is the authority for the TFS side; it is not mirrored by a constant
in the code.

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

### JEOL — PyJEM calls not exposed

Enforced in code as `EXCLUDED_CALLS` in `microscopes/jeol/models.py`, which
is the authoritative list. By area: high tension; gun and emission, including
`GUN3.SetBeamSw`, which **initiates filament heating**; every `Apt3` aperture
setter; `Detector3.SetScreen` and `SetPosition`; the `VACUUM3` monitor
switches (every other `VACUUM3` method is read-only and *is* exposed); and
`Nitrogen3` entirely.

Two have no Thermo Fisher analogue, so they would be missed by anyone porting
the TFS list across:

- **`Stage3.SetOrg()`** drives *all five* axes to origin, tilts included — one
  call producing a large uncommanded move with a specimen and inserted
  detectors in the path.
- **`detector.AutoFocus`, `AutoZ`, `AutoStigmator`, `AutoOrientation`,
  `AutoContrastBrightness`** are instrument-side routines that move the stage
  and lenses outside this package's control and outside its logging; `AutoZ`
  moves stage Z. Excluded not because they are unsafe in an operator's hands,
  but because an unlogged instrument-initiated move breaks the provenance
  claim.

Anything PyJEM exposes that is **not documented** is out of scope by default —
add it to that list rather than to the abstraction.

### JEOL — the one optics setter that is used

Everything else on `EOS3` is a getter: the package reads the column and
refuses rather than driving it. One setter is an exception, and it moves
lenses.

**`EOS3.SetSelector`** selects the camera length, and the server refuses it
outside a diffraction mode. PyJEM documents the call as "Mag or camera length
or rocking angle number value": in DIFF it is the camera length, in MAG it is
the magnification, so a sweep run in the wrong mode would step the
magnification and archive images that are not diffraction patterns. The guard
matches on the mode name from `GetFunctionMode()`.

`settle_s` is caller-supplied and deliberately un-tuned. The read-back
confirms the index, **not** that the optics have stopped moving — `EOS3` has
no readiness flag, and how long a lens takes to settle is a property of the
column, so a constant measured on the F200 would be a guess elsewhere that
read like a measurement. It is recorded in the reply, so a frame taken too
soon is identifiable afterwards.

### JEOL — deliberately not exposed, and not on the exclusion list either

- **`EOS3.SelectTemStem`** — crossing TEM/STEM changes which lens system forms
  the image and which detectors mean anything, and nothing here has measured
  what it does to the stored camera-length table or the pixel-size
  calibration.
- **`EOS3.SelectProbMode`** (TEM / EDS / NBD / CBD) — **the open safety
  question.** NBD and CBD concentrate the beam into a few nanometres, raising
  dose rate by orders of magnitude against parallel illumination, and
  `probe_current` has no PyJEM accessor — so this package cannot estimate the
  dose it would be delivering to a specimen. Surface it to a scientist before
  it is exposed, not after.

Note also that `GetEmissionCurrentValue()` reports **gun emission**, around
120 µA, and is *not* the dose figure. Condenser apertures, spot size and the
objective aperture sit between gun and specimen, so emission exceeds the beam
current at the specimen by roughly six orders of magnitude. Any dose statement
resting on it is wrong by about that much.

---

If you need one of these operations for an experiment, surface it explicitly
to a scientist first.
