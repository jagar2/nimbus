# REQ-0002 — First contact with a real Dataerai instance (beta), no microscope

Status: done, 2026-12-13 (all of AC-0002-01..09 met on beta after merge_metadata was enabled there). Owner: Josh Agar.
Source: Tara's review of jagar2/nimbus `dataerai-catalog-backend`, step 1 of the two she proposed:
"Run nimbus check-catalog, then --write, and a mock-run deposit against the real Dataerai
instance." The instance chosen by the owner is **beta**, `https://beta.dataerai.com`.

Code under test: `dataerai-catalog-backend` at `6bea6d8` exactly as Tara reviewed it, plus this
document. It is **not** rebased onto taramatsci/nimbus main (77 commits behind, base v2.0.1);
the rebase is owed before step 2 (instrument run in Berkeley) and is out of scope here.

## Acceptance criteria

- **AC-0002-01** `nimbus check-catalog --places` against beta lists at least one project the
  token can see, and, with the project set, its collections. Status 0.
- **AC-0002-02** `nimbus check-catalog` (read only) against beta ends with status 0 and names
  where deposits will land.
- **AC-0002-03** `nimbus check-catalog --write` against beta ends with `Every assumption held.`
  and status 0. Any assumption that fails is recorded verbatim with its cause.
- **AC-0002-04** `nimbus deposit <run>` of a `single_frame` mock run ends with
  `deposited as <identifier>` and status 0; `run.json` holds that identifier with
  `"error": null`; the asset is read back through the backend and its files are present.
- **AC-0002-05** The same for an `eds_map` mock run (larger archive, second record type).
- **AC-0002-06** A second `nimbus deposit` of an already deposited run sends no second asset.
- **AC-0002-07** `tests/test_dataerai_live.py` passes against beta (shared-credential cases).
- **AC-0002-08** Every record type the backend sent and what beta stored is recorded; where
  beta lacks nimbus's types (DSS-6870 is not on beta), the fallback is recorded as observed.
- **AC-0002-09** What was left on beta (assets, collections, Trash) is listed so it can be
  removed, and nothing outside the chosen project was written.

## Stories

1. S1 — environment and mock runs (no network). Size S.
2. S2 — read-only checks AC-01/02. Size S.
3. S3 — write check AC-03. Size S.
4. S4 — deposits AC-04..06, AC-08. Size S.
5. S5 — live test module AC-07, inventory AC-09, notes. Size S.

## Evidence

`/home/josh/nimbus-beta-20261213/evidence/` (transcripts, numbered in run order) and
`NOTES.md` there. Tokens are never written into evidence or git.

## Result (2026-12-13)

| Criterion | Result |
|---|---|
| AC-0002-01 | met |
| AC-0002-02 | met |
| AC-0002-03 | not met at first: beta answered 403 to merge-metadata, a feature withdrawn platform-wide on beta. Met once it was enabled there |
| AC-0002-04 | met (asset 1668c3a4…, both files verified by sha256) |
| AC-0002-05 | met (asset 37d7c374…, both files verified by sha256) |
| AC-0002-06 | met (no new asset, content version unchanged) |
| AC-0002-07 | met: 4 passed, 1 skipped (personal sign-in, no personal token given) |
| AC-0002-08 | recorded: all nine DSS-6870 types refused; written as `measurement` with nimbus's type in metadata |
| AC-0002-09 | listed in the evidence notes |

Findings: a Dataerai instance must offer `merge_metadata` (to go in DEPLOYMENT.md); check [7]
misnames a disabled feature as a missing permission.
