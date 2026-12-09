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
    checked,
    differing_paths,
    document,
    record_of,
    same_value,
    tags_after,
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
    """Interim, until S-0001-13: a value with U+0000 or a lone surrogate is refused, not replaced.

    Measured, the instance answers such a value 500, and a lone surrogate
    cannot be written as UTF-8 at all; refusing it names the key, where
    sending it would only report a 500.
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
