"""Demo A: one shared credential deposits a control PC's runs into Dataerai.

Run it from the repository's top:

    UV_NO_SYNC=1 uv run python demos/dataerai/shared_credential.py

No Dataerai instance and no microscope are involved: see ``README.md`` beside
this file for what is a stand-in and what is nimbus's own code.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _demo import (
    Canned,
    DataeraiServer,
    Demo,
    DemoFailed,
    Link,
    Received,
    StorageServer,
    main,
)

TITLE = "Demo A: a shared credential deposits runs into Dataerai (mock)"

#: Made up, and says so. The demo never prints it.
TOKEN = "drai_MADE-UP-demo-token-of-the-shared-account-0000"

PROJECT = "3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d"
PARENT = "9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f"
ACCOUNT = {"id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01", "email": "em-facility@example.org",
           "name": "EM Facility (shared account)"}
SAMPLE = "fkf-tio2-20260808-01"


def _asset(server: DataeraiServer, asset_id: str) -> dict[str, Any]:
    """What the stand-in instance holds of one asset, the parts a reader looks at."""
    asset = server.assets[asset_id]
    metadata = asset.get("metadata") or {}
    record = metadata.get("nimbus_record") or {}
    collection = server.collections.get(server.collection_of(asset_id) or "", {})
    current = server.current_content(asset_id) or {}
    return {
        "id (assigned by the instance)": asset["id"],
        "title": asset.get("title"),
        "alias": asset.get("alias"),
        "record_type": asset.get("record_type"),
        "tags": asset.get("tags"),
        "in the collection": collection.get("title"),
        "whose parent collection is": collection.get("parent_id"),
        "metadata.nimbus_identifier": metadata.get("nimbus_identifier"),
        "metadata.nimbus_record (nimbus's own title and type, and how many values)": {
            "title": record.get("title"), "record_type": record.get("record_type"),
            "keys": len(record.get("keys") or [])},
        "content versions": len(server.contents_of(asset_id)),
        "files of the current version": [
            {"filename": f.get("filename"), "size": f.get("size"),
             "checksum": f.get("checksum")} for f in current.get("files", [])],
    }


def _writes(server: DataeraiServer) -> list[str]:
    return [f"{r.method} {r.path}" for r in server.requests() if r.method not in ("GET", "HEAD")]


def body(demo: Demo) -> None:
    demo.secret(TOKEN)
    demo.keep(PROJECT, PARENT, ACCOUNT["id"])
    server = demo.started(DataeraiServer(TOKEN).start(), "instance-direct")
    storage = demo.started(StorageServer().start(), "storage")
    server.storage = storage
    server.user = dict(ACCOUNT)
    server.add_project(PROJECT, "Microscopy")
    server.add_collection(PARENT, "nimbus runs", PROJECT)
    link = Link(server.port)
    demo.at_end(link.cut)
    demo.ports[link.port] = "instance"

    demo.variables.update({
        "NIMBUS_CATALOG_BACKEND": "dataerai",
        "NIMBUS_CATALOG_HOST": link.url,
        "NIMBUS_CATALOG_PAT": TOKEN,
        "NIMBUS_CATALOG_DATAERAI_PROJECT": PROJECT,
        "NIMBUS_CATALOG_DATAERAI_COLLECTION": PARENT,
        "NIMBUS_OPERATOR": "Ada Lovelace",
    })
    demo.intro(
        "One control PC, one Dataerai credential, one project: every run from the PC is "
        "deposited with the same token into the same place. The instance is the test "
        "suite's stand-in on a loopback port and the microscope is nimbus's MockMicroscope; "
        "the commands are nimbus's own.")

    demo.step("The site's configuration",
              "What an administrator exports once on the control PC. The token is a made-up "
              "one the stand-in instance accepts; the demo does not print it.")
    for name, value in demo.variables.items():
        demo.say(f"export {name}={demo.shown_value(value)}")

    demo.step("Check the instance, reading only",
              "`nimbus check-catalog` signs in, reads the project and the parent collection "
              "and says where deposits will land and which way a large file would go.")
    done = demo.nimbus("check-catalog")
    demo.expect(done.stdout, "Microscopy", "nimbus runs", "Only reads were sent")

    demo.step("List the places the token can see",
              "`nimbus check-catalog --places` lists the projects and, for the configured "
              "project, its collections: how a site finds the two UUIDs it exports.")
    done = demo.nimbus("check-catalog", "--places")
    demo.expect(done.stdout, PROJECT, PARENT)

    demo.step("Prove the token may write",
              "`nimbus check-catalog --write` tries every assumption nimbus makes of the "
              "instance on two probe records, numbered, and moves them to Trash at the end.")
    done = demo.nimbus("check-catalog", "--write")
    demo.expect(done.stdout, "Every assumption held")

    demo.step("A mock run deposits itself when it finishes",
              "A single frame on MockMicroscope, by a script as a person writes one. The run "
              "is archived on disk, and its teardown deposits it: the manifest records the "
              "record's identifier and no error.")
    first = demo.mock_run(SAMPLE)
    if first is None:
        raise DemoFailed("the mock run named no directory")
    demo.on_disk(first)
    manifest = demo.manifest(first, "run_id", "sample_id", "experiment", "complete", "deposit")
    if manifest["deposit"].get("error") is not None:
        raise DemoFailed("the run's own deposit failed")

    demo.step("The record as the instance holds it",
              "Read straight from the stand-in's memory. The asset's ID is one the instance "
              "assigned; nimbus's own identifier is the title, the alias and the metadata "
              "key `nimbus_identifier`; the type is chosen from the experiment "
              "(`single_frame` gives `stem_imaging`); the archive and the preview are its "
              "files.")
    assets = [a for a in server.assets if a not in server.trashed]
    if len(assets) != 1:
        raise DemoFailed(f"the instance holds {len(assets)} records, not 1")
    (asset_id,) = assets
    held = _asset(server, asset_id)
    demo.holds("the stand-in instance holds one record outside Trash:", held)
    if held["record_type"] != "stem_imaging" or not held["metadata.nimbus_identifier"]:
        raise DemoFailed("the record is not typed or named as the demo says")
    demo.holds("and the stand-in object store received, for that record:",
               [{"put to": path, "bytes": size, "sha256": digest}
                for path, (size, digest) in sorted(storage.objects.items())
                if asset_id in path])

    demo.step("Another experiment, another record type",
              "An EDS map of the same sample, on the same mock instrument: its record is "
              "typed `eds` and lies in the same sample's collection.")
    second = demo.mock_run(SAMPLE, "eds_map")
    if second is None:
        raise DemoFailed("the mock run named no directory")
    demo.manifest(second, "run_id", "experiment", "deposit")
    live = [a for a in server.assets if a not in server.trashed]
    demo.holds("the stand-in instance now holds:", [
        {"id": a, "title": server.assets[a].get("title"),
         "record_type": server.assets[a].get("record_type"),
         "in the collection": server.collections.get(
             server.collection_of(a) or "", {}).get("title")} for a in live])
    if sorted(server.assets[a].get("record_type") for a in live) != ["eds", "stem_imaging"]:
        raise DemoFailed("the two records are not typed stem_imaging and eds")

    demo.step("Depositing a run again reuses its record",
              "`nimbus deposit <run>` on the first run finds the record by the run's "
              "identifier and, nothing having changed, sends only reads: the same ID, no "
              "second record, no new content version.")
    before = _writes(server)
    done = demo.nimbus("deposit", str(first))
    after = _writes(server)
    demo.note(f"requests that write, sent to the instance by that command: "
              f"{len(after) - len(before)}")
    again = _asset(server, asset_id)
    demo.holds("the same record afterwards:", {
        key: again[key] for key in ("id (assigned by the instance)", "title",
                                    "content versions")})
    if len(after) != len(before) or again != held:
        raise DemoFailed("the second deposit changed the record")
    if len([a for a in server.assets if a not in server.trashed]) != 2:
        raise DemoFailed("the second deposit made another record")

    demo.step("The instance cannot be reached: the run is kept",
              "The link to the instance is cut (connections are refused). A run still "
              "completes and is archived; its deposit fails, the manifest records the error "
              "and no identifier, and the acquisition does not fail.")
    link.cut()
    demo.note("the link to the instance is cut")
    third = demo.mock_run("fkf-au-20260819-02", NIMBUS_CATALOG_DATAERAI_TIMEOUT_S="1")
    if third is None:
        raise DemoFailed("the mock run named no directory")
    demo.on_disk(third)
    manifest = demo.manifest(third, "run_id", "complete", "deposit")
    if not manifest["complete"] or not manifest["deposit"].get("error"):
        raise DemoFailed("the run was not kept with its error recorded")

    demo.step("The retry succeeds",
              "The link is back. `nimbus deposit <run>` deposits the kept run, and the "
              "manifest now records the record and no error.")
    link.restore()
    demo.note("the link to the instance is restored")
    demo.nimbus("deposit", str(third))
    manifest = demo.manifest(third, "run_id", "deposit")
    if manifest["deposit"].get("error") is not None:
        raise DemoFailed("the retry did not succeed")
    demo.holds("the stand-in instance now holds:", [
        {"id": a, "title": server.assets[a].get("title"),
         "record_type": server.assets[a].get("record_type"),
         "in the collection": server.collections.get(
             server.collection_of(a) or "", {}).get("title")}
        for a in server.assets if a not in server.trashed])

    demo.step("An instance that repeats the token does not make nimbus print it",
              "The stand-in now answers every request with an error whose text repeats the "
              "`Authorization` header it received, as a misbehaving server could. nimbus "
              "reports the refusal with the token hidden.")

    def echo(request: Received) -> Canned | None:
        sent = ", ".join(request.header_values("Authorization"))
        return Canned(400, {"detail": f"bad request; you sent {sent}"})

    server.respond(echo)
    done = demo.nimbus("check-catalog", expect=1)
    server.respond(None)
    demo.expect(done.stdout, "you sent")


if __name__ == "__main__":
    raise SystemExit(main(TITLE, body))
