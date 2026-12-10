# Demo A: a shared credential deposits runs into Dataerai (mock)

The output of one real run of `demos/dataerai/shared_credential.py`, step by step: the sentences before each block are the script's own, and each block is what the script printed. Nothing here was written by hand. Only what differs from one run to the next is replaced by a name: the temporary folder (`<tmp>`), this checkout (`<repo>`), loopback ports (`<instance>`, `<storage>`, ...), the identifiers the stand-in instance made up (`<uuid-1>`, ...; the same name is the same identifier throughout), run names (`run-<time>-1`, ...) and the hash of one in a record's identifier (`-r<hash-1>`, ...), SHA-256 checksums (`<sha256-1>`, ...), the digits of the systemd unit's name, and times and times left (`<time>`).

Regenerate it with `UV_NO_SYNC=1 uv run python demos/dataerai/shared_credential.py --transcript demos/dataerai/shared_credential.md`.

One control PC, one Dataerai credential, one project: every run from the PC is deposited with the same token into the same place. The instance is the test suite's stand-in on a loopback port and the microscope is nimbus's MockMicroscope; the commands are nimbus's own.

## 1. The site's configuration

What an administrator exports once on the control PC. The token is a made-up one the stand-in instance accepts; the demo does not print it.

```text
export NIMBUS_DATA_ROOT=<tmp>/data
export NIMBUS_CATALOG_BACKEND=dataerai
export NIMBUS_CATALOG_HOST=http://127.0.0.1:<instance>
export NIMBUS_CATALOG_PAT=<made-up token, not shown>
export NIMBUS_CATALOG_DATAERAI_PROJECT=3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d
export NIMBUS_CATALOG_DATAERAI_COLLECTION=9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f
export NIMBUS_OPERATOR=Ada Lovelace
```

## 2. Check the instance, reading only

`nimbus check-catalog` signs in, reads the project and the parent collection and says where deposits will land and which way a large file would go.

```text
$ nimbus check-catalog
catalog: http://127.0.0.1:<instance> (Dataerai)
token: from NIMBUS_CATALOG_PAT

[0] is the token accepted?
    OK — the token was accepted (from NIMBUS_CATALOG_PAT); signed in as EM Facility (shared account).
      This does not prove the token may write: a token without the write
      scope is refused at the first deposit.

[1] can the token see the project (NIMBUS_CATALOG_DATAERAI_PROJECT)?
    OK — 3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d: Microscopy

[2] can the token see the parent collection (NIMBUS_CATALOG_DATAERAI_COLLECTION)?
    OK — 9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f: nimbus runs, owned by that project, is the parent collection.
      Each sample's runs go in a collection of the sample's name
      under it, made at that sample's first deposit; a record with
      no sample goes in the parent itself.

Large files from this control PC:
      The dataerai extra is not installed (pip install 'nimbus[dataerai]'), so
      Dataerai's daemon is not used: every file will go by a single upload
      (one presigned PUT), whatever its size. The storage may refuse a file
      for its size; the extra allows larger files, through the daemon.

==============================================================
Deposits will land at http://127.0.0.1:<instance>, in project Microscopy (3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d): each sample's runs in a collection of its name under the parent collection nimbus runs (9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f).
Only reads were sent. The probes that write were not run: nimbus check-catalog --write runs them. It makes two records, nimbus-selfcheck-<time>, in a collection nimbus-selfcheck under the parent, and moves the records to Dataerai's Trash at its end.
[exit status 0]
```

## 3. List the places the token can see

`nimbus check-catalog --places` lists the projects and, for the configured project, its collections: how a site finds the two UUIDs it exports.

```text
$ nimbus check-catalog --places
catalog: http://127.0.0.1:<instance> (Dataerai)
token: from NIMBUS_CATALOG_PAT

Projects this token can see (1), for NIMBUS_CATALOG_DATAERAI_PROJECT:
  3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d  Microscopy  [direct]

Collections of project 3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d (1), for NIMBUS_CATALOG_DATAERAI_COLLECTION, the parent of each sample's collection:
  9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f  nimbus runs  (top level)  <- the parent in use (NIMBUS_CATALOG_DATAERAI_COLLECTION), with 0 collection(s) under it, one for each sample, not listed
[exit status 0]
```

## 4. Prove the token may write

