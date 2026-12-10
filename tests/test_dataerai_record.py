"""How a record is carried by a Dataerai asset, and read back: ``backends/dataerai_record``.

Pure data, so no server: what a record becomes, what is refused before
anything is sent, and which differences between what was sent and what the
instance holds are the ones it was measured to make (first and second live
reports of 2026-12-08) and which are not.
"""

from __future__ import annotations

import pytest

from nimbus.catalog import CatalogRecord
from nimbus.catalog.backends.dataerai_record import (
    UnreadableAsset,
    asset_type,
    checked,
    differing_paths,
    document,
    external_entries,
    payload_entries,
    record_of,
    replaced,
    same_value,
    tags_after,
    unchanged_checksums,
    with_payload,
    with_reference,
)
from nimbus.metadata.conventions import is_catalog_identifier

IDENT = "fkf-tio2-20260808-01-run-1"


def _record(**changes):
    fields = dict(identifier=IDENT, title="T", record_type="experiment",
                  extras={"entry.instrument.name": {"value": "Themis", "term_iri": "x"},
                          "optics.defocus": {"value": 1.5e-07, "unit": "m"},
                          "optics.absent": {"value": None}},
                  tags=["nimbus", "electron-microscopy"], sample_id="fkf-tio2-20260808-01")
    fields.update(changes)
    return CatalogRecord(**fields)


def _asset(metadata, **fields):
    asset = {"id": "5e1f0a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b", "title": IDENT, "alias": IDENT,
             "description": "T", "record_type": "experiment",
             "tags": ["nimbus", "electron-microscopy"], "metadata": metadata}
    asset.update(fields)
    return asset


# --- the identifier policy, held whole -----------------------------------------------


@pytest.mark.parametrize("value, allowed", [
    (IDENT, True), ("a" * 50, True), ("a_b-1", True),
    ("a" * 51, False), ("", False), ("UPPER", False), ("a b", False),
    (f"{IDENT}\n", False), (1, False), (None, False),
])
def test_an_identifier_is_held_to_the_policy_as_a_whole(value, allowed):
    """``re.match`` with ``$`` takes a trailing line break; a title with one is another name."""
    assert is_catalog_identifier(value) is allowed


# --- what a record becomes -------------------------------------------------------------


def test_the_extras_are_nested_by_their_dots_and_the_keys_listed_to_un_nest_them():
    doc = document(_record())
    assert doc["entry"] == {"instrument": {"name": {"value": "Themis", "term_iri": "x"}}}
    assert doc["optics"] == {"defocus": {"value": 1.5e-07, "unit": "m"},
                             "absent": {"value": None}}
    assert doc["nimbus_identifier"] == IDENT
    assert doc["nimbus_record"] == {
        "title": "T", "record_type": "experiment",
        "keys": ["entry.instrument.name", "optics.absent", "optics.defocus"],
        "tags": ["nimbus", "electron-microscopy"]}


def test_a_tuple_is_written_as_the_list_json_makes_of_it_and_the_record_is_not_changed():
    record = _record(extras={"stage.position": {"value": (1.0, 2.0)}})
    doc = document(record)
    assert doc["stage"]["position"]["value"] == [1.0, 2.0]
    doc["stage"]["position"]["value"].append(3.0)
    assert record.extras["stage.position"]["value"] == (1.0, 2.0)


def test_what_was_written_reads_back_as_it_was_written():
    record = _record(tags=["nimbus", "in  situ"])
    asset = _asset(document(record), tags=["nimbus", "in situ", "reviewed"])
    got = record_of(IDENT, asset, [])
    assert (got.identifier, got.title, got.record_type) == (IDENT, "T", "experiment")
    assert got.extras == record.extras
    assert got.tags == ["nimbus", "in  situ", "reviewed"]


def test_a_key_a_person_removed_is_not_given_back_and_no_key_of_the_backends_own_is():
    doc = document(_record())
    del doc["optics"]["absent"]
    doc["nimbus_payloads"] = [{"filename": "a.nxs"}]
    doc["nimbus_record"]["keys"].append("nimbus_payloads")
    got = record_of(IDENT, _asset(doc), [])
    assert sorted(got.extras) == ["entry.instrument.name", "optics.defocus"]


