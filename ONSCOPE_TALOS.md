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

- [ ] **Which machines are here?** Microscope PC, support PC, analysis PC —
  hostnames, what runs where (TEM Server / TIA / Velox / anything else), and
  which of them you can put Python code on.
- [ ] **Python on each**: `python --version` (the Themis scope PC is stuck on
  3.8; whether the Talos PC is newer decides how code gets bundled there).
- [ ] **Is AutoScript installed and licensed?**
  `python -c "import autoscript_tem_microscope_client as a; print(a.__file__)"`.
  The Spectra scaffold assumed yes for that scope; for the Talos it is an
  open question, and the answer forks the rest of this list.
- [ ] **Network path** from the analysis machine to whichever PC will serve:
  can you reach port 7001 (ZMQ) and/or the AutoScript service port?

## Phase 1 — identity (read-only)

The codebase currently has `SpectraMicroscope`; whether that class gets
renamed, subclassed or joined by a `TalosMicroscope` sibling is decided by
what the instrument says it is, not by the sticker on the column.

- [ ] **COM identity**, if the COM stack is present:
  `Instrument.Configuration.ProductFamily` — `Tecnai=0, Titan=1, Talos=2`
  (a Themis-Z reports Titan; what a Talos actually reports is the point of
  asking). Record the raw value.
- [ ] **AutoScript identity**, if AutoScript is present:
  `client.service.system.name` / `.version`, and the AutoScript client and
  server versions (survey check A1/A2 captures these).
- [ ] **EDS hardware**: which detector system (Super-X? single SDD?), and
  which software owns it day-to-day (TIA or Velox). Ask the operator; the
  software probes below confirm it.

## Phase 2 — which control paths exist (read-only)

- [ ] **A5, COM co-residency**: run survey check A5 (registry + running-object
  probes for `ESVision.Application`, `TEMScripting.Instrument`,
  `Tecnai.Instrument`). A Velox-era Talos may have **no TIA at all** — if
  `ESVision` is absent, the entire COM EDS path (`XrayServer`) does not
  exist on this scope and EDS needs a different answer (see Phase 6).
- [ ] **If AutoScript imports**: the full A1–A5 survey:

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

- [ ] **Serve**: on the PC that owns the COM stack,
  `python -m nimbus.servers.tfs.spectra_server --port 7001`. The REP loop,
  run lock and `ping` are live even though every instrument-touching body is
  still a stub — so the two-machine deployment is provable before any COM
  code runs.
- [ ] **Port `probe_spec`** from `themis_server.py` (the working precedent
  lives there) and run it first — it enumerates what the COM tree actually
  exposes on this instrument.
- [ ] **Client link** from the analysis machine:
  `SpectraMicroscope.connect(host=...)` → `ping`, `get_stage_pos`,
  `lock_status`. If AutoScript exists: `connect_autoscript(host=...)` →
  `ping`, `get_stage_pos` (the only two routes expected to answer today).
- [ ] **Lock behaviour**: confirm read-only routes answer without ownership
  and driving routes refuse without it.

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

- [ ] **A4**: does anything spectroscopy-shaped exist in the AutoScript
  tree? An empty hit list is a finding: it means AutoScript can never carry
  the EDS experiments and the ZMQ/COM server stays mandatory for them.
- [ ] **If TIA exists here**: confirm `XrayServer` is reachable read-only
  (status/dispersion reads only — insertion and DPP parameters are on the
  DO NOT TOUCH list).
- [ ] **If TIA does not exist** (Velox-only scope): record exactly what
  Velox exposes, if anything. This outcome means EDS on this instrument
  needs a design conversation, not a workaround — stop and report.

## Deliverables

1. `nimbus_onscope_report.txt` (+ any `.npy`/`.png` captures) pasted into
   the PR.
2. Corrected constants and the `probe_spec` port committed to this branch.
3. Answers, one line each, in the PR thread: product family raw value,
   AutoScript yes/no + version, TIA yes/no, EDS path verdict, stage shape,
   Python versions per machine.