`nimbus check-catalog --write` tries every assumption nimbus makes of the instance on two probe records, numbered, and moves them to Trash at the end.

```text
$ nimbus check-catalog --write
catalog: http://127.0.0.1:<instance> (Dataerai)
token: from NIMBUS_CATALOG_PAT

[0] is the token accepted?
    OK — the token was accepted (from NIMBUS_CATALOG_PAT); signed in as EM Facility (shared account).
      This does not prove the token may write: a token without the write
      scope is refused at the first deposit.

[1] can the token see the project (NIMBUS_CATALOG_DATAERAI_PROJECT)?
    OK — 3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d: Microscopy

[2] can the token see the parent collection (NIMBUS_CATALOG_DATAERAI_COLLECTION)?
    OK — 9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f: nimbus runs, owned by that project, is the parent collection.
      Each sample's runs go in a collection of the sample's name
      under it, made at that sample's first deposit; a record with
      no sample goes in the parent itself.

Large files from this control PC:
      The dataerai extra is not installed (pip install 'nimbus[dataerai]'), so
      Dataerai's daemon is not used: every file will go by a single upload
      (one presigned PUT), whatever its size. The storage may refuse a file
      for its size; the extra allows larger files, through the daemon.

==============================================================
Deposits will land at http://127.0.0.1:<instance>, in project Microscopy (3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d): each sample's runs in a collection of its name under the parent collection nimbus runs (9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f).

The probes that write, on two records, nimbus-selfcheck-<time> and nimbus-selfcheck-<time>-b,
in a collection nimbus-selfcheck under the parent collection:

[1] does a create with no ID of nimbus's choosing land in the collection asked for, found once by the lookup, and is a repeated create the same asset, writing nothing?
    OK — made <uuid-1> in the collection nimbus-selfcheck (<uuid-2>), with no ID of nimbus's choosing; the lookup finds it once; a repeated create was answered 200 with the same asset, and wrote nothing.

[2] is the child collection made once (nimbus-selfcheck asked for twice)?
    OK — asked for twice, it is the same collection, <uuid-2>.

[3] does the metadata lock hold, and does a replace replace the document whole?
    OK — a replace with the stamp as read was taken and replaced the document whole (a changed nested value replaced, a dropped key gone); a replace with the stamp of before was answered 409.

[4] do value, unit and term_iri come back unchanged, does a null keep its key, and do texts stay texts?
    OK — value, unit and term_iri came back unchanged, the null kept its key, and the texts '7054117', 'true', '1e5', '2026-09-18' came back as texts.

[5] does the instance alter what was measured, and no more?
    OK — the text '[1, 2]' came back as the list [1, 2], the float 1e+23 as a number of the same value, and the text '[see note 4]' as it was sent.

[6] does the relation 'derived-from' read back by its name, once, after linking twice?
    OK — linked twice, the listing holds one outgoing edge to nimbus-selfcheck-<time>-b, typed 'derived-from'.

[7] does a small file upload through a transfer, verified, does a second keep the first, and is the first not uploaded again?
    OK — two files uploaded through transfers, each completion answered completed; the content lists each with the sha256: checksum declared and the instance's verification of it; the second version keeps the first file; attaching the first again uploaded nothing.

[8] do tags read back, and which record type will a run be written with?
    OK — tags read back. The instance has the nine electron-microscopy record types of DSS-6870, so a run is written with its technique's type: single_frame as stem_imaging, eds_map as eds, point_eds as eds, saed as electron_diffraction, tilt_series as electron_tomography, tracked_tilt_series as electron_tomography, particle_loop as electron_microscopy, and any other experiment as experiment.

The dataerai extra is not installed, so Dataerai's daemon was not tried.

Moved the check's records to Dataerai's Trash: nimbus-selfcheck-<time> (<uuid-1>), nimbus-selfcheck-<time>-b (<uuid-3>). They hold their quota there until they are deleted from Trash.
The collection nimbus-selfcheck is left under the parent (NIMBUS_CATALOG_DATAERAI_COLLECTION) for the next check.

==============================================================
Every assumption held. This instance behaves as nimbus's Dataerai backend and its test double assume.
[exit status 0]
```

## 5. A mock run deposits itself when it finishes