def test_an_asset_made_by_hand_is_read_as_it_stands():
    asset = _asset({"note": "keep", "nimbus_payloads": []}, description="by hand",
                   record_type="sample_specimen", tags=["mine"])
    got = record_of(IDENT, asset, [])
    assert (got.title, got.record_type, got.tags) == ("by hand", "sample_specimen", ["mine"])
    assert got.extras == {"note": "keep"}


@pytest.mark.parametrize("metadata", [
    [], "text",
    {"nimbus_identifier": IDENT},
    {"nimbus_identifier": IDENT, "nimbus_record": {"title": "T", "record_type": "x",
                                                   "keys": "a", "tags": []}},
])
def test_an_asset_not_in_the_shape_nimbus_writes_is_not_read_as_a_record(metadata):
    with pytest.raises(UnreadableAsset):
        record_of(IDENT, _asset(metadata), [])


# --- refused before anything is sent ------------------------------------------------------


def test_the_contract_suites_record_can_be_carried():
    from nimbus.catalog import record_from_tree
    from tests.test_catalog_contract import SAMPLE, _tree

    checked(record_from_tree(_tree(), sample_id=SAMPLE, run_id="run-1"))
    checked(_record(sample_id=None))


@pytest.mark.parametrize("changes, named", [
    ({"identifier": "A-b"}, "'A-b'"),
    ({"sample_id": "fkf-tio2-2026"}, "fkf-tio2-2026"),
    ({"title": None}, "title"),
    ({"tags": ["ok", 3]}, "tags"),
    ({"extras": {"a..b": {}}}, "'a..b'"),
    ({"extras": {"a.b.c": {}, "a.b": {}}}, "'a.b'"),
    ({"extras": {"nimbus_record.title": {}}}, "nimbus_record.title"),
    ({"extras": {"x": {"value": {"__proto__": 1}}}}, "__proto__"),
    ({"extras": {"x": {"value": [float("nan")]}}}, "'x'"),
    ({"extras": {"x": {"value": {1: "a"}}}}, "not text"),
    ({"extras": {"x": {"value": object()}}}, "object"),
    ({"extras": {"x": {"value": "a\x00b"}}}, "U+0000"),
    ({"extras": {"x": {"value": "a\udfffb"}}}, "surrogate"),
    ({"extras": {".".join(["k"] * 65): {}}}, "64"),
])
def test_what_the_conventions_cannot_carry_is_refused_naming_it(changes, named):
    """A value with U+0000 or a lone surrogate is refused here as well.

    ``upsert`` replaces each in a value before it checks (``replaced``,
    Q17), so what reaches ``checked`` with one is a key, or a record that
    was not passed through it: measured, the instance answers such text 500,
    and a lone surrogate cannot be written as UTF-8 at all.
    """
    with pytest.raises(ValueError) as excinfo:
        checked(_record(**changes))
    assert named in str(excinfo.value)


def test_a_value_nested_past_the_depth_nimbus_carries_is_refused():
    value: object = 1
    for _ in range(70):
        value = [value]
    with pytest.raises(ValueError, match="nests deeper"):
        checked(_record(extras={"x": {"value": value}}))


# --- what the instance alters, and what it may not -----------------------------------------


@pytest.mark.parametrize("held, sent", [
    ([1, 2], "[1, 2]"),
    ({"a": [3, 4]}, '{"a": "[3, 4]"}'),
    ([1, 2], "  [1, 2] "),
    ({}, "{}"),
    (10**16, 1e16),
    (100000000000000000000000, 1e23),
    (0.0, -0.0),
    ("[see note 4]", "[see note 4]"),
    ("7054117", "7054117"),
    ({"b": 1, "a": 2}, {"a": 2, "b": 1}),
])
def test_what_the_instance_was_measured_to_alter_is_the_same_value(held, sent):
    assert same_value(held, sent)


@pytest.mark.parametrize("held, sent", [
    (7054117, "7054117"),
    (1, True),
    (True, 1),
    (1, 1.0),
    (1.0, 1),
    (10**16 + 2, 1e16),
    (12345, 12345.5),
    (["see note 4"], "[see note 4]"),
    ("1e5", 100000.0),
    (None, "null"),
    ([1, 2], [1, 2, 3]),
    ({"a": 1}, {"a": 1, "b": 2}),
])
def test_anything_else_the_instance_changed_is_a_difference(held, sent):
    assert not same_value(held, sent)


