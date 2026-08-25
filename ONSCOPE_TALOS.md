# Talos first contact — the on-scope checklist

The instrument on site is a **Talos**, and nimbus has never touched it. The
Spectra scaffold underneath this branch (PR #17) was written for "the second
TFS instrument" sight-unseen; this file is the ordered work list for first
contact, written for whoever is sitting at the Talos PC — human or agent.
Work top to bottom: every phase is cheaper and safer than the one after it,
and several later steps are decided by earlier answers.

**The output is the deliverable.** Paste every report, error and surprise
back into the PR thread. An accessor that fails or a constant that reads
differently is a *finding*, not a problem — the Themis precedent is
`DIFFRACTION_CAMERA_NAME`, which was wrong (`Ceta` → `BM-Ceta`) until
live-tested.

## Ground rules

- **`SAFETY.md` binds everything here.** Nothing on its DO NOT TOUCH list,
  ever — that includes `XrayServer().Insert(...)`, aperture mechanisms, HT,
  and `GotoWithSpeed` at speed.
- **Read-only first.** Phases 0–3 never move the stage, never take the beam,
  never insert a detector. The discovery suite enforces this: active checks
  sit behind `NIMBUS_ONSCOPE_ACTIVE=1` and stay off until a scientist is
  present and has read the passive output.
- **Never start vendor software that isn't running.** Probes use
  `GetActiveObject` and registry reads only. If TIA/Velox is closed, leave
  it closed and record that.
- **Record, don't infer.** Where a value can't be read, write down "couldn't
  read, here's the error" rather than a plausible guess — unvalidated
  carry-overs are exactly what this visit exists to retire.

## Phase 0 — inventory (no nimbus code involved)

- [x] **Which machines are here?** → Microscope PC `TalosF-9963353` (Win10:
  TEM Server, TIA registered, AutoScript server); support PC `OFFLOAD-XXXX`
  (Win11: Velox offline + AcquisitionStorageServer, no COM stack, now the
  analysis machine with a conda env). `D:\OffloadData\Cedric Lim` on the
  support PC is writable from the scope PC — the shuttle for scripts and
  reports.
- [x] **Python on each** → scope PC: only the AutoScript env, Python 3.11.11
  (Enthought) with numpy 1.23.5 / pyzmq 25.1.2 / pytest / win32com, comtypes
  added from an offline wheel 2026-08-24. Support PC: none originally;
  Miniconda env `nimbus` (3.11) now installed.
- [x] **Is AutoScript installed and licensed?** → yes: client+server
  1.14.0.256, serving on port 7521 (`client.server_host = 'localhost:7521'`).
- [x] **Network path** → support PC reaches the scope PC at 192.168.10.1
  ("Offload Network"); 7521 (AutoScript) open, 7001 (ZMQ) open once the
  server runs. Scope PC has no default gateway (offline).

## Phase 1 — identity (read-only)

The codebase currently has `SpectraMicroscope`; whether that class gets
renamed, subclassed or joined by a `TalosMicroscope` sibling is decided by
what the instrument says it is, not by the sticker on the column.

- [x] **COM identity** → `Configuration.ProductFamily` raw value **2** —
  a Talos reports Talos (read live via `probe_spec` 2026-08-24).
  `CondenserLensSystem = 0` (two-lens), `Stage.Holder = 1` (single tilt at
  probe time, consistent with the AutoScript stage reporting `b = None`).
- [x] **AutoScript identity** → `system.name = 'Talos'`, serial 9963353,
  TEM server 7.25.0.58481, AutoScript client and server 1.14.0.256.
- [x] **EDS hardware** → AutoScript lists one EDS detector, `'DualX'`;
  Velox owns it day-to-day (Velox-era scope). TIA is nevertheless present
  and its `XrayServer` answers read-only: 9 dispersions
  (5/10/20 eV per channel × 6.0/2.9/1.3 µs shaping).

## Phase 2 — which control paths exist (read-only)

- [x] **A5, COM co-residency** → both stacks coexist: `ESVision.Application`,
  `TEMScripting.Instrument` and `TEMAdvancedScripting.AdvancedInstrument`
  are all registered on the scope PC (none in the running-object table,
  which is normal for these out-of-proc servers). The COM EDS path exists.
- [x] **If AutoScript imports**: the full A1–A5 survey → run 2026-08-24,
  report in the PR thread. The A2 tree, the A3 stage shape (x, y, z, a
  floats; **b None** — single-tilt) and the A4 EDS hits are all captured:

      set NIMBUS_ONSCOPE=1
      pytest tests/test_instrument_discovery.py -v -s

  (`-s` matters — the printed report is the deliverable. No pytest on that
  machine? The file runs as a plain script.) Archive
  `nimbus_onscope_report.txt` and paste it into the PR. A2's attribute-tree
  dump is what turns the 21 stub routes in
  `src/nimbus/microscopes/tfs/autoscript.py` into real ones; A3 confirms or
  corrects the assumed `(x, y, z, a, b)` stage shape **before** anything
  drives through it.

## Phase 3 — link bring-up (read-only)

- [x] **Serve** → up on the scope PC 2026-08-24 (AutoScript env python +
  comtypes from the offline wheel); TIAControl constructed against the live
  TEMScripting + ESVision objects.
- [x] **Port `probe_spec`** → ported (per-field defensive) and run first over
  the two-machine link. It returned: `product_family 2`,
  `condenser_lens_system 0`, `stage_holder 1`, COM detectors `['HAADF']`,
  COM cameras **`[]`** (empty — the TEMScripting camera collection has
  nothing on this Velox-era scope; BM-Ceta lives on the AutoScript side),
  and 9 TIA dispersions. Note `DEFAULT_DISPERSION_INDEX = 14` is out of
  range here (valid 0–8) — a Phase 4 correction.
- [x] **Client link** from the support PC → `ping` ok, `lock_status` ok,
  `probe_spec` ok; `get_stage_pos` answers with the expected
  needs-validation stub error (route wiring proven).
- [x] **Lock behaviour** → read-only routes answer without ownership;
  `require` implicitly claims a free instrument (by design); a second
  client's driving request is refused with `LockError` while the first
  holds, and its read-only requests still answer.

## Phase 4 — constants (needs beam + specimen; scientist present)

Every constant on the TFS subclass is an unvalidated carry-over. Validate
each and commit the corrections to this branch:

- [ ] `STEM_MAGNIFICATIONS` — currently empty (= unvalidated); read the
  actual mag table.
- [ ] `HAADF_DETECTOR_NAME` (`"HAADF"`?) and `HAADF_SIGNAL_NAME`
  (`"Analog3"`?).
- [ ] `DIFFRACTION_CAMERA_NAME` — `Ceta` vs `BM-Ceta` vs something else;
  do **not** engage ED, just read the camera list (ED stays supervised per
  `SAFETY.md`).
- [ ] `HAADF_ROT90_K` — measure image↔stage orientation by a small stage
  shift, the way the Themis (1) and JEOL values were. This is one of the two
  `NIMBUS_ONSCOPE_ACTIVE=1` checks.
- [ ] `DEFAULT_DISPERSION_INDEX`, `DEFAULT_STEM_SPOT_SIZE`,
  `DEFAULT_ED_SPOT_SIZE` — confirm against the actual dispersion table and
  reasonable spots for this gun.
- [ ] Stage: five- or six-axis, and whether the setters block until motion
  completes.

## Phase 5 — naming decision

- [ ] With Phase 1 in hand, decide: rename `SpectraMicroscope` → the model
  this actually is, or keep it and add a sibling subclass. Update
  `nimbus acquire --model ...` and the per-model default port to match.
  Constants-only subclasses make this cheap — do it while on-scope facts are
  fresh.

## Phase 6 — EDS reachability (THE open question)

- [x] **A4** → 13 spectroscopy-shaped hits: `analysis.eds.acquire_spectrum`,
  `acquire_spectrum_image` (+ `_internal`), EDS detector list `['DualX']`.
  **AutoScript can carry the EDS experiments on this scope.** EELS lists
  are empty (no EELS hardware).
- [x] **If TIA exists here** → it does, and `XrayServer` answered read-only
  through the server's `probe_spec`: 9 dispersions (5/10/20 eV/ch ×
  6.0/2.9/1.3 µs). Nothing on the DO NOT TOUCH list was approached.
- [x] ~~If TIA does not exist~~ → moot; both EDS paths exist. The design
  choice is now which to prefer (AutoScript's `analysis.eds` looks like the
  richer, supported path), not whether one exists.

## Deliverables

1. `nimbus_onscope_report.txt` (+ any `.npy`/`.png` captures) pasted into
   the PR.
2. Corrected constants and the `probe_spec` port committed to this branch.
3. Answers, one line each, in the PR thread: product family raw value,
   AutoScript yes/no + version, TIA yes/no, EDS path verdict, stage shape,
   Python versions per machine.