A single frame on MockMicroscope, by a script as a person writes one. The run is archived on disk, and its teardown deposits it: the manifest records the record's identifier and no error.

```text
$ python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-tio2-20260808-01
experiment: single_frame on MockMicroscope
directory : <tmp>/data/fkf-tio2-20260808-01/run-<time>-1
[exit status 0]

# the run on disk, <tmp>/data/fkf-tio2-20260808-01/run-<time>-1:
acquisition.nxs  preview.png  run.json  store.zarr
# <tmp>/data/fkf-tio2-20260808-01/run-<time>-1/run.json, the keys run_id, sample_id, experiment, complete, deposit:
{
  "complete": true,
  "deposit": {
    "error": null,
    "identifier": "fkf-tio2-20260808-01-r<hash-1>"
  },
  "experiment": "single_frame",
  "run_id": "run-<time>-1",
  "sample_id": "fkf-tio2-20260808-01"
}
```

## 6. The record as the instance holds it

Read straight from the stand-in's memory. The asset's ID is one the instance assigned; nimbus's own identifier is the title, the alias and the metadata key `nimbus_identifier`; the type is chosen from the experiment (`single_frame` gives `stem_imaging`); the archive and the preview are its files.

```text
# the stand-in instance holds one record outside Trash:
{
  "alias": "fkf-tio2-20260808-01-r<hash-1>",
  "content versions": 2,
  "files of the current version": [
    {
      "checksum": "sha256:<sha256-1>",
      "filename": "acquisition.nxs",
      "size": 50544
    },
    {
      "checksum": "sha256:<sha256-2>",
      "filename": "preview.png",
      "size": 462
    }
  ],
  "id (assigned by the instance)": "<uuid-4>",
  "in the collection": "fkf-tio2-20260808-01",
  "metadata.nimbus_identifier": "fkf-tio2-20260808-01-r<hash-1>",
  "metadata.nimbus_record (nimbus's own title and type, and how many values)": {
    "keys": 57,
    "record_type": "experiment",
    "title": "fkf-tio2-20260808-01 acquisition"
  },
  "record_type": "stem_imaging",
  "tags": [
    "nimbus",
    "electron-microscopy"
  ],
  "title": "fkf-tio2-20260808-01-r<hash-1>",
  "whose parent collection is": "9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f"
}
# and the stand-in object store received, for that record:
[
  {
    "bytes": 462,
    "put to": "/nimbus-acceptance/<uuid-5>/<uuid-4>/<uuid-6>/preview.png",
    "sha256": "<sha256-2>"
  },
  {
    "bytes": 50544,
    "put to": "/nimbus-acceptance/<uuid-5>/<uuid-4>/<uuid-7>/acquisition.nxs",
    "sha256": "<sha256-1>"
  }
]
```

## 7. Another experiment, another record type

An EDS map of the same sample, on the same mock instrument: its record is typed `eds` and lies in the same sample's collection.

```text
$ python demos/dataerai/mock_run.py --experiment eds_map --sample-id fkf-tio2-20260808-01
experiment: eds_map on MockMicroscope
directory : <tmp>/data/fkf-tio2-20260808-01/run-<time>-2
[exit status 0]

# <tmp>/data/fkf-tio2-20260808-01/run-<time>-2/run.json, the keys run_id, experiment, deposit:
{
  "deposit": {
    "error": null,
    "identifier": "fkf-tio2-20260808-01-r<hash-2>"
  },
  "experiment": "eds_map",
  "run_id": "run-<time>-2"
}
# the stand-in instance now holds:
[
  {
    "id": "<uuid-4>",
    "in the collection": "fkf-tio2-20260808-01",
    "record_type": "stem_imaging",
    "title": "fkf-tio2-20260808-01-r<hash-1>"
  },
  {
    "id": "<uuid-8>",
    "in the collection": "fkf-tio2-20260808-01",
    "record_type": "eds",
    "title": "fkf-tio2-20260808-01-r<hash-2>"
  }
]
```

## 8. Depositing a run again reuses its record

`nimbus deposit <run>` on the first run finds the record by the run's identifier and, nothing having changed, sends only reads: the same ID, no second record, no new content version.