def test_the_differences_are_named_by_their_dotted_paths_ten_at_most():
    sent = {"a": {"b": 1, "c": 2}, "d": "x"}
    held = {"a": {"b": 1, "e": 3}, "d": "y", "f": 0}
    assert differing_paths(held, sent) == ["a.c", "a.e", "d", "f"]
    many = {str(n): n for n in range(30)}
    assert len(differing_paths({}, many)) == 10


def test_tags_keep_what_a_person_added_and_lose_what_nimbus_no_longer_writes():
    held = ["nimbus", "in situ", "incomplete", "reviewed"]
    after = tags_after(held, ["nimbus", "in  situ", "incomplete"], ["Nimbus", "in  situ", "new"])
    assert after == ["nimbus", "in situ", "reviewed", "new"]
    assert tags_after(["a", "b"], ["a", "b"], ["a", "b"]) == ["a", "b"]


# --- the record's type ----------------------------------------------------------------------


@pytest.mark.parametrize("record_type, experiment, expected", [
    ("experiment", "single_frame", "stem_imaging"),
    ("experiment", "eds_map", "eds"),
    ("experiment", "point_eds", "eds"),
    ("experiment", "saed", "electron_diffraction"),
    ("experiment", "tilt_series", "electron_tomography"),
    ("experiment", "tracked_tilt_series", "electron_tomography"),
    ("experiment", "particle_loop", "electron_microscopy"),
    ("experiment", "no_such_experiment", "experiment"),
    ("experiment", None, "experiment"),
    ("measurement", "eds_map", "measurement"),
    ("eels", None, "eels"),
    ("sample_specimen", None, "sample_specimen"),
    ("my-odd-type", None, "dataset"),
    ("Dataset", None, "dataset"),
    ("", None, "dataset"),
])
def test_the_asset_type_goes_by_the_rule(record_type, experiment, expected):
    """REQ-0001, "The record's type" (D3, Q24); the record's own type is kept in its metadata."""
    record = _record(record_type=record_type, experiment=experiment)
    assert asset_type(record) == expected
    assert document(record)["nimbus_record"]["record_type"] == record_type


# --- text the instance cannot store -----------------------------------------------------------


def test_a_record_with_nothing_to_replace_is_returned_as_it_is():
    record = _record()
    assert replaced(record) == (record, [])
    assert replaced(record)[0] is record


def test_each_u0000_and_lone_surrogate_in_a_value_is_replaced_and_its_place_named():
    record = _record(title="a\x00", tags=["ok", "t\udc00"],
                     extras={"x.y": {"value": ("p\ud800q", {"k": ["\x00"]})},
                             "z": {"value": "fine"}})
    new, names = replaced(record)
    assert names == ["title", "tags", "x.y"]
    assert (new.title, new.tags) == ("a\ufffd", ["ok", "t\ufffd"])
    assert new.extras["x.y"] == {"value": ("p\ufffdq", {"k": ["\ufffd"]})}
    assert new.extras["z"] is record.extras["z"]
    assert record.title == "a\x00" and record.extras["x.y"]["value"][0] == "p\ud800q"
    checked(new)


def test_a_key_is_never_replaced_so_it_is_still_refused():
    record = _record(extras={"x": {"value": {"a\x00": "b\x00"}}})
    new, names = replaced(record)
    assert names == ["x"] and list(new.extras["x"]["value"]) == ["a\x00"]
    with pytest.raises(ValueError, match="U\\+0000"):
        checked(new)


def test_what_is_not_a_record_is_left_for_checked_to_refuse():
    assert replaced("not a record") == ("not a record", [])
    deep: object = "\x00"
    for _ in range(100):
        deep = [deep]
    record = _record(extras={"x": {"value": deep}})
    assert replaced(record) == (record, [])


# --- payloads referenced, not uploaded ------------------------------------------------


A = {"uri": "s3://b/a.nxs", "size_bytes": 3, "sha256": "ab" * 32}
B = {"uri": "s3://b/b.nxs"}


def test_a_new_reference_is_added_after_those_held():
    assert with_reference([A], B) == [A, B]


def test_a_reference_held_with_the_same_facts_is_nothing_to_write():
    """``None``, so a repeated attach sends no write at all."""
    assert with_reference([A, B], dict(A)) is None
    assert with_reference([A, B], dict(B)) is None


