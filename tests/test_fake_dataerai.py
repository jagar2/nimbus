"""The Dataerai double behind the contract suite stores what Dataerai stores, and the suite's record survives it.

``tests/test_catalog_contract.py`` compares what ``get`` returns with what
was written, exactly. That holds against Dataerai only because the suite's
record holds nothing the instance alters, and it proves something only if
the double it runs against alters what the instance alters. A kinder double
would let a backend that mishandles those values pass; a record that came
to hold such a value would make the suite fail for Dataerai's sake rather
than the backend's. Both are held here, outside the suite, which may not
change (AC-0001-46).
"""

from __future__ import annotations

import json
import math
from decimal import Decimal

import pytest

from .fake_dataerai import TOKEN, Unstorable, contract_backend, shared_double, stored
from .test_catalog_contract import _record

#: What the assertion says when the suite's record stops fitting.
SUITE_DOES_NOT_FIT = ("the contract suite's exact comparison no longer fits what Dataerai "
                      "stores: its record holds a value Dataerai alters")


def _kept(value):
    """``value`` sent as JSON and kept, as the double parses a body."""
    return stored(json.loads(json.dumps(value), parse_float=Decimal))


@pytest.mark.parametrize("sent, kept", [
    ("[1, 2]", [1, 2]),
    ('  {"a": 1}', {"a": 1}),
    ('{"a": "[3, 4]"}', {"a": [3, 4]}),
    ("{}", {}),
    ("[see note 4]", "[see note 4]"),
    ("7054117", "7054117"),
    (" padded ", " padded "),
    (1e23, 100000000000000000000000),
    (1.5e300, int(Decimal("1.5e300"))),
    (1e16, 10000000000000000),
    (9007199254740992.0, 9007199254740992.0),
    (1.5e-07, 1.5e-07),
    (12345678901234567890, 12345678901234567890),
])
def test_the_double_alters_what_dataerai_was_measured_to_alter_and_no_more(sent, kept):
    """Measured: JSON text becomes structure; 1e16 and over an integer of the decimal sent."""
    got = _kept(sent)
    assert got == kept and type(got) is type(kept)


def test_negative_zero_is_kept_as_zero():
    got = _kept(-0.0)
    assert got == 0.0 and math.copysign(1.0, got) > 0


@pytest.mark.parametrize("sent", ["a\x00b", {"k\x00": 1}, "p\ud800q", ["x", {"y": "\x00"}]])
def test_a_text_holding_u0000_or_a_lone_surrogate_is_not_stored(sent):
    """Measured: answered 500 on every write path."""
    with pytest.raises(Unstorable):
        _kept(sent)


def test_json_text_nested_past_eleven_objects_stays_text():
    """Measured: the instance turns JSON text into structure down to eleven levels of objects."""
    deep ='{"a":' * 12 + "1" + "}" * 12
    assert _kept(deep) == deep
    shallow = '{"a":' * 11 + "1" + "}" * 11
    assert isinstance(_kept(shallow), dict)