```text
$ nimbus deposit <tmp>/data/fkf-tio2-20260808-01/run-<time>-1
depositing run-<time>-1 (fkf-tio2-20260808-01) from <tmp>/data/fkf-tio2-20260808-01/run-<time>-1 ...
deposited as fkf-tio2-20260808-01-r<hash-1>
[exit status 0]

# requests that write, sent to the instance by that command: 0
# the same record afterwards:
{
  "content versions": 2,
  "id (assigned by the instance)": "<uuid-4>",
  "title": "fkf-tio2-20260808-01-r<hash-1>"
}
```

## 9. The instance cannot be reached: the run is kept

The link to the instance is cut (connections are refused). A run still completes and is archived; its deposit fails, the manifest records the error and no identifier, and the acquisition does not fail.

```text
# the link to the instance is cut
$ NIMBUS_CATALOG_DATAERAI_TIMEOUT_S=1 python demos/dataerai/mock_run.py --experiment single_frame --sample-id fkf-au-20260819-02
experiment: single_frame on MockMicroscope
directory : <tmp>/data/fkf-au-20260819-02/run-<time>-3
warning   : the run was archived, but depositing it into the catalog failed: DataeraiError: could not reach http://127.0.0.1:<instance> for GET /api/assets/ after 4 tries: ConnectionRefusedError: Connection refused. The archive is at <tmp>/data/fkf-au-20260819-02/run-<time>-3. Retry with: nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-3
[exit status 0]

# the run on disk, <tmp>/data/fkf-au-20260819-02/run-<time>-3:
acquisition.nxs  preview.png  run.json  store.zarr
# <tmp>/data/fkf-au-20260819-02/run-<time>-3/run.json, the keys run_id, complete, deposit:
{
  "complete": true,
  "deposit": {
    "error": "DataeraiError: could not reach http://127.0.0.1:<instance> for GET /api/assets/ after 4 tries: ConnectionRefusedError: Connection refused",
    "identifier": null
  },
  "run_id": "run-<time>-3"
}
```

## 10. The retry succeeds

The link is back. `nimbus deposit <run>` deposits the kept run, and the manifest now records the record and no error.

```text
# the link to the instance is restored
$ nimbus deposit <tmp>/data/fkf-au-20260819-02/run-<time>-3
depositing run-<time>-3 (fkf-au-20260819-02) from <tmp>/data/fkf-au-20260819-02/run-<time>-3 ...
deposited as fkf-au-20260819-02-r<hash-3>
[exit status 0]

# <tmp>/data/fkf-au-20260819-02/run-<time>-3/run.json, the keys run_id, deposit:
{
  "deposit": {
    "error": null,
    "identifier": "fkf-au-20260819-02-r<hash-3>"
  },
  "run_id": "run-<time>-3"
}
# the stand-in instance now holds:
[
  {
    "id": "<uuid-4>",
    "in the collection": "fkf-tio2-20260808-01",
    "record_type": "stem_imaging",
    "title": "fkf-tio2-20260808-01-r<hash-1>"
  },
  {
    "id": "<uuid-8>",
    "in the collection": "fkf-tio2-20260808-01",
    "record_type": "eds",
    "title": "fkf-tio2-20260808-01-r<hash-2>"
  },
  {
    "id": "<uuid-9>",
    "in the collection": "fkf-au-20260819-02",
    "record_type": "stem_imaging",
    "title": "fkf-au-20260819-02-r<hash-3>"
  }
]
```

## 11. An instance that repeats the token does not make nimbus print it

The stand-in now answers every request with an error whose text repeats the `Authorization` header it received, as a misbehaving server could. nimbus reports the refusal with the token hidden.

```text
$ nimbus check-catalog
catalog: http://127.0.0.1:<instance> (Dataerai)
token: from NIMBUS_CATALOG_PAT

[0] is the token accepted?
    FAILED — http://127.0.0.1:<instance> answered 400 to GET /api/me/. It said: bad request; you sent Bearer <the token>
[exit status 1]
```

## 12. Nothing is left behind

The stand-ins are stopped and the temporary folder is removed; the demo then checks that no process of its own is running, that the invoking user's own ~/.nimbus is as it was, and that no token reached the output.

```text
# no process of the demo is running
# <tmp> is removed
# the invoking user's own ~/.nimbus: there was none, and there is none
# 1 made-up token(s) were looked for in every line printed above, whole and in any run of 12 of their characters, in either letter case: none was found
```