def test_a_reference_whose_bytes_changed_replaces_its_entry_in_place():
    changed = dict(A, size_bytes=4, sha256="cd" * 32)
    assert with_reference([A, B], changed) == [changed, B]


def test_a_reference_found_with_facts_now_unknown_replaces_them_rather_than_keep_stale_ones():
    """The bytes are not readable from here now: what was recorded of them is no longer known."""
    assert with_reference([A], {"uri": A["uri"]}) == [{"uri": A["uri"]}]


@pytest.mark.parametrize("held", ["x", {"uri": "a"}, [{"size_bytes": 1}], [{"uri": 7}], ["s3://a"]])
def test_references_not_in_the_shape_nimbus_writes_are_unreadable(held):
    with pytest.raises(UnreadableAsset, match="nimbus_external_payloads"):
        external_entries({"nimbus_external_payloads": held})


def test_no_references_is_an_empty_list_and_what_is_given_is_a_copy():
    assert external_entries({}) == []
    held = {"nimbus_external_payloads": [dict(A)]}
    got = external_entries(held)
    got[0]["uri"] = "changed"
    assert held["nimbus_external_payloads"][0]["uri"] == A["uri"]


def test_a_record_read_back_lists_its_references_as_external():
    metadata = {**document(_record()), "nimbus_external_payloads": [A, B]}
    got = record_of(IDENT, _asset(metadata), [])
    assert got.external == [A, B]
    assert not [k for k in got.extras if k.startswith("nimbus_")]


# --- payloads uploaded -------------------------------------------------------------

SHA = "ab" * 32
ACQ = {"filename": "acquisition.nxs", "size_bytes": 3, "sha256": SHA,
       "checksum": f"sha256:{SHA}", "source": "/data/run-1/acquisition.nxs"}
PNG = {"filename": "preview.png", "size_bytes": 9, "sha256": "cd" * 32,
       "checksum": "blake3:" + "ef" * 32, "source": "/data/run-1/preview.png"}


def test_an_uploaded_file_is_added_after_those_held():
    assert with_payload([ACQ], PNG) == [ACQ, PNG]


def test_an_entry_held_exactly_is_nothing_to_write():
    """``None``, so an attach of a file uploaded and recorded already sends no write."""
    assert with_payload([ACQ, PNG], dict(PNG)) is None


def test_an_entry_of_the_same_name_is_replaced_in_place_whatever_differs():
    """One entry for each name, as the content holds one file of each name; a moved source counts."""
    moved = dict(ACQ, source="/elsewhere/acquisition.nxs")
    assert with_payload([ACQ, PNG], moved) == [moved, PNG]
    rewritten = dict(ACQ, size_bytes=4, sha256="00" * 32, checksum="sha256:" + "00" * 32)
    assert with_payload([ACQ, PNG], rewritten) == [rewritten, PNG]


@pytest.mark.parametrize("held", ["x", {"filename": "a"}, [{"size_bytes": 1}],
                                  [{"filename": 7}], ["acquisition.nxs"]])
def test_payloads_not_in_the_shape_nimbus_writes_are_unreadable(held):
    with pytest.raises(UnreadableAsset, match="nimbus_payloads"):
        payload_entries({"nimbus_payloads": held})


def test_no_payloads_is_an_empty_list_and_what_is_given_is_a_copy():
    assert payload_entries({}) == []
    held = {"nimbus_payloads": [dict(ACQ)]}
    payload_entries(held)[0]["filename"] = "changed"
    assert held["nimbus_payloads"][0]["filename"] == ACQ["filename"]


def test_a_file_is_known_unchanged_by_its_sha256_or_the_checksum_its_entry_ties_to_it():
    """``sha256:<hex>`` always; a ``blake3:`` checksum only through the entry of that name and SHA-256."""
    assert unchanged_checksums([], "preview.png", PNG["sha256"]) == {f"sha256:{PNG['sha256']}"}
    assert unchanged_checksums([ACQ, PNG], "preview.png", PNG["sha256"]) == {
        f"sha256:{PNG['sha256']}", PNG["checksum"]}
    assert PNG["checksum"] not in unchanged_checksums([PNG], "preview.png", "00" * 32)
    assert PNG["checksum"] not in unchanged_checksums([PNG], "other.png", PNG["sha256"])