def test_the_double_of_the_contract_suite_alters_over_http():
    """The double the suite's factory reaches, spoken to as a client would, alters as measured."""
    import http.client
    from urllib.parse import urlsplit

    backend = contract_backend()
    double = shared_double()
    split = urlsplit(double.url)

    def send(method, path, body=None):
        conn = http.client.HTTPConnection(split.hostname, split.port, timeout=10)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body),
                         headers={"Authorization": f"Bearer {TOKEN}",
                                  "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()

    place = {"owner_type": "project", "owner_id": backend.project,
             "collection_id": backend.collection}
    status, raw = send("POST", "/api/assets/", {
        "title": "probe", **place, "metadata": {"l": "[1, 2]", "b": 1e23, "z": -0.0}})
    assert status == 201
    status, raw = send("GET", f"/api/assets/{json.loads(raw)['id']}/")
    held = json.loads(raw)["metadata"]
    assert held["l"] == [1, 2] and held["b"] == 10 ** 23 and type(held["b"]) is int
    assert math.copysign(1.0, held["z"]) > 0
    status, _ = send("POST", "/api/assets/", {"title": "nul", **place, "metadata": {"n": "\x00"}})
    assert status == 500


def _unfit(value, where="extras"):
    """What, at any depth, Dataerai would store otherwise than it was sent."""
    if isinstance(value, dict):
        return [f for key, item in value.items()
                for f in ([f"{where}: key {key!r}"] if _bad(key) else [])
                + _unfit(item, f"{where}.{key}")]
    if isinstance(value, (list, tuple)):
        return [f for n, item in enumerate(value) for f in _unfit(item, f"{where}[{n}]")]
    if isinstance(value, str):
        return ([f"{where}: JSON text"] if value.strip()[:1] in ("[", "{") else []) \
            + ([f"{where}: U+0000 or a lone surrogate"] if _bad(value) else [])
    if isinstance(value, float) and (abs(value) >= 1e16 or math.copysign(1.0, value) < 0
                                     and value == 0.0):
        return [f"{where}: {value!r}"]
    return []


def _bad(text):
    return isinstance(text, str) and ("\x00" in text
                                      or any(0xD800 <= ord(c) <= 0xDFFF for c in text))


def test_the_contract_suites_record_holds_nothing_dataerai_alters():
    """AC-0001-92: no JSON text, no float of 1e16 or more, no −0.0, no U+0000 or lone surrogate."""
    unfit = _unfit(_record().extras)
    assert unfit == [], f"{SUITE_DOES_NOT_FIT}: {unfit}"


def _client(double):
    """``send(method, path, body)`` to ``double`` as a client signed in with its token: status and JSON."""
    import http.client
    from urllib.parse import urlsplit

    split = urlsplit(double.url)

    def send(method, path, body=None):
        conn = http.client.HTTPConnection(split.hostname, split.port, timeout=10)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body),
                         headers={"Authorization": f"Bearer {TOKEN}",
                                  "Content-Type": "application/json"})
            answer = conn.getresponse()
            raw = answer.read()
            return answer.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    return send


def test_an_asset_moved_to_trash_is_gone_from_every_read_and_its_edges_with_it():
    """Measured (first live report, items 7.1 to 7.2d and 8.9): what ``check-catalog --write`` cleans up with."""
    backend = contract_backend()
    send = _client(shared_double())
    place = {"owner_type": "project", "owner_id": backend.project,
             "collection_id": backend.collection}
    _, a = send("POST", "/api/assets/", {"title": "trash-a", **place})
    _, b = send("POST", "/api/assets/", {"title": "trash-b", **place})
    assert send("POST", f"/api/assets/{a['id']}/relationships/",
                {"to_asset_id": b["id"], "type": "parent"})[0] == 201
    assert send("DELETE", f"/api/assets/{b['id']}/") == (204, None)
    for method, body in (("GET", None), ("PATCH", {"tags": ["x"]}), ("DELETE", None)):
        assert send(method, f"/api/assets/{b['id']}/", body)[0] == 404
    assert send("GET", f"/api/assets/?title=trash-b&owner_type=project"
                       f"&owner_id={backend.project}") == (200, [])
    assert send("GET", f"/api/assets/{a['id']}/relationships/") == (200, [])
    assert send("POST", f"/api/assets/{a['id']}/relationships/",
                {"to_asset_id": b["id"], "type": "parent"}) == (
        404, {"detail": "to_asset_id not found."})
    status, again = send("POST", "/api/assets/", {"title": "trash-b", **place})
    assert status == 201 and again["id"] != b["id"], "a title in Trash is free again (7.8)"


def test_a_listing_by_collection_holds_its_direct_members_only():
    """Measured (second live report, section A): an asset of a child collection is not listed."""
    backend = contract_backend()
    double = shared_double()
    send = _client(double)
    _, tree = send("POST", f"/api/collections/{backend.collection}/folder-tree/",
                   {"paths": ["child"]})
    child = tree["items"][0]["collection_id"]
    owner = {"owner_type": "project", "owner_id": backend.project}
    send("POST", "/api/assets/", {"title": "in-parent", **owner,
                                  "collection_id": backend.collection})
    send("POST", "/api/assets/", {"title": "in-child", **owner, "collection_id": child})
    by = f"/api/assets/?owner_type=project&owner_id={backend.project}&collection_id="
    assert [a["title"] for a in send("GET", by + backend.collection)[1]] == ["in-parent"]
    assert [a["title"] for a in send("GET", by + child)[1]] == ["in-child"]
