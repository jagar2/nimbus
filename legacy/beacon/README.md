# BEACON — legacy aberration-correction code

Quarantined from the active package. Out of scope for the current
vendor-abstraction refactor (see `docs/adr/0001-microscope-vendor-abstraction.md`
at the workspace level).

- `Server.py` — BEACON aberration-correction server. Originally by
  Alexander Pattison; talks `TEMScripting` + `ESVision` COM on the
  microscope PC plus the CEOS RPC gateway for the Cs corrector.
- `Client.py` — paired client for the analysis PC.

Preserved verbatim. If/when BEACON is refactored, port from here rather
than fetching from git history.

If you want to actually run BEACON today: copy these two files back to
the appropriate machines and run them as scripts — they're independent
of the `fourdstem_eds` package.