def test_a_record_read_back_has_no_key_of_its_uploads_among_its_extras():
    metadata = {**document(_record()), "nimbus_payloads": [ACQ, PNG]}
    got = record_of(IDENT, _asset(metadata), [])
    assert not [k for k in got.extras if k.startswith("nimbus_")]


# --- nimbus_deposit: who deposited, kept across deposits (N20, N21, S18) -----------------------


def _block(username, user_id, **more):
    return {"deposited_by": {"username": username, "dataerai_user_id": user_id},
            "depositors": [{"username": username, "dataerai_user_id": user_id,
                            "utc": "2026-12-10T10:00:00+00:00"}], **more}


def test_a_deposit_by_someone_else_keeps_who_deposited_before():
    """N21: ``deposited_by`` was replaced and the first depositor was nowhere."""
    from nimbus.catalog.backends.dataerai_record import carried_deposit

    held = _block("ada", "id-ada", project="battery")
    now = carried_deposit(_block("bob", "id-bob", project="battery"), held)
    assert now["deposited_by"]["username"] == "bob"
    assert [d["username"] for d in now["depositors"]] == ["ada", "bob"]
    assert all(d["utc"] for d in now["depositors"])
    # The same person again is no new entry, so the write is the same and nothing is sent.
    assert carried_deposit(_block("bob", "id-bob", project="battery"), now) == now
    # An asset from before the list names its one depositor first.
    old = {"deposited_by": {"username": "ada", "dataerai_user_id": "id-ada"}}
    assert [d["username"] for d in carried_deposit(_block("bob", "id-bob"), old)[
        "depositors"]] == ["ada", "bob"]


def test_the_depositors_kept_are_the_last_twenty_and_only_what_has_their_shape():
    from nimbus.catalog.backends.dataerai_record import MAX_DEPOSITORS, carried_deposit

    held = {"depositors": [{"username": f"u{n}", "dataerai_user_id": f"id-{n}", "utc": "t"}
                           for n in range(30)]
            + ["text", {"username": "x"}, {"username": "y", "dataerai_user_id": "z" * 500},
               {"username": "last", "dataerai_user_id": "id-last", "note": {"deep": [1]}}]}
    now = carried_deposit(_block("bob", "id-bob"), held)
    names = [d["username"] for d in now["depositors"]]
    assert len(names) == MAX_DEPOSITORS and names[-2:] == ["last", "bob"]
    assert "x" not in names and "y" not in names
    assert all(set(d) <= {"username", "dataerai_user_id", "utc"} for d in now["depositors"])
    # A block that is not one is no history, and does not stop the deposit.
    for odd in (None, "text", 5, ["a"], {"depositors": "ada"}):
        assert [d["username"] for d in carried_deposit(_block("bob", "id-bob"), odd)[
            "depositors"]] == ["bob"]


def test_a_deposit_that_knows_no_person_leaves_who_deposited_as_it_is():
    """N20: with personal sign-in off, the same record written again dropped ``nimbus_deposit``."""
    from nimbus.catalog.backends.dataerai_record import carried_deposit

    held = _block("ada", "id-ada", project="battery")
    assert carried_deposit(None, held) == held
    assert carried_deposit(None, None) is None and carried_deposit(None, "text") is None


def test_an_asset_that_says_who_deposited_it_reads_back_as_the_record_written():
    """S18: ``get()`` on an asset carrying ``nimbus_deposit`` gives no key of the backend's own."""
    record = _record(extras={"sample": {"name": "TiO2"}})
    metadata = document(record)
    metadata["nimbus_deposit"] = _block("ada", "id-ada", project="battery")
    got = record_of(IDENT, _asset(metadata), [])
    assert got.extras == record.extras and got.title == record.title
    assert not [key for key in got.extras if key.startswith("nimbus_")]
    # An asset a person made by hand, carrying the key, gives it as no extra either.
    by_hand = record_of(IDENT, _asset({"note": "mine", "nimbus_deposit": {"x": 1}}), [])
    assert by_hand.extras == {"note": "mine"}


@pytest.mark.parametrize("key", ["nimbus_deposit", "nimbus_deposit.deposited_by",
                                 "nimbus_anything"])
def test_a_record_cannot_bring_its_own_nimbus_deposit(key):
    """S18: who deposited is said by the backend from the sign-in, never by a record's extras."""
    with pytest.raises(ValueError, match="begins nimbus_"):
        checked(_record(extras={key: {"deposited_by": {"username": "mallory"}}}))
