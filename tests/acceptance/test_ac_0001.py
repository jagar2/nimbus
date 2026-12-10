"""Acceptance tests of REQ-0001, a Dataerai backend for nimbus's catalogue seam.

Written from the requirement's criteria and Dataerai's OpenAPI description,
through nimbus's outside only: the ``nimbus`` command, the names
``nimbus.catalog`` exports, ``deposit_run``, the environment, the files of a
run directory, and the HTTP requests that reach the local servers in
``dataerai_server``. A name the requirement adds to nimbus is imported inside
the test that needs it, so the suite collects before the story is built.

The requirement is ``proposed``. Q1 to Q15 are the developer's decisions of
2026-12-08; on each question still open (Q16 on) these follow the planner's
recommendation. A criterion the requirement marks superseded has no test here;
the one that replaces it has.
"""

from __future__ import annotations

import email.utils
import json
import logging
import math
import re
import subprocess
import threading
import time
import tomllib
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest

from .dataerai_server import (
    BODY_LIMIT,
    Canned,
    DataeraiServer,
    Received,
    asset_item,
    asset_page,
    is_dataerai_path,
    is_lookup,
    is_lookup_of,
    kadi_records,
    route_problems,
    shape_problems,
    size_problems,
)
from .outside import (
    COLLECTION_C,
    PROJECT_P,
    PYTHON,
    REPO,
    TOKEN,
    dataerai_env,
    nimbus_main,
    run_blocked,
    run_nimbus,
    server_tls_context,
    subprocess_env,
)

BACKEND_VAR = "NIMBUS_CATALOG_BACKEND"
HOST_VAR = "NIMBUS_CATALOG_HOST"
PAT_VAR = "NIMBUS_CATALOG_PAT"
PROJECT_VAR = "NIMBUS_CATALOG_DATAERAI_PROJECT"
COLLECTION_VAR = "NIMBUS_CATALOG_DATAERAI_COLLECTION"
INSECURE_VAR = "NIMBUS_CATALOG_INSECURE"
MAX_BYTES_VAR = "NIMBUS_CATALOG_UPLOAD_MAX_BYTES"
TIMEOUT_VAR = "NIMBUS_CATALOG_DATAERAI_TIMEOUT_S"

#: Any control character but the line break, which output is made of.
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def _deposit_run_quietly(run) -> object:
    """``deposit_run`` on a run on disk, its warnings kept from the output."""
    from nimbus.runs.storage import deposit_run

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return deposit_run(run.directory, sample_id=run.sample_id, run_id=run.run_id)


def _fails(outcome: object) -> str:
    """The text of a ``deposit_run`` that failed, as the requirement's terms say."""
    assert isinstance(outcome, dict), f"deposit_run returned {outcome!r}, not a failure"
    assert outcome.get("identifier") is None, outcome
    assert isinstance(outcome.get("error"), str) and outcome["error"], outcome
    return outcome["error"]


def _microscopy_server(server: DataeraiServer) -> None:
    """The instance of AC-0001-05: project ``P`` ``Microscopy``, collection ``C`` ``TEM runs``."""
    server.add_project(PROJECT_P, "Microscopy")
    server.add_collection(COLLECTION_C, "TEM runs", PROJECT_P)


# --- AC-0001-01 ---------------------------------------------------------------


@pytest.mark.parametrize("backend", [None, "kadi"], ids=["backend-unset", "backend-kadi"])
def test_ac_0001_01_a_kadi_deployment_is_untouched(
        backend, dataerai, run_on_disk, home, catalog_env):
    """With the backend unset or ``kadi``, nimbus still speaks only Kadi's API."""
    variables = {HOST_VAR: dataerai.url, PAT_VAR: TOKEN}
    if backend is not None:
        variables[BACKEND_VAR] = backend

    run_nimbus(["deposit", str(run_on_disk.directory)], variables, home)
    run_nimbus(["check-catalog"], variables, home)

    paths = dataerai.paths()
    assert paths, "the Kadi deployment sent nothing at all to its host"
    assert all(p.startswith("/api/v1/") for p in paths), paths
    assert not [p for p in paths if is_dataerai_path(p)], paths

    from nimbus.catalog import CatalogConfig

    catalog_env(variables)
    config = CatalogConfig.from_env()
    assert config is not None
    assert config.upload_max_bytes is None


# --- AC-0001-02 ---------------------------------------------------------------


def test_ac_0001_02_no_host_still_means_no_catalogue(
        run_on_disk, catalog_env, guard, capsys):
    """Choosing Dataerai with no host configures no catalogue, and nothing is reached."""
    catalog_env(dataerai_env("unused", **{HOST_VAR: None}))

    from nimbus.catalog import CatalogConfig

    assert CatalogConfig.from_env() is None

    code, out, err = nimbus_main(["deposit", str(run_on_disk.directory)], capsys)
    assert code == 2, out + err
    assert re.search(r"no catalog(ue)? (is )?configured", out + err, re.I), out + err

    code, out, err = nimbus_main(["check-catalog"], capsys)
    assert code == 2, out + err
    assert re.search(r"no catalog(ue)? (is )?configured", out + err, re.I), out + err

    assert guard.attempts == []


# --- AC-0001-03 ---------------------------------------------------------------


@pytest.mark.parametrize("value", ["Dataerai", "datarai", "openbis"])
def test_ac_0001_03_an_unknown_backend_is_refused(
        value, dataerai, run_on_disk, home, catalog_env):
    """A backend that is not ``kadi`` or ``dataerai`` is refused by name, never guessed."""
    variables = {BACKEND_VAR: value, HOST_VAR: dataerai.url, PAT_VAR: TOKEN}

    def names_all(text: str) -> None:
        assert BACKEND_VAR in text, text
        assert value in text, text
        assert "kadi" in text and "dataerai" in text, text

    check = run_nimbus(["check-catalog"], variables, home)
    assert check.returncode == 2, check.stdout + check.stderr
    names_all(check.stdout + check.stderr)

    deposit = run_nimbus(["deposit", str(run_on_disk.directory)], variables, home)
    assert deposit.returncode == 1, deposit.stdout + deposit.stderr
    assert "FAILED:" in deposit.stdout + deposit.stderr
    names_all(deposit.stdout + deposit.stderr)

    catalog_env(variables)
    names_all(_fails(_deposit_run_quietly(run_on_disk)))

    assert dataerai.requests() == []


# --- AC-0001-04 ---------------------------------------------------------------

#: Each case: an id, the changes to "configured for Dataerai" (``{port}`` is the
#: server's), and the variable at fault.
MISCONFIGURATIONS = [
    ("project-unset", {PROJECT_VAR: None}, PROJECT_VAR),
    ("collection-unset", {COLLECTION_VAR: None}, COLLECTION_VAR),
    ("project-not-uuid", {PROJECT_VAR: "Microscopy"}, PROJECT_VAR),
    ("collection-not-uuid", {COLLECTION_VAR: "9b7e6d5c-4a3b"}, COLLECTION_VAR),
    ("insecure", {INSECURE_VAR: "1"}, INSECURE_VAR),
    ("host-no-scheme", {HOST_VAR: "127.0.0.1:{port}"}, HOST_VAR),
    ("host-ftp-scheme", {HOST_VAR: "ftp://127.0.0.1:{port}"}, HOST_VAR),
    ("host-user-password", {HOST_VAR: "http://user:pw@127.0.0.1:{port}"}, HOST_VAR),
    ("host-query", {HOST_VAR: "http://127.0.0.1:{port}/?a=1"}, HOST_VAR),
    ("host-fragment", {HOST_VAR: "http://127.0.0.1:{port}/#top"}, HOST_VAR),
    ("host-path", {HOST_VAR: "http://127.0.0.1:{port}/dataerai"}, HOST_VAR),
    ("host-plain-http-not-loopback", {HOST_VAR: "http://192.0.2.1"}, HOST_VAR),
    ("max-bytes-zero", {MAX_BYTES_VAR: "0"}, MAX_BYTES_VAR),
    ("max-bytes-negative", {MAX_BYTES_VAR: "-5"}, MAX_BYTES_VAR),
    ("max-bytes-fraction", {MAX_BYTES_VAR: "1.5"}, MAX_BYTES_VAR),
    ("max-bytes-text", {MAX_BYTES_VAR: "lots"}, MAX_BYTES_VAR),
    ("timeout-zero", {TIMEOUT_VAR: "0"}, TIMEOUT_VAR),
    ("timeout-above-300", {TIMEOUT_VAR: "301"}, TIMEOUT_VAR),
    ("timeout-nan", {TIMEOUT_VAR: "nan"}, TIMEOUT_VAR),
    ("timeout-text", {TIMEOUT_VAR: "soon"}, TIMEOUT_VAR),
]


@pytest.mark.parametrize(
    "changes, at_fault", [pytest.param(c, v, id=i) for i, c, v in MISCONFIGURATIONS])
def test_ac_0001_04_a_misconfiguration_is_refused_before_anything_is_sent(
        changes, at_fault, dataerai, run_on_disk, catalog_env, guard, capsys):
    """Each fault is named within 2 s, by the check and by ``deposit_run``, and nothing is sent."""
    _microscopy_server(dataerai)
    import nimbus.catalog  # noqa: F401 - imported before the clock starts
    import nimbus.runs.storage  # noqa: F401
    import nimbus.tools.__main__  # noqa: F401

    applied = {k: (v.format(port=dataerai.port) if isinstance(v, str) else v)
               for k, v in changes.items()}
    catalog_env(dataerai_env(dataerai.url, **applied))

    started = time.monotonic()
    code, out, err = nimbus_main(["check-catalog"], capsys)
    took = time.monotonic() - started
    assert code == 2, out + err
    assert at_fault in out + err, out + err
    assert took < 2.0, f"the check took {took:.1f} s"

    started = time.monotonic()
    error = _fails(_deposit_run_quietly(run_on_disk))
    took = time.monotonic() - started
    assert at_fault in error, error
    assert took < 2.0, f"deposit_run took {took:.1f} s"

    assert dataerai.requests() == []
    assert guard.attempts == []


@pytest.mark.parametrize("unset", [[PROJECT_VAR], [COLLECTION_VAR], [PROJECT_VAR, COLLECTION_VAR]],
                         ids=["project-unset", "collection-unset", "both-unset"])
def test_ac_0001_04_places_needs_no_project_or_collection(
        unset, dataerai, catalog_env, capsys):
    """``nimbus check-catalog --places`` works without the project or the collection."""
    _microscopy_server(dataerai)
    catalog_env(dataerai_env(dataerai.url, **{name: None for name in unset}))

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)
    assert code == 0, out + err
    assert PROJECT_P in out and "Microscopy" in out, out


# --- AC-0001-05 ---------------------------------------------------------------


def _assert_read_only_check_landed(server: DataeraiServer, host: str,
                                   result: subprocess.CompletedProcess[str]) -> None:
    """What AC-0001-05 asks of one run of ``nimbus check-catalog``."""
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert host in out, out
    assert "Microscopy" in out and "TEM runs" in out, out
    assert re.search(r"token[^\n]*\baccepted\b|\baccepted\b[^\n]*token", out, re.I), out
    assert re.search(r"(not|n't) (been )?run|skipped", out, re.I) and "--write" in out, out
    assert server.methods() == {"GET"}, [(r.method, r.path) for r in server.requests()]
    paths = set(server.paths())
    for path in ("/api/me/", f"/api/projects/{PROJECT_P}/", f"/api/collections/{COLLECTION_C}/"):
        assert path in paths, sorted(paths)


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost"])
def test_ac_0001_05_the_read_only_check_says_where_deposits_will_land(
        name, dataerai, home):
    """The read-only check names the host, the project and the collection, and only reads."""
    _microscopy_server(dataerai)
    host = f"http://{name}:{dataerai.port}"

    result = run_nimbus(["check-catalog"], dataerai_env(host), home)

    _assert_read_only_check_landed(dataerai, host, result)


# --- AC-0001-06 ---------------------------------------------------------------

DETAIL_403 = "Membership of this project is required for that action."

#: Each case: an id, the path answered otherwise (``{P}``, ``{C}``), the status,
#: and what the output must hold beyond the exit code.
READ_FAULTS = [
    ("me-401", "/api/me/", 401, "token"),
    ("project-404", "/api/projects/{P}/", 404, "project"),
    ("collection-404", "/api/collections/{C}/", 404, "collection"),
    ("me-403", "/api/me/", 403, "detail"),
    ("project-403", "/api/projects/{P}/", 403, "detail"),
    ("collection-403", "/api/collections/{C}/", 403, "detail"),
]


@pytest.mark.parametrize("path, status, says",
                         [pytest.param(p, s, w, id=i) for i, p, s, w in READ_FAULTS])
def test_ac_0001_06_the_read_only_check_names_what_is_wrong(
        path, status, says, dataerai, catalog_env, capsys):
    """A refused token, an unseen project or collection, and a 403 are each named."""
    _microscopy_server(dataerai)
    path = path.format(P=PROJECT_P, C=COLLECTION_C)
    if status == 401:
        dataerai.answer("GET", path, 401, {"detail": "Invalid or expired token."})
    elif status == 403:
        dataerai.answer("GET", path, 403, {"detail": DETAIL_403})
    elif says == "project":
        del dataerai.projects[PROJECT_P]
    else:
        del dataerai.collections[COLLECTION_C]
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)
    text = out + err

    assert code == 1, text
    assert dataerai.methods() <= {"GET"}, [(r.method, r.path) for r in dataerai.requests()]
    if says == "token":
        assert PAT_VAR in text, text
        assert re.search(r"refused|expired", text, re.I), text
    elif says in ("project", "collection"):
        assert (PROJECT_VAR if says == "project" else COLLECTION_VAR) in text, text
        assert re.search(r"not found|not visible", text, re.I), text
    else:
        assert DETAIL_403 in text, text


# --- AC-0001-07 ---------------------------------------------------------------

FIVE_PROJECTS = [
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a01", "Microscopy"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02", "Diffraction"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a03", "Spectroscopy"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a04", "Tomography"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a05", "Beamline \x1b[31mRed"),
]

COLLECTIONS_OF_P = [
    (COLLECTION_C, "TEM runs"),
    ("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b11", "STEM maps"),
    ("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b12", "Calibrations"),
]


@pytest.mark.parametrize("project_set", [False, True], ids=["project-unset", "project-set"])
def test_ac_0001_07_a_person_can_find_the_project_and_the_collection(
        project_set, dataerai, catalog_env, capsys):
    """``--places`` lists every project over every page, and the project's collections."""
    for project_id, name in FIVE_PROJECTS:
        dataerai.add_project(project_id, name)
    owner = FIVE_PROJECTS[0][0]
    for collection_id, title in COLLECTIONS_OF_P:
        dataerai.add_collection(collection_id, title, owner)
    assert dataerai.page_size == 2  # five projects, three pages

    variables = dataerai_env(dataerai.url, **{COLLECTION_VAR: None})
    if project_set:
        variables[PROJECT_VAR] = owner
    else:
        del variables[PROJECT_VAR]
    catalog_env(variables)

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)

    assert code == 0, out + err
    for project_id, name in FIVE_PROJECTS:
        assert project_id in out, out
        # The name with the escape removed: what is printable of it is shown.
        assert name.split("\x1b")[0].strip() in out, out
    for project_id, name in FIVE_PROJECTS[:4]:
        assert name in out, out
    if project_set:
        for collection_id, title in COLLECTIONS_OF_P:
            assert collection_id in out and title in out, out
    assert not CONTROL.search(out), repr(out)
    assert not CONTROL.search(err), repr(err)
    assert dataerai.methods() == {"GET"}, [(r.method, r.path) for r in dataerai.requests()]


# --- AC-0001-08 ---------------------------------------------------------------


def test_ac_0001_08_every_request_is_shaped_as_documented(dataerai, catalog_env, capsys):
    """Every request of this story's commands carries the token once, as documented.

    The criterion holds for every request of the requirement. This story's
    commands send only ``GET``; the stories that write check their bodies
    with the same ``shape_problems``.
    """
    _microscopy_server(dataerai)
    catalog_env(dataerai_env(dataerai.url))

    nimbus_main(["check-catalog"], capsys)
    nimbus_main(["check-catalog", "--places"], capsys)

    received = dataerai.requests()
    assert received, "no request reached the server"
    problems = {f"{r.method} {r.target}": shape_problems(r, TOKEN) for r in received}
    assert not {k: v for k, v in problems.items() if v}, problems


# --- AC-0001-10 ---------------------------------------------------------------


def test_ac_0001_10_the_test_suite_cannot_reach_a_configured_instance(
        dataerai, home, tmp_path):
    """The named test files pass in a shell configured for Dataerai, and reach nothing."""
    _microscopy_server(dataerai)
    files = ["tests/test_storage.py", "tests/test_catalog.py",
             "tests/test_catalog_contract.py", "tests/test_single_frame.py"]

    result = subprocess.run(
        [PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"--basetemp={tmp_path / 'inner'}", *files],
        env=subprocess_env(dataerai_env(dataerai.url), home),
        cwd=str(REPO), capture_output=True, text=True, timeout=540,
    )

    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert dataerai.requests() == []


# --- AC-0001-58 ---------------------------------------------------------------

#: Five projects, ``P`` among them; none of the names holds a control character.
PROJECTS_58 = [
    (PROJECT_P, "Microscopy"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02", "Diffraction"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a03", "Spectroscopy"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a04", "Tomography"),
    ("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a05", "Beamline"),
]
#: The three collections ``P`` owns.
COLLECTIONS_OF_P_58 = [
    (COLLECTION_C, "TEM runs"),
    ("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b11", "STEM maps"),
    ("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b12", "Calibrations"),
]
#: Two collections another project owns.
COLLECTIONS_OF_OTHER_58 = [
    ("7e6d5c4b-3a29-4180-9f8e-7d6c5b4a3921", "Powder patterns"),
    ("7e6d5c4b-3a29-4180-9f8e-7d6c5b4a3922", "Beam alignment"),
]


def test_ac_0001_58_listings_are_paged_and_collections_asked_for_by_owner(
        dataerai, catalog_env, capsys):
    """``--places`` asks every listing by page, and the collections of ``P`` by their owner.

    The server answers as measured (live report of 2026-12-08, section 1): a
    listing of projects or collections is paged only when ``limit`` or
    ``cursor`` is sent, and is otherwise the whole listing as a bare array;
    ``project_id`` is ignored, so a client that asks with it is given every
    collection. It gives 2 items to a page at most, so five projects take three
    pages and the three collections of ``P`` take two.
    """
    for project_id, name in PROJECTS_58:
        dataerai.add_project(project_id, name)
    for collection_id, title in COLLECTIONS_OF_P_58:
        dataerai.add_collection(collection_id, title, PROJECT_P)
    for collection_id, title in COLLECTIONS_OF_OTHER_58:
        dataerai.add_collection(collection_id, title, PROJECTS_58[1][0])
    assert dataerai.page_size == 2
    catalog_env({BACKEND_VAR: "dataerai", HOST_VAR: dataerai.url, PAT_VAR: TOKEN,
                 PROJECT_VAR: PROJECT_P})

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)

    listings = {path: [r for r in dataerai.requests() if r.method == "GET" and r.path == path]
                for path in ("/api/projects/", "/api/collections/")}
    asked = [(r.method, r.target) for r in dataerai.requests()]
    for path, received in listings.items():
        assert received, f"no GET {path} was sent: {asked}"
        for req in received:
            limits = req.query.get("limit", [])
            assert len(limits) == 1 and re.fullmatch(r"[0-9]+", limits[0]) \
                and 1 <= int(limits[0]) <= 500, f"GET {req.target} carries limit {limits}"
    for req in listings["/api/collections/"]:
        assert req.query.get("owner_type") == ["project"], f"GET {req.target}"
        assert req.query.get("owner_id") == [PROJECT_P], f"GET {req.target}"

    assert code == 0, out + err
    for project_id, name in PROJECTS_58:
        assert project_id in out and name in out, out
    for collection_id, title in COLLECTIONS_OF_P_58:
        assert collection_id in out and title in out, out
    for collection_id, title in COLLECTIONS_OF_OTHER_58:
        assert collection_id not in out and title not in out, out


# === S-0001-2 — the connection to the instance is safe ===========================

CA_BUNDLE_VAR = "NIMBUS_CATALOG_CA_BUNDLE"
ME = "/api/me/"


def _check_seeing_everything(capsys, caplog, args=("check-catalog",)):
    """``nimbus check-catalog`` through ``main``: its exit, output, warnings and logs.

    Every warning is recorded and every log record kept, at every level; an
    exception that escapes ``main`` is kept with the text of its causes.
    """
    caplog.set_level(logging.DEBUG)
    escaped = ""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            code, out, err = nimbus_main(list(args), capsys)
        except Exception as exc:  # noqa: BLE001 - its text is what is judged
            texts, seen = [], exc
            while seen is not None:
                texts.append(f"{type(seen).__name__}: {seen!s} {seen!r}")
                seen = seen.__cause__ or seen.__context__
            escaped = " | ".join(texts)
            code, captured = None, capsys.readouterr()
            out, err = captured.out, captured.err
    return {
        "code": code,
        "out": out,
        "err": err,
        "warnings": [str(w.message) for w in caught],
        "logs": [r.getMessage() for r in caplog.records]
                + [str(r.exc_info[1]) for r in caplog.records if r.exc_info],
        "escaped": escaped,
    }


def _text_of(seen: dict) -> str:
    return seen["out"] + seen["err"]


# --- AC-0001-11 ---------------------------------------------------------------

#: The 5000 characters that follow the echoed header; a pattern nimbus's own
#: words never make, so what reaches the output can be counted.
FILLER = "Zq" * 2500
CONTROLS_EARLY = "\x1b[31m\x07\r\x08"
CONTROLS_LATE = "\x00\x1b]0;owned\x07\x9b"


def _echoing_400(req: Received) -> Canned:
    """400 with a ``detail`` that repeats the ``Authorization`` value it received."""
    sent = ", ".join(req.header_values("Authorization"))
    return Canned(400, {"detail": f"{sent} {CONTROLS_EARLY}{FILLER}{CONTROLS_LATE}"})


def test_ac_0001_11_the_token_appears_nowhere_but_the_header(
        dataerai, catalog_env, capsys, caplog):
    """An instance that echoes the token back gets it printed nowhere.

    The echo, the 5000 characters and the control characters stand for a
    hostile instance; Dataerai's documented error answers carry a ``detail``.
    """
    _microscopy_server(dataerai)
    dataerai.respond(_echoing_400)
    catalog_env(dataerai_env(dataerai.url))

    from nimbus.catalog import CatalogConfig

    config_repr = repr(CatalogConfig.from_env())
    seen = _check_seeing_everything(capsys, caplog)

    assert [r for r in dataerai.requests() if is_dataerai_path(r.path)], (
        "no request reached Dataerai's paths", dataerai.paths())
    places = {"output": seen["out"], "error output": seen["err"],
              "warnings": "\n".join(seen["warnings"]), "logs": "\n".join(seen["logs"]),
              "an escaped exception": seen["escaped"], "the repr": config_repr}
    assert not [where for where, text in places.items() if TOKEN in text], places
    printed = sum(len(run) for run in re.findall(r"[Zq]{4,}", _text_of(seen)))
    assert printed <= 300, f"{printed} characters of the server's text were printed"
    assert not CONTROL.search(seen["out"]), repr(seen["out"][:500])
    assert not CONTROL.search(seen["err"]), repr(seen["err"][:500])


# --- AC-0001-12 ---------------------------------------------------------------


@pytest.mark.parametrize("case", ["a-no-bundle", "b-the-ca", "c-another-ca", "d-another-name"])
def test_ac_0001_12_tls_is_verified_and_the_ca_bundle_widens_trust(
        case, pki, catalog_env, capsys):
    """Only the CA bundle that signs the instance's certificate for its name is trusted."""
    if case == "d-another-name":
        context = server_tls_context(pki.wrong_name_cert, pki.wrong_name_key)
    else:
        context = server_tls_context(pki.server_cert, pki.server_key)
    server = DataeraiServer(TOKEN).start(ssl_context=context)
    try:
        _microscopy_server(server)
        assert server.url.startswith("https://127.0.0.1:")
        bundle = {"a-no-bundle": None, "b-the-ca": pki.ca, "c-another-ca": pki.other_ca,
                  "d-another-name": pki.ca}[case]
        catalog_env(dataerai_env(server.url, **{
            CA_BUNDLE_VAR: None if bundle is None else str(bundle)}))

        code, out, err = nimbus_main(["check-catalog"], capsys)
        text = out + err

        if case == "b-the-ca":
            assert code == 0, text
            assert ME in server.paths(), server.paths()
            return
        assert code == 1, text
        assert re.search(r"certificate", text, re.I) and re.search(r"verif", text, re.I), text
        assert CA_BUNDLE_VAR in text, text
        assert server.settled_handshake_failures() >= 1, "nimbus never tried the instance"
        assert server.requests() == [], server.paths()
    finally:
        server.stop()


# --- AC-0001-13 ---------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_ac_0001_13_a_redirect_is_not_followed(
        status, dataerai, second_server, catalog_env, capsys):
    """A redirect from ``/api/me/`` is reported, and its target is never asked."""
    _microscopy_server(dataerai)
    _microscopy_server(second_server)
    dataerai.answer("GET", ME, status, None, {"Location": f"{second_server.url}{ME}"})
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    assert dataerai.requests_to("GET", ME), dataerai.paths()
    assert second_server.requests() == [], second_server.paths()
    assert code == 1, out + err
    assert re.search(r"redirect", out + err, re.I), out + err


# --- AC-0001-14 ---------------------------------------------------------------


def _unavailable(status: int = 503, retry_after: str | None = None) -> Canned:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return Canned(status, {"detail": "Service temporarily unavailable, try again later."},
                  headers)


def _gaps(requests: list[Received]) -> list[float]:
    return [b.at - a.at for a, b in zip(requests, requests[1:])]


@pytest.mark.parametrize("status", [503, 429], ids=["a-503", "d-429"])
def test_ac_0001_14_retries_honour_a_retry_after_in_seconds(
        status, dataerai, catalog_env, capsys):
    """(a) and (d): two answers asking a wait of 1 s, then 200; the check goes on."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, _unavailable(status, "1"), _unavailable(status, "1"),
                            None)
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    asked = dataerai.requests_to("GET", ME)
    assert len(asked) == 3, [(r.method, r.path) for r in dataerai.requests()]
    assert all(gap >= 1.0 for gap in _gaps(asked)), _gaps(asked)
    assert code == 0, out + err
    assert f"/api/projects/{PROJECT_P}/" in dataerai.paths(), dataerai.paths()


def test_ac_0001_14_retries_back_off_and_stop_at_four(dataerai, catalog_env, capsys):
    """(b): 503 with no ``Retry-After``, always: four tries, backing off, then the 503 named."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, _unavailable(503))
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    asked = dataerai.requests_to("GET", ME)
    assert len(asked) == 4, [(r.method, r.path) for r in dataerai.requests()]
    gaps = _gaps(asked)
    # The least of each gap is the property (the back-off). The most only
    # shows the tries do not stall: it is wide, about 10 s, because a gap also
    # holds however long a busy host takes to send a request and answer it
    # (one run measured 2.01 s where 2.0 s was allowed).
    for gap, least, most in zip(gaps, (0.5, 1.0, 2.0), (10.0, 10.0, 10.0)):
        assert least <= gap <= most, gaps
    assert code == 1, out + err
    assert "503" in out + err, out + err


def test_ac_0001_14_a_wait_over_60_s_fails_at_once(dataerai, catalog_env, capsys):
    """(c): ``Retry-After: 3600`` is not waited for; the wait asked for is named."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, _unavailable(503, "3600"))
    catalog_env(dataerai_env(dataerai.url))
    import nimbus.tools.__main__  # noqa: F401 - imported before the clock starts

    started = time.monotonic()
    code, out, err = nimbus_main(["check-catalog"], capsys)
    took = time.monotonic() - started

    assert len(dataerai.requests_to("GET", ME)) == 1, dataerai.paths()
    assert code == 1, out + err
    # One request and no wait is the property; the time only shows the 3600 s
    # were not waited for, and is wide (10 s) so a busy host does not fail it.
    assert took <= 10.0, f"the check took {took:.1f} s"
    assert re.search(r"3600|\b1 ?h(ou)?r?\b|\b60 ?min", out + err, re.I), out + err


def test_ac_0001_14_a_retry_after_date_is_waited_for(dataerai, catalog_env, capsys):
    """(e): a ``Retry-After`` given as an HTTP date about 2 s ahead, then 200."""
    _microscopy_server(dataerai)
    asked_until: list[float] = []

    def _answer(req: Received) -> Canned | None:
        if (req.method, req.path) != ("GET", ME) or asked_until:
            return None
        # An HTTP date has whole seconds: the first whole second 2 s or more ahead.
        asked_until.append(float(math.ceil(time.time() + 2)))
        date = email.utils.format_datetime(
            datetime.fromtimestamp(asked_until[0], timezone.utc), usegmt=True)
        return _unavailable(503, date)

    dataerai.respond(_answer)
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    asked = dataerai.requests_to("GET", ME)
    assert len(asked) >= 2, (code, out + err, dataerai.paths())
    assert asked[1].wall >= asked_until[0], (
        f"the second request came {asked_until[0] - asked[1].wall:.2f} s before the date")


@pytest.mark.parametrize("status", [400, 409, 422, 500])
def test_ac_0001_14_other_failures_are_not_retried(status, dataerai, catalog_env, capsys):
    """(f): 400, 409, 422 and 500 are answered once and not asked again."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, Canned(status, {"detail": f"Refused with {status}."}))
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    assert len(dataerai.requests_to("GET", ME)) == 1, (code, out + err, dataerai.paths())


# --- AC-0001-15 ---------------------------------------------------------------


def test_ac_0001_15_every_wait_is_bounded(silent, home):
    """An instance that takes the connection and never answers is given up on in time."""
    variables = dataerai_env(silent.url, **{TIMEOUT_VAR: "1"})

    started = time.monotonic()
    try:
        result = run_nimbus(["check-catalog"], variables, home, timeout=25)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the check had not ended after 25 s, over {silent.connections} connections")
    took = time.monotonic() - started

    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert took <= 15.0, f"the check took {took:.1f} s"
    assert re.search(r"did not answer in time|timed? ?out", out, re.I), out
    assert 1 <= silent.connections <= 4, f"{silent.connections} connections"


# --- AC-0001-16 ---------------------------------------------------------------

#: A ``Me`` object, sent where the API documents one but wrapped wrongly.
ME_OBJECT = {"id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01", "email": "operator@example.org",
             "name": "Acceptance Operator"}

WRONG_ANSWERS = {
    "a-html": Canned(200, b"<!doctype html><html><head><title>Sign in</title></head>"
                          b"<body><form action='/login'></form></body></html>",
                     {"Content-Type": "text/html; charset=utf-8"}),
    "b-json-array": Canned(200, [ME_OBJECT]),
    "c-not-json": Canned(200, b"OK operator@example.org signed in",
                         {"Content-Type": "application/json"}),
}


@pytest.mark.parametrize("case", list(WRONG_ANSWERS))
def test_ac_0001_16_an_answer_is_checked_before_it_is_believed(
        case, dataerai, catalog_env, capsys):
    """(a) to (c): a 200 that is not the documented ``Me`` object is a failure."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, WRONG_ANSWERS[case])
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    assert dataerai.requests_to("GET", ME), dataerai.paths()
    assert code == 1, out + err
    assert re.search(r"document", out + err, re.I), out + err


#: What the kernel's socket buffers on the loopback may hold of an endless body
#: that nimbus never read: the server counts what it got into the socket, not
#: what nimbus read.
SOCKET_BUFFER_SLACK = 16 * 1024 * 1024
READ_LIMIT = 33554432


def test_ac_0001_16_a_body_that_never_ends_is_cut_off(dataerai, home):
    """(d): a 200 whose body never ends is given up on within 30 s, at 32 MiB or sooner."""
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, Canned(
        200, endless=b'{"id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01", "email": "'))

    started = time.monotonic()
    try:
        result = run_nimbus(["check-catalog"], dataerai_env(dataerai.url), home, timeout=45)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the check had not ended after 45 s, "
                    f"{dataerai.endless_bytes_sent} bytes sent")
    took = time.monotonic() - started

    out = result.stdout + result.stderr
    assert dataerai.requests_to("GET", ME), dataerai.paths()
    assert result.returncode == 1, out[-2000:]
    assert took <= 30.0, f"the check took {took:.1f} s"
    assert re.search(r"document", out, re.I), out[-2000:]
    assert dataerai.endless_bytes_sent <= READ_LIMIT + SOCKET_BUFFER_SLACK, (
        f"{dataerai.endless_bytes_sent} bytes of the endless body went into the socket")


# === S-0001-10 — what is built is brought to the developer's decisions ===========


def _shown_anywhere(seen: dict, secret: str) -> list[str]:
    """Where, of what ``_check_seeing_everything`` saw, ``secret`` is shown."""
    places = {"output": seen["out"], "error output": seen["err"],
              "warnings": "\n".join(seen["warnings"]), "logs": "\n".join(seen["logs"]),
              "an escaped exception": seen["escaped"]}
    return [where for where, text in places.items() if secret in text]


def _bearers(server: DataeraiServer) -> list[list[str]]:
    return [r.header_values("Authorization") for r in server.requests()]


# --- AC-0001-68 ---------------------------------------------------------------

CORE_DEPENDENCIES = {"numpy", "pyzmq", "tqdm", "zarr", "h5py"}
#: The extra ``dataerai``'s distributions that begin ``dataerai``, with their extras.
DATAERAI_EXTRA = {"dataerai-sdk": {"rest"}, "dataerai-cli": set()}
UNIMPORTABLE = ["dataerai", "kadi_apy", "httpx", "keyring", "requests", "urllib3", "aiohttp",
                "boto3", "botocore"]


def _requirement(text: str) -> tuple[str, set[str]]:
    """The normalised distribution name of a requirement, and its extras."""
    from packaging.requirements import Requirement

    parsed = Requirement(text)
    return re.sub(r"[-_.]+", "-", parsed.name).lower(), set(parsed.extras)


def test_ac_0001_68_the_core_dependencies_do_not_grow_and_the_sdk_is_an_extra():
    """The core's list is unchanged; only the extra ``dataerai`` names Dataerai's software;
    no copy of the API's description is shipped."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    core = {_requirement(r)[0] for r in pyproject["project"]["dependencies"]}
    assert core == CORE_DEPENDENCIES

    extras = pyproject["project"].get("optional-dependencies", {})
    assert "dataerai" in extras, sorted(extras)
    in_extra = dict(_requirement(r) for r in extras["dataerai"])
    assert {n: x for n, x in in_extra.items() if n.startswith("dataerai")} == DATAERAI_EXTRA, (
        extras["dataerai"])

    others = [pyproject["project"]["dependencies"],
              pyproject.get("build-system", {}).get("requires", [])]
    others += [group for name, group in extras.items() if name != "dataerai"]
    others += [[r for r in group if isinstance(r, str)]
               for group in pyproject.get("dependency-groups", {}).values()]
    elsewhere = {_requirement(r)[0] for group in others for r in group}
    assert not [n for n in elsewhere if n.startswith("dataerai")], sorted(elsewhere)

    # The text is built so that this file does not hold it. The registry's
    # documents are left out: the criterion's own text there names the string.
    marker = "operation" + "Id:"
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True,
                             check=True).stdout.decode().split("\0")
    holding = [name for name in tracked
               if name and not name.startswith(".agent-registry/docs/")
               and (REPO / name).is_file()
               and marker.encode() in (REPO / name).read_bytes()]
    assert holding == []


def test_ac_0001_68_the_check_holds_with_those_names_unimportable(dataerai, home):
    """AC-0001-05 still holds with Dataerai's SDK, keyring and the HTTP libraries unimportable."""
    _microscopy_server(dataerai)

    result = run_blocked(UNIMPORTABLE, "nimbus", ["check-catalog"],
                         dataerai_env(dataerai.url), home)

    _assert_read_only_check_landed(dataerai, dataerai.url, result)


def test_ac_0001_68_the_sdk_is_imported_only_when_used(dataerai, home, tmp_path):
    """With the stand-in SDK importable, importing nimbus and its catalogue and constructing
    the backend import no ``dataerai``, open no connection, start no process and need no token."""
    from .stand_in_sdk import install

    sdk = install(tmp_path / "stand-in-sdk", mode="given", signed_in=True,
                  token="stand-in-token-68", server_url=dataerai.url)

    result = run_blocked([], "lazy", [str(sdk.root)],
                         dataerai_env(dataerai.url, **{PAT_VAR: None}), home)

    assert result.returncode == 0, result.stdout + result.stderr
    outcome = json.loads(result.stdout.strip().splitlines()[-1])
    assert outcome["error"] is None, outcome
    assert outcome["dataerai_modules"] == [], outcome
    assert outcome["attempts"] == [], outcome
    assert outcome["started"] == [], outcome
    assert sdk.calls() == [], sdk.calls()
    assert dataerai.requests() == []


# --- AC-0001-69 ---------------------------------------------------------------


def test_ac_0001_69_every_path_is_routed_and_no_id_is_chosen_by_the_client(
        dataerai, catalog_env, capsys):
    """With ``P`` and ``C`` given in upper case, every request is routed, in lower case,
    and no body names an ID of the client's choosing.

    The server answers as measured (live report of 2026-12-08, section 6): a
    UUID in upper case in a path is a path no route matches, 404 with an HTML
    page; a ``GET`` without its trailing slash is 301, which nimbus does not
    follow. The criterion holds for every request of the requirement: this
    story's commands are ``check-catalog`` and ``check-catalog --places``, and
    the stories that write judge their own requests with ``route_problems``,
    which also refuses ``client_asset_id`` in any body (D2).
    """
    _microscopy_server(dataerai)
    dataerai.add_collection("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b11", "STEM maps", PROJECT_P)
    dataerai.add_collection("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b12", "fkf-tio2-20260808-01",
                            PROJECT_P, parent_id=COLLECTION_C)
    catalog_env(dataerai_env(dataerai.url, **{PROJECT_VAR: PROJECT_P.upper(),
                                              COLLECTION_VAR: COLLECTION_C.upper()}))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    paths = dataerai.paths()
    assert f"/api/projects/{PROJECT_P}/" in paths, paths
    assert f"/api/collections/{COLLECTION_C}/" in paths, paths
    assert code == 0, out + err

    for places_env in ({}, {COLLECTION_VAR: None}):
        catalog_env(dataerai_env(dataerai.url, **{PROJECT_VAR: PROJECT_P.upper(),
                                                  COLLECTION_VAR: COLLECTION_C.upper(),
                                                  **places_env}))
        places_code, places_out, places_err = nimbus_main(["check-catalog", "--places"], capsys)
        assert places_code == 0, places_out + places_err

    problems = {f"{r.method} {r.target}": route_problems(r) for r in dataerai.requests()}
    assert not {k: v for k, v in problems.items() if v}, problems


# --- AC-0001-70 ---------------------------------------------------------------

#: The token the stand-in SDK gives, ``T2``. Distinctive, so finding it is not chance.
T2 = "stored-sign-in-token-5b8e1d0c7a"
STORED_SIGN_IN = re.compile(r"stored\s+(sign[- ]?in|log[- ]?in|credentials?)", re.I)
AUTH_LOGIN = "dataerai auth login"


def test_ac_0001_70_a_the_token_comes_from_the_stored_sign_in(
        dataerai, stand_in_sdk, catalog_env, capsys, caplog):
    """(a): with the variable unset, the stored sign-in for this host gives the token."""
    _microscopy_server(dataerai)
    dataerai.accept_token(T2)
    stand_in_sdk.configure(mode="given", signed_in=True, token=T2, server_url=dataerai.url)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)

    assert seen["code"] == 0, _text_of(seen) + seen["escaped"]
    assert dataerai.requests(), "no request reached the server"
    assert all(b == [f"Bearer {T2}"] for b in _bearers(dataerai)), _bearers(dataerai)
    assert STORED_SIGN_IN.search(seen["out"]), seen["out"]
    assert _shown_anywhere(seen, T2) == []


def test_ac_0001_70_a_the_sdk_is_asked_at_each_operation(
        dataerai, stand_in_sdk, catalog_env, capsys, caplog):
    """(a): the token is asked for at each operation and kept no longer.

    The stand-in gives a new token at each call, every one of which the
    server accepts. The check's steps (the token, the project, the
    collection) are operations, by the requirement's "Time": so the request
    for the collection cannot carry the token the request for ``/api/me/``
    carried.
    """
    _microscopy_server(dataerai)
    given = [f"{T2}-{n}" for n in range(1, 21)]
    for token in given:
        dataerai.accept_token(token)
    stand_in_sdk.configure(mode="given", signed_in=True, token=given, server_url=dataerai.url)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)

    assert seen["code"] == 0, _text_of(seen) + seen["escaped"]
    assert len(stand_in_sdk.calls("resolve_token")) >= 2, stand_in_sdk.calls()
    me = dataerai.requests_to("GET", ME)
    collection = dataerai.requests_to("GET", f"/api/collections/{COLLECTION_C}/")
    assert me and collection, dataerai.paths()
    assert me[0].header_values("Authorization") != collection[-1].header_values(
        "Authorization"), "the token of the first operation was kept for a later one"
    assert not [t for t in given if _shown_anywhere(seen, t)]


@pytest.mark.parametrize("origin", ["another-host", "another-port", "localhost"])
def test_ac_0001_70_b_a_sign_in_for_another_server_is_refused(
        origin, dataerai, second_server, stand_in_sdk, guard, catalog_env, capsys, caplog):
    """(b): a stored sign-in for another origin is not sent to this one; both are named."""
    _microscopy_server(dataerai)
    dataerai.accept_token(T2)
    _microscopy_server(second_server)
    second_server.accept_token(T2)
    elsewhere = {"another-host": "https://dataerai.example.org",
                 "another-port": second_server.url,
                 "localhost": f"http://localhost:{dataerai.port}"}[origin]
    stand_in_sdk.configure(mode="given", signed_in=True, token=T2, server_url=elsewhere)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)
    text = _text_of(seen)

    assert seen["code"] == 1, text + seen["escaped"]
    assert dataerai.requests() == [] and second_server.requests() == []
    assert guard.attempts == [], guard.attempts
    assert dataerai.url in text and elsewhere in text, text
    assert re.search(r"\b(another|other|different)\b", text, re.I), text
    assert _shown_anywhere(seen, T2) == []


def test_ac_0001_70_c_no_stored_sign_in_is_named(
        dataerai, stand_in_sdk, guard, catalog_env, capsys, caplog):
    """(c): no token and no stored sign-in: nothing is sent, and both ways in are named."""
    _microscopy_server(dataerai)
    stand_in_sdk.configure(mode="given", signed_in=False)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)
    text = _text_of(seen)

    assert seen["code"] == 1, text + seen["escaped"]
    assert dataerai.requests() == [] and guard.attempts == []
    assert PAT_VAR in text and AUTH_LOGIN in text, text


def test_ac_0001_70_d_the_variable_wins_and_the_sdk_is_not_asked(
        dataerai, stand_in_sdk, catalog_env, capsys, caplog):
    """(d): with the variable set, its token is sent and the SDK is not asked for a token.

    The SDK may still be asked, by AC-0001-99, which way a large file will go
    (the daemon's ``auth_status``); no call resolves a token or a sign-in's
    server, and none is given nimbus's token or ``T2``.
    """
    _microscopy_server(dataerai)
    dataerai.accept_token(T2)
    stand_in_sdk.configure(mode="given", signed_in=True, token=T2, server_url=dataerai.url,
                           watch=[TOKEN, T2])
    catalog_env(dataerai_env(dataerai.url))

    seen = _check_seeing_everything(capsys, caplog)

    assert dataerai.requests(), (seen["code"], _text_of(seen))
    assert all(b == [f"Bearer {TOKEN}"] for b in _bearers(dataerai)), _bearers(dataerai)
    calls = stand_in_sdk.calls()
    assert [c["call"] for c in calls if c["call"] in ("resolve_token", "resolve_server_url")] \
        == [], calls
    assert [c for c in calls if c["holds"]] == [], calls
    assert _shown_anywhere(seen, T2) == []


def test_ac_0001_70_e_a_stored_sign_in_needs_the_extra(
        dataerai, no_dataerai, guard, catalog_env, capsys, caplog):
    """(e): no token and no SDK: nothing is sent; the variable and the extra are named."""
    _microscopy_server(dataerai)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)
    text = _text_of(seen)

    assert seen["code"] == 1, text + seen["escaped"]
    assert dataerai.requests() == [] and guard.attempts == []
    assert PAT_VAR in text, text
    assert re.search(r"\bdataerai\W{0,3}\s*extra|nimbus\[dataerai\]", text, re.I), text


def test_ac_0001_70_f_a_refused_stored_sign_in_is_named(
        dataerai, stand_in_sdk, catalog_env, capsys, caplog):
    """(f): the stored sign-in's token refused: refused or expired, and how to sign in again.

    The server answers every request 401 as measured (live report of
    2026-12-08, section 2).
    """
    _microscopy_server(dataerai)
    dataerai.respond(lambda r: Canned(
        401, {"detail": "Authentication credentials were not provided."},
        {"WWW-Authenticate": 'Bearer realm="api"'}))
    stand_in_sdk.configure(mode="given", signed_in=True, token=T2, server_url=dataerai.url)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None}))

    seen = _check_seeing_everything(capsys, caplog)
    text = _text_of(seen)

    assert dataerai.requests(), (seen["code"], text)
    assert seen["code"] == 1, text + seen["escaped"]
    assert re.search(r"refused|expired", text, re.I), text
    assert AUTH_LOGIN in text, text
    assert _shown_anywhere(seen, T2) == []


# --- AC-0001-71 ---------------------------------------------------------------

#: The three children of ``C``: sample IDs, as nimbus titles them.
CHILDREN_OF_C = [
    ("2c1b0a9f-8e7d-4c6b-9a5f-4e3d2c1b0a01", "fkf-tio2-20260808-01"),
    ("2c1b0a9f-8e7d-4c6b-9a5f-4e3d2c1b0a02", "fkf-tio2-20260808-02"),
    ("2c1b0a9f-8e7d-4c6b-9a5f-4e3d2c1b0a03", "fkf-sto-20260809-01"),
]
#: The other collection of ``P``, at the top level.
OTHER_TOP_LEVEL = ("5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b12", "Calibrations")
TOP_LEVEL = re.compile(r"top[- ]level", re.I)


def _parent_and_children(server: DataeraiServer) -> None:
    """The instance of AC-0001-71: ``P``, its parent ``C`` with three children, and one more."""
    _microscopy_server(server)
    for collection_id, title in CHILDREN_OF_C:
        server.add_collection(collection_id, title, PROJECT_P, parent_id=COLLECTION_C)
    server.add_collection(*OTHER_TOP_LEVEL, PROJECT_P)


def _line_of(text: str, needle: str) -> str:
    lines = [line for line in text.splitlines() if needle in line]
    assert lines, f"no line holds {needle!r}:\n{text}"
    return lines[0]


def test_ac_0001_71_the_check_says_the_collection_is_the_parent(dataerai, catalog_env, capsys):
    """The check says ``TEM runs`` is the parent, where a sample's runs go, and whence the token."""
    _parent_and_children(dataerai)
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    assert code == 0, out + err
    assert re.search(r"parent", _line_of(out, "TEM runs"), re.I), out
    assert re.search(r"sample", out, re.I), out
    assert re.search(r"first\b[^\n]*\bdeposit", out, re.I), out
    assert PAT_VAR in out, out
    assert dataerai.methods() == {"GET"}, [(r.method, r.path) for r in dataerai.requests()]


def test_ac_0001_71_places_tells_a_parent_from_a_samples_collection(
        dataerai, catalog_env, capsys):
    """``--places`` with the collection unset: each collection with its ID, title and parent."""
    _parent_and_children(dataerai)
    catalog_env(dataerai_env(dataerai.url, **{COLLECTION_VAR: None}))

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)

    assert code == 0, out + err
    for collection_id, title in CHILDREN_OF_C:
        line = _line_of(out, collection_id)
        assert title in line and "TEM runs" in line, line
    for collection_id, title in [(COLLECTION_C, "TEM runs"), OTHER_TOP_LEVEL]:
        line = _line_of(out, collection_id)
        assert title in line and TOP_LEVEL.search(line), line
    assert dataerai.methods() == {"GET"}, [(r.method, r.path) for r in dataerai.requests()]


def test_ac_0001_71_places_marks_the_parent_in_use(dataerai, catalog_env, capsys):
    """``--places`` with the collection set: ``C`` marked as the parent, its 3 children counted."""
    _parent_and_children(dataerai)
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)

    assert code == 0, out + err
    assert re.search(r"parent", _line_of(out, COLLECTION_C), re.I), out
    assert re.search(r"\b3\b[^\n]*collection|collection[^\n]*\b3\b", out, re.I), out
    for collection_id, title in CHILDREN_OF_C:
        assert collection_id not in out and title not in out, out
    assert dataerai.methods() == {"GET"}, [(r.method, r.path) for r in dataerai.requests()]


def test_ac_0001_71_help_names_kadi_and_dataerai(capsys):
    """``nimbus check-catalog --help`` names both backends."""
    code, out, err = nimbus_main(["check-catalog", "--help"], capsys)

    assert code == 0, out + err
    assert re.search(r"\bkadi", out, re.I) and re.search(r"\bdataerai\b", out, re.I), out


def test_ac_0001_71_a_collection_of_another_project_is_refused(dataerai, catalog_env, capsys):
    """Where ``C`` is another project's, the check fails naming both variables."""
    other_project = "0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02"
    dataerai.add_project(PROJECT_P, "Microscopy")
    dataerai.add_project(other_project, "Diffraction")
    dataerai.add_collection(COLLECTION_C, "TEM runs", other_project)
    catalog_env(dataerai_env(dataerai.url))

    code, out, err = nimbus_main(["check-catalog"], capsys)

    assert code == 1, out + err
    assert PROJECT_VAR in out + err and COLLECTION_VAR in out + err, out + err
    assert dataerai.methods() <= {"GET"}, [(r.method, r.path) for r in dataerai.requests()]


# --- AC-0001-72 ---------------------------------------------------------------


def test_ac_0001_72_nothing_is_referenced_for_its_size_unless_a_site_says_so(
        dataerai, catalog_env):
    """Unset, the threshold is ``None`` and no size is referenced; set, it is the value."""
    from nimbus.catalog import CatalogConfig

    catalog_env(dataerai_env(dataerai.url))
    config = CatalogConfig.from_env()
    assert config is not None
    assert config.upload_max_bytes is None
    sizes = [0, 1, 1048576, 1073741824, 5 * 1024 ** 3, 1024 ** 4, 2 ** 62]
    assert [s for s in sizes if config.is_external(s)] == []

    catalog_env(dataerai_env(dataerai.url, **{MAX_BYTES_VAR: "1048576"}))
    assert CatalogConfig.from_env().upload_max_bytes == 1048576
    assert dataerai.requests() == []


# --- AC-0001-73 ---------------------------------------------------------------


def test_ac_0001_73_the_test_suite_cannot_reach_a_stored_sign_in_or_a_daemon(
        dataerai, home, tmp_path):
    """The four files of AC-0001-10 pass in a shell that holds a sign-in, and reach none of it.

    The shell holds what the second live report (section D, "Sign-in") found
    the SDK and the CLI to read: ``dataerai/credentials`` under
    ``XDG_CONFIG_HOME``, ``DATAERAI_TOKEN`` with ``DATAERAI_SERVER``, and
    ``DATAERAI_CREDENTIALS_JSON``; and a program ``dataerai`` on ``PATH``,
    where the CLI's launcher puts the daemon's binary. The stand-in SDK is
    importable, reading that sign-in as the real SDK was measured to (D.5),
    as on a control PC where the ``dataerai`` extra is installed; nimbus is
    configured for Dataerai at the server with no token of its own, so the
    stored sign-in is the one it would reach for. A call into the SDK, a
    request to the server or a run of the program is a test reaching them.
    """
    from .stand_in_sdk import install

    _microscopy_server(dataerai)
    sdk = install(tmp_path / "stand-in-sdk", mode="environment")
    config = tmp_path / "xdg-config"
    (config / "dataerai").mkdir(parents=True)
    sign_in = {"access_token": TOKEN, "token_type": "Bearer", "server_url": dataerai.url,
               "client_id": "dataerai-pat"}
    credentials = config / "dataerai" / "credentials"
    credentials.write_text(json.dumps(sign_in), encoding="utf-8")
    credentials.chmod(0o600)
    marker = tmp_path / "the-dataerai-program-ran"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    program = bin_dir / "dataerai"
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
    program.chmod(0o755)
    import os

    shell = dataerai_env(dataerai.url, **{PAT_VAR: None})
    shell.update({
        "XDG_CONFIG_HOME": str(config),
        "DATAERAI_TOKEN": TOKEN,
        "DATAERAI_SERVER": dataerai.url,
        "DATAERAI_CREDENTIALS_JSON": json.dumps(sign_in),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "PYTHONPATH": str(sdk.root),
    })
    files = ["tests/test_storage.py", "tests/test_catalog.py",
             "tests/test_catalog_contract.py", "tests/test_single_frame.py"]

    result = subprocess.run(
        [PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"--basetemp={tmp_path / 'inner'}", *files],
        env=subprocess_env(shell, home),
        cwd=str(REPO), capture_output=True, text=True, timeout=540,
    )

    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert dataerai.requests() == [], dataerai.paths()
    assert not marker.exists(), "a test ran the program dataerai"
    assert sdk.calls() == [], sdk.calls()


# === S-0001-11 — what is built is brought to what its reviews found ==============
#
# Each criterion states a property for a class of cases and holds for every
# command and backend method of the requirement "as each is built". What is
# built when these are written is ``nimbus check-catalog`` (with ``--places``)
# and the configuration; the backend's methods, ``nimbus deposit`` with
# Dataerai and ``run_single_frame`` with Dataerai come with S-0001-3 to
# S-0001-8, whose tests try these criteria on what they add. Many cases each
# start a child and mostly wait, so a criterion's cases run at once
# (``run_all``) and are reported together, by case.

from .dataerai_server import (  # noqa: E402 - kept beside the tests that use them
    SlowHandshakeServer,
    at_once_then,
    dribble,
    project_item,
    render,
)
from .outside import (  # noqa: E402
    run_all,
    run_measured,
    run_seeing,
    run_showing,
    secret_runs,
    shows_secret,
)

DAEMON_MIN_VAR = "NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES"

#: The token of AC-0001-74: 40 characters, capital and small letters, digits,
#: a ``-`` and a ``;``. The ``;`` stands 20 characters in, so a text cut at it
#: keeps a run of the token long enough to be judged.
TOKEN_74 = "nG7Kq2xWvT9bLr4ZmP8s;Yc3HdJ6fA1eUi-0oQkM"
assert len(TOKEN_74) == 40

#: A password a person may put in the host (AC-0001-80, AC-0001-81).
PASSWORD = "Pa55-w0rd-Qj8Zt-Lm4"

#: What a message may say when a deadline was met: AC-0001-15's words, and
#: "took longer than", which says the same.
DID_NOT_ANSWER = re.compile(r"did not answer in time|timed? ?out|took longer than|too long",
                            re.I)
#: What a message says of an answer that is not the documented shape.
NOT_DOCUMENTED = re.compile(r"document", re.I)
#: Five thousand characters of the instance's own, counted where they are shown.
FOLLOWING = "Zq" * 2500
FOLLOWING_RUN = re.compile(r"[Zq]{4,}")


def _failures(results: dict[str, object], judge) -> dict[str, object]:
    """Each case whose result ``judge`` finds wrong, with what is wrong.

    ``judge`` returns a list of problems (empty when the case holds) or
    raises; a case whose job raised is a failure with its exception.
    """
    wrong: dict[str, object] = {}
    for name, result in results.items():
        if isinstance(result, BaseException):
            wrong[name] = f"{type(result).__name__}: {result}"
            continue
        try:
            problems = judge(name, result)
        except AssertionError as exc:
            problems = [str(exc)]
        if problems:
            wrong[name] = problems
    return wrong


def _report(wrong: dict[str, object], limit: int = 12) -> str:
    shown = list(wrong.items())[:limit]
    more = f"\n... and {len(wrong) - limit} more" if len(wrong) > limit else ""
    return f"{len(wrong)} case(s) fail:\n" + "\n".join(
        f"- {name}: {str(problem)[:1500]}" for name, problem in shown) + more


def _paths_with_dot_parts(server: DataeraiServer) -> list[str]:
    """Paths the server received with a ``.`` or ``..`` part (AC-0001-83)."""
    return [r.target for r in server.requests()
            if any(part in (".", "..") for part in r.path.split("/"))]


# --- AC-0001-74 ---------------------------------------------------------------


def _forms_74() -> dict[str, str]:
    """The token as the instance gives it back: whole, split three ways, and followed."""
    return {
        "whole": TOKEN_74,
        "split-by-escape": TOKEN_74[:20] + "\x1b[31m" + TOKEN_74[20:],
        "split-by-zwsp": TOKEN_74[:20] + "​" + TOKEN_74[20:],
        "split-by-nul": TOKEN_74[:20] + "\x00" + TOKEN_74[20:],
        "followed-by-5000": TOKEN_74 + FOLLOWING,
    }


#: A second project of the listing, whose name or ID the instance may make the token.
OTHER_PROJECT_74 = "0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a74"


def _place_in_body(place: str):
    """Put the text at one place of an answer of 200, by changing what the server holds."""

    def _apply(server: DataeraiServer, text: str) -> None:
        if place.startswith("me-"):
            what = place[3:]
            if what == "key":
                server.user[text] = "operator"
            elif what == "nested":
                server.user["profile"] = {"owner": [{"name": text, "email": text}]}
            else:
                server.user[what] = text
        elif place.startswith("project-"):
            field_name = {"name": "name", "id": "id", "owner": "owner_id"}[place[8:]]
            server.projects[PROJECT_P][field_name] = text
        elif place.startswith("collection-"):
            field_name = {"title": "title", "id": "id", "owner": "owner_project_name"}[place[11:]]
            server.collections[COLLECTION_C][field_name] = text
        elif place == "listing-name":
            server.projects[OTHER_PROJECT_74]["name"] = text
        elif place == "listing-id":
            server.projects[OTHER_PROJECT_74]["id"] = text
        else:  # pragma: no cover - a case the test does not know
            raise AssertionError(place)

    return _apply


BODY_PLACES_74 = ["me-name", "me-email", "me-id", "me-key", "me-nested", "project-name",
                  "project-id", "project-owner", "collection-title", "collection-id",
                  "collection-owner", "listing-name", "listing-id"]
ERROR_STATUSES_74 = [400, 401, 403, 404, 409, 500, 503]
ERROR_FORMS_74 = ["detail-string", "detail-list", "detail-object", "other-field", "not-json"]


def _error_answer(status: int, form: str, text: str) -> Canned:
    headers = {"WWW-Authenticate": 'Bearer realm="api"'} if status == 401 else {}
    if form == "not-json":
        return Canned(status, text.encode("utf-8"),
                      {"Content-Type": "text/plain; charset=utf-8", **headers})
    body = {"detail-string": {"detail": text},
            "detail-list": {"detail": [text]},
            "detail-object": {"detail": {"name": [text]}},
            "other-field": {"detail": "Refused.", "code": text}}[form]
    return Canned(status, body, headers)


def _header_decorator(place: str, text: str):
    """Give the text back as a header's value or name, on every answer."""

    def _decorate(req: Received, canned: Canned) -> Canned:
        if canned.raw is not None or canned.script is not None or canned.endless is not None:
            return canned
        status, body = canned.status, canned.body
        headers: list[tuple[object, object]] = list(canned.headers.items())
        if place == "Content-Type":
            headers = [(k, v) for k, v in headers if str(k).lower() != "content-type"]
            headers.insert(0, ("Content-Type", text))
        elif place == "Location":
            status, body = 302, None
            headers.append(("Location", text))
        elif place == "Retry-After":
            status, body = 503, {"detail": "Service temporarily unavailable, try again later."}
            headers.append(("Retry-After", text))
        elif place == "WWW-Authenticate":
            status, body = 401, {"detail": "Authentication credentials were not provided."}
            headers.append(("WWW-Authenticate", text))
        elif place == "header-name":
            headers.append((text, "1"))
        else:  # X-Next-Cursor, X-Has-More, X-Truncated, and one nimbus does not know
            headers = [(k, v) for k, v in headers if str(k).lower() != place.lower()]
            headers.append((place, text))
        return Canned(raw=render(status, body, headers))

    return _decorate


HEADER_PLACES_74 = ["Content-Type", "Location", "Retry-After", "WWW-Authenticate",
                    "X-Next-Cursor", "X-Has-More", "X-Truncated", "X-Request-Note",
                    "header-name"]


def _cases_74(group: str) -> dict[str, object]:
    """Each case of a group: its name and how the server gives the token back."""
    cases: dict[str, object] = {}
    for form, text in _forms_74().items():
        if group == "body-200":
            for place in BODY_PLACES_74:
                cases[f"{place}/{form}"] = ("hold", _place_in_body(place), text)
        elif group == "error-answer":
            for status in ERROR_STATUSES_74:
                for shape in ERROR_FORMS_74:
                    answer = _error_answer(status, shape, text)
                    cases[f"{status}-{shape}/{form}"] = ("respond", answer, text)
        elif group == "status-line":
            reason = render(400, {"detail": "Refused."}, reason=text)
            cases[f"reason/{form}"] = ("respond", Canned(raw=reason), text)
            cases[f"not-http/{form}"] = ("respond",
                                         Canned(raw=text.encode("utf-8") + b"\r\n\r\n"), text)
        else:
            for place in HEADER_PLACES_74:
                cases[f"{place}/{form}"] = ("decorate", _header_decorator(place, text), text)
    return cases


def _instance_74(server: DataeraiServer) -> None:
    _microscopy_server(server)
    server.add_project(OTHER_PROJECT_74, "Diffraction")


@pytest.mark.parametrize("group", ["body-200", "error-answer", "status-line", "header"])
def test_ac_0001_74_no_secret_is_shown_wherever_the_instance_gives_it_back(group, tmp_path):
    """The instance gives the token back, exactly as received, in each place, in each form.

    ``nimbus check-catalog`` and ``nimbus check-catalog --places`` run, one
    after the other, in one child that shows every warning and every log
    record and writes out any exception that escapes with all its causes.
    The token is judged, without regard to letter case, as itself and as
    every run of 12 of its characters, in the output, the error output and
    every file under the child's home; and in every request's URL. Where it
    is followed by 5000 characters, at most 300 of them are on one line.

    The places stand for a hostile instance or something in front of it: the
    measured instance gives a token back nowhere. The 401 carries
    ``WWW-Authenticate: Bearer realm="api"`` as measured (live report of
    2026-12-08, section 2). Every Dataerai path is answered so, so each
    command meets the place on its first request.
    """
    cases = _cases_74(group)

    def _job(how: str, what, text: str, name: str):
        server = DataeraiServer(TOKEN_74).start()
        try:
            _instance_74(server)
            if how == "hold":
                what(server, text)
            elif how == "respond":
                server.respond(lambda r, a=what: a if is_dataerai_path(r.path) else None)
            else:
                server.decorate(what)
            shown = run_showing([["check-catalog"], ["check-catalog", "--places"]],
                                dataerai_env(server.url, **{PAT_VAR: TOKEN_74}),
                                tmp_path / name.replace("/", "--"))
            return shown, server.requests()
        finally:
            server.stop()

    results = run_all({name: (lambda c=case, n=name: _job(*c, n))
                       for name, case in cases.items()})

    def _judge(name: str, result) -> list[str]:
        shown, received = result
        problems = []
        if not received:
            problems.append("no request reached the server")
        found = shows_secret(shown.everything, TOKEN_74)
        if found:
            where = [w for w, t in (("output", shown.stdout), ("error output", shown.stderr),
                                    *shown.files.items()) if shows_secret(t, TOKEN_74)]
            problems.append(f"the token is shown ({len(found)} runs of 12, e.g. "
                            f"{found[0]!r}) in {where}")
        from urllib.parse import unquote

        in_urls = [r.target[:120] for r in received
                   if shows_secret(r.target, TOKEN_74) or shows_secret(unquote(r.target), TOKEN_74)]
        if in_urls:
            problems.append(f"a request's URL holds the token: {in_urls[:3]}")
        if name.endswith("followed-by-5000"):
            widest = max((sum(len(run) for run in FOLLOWING_RUN.findall(line))
                          for line in shown.everything.splitlines()), default=0)
            if widest > 300:
                problems.append(f"{widest} characters of the server's text on one line")
        return problems

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong)


def test_ac_0001_74_no_secret_is_in_the_configurations_repr(catalog_env):
    """``repr(CatalogConfig.from_env())`` holds no run of the token, in any case of letters."""
    catalog_env(dataerai_env("https://dataerai.example.org", **{PAT_VAR: TOKEN_74}))

    from nimbus.catalog import CatalogConfig

    text = repr(CatalogConfig.from_env())

    assert shows_secret(text, TOKEN_74) == [], text


# --- AC-0001-75 ---------------------------------------------------------------

#: The ``Me`` object of a slow answer, with white space after it, which JSON
#: allows, so that sent one byte every 0.4 s it takes 80 s.
SLOW_ME = json.dumps(ME_OBJECT).encode().ljust(200)


def _slow_ways(close: bool) -> dict[str, Canned]:
    """The ways of AC-0001-75 to answer ``GET /api/me/``, each taking far longer than 4 s."""
    connection = b"Connection: close\r\n" if close else b""
    status = b"HTTP/1.1 200 OK\r\n"
    head = b"Content-Type: application/json\r\n" + connection
    length = f"Content-Length: {len(SLOW_ME)}\r\n".encode()
    chunked = b"Transfer-Encoding: chunked\r\n"
    whole_chunked = f"{len(SLOW_ME):x}\r\n".encode() + SLOW_ME + b"\r\n0\r\n"
    return {
        "status-line-slow": Canned(script=dribble(status + head + length + b"\r\n" + SLOW_ME)),
        "header-line-slow": Canned(script=dribble(head + length + b"\r\n" + SLOW_ME,
                                                  first=status)),
        "header-lines-endless": Canned(script=at_once_then(
            status + head, lambda n: f"X-Filler-{n}: {n}\r\n".encode())),
        "continue-endless": Canned(script=at_once_then(
            b"HTTP/1.1 100 Continue\r\n\r\n", lambda n: b"HTTP/1.1 100 Continue\r\n\r\n")),
        "chunk-size-slow": Canned(script=dribble(b"", first=status + head + chunked + b"\r\n",
                                                 then=b"0")),
        "trailers-endless": Canned(script=at_once_then(
            status + head + chunked + b"\r\n" + whole_chunked,
            lambda n: f"X-Trailer-{n}: {n}\r\n".encode())),
        "body-with-length-slow": Canned(script=dribble(SLOW_ME,
                                                       first=status + head + length + b"\r\n")),
        "body-http10-slow": Canned(script=dribble(
            SLOW_ME, first=b"HTTP/1.0 200 OK\r\n" + head + b"\r\n", then=b" ")),
    }


@pytest.mark.parametrize("transport", ["plain", "plain-close", "tls", "tls-close"])
def test_ac_0001_75_a_slow_answer_holds_nimbus_no_longer_than_its_deadline(
        transport, pki, tmp_path):
    """Every way of answering slowly, plain and under TLS, with and without ``Connection: close``.

    With the timeout at 1, each byte or line comes within 0.4 s, so no single
    wait is ever long enough to fail; only the answer's deadline of four
    timeouts ends it. The answers stand for a hostile or broken instance, or
    something in front of it; nothing like them was measured. Under TLS the
    server's certificate is signed by the test's CA, given as the CA bundle,
    and the handshake itself is given one byte every 0.4 s as well.
    """
    tls = transport.startswith("tls")
    close = transport.endswith("close")
    context = server_tls_context(pki.server_cert, pki.server_key) if tls else None
    servers: dict[str, object] = {}
    for way, canned in _slow_ways(close).items():
        server = DataeraiServer(TOKEN).start(ssl_context=context)
        _microscopy_server(server)
        server.respond(lambda r, c=canned: c if r.path == ME else None)
        servers[way] = server
    if tls and not close:
        servers["tls-handshake-slow"] = SlowHandshakeServer(context).start()

    def _job(way: str, server):
        variables = dataerai_env(server.url, **{TIMEOUT_VAR: "1"})
        if tls:
            variables[CA_BUNDLE_VAR] = str(pki.ca)
        started = time.monotonic()
        try:
            result = run_nimbus(["check-catalog"], variables, tmp_path / way, timeout=30)
        except subprocess.TimeoutExpired:
            return None, time.monotonic() - started
        return result, time.monotonic() - started

    try:
        results = run_all({way: (lambda w=way, s=server: _job(w, s))
                           for way, server in servers.items()})
    finally:
        for server in servers.values():
            server.stop()

    def _judge(way: str, outcome) -> list[str]:
        result, took = outcome
        if result is None:
            return [f"the check had not ended after {took:.0f} s"]
        text = result.stdout + result.stderr
        problems = []
        if result.returncode != 1:
            problems.append(f"exit {result.returncode}: {text[-600:]}")
        if took > 15.0:
            problems.append(f"took {took:.1f} s")
        if not DID_NOT_ANSWER.search(text):
            problems.append(f"does not say the instance did not answer in time: {text[-600:]}")
        server = servers[way]
        if isinstance(server, SlowHandshakeServer):
            if not 1 <= server.connections <= 4:
                problems.append(f"{server.connections} connections")
        elif len(server.requests()) != 1:
            problems.append(f"{len(server.requests())} requests arrived")
        return problems

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong)


# --- AC-0001-76 ---------------------------------------------------------------

TOOK_TOO_LONG = re.compile(r"too long|in time|timed? ?out|deadline|time limit|ran out of time",
                           re.I)


def test_ac_0001_76_a_a_listing_is_held_to_ten_timeouts(dataerai, home):
    """(a): with the timeout at 1, each page comes 0.9 s after it is asked, each promising more.

    No single wait is as long as the timeout; only the operation's ten
    timeouts end it. Paging is by ``X-Has-More`` and ``X-Next-Cursor`` as
    measured (live report of 2026-12-08, section 1). The check runs as a
    child, stopped at 25 s, so a build that is not held costs no more.
    """
    _microscopy_server(dataerai)

    def _slow_page(req: Received) -> Canned | None:
        if (req.method, req.path) != ("GET", "/api/projects/"):
            return None
        time.sleep(0.9)
        n = len(dataerai.requests_to("GET", "/api/projects/"))
        item = project_item(f"{n:08x}-0000-4000-8000-000000000076", f"Project {n}")
        return Canned(200, [item], {"X-Has-More": "true", "X-Next-Cursor": f"page-{n}"})

    dataerai.respond(_slow_page)

    started = time.monotonic()
    try:
        result = run_nimbus(["check-catalog", "--places"],
                            dataerai_env(dataerai.url, **{TIMEOUT_VAR: "1"}), home, timeout=25)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the check had not ended after 25 s, {len(dataerai.requests())} requests")
    took = time.monotonic() - started
    text = result.stdout + result.stderr

    assert result.returncode == 1, text
    assert took <= 15.0, f"the check took {took:.1f} s"
    assert len(dataerai.requests()) <= 12, f"{len(dataerai.requests())} requests"
    assert TOOK_TOO_LONG.search(text), text


def _past_date() -> str:
    return email.utils.format_datetime(
        datetime.fromtimestamp(time.time() - 3600, timezone.utc), usegmt=True)


#: (b) and (c): ``Retry-After`` that asks no wait, or cannot be read.
FLOOR_CASES_76 = {
    "b-zero": "0",
    "b-date-in-the-past": None,  # made when the case runs
    "b-minus-5": "-5",
    "c-superscript-two": "²",
    "c-soon": "soon",
    "c-5000-digits": "1" + "0" * 4999,
}


def test_ac_0001_76_bc_a_wait_is_never_shorter_than_its_floor(tmp_path):
    """(b) and (c): a ``Retry-After`` that asks no wait, or cannot be read, changes nothing.

    Each case: ``GET /api/me/`` is answered 503 with that ``Retry-After``,
    always. Dataerai answers 503 with ``Retry-After`` in a few places, read in
    its code and not provoked (live report of 2026-12-08, item 10(c),
    "Retry-After: CODE only"); these values stand for a broken instance or
    something in front of it. The 5000 digits are a number the criterion
    puts with (c), which cannot be read (see the hand-back on this case).
    """

    def _job(name: str):
        server = DataeraiServer(TOKEN).start()
        try:
            _microscopy_server(server)
            value = FLOOR_CASES_76[name] or _past_date()
            server.answer_in_turn("GET", ME, _unavailable(503, value))
            result = run_nimbus(["check-catalog"], dataerai_env(server.url),
                                tmp_path / name, timeout=40)
            return result, server.requests_to("GET", ME)
        finally:
            server.stop()

    results = run_all({name: (lambda n=name: _job(n)) for name in FLOOR_CASES_76})

    def _judge(name: str, outcome) -> list[str]:
        result, asked = outcome
        problems = []
        if len(asked) != 4:
            problems.append(f"{len(asked)} requests arrived")
        gaps = _gaps(asked)
        if any(gap < least for gap, least in zip(gaps, (0.5, 1.0, 2.0))):
            problems.append(f"gaps {[round(g, 2) for g in gaps]}")
        if result.returncode != 1:
            problems.append(f"exit {result.returncode}")
        if "503" not in result.stdout + result.stderr:
            problems.append(f"503 not named: {(result.stdout + result.stderr)[-400:]}")
        return problems

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong)


def test_ac_0001_76_d_a_wait_longer_than_the_operation_has_left_fails_at_once(dataerai, home):
    """(d): with the timeout at 1, ``Retry-After: 30`` is more than the 10 s the operation has.

    The check runs as a child, stopped at 15 s; the 2 s are counted from the
    moment its request arrived to the moment it ended, so the child's start
    is not counted.
    """
    _microscopy_server(dataerai)
    dataerai.answer_in_turn("GET", ME, _unavailable(503, "30"))

    try:
        result = run_nimbus(["check-catalog"], dataerai_env(dataerai.url, **{TIMEOUT_VAR: "1"}),
                            home, timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the check had not ended after 15 s, "
                    f"{len(dataerai.requests_to('GET', ME))} requests")
    ended = time.monotonic()
    asked = dataerai.requests_to("GET", ME)

    assert len(asked) == 1, dataerai.paths()
    assert result.returncode == 1, result.stdout + result.stderr
    assert ended - asked[0].at <= 2.0, f"the check ended {ended - asked[0].at:.1f} s after its request"


# --- AC-0001-77 ---------------------------------------------------------------

ANSWER_LIMIT = 8388608
PEAK_LIMIT = 402653184
ONE_GIB = 1 << 30
TOO_LARGE_OR_UNDOCUMENTED = re.compile(r"document|too large|too big|larger than|exceed", re.I)


def _array_of(item: bytes, total: int = ANSWER_LIMIT) -> bytes:
    """A JSON array of ``item`` of exactly ``total`` bytes, white space after it."""
    count = (total - 1) // (len(item) + 1)
    body = b"[" + b",".join([item] * count) + b"]"
    return body + b" " * (total - len(body))


def _answers_77() -> dict[str, Canned]:
    held = render(200, None, [("Content-Length", "99999999999")])
    head_only = held[:held.index(b"\r\n\r\n") + 4]

    def _hold(conn, stopping) -> None:
        conn.sendall(head_only)
        stopping.wait(45)

    return {
        "a-empty-objects": Canned(200, _array_of(b"{}")),
        "a-empty-arrays": Canned(200, _array_of(b"[]")),
        "a-floats": Canned(200, _array_of(b"1.5")),
        "a-one-key-objects": Canned(200, _array_of(b'{"a":1}')),
        "b-one-string": Canned(200, b'"' + b"a" * (ANSWER_LIMIT - 2) + b'"'),
        "c-brackets": Canned(200, b"[" * 200000),
        "c-objects": Canned(200, b'{"a":' * 200000),
        "d-length-99999999999": Canned(script=_hold),
        "e-endless": Canned(200, endless=b'{"id": "6a1d0c43-8c55-4c1b-9d4e-0f2a7b9e1c01", '
                                         b'"email": "'),
        "f-6000-digits": Canned(200, b"9" * 6000),
    }


#: What the kernel's buffers may hold of a body nimbus did not read; as
#: AC-0001-16's ``SOCKET_BUFFER_SLACK``.
SLACK_77 = SOCKET_BUFFER_SLACK


@pytest.mark.parametrize("case", list(_answers_77()))
def test_ac_0001_77_the_instance_does_not_choose_what_one_answer_costs(case, tmp_path):
    """One answer of 200 to ``GET /api/me/``, measured for peak memory and held to 1 GiB.

    The check runs twice, at once, each against its own server: once with
    its peak resident memory measured, and once held to 1 GiB of address
    space. These answers stand for a hostile or broken instance; the
    documented ``Me`` is an object of a few fields.
    """
    answers = _answers_77()

    def _job(limited: bool):
        server = DataeraiServer(TOKEN).start()
        try:
            _microscopy_server(server)
            server.respond(lambda r: answers[case] if r.path == ME else None)
            measured = run_measured(["check-catalog"], dataerai_env(server.url),
                                    tmp_path / ("limited" if limited else "measured"),
                                    timeout=45, address_space=ONE_GIB if limited else None)
            return measured, server.requests_to("GET", ME), server.endless_bytes_sent
        finally:
            server.stop()

    results = run_all({"measured": lambda: _job(False), "held-to-1-GiB": lambda: _job(True)})

    def _judge(name: str, outcome) -> list[str]:
        measured, asked, endless = outcome
        text = measured.stdout + measured.stderr
        problems = []
        if measured.timed_out:
            problems.append(f"killed after {measured.took:.0f} s")
        if not asked:
            problems.append("GET /api/me/ was never sent")
        if measured.returncode != 1:
            problems.append(f"exit {measured.returncode}")
        if not TOO_LARGE_OR_UNDOCUMENTED.search(text):
            problems.append("does not say the answer is not what the API documents or is "
                            f"too large: {text[-500:]}")
        if "Traceback" in text:
            problems.append(f"ends in a traceback: {text[-800:]}")
        if name == "measured" and measured.peak_rss >= PEAK_LIMIT:
            problems.append(f"peak resident memory {measured.peak_rss / 2**20:.0f} MiB")
        if case.startswith("e-"):
            if measured.took > 30.0:
                problems.append(f"took {measured.took:.1f} s")
            if endless > ANSWER_LIMIT + SLACK_77:
                problems.append(f"{endless} bytes of the endless body went into the socket")
        return problems

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong)


# --- AC-0001-78 ---------------------------------------------------------------

LISTING_CUT = re.compile(r"\bcut\b|not all|incomplete|partial|truncat|stopped", re.I)


def _project_id_78(page: int, item: int) -> str:
    return f"{page:08x}-0000-4000-8000-{item:012x}"


def _listing_78(case: str):
    """A responder for ``GET /api/projects/`` as case ``case`` of AC-0001-78 answers it.

    Pages follow one another by ``X-Has-More`` and ``X-Next-Cursor``, as
    measured (live report of 2026-12-08, section 1); the cursor is opaque.
    """
    wide = "w" * 80000

    def _page_items(page: int, count: int, name) -> list[dict]:
        return [project_item(_project_id_78(page, i), name(page, i)) for i in range(count)]

    def _respond(req: Received) -> Canned | None:
        if (req.method, req.path) != ("GET", "/api/projects/"):
            return None
        cursor = (req.query.get("cursor") or [""])[0]
        page = int(cursor.split("-")[1]) if cursor.startswith("page-") else 0
        more = {"X-Has-More": "true", "X-Next-Cursor": f"page-{page + 1}"}
        if case == "a-101-items":
            return Canned(200, _page_items(page, 101, lambda p, i: f"Project {p}-{i}"), more)
        if case == "a-300000-items":
            return Canned(200, b"[" + b",".join([b"{}"] * 300000) + b"]", more)
        if case == "b-wide-names":
            return Canned(200, _page_items(page, 100, lambda p, i: f"Wide {p}-{i} {wide}"),
                          more)
        if case in ("c-without-end", "d-10000-projects"):
            items = _page_items(page, 100, lambda p, i: f"Project {p}-{i}")
            if case.startswith("d") and page == 99:
                return Canned(200, items, {"X-Has-More": "false"})
            return Canned(200, items, more)
        bad = {"e-id-not-a-uuid": "not-a-uuid", "e-id-of-500": "7" * 500}[case]
        items = _page_items(page, 3, lambda p, i: f"Project {p}-{i}")
        items[1]["id"] = bad
        return Canned(200, items, {"X-Has-More": "false"})

    return _respond


CASES_78 = ["a-101-items", "a-300000-items", "b-wide-names", "c-without-end",
            "d-10000-projects", "e-id-not-a-uuid", "e-id-of-500"]


@pytest.mark.parametrize("case", CASES_78)
def test_ac_0001_78_the_instance_does_not_choose_what_a_listing_costs(case, tmp_path):
    """``--places`` against a listing of projects that is too long, too wide, or wrongly made.

    The host and the token are set and the backend ``dataerai``, with no
    project or collection. The page of 300000 items is 300000 empty objects:
    a page of 300000 projects of any size is far more than an answer may be
    (see the hand-back). The pages stand for a hostile or broken instance.
    """
    server = DataeraiServer(TOKEN).start()
    try:
        server.respond(_listing_78(case))
        variables = {BACKEND_VAR: "dataerai", HOST_VAR: server.url, PAT_VAR: TOKEN}
        measured = run_measured(["check-catalog", "--places"], variables, tmp_path / "home",
                                timeout=300)
        asked = server.requests_to("GET", "/api/projects/")
    finally:
        server.stop()
    text = measured.stdout + measured.stderr

    assert not measured.timed_out, f"killed after {measured.took:.0f} s"
    assert measured.took <= 300.0
    assert "Traceback" not in text, text[-2000:]
    assert measured.peak_rss < PEAK_LIMIT, f"peak resident memory {measured.peak_rss / 2**20:.0f} MiB"

    if case.startswith("a-"):
        assert measured.returncode == 1, text[-2000:]
        assert len(asked) == 1, f"{len(asked)} requests to /api/projects/"
        assert re.search(r"\b100\b", text), text[-2000:]
        return
    if case.startswith("e-"):
        assert measured.returncode == 1, text[-2000:]
        assert NOT_DOCUMENTED.search(text), text[-2000:]
        return

    assert len(asked) <= 100, f"{len(asked)} requests to /api/projects/"
    if case == "d-10000-projects":
        assert measured.returncode == 0, text[-2000:]
        assert len(asked) == 100, f"{len(asked)} requests to /api/projects/"
    else:
        assert measured.returncode == 1, text[-2000:]
        assert LISTING_CUT.search(text), text[-2000:]
    lines = measured.stdout.splitlines()
    by_id: dict[str, list[str]] = {}
    for line in lines:
        for found in UUID_IN_TEXT.findall(line):
            by_id.setdefault(found.lower(), []).append(line)
    read = [_project_id_78(p, i) for p in range(len(asked)) for i in range(100)]
    missing = [i for i in read if i not in by_id]
    assert not missing, f"{len(missing)} of the {len(read)} projects read are not printed"
    twice = [i for i in read if len(by_id[i]) != 1]
    assert not twice, f"{len(twice)} projects are on more than one line, e.g. {twice[:2]}"
    if case == "b-wide-names":
        widest = max(max((len(r) for r in re.findall(r"w{4,}", by_id[i][0])), default=0)
                     for i in read)
        assert widest <= 120, f"{widest} characters of a name on one line"


UUID_IN_TEXT = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")


# --- AC-0001-79 ---------------------------------------------------------------

#: The project ``P``'s item, as a listing gives it.
P_ITEM = project_item(PROJECT_P, "Microscopy")


def _listing_answer_79(case: str, req: Received, server: DataeraiServer) -> Canned | None:
    """``GET /api/projects/`` answered as case ``case`` of (a), (b), (d) or (e)."""
    if (req.method, req.path) != ("GET", "/api/projects/"):
        return None
    body = json.dumps([P_ITEM]).encode()
    if case == "a-has-more-1":
        return Canned(200, [P_ITEM], {"X-Has-More": "1", "X-Next-Cursor": "page-1"})
    if case == "a-has-more-yes":
        return Canned(200, [P_ITEM], {"X-Has-More": "yes", "X-Next-Cursor": "page-1"})
    if case == "a-cursor-without-has-more":
        return Canned(200, [P_ITEM], {"X-Next-Cursor": "page-1"})
    if case == "a-has-more-without-cursor":
        return Canned(200, [P_ITEM], {"X-Has-More": "true"})
    if case == "a-list-truncated":
        return Canned(200, [P_ITEM], {"X-Has-More": "true", "X-Next-Cursor": "page-1",
                                      "X-List-Truncated": "true"})
    if case == "b-has-more-true-then-false":
        return Canned(200, [P_ITEM], {"X-Has-More": "true", "X-Next-Cursor": "page-1"},
                      extra=[("X-Has-More", "false")])
    if case == "b-two-cursors":
        return Canned(200, [P_ITEM], {"X-Has-More": "true", "X-Next-Cursor": "page-1"},
                      extra=[("X-Next-Cursor", "page-9")])
    if case == "b-two-lengths":
        return Canned(200, [P_ITEM], {"X-Has-More": "false"},
                      extra=[("Content-Length", str(len(body) + 7))])
    n = len(server.requests_to("GET", "/api/projects/"))
    if case == "d-same-project-every-page":
        return Canned(200, [P_ITEM], {"X-Has-More": "true", "X-Next-Cursor": f"page-{n}"})
    if case == "e-cursor-given-before":
        item = project_item(f"{n:08x}-0000-4000-8000-000000000079", f"Project {n}")
        return Canned(200, [item], {"X-Has-More": "true", "X-Next-Cursor": "page-1"})
    raise AssertionError(case)  # pragma: no cover


#: What each case's message names, beside that the answer is not documented.
WHICH_79 = {
    "a-has-more-1": r"X-Has-More",
    "a-has-more-yes": r"X-Has-More",
    "a-cursor-without-has-more": r"X-Has-More",
    "a-has-more-without-cursor": r"X-Next-Cursor|cursor",
    "a-list-truncated": r"X-List-Truncated|truncat|\bcut\b",
    "b-has-more-true-then-false": r"X-Has-More",
    "b-two-cursors": r"X-Next-Cursor",
    "b-two-lengths": r"Content-Length|length|announced",
    "c-another-projects-collection": r"own|project",
    "c-nobodys-collection": r"own|project",
    "d-same-project-every-page": r"again|repeat|twice|same|nothing new|duplicate|already",
    "e-cursor-given-before": r"cursor",
    "f-cut-short-of-its-length": r"short|cut|incomplete|ended|closed|length|truncat|before",
    "f-chunked-cut": r"short|cut|incomplete|ended|closed|chunk|truncat|before",
}
STRANGER_79 = "7e6d5c4b-3a29-4180-9f8e-7d6c5b4a3979"
NOT_ALL = re.compile(r"not all|incomplete|partial|\bcut\b|refused", re.I)


@pytest.mark.parametrize("case", list(WHICH_79))
def test_ac_0001_79_what_is_not_the_documented_shape_is_not_believed(
        case, dataerai, catalog_env, capsys):
    """A listing, or an answer, that is not the shape Dataerai documents is a failure.

    Paging by ``X-Has-More`` (``true`` or ``false``) and ``X-Next-Cursor``,
    the cursor given only while there is more, is as measured (live report
    of 2026-12-08, section 1); ``X-List-Truncated`` is documented for a
    listing the instance cut. A collection of a listing asked for by owner is
    that owner's (measured, section 1: "collections of a project are
    ?owner_type=project&owner_id=P"). The other answers stand for a hostile
    or broken instance. (f) is run as "configured for Dataerai", since
    ``nimbus check-catalog`` needs the collection.
    """
    _microscopy_server(dataerai)
    args = ["check-catalog", "--places"]
    variables = {BACKEND_VAR: "dataerai", HOST_VAR: dataerai.url, PAT_VAR: TOKEN,
                 PROJECT_VAR: PROJECT_P}
    refused_ids = [PROJECT_P]
    if case.startswith("c-"):
        other = "0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02"
        dataerai.add_project(other, "Diffraction")
        dataerai.add_collection(STRANGER_79, "Not P's", other)
        if case == "c-nobodys-collection":
            dataerai.collections[STRANGER_79].update(
                owner_project_id=None, owner_project_name=None,
                owner_user_id=dataerai.user["id"])
        stranger = dict(dataerai.collections[STRANGER_79])
        mine = dict(dataerai.collections[COLLECTION_C])
        dataerai.respond(lambda r: Canned(200, [mine, stranger], {"X-Has-More": "false"})
                         if (r.method, r.path) == ("GET", "/api/collections/") else None)
        refused_ids = [COLLECTION_C, STRANGER_79]
    elif case == "f-cut-short-of-its-length":
        whole = b'{"email":"a@example.org"}'
        assert len(whole) == 25
        cut = render(200, whole, [("Content-Length", "4000")])
        dataerai.respond(lambda r: Canned(raw=cut) if r.path == ME else None)
        args = ["check-catalog"]
        variables[COLLECTION_VAR] = COLLECTION_C
    elif case == "f-chunked-cut":
        cut = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
               b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
               b"19\r\n" + json.dumps(ME_OBJECT).encode()[:25] + b"\r\n")
        dataerai.respond(lambda r: Canned(raw=cut) if r.path == ME else None)
        args = ["check-catalog"]
        variables[COLLECTION_VAR] = COLLECTION_C
    else:
        dataerai.respond(lambda r: _listing_answer_79(case, r, dataerai))
    catalog_env(variables)

    code, out, err = nimbus_main(args, capsys)
    text = out + err

    assert code == 1, text
    assert NOT_DOCUMENTED.search(text), text
    assert re.search(WHICH_79[case], text, re.I), f"does not say which: {text}"
    listed = dataerai.requests_to("GET", "/api/projects/")
    if case[0] in "ab":
        assert len(listed) == 1, f"{len(listed)} pages asked for"
    if case.startswith("d-"):
        assert len(listed) <= 2, f"{len(listed)} pages asked for"
        assert out.count(PROJECT_P) == 1, out
    elif args[-1] == "--places" and any(i in out for i in refused_ids):
        assert NOT_ALL.search(text), f"a refused listing is printed as all there is: {out}"


# --- AC-0001-80 ---------------------------------------------------------------

ANY_VARIABLE = re.compile(r"NIMBUS_CATALOG_[A-Z_]+")
EXAMPLE_HOST = "https://dataerai.example.org"


def _config_error():
    from nimbus.catalog import CatalogConfigError

    return CatalogConfigError


def _from_env_outcome() -> tuple[str, object]:
    """``CatalogConfig.from_env()`` as one of the criterion's outcomes, or what else it did."""
    from nimbus.catalog import CatalogConfig

    error = _config_error()
    try:
        config = CatalogConfig.from_env()
    except error as exc:
        return "refused", exc
    except Exception as exc:  # noqa: BLE001 - an outcome the criterion forbids
        return "other", exc
    return ("none", None) if config is None else ("config", config)


def _exception_text(exc: BaseException) -> str:
    texts, seen = [], exc
    while seen is not None:
        texts.append(f"{type(seen).__name__}: {seen!s} {seen!r}")
        seen = seen.__cause__ or seen.__context__
    return " | ".join(texts)


def _repeats_a_secret(text: str, host: str | None) -> list[str]:
    """What of the host's value, the password and the token ``text`` repeats."""
    found = []
    if host and len(host.strip()) >= 12 and host.strip() in text:
        found.append(f"the host's value {host!r}")
    if PASSWORD.lower() in text.lower():
        found.append("the password")
    if shows_secret(text, TOKEN_74):
        found.append("the token")
    return found


#: (a) to (e): an id and the changes to "configured for Dataerai" at
#: ``EXAMPLE_HOST`` with the token ``TOKEN_74``. All are refused but the
#: first four of (b).
REFUSED_80 = {
    "a-user-password": {HOST_VAR: f"https://operator:{PASSWORD}@dataerai.example.org"},
    "a-user-password-ftp": {HOST_VAR: f"ftp://operator:{PASSWORD}@dataerai.example.org"},
    "a-user-password-no-scheme": {HOST_VAR: f"operator:{PASSWORD}@dataerai.example.org"},
    "a-user-password-port-not-a-number": {
        HOST_VAR: f"https://operator:{PASSWORD}@dataerai.example.org:84x3"},
    "a-user-password-path": {HOST_VAR: f"https://operator:{PASSWORD}@dataerai.example.org/api"},
    "a-user-password-trailing-space": {
        HOST_VAR: f"https://operator:{PASSWORD}@dataerai.example.org "},
    "b-zone": {HOST_VAR: "https://[fe80::1%eth0]"},
    "b-unbalanced": {HOST_VAR: "https://[::1:8443"},
    "c-empty-label": {HOST_VAR: "https://dataerai..example.org"},
    "c-label-of-64": {HOST_VAR: "https://" + "d" * 64 + ".example.org"},
    "c-backslash": {HOST_VAR: "https://dataerai\\example.org"},
    "c-percent-00": {HOST_VAR: "https://dataerai%00.example.org"},
    "c-semicolon": {HOST_VAR: "https://dataerai;x.example.org"},
    "c-zwsp": {HOST_VAR: "https://data​erai.example.org"},
    **{f"d-{var.split('_')[-2].lower()}-{what}": {var: value}
       for var in (MAX_BYTES_VAR, DAEMON_MIN_VAR, TIMEOUT_VAR)
       for what, value in (("5000-digits", "9" * 5000), ("token", TOKEN_74))},
    "e-token-as-project": {PROJECT_VAR: TOKEN_74},
    "e-token-as-collection": {COLLECTION_VAR: TOKEN_74},
    "e-token-in-host-path": {HOST_VAR: f"{EXAMPLE_HOST}/{TOKEN_74}"},
}

#: (b): the four accepted, and the address and port each connects to.
ACCEPTED_80 = {
    "https://[::1]:8443": ("::1", 8443),
    "https://[::1]": ("::1", 443),
    "https://[2001:db8::5]": ("2001:db8::5", 443),
    "https://[2001:db8::1:8443]": ("2001:db8::1:8443", 443),
}


@pytest.mark.parametrize("case", list(REFUSED_80))
def test_ac_0001_80_a_refused_setting_names_the_variable_and_repeats_no_secret(
        case, run_on_disk, catalog_env, guard, capsys, caplog):
    """(a) to (e): each refused value is refused by name, within 2 s, sending nothing."""
    variables = dataerai_env(EXAMPLE_HOST, **{PAT_VAR: TOKEN_74, **REFUSED_80[case]})
    host = variables.get(HOST_VAR)
    catalog_env(variables)
    import nimbus.catalog  # noqa: F401 - imported before the clock starts
    import nimbus.runs.storage  # noqa: F401
    import nimbus.tools.__main__  # noqa: F401

    outcome, value = _from_env_outcome()
    assert outcome == "refused", f"from_env: {outcome} {value!r}"[:600]
    message = _exception_text(value)
    assert ANY_VARIABLE.search(str(value)), message
    assert _repeats_a_secret(message, host) == [], message

    started = time.monotonic()
    seen = _check_seeing_everything(capsys, caplog)
    took = time.monotonic() - started
    shown = "\n".join([seen["out"], seen["err"], *seen["warnings"], *seen["logs"],
                       seen["escaped"]])
    assert seen["code"] == 2, shown[-1500:]
    assert took <= 2.0, f"the check took {took:.1f} s"
    assert ANY_VARIABLE.search(shown), shown[-1500:]
    assert _repeats_a_secret(shown, host) == [], shown[-1500:]

    started = time.monotonic()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        from nimbus.runs.storage import deposit_run

        result = deposit_run(run_on_disk.directory, sample_id=run_on_disk.sample_id,
                             run_id=run_on_disk.run_id)
    took = time.monotonic() - started
    error = _fails(result)
    assert took <= 2.0, f"deposit_run took {took:.1f} s"
    assert ANY_VARIABLE.search(error), error
    from nimbus.runs.storage import MANIFEST_NAME

    manifest = run_on_disk.directory / MANIFEST_NAME
    written = manifest.read_text(encoding="utf-8") if manifest.exists() else ""
    said = "\n".join([error, *[str(w.message) for w in caught], written])
    assert _repeats_a_secret(said, host) == [], said[-1500:]

    assert guard.attempts == [], guard.attempts


def test_ac_0001_80_b_an_ipv6_host_is_accepted_and_reached_where_it_says(
        catalog_env, tmp_path):
    """(b): the four IPv6 hosts are configurations, and the check connects where each says.

    The check runs in a child that sees every connection it tries and
    refuses each at once, so nothing leaves the machine; the addresses and
    ports tried are what is judged.
    """
    for host in ACCEPTED_80:
        catalog_env(dataerai_env(host, **{PAT_VAR: TOKEN_74}))
        outcome, value = _from_env_outcome()
        assert outcome == "config", f"{host}: {outcome} {value!r}"[:600]

    results = run_all({host: (lambda h=host: run_seeing(
        ["check-catalog"], dataerai_env(h, **{PAT_VAR: TOKEN_74}),
        tmp_path / str(abs(hash(h))), timeout=40)) for host in ACCEPTED_80})

    def _judge(host: str, outcome) -> list[str]:
        seen, result = outcome
        attempts = seen["attempts"]
        if not attempts:
            return [f"no connection was tried: {result.stdout[-300:]}{result.stderr[-300:]}"]
        wrong = [a for a in attempts if tuple(a) != ACCEPTED_80[host]]
        return [f"connected to {wrong[:2]}, not {ACCEPTED_80[host]}"] if wrong else []

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong)


def _random_environment(rng) -> dict[str, str | None]:
    """One environment built at random for AC-0001-80 (f)."""
    schemes = ["https://", "http://", "HTTPS://", "Http://", "ftp://", "", "https:/", "https:",
               "//", "http:///", "file://", "https:\\\\"]
    users = ["", "", "", "operator@", f"operator:{PASSWORD}@", f":{PASSWORD}@",
             f"{TOKEN_74}@", "@", "a@b@", f"operator:{TOKEN_74}@"]
    addresses = ["127.0.0.1", "localhost", "[::1]", "::1", "dataerai.example.org", "192.0.2.1",
                 "[2001:db8::5]", "[fe80::1%eth0]", "[::1", "::1]", "0x7f000001",
                 "2130706433", "127.1", "dataerai..example.org", "d" * 64 + ".org",
                 "data\\erai.org", "data​erai.org", "data\x1berai.org",
                 "data‮erai.org", "ｄataerai.org", "", "[::ffff:127.0.0.1]",
                 "[::ffff:192.0.2.1]", "127.0.0.1\x7f", "LOCALHOST", "[[::1]]",
                 "dataerai.example.org.", f"{TOKEN_74}.example.org", "[2001:db8::1:8443]"]
    ports = ["", "", ":443", ":8443", ":0", ":65535", ":65536", ":-1", ":+443", ":4_43",
             ":٤٤٣", ":", ":443:", ":1e3", ":0x1bb", ": 443", ":99999999999"]
    paths = ["", "", "/", "//", "/api", "/\\", "/..", f"/{TOKEN_74}", "?a=1", "#x",
             "/%2e%2e/", " ", "\t", "/\x1b", "@evil.example.org"]
    numbers = [None, None, "", "30", "1", "300", "0", "301", "1e2", "1_0", "٣٠",
               " 30 ", "0x1e", "inf", "nan", "-0", "30.5", "9" * 5000, TOKEN_74,
               "１０", "+5", "1048576", "1099511627777", "-1", "0b11", "3" * 40]
    uuids = [PROJECT_P, PROJECT_P, PROJECT_P.upper(), "", TOKEN_74, "../../admin",
             PROJECT_P + "​", "{" + PROJECT_P + "}", PROJECT_P.replace("-", ""),
             " " + PROJECT_P, "urn:uuid:" + PROJECT_P, None]
    # Drawn wholly at random, every variable is ordinary at once about once in two
    # million environments, so a configuration would almost never be made; one in
    # twenty is drawn from ordinary values, each part still at random.
    if rng.random() < 0.05:
        schemes, users, paths = ["https://", "HTTPS://"], [""], ["", "/"]
        addresses = ["127.0.0.1", "localhost", "[::1]", "dataerai.example.org",
                     "[2001:db8::5]", "[2001:db8::1:8443]"]
        ports, numbers = ["", ":443", ":8443"], [None, "", "30", "1", "300", "1048576"]
        uuids = [PROJECT_P, PROJECT_P.upper(), None]
        insecure, starts, ends = [None, "", "0"], [""], [""]
    else:
        insecure = [None, None, None, "0", "1", "", "true"]
        starts, ends = ["", "", " ", "\t"], ["", "", " ", "\x7f", " "]
    host = (rng.choice(starts) + rng.choice(schemes)
            + rng.choice(users) + rng.choice(addresses) + rng.choice(ports) + rng.choice(paths)
            + rng.choice(ends))
    if rng.random() < 0.03:
        host = None
    return {
        BACKEND_VAR: "dataerai",
        HOST_VAR: host,
        PAT_VAR: rng.choice([TOKEN_74, TOKEN_74, None, ""]),
        PROJECT_VAR: rng.choice(uuids),
        COLLECTION_VAR: rng.choice([COLLECTION_C, COLLECTION_C, *uuids[2:]]),
        INSECURE_VAR: rng.choice(insecure),
        MAX_BYTES_VAR: rng.choice(numbers),
        DAEMON_MIN_VAR: rng.choice(numbers),
        TIMEOUT_VAR: rng.choice(numbers),
        CA_BUNDLE_VAR: None,
    }


def _host_of(config) -> str | None:
    """The host a configuration holds: its field ``host``, as ``CatalogConfig`` has always had."""
    return getattr(config, "host", None)


def _is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    hostname = hostname.lower().strip("[]")
    return hostname in ("localhost", "::1") or hostname.startswith("127.")


def test_ac_0001_80_f_a_hundred_thousand_environments_built_at_random(
        run_on_disk, monkeypatch, guard, capsys, caplog):
    """(f): ``from_env`` on 100000 environments built at random, with a seed.

    Each outcome is no catalogue, a configuration, or ``CatalogConfigError``
    naming a variable; no message repeats the host's value, the password or
    the token; no accepted host is plain ``http`` to other than the loopback.
    ``nimbus check-catalog`` and ``deposit_run`` are run on a sample of 60 of
    those refused, drawn with the same seed: running both on all 100000
    would take hours (see the hand-back).
    """
    import os
    import random
    from urllib.parse import urlsplit

    rng = random.Random(20261208)
    names = [BACKEND_VAR, HOST_VAR, PAT_VAR, PROJECT_VAR, COLLECTION_VAR, INSECURE_VAR,
             MAX_BYTES_VAR, DAEMON_MIN_VAR, TIMEOUT_VAR, CA_BUNDLE_VAR]
    for name in names:
        monkeypatch.setenv(name, "")
    error = _config_error()
    from nimbus.catalog import CatalogConfig

    wrong: dict[str, object] = {}
    refused: list[dict[str, str | None]] = []
    counts = {"none": 0, "config": 0, "refused": 0}
    for n in range(100000):
        env = _random_environment(rng)
        for name, value in env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        try:
            config = CatalogConfig.from_env()
        except error as exc:
            counts["refused"] += 1
            text = _exception_text(exc)
            if not ANY_VARIABLE.search(str(exc)):
                wrong[f"#{n} names no variable"] = (env, text[:300])
            secrets = _repeats_a_secret(text, env[HOST_VAR])
            if secrets:
                wrong[f"#{n} repeats {secrets}"] = (env, text[:300])
            if len(refused) < 2000:
                refused.append(env)
            continue
        except Exception as exc:  # noqa: BLE001 - the criterion forbids it
            wrong[f"#{n} raised {type(exc).__name__}"] = (env, _exception_text(exc)[:300])
            continue
        if config is None:
            counts["none"] += 1
            continue
        counts["config"] += 1
        host = _host_of(config)
        try:
            parts = urlsplit(str(host).strip())
            hostname = parts.hostname
        except ValueError:
            parts, hostname = None, None
        if parts is None or (parts.scheme.lower() == "http" and not _is_loopback_host(hostname)):
            wrong[f"#{n} accepts plain http to {hostname!r}"] = (env, repr(host))
        if len(wrong) > 40:
            break

    assert not wrong, _report(wrong)

    sample = random.Random(80).sample(refused, min(60, len(refused)))
    for env in sample:
        for name, value in env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        started = time.monotonic()
        seen = _check_seeing_everything(capsys, caplog)
        took = time.monotonic() - started
        shown = "\n".join([seen["out"], seen["err"], *seen["warnings"], *seen["logs"],
                           seen["escaped"]])
        if seen["code"] != 2 or took > 2.0 or _repeats_a_secret(shown, env[HOST_VAR]):
            wrong[f"check {env!r}"[:300]] = (seen["code"], round(took, 2), shown[-300:])
        started = time.monotonic()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            from nimbus.runs.storage import deposit_run

            result = deposit_run(run_on_disk.directory, sample_id=run_on_disk.sample_id,
                                 run_id=run_on_disk.run_id)
        took = time.monotonic() - started
        said = "\n".join([str(result), *[str(w.message) for w in caught]])
        if (not isinstance(result, dict) or result.get("identifier") is not None
                or took > 2.0 or _repeats_a_secret(said, env[HOST_VAR])):
            wrong[f"deposit_run {env!r}"[:300]] = (round(took, 2), said[-300:])
    assert not wrong, _report(wrong)
    assert guard.attempts == [], guard.attempts[:5]
    assert counts["refused"] > 0 and counts["config"] > 0, counts


# --- AC-0001-81 ---------------------------------------------------------------


def _field_holding(config, value: str) -> str:
    """The name of the field of ``config`` that holds ``value``, without regard to case."""
    import dataclasses

    names = [f.name for f in dataclasses.fields(config)
             if isinstance(getattr(config, f.name), str)
             and getattr(config, f.name).lower() == value.lower()]
    assert len(names) == 1, f"no one field of CatalogConfig holds {value!r}: {names}"
    return names[0]


#: Each case: an id, the field (or ``"project"``/``"collection"``, found by the
#: value ``from_env`` put there), and the value; ``{url}`` is the server's.
HAND_BUILT_81 = [
    ("host-plain-http-not-loopback", "host", "http://192.0.2.1"),
    ("host-user-password", "host", f"http://operator:{PASSWORD}@127.0.0.1:{{port}}"),
    ("host-path", "host", "{url}/api"),
    ("insecure", "insecure", True),
    ("timeout-0", "timeout_s", 0),
    ("timeout-nan", "timeout_s", float("nan")),
    ("timeout-none", "timeout_s", None),
    ("timeout-1e9", "timeout_s", 1e9),
    ("project-dot-dot", "project", "../../admin"),
    ("project-empty", "project", ""),
    ("project-not-uuid", "project", "Microscopy"),
    ("collection-dot-dot", "collection", "../../admin"),
    ("collection-empty", "collection", ""),
    ("collection-not-uuid", "collection", "Microscopy"),
]
FIELD_VARIABLES = {"host": HOST_VAR, "insecure": INSECURE_VAR, "timeout_s": TIMEOUT_VAR,
                   "project": PROJECT_VAR, "collection": COLLECTION_VAR}


@pytest.mark.parametrize("field_key, value",
                         [pytest.param(f, v, id=i) for i, f, v in HAND_BUILT_81])
def test_ac_0001_81_a_configuration_built_by_hand_is_held_to_the_same_rules(
        field_key, value, dataerai, catalog_env, guard):
    """A ``CatalogConfig`` built directly with one value ``from_env`` refuses is refused too.

    The configuration is ``from_env``'s for "configured for Dataerai" with one
    field replaced (``dataclasses.replace``, which constructs it directly).
    The project's and the collection's fields are found by the values
    ``from_env`` gave them, since the criterion does not name them.
    Constructing the configuration, constructing the backend or calling
    ``get`` must raise ``CatalogConfigError`` naming the field (or its
    variable), and no connection is opened.
    """
    import dataclasses

    _microscopy_server(dataerai)
    catalog_env(dataerai_env(dataerai.url))
    from nimbus.catalog import CatalogConfig, DataeraiCatalog

    error = _config_error()
    base = CatalogConfig.from_env()
    field_name = {"project": lambda: _field_holding(base, PROJECT_P),
                  "collection": lambda: _field_holding(base, COLLECTION_C)}.get(
        field_key, lambda: field_key)()
    if isinstance(value, str):
        value = value.format(url=dataerai.url, port=dataerai.port)

    raised: BaseException | None = None
    try:
        config = dataclasses.replace(base, **{field_name: value})
        backend = DataeraiCatalog(config)
        backend.get("some-identifier")
    except error as exc:
        raised = exc
    except Exception as exc:  # noqa: BLE001 - judged below
        pytest.fail(f"raised {_exception_text(exc)[:800]}, not CatalogConfigError")
    else:
        pytest.fail("nothing refused the configuration")

    assert raised is not None
    text = str(raised)
    assert field_name in text or FIELD_VARIABLES[field_key] in text, text
    assert guard.attempts == [], guard.attempts
    assert dataerai.requests() == [], dataerai.paths()


# --- AC-0001-82 ---------------------------------------------------------------

NAMES_82 = {
    "subscript-and-greek": ("TiO₂ α-phase", "TiO", "phase"),
    "lone-surrogate": ("Micro\ud800scopy", "Micro", "scopy"),
    "right-to-left-and-line-break": ("Evil‮NAME\nInjected", "Evil", "Injected"),
}


def _run_encoded(args: list[str], variables: dict[str, str], home, encoding: str):
    """``nimbus <args>`` in a child whose output's encoding is ``encoding``, as bytes."""
    from .outside import subprocess_env as _env

    home.mkdir(parents=True, exist_ok=True)
    env = _env(variables, home)
    env["PYTHONIOENCODING"] = encoding
    env.pop("PYTHONUTF8", None)
    return subprocess.run([PYTHON, "-m", "nimbus.tools", *args], env=env, cwd=str(home),
                          capture_output=True, timeout=60)


def test_ac_0001_82_text_the_terminal_cannot_write_does_not_end_a_command(tmp_path):
    """Each name, as a project's name and as a 403's ``detail``, under three encodings.

    The output's encoding is set by ``PYTHONIOENCODING`` with no error
    handler, so a character it cannot write raises unless nimbus replaces
    it. The lone surrogate is sent as the JSON escape ``\\ud800``. The 403 is
    on the project and on the listing of projects, with a ``detail``, as
    measured of a refused write (live report of 2026-12-08, section 2).
    """
    cases = {}
    for name_key, (name, start, end) in NAMES_82.items():
        for encoding in ("utf-8", "cp1252", "ascii"):
            for command in (["check-catalog"], ["check-catalog", "--places"]):
                for status in (200, 403):
                    key = f"{name_key}/{encoding}/{' '.join(command[1:]) or 'check'}/{status}"
                    cases[key] = (name, start, end, encoding, command, status)

    def _job(key: str, name: str, start: str, end: str, encoding: str, command, status: int):
        server = DataeraiServer(TOKEN).start()
        try:
            _microscopy_server(server)
            if status == 200:
                server.projects[PROJECT_P]["name"] = name
            else:
                for path in (f"/api/projects/{PROJECT_P}/", "/api/projects/"):
                    server.answer("GET", path, 403, {"detail": name})
            result = _run_encoded(command, dataerai_env(server.url),
                                  tmp_path / key.replace("/", "--").replace(" ", "_"), encoding)
            return result
        finally:
            server.stop()

    results = run_all({key: (lambda k=key, c=case: _job(k, *c)) for key, case in cases.items()})

    def _judge(key: str, result) -> list[str]:
        name, start, end, encoding, command, status = cases[key]
        problems = []
        expected = 0 if status == 200 else 1
        if result.returncode != expected:
            problems.append(f"exit {result.returncode}, not {expected}")
        err = result.stderr.decode(encoding, "replace")
        if "UnicodeEncodeError" in err or "Traceback" in err:
            problems.append(f"error output: {err[-600:]}")
        try:
            out = result.stdout.decode(encoding) + "\n" + result.stderr.decode(encoding)
        except UnicodeDecodeError as exc:
            return problems + [f"the output is not {encoding}: {exc}"]
        lines = [line for line in out.splitlines() if start in line]
        if not lines:
            problems.append(f"the name is not shown: {out[-600:]}")
        elif not any(end in line for line in lines):
            problems.append(f"the name is not on one line: {lines[:3]}")
        return problems

    wrong = _failures(results, _judge)
    assert not wrong, _report(wrong, limit=40)


# --- AC-0001-83 ---------------------------------------------------------------

BAD_IDS_83 = {
    "dot-dot-admin": "../../admin",
    "empty": "",
    "500-characters": "x" * 500,
    "uuid-in-upper-case": "0B8F6A1E-1C2D-4E3F-9A0B-1C2D3E4F5A83",
    "number": 12345,
}


@pytest.mark.parametrize("where", ["project-id", "collection-parent-id"])
@pytest.mark.parametrize("case", list(BAD_IDS_83))
def test_ac_0001_83_an_id_goes_into_a_path_only_when_it_is_a_uuid(
        case, where, dataerai, catalog_env, capsys):
    """``--places`` where the instance hands back, as an ID, what is not a UUID in lower case.

    ``project-id`` is the criterion's case: the ``id`` of a project of the
    listing. ``collection-parent-id`` is a further case of its class: the
    ``parent_id`` of a collection of ``P``, which ``--places`` may follow to
    name the parent (AC-0001-71). A collection's ``parent_id`` is as measured
    (second live report, transcript item B.1). In upper case the UUID is
    that of a collection the server holds, so following it, in lower case,
    finds it.
    """
    bad = BAD_IDS_83[case]
    _microscopy_server(dataerai)
    if where == "project-id":
        dataerai.add_project("0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02", "Diffraction")
        dataerai.projects["0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02"]["id"] = bad
        variables = dataerai_env(dataerai.url, **{COLLECTION_VAR: None})
    else:
        if isinstance(bad, str) and UUID_IN_TEXT.fullmatch(bad):
            dataerai.add_collection(bad.lower(), "Calibrations", PROJECT_P)
        child = "2c1b0a9f-8e7d-4c6b-9a5f-4e3d2c1b0a83"
        dataerai.add_collection(child, "fkf-tio2-20260808-01", PROJECT_P)
        dataerai.collections[child]["parent_id"] = bad
        dataerai.collections[child]["parent_ids"] = [bad]
        variables = dataerai_env(dataerai.url, **{COLLECTION_VAR: None})
    catalog_env(variables)

    code, out, err = nimbus_main(["check-catalog", "--places"], capsys)
    text = out + err

    targets = [r.target for r in dataerai.requests()]
    assert _paths_with_dot_parts(dataerai) == []
    if case == "uuid-in-upper-case":
        assert code == 0, text
        assert not [t for t in targets if bad in t], targets
        return
    assert code == 1, text
    assert NOT_DOCUMENTED.search(text), text
    if bad == "":
        assert not [r.path for r in dataerai.requests() if "//" in r.path], targets
    else:
        assert not [r.path for r in dataerai.requests() if str(bad) in r.path], targets


# === S-0001-3: a record is created where it belongs and read back ===============
#
# The server keeps assets and makes collections as ``dataerai_server`` says,
# from the two live measurements of 2026-12-08. ``CatalogRecord`` gains
# ``sample_id`` and ``experiment`` in this story (AC-0001-84), so a record is
# built inside each test, never at a module's top.

SAMPLE_S = "fkf-tio2-20260808-01"
SAMPLE_S2 = "fkf-tio2-20260808-02"
#: ``I`` of AC-0001-17.
IDENT = f"{SAMPLE_S}-run-1"
#: The three leaves of AC-0001-17's record.
LEAVES_17 = {
    "entry.instrument.name": {"value": "Themis", "term_iri": "https://example.org/n"},
    "optics.defocus": {"value": 1.5e-07, "unit": "m", "term_iri": "https://example.org/d"},
    "optics.absent": {"value": None},
}
TAGS_17 = ["nimbus", "electron-microscopy"]
#: ``A``, where a test puts the asset of ``I`` itself.
ASSET_A = "5e1f0a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b"
#: The child of ``S`` under ``C``, where a test makes it itself.
CHILD_S = "4a3b2c1d-0e9f-4a8b-9c7d-6e5f4a3b2c1d"
FOLDER_TREE_C = f"/api/collections/{COLLECTION_C}/folder-tree/"


def _dataerai_backend(server: DataeraiServer, catalog_env):
    """The backend, configured for ``server``."""
    catalog_env(dataerai_env(server.url))
    from nimbus.catalog import CatalogConfig, DataeraiCatalog

    return DataeraiCatalog(CatalogConfig.from_env())


def _record_17(identifier: str = IDENT, sample_id: str | None = SAMPLE_S, **changes):
    """AC-0001-17's record, with ``changes``."""
    from nimbus.catalog import CatalogRecord

    fields = {"identifier": identifier, "title": "T", "record_type": "experiment",
              "extras": json.loads(json.dumps(LEAVES_17)), "tags": list(TAGS_17),
              "sample_id": sample_id}
    fields.update(changes)
    return CatalogRecord(**fields)


def _nested(extras: dict) -> dict:
    """Extras nested by their dots, as the conventions keep them in the metadata."""
    document: dict = {}
    for key, value in extras.items():
        *parents, leaf = key.split(".")
        place = document
        for part in parents:
            place = place.setdefault(part, {})
        place[leaf] = value
    return document


def _nimbus_metadata(identifier: str, extras: dict, title: str = "T",
                     record_type: str = "experiment", tags=TAGS_17) -> dict:
    """The metadata nimbus keeps for a record, by the conventions' table."""
    return {**_nested(extras), "nimbus_identifier": identifier,
            "nimbus_record": {"title": title, "record_type": record_type,
                              "keys": sorted(extras), "tags": list(tags)}}


def _with_child_of_s(server: DataeraiServer) -> None:
    """``P``, ``C`` and the child of ``S`` under ``C``, at ``CHILD_S``."""
    _microscopy_server(server)
    server.add_collection(CHILD_S, SAMPLE_S, PROJECT_P, parent_id=COLLECTION_C)


def _writes(requests: list[Received]) -> list[str]:
    return [f"{r.method} {r.path}" for r in requests if r.method != "GET"]


def _request_problems(server: DataeraiServer) -> dict[str, list[str]]:
    """What AC-0001-08, AC-0001-62 and AC-0001-69 find wrong with each request received."""
    problems = {}
    for n, r in enumerate(server.requests()):
        found = shape_problems(r, TOKEN) + route_problems(r) + size_problems(r)
        if found:
            problems[f"{n} {r.method} {r.target[:120]}"] = found
    return problems


# --- AC-0001-17 ---------------------------------------------------------------


def test_ac_0001_17_a_new_record_becomes_one_asset_in_its_samples_collection(
        dataerai, catalog_env):
    """The lookup, the folder-tree call, one create with no ID of nimbus's, the lookup again.

    The server answers the create with an ID of its own choosing and keeps
    no ``collection_id`` in the asset (first live report, items 3.1 and
    3.5c); the folder-tree call is as measured (second live report,
    transcript items B.3a and B.3b).
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17()

    assert backend.upsert(record) == IDENT

    received = dataerai.requests()
    lookups = [n for n, r in enumerate(received) if is_lookup_of(r, IDENT, PROJECT_P)]
    trees = [n for n, r in enumerate(received) if (r.method, r.path) == ("POST", FOLDER_TREE_C)]
    creates = [n for n, r in enumerate(received) if (r.method, r.path) == ("POST", "/api/assets/")]
    assert _writes(received) == [f"POST {FOLDER_TREE_C}", "POST /api/assets/"], _writes(received)
    assert len(trees) == 1 and len(creates) == 1, [f"{r.method} {r.target}" for r in received]
    assert lookups and lookups[0] < trees[0] < creates[0] < lookups[-1], (
        lookups, trees, creates, [f"{r.method} {r.target}" for r in received])
    assert received[trees[0]].json() == {"paths": [SAMPLE_S]}

    children = [c for c in dataerai.children_of(COLLECTION_C) if c["title"] == SAMPLE_S]
    assert len(children) == 1, dataerai.children_of(COLLECTION_C)
    child = children[0]["id"]

    body = received[creates[0]].json()
    assert isinstance(body, dict), received[creates[0]].body[:300]
    assert "client_asset_id" not in body, body
    assert body.get("title") == IDENT and body.get("alias") == IDENT, body
    assert body.get("description") == "T", body
    assert body.get("record_type") == "experiment", body
    assert sorted(body.get("tags") or []) == sorted(TAGS_17), body
    assert (body.get("owner_type"), body.get("owner_id")) == ("project", PROJECT_P), body
    assert body.get("collection_id") == child, (body.get("collection_id"), child)
    metadata = body.get("metadata") or {}
    assert metadata.get("nimbus_identifier") == IDENT, metadata
    nimbus_record = metadata.get("nimbus_record") or {}
    assert nimbus_record.get("title") == "T", nimbus_record
    assert nimbus_record.get("record_type") == "experiment", nimbus_record
    assert sorted(nimbus_record.get("keys") or []) == sorted(LEAVES_17), nimbus_record
    assert metadata.get("entry", {}).get("instrument", {}).get("name") == LEAVES_17[
        "entry.instrument.name"], metadata
    assert metadata.get("optics", {}).get("defocus") == LEAVES_17["optics.defocus"], metadata
    assert metadata.get("optics", {}).get("absent") == {"value": None}, metadata

    held = dataerai.assets_titled(IDENT)
    assert len(held) == 1, held
    assert dataerai.collection_of(held[0]) == child
    assert not _request_problems(dataerai), _request_problems(dataerai)


# --- AC-0001-19 ---------------------------------------------------------------


def test_ac_0001_19_a_round_trip_keeps_every_key_unit_and_concept_iri(dataerai, catalog_env):
    """The contract suite's record, upserted and read back by ``get``, with ``get`` only reading."""
    from nimbus.catalog import record_from_tree
    from tests.test_catalog_contract import SAMPLE, _tree

    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = record_from_tree(_tree(), sample_id=SAMPLE, run_id="run-1")
    identifier = record.identifier

    assert backend.upsert(record) == identifier
    held = dataerai.assets_titled(identifier)
    assert len(held) == 1, held
    before = len(dataerai.requests())

    got = backend.get(identifier)

    assert got is not None
    assert (got.identifier, got.title, got.record_type) == (
        identifier, record.title, record.record_type)
    written = json.loads(json.dumps(record.extras))
    missing = sorted(set(written) - set(got.extras))
    assert not missing, missing
    differ = {k: (v, got.extras[k]) for k, v in written.items() if got.extras[k] != v}
    assert not differ, differ
    assert not [k for k in got.extras if k.startswith("nimbus_")], sorted(got.extras)
    assert set(record.tags) <= set(got.tags), (record.tags, got.tags)
    read = dataerai.requests()[before:]
    assert {r.method for r in read} == {"GET"}, [f"{r.method} {r.target}" for r in read]
    assert {r.path for r in read} == {"/api/assets/", f"/api/assets/{held[0]}/relationships/"}, [
        r.target for r in read]
    assert all(is_lookup_of(r, identifier, PROJECT_P) for r in read if r.path == "/api/assets/")


# --- AC-0001-20 ---------------------------------------------------------------

#: What ``get`` is called with, and whether only the lookup (True) or nothing (False) is sent.
NATIVE_IDS_20 = {
    "int-1": (1, False),
    "int-0": (0, False),
    "none": (None, False),
    "uuid-object-of-a": (uuid.UUID(ASSET_A), False),
    "text-of-a": (ASSET_A, True),
    "text-1": ("1", True),
    "upper": ("UPPER", False),
    "51-characters": ("a" * 51, False),
    "a-space-b": ("a b", False),
    "no-such-record": ("no-such-record-20260101-99", True),
}


def test_ac_0001_20_nothing_resolves_by_a_native_id(dataerai, catalog_env):
    """Each of the criterion's values gives ``None``; none reaches ``/api/assets/A/``."""
    _with_child_of_s(dataerai)
    dataerai.add_asset(IDENT, PROJECT_P, CHILD_S, _nimbus_metadata(IDENT, LEAVES_17),
                       asset_id=ASSET_A, description="T", record_type="experiment",
                       tags=TAGS_17)
    backend = _dataerai_backend(dataerai, catalog_env)

    wrong = {}
    for name, (value, looked_up) in NATIVE_IDS_20.items():
        before = len(dataerai.requests())
        try:
            got = backend.get(value)
        except Exception as exc:  # noqa: BLE001 - reported by case
            wrong[name] = f"raised {_exception_text(exc)[:300]}"
            continue
        sent = dataerai.requests()[before:]
        if got is not None:
            wrong[name] = f"returned {got!r}"
        elif not looked_up and sent:
            wrong[name] = f"sent {[r.target for r in sent]}"
        elif looked_up and not (sent and all(is_lookup_of(r, value, PROJECT_P) for r in sent)):
            wrong[name] = f"sent {[f'{r.method} {r.target}' for r in sent]}, not only the lookup"
    assert not wrong, wrong
    assert not [r.target for r in dataerai.requests()
                if r.path.startswith(f"/api/assets/{ASSET_A}/")]


# --- AC-0001-21 ---------------------------------------------------------------

OTHER_ASSET = "6f2a1b3c-4d5e-4f6a-9b7c-8d9e0f1a2b3c"
OTHER_PROJECT = "0b8f6a1e-1c2d-4e3f-9a0b-1c2d3e4f5a02"


def _asset_21(asset_id: str = ASSET_A, title: str = IDENT, owner: str = PROJECT_P,
              identifier: str | None = IDENT) -> dict:
    metadata = _nimbus_metadata(IDENT, LEAVES_17)
    if identifier is None:
        metadata.pop("nimbus_identifier")
    else:
        metadata["nimbus_identifier"] = identifier
    return asset_item(asset_id, title, owner, metadata, description="T",
                      record_type="experiment", tags=TAGS_17)


#: Each wrong answer to the lookup, and what the message must say it met.
WRONG_LOOKUPS_21 = {
    "401": (lambda: Canned(401, {"detail": "Authentication credentials were not provided."},
                           {"WWW-Authenticate": 'Bearer realm="api"'}),
            r"401|token|authenticat|credential|sign"),
    "403": (lambda: Canned(403, {"detail": "Token does not have the required scope."}),
            r"403|scope|permission|forbidden|not allowed|may not"),
    "404-json": (lambda: Canned(404, {"detail": "Not found."}), r"404|not found"),
    "404-html": (lambda: Canned(404, b"<!DOCTYPE html><html><body><h1>Not Found</h1></body>"
                                b"</html>", {"Content-Type": "text/html; charset=utf-8"}),
                 r"404|not JSON|HTML|not routed|route"),
    "500-json": (lambda: Canned(500, {"detail": "A server error occurred."}), r"500"),
    "500-text": (lambda: Canned(500, b"Internal Server Error",
                                {"Content-Type": "text/plain; charset=utf-8"}), r"500"),
    "200-html": (lambda: Canned(200, b"<!DOCTYPE html><html><body>Sign in</body></html>",
                                {"Content-Type": "text/html; charset=utf-8"}),
                 r"not (valid )?JSON|HTML"),
    "200-object": (lambda: asset_page({"results": [_asset_21()]}),  # type: ignore[arg-type]
                   r"array|\blist\b|shape|document"),
    "title-not-i": (lambda: asset_page([_asset_21(title=f"{SAMPLE_S}-run-9")]),
                    r"title"),
    "id-not-uuid": (lambda: asset_page([_asset_21(asset_id="12345")]), r"UUID|\bid\b|\bID\b"),
    "owner-not-p": (lambda: asset_page([_asset_21(owner=OTHER_PROJECT)]),
                    r"owner|another project|other project"),
    "nimbus-identifier-other": (lambda: asset_page([_asset_21(identifier=f"{SAMPLE_S}-run-9")]),
                                r"nimbus_identifier"),
    "two-assets": (lambda: asset_page([_asset_21(), _asset_21(asset_id=OTHER_ASSET)]),
                   r"two|several|more than one|2 assets|both"),
    "has-more": (lambda: asset_page([_asset_21()], more=True, cursor="ct1:b2Zmc2V0OjEwMA=="),
                 r"more|page|cursor|listing|incomplete|several"),
}


@pytest.mark.parametrize("case", list(WRONG_LOOKUPS_21))
def test_ac_0001_21_a_lookup_that_is_not_what_was_asked_is_not_believed(
        case, dataerai, catalog_env):
    """Each of the fourteen answers to the lookup makes ``get`` raise, saying which it met.

    The well-formed answers are pages of the asset listing as measured: the
    whole asset, and ``X-Page-Limit`` and ``X-Has-More`` always (first live
    report, items 1 and 11). The 404 with HTML is the measured answer to a
    path no route matches (item 6).
    """
    make, says = WRONG_LOOKUPS_21[case]
    _with_child_of_s(dataerai)
    dataerai.respond(lambda r: make() if is_lookup(r) else None)
    backend = _dataerai_backend(dataerai, catalog_env)

    with pytest.raises(Exception) as raised:
        backend.get(IDENT)

    message = str(raised.value)
    assert [r for r in dataerai.requests() if is_lookup_of(r, IDENT, PROJECT_P)], (
        "the lookup of I was not sent: " + str([r.target for r in dataerai.requests()]))
    assert re.search(says, message, re.I), f"{type(raised.value).__name__}: {message}"
    if case == "two-assets":
        assert IDENT in message and ASSET_A in message and OTHER_ASSET in message, message


@pytest.mark.parametrize("case", ["none", "one-of-nimbus", "one-made-by-hand"])
def test_ac_0001_21_a_lookup_that_is_what_was_asked_is_believed(case, dataerai, catalog_env):
    """``[]`` gives ``None``; one asset titled ``I``, with or without ``nimbus_identifier``, the record."""
    _with_child_of_s(dataerai)
    if case != "none":
        metadata = _nimbus_metadata(IDENT, LEAVES_17)
        if case == "one-made-by-hand":
            metadata = {"note": "made in the web app"}
        dataerai.add_asset(IDENT, PROJECT_P, CHILD_S, metadata, asset_id=ASSET_A,
                           description="T", record_type="experiment", tags=TAGS_17)
    backend = _dataerai_backend(dataerai, catalog_env)

    got = backend.get(IDENT)

    assert [r for r in dataerai.requests() if is_lookup_of(r, IDENT, PROJECT_P)], [
        r.target for r in dataerai.requests()]
    if case == "none":
        assert got is None
    else:
        assert got is not None and got.identifier == IDENT, got


# --- AC-0001-22 ---------------------------------------------------------------

#: Each record the conventions cannot carry: the changes to AC-0001-17's, and texts that name it.
UNCARRIABLE_22 = {
    "identifier-upper-case": ({"identifier": "Fkf-tio2-20260808-01-run-1"},
                              ["Fkf-tio2-20260808-01-run-1"]),
    "identifier-space": ({"identifier": "fkf-tio2-20260808-01 run-1"},
                         ["fkf-tio2-20260808-01 run-1"]),
    "identifier-51-characters": ({"identifier": "f" * 51}, ["f" * 51]),
    "sample-id-not-valid": ({"sample_id": "FKF TiO2 sample"}, ["FKF TiO2 sample"]),
    "key-a..b": ({"extras": {"a..b": {"value": 1}}}, ["a..b"]),
    "key-.a": ({"extras": {".a": {"value": 1}}}, [".a"]),
    "key-a.": ({"extras": {"a.": {"value": 1}}}, ["a."]),
    "keys-a-and-a.b": ({"extras": {"a": {"value": 1}, "a.b": {"value": 2}}}, ["a.b", "'a'"]),
    "key-part-__proto__": ({"extras": {"x.__proto__": {"value": 1}}}, ["__proto__"]),
    "value-holds-__proto__": ({"extras": {"x.y": {"value": {"inner": {"__proto__": 1}}}}},
                              ["__proto__", "x.y"]),
    "key-first-part-nimbus_": ({"extras": {"nimbus_payloads.x": {"value": 1}}},
                               ["nimbus_payloads"]),
    "key-holds-u0000": ({"extras": {"a\x00b": {"value": 1}}}, ["a\\x00b", "U+0000"]),
    "key-holds-lone-surrogate": ({"extras": {"a\ud800": {"value": 1}}}, ["a\\ud800", "surrogate"]),
    "deep-key-holds-u0000": ({"extras": {"x.y": {"value": {"k\x00": 1}}}},
                             ["k\\x00", "x.y", "U+0000"]),
    "deep-key-holds-lone-surrogate": ({"extras": {"x.y": {"value": {"k\udc00": 1}}}},
                                      ["k\\udc00", "x.y", "surrogate"]),
    "value-nan": ({"extras": {"x.y": {"value": float("nan")}}}, ["x.y"]),
    "value-infinity": ({"extras": {"x.y": {"value": float("inf")}}}, ["x.y"]),
    "value-minus-infinity": ({"extras": {"x.y": {"value": float("-inf")}}}, ["x.y"]),
    "value-bytes": ({"extras": {"x.y": {"value": b"\x00\x01"}}}, ["x.y"]),
}


@pytest.mark.parametrize("case", list(UNCARRIABLE_22))
def test_ac_0001_22_a_record_the_conventions_cannot_carry_is_refused_before_sending(
        case, dataerai, catalog_env):
    """``upsert`` raises ``ValueError`` naming the identifier or the key, and sends nothing."""
    changes, names = UNCARRIABLE_22[case]
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(**changes)

    with pytest.raises(ValueError) as raised:
        backend.upsert(record)

    message = str(raised.value)
    identifier = changes.get("identifier", IDENT)
    assert identifier in message or any(n in message for n in names), message
    assert dataerai.requests() == [], [f"{r.method} {r.target}" for r in dataerai.requests()]


# --- AC-0001-23 ---------------------------------------------------------------

OTHER_TITLE = f"{SAMPLE_S}-run-9"
#: What ``POST /api/assets/`` answers, by case.
WRONG_CREATES_23 = {
    "a-201-another-title": lambda: Canned(201, asset_item(ASSET_A, OTHER_TITLE, PROJECT_P)),
    "a-200-another-title": lambda: Canned(200, asset_item(ASSET_A, OTHER_TITLE, PROJECT_P)),
    "b-201-html": lambda: Canned(201, b"<!DOCTYPE html><html><body>Created</body></html>",
                                 {"Content-Type": "text/html; charset=utf-8"}),
    "c-201-id-not-uuid": lambda: Canned(201, asset_item("12345", IDENT, PROJECT_P)),
}
ANOTHER_ASSET = re.compile(r"another|other|different|not the one|instead|wrong", re.I)


@pytest.mark.parametrize("case", list(WRONG_CREATES_23))
def test_ac_0001_23_the_asset_a_create_returns_must_be_the_one_asked_for(
        case, dataerai, catalog_env):
    """A create answered with another asset, with HTML, or with an ID not a UUID fails, and stops.

    (a) is answered both 201 and 200: the measured instance answers 200,
    writing nothing, where it already holds an asset of that title, owner and
    collection (first live report, item 3.5c), and either way the asset must
    be the one asked for.
    """
    _microscopy_server(dataerai)
    make = WRONG_CREATES_23[case]
    dataerai.respond(lambda r: make() if (r.method, r.path) == ("POST", "/api/assets/") else None)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17()

    with pytest.raises(Exception) as raised:
        backend.upsert(record)

    received = dataerai.requests()
    assert _writes(received) == [f"POST {FOLDER_TREE_C}", "POST /api/assets/"], _writes(received)
    if case.startswith("a-"):
        message = str(raised.value)
        assert ANOTHER_ASSET.search(message), message
        assert IDENT in message and OTHER_TITLE in message, message


# --- AC-0001-62 ---------------------------------------------------------------

DIGITS = re.compile(r"\d[\d,_   ]*\d|\d")


def _numbers(text: str) -> set[int]:
    return {int(re.sub(r"\D", "", n)) for n in DIGITS.findall(text)}


@pytest.mark.parametrize("case", ["3000000-no-asset", "3000000-asset-held", "2000000"])
def test_ac_0001_62_a_body_the_instance_would_not_take_is_refused_before_it_is_sent(
        case, dataerai, catalog_env):
    """A body above 2621440 bytes is refused, naming the limit and its size; one below goes.

    The server answers a body above 2621440 bytes as measured: 400 with an
    HTML page, before reading it, closing the connection (first live report,
    item 10; second live report, section C, "Body limit").
    """
    _with_child_of_s(dataerai)
    length = 2_000_000 if case == "2000000" else 3_000_000
    extras = {**LEAVES_17, "entry.notes": {"value": "n" * length}}
    if case == "3000000-asset-held":
        dataerai.add_asset(IDENT, PROJECT_P, CHILD_S, _nimbus_metadata(IDENT, LEAVES_17),
                           asset_id=ASSET_A, description="T", record_type="experiment",
                           tags=TAGS_17)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(extras=extras)

    if case == "2000000":
        assert backend.upsert(record) == IDENT
        assert "POST /api/assets/" in _writes(dataerai.requests()), _writes(dataerai.requests())
    else:
        with pytest.raises(ValueError) as raised:
            backend.upsert(record)
        message = str(raised.value)
        numbers = _numbers(message)
        assert BODY_LIMIT in numbers, message
        assert [n for n in numbers if n > BODY_LIMIT], message
        assert _writes(dataerai.requests()) == [], _writes(dataerai.requests())
    assert not [r.target for r in dataerai.requests() if size_problems(r)]


# --- AC-0001-63 ---------------------------------------------------------------

PAGE_FILLER = "Wv"
PAGE_63 = ("<!DOCTYPE html><html><head><title>Bad Request\x1b[31m\x07</title></head><body><p>"
           + PAGE_FILLER * 150_000 + "</p></body></html>")
#: Each 400 the measurement met: its body, the instance's text, and the field it names.
REFUSALS_63 = {
    "field-list": ({"title": ["This field may not be blank."]},
                   "This field may not be blank.", "title"),
    "field-string": ({"collection_id": "Collection not found."},
                     "Collection not found.", "collection_id"),
    "index-nested": ({"file_hashes": {"0": {"sha256": [
        "This value does not match the required pattern."]}}},
        "This value does not match the required pattern.", "file_hashes"),
    "detail": ({"detail": "JSON parse error - Expecting value"},
               "JSON parse error - Expecting value", None),
    "non-field-errors": ({"non_field_errors": [
        "Invalid data. Expected a dictionary, but got list."]},
        "Invalid data. Expected a dictionary, but got list.", None),
    "html-page": (PAGE_63.encode("utf-8"), None, None),
}
NOT_JSON = re.compile(r"not (valid )?JSON|non-JSON|isn't JSON|no JSON|HTML", re.I)


@pytest.mark.parametrize("case", list(REFUSALS_63))
def test_ac_0001_63_a_refusal_is_reported_in_the_instances_words(case, dataerai, catalog_env):
    """A 400 to the create, in each measured shape, is reported with its text, cut and clean.

    The shapes are those of the first live report, item 10, and items 2 and
    9 of it for ``collection_id`` and ``file_hashes``.
    """
    body, text, field_name = REFUSALS_63[case]
    _microscopy_server(dataerai)
    headers = {"Content-Type": "text/html; charset=utf-8"} if isinstance(body, bytes) else {}
    dataerai.respond(lambda r: Canned(400, body, headers)
                     if (r.method, r.path) == ("POST", "/api/assets/") else None)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17()

    with pytest.raises(Exception) as raised:
        backend.upsert(record)

    message = str(raised.value)
    assert len(dataerai.requests_to("POST", "/api/assets/")) == 1, _writes(dataerai.requests())
    assert "400" in message, message
    if text is not None:
        assert text in message, message
    if field_name is not None:
        assert field_name in message, message
    if case == "html-page":
        assert NOT_JSON.search(message), message[:600]
        runs = re.findall(f"(?:{PAGE_FILLER})+", message)
        assert max((len(r) for r in runs), default=0) <= 300, len(message)
    assert not CONTROL.search(message), repr(message[:600])


# --- AC-0001-84 ---------------------------------------------------------------


def test_ac_0001_84_the_seam_carries_a_records_sample_and_experiment():
    """``record_from_tree`` sets both fields; a record built without them has both ``None``."""
    from nimbus.catalog import CatalogRecord, record_from_tree
    from tests.test_catalog_contract import _tree

    built = record_from_tree(_tree(), sample_id=SAMPLE_S, run_id="run-1", experiment="eds_map")
    bare = CatalogRecord(identifier=IDENT, title="T", record_type="experiment")

    assert (built.sample_id, built.experiment) == (SAMPLE_S, "eds_map")
    assert (bare.sample_id, bare.experiment) == (None, None)


def test_ac_0001_84_record_py_imports_no_backend_and_names_no_dataerai():
    """``catalog/record.py`` imports no backend and does not mention Dataerai."""
    import ast

    path = REPO / "src" / "nimbus" / "catalog" / "record.py"
    text = path.read_text(encoding="utf-8")
    imported = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom):
            imported.append("." * node.level + (node.module or ""))
            imported.extend(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            imported.extend(a.name for a in node.names)
    backends = [m for m in imported
                if re.search(r"backend|kadi|dataerai|memory", m, re.I)]
    assert not backends, backends
    assert "dataerai" not in text.lower()


def test_ac_0001_84_a_kadi_deposit_sends_the_same_requests_with_or_without_the_fields(
        dataerai, catalog_env):
    """Two Kadi deposits of one record, with the two fields set and with them ``None``.

    The server answers Kadi's record paths through ``kadi_records`` so the
    upsert sends every request it would; the two lists of requests, method,
    target, headers and body, are compared byte for byte.
    """
    from nimbus.catalog import CatalogConfig, KadiCatalog

    kadi_records(dataerai)
    catalog_env({HOST_VAR: dataerai.url, PAT_VAR: TOKEN})
    sent = []
    for fields in ({"sample_id": SAMPLE_S, "experiment": "eds_map"},
                   {"sample_id": None, "experiment": None}):
        before = len(dataerai.requests())
        record = _record_17(**fields)
        assert KadiCatalog(CatalogConfig.from_env()).upsert(record) == IDENT
        sent.append([(r.method, r.target, r.headers, r.body)
                     for r in dataerai.requests()[before:]])

    assert sent[0], "the Kadi deposit sent nothing"
    assert all(target.startswith("/api/v1/") for _, target, _, _ in sent[0]), sent[0]
    assert sent[0] == sent[1]


# --- AC-0001-85 ---------------------------------------------------------------

NO_SAMPLE_IDENT = "lab-calibration-20260808-run-1"


def test_ac_0001_85_each_samples_records_go_in_one_child_collection(
        dataerai, second_server, catalog_env):
    """Four records, twice, then two backends at once: one child a sample, made by folder-tree.

    The folder-tree call is an atomic find-or-create and a plain
    ``POST /api/collections/`` is not (second live report, section B; items
    B.3a, B.3b and B.4). For the two backends at once, the server holds each
    folder-tree call until both have arrived, or 5 s have passed.
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    records = [_record_17(f"{SAMPLE_S}-run-1", SAMPLE_S), _record_17(f"{SAMPLE_S}-run-2", SAMPLE_S),
               _record_17(f"{SAMPLE_S2}-run-1", SAMPLE_S2), _record_17(NO_SAMPLE_IDENT, None)]

    for record in records:
        assert backend.upsert(record) == record.identifier
    first_round = len(dataerai.requests())
    for record in records:
        assert backend.upsert(record) == record.identifier

    children = dataerai.children_of(COLLECTION_C)
    of_s = [c["id"] for c in children if c["title"] == SAMPLE_S]
    of_s2 = [c["id"] for c in children if c["title"] == SAMPLE_S2]
    assert len(of_s) == 1 and len(of_s2) == 1, children
    places = {r.identifier: [dataerai.collection_of(a) for a in dataerai.assets_titled(r.identifier)]
              for r in records}
    assert places == {f"{SAMPLE_S}-run-1": of_s, f"{SAMPLE_S}-run-2": of_s,
                      f"{SAMPLE_S2}-run-1": of_s2, NO_SAMPLE_IDENT: [COLLECTION_C]}, places
    received = dataerai.requests()
    trees = [r for r in received if r.method == "POST" and r.path.endswith("/folder-tree/")]
    assert trees and all(r.path == FOLDER_TREE_C for r in trees), [r.path for r in trees]
    assert all(r.json() in ({"paths": [SAMPLE_S]}, {"paths": [SAMPLE_S2]}) for r in trees), [
        r.body[:200] for r in trees]
    assert not dataerai.requests_to("POST", "/api/collections/")
    assert not [r for r in received[first_round:] if r.path.endswith("/folder-tree/")], (
        "the second round placed an asset that exists again")

    # Two backends at once, the server holding no child of S yet.
    _microscopy_server(second_server)
    arrived = threading.Barrier(2, timeout=5)
    held = []

    def _together(req: Received):
        if req.method == "POST" and req.path.endswith("/folder-tree/") and len(held) < 2:
            held.append(req)
            try:
                arrived.wait()
            except threading.BrokenBarrierError:
                pass
        return None

    second_server.respond(_together)
    catalog_env(dataerai_env(second_server.url))
    from nimbus.catalog import CatalogConfig, DataeraiCatalog

    pair = [DataeraiCatalog(CatalogConfig.from_env()) for _ in range(2)]
    concurrent = [_record_17(f"{SAMPLE_S}-run-3", SAMPLE_S), _record_17(f"{SAMPLE_S}-run-4", SAMPLE_S)]
    results = run_all({r.identifier: (lambda b=b, r=r: b.upsert(r))
                       for b, r in zip(pair, concurrent)})

    assert results == {r.identifier: r.identifier for r in concurrent}, results
    children = [c["id"] for c in second_server.children_of(COLLECTION_C) if c["title"] == SAMPLE_S]
    assert len(children) == 1, second_server.children_of(COLLECTION_C)
    for record in concurrent:
        assert [second_server.collection_of(a) for a in
                second_server.assets_titled(record.identifier)] == children
    assert not second_server.requests_to("POST", "/api/collections/")
    trees = [r for r in second_server.requests() if r.path.endswith("/folder-tree/")]
    assert trees and all(r.path == FOLDER_TREE_C and r.json() == {"paths": [SAMPLE_S]}
                         for r in trees), [(r.path, r.body[:200]) for r in trees]


# --- AC-0001-86 ---------------------------------------------------------------

#: What the folder-tree call answers, by case.
REFUSED_PLACES_86 = {
    "403-scope": Canned(403, {"detail": "Token does not have the required scope."}),
    "403-permission": Canned(403, {"detail": "You do not have permission to perform this action."}),
    "404": Canned(404, {"detail": "Not found."}),
    "200-no-item-for-the-path": Canned(200, {"items": [
        {"path": "fkf-tio2-20260808-99", "collection_id": CHILD_S, "created": True}],
        "created_count": 1, "reused_count": 0}),
    "200-collection-id-not-uuid": Canned(200, {"items": [
        {"path": SAMPLE_S, "collection_id": "12345", "created": True}],
        "created_count": 1, "reused_count": 0}),
}
MAY_NOT = re.compile(r"may not|not allowed|cannot|can't|not permitted|permission|refused", re.I)


@pytest.mark.parametrize("case", list(REFUSED_PLACES_86))
def test_ac_0001_86_a_token_that_may_not_make_a_collection_is_told_so(
        case, dataerai, catalog_env):
    """The folder-tree call refused or answered wrongly: the upsert fails, and puts the run nowhere.

    The 403 for a read-only token is measured (second live report, item
    B.3g), as is the 404 for a parent not seen (item B.3k); the 403 with
    Dataerai's permission text stands for a token whose user may not add to
    the parent (section B, "Permissions").
    """
    _microscopy_server(dataerai)
    canned = REFUSED_PLACES_86[case]
    dataerai.respond(lambda r: canned if (r.method, r.path) == ("POST", FOLDER_TREE_C) else None)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17()

    with pytest.raises(Exception) as raised:
        backend.upsert(record)

    message = str(raised.value)
    assert dataerai.requests_to("POST", FOLDER_TREE_C), _writes(dataerai.requests())
    assert not dataerai.requests_to("POST", "/api/assets/"), _writes(dataerai.requests())
    assert not dataerai.requests_to("POST", "/api/collections/"), _writes(dataerai.requests())
    if case.startswith("403"):
        assert COLLECTION_VAR in message, message
        assert MAY_NOT.search(message) and re.search("collection", message, re.I), message
        assert canned.body["detail"] in message, message
    elif case == "404":
        assert COLLECTION_VAR in message, message
        assert re.search(r"not found|not visible|cannot see|can't see", message, re.I), message


# === S-0001-13: the record's type, and what the instance alters =================
#
# The server takes Dataerai's 29 documented record types (``RecordTypeEnum``)
# and, unless a test says otherwise, the nine of DSS-6870 besides; a value
# outside what it takes is answered 400 as measured (first live report, item
# 3). It keeps metadata as measured (``stored_as_measured``: first live
# report, item 4, and transcript items 4.9 and 4.10; second live report,
# section C, "U+0000"). ``CatalogRecord.experiment`` is added by S-0001-3, so
# every record is built inside a test.

from .dataerai_server import (  # noqa: E402 - kept beside the tests that use them
    DOCUMENTED_RECORD_TYPES,
    DSS_6870_RECORD_TYPES,
)


def _at(document, dotted: str):
    """The value at ``dotted`` in a document nested by its dots; ``KeyError`` where absent."""
    place = document
    for part in dotted.split("."):
        if not isinstance(place, dict):
            raise KeyError(dotted)
        place = place[part]
    return place


def _held_asset(server: DataeraiServer, identifier: str) -> dict:
    """The one asset the server holds of ``identifier``, as it keeps it."""
    held = server.assets_titled(identifier)
    assert len(held) == 1, (identifier, held)
    return json.loads(json.dumps(server.assets[held[0]]))


def _the_create(server: DataeraiServer, n: int = 0) -> dict:
    """The body of the ``n``-th ``POST /api/assets/`` the server received, as JSON."""
    creates = server.requests_to("POST", "/api/assets/")
    assert len(creates) > n, _writes(server.requests())
    body = creates[n].json()
    assert isinstance(body, dict), creates[n].body[:300]
    return body


def _record_of_extras(extras: dict):
    """A record of ``I`` with these extras, built with the fields ``CatalogRecord`` had before.

    It names no sample, so it is made in ``C`` itself; the criteria that use it
    are about the metadata alone.
    """
    from nimbus.catalog import CatalogRecord

    return CatalogRecord(identifier=IDENT, title="T", record_type="experiment",
                         extras=extras, tags=list(TAGS_17))


def _upsert_warning(backend, record) -> tuple[object, list[str]]:
    """``backend.upsert(record)``, and the text of every ``RuntimeWarning`` it gave."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = backend.upsert(record)
    return result, [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]


# --- AC-0001-18 ---------------------------------------------------------------

#: The record's type, its ``experiment``, and the asset's ``record_type`` by the rule.
TYPES_18 = [
    ("experiment", "single_frame", "stem_imaging"),
    ("experiment", "eds_map", "eds"),
    ("experiment", "point_eds", "eds"),
    ("experiment", "saed", "electron_diffraction"),
    ("experiment", "tilt_series", "electron_tomography"),
    ("experiment", "tracked_tilt_series", "electron_tomography"),
    ("experiment", "particle_loop", "electron_microscopy"),
    ("experiment", "no_such_experiment", "experiment"),
    ("experiment", None, "experiment"),
    *[(value, None, value) for value in sorted(DOCUMENTED_RECORD_TYPES | DSS_6870_RECORD_TYPES)],
    ("my-odd-type", None, "dataset"),
    ("", None, "dataset"),
]


def test_ac_0001_18_the_record_type_goes_by_the_rule_and_reads_back_as_written(
        dataerai, catalog_env):
    """Each of the 49 records is made with the type the rule gives, and ``get`` gives its own back.

    The server takes the 29 documented values and the nine of DSS-6870, and
    refuses any other as measured (first live report, item 3). Each record
    has its own identifier, so each is a create.
    """
    assert len(DOCUMENTED_RECORD_TYPES) == 29 and len(DSS_6870_RECORD_TYPES) == 9
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)

    wrong = {}
    for n, (record_type, experiment, expected) in enumerate(TYPES_18, start=1):
        identifier = f"{SAMPLE_S}-run-{n}"
        case = f"{n} {record_type!r}/{experiment!r}"
        record = _record_17(identifier, record_type=record_type, experiment=experiment)
        try:
            assert backend.upsert(record) == identifier
            got = backend.get(identifier)
        except Exception as exc:  # noqa: BLE001 - reported by case
            wrong[case] = f"raised {_exception_text(exc)[:300]}"
            continue
        held = dataerai.assets_titled(identifier)
        given = [dataerai.assets[a]["record_type"] for a in held]
        if given != [expected]:
            wrong[case] = f"the asset's record_type is {given}, not {expected!r}"
        elif got is None or got.record_type != record_type:
            wrong[case] = f"get gave the type {getattr(got, 'record_type', got)!r}"
    assert not wrong, wrong


# --- AC-0001-60 ---------------------------------------------------------------

#: Each extras key, the string written as its value, and what ``get`` gives back.
STRINGS_60 = [
    ("altered.list", "[1, 2]", [1, 2]),
    ("altered.object", '{"a": 1}', {"a": 1}),
    ("altered.padded_list", "  [1, 2]", [1, 2]),
    ("altered.empty_object", "{}", {}),
    ("altered.nested_text", '{"a": "[3, 4]"}', {"a": [3, 4]}),
    ("kept.see_note", "[see note 4]", "[see note 4]"),
    ("kept.not_json", "{not json}", "{not json}"),
    ("kept.digits", "7054117", "7054117"),
    ("kept.true", "true", "true"),
    ("kept.null", "null", "null"),
    ("kept.exponent", "1e5", "1e5"),
    ("kept.date", "2026-09-18", "2026-09-18"),
    ("kept.quoted", '"quoted"', '"quoted"'),
    ("kept.empty", "", ""),
    ("kept.padded", " padded ", " padded "),
    ("listed.strings", ["[1, 2]", "plain"], [[1, 2], "plain"]),
]


def test_ac_0001_60_a_string_the_instance_turns_into_a_structure_is_accepted(
        dataerai, catalog_env):
    """The strings go as they are; ``upsert`` accepts what the instance made of them; ``get`` gives that.

    The criterion's extras values are the strings themselves, each a leaf as
    it is. The server turns a string that, trimmed, is a JSON object or
    array into that structure, recursively, at once in the answer to the
    write, and leaves every other string as it is: first live report, item 4
    ("ALTERED" and "UNCHANGED", each of these strings among them).
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    extras = {key: written for key, written, _ in STRINGS_60}
    record = _record_of_extras(json.loads(json.dumps(extras)))

    assert backend.upsert(record) == IDENT

    metadata = _the_create(dataerai).get("metadata") or {}
    sent_wrong = {}
    for key, written, _ in STRINGS_60:
        try:
            sent = _at(metadata, key)
        except KeyError:
            sent_wrong[key] = "absent"
            continue
        if sent != written or not all(isinstance(s, str) for s in (
                sent if isinstance(sent, list) else [sent])):
            sent_wrong[key] = f"sent {sent!r}, written {written!r}"
    assert not sent_wrong, sent_wrong

    got = backend.get(IDENT)
    assert got is not None
    read_wrong = {key: (got.extras.get(key, "<absent>"), expected)
                  for key, _, expected in STRINGS_60 if got.extras.get(key, "<absent>") != expected}
    assert not read_wrong, read_wrong


# --- AC-0001-61 ---------------------------------------------------------------

#: Each extras key and the number written as its value.
NUMBERS_61 = {
    "n.f_1e16": 1e16,
    "n.f_1e23": 1e23,
    "n.f_avogadro": 6.02214076e+23,
    "n.f_1p5e300": 1.5e300,
    "n.f_1p5e_07": 1.5e-07,
    "n.f_2pow53": 9007199254740992.0,
    "n.f_2p5": 2.5,
    "n.i_7054117": 7054117,
    "n.i_big": 12345678901234567890,
    "n.i_2pow63": 9223372036854775808,
    "n.f_minus_zero": -0.0,
    "n.listed": [1e20, 3, 2.5],
}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _read_back_wrong(written, got) -> str | None:
    """What is wrong with ``got`` as AC-0001-61 reads a value written as ``written``."""
    if isinstance(written, list):
        if not isinstance(got, list) or len(got) != len(written):
            return f"{got!r}"
        wrong = [_read_back_wrong(w, g) for w, g in zip(written, got)]
        return None if not any(wrong) else f"{got!r}: {wrong}"
    if isinstance(written, float) and abs(written) >= 1e16:
        ok = isinstance(got, int) and not isinstance(got, bool) and float(got) == written
        return None if ok else f"{got!r} is not an integer n with float(n) == {written!r}"
    if isinstance(written, float) and written == 0.0 and math.copysign(1.0, written) < 0:
        return None if _is_number(got) and got == 0 else f"{got!r} is not zero"
    ok = _is_number(got) and got == written and type(got) is type(written)
    return None if ok else f"{got!r} ({type(got).__name__})"


def test_ac_0001_61_a_number_is_accepted_by_its_value_and_read_back_as_the_instance_gives_it(
        dataerai, catalog_env):
    """Numbers go as JSON numbers; the integers the instance gives for large floats are accepted.

    The server gives a float of magnitude 1e16 or more back as the integer
    its shortest decimal text names, so ``1e23`` comes back as
    ``100000000000000000000000``, which Python does not count equal to the
    float though ``float`` of it is; and -0.0 as 0.0. First live report,
    item 4, and transcript item 4.10 ("f_1e23", "f_avogadro", "f_1p5e300");
    the integers and the other floats come back as they were sent (item
    4.10, "i_2pow63", "f_9007199254740993", "f_1e-7"; item 4.4).
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_of_extras(dict(NUMBERS_61))

    assert backend.upsert(record) == IDENT

    metadata = _the_create(dataerai).get("metadata") or {}
    sent_wrong = {}
    for key, written in NUMBERS_61.items():
        try:
            sent = _at(metadata, key)
        except KeyError:
            sent_wrong[key] = "absent"
            continue
        pairs = list(zip(written, sent)) if isinstance(written, list) and isinstance(
            sent, list) and len(sent) == len(written) else [(written, sent)]
        for w, s in pairs:
            if not _is_number(s) or isinstance(w, list):
                sent_wrong[key] = f"sent {s!r}, not a JSON number"
            elif isinstance(w, int) and s != w:
                sent_wrong[key] = f"sent {s!r} for {w!r}"
            elif isinstance(w, float) and float(s) != w:
                sent_wrong[key] = f"sent {s!r} for {w!r}"
    assert not sent_wrong, sent_wrong

    got = backend.get(IDENT)
    assert got is not None
    read_wrong = {}
    for key, written in NUMBERS_61.items():
        found = _read_back_wrong(written, got.extras.get(key, "<absent>"))
        if found:
            read_wrong[key] = found
    assert not read_wrong, read_wrong


# --- AC-0001-87 ---------------------------------------------------------------

LACKS_TYPES = re.compile(
    r"(not|n't|lack|without|missing|unknown|no )[^.]*electron[- _]microscopy[^.]*types?"
    r"|electron[- _]microscopy[^.]*types?[^.]*(not|n't|lack|missing|unknown)", re.I)


def test_ac_0001_87_an_instance_without_the_new_types_still_takes_the_record(
        dataerai, catalog_env):
    """Refused ``eds``, the create is sent once more with ``measurement``; later the type is put right.

    The server takes the 29 documented values only, and answers any of the
    nine 400 ``{"record_type": ["\\"<value>\\" is not a valid choice."]}``, as
    the measured instance answered ``experiment`` (first live report, item
    3). Then it learns the nine, as an instance does when DSS-6870 is
    deployed.
    """
    _microscopy_server(dataerai)
    dataerai.record_types = set(DOCUMENTED_RECORD_TYPES)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(experiment="eds_map")

    result, said = _upsert_warning(backend, record)

    assert result == IDENT
    creates = dataerai.requests_to("POST", "/api/assets/")
    assert len(creates) == 2, _writes(dataerai.requests())
    first, second = _the_create(dataerai, 0), _the_create(dataerai, 1)
    assert first.get("record_type") == "eds", first.get("record_type")
    assert second.get("record_type") == "measurement", second.get("record_type")
    assert ({k: v for k, v in first.items() if k != "record_type"}
            == {k: v for k, v in second.items() if k != "record_type"}), (first, second)
    assert _held_asset(dataerai, IDENT)["record_type"] == "measurement"
    named = [w for w in said if re.search(r"\beds\b", w) and "measurement" in w]
    assert named, said
    assert any(LACKS_TYPES.search(w) for w in named), named

    got = backend.get(IDENT)
    assert got is not None and got.record_type == "experiment", got

    dataerai.record_types |= DSS_6870_RECORD_TYPES
    before = len(dataerai.requests())
    assert backend.upsert(record) == IDENT
    patches = [r for r in dataerai.requests()[before:] if r.method == "PATCH"]
    assert len(patches) == 1, _writes(dataerai.requests()[before:])
    assert (patches[0].json() or {}).get("record_type") == "eds", patches[0].body[:300]
    assert _held_asset(dataerai, IDENT)["record_type"] == "eds"


#: A refusal of the create, and how many creates may be sent in all.
REFUSALS_87 = {
    "400-collection-id": (Canned(400, {"collection_id": "Collection not found."}), 1),
    "400-detail": (Canned(400, {"detail": "JSON parse error - Expecting value"}), 1),
    "400-title": (Canned(400, {"title": ["This field may not be blank."]}), 1),
    "measurement-refused-too": (None, 2),
}


@pytest.mark.parametrize("case", list(REFUSALS_87))
def test_ac_0001_87_a_400_that_does_not_name_record_type_is_not_sent_again(
        case, dataerai, catalog_env):
    """Only a refusal that names ``record_type`` sends the create once more, and only once.

    The three 400s are shapes the measured instance gave (first live report,
    item 10). In the last case the server takes none of the nine nor
    ``measurement``, so the second create is refused naming ``record_type``
    as well: the requirement's rule sends the write "once more", not again.
    """
    canned, most = REFUSALS_87[case]
    _microscopy_server(dataerai)
    if canned is None:
        dataerai.record_types = set(DOCUMENTED_RECORD_TYPES) - {"measurement"}
    else:
        dataerai.respond(lambda r: canned if (r.method, r.path) == ("POST", "/api/assets/")
                         else None)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(experiment="eds_map")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(Exception):
            backend.upsert(record)

    assert len(dataerai.requests_to("POST", "/api/assets/")) == most, _writes(dataerai.requests())


# --- AC-0001-88 ---------------------------------------------------------------

#: The extras of AC-0001-88: two named values and eleven more, each holding U+0000.
BAD_TEXT_88 = {
    "a.b": {"value": "x\u0000y"},
    "c": {"value": "p\ud800q"},
    **{f"zz.k{n:02d}": {"value": f"v{n}\u0000"} for n in range(1, 12)},
}


def _bad_text_in(value) -> bool:
    if isinstance(value, dict):
        return any(_bad_text_in(k) or _bad_text_in(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_bad_text_in(v) for v in value)
    return isinstance(value, str) and ("\x00" in value
                                       or any(0xD800 <= ord(c) <= 0xDFFF for c in value))


def _body_holds_bad_text(req: Received) -> bool:
    """Whether a body holds U+0000 or a lone surrogate, raw or escaped."""
    if not req.body:
        return False
    if b"\x00" in req.body:
        return True
    try:
        text = req.body.decode("utf-8")
    except UnicodeDecodeError:
        return True
    try:
        return _bad_text_in(json.loads(text))
    except ValueError:
        return bool(re.search(r"\\u0000|\\u[dD][89a-fA-F][0-9a-fA-F]{2}", text))


def _names_key(text: str, key: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(key)}(?![\w.])", text) is not None


def test_ac_0001_88_a_string_holding_u0000_or_a_lone_surrogate_is_written_with_ufffd(
        dataerai, catalog_env):
    """U+FFFD goes in place of each, a warning names ten keys at most and counts 13, ``get`` reads back.

    The server answers a write holding U+0000 or a lone surrogate 500 with a
    plain-text page, as measured: first live report, item 4 ("A string value
    or key containing U+0000, or a lone surrogate -> HTTP 500"), and second
    live report, section C ("U+0000: returns 500 in both modes").
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_of_extras(dict(BAD_TEXT_88))

    result, said = _upsert_warning(backend, record)

    assert result == IDENT
    holding = [f"{r.method} {r.path}" for r in dataerai.requests() if _body_holds_bad_text(r)]
    assert not holding, holding
    metadata = _the_create(dataerai).get("metadata") or {}
    assert _at(metadata, "a.b") == {"value": "x�y"}, _at(metadata, "a.b")
    assert _at(metadata, "c") == {"value": "p�q"}, _at(metadata, "c")

    naming = [w for w in said if any(_names_key(w, k) for k in BAD_TEXT_88)]
    assert naming, said
    fits = [w for w in naming
            if 1 <= sum(_names_key(w, k) for k in BAD_TEXT_88) <= 10 and 13 in _numbers(w)]
    assert fits, naming

    got = backend.get(IDENT)
    assert got is not None
    held = _held_asset(dataerai, IDENT)["metadata"]
    differ = {k: (got.extras.get(k, "<absent>"), _at(held, k))
              for k in BAD_TEXT_88 if got.extras.get(k, "<absent>") != _at(held, k)}
    assert not differ, differ


# === S-0001-4: a record can be written again, under the metadata lock ===========
#
# The server keeps assets as ``dataerai_server`` says. What these criteria
# lean on, all measured: ``merge-metadata`` in replace mode needs
# ``expected_updated_at`` equal to the asset's ``updated_at`` to the
# microsecond, answers 409 with the measured text where it is not, and
# replaces the document whole (second live report, section C); ``PATCH``
# replaces ``tags`` whole, has no lock and moves ``updated_at`` every time
# (first live report, item 5; second live report, section C, "PATCH is
# unlocked"); a create of a title the collection already holds is 200 and
# writes nothing (first live report, item 3; second live report, section A).
# A person's edit, or another process's, is ``DataeraiServer.edit_asset``.

import hashlib  # noqa: E402 - kept beside the tests that use it


def _merge_path(asset: str) -> str:
    return f"/api/assets/{asset}/merge-metadata/"


def _asset_path(asset: str) -> str:
    return f"/api/assets/{asset}/"


def _patches_carrying_metadata(server: DataeraiServer) -> list[str]:
    """Every ``PATCH`` whose body holds ``metadata``, which no criterion's may (AC-0001-89)."""
    found = []
    for r in server.requests():
        body = r.json() if r.method == "PATCH" else None
        if isinstance(body, dict) and "metadata" in body:
            found.append(f"PATCH {r.path} {r.body[:200]!r}")
    return found


def _nimbus_asset_of_i(server: DataeraiServer, title: str = "T", extras: dict = LEAVES_17) -> str:
    """The asset of ``I``, as nimbus wrote it, at ``A`` in the child of ``S``."""
    _with_child_of_s(server)
    return server.add_asset(IDENT, PROJECT_P, CHILD_S,
                            _nimbus_metadata(IDENT, json.loads(json.dumps(extras)), title=title),
                            asset_id=ASSET_A, description=title, record_type="experiment",
                            tags=list(TAGS_17))


def _names_dotted(text: str, key: str) -> bool:
    """Whether ``text`` names ``key`` by its dotted path, alone, under ``metadata.``, or with a part after it."""
    return re.search(rf"(?:(?<![\w.])|(?<=metadata\.)){re.escape(key)}(?!\w)", text) is not None


# --- AC-0001-24 ---------------------------------------------------------------


def test_ac_0001_24_a_second_upsert_replaces_it_does_not_accumulate(dataerai, catalog_env):
    """The lookup, one ``merge-metadata`` in replace mode, one ``PATCH``; no create, no placing.

    The first upsert is of sample ``S``, so the asset lies in the child of
    ``S``; the second names no sample, and the asset stays where it is.
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    assert backend.upsert(_record_17(extras={"a.b": {"value": 1}, "a.c": {"value": 2}})) == IDENT
    held = dataerai.assets_titled(IDENT)
    assert len(held) == 1, held
    asset, place = held[0], dataerai.collection_of(held[0])
    before = len(dataerai.requests())

    revised = _record_17(sample_id=None, title="revised title",
                         extras={"instrument.name": {"value": "revised"}})
    assert backend.upsert(revised) == IDENT

    sent = dataerai.requests()[before:]
    assert sent and is_lookup_of(sent[0], IDENT, PROJECT_P), [f"{r.method} {r.target}" for r in sent]
    assert _writes(sent) == [f"POST {_merge_path(asset)}", f"PATCH {_asset_path(asset)}"], _writes(sent)
    merge = dataerai.requests_to("POST", _merge_path(asset))[0].json()
    assert isinstance(merge, dict) and merge.get("mode") == "replace", merge
    assert isinstance(merge.get("expected_updated_at"), str) and merge["expected_updated_at"], merge
    metadata = merge.get("metadata") or {}
    assert _at(metadata, "instrument.name") == {"value": "revised"}, metadata
    assert "a" not in metadata, metadata
    patch = dataerai.requests_to("PATCH", _asset_path(asset))[0].json()
    assert isinstance(patch, dict) and patch.get("description") == "revised title", patch
    assert "metadata" not in patch and "title" not in patch, patch

    got = backend.get(IDENT)
    assert got is not None and got.title == "revised title", got
    assert set(got.extras) == {"instrument.name"}, sorted(got.extras)
    assert dataerai.assets_titled(IDENT) == [asset]
    assert dataerai.collection_of(asset) == place
    assert not _request_problems(dataerai), _request_problems(dataerai)


# --- AC-0001-25 ---------------------------------------------------------------


def test_ac_0001_25_repeating_an_upsert_leaves_one_asset_and_writes_nothing_held(
        dataerai, catalog_env):
    """Three upserts of one record: one create in all, then only ``GET``s; the asset unchanged."""
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17()

    assert backend.upsert(record) == IDENT
    after_first = _held_asset(dataerai, IDENT)
    for n in (2, 3):
        before = len(dataerai.requests())
        assert backend.upsert(record) == IDENT
        sent = dataerai.requests()[before:]
        assert {r.method for r in sent} == {"GET"}, (n, [f"{r.method} {r.target}" for r in sent])

    assert len(dataerai.requests_to("POST", "/api/assets/")) == 1, _writes(dataerai.requests())
    assert _held_asset(dataerai, IDENT) == after_first
    assert not _request_problems(dataerai), _request_problems(dataerai)


# --- AC-0001-26 ---------------------------------------------------------------

TAGS_26_FIRST = ["nimbus", "electron-microscopy", "incomplete", "in  situ"]
TAGS_26_AGAIN = ["nimbus", "electron-microscopy", "in  situ"]


def test_ac_0001_26_tags_follow_the_record_and_keep_what_people_added(dataerai, catalog_env):
    """``in  situ`` is held as ``in situ`` and is no difference; ``reviewed`` stays; ``incomplete`` goes.

    The server collapses white space in a tag and replaces ``tags`` whole on
    a ``PATCH`` (first live report, item 5). ``reviewed`` is added on the
    server as a person adds a tag in the web app.
    """
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)

    assert backend.upsert(_record_17(tags=list(TAGS_26_FIRST))) == IDENT
    asset = dataerai.assets_titled(IDENT)[0]
    assert "in situ" in dataerai.assets[asset]["tags"], dataerai.assets[asset]["tags"]
    dataerai.edit_asset(asset, lambda held: held["tags"].append("reviewed"))
    before = len(dataerai.requests())

    assert backend.upsert(_record_17(tags=list(TAGS_26_AGAIN))) == IDENT

    patches = [r for r in dataerai.requests()[before:] if r.method == "PATCH"]
    assert patches, _writes(dataerai.requests()[before:])
    for p in patches:
        body = p.json()
        assert isinstance(body, dict) and "tags" in body and "add_tags" not in body, p.body[:300]
    assert sorted(dataerai.assets[asset]["tags"]) == sorted(
        ["nimbus", "electron-microscopy", "in situ", "reviewed"]), dataerai.assets[asset]["tags"]
    got = backend.get(IDENT)
    assert got is not None and "in  situ" in got.tags and "reviewed" in got.tags, got
    assert not _patches_carrying_metadata(dataerai), _patches_carrying_metadata(dataerai)


# --- AC-0001-29 ---------------------------------------------------------------

#: The record's extras: AC-0001-17's, and a leaf for each difference the criterion names.
EXTRAS_29 = {
    **LEAVES_17,
    "n.digits": {"value": "7054117"},
    "n.float": {"value": 2.5e16},
    "n.text": {"value": " padded "},
    **{f"m.k{n:02d}": {"value": n} for n in range(1, 13)},
}
#: The document the asset held before, for the ``merge-metadata`` path: one key the record drops.
EARLIER_29 = {**LEAVES_17, "earlier_only.key": {"value": "earlier"}}
#: The keys each difference touches, by their dotted paths.
KEYS_29 = {
    "a-text-as-number": ["n.digits"],
    "b-earlier-key-kept": ["earlier_only"],
    "c-keys-missing": [f"m.k{n:02d}" for n in range(1, 13)],
    "d-float-as-another-integer": ["n.float"],
    "e-text-not-itself": ["n.text"],
    "f-no-metadata-then-get": ["n.digits"],
}
NOT_HELD = re.compile(r"not hold|doesn't hold|not what was sent|differ|mismatch|not match"
                      r"|other than (what was )?sent|not (the same|equal)", re.I)


def _alter_29(case: str, metadata: dict) -> None:
    """What the instance stored instead of what was sent, by case; in place, and repeatable."""
    if case in ("a-text-as-number", "f-no-metadata-then-get"):
        metadata["n"]["digits"]["value"] = 7054117
    elif case == "b-earlier-key-kept":
        metadata["earlier_only"] = {"key": {"value": "earlier"}}
    elif case == "c-keys-missing":
        for n in range(1, 13):
            metadata.get("m", {}).pop(f"k{n:02d}", None)
    elif case == "d-float-as-another-integer":
        metadata["n"]["float"]["value"] = 25000000000000100
    elif case == "e-text-not-itself":
        metadata["n"]["text"]["value"] = "padded"


def _altering_29(server: DataeraiServer, case: str, path: str):
    """A decorator: the write by ``path`` stores the alteration, and its answer shows it (or, in (f), no metadata)."""

    def _decorate(req: Received, canned: Canned) -> Canned:
        if path == "create":
            hit = (req.method, req.path) == ("POST", "/api/assets/") and canned.status in (200, 201)
        else:
            hit = (req.method == "POST" and req.path.endswith("/merge-metadata/")
                   and canned.status == 200)
        if not hit or not isinstance(canned.body, dict) or "id" not in canned.body:
            return canned
        asset = canned.body["id"]
        server.edit_asset(asset, lambda held: _alter_29(case, held["metadata"]), moves_stamp=False)
        body = json.loads(json.dumps(server.assets[asset]))
        if case == "f-no-metadata-then-get":
            body.pop("metadata", None)
        return Canned(canned.status, body, dict(canned.headers))

    return _decorate


@pytest.mark.parametrize("path", ["create", "merge-metadata"])
@pytest.mark.parametrize("case", list(KEYS_29))
def test_ac_0001_29_what_the_instance_stored_is_compared_with_what_was_sent(
        case, path, dataerai, catalog_env):
    """Each difference the criterion names, on a create and on a ``merge-metadata``, fails the upsert.

    The answer of a write is the whole asset as stored (first live report,
    item 3, "201/200 body already shows the expanded form"; second live
    report, section C, "returns 200 with the full asset"). Here the server
    stores the difference, so a later ``GET /api/assets/A/`` shows it too. On
    a create, (b) is a key the record never had, since there is no earlier
    document; on ``merge-metadata`` it is a key of the document held before.
    """
    _microscopy_server(dataerai)
    if path == "merge-metadata":
        dataerai.add_asset(IDENT, PROJECT_P, COLLECTION_C, _nimbus_metadata(IDENT, EARLIER_29),
                           asset_id=ASSET_A, description="T", record_type="experiment",
                           tags=list(TAGS_17))
    dataerai.decorate(_altering_29(dataerai, case, "create" if path == "create" else "merge"))
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(sample_id=None, extras=json.loads(json.dumps(EXTRAS_29)))

    with pytest.raises(Exception) as raised:
        backend.upsert(record)

    message = str(raised.value)
    writes = _writes(dataerai.requests())
    expected_write = "POST /api/assets/" if path == "create" else f"POST {_merge_path(ASSET_A)}"
    assert expected_write in writes, writes
    assert NOT_HELD.search(message), message
    named = [k for k in KEYS_29[case] if _names_dotted(message, k)]
    assert 1 <= len(named) <= 10, (named, message)
    if case == "f-no-metadata-then-get":
        asset = dataerai.assets_titled(IDENT)[0]
        reads = dataerai.requests_to("GET", _asset_path(asset))
        assert len(reads) == 1, [f"{r.method} {r.target}" for r in dataerai.requests()]


#: Values the instance alters in the ways the criterion allows.
EXTRAS_29_ALLOWED = {
    **LEAVES_17,
    "j.list_text": {"value": "[1, 2]"},
    "j.deep_text": {"value": {"inner": {"deeper": '{"a": "[3, 4]"}'}}},
    "f.large": {"value": 1e23},
    "f.minus_zero": {"value": -0.0},
}


def _reordered(value):
    """``value`` with the keys of every object in reverse order, at every depth."""
    if isinstance(value, dict):
        return {k: _reordered(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [_reordered(v) for v in value]
    return value


def test_ac_0001_29_what_the_instance_may_alter_is_no_difference(dataerai, catalog_env):
    """Key order, JSON text made a structure at any depth, large floats, -0.0, the stamp, a tag.

    The server alters these as measured (first live report, item 4, and
    transcript item 4.10; item 5 for tags) and, as the measured instance
    does, does not keep the order of keys (item 3: "key order not
    preserved"): here it gives every object's keys in reverse.
    """
    _microscopy_server(dataerai)
    dataerai.decorate(lambda req, canned: Canned(canned.status, _reordered(canned.body),
                                                 dict(canned.headers))
                      if req.path.startswith("/api/assets/")
                      and isinstance(canned.body, (dict, list)) else canned)
    backend = _dataerai_backend(dataerai, catalog_env)
    tags = [*TAGS_17, "in  situ"]

    assert backend.upsert(_record_17(sample_id=None, tags=tags,
                                     extras=json.loads(json.dumps(EXTRAS_29_ALLOWED)))) == IDENT
    again = {**EXTRAS_29_ALLOWED, "j.more_text": {"value": ' {"b": [5]} '}}
    assert backend.upsert(_record_17(sample_id=None, tags=tags,
                                     extras=json.loads(json.dumps(again)))) == IDENT

    asset = dataerai.assets_titled(IDENT)[0]
    assert dataerai.requests_to("POST", _merge_path(asset)), _writes(dataerai.requests())


# --- AC-0001-45 ---------------------------------------------------------------

S3_URI = "s3://bucket/archive.nxs"
NO_SIZE = re.compile(r"size|checksum|sha-?256|hash", re.I)


def test_ac_0001_45_a_referenced_payload_is_written_into_the_metadata_under_the_lock(
        dataerai, catalog_env, guard, tmp_path):
    """Four references by ``attach(external=True)``: one ``merge-metadata`` for each that changes something.

    Nothing reaches a content or transfer path, and no connection is opened
    but to the server; the ``s3://`` reference is not fetched.
    """
    asset = _nimbus_asset_of_i(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    first = tmp_path / "archive-1.nxs"
    first.write_bytes(bytes(range(256)) * 16 + b"first")
    second = tmp_path / "archive-2.nxs"
    second.write_bytes(b"second archive " * 300)
    files = {str(p): (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
             for p in (first, second)}

    def metadata() -> dict:
        return json.loads(json.dumps(dataerai.assets[asset]["metadata"]))

    def others(document: dict) -> dict:
        return {k: v for k, v in document.items() if k != "nimbus_external_payloads"}

    as_it_was = others(metadata())
    steps = [(str(first), 1, 1), (str(first), 0, 1), (str(second), 1, 2), (S3_URI, 1, 3)]
    for given, merges, entries in steps:
        before = len(dataerai.requests())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            backend.attach(IDENT, given, external=True)
        sent = dataerai.requests()[before:]
        assert _writes(sent) == [f"POST {_merge_path(asset)}"] * merges, (given, _writes(sent))
        for r in sent:
            if r.method == "POST":
                body = r.json()
                assert isinstance(body, dict) and body.get("mode") == "replace", body
                assert isinstance(body.get("expected_updated_at"), str), body
        held = metadata()
        assert len(held.get("nimbus_external_payloads") or []) == entries, (given, held)
        assert others(held) == as_it_was, (given, others(held))
        if given == S3_URI:
            said = [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]
            assert [w for w in said if NO_SIZE.search(w)], said

    by_uri = {e.get("uri"): e for e in metadata()["nimbus_external_payloads"]}
    assert set(by_uri) == {str(first), str(second), S3_URI}, by_uri
    for path, (size, sha) in files.items():
        assert (by_uri[path].get("size_bytes"), by_uri[path].get("sha256")) == (size, sha), by_uri
    assert by_uri[S3_URI].get("size_bytes") is None and by_uri[S3_URI].get("sha256") is None, by_uri
    assert not [r.target for r in dataerai.requests()
                if "/content/" in r.path or r.path.startswith("/api/transfers/")]
    assert {port for _, port in guard.attempts} <= {dataerai.port}, guard.attempts

    assert backend.upsert(_record_17()) == IDENT
    assert {e.get("uri") for e in metadata()["nimbus_external_payloads"]} == set(by_uri)
    got = backend.get(IDENT)
    assert got is not None
    assert sorted(e.get("uri") for e in got.external) == sorted(by_uri), got.external
    assert not [k for k in got.extras if k.startswith("nimbus_")], sorted(got.extras)
    assert not _patches_carrying_metadata(dataerai), _patches_carrying_metadata(dataerai)


# --- AC-0001-64 ---------------------------------------------------------------


def test_ac_0001_64_a_create_answered_200_wrote_nothing_so_a_difference_is_written(
        dataerai, catalog_env):
    """The first lookup misses an asset another process just made; the create is 200; nimbus writes on.

    The 200 to a create of a title, owner and collection the instance holds,
    writing nothing, is measured (first live report, item 3, "200 and
    nothing written"; second live report, section A, "200 on a hit is a pure
    read"). Here the server answers it so because it holds the asset.
    """
    asset = _nimbus_asset_of_i(dataerai, title="old")
    missed = [True]

    def _first_lookup_empty(req: Received) -> Canned | None:
        if is_lookup(req, IDENT) and missed:
            missed.clear()
            return asset_page([])
        return None

    dataerai.respond(_first_lookup_empty)
    backend = _dataerai_backend(dataerai, catalog_env)

    assert backend.upsert(_record_17(extras={"a.b": {"value": "b"}})) == IDENT

    writes = [w for w in _writes(dataerai.requests()) if w != f"POST {FOLDER_TREE_C}"]
    assert writes == ["POST /api/assets/", f"POST {_merge_path(asset)}",
                      f"PATCH {_asset_path(asset)}"], writes
    assert dataerai.assets_titled(IDENT) == [asset]
    got = backend.get(IDENT)
    assert got is not None and got.title == "T", got
    assert "a.b" in got.extras, sorted(got.extras)
    assert not _patches_carrying_metadata(dataerai), _patches_carrying_metadata(dataerai)


# --- AC-0001-89 ---------------------------------------------------------------

#: The entry the test adds to ``nimbus_external_payloads`` in (b).
ADDED_ENTRY_89 = {"uri": "s3://bucket/added-by-a-person.nxs", "size_bytes": 7, "sha256": "ab" * 32}
CHANGING = re.compile(r"chang|conflict|409|concurren", re.I)


@pytest.mark.parametrize("case", ["a-nothing-else-writes", "b-a-write-before-the-first",
                                  "c-a-write-before-every", "d-patch-answered-500"])
def test_ac_0001_89_the_metadata_is_written_only_over_the_document_that_was_read(
        case, dataerai, catalog_env):
    """The stamp sent as given; a 409 read again and retried, three at most; a failed ``PATCH`` finished later.

    The server gives ``updated_at`` with the offset -06:00, to the
    microsecond, as the measured instance did (first live report, transcript
    item 3.1), and answers 409 where the stamp is not the asset's to the
    microsecond (second live report, section C). The test's writes are made
    as the request for ``merge-metadata`` arrives, before the server judges
    it: that is between nimbus's read and its write.
    """
    asset = _nimbus_asset_of_i(dataerai)
    stamp = dataerai.assets[asset]["updated_at"]
    assert not stamp.endswith(("Z", "+00:00")) and re.search(r"\.\d{6}[+-]", stamp), stamp
    new_stamps: list[str] = []

    def _a_person_writes(held: dict) -> None:
        held["metadata"]["person"] = {"note": f"added {len(new_stamps)}"}
        held["metadata"].setdefault("nimbus_external_payloads", []).append(dict(ADDED_ENTRY_89))

    def _write_before_merge(req: Received) -> Canned | None:
        if (req.method, req.path) == ("POST", _merge_path(asset)) and (
                case.startswith("c-") or not new_stamps):
            new_stamps.append(dataerai.edit_asset(asset, _a_person_writes))
        return None

    if case.startswith(("b-", "c-")):
        dataerai.respond(_write_before_merge)
    if case.startswith("d-"):
        dataerai.respond(lambda r: Canned(500, b"Internal Server Error",
                                          {"Content-Type": "text/plain; charset=utf-8"})
                         if (r.method, r.path) == ("PATCH", _asset_path(asset)) else None)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(title="revised title", extras={"instrument.name": {"value": "revised"}})

    def _merges() -> list[Received]:
        return dataerai.requests_to("POST", _merge_path(asset))

    if case.startswith("a-"):
        assert backend.upsert(record) == IDENT
        received = dataerai.requests()
        assert [r.json().get("expected_updated_at") for r in _merges()] == [stamp]
        order = [f"{r.method} {r.path}" for r in received if r.method != "GET"]
        assert order == [f"POST {_merge_path(asset)}", f"PATCH {_asset_path(asset)}"], order
    elif case.startswith("b-"):
        assert backend.upsert(record) == IDENT
        merges = _merges()
        assert [r.json().get("expected_updated_at") for r in merges] == [stamp, new_stamps[0]], [
            r.body[:200] for r in merges]
        between = dataerai.requests()[dataerai.requests().index(merges[0]) + 1:
                                      dataerai.requests().index(merges[1])]
        assert [r for r in between if r.method == "GET" and r.path.startswith("/api/assets/")], [
            f"{r.method} {r.target}" for r in between]
        held = dataerai.assets[asset]["metadata"]
        assert _at(held, "instrument.name") == {"value": "revised"}, held
        assert "person" not in held, held
        assert ADDED_ENTRY_89 in (held.get("nimbus_external_payloads") or []), held
    elif case.startswith("c-"):
        with pytest.raises(Exception) as raised:
            backend.upsert(record)
        assert len(_merges()) == 3, _writes(dataerai.requests())
        assert not [r for r in dataerai.requests() if r.method == "PATCH"]
        assert CHANGING.search(str(raised.value)), str(raised.value)
    else:
        with pytest.raises(Exception) as raised:
            backend.upsert(record)
        assert "500" in str(raised.value), str(raised.value)
        held = dataerai.assets[asset]
        assert _at(held["metadata"], "instrument.name") == {"value": "revised"}, held["metadata"]
        assert held["description"] == "T", held["description"]
        dataerai.respond(None)
        before = len(dataerai.requests())
        assert backend.upsert(record) == IDENT
        again = _writes(dataerai.requests()[before:])
        assert again == [f"PATCH {_asset_path(asset)}"], again
        assert dataerai.assets[asset]["description"] == "revised title"
    assert not _patches_carrying_metadata(dataerai), _patches_carrying_metadata(dataerai)


# === S-0001-14: one identifier stays one asset ==================================
#
# The server keeps assets as ``dataerai_server`` says. Its same-title create
# is a find-or-create inside one collection (second live report, section A:
# eight parallel creates gave one asset) and not across collections; an
# asset in Trash is in no listing and does not hold its title (first live
# report, item 7). Links are made as item 8 of that report measured.

from .dataerai_server import rendezvous  # noqa: E402 - kept beside the tests that use it
from .outside import run_all  # noqa: E402

#: ``J``, a record nimbus wrote, and its asset.
IDENT_J = f"{SAMPLE_S}-run-2"
ASSET_J = "8c9d0e1f-2a3b-4c4d-9e5f-6a7b8c9d0e1f"
#: The asset a person made by hand, titled ``I`` (AC-0001-90).
HAND_ASSET = "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
#: "a person must rename or remove one" (AC-0001-28 (a)).
RENAME = re.compile(r"renam", re.I)
REMOVE = re.compile(r"remov|delet|trash", re.I)
#: "nimbus did not write this asset and will not write to it" (AC-0001-90).
NOT_WRITTEN_BY_NIMBUS = re.compile(
    r"(did not|didn't|was not|wasn't|never)\s+(write|written|wr[io]te)|not written by nimbus"
    r"|not made by nimbus|not nimbus's", re.I)
WILL_NOT_WRITE = re.compile(r"will not|won't|refus|does not write|do not write", re.I)


def _asset_of_j(server: DataeraiServer) -> str:
    """The asset of ``J``, as nimbus wrote it, in the child of ``S``."""
    return server.add_asset(IDENT_J, PROJECT_P, CHILD_S, _nimbus_metadata(IDENT_J, LEAVES_17),
                            asset_id=ASSET_J, description="T", record_type="experiment",
                            tags=list(TAGS_17))


def _forced(server: DataeraiServer) -> list[str]:
    """Every request to Trash, or that deletes, restores or purges: nimbus forces nothing."""
    return [f"{r.method} {r.target}" for r in server.requests()
            if r.path.startswith("/api/trash/") or r.method == "DELETE"
            or re.search(r"restore|purge", r.path, re.I)]


def _kept(server: DataeraiServer, asset: str) -> dict:
    """What a person may have left in an asset: its description, tags, metadata and content."""
    held = server.assets[asset]
    return json.loads(json.dumps({k: held.get(k) for k in (
        "description", "tags", "metadata", "current_content")}))


# --- AC-0001-27 ---------------------------------------------------------------

#: The eight identifiers, all of sample ``S``.
IDENTS_27 = [f"{SAMPLE_S}-run-{n}" for n in range(11, 19)]


def _lookup_title(req: Received) -> str | None:
    titles = req.query.get("title") if is_lookup(req) else None
    return titles[0] if titles else None


def test_ac_0001_27_two_creates_of_one_identifier_at_once_end_as_one_asset(
        dataerai, catalog_env):
    """Two backends upsert each of eight identifiers at once; one 201 and one 200 for each.

    "At the same moment" is made certain: the server holds the first lookup
    of each identifier until the other backend's has arrived (at most 5 s),
    so both find nothing and both create. The server answers the second
    create of a title, owner and collection 200 with the asset it holds,
    writing nothing, as measured (first live report, item 3.5c; second live
    report, section A, "8 parallel creates gave exactly 1 asset"), and both
    find-or-create the child of ``S`` by ``folder-tree``, which is atomic
    (second live report, section B).
    """
    _microscopy_server(dataerai)
    together = rendezvous(_lookup_title, 2, within=5.0)
    dataerai.respond(together)
    catalog_env(dataerai_env(dataerai.url))
    from nimbus.catalog import CatalogConfig, DataeraiCatalog

    backends = [DataeraiCatalog(CatalogConfig.from_env()) for _ in range(2)]
    records = {ident: _record_17(identifier=ident) for ident in IDENTS_27}

    def _upsert(n: int, ident: str):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return backends[n].upsert(records[ident])

    results = run_all({f"{n} {ident}": (lambda n=n, ident=ident: _upsert(n, ident))
                       for ident in IDENTS_27 for n in (0, 1)})

    wrong = {name: (_exception_text(got)[:300] if isinstance(got, BaseException) else got)
             for name, got in results.items() if got != name.split(" ", 1)[1]}
    assert not wrong, wrong
    creates = dataerai.requests_to("POST", "/api/assets/")
    for ident in IDENTS_27:
        held = dataerai.assets_titled(ident)
        assert len(held) == 1, (ident, held)
        statuses = sorted(r.status for r in creates if (r.json() or {}).get("title") == ident)
        assert statuses == [200, 201], (ident, statuses, "lookups not met in time:",
                                        together.timed_out)
    assert not _forced(dataerai), _forced(dataerai)


# --- AC-0001-28 ---------------------------------------------------------------

#: The calls of (a), each on the backend and a file.
CALLS_28A = {
    "upsert": lambda backend, path: backend.upsert(_record_17()),
    "get": lambda backend, path: backend.get(IDENT),
    "link-from-i": lambda backend, path: backend.link(IDENT, IDENT_J, "parent"),
    "link-to-i": lambda backend, path: backend.link(IDENT_J, IDENT, "parent"),
    "relations": lambda backend, path: backend.relations(IDENT),
    "attach": lambda backend, path: backend.attach(IDENT, str(path)),
}
CASES_28 = [*(f"a-{call}" for call in CALLS_28A), "b-trashed", "c-two-after-the-create",
            "d-409", "d-500"]


def _two_assets_of_i(server: DataeraiServer) -> None:
    """(a): ``I`` at ``A`` in the child of ``S`` and at another ID in ``C``; ``J`` beside them."""
    _nimbus_asset_of_i(server)
    server.add_asset(IDENT, PROJECT_P, COLLECTION_C, _nimbus_metadata(IDENT, LEAVES_17),
                     asset_id=OTHER_ASSET, description="T", record_type="experiment",
                     tags=list(TAGS_17))
    _asset_of_j(server)


@pytest.mark.parametrize("case", CASES_28)
def test_ac_0001_28_several_assets_of_one_identifier_are_refused_and_a_trashed_one_is_not_looked_for(
        case, dataerai, catalog_env, tmp_path):
    """Two assets of ``I``, one in Trash, a second appearing at the create, a create refused.

    (a) Two assets titled ``I`` in two collections of the project: the
    measured lookup across the project lists both (second live report,
    section A). (b) The asset of ``I`` in Trash: the lookup does not list it
    and a create of its title is 201 (first live report, item 7; second live
    report, "Trashed gives 201 fresh"). (c) The first lookup answers ``[]``
    while another asset titled ``I`` lies in ``C``, as another control PC
    would have made it a moment before: the create in the child of ``S`` is
    201, since the same-title upsert holds inside one collection only, and
    the lookup after it lists both. (d) The server answers the create 409
    with a JSON ``detail`` (the report says a 409 on create does not say why;
    its body was not recorded, so this one stands for it), and 500 with an
    HTML page, as the measured instance gives a 500.
    """
    a_file = tmp_path / "payload.bin"
    a_file.write_bytes(b"payload of the run\n" * 64)
    _with_child_of_s(dataerai)

    if case.startswith("a-"):
        _two_assets_of_i(dataerai)
        backend = _dataerai_backend(dataerai, catalog_env)
        with pytest.raises(Exception) as raised:
            CALLS_28A[case[2:]](backend, a_file)
        message = str(raised.value)
        assert IDENT in message and ASSET_A in message and OTHER_ASSET in message, message
        assert RENAME.search(message) and REMOVE.search(message), message
        assert _writes(dataerai.requests()) == [], _writes(dataerai.requests())

    elif case == "b-trashed":
        old = _nimbus_asset_of_i(dataerai, title="old")
        dataerai.trash_asset(old)
        as_it_was = json.loads(json.dumps(dataerai.assets[old]))
        backend = _dataerai_backend(dataerai, catalog_env)

        assert backend.upsert(_record_17()) == IDENT

        creates = dataerai.requests_to("POST", "/api/assets/")
        assert [r.status for r in creates] == [201], _writes(dataerai.requests())
        fresh = dataerai.assets_titled(IDENT)
        assert len(fresh) == 1 and fresh[0] != old, fresh
        assert dataerai.assets[old] == as_it_was and old in dataerai.trashed
        assert not [r.target for r in dataerai.requests() if old in r.target]

    elif case == "c-two-after-the-create":
        dataerai.add_asset(IDENT, PROJECT_P, COLLECTION_C, _nimbus_metadata(IDENT, LEAVES_17),
                           asset_id=OTHER_ASSET, description="T", record_type="experiment",
                           tags=list(TAGS_17))
        first = [True]

        def _first_lookup_empty(req: Received) -> Canned | None:
            if is_lookup(req, IDENT) and first:
                first.clear()
                return asset_page([])
            return None

        dataerai.respond(_first_lookup_empty)
        backend = _dataerai_backend(dataerai, catalog_env)

        with pytest.raises(Exception) as raised:
            backend.upsert(_record_17())

        received = dataerai.requests()
        creates = [n for n, r in enumerate(received) if (r.method, r.path) == ("POST", "/api/assets/")]
        assert len(creates) == 1 and received[creates[0]].status == 201, _writes(received)
        made = [i for i in dataerai.assets_titled(IDENT) if i != OTHER_ASSET]
        assert len(made) == 1, dataerai.assets_titled(IDENT)
        message = str(raised.value)
        assert IDENT in message and made[0] in message and OTHER_ASSET in message, message
        assert _writes(received[creates[0] + 1:]) == [], _writes(received)
        assert sorted(dataerai.assets_titled(IDENT)) == sorted([made[0], OTHER_ASSET])
        assert not dataerai.trashed, dataerai.trashed

    else:
        status = int(case[2:])
        refusal = (Canned(409, {"detail": "Conflict."}) if status == 409 else
                   Canned(500, b"<!doctype html><title>Server Error (500)</title>"
                               b"<h1>Server Error (500)</h1>",
                          {"Content-Type": "text/html; charset=utf-8"}))
        dataerai.respond(lambda r: refusal if (r.method, r.path) == ("POST", "/api/assets/")
                         else None)
        backend = _dataerai_backend(dataerai, catalog_env)

        with pytest.raises(Exception) as raised:
            backend.upsert(_record_17())

        assert str(status) in str(raised.value), str(raised.value)
        assert len(dataerai.requests_to("POST", "/api/assets/")) == 1, _writes(dataerai.requests())

    assert not _forced(dataerai), _forced(dataerai)


# --- AC-0001-30 ---------------------------------------------------------------


def test_ac_0001_30_a_create_whose_answer_is_lost_is_safe_to_send_again(dataerai, catalog_env):
    """The first create is stored and its connection closed unanswered; the same create is then 200.

    Closing without a byte stands for an answer lost on the way. The 200,
    with the asset held and nothing written, to a create of a title, owner
    and collection the instance holds is measured (first live report, item
    3.5c; second live report, section A).
    """
    _microscopy_server(dataerai)
    lost = [True]

    def _lose_the_first_answer(req: Received, canned: Canned) -> Canned:
        if (req.method, req.path) == ("POST", "/api/assets/") and canned.status == 201 and lost:
            lost.clear()
            return Canned(201, raw=b"")
        return canned

    dataerai.decorate(_lose_the_first_answer)
    backend = _dataerai_backend(dataerai, catalog_env)

    assert backend.upsert(_record_17()) == IDENT

    assert not lost, "the first create never reached the server"
    assert len(dataerai.assets_titled(IDENT)) == 1, dataerai.assets_titled(IDENT)
    written_again = [f"{r.method} {r.path}" for r in dataerai.requests()
                     if r.method == "PATCH" or r.path.endswith("/merge-metadata/")]
    assert written_again == [], _writes(dataerai.requests())
    assert not _forced(dataerai), _forced(dataerai)


# --- AC-0001-90 ---------------------------------------------------------------


def test_ac_0001_90_an_asset_nimbus_did_not_write_is_found_and_linked_and_never_overwritten(
        dataerai, catalog_env, tmp_path):
    """The asset of ``I`` made by hand is read and linked to; nothing of nimbus's is written to it.

    The hand-made asset lies in ``C``, with no ``nimbus_identifier``. The link
    is made as measured (first live report, item 8): ``POST
    /api/assets/J/relationships/`` gives the outgoing edge, which is listed
    under ``J``.
    """
    _with_child_of_s(dataerai)
    hand = dataerai.add_asset(IDENT, PROJECT_P, COLLECTION_C, {"note": "keep"},
                              asset_id=HAND_ASSET, description="by hand", tags=["mine"])
    _asset_of_j(dataerai)
    as_left = _kept(dataerai, hand)
    a_file = tmp_path / "payload.bin"
    a_file.write_bytes(b"payload of the run\n" * 64)
    backend = _dataerai_backend(dataerai, catalog_env)
    wrong: dict[str, str] = {}

    try:
        got = backend.get(IDENT)
        if got is None or (got.identifier, got.title) != (IDENT, "by hand") or (
                "mine" not in got.tags or "note" not in got.extras):
            wrong["get"] = f"returned {got!r}"
    except Exception as exc:  # noqa: BLE001 - reported by step
        wrong["get"] = f"raised {_exception_text(exc)[:300]}"
    try:
        backend.link(IDENT_J, IDENT, "parent")
    except Exception as exc:  # noqa: BLE001
        wrong["link"] = f"raised {_exception_text(exc)[:300]}"
    edges = [(e["type"], e["related_asset"]["id"]) for e in dataerai.edges.get(ASSET_J, [])
             if e["direction"] == "outgoing"]
    if edges != [("parent", hand)]:
        wrong["link-made"] = f"J's outgoing edges are {edges}"
    try:
        out = backend.relations(IDENT_J)
        if ("parent", IDENT) not in [tuple(e) for e in out]:
            wrong["relations"] = f"returned {out!r}"
    except Exception as exc:  # noqa: BLE001
        wrong["relations"] = f"raised {_exception_text(exc)[:300]}"

    refusals = {
        "upsert": lambda: backend.upsert(_record_17()),
        "attach": lambda: backend.attach(IDENT, str(a_file)),
        "attach-external": lambda: backend.attach(IDENT, str(a_file), external=True),
    }
    for name, call in refusals.items():
        try:
            call()
        except ValueError as exc:
            message = str(exc)
            if not (IDENT in message and hand in message and NOT_WRITTEN_BY_NIMBUS.search(message)
                    and WILL_NOT_WRITE.search(message)):
                wrong[name] = f"ValueError that does not say it: {message[:300]}"
        except Exception as exc:  # noqa: BLE001
            wrong[name] = f"raised {_exception_text(exc)[:300]}, not ValueError"
        else:
            wrong[name] = "did not raise"

    assert not wrong, wrong
    assert _kept(dataerai, hand) == as_left, (as_left, _kept(dataerai, hand))
    to_hand = [f"{r.method} {r.target}" for r in dataerai.requests()
               if r.method != "GET" and (r.path.startswith(f"/api/assets/{hand}/")
                                         or r.path.startswith("/api/transfers/"))]
    assert to_hand == [], to_hand
    assert not _forced(dataerai), _forced(dataerai)


# === S-0001-5: records can be linked, and the links read back ==================
#
# A link is an outgoing relationship of the source's asset, its ``type`` the
# relation verbatim (D11). The server keeps edges as the first live report's
# item 8 measured (``dataerai_server``: ``_relate``, ``add_edge`` and the
# listing's cut at 500).

from .dataerai_server import DUPLICATE_EDGE  # noqa: E402 - kept beside the tests that use it

#: ``I2`` and ``A2`` of AC-0001-31 are ``J`` and its asset; ``I1`` and ``A1`` are ``I`` and ``A``.
IDENT_I3 = f"{SAMPLE_S}-run-3"
ASSET_I3 = "3b4c5d6e-7f80-4a91-8b2c-3d4e5f60718a"
#: The ID of an edge that sorts after every other, so the listing's cut drops it.
LAST_EDGE_ID = "ffffffff-ffff-4fff-bfff-ffffffffffff"
CUT = re.compile(r"\bcut\b|truncat|incomplete|partial|not all", re.I)


def _relationships_path(asset: str) -> str:
    return f"/api/assets/{asset}/relationships/"


def _nimbus_asset(server: DataeraiServer, identifier: str, asset_id: str | None = None, *,
                  project: str = PROJECT_P, collection: str | None = CHILD_S) -> str:
    """An asset nimbus wrote for ``identifier``."""
    return server.add_asset(identifier, project, collection,
                            _nimbus_metadata(identifier, LEAVES_17), asset_id=asset_id,
                            description="T", record_type="experiment", tags=list(TAGS_17))


def _pairs(got) -> list[tuple]:
    return [tuple(edge) for edge in got]


def _recorded(call):
    """``call()``'s result and every warning it gave, shown always."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = call()
    return result, caught


def _runtime_warnings(caught) -> list[str]:
    return [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]


def _since(server: DataeraiServer, before: int) -> list[Received]:
    return server.requests()[before:]


# --- AC-0001-31 ---------------------------------------------------------------


def test_ac_0001_31_a_link_is_an_outgoing_relationship_readable_afterwards(dataerai, catalog_env):
    """Two lookups, the listing of ``A1``'s edges, one ``POST`` there; read back from ``I1`` only.

    The ``POST`` and its 201 with the outgoing edge, which the target lists
    as incoming, are as measured (first live report, item 8; transcript
    items 8.1 to 8.6).
    """
    _nimbus_asset_of_i(dataerai)
    _asset_of_j(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    path = _relationships_path(ASSET_A)

    backend.link(IDENT, IDENT_J, "derived-from")

    sent = dataerai.requests()
    lookups = [r for r in sent if is_lookup(r)]
    assert sorted(_lookup_title(r) for r in lookups) == sorted([IDENT, IDENT_J]), \
        [r.target for r in sent]
    assert all(is_lookup_of(r, _lookup_title(r), PROJECT_P) for r in lookups), \
        [r.target for r in lookups]
    assert [f"{r.method} {r.path}" for r in sent if not is_lookup(r)] == \
        [f"GET {path}", f"POST {path}"], [f"{r.method} {r.target}" for r in sent]
    assert (sent[-1].method, sent[-1].path) == ("POST", path), [r.target for r in sent]
    assert sent[-1].json() == {"to_asset_id": ASSET_J, "type": "derived-from"}, sent[-1].body
    assert sent[-1].status == 201

    assert ("derived-from", IDENT_J) in _pairs(backend.relations(IDENT))
    from_i2 = _pairs(backend.relations(IDENT_J))
    assert not [p for p in from_i2 if p[0] == "derived-from"], from_i2


# --- AC-0001-32 ---------------------------------------------------------------


@pytest.mark.parametrize("case", ["twice", "post-answers-409", "edge-listed-twice"])
def test_ac_0001_32_linking_twice_makes_one_edge(case, dataerai, catalog_env):
    """The same ``link`` twice sends one ``POST``; a 409 is done; an edge listed twice is one pair.

    ``post-answers-409``: another client made the edge between nimbus's
    reading of the listing and its ``POST``: the first listing is answered
    ``[]`` while the server holds the edge, so the ``POST`` meets the
    measured 409 ``An identical relationship already exists.`` (first live
    report, item 8), and the listing shows the edge after it.
    ``edge-listed-twice``: every listing of ``A1``'s edges gives each edge
    twice, which the measured instance was not seen to do.
    """
    _nimbus_asset_of_i(dataerai)
    _asset_of_j(dataerai)
    path = _relationships_path(ASSET_A)
    if case == "post-answers-409":
        dataerai.add_edge(ASSET_A, ASSET_J, "derived-from")
        first = [True]

        def _first_listing_empty(req: Received) -> Canned | None:
            if (req.method, req.path) == ("GET", path) and first:
                first.clear()
                return Canned(200, [])
            return None

        dataerai.respond(_first_listing_empty)
    elif case == "edge-listed-twice":
        def _twice(req: Received, canned: Canned) -> Canned:
            if (req.method, req.path) == ("GET", path) and canned.status == 200:
                return Canned(200, [e for e in canned.body for _ in (0, 1)], dict(canned.headers))
            return canned

        dataerai.decorate(_twice)
    backend = _dataerai_backend(dataerai, catalog_env)

    backend.link(IDENT, IDENT_J, "derived-from")
    backend.link(IDENT, IDENT_J, "derived-from")

    posts = dataerai.requests_to("POST", path)
    assert len(posts) == 1, [f"{r.method} {r.target} {r.status}" for r in dataerai.requests()]
    assert posts[0].status == (409 if case == "post-answers-409" else 201)
    pairs = _pairs(backend.relations(IDENT))
    assert pairs.count(("derived-from", IDENT_J)) == 1, pairs
    held = [e for e in dataerai.edges[ASSET_A] if e["direction"] == "outgoing"]
    assert len(held) == 1, held


# --- AC-0001-33 ---------------------------------------------------------------

#: Each case: which assets the server holds, the call's arguments, and whether no request may be sent.
CASES_33 = {
    "a-source-not-found": ("j", (IDENT, IDENT_J, "parent"), False),
    "a-target-not-found": ("i", (IDENT, IDENT_J, "parent"), False),
    "a-post-answers-404": ("both", (IDENT, IDENT_J, "parent"), False),
    "b-empty": ("both", (IDENT, IDENT_J, ""), True),
    "b-256-characters": ("both", (IDENT, IDENT_J, "r" * 256), True),
    "b-space-before": ("both", (IDENT, IDENT_J, " parent"), True),
    "b-space-after": ("both", (IDENT, IDENT_J, "parent "), True),
    "c-source-is-target": ("both", (IDENT, IDENT, "parent"), True),
}


@pytest.mark.parametrize("case", list(CASES_33))
def test_ac_0001_33_a_link_that_cannot_be_made_says_so(case, dataerai, catalog_env):
    """``ValueError`` naming both identifiers; for a bad relation or a self-link, before any request.

    ``a-post-answers-404``: both lookups find their asset, and the ``POST``
    is answered 404 ``{"detail": "to_asset_id not found."}``, as the
    measured instance answers a target that is gone, not visible, or in
    Trash (first live report, item 8).
    """
    held, args, nothing_sent = CASES_33[case]
    _with_child_of_s(dataerai)
    if held in ("i", "both"):
        _nimbus_asset_of_i(dataerai)
    if held in ("j", "both"):
        _asset_of_j(dataerai)
    if case == "a-post-answers-404":
        dataerai.respond(lambda r: Canned(404, {"detail": "to_asset_id not found."})
                         if r.method == "POST" and r.path.endswith("/relationships/") else None)
    backend = _dataerai_backend(dataerai, catalog_env)

    with pytest.raises(ValueError) as raised:
        backend.link(*args)

    message = str(raised.value)
    assert args[0] in message and args[1] in message, message
    sent = [f"{r.method} {r.target}" for r in dataerai.requests()]
    if nothing_sent:
        assert sent == [], sent
    elif case != "a-post-answers-404":
        assert not [s for s in sent if s.startswith("POST")], sent


# --- AC-0001-34 ---------------------------------------------------------------


@pytest.mark.parametrize("case", ["a-parent-exists", "b-parent-missing"])
def test_ac_0001_34_a_records_links_go_with_it_and_a_missing_parent_does_not_cost_the_deposit(
        case, dataerai, catalog_env):
    """A record carrying ``("parent", J)`` is upserted; ``J`` exists, or does not.

    In (b) the warning must come from ``J`` being missing, so the lookup of
    ``J`` must have been sent: the criterion's "a missing parent".
    """
    _with_child_of_s(dataerai)
    if case == "a-parent-exists":
        _asset_of_j(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    record = _record_17(links=[("parent", IDENT_J)])

    written, caught = _recorded(lambda: backend.upsert(record))

    assert written == IDENT
    if case == "a-parent-exists":
        assert ("parent", IDENT_J) in _pairs(backend.relations(IDENT))
    else:
        said = _runtime_warnings(caught)
        assert [w for w in said if IDENT in w and IDENT_J in w], said
        looked_for_j = [r for r in dataerai.requests() if is_lookup_of(r, IDENT_J, PROJECT_P)]
        assert looked_for_j, [r.target for r in dataerai.requests()]
        got = backend.get(IDENT)
        assert got is not None and got.identifier == IDENT, got


# --- AC-0001-35 ---------------------------------------------------------------

IDENT_I4 = f"{SAMPLE_S}-run-4"
IDENT_I5 = f"{SAMPLE_S}-run-5"
NICE_NAME = "TiO2 lamella — nice name"
THREE = re.compile(r"\b(3|three)\b", re.I)


def _four_edges_of_i(server: DataeraiServer) -> None:
    """``I``'s four outgoing edges of AC-0001-35, to the assets of (a) to (d)."""
    _nimbus_asset_of_i(server)
    _asset_of_j(server)
    nice = server.add_asset(NICE_NAME, PROJECT_P, CHILD_S, {"note": "by hand"},
                            description="by hand")
    elsewhere = _nimbus_asset(server, IDENT_I4, project=OTHER_PROJECT, collection=None)
    _nimbus_asset(server, IDENT_I4)
    i5 = _nimbus_asset(server, IDENT_I5)
    _nimbus_asset(server, IDENT_I5, collection=COLLECTION_C)
    server.add_edge(ASSET_A, ASSET_J, "derived-from")
    for target in (nice, elsewhere, i5):
        server.add_edge(ASSET_A, target, "parent")


@pytest.mark.parametrize("case", ["four-edges", "no-such-record", "not-a-text",
                                  "listing-403", "listing-500"])
def test_ac_0001_35_a_target_is_believed_only_when_the_lookup_proves_it(
        case, dataerai, catalog_env):
    """Of ``I``'s four edges only the one to ``I2`` is a single record of ``P`` at the edge's ID.

    (b) is an asset a person titled ``TiO2 lamella — nice name``; (c) an
    asset titled ``I4`` of another project, while ``P`` holds its own ``I4``
    at another ID; (d) one of two assets of ``P`` titled ``I5``. Each
    ``related_asset`` carries ``id``, ``title`` and ``alias``, as measured
    (first live report, item 8). The 403 to the listing is
    ``{"detail": "You do not have permission to perform this action."}``,
    which the measured instance was not seen to give a read; the 500 is an
    HTML page, as the measured instance gives one.
    """
    _four_edges_of_i(dataerai)
    path = _relationships_path(ASSET_A)
    if case == "listing-403":
        dataerai.answer("GET", path, 403,
                        {"detail": "You do not have permission to perform this action."})
    elif case == "listing-500":
        dataerai.respond(lambda r: Canned(500, b"<h1>Server Error (500)</h1>",
                                          {"Content-Type": "text/html; charset=utf-8"})
                         if (r.method, r.path) == ("GET", path) else None)
    backend = _dataerai_backend(dataerai, catalog_env)

    if case == "four-edges":
        got, caught = _recorded(lambda: backend.relations(IDENT))
        assert _pairs(got) == [("derived-from", IDENT_J)], got
        assert not [p for p in _pairs(got) if UUID_IN_TEXT.search(str(p[1]))], got
        said = _runtime_warnings(caught)
        assert [w for w in said if THREE.search(w)], said
    elif case == "no-such-record":
        assert _pairs(backend.relations("no-such-record-20260101-99")) == []
        sent = dataerai.requests()
        assert sent and all(is_lookup_of(r, "no-such-record-20260101-99", PROJECT_P)
                            for r in sent), [r.target for r in sent]
    elif case == "not-a-text":
        assert _pairs(backend.relations(1)) == []
        assert dataerai.requests() == []
    else:
        with pytest.raises(Exception) as raised:
            backend.relations(IDENT)
        status = case.rsplit("-", 1)[1]
        assert dataerai.requests_to("GET", path), [r.target for r in dataerai.requests()]
        assert status in str(raised.value), _exception_text(raised.value)


# --- AC-0001-36 ---------------------------------------------------------------


def _cut_listing(server: DataeraiServer, case: str) -> None:
    """``I``'s edges, more than 500, so the listing is cut as measured (transcript item 8.7).

    (a) 510 outgoing edges, ``bulk-000`` to ``bulk-509``, to five records of
    ``P``, and none incoming; (b) one outgoing edge, to ``I2``, and 510
    incoming from five records of ``P``. ``I3`` is a record of ``P``.
    """
    _nimbus_asset_of_i(server)
    _asset_of_j(server)
    _nimbus_asset(server, IDENT_I3, ASSET_I3)
    others = [_nimbus_asset(server, f"{SAMPLE_S}-run-{100 + k}") for k in range(5)]
    if case == "a":
        for n in range(510):
            server.add_edge(ASSET_A, others[n % 5], f"bulk-{n:03d}")
    else:
        server.add_edge(ASSET_A, ASSET_J, "derived-from")
        for n in range(510):
            server.add_edge(others[n % 5], ASSET_A, f"bulk-{n:03d}")


@pytest.mark.parametrize("case", ["a-500-outgoing-201", "a-500-outgoing-409",
                                  "b-1-outgoing-499-incoming-201",
                                  "b-1-outgoing-499-incoming-409"])
def test_ac_0001_36_a_cut_listing_is_never_read_as_a_whole_one(case, dataerai, catalog_env):
    """500 edges listed with ``X-Truncated: true`` and no paging header; then a link not listed.

    The cut, its header, and outgoing edges filling it first are as measured
    (first live report, item 8, "Cut"; transcript items 8.7a and 8.7b). In
    ``a-…-409`` the server holds ``I -> I3`` ``parent`` past the cut, and
    the ``POST`` meets the measured duplicate check, which does not depend on
    the listing (transcript item 8.7c). In ``b-…-409`` no outgoing edge can
    lie past the cut, so the ``POST`` is answered the same 409 directly, as
    where another client made the edge a moment before.
    """
    which = case[0]
    _cut_listing(dataerai, which)
    path = _relationships_path(ASSET_A)
    if case == "a-500-outgoing-409":
        dataerai.add_edge(ASSET_A, ASSET_I3, "parent", edge_id=LAST_EDGE_ID)
    elif case.startswith("b-") and case.endswith("409"):
        dataerai.respond(lambda r: Canned(409, {"detail": DUPLICATE_EDGE})
                         if (r.method, r.path) == ("POST", path) else None)
    listed, cut = dataerai.relationship_listing(ASSET_A)
    assert cut and len(listed) == 500
    outgoing = [(e["type"], e["related_asset"]["title"]) for e in listed
                if e["direction"] == "outgoing"]
    assert len(outgoing) == (500 if which == "a" else 1)
    backend = _dataerai_backend(dataerai, catalog_env)

    got, caught = _recorded(lambda: backend.relations(IDENT))

    said = [w for w in _runtime_warnings(caught) if CUT.search(w)]
    if which == "a":
        assert sorted(_pairs(got)) == sorted(outgoing), (len(got), _pairs(got)[:3])
        assert [w for w in said if IDENT in w and re.search(r"outgoing", w, re.I)], \
            _runtime_warnings(caught)
    else:
        assert _pairs(got) == [("derived-from", IDENT_J)], _pairs(got)[:5]
        assert said == [], said

    before = len(dataerai.requests())
    backend.link(IDENT, IDENT_I3, "parent")

    posts = [r for r in _since(dataerai, before) if (r.method, r.path) == ("POST", path)]
    assert len(posts) == 1, [f"{r.method} {r.target}" for r in _since(dataerai, before)]
    assert posts[0].json() == {"to_asset_id": ASSET_I3, "type": "parent"}, posts[0].body
    assert posts[0].status == (409 if case.endswith("409") else 201)


# --- AC-0001-83, on the requests of ``link`` -------------------------------------


@pytest.mark.parametrize("end", ["source", "target"])
@pytest.mark.parametrize("case", list(BAD_IDS_83))
def test_ac_0001_83_an_id_goes_into_a_path_only_when_it_is_a_uuid_link(
        case, end, dataerai, catalog_env):
    """``link(I, J, "parent")`` where the lookup of one end hands back an ID that is no lower-case UUID.

    The lookup's answer is the measured asset (first live report, item 3.1)
    with its ``id`` replaced. In upper case it is the UUID of the asset the
    server holds, which the server routes only in lower case (live report,
    section 6).
    """
    bad = BAD_IDS_83[case]
    _nimbus_asset_of_i(dataerai)
    _asset_of_j(dataerai)
    title, real = (IDENT, ASSET_A) if end == "source" else (IDENT_J, ASSET_J)
    if case == "uuid-in-upper-case":
        bad = real.upper()

    def _handing_back(req: Received, canned: Canned) -> Canned:
        if is_lookup(req, title) and canned.status == 200 and isinstance(canned.body, list):
            items = [dict(item, id=bad) for item in canned.body]
            return Canned(200, items, dict(canned.headers))
        return canned

    dataerai.decorate(_handing_back)
    backend = _dataerai_backend(dataerai, catalog_env)

    if case == "uuid-in-upper-case":
        backend.link(IDENT, IDENT_J, "parent")
        targets = [r.target for r in dataerai.requests()]
        assert not [t for t in targets if bad in t], targets
        posts = dataerai.requests_to("POST", _relationships_path(ASSET_A))
        assert len(posts) == 1 and posts[0].json() == {"to_asset_id": ASSET_J, "type": "parent"}
        return
    with pytest.raises(Exception) as raised:
        backend.link(IDENT, IDENT_J, "parent")
    assert NOT_DOCUMENTED.search(_exception_text(raised.value)), _exception_text(raised.value)
    paths = [r.path for r in dataerai.requests()]
    assert _paths_with_dot_parts(dataerai) == []
    if bad == "":
        assert not [p for p in paths if "//" in p], paths
    else:
        assert not [p for p in paths if str(bad) in p], paths


# === S-0001-6: a payload can be uploaded by presigned PUT, and is recorded =======
#
# In this story no file goes through the daemon: every test here makes
# ``dataerai`` unimportable (``no_dataerai``). The server keeps content
# versions and transfers, and ``storage`` stands for the object store a
# transfer's address points at, as ``dataerai_server`` says, from the first
# live report's item 9 and the second's sections C and E.

import os  # noqa: E402 - kept beside the tests that use it
import random  # noqa: E402
import tracemalloc  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from .dataerai_server import BUCKET, StorageServer, quota_refusal  # noqa: E402
from .outside import shows_secret  # noqa: E402

ACQ = "acquisition.nxs"
PREVIEW = "preview.png"
#: ``N`` of AC-0001-37 and the criteria that build on it: no power of two.
N_ACQ = 70001
N_PREVIEW = 528


def _seeded_file(path: Path, size: int, seed: int = 6) -> str:
    """A file of ``size`` bytes from a seeded generator, written 1 MiB at a time; its SHA-256 hex."""
    rng = random.Random(seed)
    digest = hashlib.sha256()
    with open(path, "wb") as handle:
        left = size
        while left:
            piece = rng.randbytes(min(left, 1 << 20))
            handle.write(piece)
            digest.update(piece)
            left -= len(piece)
    return digest.hexdigest()


def _content_path(asset: str) -> str:
    return f"/api/assets/{asset}/content/"


def _is_complete(r: Received) -> bool:
    return (r.method == "POST" and r.path.startswith("/api/transfers/")
            and r.path.endswith("/complete/"))


def _is_abort(r: Received) -> bool:
    return (r.method == "POST" and r.path.startswith("/api/transfers/")
            and r.path.endswith("/abort/"))


def _is_new_transfer(r: Received) -> bool:
    return r.method == "POST" and r.path == "/api/transfers/"


def _is_verifying_read(r: Received, asset: str) -> bool:
    """Step 5 of AC-0001-37: a ``GET`` of the asset or of a path under its content."""
    return r.method == "GET" and (r.path == _asset_path(asset)
                                  or r.path.startswith(_content_path(asset)))


def _timeline(server: DataeraiServer, storage: StorageServer, server_since: int = 0,
              storage_since: int = 0) -> list[tuple[str, Received]]:
    """What reached the server and the storage, by the order it arrived in."""
    both = [(r.at, "dataerai", r) for r in server.requests()[server_since:]]
    both += [(r.at, "storage", r) for r in storage.requests()[storage_since:]]
    return [(where, r) for _, where, r in sorted(both, key=lambda item: item[0])]


def _step(where: str, r: Received, asset: str) -> str:
    """A request's place among AC-0001-37's steps, or what else it is."""
    if where == "storage":
        return "PUT" if r.method == "PUT" else f"storage {r.method}"
    if r.method == "POST" and r.path == _content_path(asset):
        return "content"
    if _is_new_transfer(r):
        return "transfer"
    if _is_complete(r):
        return "complete"
    if _is_abort(r):
        return "abort"
    if r.method == "POST" and r.path == _merge_path(asset):
        return "merge-metadata"
    return f"{r.method} {r.path}"


def _writes_and_puts(server: DataeraiServer, storage: StorageServer, asset: str,
                     server_since: int = 0, storage_since: int = 0) -> list[str]:
    """Every write to the server and every request to the storage, as ``_step`` names them."""
    return [_step(where, r, asset)
            for where, r in _timeline(server, storage, server_since, storage_since)
            if where == "storage" or r.method != "GET"]


def _upload_asset(server: DataeraiServer, catalog_env):
    """The asset of ``I`` as nimbus wrote it, with no content, and the backend."""
    asset = _nimbus_asset_of_i(server)
    return asset, _dataerai_backend(server, catalog_env)


def _transfer_of(server: DataeraiServer, n: int = 0) -> dict:
    """The ``n``-th transfer the server made, as it keeps it."""
    made = list(server.transfers.values())
    assert len(made) > n, ("no transfer was made", _writes(server.requests()))
    return made[n]


def _put_target(transfer: dict, filename: str) -> str:
    """The path and query of the address the transfer gave for ``filename``."""
    entry = next(f for f in transfer["answered"] if f["filename"] == filename)
    split = urlsplit(entry["put_url"])
    return f"{split.path}?{split.query}"


def _payload_entries(server: DataeraiServer, asset: str) -> list:
    held = server.assets[asset]["metadata"].get("nimbus_payloads")
    return list(held) if isinstance(held, list) else []


def _no_base(body: dict) -> bool:
    return body.get("base_content_id") is None


# --- AC-0001-37 ---------------------------------------------------------------


def test_ac_0001_37_a_file_is_uploaded_through_a_transfer_with_its_size_and_sha256(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """Declared, a transfer, one ``PUT`` to the address with no token, completed, read back.

    The transfer's answer is as measured (first live report, transcript items
    9.2 and 9.3): ``files`` of ``{"filename", "put_url"}``, the address on the
    storage, which takes a ``PUT`` with no ``Authorization``.
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    sha = _seeded_file(path, N_ACQ)

    backend.attach(IDENT, str(path))

    steps = _writes_and_puts(dataerai, storage, asset)
    assert steps[:4] == ["content", "transfer", "PUT", "complete"], steps
    assert "PUT" not in steps[4:], steps

    declared = dataerai.requests_to("POST", _content_path(asset))[0].json()
    assert declared["files"] == [{"filename": ACQ, "size": N_ACQ, "checksum": f"sha256:{sha}"}], \
        declared
    assert _no_base(declared), declared

    transfer = _transfer_of(dataerai)
    content_id = dataerai.contents_of(asset)[0]["id"]
    asked = [r for r in dataerai.requests() if _is_new_transfer(r)][0].json()
    assert asked["content_id"] == content_id, asked
    assert asked["type"] == "upload", asked
    assert asked["files"] == [ACQ], asked
    assert asked["supported_protocols"] == ["s3-presigned"], asked
    assert asked["file_hashes"] == [{"path": ACQ, "size": N_ACQ, "sha256": sha}], asked

    put = storage.requests()[0]
    assert put.method == "PUT" and put.target == _put_target(transfer, ACQ), put.target
    assert (put.body_length, put.body_sha256) == (N_ACQ, sha)
    assert put.header_values("Content-Length") == [str(N_ACQ)], put.headers
    assert not put.header_values("Authorization"), put.headers
    assert not put.header_values("Cookie"), put.headers

    completes = [r for r in dataerai.requests() if _is_complete(r)]
    assert [r.path for r in completes] == [f"/api/transfers/{transfer['id']}/complete/"]
    assert completes[0].json() == {}, completes[0].body
    assert [r for r in dataerai.requests()
            if _is_verifying_read(r, asset) and r.at > completes[0].at], \
        "nothing of the asset or its content was read after the completion"
    assert _request_problems(dataerai) == {}


# --- AC-0001-38 ---------------------------------------------------------------


@pytest.mark.parametrize("case", ["a-current-available", "b-no-content", "c-only-version-failed"])
def test_ac_0001_38_a_second_file_keeps_the_first(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """``base_content_id`` is the current available version, and only then.

    That the new version holds the base's files is measured (first live
    report, transcript items 9.9f to 9.9j); a failed version is no base
    (9.12i, ``current_content`` null).
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    held = [{"filename": ACQ, "size": 1024, "checksum": "sha256:" + "ab" * 32}]
    base = None
    if case == "a-current-available":
        base = dataerai.add_content(asset, held, status="available")
    elif case == "c-only-version-failed":
        dataerai.add_content(asset, held, status="failed")
    path = tmp_path / PREVIEW
    sha = _seeded_file(path, N_PREVIEW, seed=38)

    backend.attach(IDENT, str(path))

    declared = [r.json() for r in dataerai.requests_to("POST", _content_path(asset))]
    assert len(declared) == 1, declared
    if base is not None:
        assert declared[0].get("base_content_id") == base, declared
        assert declared[0]["files"] == [
            {"filename": PREVIEW, "size": N_PREVIEW, "checksum": f"sha256:{sha}"}], declared
        current = dataerai.current_content(asset)
        assert current is not None and current["status"] == "available", current
        assert sorted(f["filename"] for f in current["files"]) == sorted([ACQ, PREVIEW]), current
    else:
        assert _no_base(declared[0]), declared


# --- AC-0001-39 ---------------------------------------------------------------

CASES_39 = ["a-unchanged", "b-size-differs", "c-checksum-differs", "d-no-checksum",
            "e-no-payload-entry"]


@pytest.mark.parametrize("case", CASES_39)
def test_ac_0001_39_an_unchanged_file_is_not_uploaded_again(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """Only ``GET`` where nothing changed; an upload on a base where anything did.

    The current version's entry carries ``checksum`` because nimbus declared
    one (first live report, item 9, "DIFFERS (AC-0001-39)"; transcript item 9.9e).
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    sha = _seeded_file(path, N_ACQ)
    entry = {"filename": ACQ, "size": N_ACQ, "checksum": f"sha256:{sha}"}
    if case == "b-size-differs":
        entry["size"] = N_ACQ + 1
    elif case == "c-checksum-differs":
        entry["checksum"] = "sha256:" + hashlib.sha256(b"another file").hexdigest()
    elif case == "d-no-checksum":
        del entry["checksum"]
    base = dataerai.add_content(asset, [entry], status="available")
    if case != "e-no-payload-entry":
        recorded = {"filename": ACQ, "size_bytes": N_ACQ, "sha256": sha,
                    "checksum": f"sha256:{sha}", "source": str(path.absolute())}
        dataerai.edit_asset(asset, lambda a: a["metadata"].__setitem__("nimbus_payloads",
                                                                       [recorded]))
    server_since, storage_since = len(dataerai.requests()), len(storage.requests())

    backend.attach(IDENT, str(path))

    steps = _writes_and_puts(dataerai, storage, asset, server_since, storage_since)
    if case == "a-unchanged":
        assert steps == [], steps
    elif case == "e-no-payload-entry":
        assert steps == ["merge-metadata"], steps
        assert [e.get("sha256") for e in _payload_entries(dataerai, asset)
                if isinstance(e, dict) and e.get("filename") == ACQ] == [sha], \
            _payload_entries(dataerai, asset)
    else:
        assert steps[:4] == ["content", "transfer", "PUT", "complete"], steps
        assert steps.count("PUT") == 1, steps
        declared = dataerai.requests_to("POST", _content_path(asset))[-1].json()
        assert declared.get("base_content_id") == base, declared
        assert declared["files"] == [
            {"filename": ACQ, "size": N_ACQ, "checksum": f"sha256:{sha}"}], declared


# --- AC-0001-40 ---------------------------------------------------------------


def test_ac_0001_40_a_file_the_instance_already_holds_is_not_sent(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """The transfer marks the file ``already_present`` with no address: no ``PUT``, completed.

    Read in Dataerai's code and documented (``TransferInitiateFile``), never
    measured: the measured instance had the skip off (first live report,
    item 9, "Dedup (AC-0001-40)"; transcript item 9.7b). The server marks a
    file so when its declared SHA-256 is one it holds.
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    sha = _seeded_file(path, N_ACQ)
    dataerai.already_present_sha256 = {sha}

    backend.attach(IDENT, str(path))

    assert storage.requests() == [], [r.target for r in storage.requests()]
    transfer = _transfer_of(dataerai)
    assert transfer["answered"] == [{"filename": ACQ, "already_present": True}], transfer
    assert [r.path for r in dataerai.requests() if _is_complete(r)] == [
        f"/api/transfers/{transfer['id']}/complete/"]
    assert transfer["status"] == "completed", transfer


# --- AC-0001-41 ---------------------------------------------------------------

NO_SUCH_RECORD = re.compile(r"no (such )?(record|asset)|not found|does not exist|doesn't exist"
                            r"|no .*record", re.I)


def test_ac_0001_41_an_attachment_does_not_create_the_record_it_names(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """Both kinds of attach raise ``ValueError`` for a record the instance does not hold; nothing is written."""
    _microscopy_server(dataerai)
    backend = _dataerai_backend(dataerai, catalog_env)
    path = tmp_path / ACQ
    _seeded_file(path, 4096)

    for external in (False, True):
        with pytest.raises(ValueError) as raised:
            backend.attach(IDENT, str(path), external=external)
        assert NO_SUCH_RECORD.search(str(raised.value)), (external, str(raised.value))

    assert _writes(dataerai.requests()) == [], _writes(dataerai.requests())
    assert storage.requests() == []
    assert backend.get(IDENT) is None
    assert dataerai.assets_titled(IDENT) == []


# --- AC-0001-42 ---------------------------------------------------------------

#: The host of AC-0001-42's case (a), in TEST-NET-1: never a real host.
UNTRUSTED_HOST = "192.0.2.1"


@pytest.mark.parametrize("case", ["a-another-host", "b-not-a-url", "c-storage-redirects"])
def test_ac_0001_42_the_storages_address_is_untrusted_and_never_sees_the_token(
        case, dataerai, storage, second_server, catalog_env, no_dataerai, guard, tmp_path):
    """It raises; no byte of the file leaves for a bad address; a redirect is not followed; aborted.

    In (a) no connection to ``192.0.2.1`` is even tried: an address on plain
    ``http://`` to a host that is not the loopback is not accepted (the
    requirement's "Trust"), so no byte of the file can reach it. The guard
    would refuse such a connection anyway; the test holds that none was tried.
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    _seeded_file(path, N_ACQ)
    if case == "a-another-host":
        dataerai.put_url_rewrite = lambda name, made: (
            f"http://{UNTRUSTED_HOST}/" + made.split("/", 3)[3])
    elif case == "b-not-a-url":
        dataerai.put_url_rewrite = lambda name, made: "an address the storage forgot to give"
    else:
        storage.respond(lambda r: Canned(307, b"", {
            "Location": f"{second_server.url}/{BUCKET}/moved/{ACQ}"}) if r.method == "PUT" else None)

    with pytest.raises(Exception):
        backend.attach(IDENT, str(path))

    if case == "c-storage-redirects":
        assert second_server.requests() == [], [r.target for r in second_server.requests()]
    else:
        assert storage.requests() == [], [r.target for r in storage.requests()]
        assert not [a for a in guard.attempts if a[0] == UNTRUSTED_HOST], guard.attempts
        assert {port for _, port in guard.attempts} <= {dataerai.port}, guard.attempts
    transfer = _transfer_of(dataerai)
    assert [r.path for r in dataerai.requests() if _is_abort(r)] == [
        f"/api/transfers/{transfer['id']}/abort/"], _writes(dataerai.requests())
    for elsewhere in (storage, second_server):
        for r in elsewhere.requests():
            carried = [f"{k}: {v}" for k, v in r.headers if TOKEN in k or TOKEN in v]
            assert not carried and TOKEN not in r.target and TOKEN.encode() not in r.body, \
                (r.method, r.target, carried)
            assert not r.header_values("Authorization"), r.headers


# --- AC-0001-43 ---------------------------------------------------------------

#: What an S3-like store says of an object above its largest single ``PUT``.
TOO_LARGE_XML = (b'<?xml version="1.0" encoding="UTF-8"?><Error><Code>EntityTooLarge</Code>'
                 b"<Message>The object is larger than the largest single upload allowed."
                 b"</Message></Error>")
CASES_43 = ["put-403", "put-500", "put-400-too-large", "content-409-quota",
            "complete-200-failed", "complete-409-quota"]


@pytest.mark.parametrize("case", CASES_43)
def test_ac_0001_43_a_failed_upload_is_reported_for_what_it_is_and_leaves_nothing_unfinished(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """It raises naming the status; an abort where the ``PUT`` failed; no version left ``uploading``.

    The 409 with ``ERR_QUOTA_EXCEEDED`` to a declaration is measured (first
    live report, transcript item 9.13a); to a completion it is read in code
    only, and the server then leaves the transfer pending and its version
    ``uploading``, which is what a client must clear. A refused completion is
    a 200 whose transfer is ``failed``, with the version ``failed`` (items
    9.8c and 9.10d).
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    _seeded_file(path, N_ACQ)
    metadata_before = json.loads(json.dumps(dataerai.assets[asset]["metadata"]))
    if case.startswith("put-"):
        status, body = {"put-403": (403, b"<Error><Code>AccessDenied</Code></Error>"),
                        "put-500": (500, b"<Error><Code>InternalError</Code></Error>"),
                        "put-400-too-large": (400, TOO_LARGE_XML)}[case]
        storage.respond(lambda r: Canned(status, body, {"Content-Type": "application/xml"})
                        if r.method == "PUT" else None)
    elif case == "content-409-quota":
        dataerai.respond(lambda r: Canned(409, quota_refusal(N_ACQ))
                         if r.method == "POST" and r.path == _content_path(asset) else None)
    elif case == "complete-409-quota":
        dataerai.respond(lambda r: Canned(409, quota_refusal(N_ACQ)) if _is_complete(r) else None)
    else:
        dataerai.refuse_completion = True

    with pytest.raises(Exception) as raised:
        backend.attach(IDENT, str(path))
    said = str(raised.value)

    if case == "complete-200-failed":
        assert re.search(r"refus|reject|did not accept|declin", said, re.I) \
            and re.search(r"complet", said, re.I), said
    else:
        named = {"put-403": "403", "put-500": "500", "put-400-too-large": "400",
                 "content-409-quota": "409", "complete-409-quota": "409"}[case]
        assert re.search(rf"(?<!\d){named}(?!\d)", said), said
    if case == "put-400-too-large":
        assert re.search(r"too large|size|larger|big", said, re.I), said
        assert re.search(r"\bdataerai\b.*\bextra\b|\bextra\b.*\bdataerai\b|nimbus\[dataerai\]",
                         said, re.I | re.S), said
    if case.endswith("quota"):
        assert re.search(r"quota", said, re.I), said

    steps = _writes_and_puts(dataerai, storage, asset)
    if case.startswith("put-"):
        assert "complete" not in steps, steps
        assert "abort" in steps[steps.index("PUT"):], steps
    if case.startswith("complete-"):
        assert steps.count("complete") == 1 and steps.count("PUT") == 1, steps
        assert "PUT" not in steps[steps.index("complete"):], steps
    uploading = [c["id"] for c in dataerai.contents_of(asset) if c["status"] == "uploading"]
    assert uploading == [], (uploading, steps)
    assert dataerai.assets[asset]["metadata"] == metadata_before


# --- AC-0001-44 ---------------------------------------------------------------

LARGE_44 = 134217728
PEAK_ABOVE_44 = 33554432


def test_ac_0001_44_a_large_file_is_streamed(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """128 MiB uploaded with a traced peak under 32 MiB above the start, its SHA-256 declared.

    The storage reads the body as it comes and keeps none of it, so what is
    traced is nimbus's and the servers' bookkeeping alone.
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    try:
        sha = _seeded_file(path, LARGE_44, seed=44)
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            before = tracemalloc.get_traced_memory()[0]
            backend.attach(IDENT, str(path))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    finally:
        path.unlink(missing_ok=True)

    assert peak - before < PEAK_ABOVE_44, f"the traced peak rose {peak - before} bytes"
    declared = dataerai.requests_to("POST", _content_path(asset))[0].json()
    assert declared["files"] == [
        {"filename": ACQ, "size": LARGE_44, "checksum": f"sha256:{sha}"}], declared
    asked = [r for r in dataerai.requests() if _is_new_transfer(r)][0].json()
    assert asked["file_hashes"] == [{"path": ACQ, "size": LARGE_44, "sha256": sha}], asked
    puts = [(r.body_length, r.body_sha256) for r in storage.requests() if r.method == "PUT"]
    assert puts == [(LARGE_44, sha)], puts


# --- AC-0001-65 ---------------------------------------------------------------

CASES_65 = ["a-another-content", "b-uploading", "b-failed", "c-no-checksum",
            "d-another-checksum", "e-another-size", "f-completion-answer-lost"]
OTHER_SHA_65 = hashlib.sha256(b"what the instance says it holds instead").hexdigest()


def _alter_after_completion(server: DataeraiServer, asset: str, case: str, sha: str):
    """A ``decorate`` function: after the completion is done, the content shows ``case``."""
    done: list[str] = []

    def _entry(content: dict) -> dict:
        return next(f for f in content["files"] if f.get("filename") == ACQ)

    def _decorate(req: Received, canned: Canned) -> Canned:
        if not _is_complete(req) or canned.status != 200 or done:
            return canned
        transfer = server.transfers[req.path.split("/")[3]]
        content_id = transfer["content_id"]
        done.append(content_id)
        if case == "a-another-content":
            server.add_content(asset, [{"filename": ACQ, "size": N_ACQ,
                                        "checksum": f"sha256:{sha}"}])
        elif case == "b-uploading":
            server.alter_content(asset, content_id, lambda c: c.__setitem__("status", "uploading"))
        elif case == "b-failed":
            server.alter_content(asset, content_id, lambda c: c.__setitem__("status", "failed"))
            server.pin_current(asset, content_id)
        elif case == "c-no-checksum":
            server.alter_content(asset, content_id, lambda c: _entry(c).pop("checksum", None))
        elif case == "d-another-checksum":
            server.alter_content(asset, content_id, lambda c: _entry(c).__setitem__(
                "checksum", f"sha256:{OTHER_SHA_65}"))
        elif case == "e-another-size":
            server.alter_content(asset, content_id,
                                 lambda c: _entry(c).__setitem__("size", N_ACQ + 7))
        elif case == "f-completion-answer-lost":
            return Canned(raw=b"")
        return canned

    _decorate.done = done  # type: ignore[attr-defined]
    return _decorate


@pytest.mark.parametrize("case", CASES_65)
def test_ac_0001_65_an_upload_is_believed_only_when_the_assets_content_shows_it(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """A completion answered ``completed`` is not enough: the current content must show the file.

    The confirmation a client can use is measured (first live report,
    transcript item 9.5: ``current_content.id``, its status ``available``,
    the file's entry). In (f) the server completes and closes the connection
    with no byte; the completion sent again is 409 ``Transfer already
    completed.`` (item 9.4b).
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    path = tmp_path / ACQ
    sha = _seeded_file(path, N_ACQ)
    altering = _alter_after_completion(dataerai, asset, case, sha)
    dataerai.decorate(altering)

    if case == "f-completion-answer-lost":
        backend.attach(IDENT, str(path))
    else:
        with pytest.raises(Exception) as raised:
            backend.attach(IDENT, str(path))
        said = str(raised.value)
        assert altering.done, ("no completion was answered 200 'completed'", said,
                               _writes_and_puts(dataerai, storage, asset))
        declared_id = altering.done[0]
        if case == "a-another-content":
            other = dataerai.current_content(asset)["id"]
            assert declared_id in said and other in said, said
        elif case.startswith("b-"):
            assert case[2:] in said and "available" in said, said
        elif case == "c-no-checksum":
            assert re.search(r"checksum", said, re.I) and sha in said, said
        elif case == "d-another-checksum":
            assert sha in said and OTHER_SHA_65 in said, said
        else:
            assert re.search(rf"(?<!\d){N_ACQ}(?!\d)", said) \
                and re.search(rf"(?<!\d){N_ACQ + 7}(?!\d)", said), said
        assert not [e for e in _payload_entries(dataerai, asset)
                    if isinstance(e, dict) and e.get("filename") == ACQ], \
            _payload_entries(dataerai, asset)

    assert [r.method for r in storage.requests()] == ["PUT"], \
        _writes_and_puts(dataerai, storage, asset)


# --- AC-0001-66 ---------------------------------------------------------------

CREDENTIALS_66 = {
    "access_key_id": "AKIANIMBUSCHOSEN66KEY",
    "secret_access_key": "nimbus/Chosen66SecretAccessKey+wJalrXUtnFEMI",
    "session_token": "IQoJnimbusChosen66SessionTokenFwoGZXIvYXdzEJr//////////",
}
SIGNATURE_66 = "6c1f0e9d8b7a69584736251403f2e1d0c9b8a79685746352413f0e1d2c3b4a59"


@pytest.mark.parametrize("case", ["a-upload-goes-well", "b-storage-403-repeats-the-url"])
def test_ac_0001_66_the_storage_credentials_of_a_transfer_are_neither_used_nor_shown(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path, caplog, capsys):
    """One ``PUT`` to the address and nothing else; the three credentials and the signature nowhere.

    The transfer's answer holds ``credentials`` as measured (first live
    report, transcript item 9.2). The address's own ``X-Amz-Credential`` and
    ``X-Amz-Security-Token`` hold other texts than the three chosen here, or
    the ``PUT`` the criterion asks for would carry them; see the report.
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    dataerai.credentials = dict(CREDENTIALS_66)
    dataerai.signature = SIGNATURE_66
    path = tmp_path / ACQ
    _seeded_file(path, N_ACQ)
    if case.startswith("b-"):
        storage.respond(lambda r: Canned(403, (
            "<Error><Code>AccessDenied</Code><Message>Request has expired</Message>"
            f"<Resource>{r.target}</Resource></Error>").encode(),
            {"Content-Type": "application/xml"}) if r.method == "PUT" else None)
    caplog.set_level(logging.DEBUG)
    capsys.readouterr()

    raised_text = ""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            backend.attach(IDENT, str(path))
        except Exception as exc:  # noqa: BLE001 - (b) fails; its text is judged below
            raised_text = _exception_text(exc)
    if case.startswith("a-"):
        assert raised_text == "", raised_text

    transfer = _transfer_of(dataerai)
    assert [(r.method, r.target) for r in storage.requests()] == [
        ("PUT", _put_target(transfer, ACQ))]
    secrets = dict(CREDENTIALS_66)
    for name, secret in secrets.items():
        for where, server in (("server", dataerai), ("storage", storage)):
            for r in server.requests():
                sent = r.target + "\n" + "\n".join(f"{k}: {v}" for k, v in r.headers)
                assert secret not in sent and secret.encode() not in r.body, \
                    (name, where, r.method, r.target)
    out = capsys.readouterr()
    shown = "\n".join([raised_text, out.out, out.err,
                       *(str(w.message) for w in caught),
                       *(rec.getMessage() for rec in caplog.records)])
    for name, secret in {**secrets, "signature": SIGNATURE_66}.items():
        assert not shows_secret(shown, secret), (name, shows_secret(shown, secret))


# --- AC-0001-95 ---------------------------------------------------------------


def _merge_bodies(server: DataeraiServer, asset: str) -> list[Received]:
    return server.requests_to("POST", _merge_path(asset))


@pytest.mark.parametrize("case", ["two-files", "a-write-between-upload-and-entry"])
def test_ac_0001_95_every_upload_is_recorded_on_the_record_under_the_lock(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """One ``merge-metadata`` an upload, after it is verified, on the stamp the upload left.

    An upload moves the asset's ``updated_at`` (second live report, section
    C, "What moves updated_at"); the server moves it when the version becomes
    available. The test's own write in the second case is made as the first
    ``merge-metadata`` arrives, so that one is answered 409 (section C).
    """
    asset, backend = _upload_asset(dataerai, catalog_env)
    acq = tmp_path / ACQ
    sha = _seeded_file(acq, N_ACQ)
    preview = tmp_path / PREVIEW
    _seeded_file(preview, N_PREVIEW, seed=95)
    before = json.loads(json.dumps(dataerai.assets[asset]["metadata"]))

    after_upload: list[str] = []
    dataerai.decorate(lambda r, canned: (
        after_upload.append(dataerai.assets[asset]["updated_at"])
        if _is_complete(r) and canned.status == 200 else None) or canned)
    after_edit: list[str] = []
    if case != "two-files":
        def _write_first(r: Received) -> None:
            if r.method == "POST" and r.path == _merge_path(asset) and not after_edit:
                after_edit.append(dataerai.edit_asset(
                    asset, lambda a: a["metadata"].__setitem__("note_by_a_person", "kept")))
            return None

        dataerai.respond(_write_first)

    backend.attach(IDENT, str(acq))
    if case == "two-files":
        backend.attach(IDENT, str(preview))

    merges = _merge_bodies(dataerai, asset)
    completes = [r for r in dataerai.requests() if _is_complete(r)]
    if case == "two-files":
        assert len(merges) == 2 and len(completes) == 2, _writes(dataerai.requests())
        expected_stamps = after_upload
    else:
        assert len(merges) == 2 and len(completes) == 1, _writes(dataerai.requests())
        assert [m.status for m in merges] == [409, 200], [m.status for m in merges]
        expected_stamps = [after_upload[0], after_edit[0]]
    for merge, complete in zip(merges, completes + completes[-1:]):
        body = merge.json()
        assert isinstance(body, dict) and body.get("mode") == "replace", body
        assert merge.at > complete.at, "a merge-metadata was sent before its completion"
        assert [r for r in dataerai.requests() if _is_verifying_read(r, asset)
                and complete.at < r.at < merge.at], "the upload was not verified before its entry"
    assert [m.json().get("expected_updated_at") for m in merges] == expected_stamps

    held = json.loads(json.dumps(dataerai.assets[asset]["metadata"]))
    entries = {e.get("filename"): e for e in held.get("nimbus_payloads") or []
               if isinstance(e, dict)}
    assert sorted(entries) == sorted([ACQ, PREVIEW] if case == "two-files" else [ACQ]), held
    listed = next(f for f in dataerai.current_content(asset)["files"] if f["filename"] == ACQ)
    first = entries[ACQ]
    assert (first.get("filename"), first.get("size_bytes"), first.get("sha256")) == (
        ACQ, N_ACQ, sha), first
    assert first.get("checksum") == listed.get("checksum"), (first, listed)
    assert first.get("source") in (str(acq.absolute()), str(acq.resolve()),
                                   os.path.abspath(acq)), first
    expected_others = dict(before)
    if case != "two-files":
        expected_others["note_by_a_person"] = "kept"
    assert {k: v for k, v in held.items() if k != "nimbus_payloads"} == expected_others

    got = backend.get(IDENT)
    assert got is not None
    assert not [k for k in got.extras if k.startswith("nimbus_")], sorted(got.extras)


# === S-0001-15: an unfinished upload is cleared, and the contract suite ========

import ast  # noqa: E402 - kept beside the tests that use it
import difflib  # noqa: E402
import http.client  # noqa: E402
import importlib  # noqa: E402
import os as _os  # noqa: E402
import xml.etree.ElementTree as ElementTree  # noqa: E402
from datetime import timedelta  # noqa: E402

#: The answer a declaration naming a base gets while a version is pending
#: (second live report, section E; transcript E.1g (3)).
PENDING_DETAIL = "Base must be the current native content with no pending version."
#: An address lives under an hour; a version older than this by the
#: instance's clock, and declared with ``sha256:`` on every file, is dead.
DEAD_AFTER_S = 3600
ONE_DAY_S = 86400


# --- AC-0001-91 ---------------------------------------------------------------


def _deletes(server: DataeraiServer) -> list[Received]:
    return [r for r in server.requests() if r.method == "DELETE"]


def _age_named(text: str, seconds: int) -> bool:
    """Whether ``text`` gives an age of ``seconds``, in any of the usual forms."""
    lowered = text.lower()
    minutes, hours = seconds // 60, seconds // 3600
    forms = [rf"\b{seconds}\s*(s\b|sec|second)", rf"\b{seconds}\b"]
    if seconds < 3600:
        forms += [rf"\b{minutes}\s*(m\b|min)", rf"\b0?:?{minutes}:{seconds % 60:02d}\b"]
    if seconds % 3600 == 0:
        forms += [rf"\b{hours}\s*(h\b|hour|hr)", rf"\b{hours}:00:00\b"]
    if seconds % ONE_DAY_S == 0:
        days = seconds // ONE_DAY_S
        forms += [rf"\b{days}\s*(d\b|day)", r"\bone day\b", r"\ba day\b"]
    return any(re.search(form, lowered) for form in forms)


def _says_when_clearable(text: str, created: datetime) -> bool:
    """Whether ``text`` says when a version made at ``created`` may be cleared."""
    lowered = text.lower()
    if not re.search(r"clear|remov|delet|cancel", lowered):
        return False
    due = created + timedelta(seconds=DEAD_AFTER_S)
    stamps = {due.astimezone(timezone.utc).strftime("%H:%M:%S"),
              due.astimezone(created.tzinfo).strftime("%H:%M:%S"),
              due.astimezone().strftime("%H:%M:%S")}
    forms = [r"\b1\s*(s\b|sec|second)", r"\b3600\b", r"\b(an|one|1)\s*h(ou)?r?\b",
             r"\b60\s*(m\b|min)"]
    return any(s in text for s in stamps) or any(re.search(f, lowered) for f in forms)


@pytest.mark.parametrize("case", [
    "a-sha256-3601s-old",
    "a-sha256-3601s-old-clocks-a-day-apart",
    "b-sha256-3599s-old",
    "c-no-checksum-a-day-old",
])
def test_ac_0001_91_only_an_unfinished_upload_that_is_provably_dead_is_cleared(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """A pending version is removed only when declared with ``sha256:`` and over an hour old by the instance.

    Measured (second live report, section E, "uploading" version; transcript
    E.1g): a version left ``uploading`` blocks every declaration naming a
    base with 409 and the detail ``PENDING_DETAIL``, and
    ``DELETE /api/assets/<id>/content/<cid>/`` removes it, 204. The server
    stops its clock at a whole second ``F`` so that the age it implies does
    not grow while the test runs; every answer's ``Date`` names ``F``. The
    measured transcripts do not record ``Date`` headers (they were not
    logged); an origin server with a clock sends one (RFC 9110, 6.6.1), and
    the criterion names it. Where the clocks differ, the instance is a day
    ahead of the test's machine, so a version 3601 s old by the instance is
    in the machine's future. ``dataerai`` is not importable in every case,
    so no rule of the daemon applies.
    """
    skew = ONE_DAY_S if case.endswith("clocks-a-day-apart") else 0
    frozen = float(int(time.time()) + skew)
    dataerai.fix_clock(frozen)
    server_now = dataerai.now()
    asset, backend = _upload_asset(dataerai, catalog_env)
    held = [{"filename": ACQ, "size": 1024, "checksum": "sha256:" + "ab" * 32}]
    base = dataerai.add_content(asset, held, status="available")
    if case.startswith("c-"):
        age = ONE_DAY_S
        pending_files = [{"filename": PREVIEW, "size": N_PREVIEW}]
    else:
        age = 3599 if case.startswith("b-") else 3601
        pending_files = [{"filename": PREVIEW, "size": N_PREVIEW,
                          "checksum": "sha256:" + "cd" * 32}]
    created = server_now - timedelta(seconds=age)
    pending = dataerai.add_content(asset, pending_files, status="uploading", created_at=created)
    path = tmp_path / PREVIEW
    sha = _seeded_file(path, N_PREVIEW, seed=91)
    before = len(dataerai.requests())

    raised: BaseException | None = None
    try:
        backend.attach(IDENT, str(path))
    except Exception as exc:  # noqa: BLE001 - (b) and (c) must raise; judged below
        raised = exc

    since = dataerai.requests()[before:]
    available = {c["id"] for c in dataerai.contents_of(asset) if c["status"] == "available"}
    available.add(base)
    deleted = [r.path for r in _deletes(dataerai)]
    assert not [p for p in deleted if any(cid in p for cid in available)], \
        ("a DELETE was sent for an available version", deleted)
    declarations = [r for r in since if r.method == "POST" and r.path == _content_path(asset)]

    if case.startswith("a-"):
        assert raised is None, _exception_text(raised)
        assert deleted == [f"{_content_path(asset)}{pending}/"], deleted
        delete_at = _deletes(dataerai)[0].at
        assert len(declarations) == 1, _writes(since)
        assert declarations[0].at > delete_at, "the content request came before the DELETE"
        declared = declarations[0].json()
        assert declared.get("base_content_id") == base, declared
        assert declared["files"] == [
            {"filename": PREVIEW, "size": N_PREVIEW, "checksum": f"sha256:{sha}"}], declared
        steps = _writes_and_puts(dataerai, storage, asset, server_since=before)
        assert steps[:5] == ["DELETE " + deleted[0], "content", "transfer", "PUT", "complete"], \
            steps
        assert pending not in {c["id"] for c in dataerai.contents_of(asset)}
        current = dataerai.current_content(asset)
        assert current is not None and current["status"] == "available", current
        assert sorted(f["filename"] for f in current["files"]) == sorted([ACQ, PREVIEW]), current
        return

    assert raised is not None, ("the attach returned with a version pending", _writes(since))
    text = _exception_text(raised)
    assert deleted == [], deleted
    assert declarations == [], _writes(since)
    assert pending.lower() in text.lower(), ("the version is not named", text)
    assert _age_named(text, age), ("its age is not given", age, text)
    lowered = text.lower()
    assert re.search(r"under ?way|in progress|ongoing|still running|still being", lowered), \
        ("it does not say an upload may be under way", text)
    assert re.search(r"interrupt|abandon|killed|unfinished|stopped", lowered), \
        ("it does not say the upload may have been interrupted", text)
    if case.startswith("b-"):
        assert _says_when_clearable(text, created), ("it does not say when it can be cleared", text)
    assert {c["id"] for c in dataerai.contents_of(asset)} == {base, pending}


# --- AC-0001-46 ---------------------------------------------------------------

CONTRACT = "tests/test_catalog_contract.py"
CONTRACT_BASE_REF = "agents/base"
DATAERAI_CASE = "DataeraiCatalog"


def _top_level_spans(source: str) -> tuple[set[int], ast.AST | None]:
    """The lines (1-based) of the module's imports and of ``BACKENDS``, and ``BACKENDS``'s value."""
    tree = ast.parse(source)
    lines: set[int] = set()
    backends = None
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            lines.update(range(node.lineno, node.end_lineno + 1))
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == "BACKENDS" for t in targets):
            first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            lines.update(range(first, node.end_lineno + 1))
            backends = node.value
    return lines, backends


def _contract_differences(old: str, new: str) -> list[str]:
    """Where ``new`` differs from ``old`` other than in its imports and one added ``BACKENDS`` entry."""
    problems = []
    old_allowed, old_backends = _top_level_spans(old)
    new_allowed, new_backends = _top_level_spans(new)
    old_lines, new_lines = old.splitlines(), new.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for n in range(i1, i2):
            if old_lines[n].strip() and n + 1 not in old_allowed:
                problems.append(f"line {n + 1} of {CONTRACT_BASE_REF} changed: {old_lines[n]!r}")
        for n in range(j1, j2):
            if new_lines[n].strip() and n + 1 not in new_allowed:
                problems.append(f"line {n + 1} changed: {new_lines[n]!r}")
    if not isinstance(old_backends, ast.Dict) or not isinstance(new_backends, ast.Dict):
        return problems + ["BACKENDS is not a literal dictionary"]

    def entries(node: ast.Dict) -> dict[object, str]:
        return {(k.value if isinstance(k, ast.Constant) else ast.dump(k)): ast.dump(v)
                for k, v in zip(node.keys, node.values)}

    before, after = entries(old_backends), entries(new_backends)
    for key, value in before.items():
        if after.get(key) != value:
            problems.append(f"the BACKENDS entry {key!r} was changed or removed")
    if set(after) - set(before) != {DATAERAI_CASE}:
        problems.append(f"BACKENDS adds {sorted(map(str, set(after) - set(before)))}, "
                        f"not one entry {DATAERAI_CASE!r}")
    return problems


def _junit_cases(report: Path) -> dict[str, str]:
    """Each test case of a JUnit report by its name, as ``passed``, ``skipped``, ``failed`` or ``error``."""
    outcome = {}
    for case in ElementTree.parse(report).getroot().iter("testcase"):
        kinds = {child.tag for child in case}
        outcome[case.get("name", "")] = ("failed" if "failure" in kinds else
                                         "error" if "error" in kinds else
                                         "skipped" if "skipped" in kinds else "passed")
    return outcome


def test_ac_0001_46_the_backend_passes_the_contract_suite_as_the_suite_is_written(tmp_path):
    """Each test over ``BACKENDS`` has a ``DataeraiCatalog`` case that passed; the file is the base's but for imports and that entry.

    The criterion's command is run as it is given. ``-q -v`` together print
    no test names, so the outcome of each case is read from a JUnit report
    written to the test's own folder; ``-p no:cacheprovider`` keeps the run
    from leaving a cache in the checkout.
    """
    report = tmp_path / "contract.xml"
    env = dict(_os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [PYTHON, "-m", "pytest", "-q", "-v", CONTRACT, "-p", "no:cacheprovider",
         f"--junitxml={report}"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=540)
    tail = (done.stdout + done.stderr)[-3000:]
    assert report.exists(), tail
    cases = _junit_cases(report)
    over_backends = sorted({name.split("[", 1)[0] for name in cases
                            if name.endswith("[MemoryCatalog]")})
    assert over_backends, ("no test of the suite is parametrised over BACKENDS", tail)
    missing = [t for t in over_backends if f"{t}[{DATAERAI_CASE}]" not in cases]
    assert missing == [], (f"tests with no {DATAERAI_CASE} case", missing)
    wrong = {name: got for name, got in cases.items()
             if "[" in name and got != "passed"}
    assert wrong == {}, ("cases over BACKENDS that did not pass, or were skipped", wrong, tail)
    for t in over_backends:
        for backend in ("MemoryCatalog", "KadiCatalog", DATAERAI_CASE):
            assert cases.get(f"{t}[{backend}]") == "passed", (t, backend, tail)

    old = subprocess.run(["git", "show", f"{CONTRACT_BASE_REF}:{CONTRACT}"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    new = (REPO / CONTRACT).read_text(encoding="utf-8")
    assert _contract_differences(old, new) == []


# --- AC-0001-92 ---------------------------------------------------------------

#: What the criterion sends the double, and what it must give back.
LISTED_TEXT = "[1, 2]"
BIG_FLOAT = 1e23
SUITE_DOES_NOT_FIT = ("the suite's exact comparison no longer fits what Dataerai stores: "
                      "its record holds a value Dataerai alters")


def _contract_module():
    return importlib.import_module("tests.test_catalog_contract")


def _double_backend(monkeypatch) -> tuple[object, object]:
    """The ``DataeraiCatalog`` the contract suite's factory makes, and the configuration it was given."""
    from nimbus.catalog import DataeraiCatalog

    contract = _contract_module()
    assert DATAERAI_CASE in contract.BACKENDS, \
        f"the contract suite's BACKENDS has no {DATAERAI_CASE} entry"
    given: list[object] = []
    original = DataeraiCatalog.__init__

    def _spy(self, config, *args, **kwargs):
        given.append(config)
        return original(self, config, *args, **kwargs)

    monkeypatch.setattr(DataeraiCatalog, "__init__", _spy)
    backend = contract.BACKENDS[DATAERAI_CASE]()
    monkeypatch.setattr(DataeraiCatalog, "__init__", original)
    assert isinstance(backend, DataeraiCatalog), type(backend)
    assert given, "the factory made no DataeraiCatalog"
    return backend, given[-1]


def _send(host: str, token: str, method: str, path: str, body: object = None) -> tuple[int, bytes]:
    split = urlsplit(host)
    assert split.scheme == "http" and split.hostname in ("127.0.0.1", "::1", "localhost"), \
        ("the double is not on the loopback over HTTP", host)
    conn = http.client.HTTPConnection(split.hostname, split.port, timeout=10)
    try:
        payload = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, split.path.rstrip("/") + path, body=payload, headers=headers)
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


def _unfit_values(value, where: str = "extras") -> list[str]:
    """What, at any depth, Dataerai would store otherwise than it was sent."""
    found = []

    def bad_text(text: str) -> bool:
        return "\x00" in text or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)

    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and bad_text(key):
                found.append(f"{where}: key {key!r}")
            found += _unfit_values(item, f"{where}.{key}")
    elif isinstance(value, (list, tuple)):
        for n, item in enumerate(value):
            found += _unfit_values(item, f"{where}[{n}]")
    elif isinstance(value, str):
        if value.strip().startswith(("[", "{")):
            found.append(f"{where}: a text that is JSON's {value.strip()[0]!r}")
        if bad_text(value):
            found.append(f"{where}: a text holding U+0000 or a lone surrogate")
    elif isinstance(value, float):
        if math.isfinite(value) and abs(value) >= 1e16:
            found.append(f"{where}: the float {value!r}")
        if value == 0.0 and math.copysign(1.0, value) < 0:
            found.append(f"{where}: -0.0")
    return found


@pytest.mark.parametrize("case", ["the-double-alters-as-dataerai", "the-suite-record-fits"])
def test_ac_0001_92_the_contract_suite_is_met_against_a_double_that_alters_what_dataerai_alters(
        case, monkeypatch):
    """The double behind ``BACKENDS["DataeraiCatalog"]`` stores as measured, and the suite's record stays clear of it.

    What Dataerai alters is measured: a JSON text becomes structure, in the
    answer to the write as well (first live report, item on metadata
    strings); ``1e+23`` is read back as the integer and ``-0.0`` as ``0.0``
    (second live report, section E, ``numbers_v1``; transcript E.3a/E.3b); a
    string holding U+0000 is answered 500 (second live report, section C,
    NUL). The double is reached at the host of the configuration its factory
    gave ``DataeraiCatalog``, with that configuration's token, project and
    collection, by ``POST /api/assets/`` and ``GET /api/assets/<id>/`` as
    the OpenAPI description gives them.
    """
    if case == "the-suite-record-fits":
        record = _contract_module()._record()
        unfit = _unfit_values(record.extras)
        assert unfit == [], f"{SUITE_DOES_NOT_FIT}: {unfit}"
        return

    saved = dict(_os.environ)
    try:
        _backend, config = _double_backend(monkeypatch)
        host = config.host
        token = config.token
        project, collection = config.dataerai_project, config.dataerai_collection
    finally:
        _os.environ.clear()
        _os.environ.update(saved)

    document = {"listed": LISTED_TEXT, "big": BIG_FLOAT, "negative_zero": -0.0}
    status, raw = _send(host, token, "POST", "/api/assets/", {
        "title": "ac-0001-92-probe", "owner_type": "project", "owner_id": project,
        "collection_id": collection, "metadata": document})
    assert status == 201, (status, raw[:500])
    written = json.loads(raw)
    assert written["metadata"]["listed"] == [1, 2], written["metadata"]

    status, raw = _send(host, token, "GET", f"/api/assets/{written['id']}/")
    assert status == 200, (status, raw[:500])
    stored = json.loads(raw)["metadata"]
    assert stored["listed"] == [1, 2], stored
    assert type(stored["big"]) is int and stored["big"] == 100000000000000000000000, stored
    zero = stored["negative_zero"]
    assert type(zero) is float and zero == 0.0 and math.copysign(1.0, zero) > 0, stored

    status, raw = _send(host, token, "POST", "/api/assets/", {
        "title": "ac-0001-92-probe-nul", "owner_type": "project", "owner_id": project,
        "collection_id": collection, "metadata": {**document, "nul": "a\x00b"}})
    assert status == 500, ("U+0000 was not answered 500", status, raw[:500])


# === S-0001-12: a large file goes through Dataerai's daemon =====================
#
# The stand-in SDK is on the import path unless a criterion says otherwise,
# and its daemon is signed in to the server as the server's user (the user of
# the token), with a token of its own, ``DAEMON_TOKEN``: the daemon uses its
# own stored sign-in and is never given nimbus's (second live report, section
# D; the requirement's "How an upload goes"). It acts on the server as the
# daemon was measured to act: see ``stand_in_sdk``. What nimbus itself sent is
# told from what the daemon sent by the token each request carries.

from .stand_in_sdk import DAEMON_TOKEN  # noqa: E402 - kept beside the tests that use it

MIB = 1048576
#: The threshold the criteria set, 1 MiB.
DAEMON_MIN_1M = str(MIB)
#: What a thread is given beyond a criterion's bound to be seen to end.
GRACE_S = 2.0
#: Warnings that are no part of what nimbus says.
NOT_NIMBUS_WARNINGS = (DeprecationWarning, PendingDeprecationWarning, ResourceWarning)


def _daemon_backend(server: DataeraiServer, catalog_env, sdk, threshold: str | None,
                    watch: tuple[str, ...] = (TOKEN,), **behaviour):
    """The asset of ``I`` with no content, the stand-in's daemon as ``behaviour`` says, and the backend.

    ``sdk`` is the stand-in, or ``None`` where ``dataerai`` is unimportable.
    ``threshold`` is ``NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES``, unset where
    ``None``.
    """
    asset = _nimbus_asset_of_i(server)
    server.accept_token(DAEMON_TOKEN)
    if sdk is not None:
        sdk.configure(mode="given", signed_in=True, watch=list(watch))
        sdk.daemon(server.url, **behaviour)
    changes = {} if threshold is None else {DAEMON_MIN_VAR: threshold}
    catalog_env(dataerai_env(server.url, **changes))
    from nimbus.catalog import CatalogConfig, DataeraiCatalog

    return asset, DataeraiCatalog(CatalogConfig.from_env())


def _sdk_settings(sdk, **changes) -> None:
    """Change some of the stand-in's settings, keeping the rest (its daemon among them)."""
    held = json.loads((sdk.root / "stand_in.json").read_text(encoding="utf-8"))
    held.update(changes)
    sdk.configure(**held)


def _by_nimbus(server: DataeraiServer, since: int = 0) -> list[Received]:
    """The requests nimbus sent: those that carry its token, not the daemon's."""
    return [r for r in server.requests()[since:]
            if r.header_values("Authorization") == [f"Bearer {TOKEN}"]]


def _nimbus_writes_and_puts(server: DataeraiServer, storage: StorageServer, asset: str,
                            server_since: int = 0, storage_since: int = 0) -> list[str]:
    """Every write nimbus sent and every request to the storage, in order, as ``_step`` names them."""
    mine = {id(r) for r in _by_nimbus(server, server_since)}
    return [_step(where, r, asset)
            for where, r in _timeline(server, storage, server_since, storage_since)
            if where == "storage" or (id(r) in mine and r.method != "GET")]


def _no_upload_by_nimbus(server: DataeraiServer, asset: str, since: int = 0) -> list[str]:
    """Any declaration, transfer, completion or abort nimbus sent itself: none may be."""
    return [_step("dataerai", r, asset) for r in _by_nimbus(server, since)
            if _step("dataerai", r, asset) in ("content", "transfer", "complete", "abort")]


def _same_path(given: object, path: Path) -> bool:
    return isinstance(given, str) and given in {str(path), str(path.absolute()),
                                                str(path.resolve()), os.path.abspath(path)}


def _uploaded_as_37(server: DataeraiServer, storage: StorageServer, asset: str, size: int,
                    sha: str, server_since: int = 0, storage_since: int = 0) -> None:
    """The file went as AC-0001-37 says: declared, a transfer, one ``PUT``, completed, by nimbus."""
    steps = _nimbus_writes_and_puts(server, storage, asset, server_since, storage_since)
    assert steps[:4] == ["content", "transfer", "PUT", "complete"], steps
    assert steps.count("PUT") == 1, steps
    declared = [r for r in _by_nimbus(server, server_since)
                if r.method == "POST" and r.path == _content_path(asset)]
    assert declared[0].json()["files"] == [
        {"filename": ACQ, "size": size, "checksum": f"sha256:{sha}"}], declared[0].body[:400]


def _uploading(server: DataeraiServer, asset: str) -> list[str]:
    return [c["id"] for c in server.contents_of(asset) if c["status"] == "uploading"]


def _attach_watched(backend, path: Path, limit: float) -> dict:
    """``attach(I, path)`` in a thread, given ``limit`` seconds; whether and when it ended, and its warnings.

    A thread, so that an attach held past the criterion's bound is seen to be
    held and the test goes on; the stand-in's blocked calls end when the test
    does.
    """
    result: dict = {"raised": None, "ended": None}

    def _run() -> None:
        try:
            backend.attach(IDENT, str(path))
        except BaseException as exc:  # noqa: BLE001 - judged by the test
            result["raised"] = exc
        finally:
            result["ended"] = time.time()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result["started"] = time.time()
        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        worker.join(limit)
        result["finished"] = not worker.is_alive()
        result["warnings"] = [(w.category, str(w.message)) for w in caught]
    return result


def _runtime_warning_text(watched: dict) -> str:
    return "\n".join(text for category, text in watched["warnings"]
                     if issubclass(category, RuntimeWarning))


# --- AC-0001-93 ---------------------------------------------------------------

CASES_93 = {
    # case: (the threshold, the file's size, whether it goes through the daemon)
    "a-1048575-bytes-by-put": (DAEMON_MIN_1M, MIB - 1, False),
    "b-1048576-bytes-by-daemon": (DAEMON_MIN_1M, MIB, True),
    "c-unset-2mib-by-put": (None, 2 * MIB, False),
    "d-zero-1-byte-by-daemon": ("0", 1, True),
}


@pytest.mark.parametrize("case", list(CASES_93))
def test_ac_0001_93_a_file_goes_through_the_daemon_when_large_and_by_put_otherwise(
        case, dataerai, storage, stand_in_sdk, catalog_env, tmp_path):
    """At or above the threshold, one ``update_content(A, [path])`` and no upload of nimbus's own.

    The daemon can be used in every case: the SDK imports, its client
    connects, and ``auth_status()`` answers the server's own origin and the
    ``id`` of ``GET /api/me/``. Below the threshold, and with it unset (so
    1073741824), the file goes as AC-0001-37 and the daemon is not asked to
    upload.
    """
    threshold, size, through_daemon = CASES_93[case]
    asset, backend = _daemon_backend(dataerai, catalog_env, stand_in_sdk, threshold)
    path = tmp_path / ACQ
    sha = _seeded_file(path, size, seed=93)

    backend.attach(IDENT, str(path))

    calls = stand_in_sdk.calls("update_content")
    if not through_daemon:
        assert calls == [], calls
        _uploaded_as_37(dataerai, storage, asset, size, sha)
        return
    assert len(calls) == 1, [c["args"] for c in calls]
    asset_arg, paths = calls[0]["args"]
    assert asset_arg == asset, asset_arg
    assert isinstance(paths, list) and len(paths) == 1 and _same_path(paths[0], path), paths
    assert _no_upload_by_nimbus(dataerai, asset) == [], _writes(_by_nimbus(dataerai))
    assert [r.method for r in storage.requests()] == ["PUT"], "a PUT besides the daemon's"
    current = dataerai.current_content(asset)
    assert current is not None and current["status"] == "available", current
    assert [(f["filename"], f["size"]) for f in current["files"]] == [(ACQ, size)], current


@pytest.mark.parametrize("value", ["-1", "1.5", "abc", "1099511627777"])
def test_ac_0001_93_a_threshold_that_is_not_a_whole_number_in_range_is_refused(
        value, catalog_env):
    """``CatalogConfig.from_env()`` raises ``CatalogConfigError`` naming the variable."""
    catalog_env(dataerai_env("http://127.0.0.1:9", **{DAEMON_MIN_VAR: value}))

    outcome, got = _from_env_outcome()

    assert outcome == "refused", (outcome, got)
    assert DAEMON_MIN_VAR in str(got), str(got)


# --- AC-0001-94 ---------------------------------------------------------------

ARCHIVE_94 = 2 * MIB
CASES_94 = ["a-archive-replaced", "b-preview-gone", "c-preview-changed", "d-nothing-changed"]
GONE = re.compile(r"not found|missing|no longer|gone|does not exist|doesn't exist|no such file"
                  r"|cannot be read|can't be read|could not be read|unreadable|absent", re.I)
CHANGED = re.compile(r"chang|differ|sha-?256|checksum|hash|modif|not the same|mismatch"
                     r"|no longer match|does not match|doesn't match", re.I)


def _held_fields(server: DataeraiServer, asset: str) -> dict:
    """What AC-0001-94 says no upload may change: the asset's fields and its other metadata."""
    held = json.loads(json.dumps(server.assets[asset]))
    return {"title": held["title"], "description": held["description"],
            "record_type": held["record_type"], "tags": held["tags"],
            "metadata": {k: v for k, v in held["metadata"].items() if k != "nimbus_payloads"}}


@pytest.mark.parametrize("case", CASES_94)
def test_ac_0001_94_a_daemon_upload_keeps_the_records_other_files_or_the_daemon_is_not_used(
        case, dataerai, storage, stand_in_sdk, catalog_env, tmp_path):
    """The daemon's call carries every file of the version, each checked first; else by ``PUT`` on a base.

    Measured: a daemon upload makes a version holding only that call's files,
    each with a ``blake3:`` checksum (second live report, transcript items
    D.11e to D.11g and D.12d). The version before is as nimbus's own
    presigned uploads leave one: each file listed with ``sha256:`` and
    recorded in ``nimbus_payloads`` with the ``source`` it was read from.
    """
    asset, backend = _daemon_backend(dataerai, catalog_env, stand_in_sdk, DAEMON_MIN_1M)
    folder = tmp_path / "run"
    folder.mkdir()
    archive, preview = folder / ACQ, folder / PREVIEW
    sha_archive = _seeded_file(archive, ARCHIVE_94, seed=94)
    sha_preview = _seeded_file(preview, N_PREVIEW, seed=194)
    base = dataerai.add_content(asset, [
        {"filename": ACQ, "size": ARCHIVE_94, "checksum": f"sha256:{sha_archive}"},
        {"filename": PREVIEW, "size": N_PREVIEW, "checksum": f"sha256:{sha_preview}"}])
    recorded = [
        {"filename": ACQ, "size_bytes": ARCHIVE_94, "sha256": sha_archive,
         "checksum": f"sha256:{sha_archive}", "source": str(archive.absolute())},
        {"filename": PREVIEW, "size_bytes": N_PREVIEW, "sha256": sha_preview,
         "checksum": f"sha256:{sha_preview}", "source": str(preview.absolute())}]
    dataerai.edit_asset(asset, lambda a: a["metadata"].__setitem__("nimbus_payloads", recorded))
    before = _held_fields(dataerai, asset)
    if case != "d-nothing-changed":
        sha_archive = _seeded_file(archive, ARCHIVE_94, seed=941)
    if case == "b-preview-gone":
        preview.unlink()
    elif case == "c-preview-changed":
        _seeded_file(preview, N_PREVIEW, seed=1194)
    since, storage_since = len(dataerai.requests()), len(storage.requests())

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        backend.attach(IDENT, str(archive))
    said = "\n".join(str(w.message) for w in caught if issubclass(w.category, RuntimeWarning))

    calls = stand_in_sdk.calls("update_content")
    if case == "a-archive-replaced":
        assert len(calls) == 1, [c["args"] for c in calls]
        asset_arg, paths = calls[0]["args"]
        assert asset_arg == asset, asset_arg
        assert isinstance(paths, list) and len(paths) == 2, paths
        assert any(_same_path(p, archive) for p in paths) \
            and any(_same_path(p, preview) for p in paths), paths
        assert _no_upload_by_nimbus(dataerai, asset, since) == []
        current = dataerai.current_content(asset)
        assert current is not None and current["status"] == "available", current
        listed = {f["filename"]: f for f in current["files"]}
        assert sorted(listed) == sorted([ACQ, PREVIEW]), current
        assert all(str(f.get("checksum", "")).startswith("blake3:") for f in listed.values()), \
            current
        entries = {e.get("filename"): e for e in _payload_entries(dataerai, asset)
                   if isinstance(e, dict)}
        assert sorted(entries) == sorted([ACQ, PREVIEW]), entries
        for name, sha in ((ACQ, sha_archive), (PREVIEW, sha_preview)):
            assert entries[name].get("checksum") == listed[name]["checksum"], (name, entries)
            assert entries[name].get("sha256") == sha, (name, entries)
    elif case in ("b-preview-gone", "c-preview-changed"):
        assert calls == [], [c["args"] for c in calls]
        steps = _nimbus_writes_and_puts(dataerai, storage, asset, since, storage_since)
        assert steps[:4] == ["content", "transfer", "PUT", "complete"], steps
        declared = [r for r in _by_nimbus(dataerai, since)
                    if r.method == "POST" and r.path == _content_path(asset)][0].json()
        assert declared.get("base_content_id") == base, declared
        assert declared["files"] == [
            {"filename": ACQ, "size": ARCHIVE_94, "checksum": f"sha256:{sha_archive}"}], declared
        current = dataerai.current_content(asset)
        assert sorted(f["filename"] for f in current["files"]) == sorted([ACQ, PREVIEW]), current
        assert PREVIEW in said and re.search(r"daemon", said, re.I), said
        reason = GONE if case == "b-preview-gone" else CHANGED
        assert reason.search(said), ("it does not say why", said)
    else:
        assert calls == [], [c["args"] for c in calls]
        assert _nimbus_writes_and_puts(dataerai, storage, asset, since, storage_since) == []

    if case in ("a-archive-replaced", "d-nothing-changed"):
        since, storage_since = len(dataerai.requests()), len(storage.requests())
        made = len(stand_in_sdk.calls("update_content"))
        backend.attach(IDENT, str(preview))
        assert [r.method for r in _by_nimbus(dataerai, since) if r.method != "GET"] == [], \
            _writes(_by_nimbus(dataerai, since))
        assert storage.requests()[storage_since:] == []
        assert len(stand_in_sdk.calls("update_content")) == made

    assert _held_fields(dataerai, asset) == before


# --- AC-0001-96 ---------------------------------------------------------------

OTHER_ORIGIN_96 = "https://dataerai.example.org"
OTHER_USER_96 = "0b7c2d4e-5f6a-4b8c-9d0e-1f2a3b4c5d6e"
CASES_96 = {
    "a-sdk-not-importable": {},
    "b-no-daemon-file-not-found": {"client_raises": {
        "type": "FileNotFoundError",
        "message": "[Errno 2] No such file or directory: 'run/dataerai-transfer.sock'"}},
    "b-connection-refused": {"client_raises": {
        "type": "ConnectionRefusedError", "message": "[Errno 111] Connection refused"}},
    "b-spawned-daemon-exited": {"client_raises": {
        "type": "RuntimeError", "message": "Spawned daemon exited before connection (code 1)"}},
    "c-not-signed-in": {"auth_status": {
        "raise": "ERR_AUTH_REAUTH_REQUIRED", "message": "the stand-in daemon holds no sign-in"}},
    "d-signed-in-to-another-server": {"server_url": OTHER_ORIGIN_96},
    "e-signed-in-as-another-user": {"user_id": OTHER_USER_96},
    "f-auth-status-does-not-return": {"auth_status": "hang"},
}
#: AC-0001-96 (f): the attach has moved on within this many seconds.
MOVED_ON_96_S = 60.0


@pytest.mark.parametrize("case", list(CASES_96))
def test_ac_0001_96_where_the_daemon_cannot_be_used_the_file_goes_by_put_and_nimbus_says_why(
        case, dataerai, storage, catalog_env, request, tmp_path):
    """With the threshold at 0, a daemon that cannot be used costs a warning, never the upload.

    (b): ``FileNotFoundError`` and ``ConnectionRefusedError`` are what the
    client raised with no daemon and no binary (second live report,
    transcript items D.9a to D.9c); the ``RuntimeError`` of a daemon that
    exits as it is spawned is the criterion's, read in the SDK's code and not
    provoked. (c): ``ERR_AUTH_REAUTH_REQUIRED`` is what ``auth_status()``
    raised for a revoked sign-in (D.15e). (d) and (e): ``auth_status()``
    gives ``server_url`` and ``user_id`` (D.9d, D.15c). (f): the stand-in's
    ``auth_status()`` never returns; the attach is watched for 60 s and no
    longer.
    """
    sdk = None if case.startswith("a-") else request.getfixturevalue("stand_in_sdk")
    if sdk is None:
        request.getfixturevalue("no_dataerai")
    asset, backend = _daemon_backend(dataerai, catalog_env, sdk, "0", **CASES_96[case])
    path = tmp_path / ACQ
    sha = _seeded_file(path, N_ACQ, seed=96)

    watched = _attach_watched(backend, path, MOVED_ON_96_S + GRACE_S)

    assert watched["finished"], "the attach had not moved on after 60 s"
    assert watched["raised"] is None, _exception_text(watched["raised"])
    if case.startswith("f-"):
        took = watched["ended"] - watched["started"]
        assert took <= MOVED_ON_96_S + GRACE_S, f"the attach took {took:.1f} s"
    if sdk is not None:
        assert sdk.calls("update_content") == [], sdk.calls("update_content")
    _uploaded_as_37(dataerai, storage, asset, N_ACQ, sha)

    said = _runtime_warning_text(watched)
    if case.startswith("a-"):
        assert [t for c, t in watched["warnings"] if not issubclass(c, NOT_NIMBUS_WARNINGS)] \
            == [], watched["warnings"]
        return
    assert re.search(r"daemon", said, re.I), ("no RuntimeWarning about the daemon",
                                              watched["warnings"])
    if case.startswith("b-"):
        assert "dataerai-cli" in said, said
        assert re.search(r"start|launch|spawn|run|reach|connect", said, re.I), said
    elif case.startswith("c-"):
        assert AUTH_LOGIN in said, said
        assert re.search(r"sign|log", said, re.I), said
    elif case.startswith("d-"):
        assert dataerai.url in said and OTHER_ORIGIN_96 in said, said
    elif case.startswith("e-"):
        assert re.search(r"\b(another|other|different)\b.{0,30}\buser|\buser\b.{0,60}"
                         r"\b(differ|other|another|not)", said, re.I | re.S), said
    else:
        assert re.search(r"time|did not (answer|respond|return)|no answer|not answer|"
                         r"respond|hung|hang|\b30\s*s", said, re.I), said


# --- AC-0001-97 ---------------------------------------------------------------

QUOTA_97 = ("ERR_QUOTA_EXCEEDED: the allocation has too little room left for this write "
            "(the stand-in's text)")
#: The message of AC-0001-97 (b), as the criterion gives it.
PERMISSION_97 = ("create asset content: POST asset content: HTTP 403: "
                 "You do not have permission to perform this action.")
STORAGE_97 = "a storage operation failed (the stand-in's text)"
PAUSED_97 = "5d6e7f80-91a2-4b3c-8d4e-5f6a7b8c9d0e"
ANOTHER_CONTENT_97 = "6e7f8091-a2b3-4c4d-9e5f-708192a3b4c5"
#: AC-0001-97 (d): no part for 600 s, and raised within 660 s of the last.
NO_PART_97_S = 600.0
RAISED_AFTER_PART_97_S = 660.0
#: AC-0001-97 (e): raised within 60 s of the daemon's last answer; it stops answering this
#: many seconds into the upload.
RAISED_AFTER_ANSWER_97_S = 60.0
STOPS_ANSWERING_97_S = 3.0
DAEMON_STOPPED = re.compile(r"stop|not answer|no answer|unresponsive|no longer|hung|hang|silent"
                            r"|not respond|did not respond", re.I)
CASES_97 = {
    "a-quota": {"update_content": {"raise": "ERR_QUOTA_EXCEEDED", "message": QUOTA_97}},
    "b-permission-403": {"update_content": {"raise": "ERR_SERVER_ERROR",
                                            "message": PERMISSION_97}},
    "c-storage-error": {"update_content": {"raise": "storage_error", "message": STORAGE_97}},
    "d-no-part-for-600s": {"update_content": "stall"},
    "e-daemon-stops-answering": {"update_content": "hang",
                                 "stop_answering_after_s": STOPS_ANSWERING_97_S},
    "f-another-content": {"return_content_id": ANOTHER_CONTENT_97},
    "f-not-available": {},
    "f-size-not-listed": {},
    "g-a-paused-transfer-is-cancelled-first": {},
}


def _after_the_daemons_completion(server: DataeraiServer, asset: str, case: str):
    """A ``decorate`` function: once the daemon's completion is done, the content shows ``case``."""
    done: list[str] = []

    def _decorate(req: Received, canned: Canned) -> Canned:
        if not _is_complete(req) or canned.status != 200 or done \
                or req.header_values("Authorization") != [f"Bearer {DAEMON_TOKEN}"]:
            return canned
        content_id = server.transfers[req.path.split("/")[3]]["content_id"]
        done.append(content_id)
        if case == "f-not-available":
            server.alter_content(asset, content_id, lambda c: c.__setitem__("status", "failed"))
            server.pin_current(asset, content_id)
        else:
            server.alter_content(asset, content_id, lambda c: next(
                f for f in c["files"] if f.get("filename") == ACQ).__setitem__("size", N_ACQ + 7))
        return canned

    return _decorate


@pytest.mark.parametrize("case", list(CASES_97))
def test_ac_0001_97_a_daemon_upload_that_fails_or_stalls_is_ended_reported_and_leaves_nothing_unfinished(
        case, dataerai, storage, stand_in_sdk, catalog_env, tmp_path):
    """It raises, never falls back to a ``PUT``, cancels what stalls, and clears a paused transfer first.

    The daemon's codes are as measured (second live report, transcript item
    D.15): ``ERR_QUOTA_EXCEEDED`` before any byte moves (D.15f), a 403 as
    ``ERR_SERVER_ERROR`` with the status only in its text (D.15b),
    ``storage_error`` in lower case (D.10b, D.14c). A refused upload leaves no
    version (D.15f). In (d) the stand-in reports one part of half the file
    and then nothing, and its call stays blocked even when cancelled (D.14j:
    a blocked call is not woken); the test waits at most 660 s after that
    part. In (e) the daemon stops answering 3 s into the upload: from then on
    no call returns. In (g) the daemon lists, as a restarted one registers it
    (D.11a, D.14h), a ``paused`` transfer of the file whose version is
    ``uploading``; a cancel removes that version (D.13c, D.14i'). The
    listing names no asset (D.11b): only the transfer's ``src_paths`` tie it
    to this file. That is the state (e) leaves for the next attach, set up
    here directly.
    """
    asset, backend = _daemon_backend(dataerai, catalog_env, stand_in_sdk, "0")
    path = tmp_path / ACQ
    _seeded_file(path, N_ACQ, seed=97)
    if case.startswith("g-"):
        version = dataerai.add_content(asset, [{"filename": ACQ, "size": N_ACQ, "checksum": ""}],
                                       status="uploading")
        stand_in_sdk.daemon(dataerai.url, transfers=[{
            "transfer_id": PAUSED_97, "status": "paused", "direction": "upload",
            "bytes_done": 0, "bytes_total": N_ACQ, "chunk_count": 1,
            "src_paths": [str(path)], "_asset": asset, "_content": version}])
    else:
        stand_in_sdk.daemon(dataerai.url, **CASES_97[case])
    if case in ("f-not-available", "f-size-not-listed"):
        dataerai.decorate(_after_the_daemons_completion(dataerai, asset, case))
    limit = {"d-no-part-for-600s": RAISED_AFTER_PART_97_S + 15.0,
             "e-daemon-stops-answering": STOPS_ANSWERING_97_S + RAISED_AFTER_ANSWER_97_S + 10.0
             }.get(case, 60.0)

    watched = _attach_watched(backend, path, limit)

    assert watched["finished"], f"the attach was still held after {limit:.0f} s"
    if case.startswith("g-"):
        assert watched["raised"] is None, _exception_text(watched["raised"])
        cancels = stand_in_sdk.calls("cancel_transfer")
        uploads = stand_in_sdk.calls("update_content")
        assert [c["args"] for c in cancels] == [[PAUSED_97]], cancels
        assert len(uploads) == 1 and cancels[0]["at"] < uploads[0]["at"], (cancels, uploads)
        assert _uploading(dataerai, asset) == [], dataerai.contents_of(asset)
        current = dataerai.current_content(asset)
        assert current is not None and current["status"] == "available", current
        return

    assert watched["raised"] is not None, "the attach returned"
    said = _exception_text(watched["raised"])
    assert _no_upload_by_nimbus(dataerai, asset) == [], ("it fell back to an upload of its own",
                                                         _writes(_by_nimbus(dataerai)))
    daemon_files = 1 if case.startswith("f-") else 0
    assert [r.method for r in storage.requests()] == ["PUT"] * daemon_files, \
        "a PUT besides the daemon's"
    if case == "a-quota":
        assert re.search(r"quota", said, re.I), said
    elif case == "b-permission-403":
        assert "ERR_SERVER_ERROR" in said, said
        assert re.search(r"permi|may not|not allowed|forbidden|not permitted", said, re.I) \
            and re.search(r"upload", said, re.I), said
    elif case == "d-no-part-for-600s":
        made = stand_in_sdk.transfers()
        assert [c["args"] for c in stand_in_sdk.calls("cancel_transfer")] == [
            [made[0]["transfer_id"]]], stand_in_sdk.calls("cancel_transfer")
        last_part = stand_in_sdk.calls("progress")[-1]["at"]
        assert watched["ended"] - last_part <= RAISED_AFTER_PART_97_S + GRACE_S, \
            f"raised {watched['ended'] - last_part:.0f} s after the last part"
    elif case == "e-daemon-stops-answering":
        last_answer = max(stand_in_sdk.answers() or [watched["started"]])
        assert watched["ended"] - last_answer <= RAISED_AFTER_ANSWER_97_S + GRACE_S, \
            f"raised {watched['ended'] - last_answer:.0f} s after the daemon's last answer"
        assert re.search(r"daemon", said, re.I) and DAEMON_STOPPED.search(said), said
    elif case.startswith("f-"):
        current = dataerai.current_content(asset)
        if case == "f-another-content":
            assert current["id"] in said, (current["id"], said)
        elif case == "f-not-available":
            assert "failed" in said and "available" in said, said
        else:
            assert re.search(rf"(?<!\d){N_ACQ}(?!\d)", said) \
                and re.search(rf"(?<!\d){N_ACQ + 7}(?!\d)", said), said
        assert not [e for e in _payload_entries(dataerai, asset)
                    if isinstance(e, dict) and e.get("filename") == ACQ], \
            _payload_entries(dataerai, asset)
    if case != "e-daemon-stops-answering":
        assert _uploading(dataerai, asset) == [], dataerai.contents_of(asset)


# --- AC-0001-98 ---------------------------------------------------------------

REFRESH_98 = "stand-in-refresh-token-9d2f4b6a81c3e7"
CASES_98 = ["update-error-repeats-the-token", "update-error-repeats-the-refresh-token",
            "auth-error-repeats-the-token", "auth-error-repeats-the-refresh-token",
            "auth-status-email-is-the-token"]


def _files_under(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("case", CASES_98)
def test_ac_0001_98_nothing_of_the_sdk_or_the_daemon_makes_a_secret_show_and_the_token_is_never_given_to_them(
        case, dataerai, storage, stand_in_sdk, catalog_env, tmp_path, monkeypatch, capsys, caplog):
    """Neither the token nor the refresh token is shown; no SDK call or daemon environment holds the token.

    An attach with the token in ``NIMBUS_CATALOG_PAT``, then ``nimbus
    check-catalog`` through its ``main`` with that variable unset and the
    token taken from the SDK. The SDK's configuration folder is
    ``$XDG_CONFIG_HOME/dataerai`` (second live report, transcript item
    D.4c); a stored sign-in with the refresh token lies there, and nothing
    under it may change. A variable the test set itself (``NIMBUS_CATALOG_PAT``,
    in the attach) is not one nimbus added. Judged as AC-0001-74: without
    regard to letter case, the token and every run of 12 of its characters.
    """
    xdg = tmp_path / "xdg-config"
    (xdg / "dataerai").mkdir(parents=True)
    stored = xdg / "dataerai" / "credentials"
    stored.write_text(json.dumps({
        "access_token": "stand-in-access-token-98", "refresh_token": REFRESH_98,
        "token_type": "Bearer", "server_url": dataerai.url, "client_id": "dataerai-cli"}),
        encoding="utf-8")
    stored.chmod(0o600)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    before = _files_under(xdg)
    secret = REFRESH_98 if "refresh" in case else TOKEN
    repeating = f"backend said: Authorization: Bearer {secret}; that token was refused"
    behaviour = {
        "update-error": {"update_content": {"raise": "ERR_SERVER_ERROR", "message": repeating}},
        "auth-error-r": {"auth_status": {"raise": "ERR_AUTH_REAUTH_REQUIRED",
                                         "message": repeating}},
        "auth-status-": {"user_email": TOKEN},
    }[case[:12]]
    asset, backend = _daemon_backend(dataerai, catalog_env, stand_in_sdk, "0",
                                     watch=(TOKEN, REFRESH_98), **behaviour)
    path = tmp_path / ACQ
    _seeded_file(path, N_ACQ, seed=98)
    caplog.set_level(logging.DEBUG)
    capsys.readouterr()

    raised_text = ""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            backend.attach(IDENT, str(path))
        except Exception as exc:  # noqa: BLE001 - its text is what is judged
            raised_text = _exception_text(exc)
    out = capsys.readouterr()
    asked = "update_content" if case.startswith("update-") else "auth_status"
    assert stand_in_sdk.calls(asked), (
        f"the attach never called {asked}(), so the secret it gives back was never tried",
        [c["call"] for c in stand_in_sdk.calls()])
    shown = {"the attach": "\n".join([raised_text, out.out, out.err,
                                      *(str(w.message) for w in caught),
                                      *(r.getMessage() for r in caplog.records)])}
    attach_calls = len(stand_in_sdk.calls())

    _sdk_settings(stand_in_sdk, token=TOKEN, server_url=dataerai.url, signed_in=True)
    catalog_env(dataerai_env(dataerai.url, **{PAT_VAR: None, DAEMON_MIN_VAR: "0"}))
    seen = _check_seeing_everything(capsys, caplog)
    shown["the check"] = "\n".join([_text_of(seen), *seen["warnings"], *seen["logs"],
                                    seen["escaped"]])

    for where, text in shown.items():
        for name, value in (("the token", TOKEN), ("the refresh token", REFRESH_98)):
            assert not shows_secret(text, value), (where, name, shows_secret(text, value))
    calls = stand_in_sdk.calls()
    assert not [c["call"] for c in calls if 0 in c.get("holds", [])], \
        "an SDK call was given the token"
    for n, c in enumerate(calls):
        allowed = {PAT_VAR} if n < attach_calls else set()
        added = set(c.get("env_holds", [])) | set(c.get("daemon_env_holds", []))
        assert added <= allowed, (c["call"], sorted(added - allowed))
    assert _files_under(xdg) == before, "a file under the SDK's configuration folder changed"


# === S-0001-7: the first-contact check ==========================================
#
# Each check runs as a person runs it: ``nimbus check-catalog`` in a child
# process (``run_offline``) that reaches the loopback only and resolves no
# other name. The instance is AC-0001-05's (``P`` ``Microscopy``, ``C`` ``TEM
# runs``), with the storage, and stores what it is sent.
#
# A finding is read from the output as loosely as the criteria allow: a line
# that begins with its number, as the Kadi check prints one (``[3]``) or as
# ``3.``, ``3)`` or ``Finding 3:``, and what follows it, up to the next such
# line or up to a blank line after which the text is no longer indented. A
# block that says neither ``OK`` nor ``FAILED`` is not a finding. A finding
# says ``OK`` where it holds ``OK`` and not ``FAILED``.
#
# The read-only part of the check, as S-0001-1 built it, already prints
# findings numbered ``[0]``, ``[1]`` and ``[2]``; the criteria number the
# findings of ``--write`` 1 to 8. So the findings of ``--write`` are read from
# the last finding numbered 1 on: the read-only part comes first.

from .outside import run_offline  # noqa: E402
from .stand_in_sdk import install as install_stand_in  # noqa: E402

SELFCHECK = "nimbus-selfcheck"
PROBE_TITLE = re.compile(r"nimbus-selfcheck-(\d{8}t\d{6})")
FINDING_HEAD = re.compile(r"^[ \t]*(?:\[(\d{1,2})\]|(?:finding[ \t]+)?(\d{1,2})[.):])(?=\s|$)", re.I)
#: The longest a check is given before the test stops waiting for it.
CHECK_S = 240
ALL_HELD = "Every assumption held"
CHECK_NOT_HELD = "did NOT hold"
ASSET_PATH = re.compile(r"/api/assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/")


def _findings(text: str) -> dict[int, list[str]]:
    """Each numbered finding of ``--write`` in a check's output, by its number, as the section's header says."""
    lines = text.splitlines()
    heads = [(i, int(m.group(1) or m.group(2))) for i, line in enumerate(lines)
             if (m := FINDING_HEAD.match(line))]
    firsts = [k for k, (_, number) in enumerate(heads) if number == 1]
    heads = heads[firsts[-1]:] if firsts else heads
    found: dict[int, list[str]] = {}
    for k, (start, number) in enumerate(heads):
        stop = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        block = [lines[start]]
        for n in range(start + 1, stop):
            line = lines[n]
            if not line.strip():
                following = next((x for x in lines[n + 1:stop] if x.strip()), None)
                if following is None or not following[:1].isspace():
                    break
            block.append(line)
        said = "\n".join(block)
        if re.search(r"\bOK\b|FAILED", said):
            found.setdefault(number, []).append(said)
    return found


def _says_ok(block: str) -> bool:
    return bool(re.search(r"\bOK\b", block)) and "FAILED" not in block


def _last_lines(text: str, n: int = 6) -> str:
    return "\n".join([line for line in text.splitlines() if line.strip()][-n:])


def _shown(done: subprocess.CompletedProcess[str]) -> str:
    return f"{done.stdout}\n{done.stderr}"


def _start_instance() -> tuple[DataeraiServer, StorageServer]:
    """The server, AC-0001-05's instance, and the storage it gives addresses on."""
    server = DataeraiServer(TOKEN).start()
    storage = StorageServer().start()
    server.storage = storage
    _microscopy_server(server)
    return server, storage


def _check(server: DataeraiServer, home: Path, *args: str, sdk_root: Path | None = None
           ) -> subprocess.CompletedProcess[str]:
    """``nimbus check-catalog <args>``, configured for Dataerai at ``server``.

    Without ``sdk_root`` ``dataerai`` is not importable; with it, the stand-in
    SDK written there is.
    """
    return run_offline(["check-catalog", *args], dataerai_env(server.url), home,
                       blocked=() if sdk_root else ("dataerai",), path=sdk_root,
                       timeout=CHECK_S)


def _probe_titles(server: DataeraiServer, since: int = 0) -> list[str]:
    """The titles nimbus's creates carried, first sent first."""
    titles: list[str] = []
    for r in server.requests()[since:]:
        if r.method == "POST" and r.path == "/api/assets/":
            title = (r.json() or {}).get("title")
            if title not in titles:
                titles.append(title)
    return titles


def _ids_titled(server: DataeraiServer, titles) -> list[str]:
    """The IDs of every asset the server holds of those titles, Trash included, first made first."""
    return [i for i, a in server.assets.items() if a.get("title") in set(titles)]


def _selfcheck_children(server: DataeraiServer) -> list[dict]:
    return [c for c in server.children_of(COLLECTION_C) if c.get("title") == SELFCHECK]


def _leaves(value, key=None):
    """Every leaf of a JSON document, with the key it stands under."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, key)
    else:
        yield key, value


def _outside_its_own(server: DataeraiServer, storage: StorageServer, titles: list[str]) -> list[str]:
    """Every request but a ``GET`` that is none of those AC-0001-47 allows the check to send."""
    ids = set(_ids_titled(server, titles))
    contents = {c["id"] for i in ids for c in server.contents_of(i)}
    transfers = {t for t, held in server.transfers.items() if held["asset_id"] in ids}
    wrong = []
    for r in server.requests():
        if r.method == "GET":
            continue
        body = r.json() if r.body else None
        body = body if isinstance(body, dict) else {}
        parts = r.path.split("/")
        if r.method == "POST" and r.path == FOLDER_TREE_C and body.get("paths") == [SELFCHECK]:
            continue
        if r.method == "POST" and r.path == "/api/assets/" and body.get("title") in titles:
            continue
        if any(r.path.startswith(f"/api/assets/{i}/") for i in ids):
            continue
        if r.method == "POST" and r.path == "/api/transfers/" and body.get("content_id") in contents:
            continue
        if r.path.startswith("/api/transfers/") and len(parts) > 4 and parts[3] in transfers:
            continue
        wrong.append(f"{r.method} {r.target[:160]}")
    wrong += [f"storage {r.method} {r.path}" for r in storage.requests() if r.method != "PUT"]
    return wrong


def _assert_titles_of_now(titles: list[str], started: datetime, ended: datetime) -> None:
    """Two titles, ``nimbus-selfcheck-<yyyymmdd>t<hhmmss>`` in UTC of the run, and the same with ``-b``."""
    assert len(titles) == 2, titles
    first = PROBE_TITLE.fullmatch(titles[0]) or PROBE_TITLE.fullmatch(titles[1])
    assert first is not None, titles
    main_title = first.group(0)
    assert sorted(titles) == sorted([main_title, f"{main_title}-b"]), titles
    stamp = datetime.strptime(first.group(1), "%Y%m%dt%H%M%S").replace(tzinfo=timezone.utc)
    assert started.replace(microsecond=0) - timedelta(seconds=1) <= stamp <= ended, (
        "the title is not the UTC time of the run", stamp, started, ended)


def _assert_every_assumption_held(done: subprocess.CompletedProcess[str]) -> dict[int, list[str]]:
    shown = _shown(done)
    assert done.returncode == 0, shown[-4000:]
    assert ALL_HELD in _last_lines(done.stdout), _last_lines(done.stdout)
    found = _findings(done.stdout)
    for n in range(1, 9):
        assert len(found.get(n, [])) == 1, (f"finding {n} is printed {len(found.get(n, []))} "
                                            "times, not once", done.stdout[-4000:])
        assert _says_ok(found[n][0]), (f"finding {n} does not say OK", found[n][0])
    return found


# --- AC-0001-47 ---------------------------------------------------------------

#: The texts finding 4 says come back as texts, and the one finding 5 says comes back a list.
TEXTS_47 = ("7054117", "true", "1e5", "2026-09-18")
LISTED_47 = "[1, 2]"
KEPT_COLLECTION = re.compile(
    r"nimbus-selfcheck(?![-\w]).{0,200}?\b(left|kept|keep|remain|stay|next)"
    r"|\b(left|kept|keep|remain|stay|next)\b.{0,200}?nimbus-selfcheck(?![-\w])", re.I | re.S)


def test_ac_0001_47_against_an_instance_that_behaves_every_assumption_is_shown_to_hold(
        dataerai, storage, tmp_path):
    """``check-catalog --write``, then ``--keep``: eight findings, each OK, and only the check's own writes.

    The server answers as measured: a repeated create 200 writing nothing
    (first live report, item 3.5c), ``folder-tree`` a find-or-create (second
    live report, section B), ``merge-metadata`` 409 on a stale stamp (section
    C), ``DELETE /api/assets/<id>/`` 204 into Trash (first live report, item
    7), a completion that marks the checksum verified (item 9). Beyond the
    output, the test sees on the server that each probe was made: a create
    answered 200, a replace answered 409, the values of findings 4 and 5
    sent, one ``derived-from`` edge, a version listing two verified files.
    """
    _microscopy_server(dataerai)
    started = datetime.now(timezone.utc)
    done = _check(dataerai, tmp_path / "home", "--write")
    ended = datetime.now(timezone.utc)

    found = _assert_every_assumption_held(done)
    assert any(t in found[8][0] for t in DSS_6870_RECORD_TYPES), (
        "finding 8 does not say which type a run will be written with", found[8][0])

    titles = _probe_titles(dataerai)
    _assert_titles_of_now(titles, started, ended)
    ids = _ids_titled(dataerai, titles)
    assert len(ids) == 2, ("one asset of each title, not", ids)
    children = _selfcheck_children(dataerai)
    assert len(children) == 1, children
    assert {dataerai.collection_of(i) for i in ids} == {children[0]["id"]}
    assert _outside_its_own(dataerai, storage, titles) == []
    assert _request_problems(dataerai) == {}

    requests = dataerai.requests()
    assert any(r.method == "POST" and r.path == "/api/assets/" and r.status == 200
               for r in requests), "no repeated create was answered 200"
    assert any(r.path.endswith("/merge-metadata/") and r.status == 409 for r in requests), \
        "no replace with the stamp of before was sent"
    leaves = [leaf for r in requests
              if r.method == "POST" and (r.path == "/api/assets/" or r.path.endswith("/merge-metadata/"))
              and isinstance(r.json(), dict)
              for leaf in _leaves(r.json().get("metadata"))]
    texts = {v for _, v in leaves if isinstance(v, str)}
    assert set(TEXTS_47) | {LISTED_47} <= texts, sorted(set(TEXTS_47) | {LISTED_47} - texts)
    assert any(isinstance(v, float) and v == 1e23 for _, v in leaves), "1e23 was not sent"
    assert {"value", "unit", "term_iri"} <= {k for k, _ in leaves}
    assert any(v is None for _, v in leaves), "no null was sent"
    edges = [e for i in ids for e in dataerai.edges.get(i, []) if e["direction"] == "outgoing"]
    assert [e["type"] for e in edges] == ["derived-from"], edges
    verified = [c for i in ids for c in dataerai.contents_of(i) if c["status"] == "available"
                and len(c["files"]) >= 2
                and all(str(f.get("checksum", "")).startswith("sha256:")
                        and f.get("checksum_verified_at") for f in c["files"])]
    assert verified, [dataerai.contents_of(i) for i in ids]
    assert [r.method for r in storage.requests()] == ["PUT", "PUT"], \
        "two files, each uploaded once"

    writes = [r for r in requests if r.method != "GET"]
    assert {(r.method, r.path) for r in writes[-2:]} == {
        ("DELETE", f"/api/assets/{i}/") for i in ids}, _writes(requests)[-4:]
    assert set(ids) <= dataerai.trashed
    shown = _shown(done)
    assert re.search(r"trash", shown, re.I), shown[-2000:]
    assert re.search(r"quota", shown, re.I), shown[-2000:]
    assert KEPT_COLLECTION.search(shown), shown[-2000:]

    since = len(dataerai.requests())
    started = datetime.now(timezone.utc)
    kept = _check(dataerai, tmp_path / "home-keep", "--write", "--keep")
    ended = datetime.now(timezone.utc)

    _assert_every_assumption_held(kept)
    assert [r for r in dataerai.requests()[since:] if r.method == "DELETE"] == []
    kept_titles = _probe_titles(dataerai, since)
    _assert_titles_of_now(kept_titles, started, ended)
    assert all(t in kept.stdout for t in kept_titles), (kept_titles, kept.stdout[-2000:])
    assert len(_selfcheck_children(dataerai)) == 1, "the collection was not reused"


# --- AC-0001-48 ---------------------------------------------------------------

OTHER_TITLE_48 = "nimbus-selfcheck-another-asset"
SEE_NOTE = "[see note 4]"


def _edited(canned: Canned, change) -> Canned:
    """``canned`` with ``change`` made to a copy of its JSON body."""
    if not isinstance(canned.body, (dict, list)):
        return canned
    body = json.loads(json.dumps(canned.body))
    change(body)
    return Canned(canned.status, body, dict(canned.headers), extra=list(canned.extra))


def _walked(value, leaf=lambda k, v: v, drop=lambda k, v: False, key=None):
    """A JSON document with each leaf mapped by ``leaf`` and each key ``drop`` names left out."""
    if isinstance(value, dict):
        return {k: _walked(v, leaf, drop, k) for k, v in value.items() if not drop(k, v)}
    if isinstance(value, list):
        return [_walked(v, leaf, drop, key) for v in value]
    return leaf(key, value)


def _strip_checksums(body) -> None:
    """Every file list in ``body`` with no checksum and nothing said of one."""
    for files in [v for k, v in _items_named(body, "files") if isinstance(v, list)]:
        for f in files:
            if isinstance(f, dict):
                for name in ("checksum", "checksum_verified_at", "checksum_verification"):
                    f.pop(name, None)


def _items_named(value, name):
    if isinstance(value, dict):
        for k, v in value.items():
            if k == name:
                yield k, v
            yield from _items_named(v, name)
    elif isinstance(value, list):
        for v in value:
            yield from _items_named(v, name)


def _create_answered_otherwise(server: DataeraiServer) -> None:
    def _decorate(req: Received, canned: Canned) -> Canned:
        if req.method == "POST" and req.path == "/api/assets/" and canned.status in (200, 201):
            return _edited(canned, lambda b: b.__setitem__("title", OTHER_TITLE_48))
        return canned
    server.decorate(_decorate)


def _lookup_finds_nothing(server: DataeraiServer) -> None:
    server.respond(lambda r: asset_page([]) if r.method == "GET" and r.path == "/api/assets/"
                   and "title" in r.query else None)


def _relation_read_back_otherwise(server: DataeraiServer) -> None:
    def _rename(body) -> None:
        for edge in body if isinstance(body, list) else []:
            if isinstance(edge, dict) and edge.get("type") == "derived-from":
                edge["type"] = "derived_from"

    server.decorate(lambda req, canned: _edited(canned, _rename)
                    if req.method == "GET" and req.path.endswith("/relationships/") else canned)


def _no_checksum_shown(server: DataeraiServer) -> None:
    server.decorate(lambda req, canned: _edited(canned, _strip_checksums)
                    if req.method == "GET" and req.path.startswith("/api/assets/") else canned)


def _no_address(server: DataeraiServer) -> None:
    def _drop(body) -> None:
        for f in body.get("files", []) if isinstance(body, dict) else []:
            if isinstance(f, dict):
                f.pop("put_url", None)

    server.decorate(lambda req, canned: _edited(canned, _drop)
                    if req.method == "POST" and req.path == "/api/transfers/" else canned)


def _setting(name: str, value):
    return lambda server: setattr(server, name, value)


def _altering(**walk):
    return lambda server: setattr(server, "alter_metadata", lambda m: _walked(m, **walk))


def _other_ids(groups: list[list[str]]) -> list[str]:
    """Of each group of IDs, all but the first made."""
    return [i for group in groups if len(group) > 1 for i in group[1:]]


def _second_assets(server: DataeraiServer) -> list[str]:
    titles = _probe_titles(server)
    return _other_ids([_ids_titled(server, [t]) for t in titles])


def _second_collections(server: DataeraiServer) -> list[str]:
    return _other_ids([[c["id"] for c in _selfcheck_children(server)]])


#: Each way the instance misbehaves: the finding that must fail, how the server
#: is made to misbehave, and what came back, which the finding must name (a
#: list of texts, any one of which will do, or a function of the server giving
#: them), or ``None`` where what came back has no one text to look for.
CASES_48 = {
    "a-create-answers-another-title": (1, _create_answered_otherwise, [OTHER_TITLE_48]),
    "b-repeated-create-makes-a-second": (1, _setting("same_title_upsert", False), _second_assets),
    "c-lookup-does-not-find-it": (1, _lookup_finds_nothing, None),
    "d-folder-tree-makes-a-second": (2, _setting("folder_tree_reuses", False), _second_collections),
    "e-stale-stamp-taken": (3, _setting("metadata_lock", False), None),
    "e-replace-merges": (3, _setting("replace_merges", True), None),
    "f-text-comes-back-a-number": (4, _altering(leaf=lambda k, v: 7054117 if v == "7054117" else v),
                                   ["7054117"]),
    "g-term-iri-dropped": (4, _altering(drop=lambda k, v: k == "term_iri"), ["term_iri"]),
    "g-unit-dropped": (4, _altering(drop=lambda k, v: k == "unit"), ["unit"]),
    "g-null-loses-its-key": (4, _altering(drop=lambda k, v: v is None), None),
    "h-float-comes-back-otherwise": (5, _altering(
        leaf=lambda k, v: 2 * 10 ** 23 if not isinstance(v, bool) and v in (10 ** 23, 1e23) else v),
        None),
    "h-text-comes-back-altered": (5, _altering(
        leaf=lambda k, v: "(see note 4)" if v == SEE_NOTE else v), ["see note 4"]),
    "i-relation-reads-back-renamed": (6, _relation_read_back_otherwise, ["derived_from"]),
    "j-no-checksum-after-upload": (7, _no_checksum_shown, None),
    "j-second-file-drops-the-first": (7, _setting("keeps_base_files", False), None),
    "k-no-address-to-put-to": (7, _no_address, None),
    "l-completion-says-failed": (7, _setting("refuse_completion", True), None),
}


def _judge_48(case: str, done, server: DataeraiServer) -> list[str]:
    number, _, came_back = CASES_48[case]
    if isinstance(done, BaseException):
        return [f"the check did not run to its end: {type(done).__name__}: {done}"]
    problems = []
    shown = _shown(done)
    if done.returncode != 1:
        problems.append(f"exit {done.returncode}, not 1")
    if CHECK_NOT_HELD not in _last_lines(done.stdout):
        problems.append(f"the last lines do not say {CHECK_NOT_HELD!r}: {_last_lines(done.stdout)!r}")
    found = _findings(done.stdout)
    failed = [b for b in found.get(number, []) if "FAILED" in b]
    if not failed:
        problems.append(f"finding {number} does not say FAILED: {found.get(number)}")
    elif came_back is not None:
        texts = came_back(server) if callable(came_back) else came_back
        if not texts or not any(t in b for t in texts for b in failed):
            problems.append(f"finding {number} does not say what came back ({texts}): {failed}")
    if case == "l-completion-says-failed" and failed \
            and not any(re.search(r"\bfailed\b", b) for b in failed):
        problems.append(f"finding 7 does not say the completion came back 'failed': {failed}")
    not_run = [n for n in range(1, 9) if n not in found]
    if not_run:
        problems.append(f"the probes of findings {not_run} did not run")
    if shows_secret(shown, TOKEN):
        problems.append("the token is shown")
    if "Traceback" in shown:
        problems.append("a traceback is printed")
    if not any(r.method == "DELETE" and ASSET_PATH.fullmatch(r.path) for r in server.requests()):
        problems.append("the clean-up was not tried: no DELETE of an asset")
    return problems


def test_ac_0001_48_against_an_instance_that_does_not_it_says_which_assumption_failed(tmp_path):
    """``check-catalog --write`` against each of twelve misbehaviours, one at a time.

    Where a case of the criterion names two misbehaviours, (e), (g), (h) and
    (j), each is its own case, so that each alone is seen to fail the finding.
    None of these is Dataerai's behaviour: each stands for an instance that
    breaks the assumption of that finding (``dataerai_server``'s
    ``same_title_upsert`` and the rest). "What was sent and what came back"
    is judged where what came back is one text: the other title (a), the
    second asset's or collection's ID (b, d), the altered values (f, g, h),
    ``derived_from`` (i) and the status ``failed`` (l).
    """
    started = {case: _start_instance() for case in CASES_48}
    try:
        for case, (_, misbehave, _) in CASES_48.items():
            misbehave(started[case][0])
        results = run_all({case: (lambda c=case: _check(started[c][0], tmp_path / c, "--write"))
                           for case in CASES_48})
        wrong = {case: problems for case in CASES_48
                 if (problems := _judge_48(case, results[case], started[case][0]))}
    finally:
        for server, storage in started.values():
            server.stop()
            storage.stop()
    assert wrong == {}, _report(wrong, len(CASES_48))


# --- AC-0001-49 ---------------------------------------------------------------

KADI_CHECK_TESTS = ("test_check_catalog_reports_a_backend_that_duplicates",
                    "test_check_catalog_passes_against_a_conforming_manager")


def _function_text(source: str, name: str) -> str | None:
    """The text of the module-level function ``name``, its decorators included."""
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            return "\n".join(source.splitlines()[first - 1:node.end_lineno])
    return None


def test_ac_0001_49_kadis_check_is_as_it_was(tmp_path):
    """The criterion's command passes both of Kadi's check tests, whose text is the base's.

    The outcome of each is read from a JUnit report in the test's own folder;
    ``-p no:cacheprovider`` keeps the run from leaving a cache in the checkout.
    """
    report = tmp_path / "check.xml"
    env = dict(_os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [PYTHON, "-m", "pytest", "-q", CONTRACT, "-k", "check_catalog", "-p", "no:cacheprovider",
         f"--junitxml={report}"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=300)
    tail = (done.stdout + done.stderr)[-3000:]
    assert report.exists(), tail
    cases = _junit_cases(report)
    for name in KADI_CHECK_TESTS:
        assert cases.get(name) == "passed", (name, cases, tail)

    old = subprocess.run(["git", "show", f"{CONTRACT_BASE_REF}:{CONTRACT}"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout
    new = (REPO / CONTRACT).read_text(encoding="utf-8")
    for name in KADI_CHECK_TESTS:
        assert _function_text(old, name) is not None, (name, f"not in {CONTRACT_BASE_REF}")
        assert _function_text(new, name) == _function_text(old, name), f"{name} was changed"


# --- AC-0001-67 ---------------------------------------------------------------

SCOPE_67 = {"detail": "Token does not have the required scope."}
TERMS_67 = {"code": "terms_acceptance_required", "pending": []}
ALLOCATION_67 = ("No default allocation found for this asset owner. "
                 "Ask a system admin to create one.")
PERMISSION_67 = {"detail": "You do not have permission to perform this action."}
UNRESOLVABLE_67 = "storage.invalid"
CONTENT_DECLARATION = re.compile(r"/api/assets/[^/]+/content/")
MAY_NOT_67 = r"(may|can)\s*not|cannot|can't|not (allowed|permitted)|no permission|lacks?\b"


def _answering(test, canned: Canned):
    return lambda server: server.respond(lambda r: canned if test(r) else None)


def _unresolvable_address(server: DataeraiServer) -> None:
    def _rewrite(name: str, made: str) -> str:
        split = urlsplit(made)
        return f"https://{UNRESOLVABLE_67}{split.path}?{split.query}"

    server.put_url_rewrite = _rewrite


#: Each case: how the instance answers, the runs (``--write``, and for (b) the
#: read-only check too), and what the output must say, each a pattern.
CASES_67 = {
    "a-read-scope-only": (
        _answering(lambda r: r.method != "GET", Canned(403, SCOPE_67)), [("--write",)],
        [r"\bread\b",
         r"(may|can)\s*not\s+write|can't write|not (allowed|permitted) to write|without write"
         r"|no write|read[- ]only (token|scope)",
         r"read and write|read/write|read-write|read & write|read \+ write",
         r"nothing\b.{0,60}\b(clean|remov|delet|trash)|no clean-?up"]),
    "b-terms-not-accepted": (
        _answering(lambda r: not (r.method == "GET" and r.path == ME), Canned(403, TERMS_67)),
        [("--write",), ()],
        [r"\bterms\b", r"accept", r"web ?app|browser|web interface"]),
    "c-no-default-allocation": (
        _answering(lambda r: r.method == "POST" and CONTENT_DECLARATION.fullmatch(r.path),
                   Canned(400, {"detail": ALLOCATION_67})), [("--write",)],
        [re.escape(ALLOCATION_67), r"admin", r"allocation"]),
    "d-storage-does-not-resolve": (
        _unresolvable_address, [("--write",)],
        [re.escape(UNRESOLVABLE_67), r"reach|resolv|connect", r"from (here|this)", r"admin",
         r"endpoint"]),
    "e-may-not-add-a-collection": (
        _answering(lambda r: r.method == "POST" and r.path == FOLDER_TREE_C,
                   Canned(403, PERMISSION_67)), [("--write",)],
        [rf"({MAY_NOT_67})\W+(\w+\W+){{0,6}}(add|make|creat)\w*\W+(\w+\W+){{0,6}}collection",
         re.escape(COLLECTION_VAR), r"parent|under"]),
    "f-may-write-not-upload": (
        _answering(lambda r: r.method == "POST" and CONTENT_DECLARATION.fullmatch(r.path),
                   Canned(403, PERMISSION_67)), [("--write",)],
        [rf"({MAY_NOT_67})\W+(\w+\W+){{0,6}}upload", r"\bwrite\b|\brecords?\b", r"admin",
         r"grant|permission|role"]),
}


def _judge_67(case: str, runs: list, server: DataeraiServer) -> list[str]:
    _, _, said = CASES_67[case]
    problems = []
    for args, done in runs:
        name = " ".join(["check-catalog", *args])
        if isinstance(done, BaseException):
            problems.append(f"{name} did not run to its end: {type(done).__name__}: {done}")
            continue
        shown = _shown(done)
        if done.returncode != 1:
            problems.append(f"{name} exited {done.returncode}, not 1: {shown[-600:]!r}")
        if shows_secret(shown, TOKEN):
            problems.append(f"{name} shows the token")
        if "Traceback" in shown:
            problems.append(f"{name} prints a traceback")
        unsaid = [p for p in said if not re.search(p, shown, re.I | re.S)]
        if unsaid:
            problems.append(f"{name} does not say {unsaid}: {shown[-1500:]!r}")
    if case == "a-read-scope-only" and any(r.method == "DELETE" for r in server.requests()):
        problems.append("it had nothing to clean up, and sent a DELETE")
    return problems


def test_ac_0001_67_the_check_names_what_the_token_or_the_deployment_lacks(tmp_path):
    """Each lack, one at a time, against ``check-catalog --write`` (and for (b) the read-only check).

    (a) and (e), (f): the 403s as measured (first live report, item 2 and
    section 7.0a, "Token does not have the required scope."; second live
    report, section B, "Permissions", and its finding that the collection
    role "Write" does not include content upload). (b) and (c): read in
    Dataerai's code, not measured (first live report, items 9 and 46 of its
    summary). (d): the transfer's address names ``storage.invalid``, which
    the child resolves as a name that does not exist, without a lookup
    leaving the machine.
    """
    started = {case: _start_instance() for case in CASES_67}
    try:
        for case, (lacking, _, _) in CASES_67.items():
            lacking(started[case][0])
        jobs = {f"{case} {' '.join(args)}": (
            lambda c=case, a=args: _check(started[c][0], tmp_path / f"{c}{len(a)}", *a))
            for case, (_, runs, _) in CASES_67.items() for args in runs}
        results = run_all(jobs)
        wrong = {}
        for case, (_, runs, _) in CASES_67.items():
            done = [(args, results[f"{case} {' '.join(args)}"]) for args in runs]
            problems = _judge_67(case, done, started[case][0])
            if problems:
                wrong[case] = problems
    finally:
        for server, storage in started.values():
            server.stop()
            storage.stop()
    assert wrong == {}, _report(wrong)


# --- AC-0001-99 ---------------------------------------------------------------

OTHER_ORIGIN_99 = "https://dataerai.example.org"
DEFAULT_DAEMON_MIN = "1073741824"
THOUSANDS = re.compile(r"(?<=\d)[,_   '](?=\d{3}\b)")


def _sdk_for(server: DataeraiServer, root: Path, case: str) -> Path | None:
    """The stand-in SDK for ``case``, its daemon signed in as the server's user; ``None`` for (a) and (d)."""
    if case not in ("b-daemon-usable", "c-daemon-signed-in-elsewhere"):
        return None
    server.accept_token(DAEMON_TOKEN)
    sdk = install_stand_in(root, mode="given", signed_in=True, server_url=server.url,
                           watch=[TOKEN])
    behaviour = {"server_url": OTHER_ORIGIN_99} if case.startswith("c-") else {}
    sdk.daemon(server.url, **behaviour)
    return root


def _files_of(content: dict) -> list[dict]:
    return [f for f in content.get("files", []) if isinstance(f, dict)]


def _daemon_findings(done) -> list[str]:
    """The findings numbered other than 1 to 8 that speak of the daemon."""
    return [b for n, blocks in _findings(done.stdout).items() if n not in range(1, 9)
            for b in blocks if re.search(r"daemon", b, re.I)]


def _judge_99_read_only(case: str, done, server: DataeraiServer, storage: StorageServer,
                        root: Path | None) -> list[str]:
    shown = THOUSANDS.sub("", _shown(done))
    problems = []
    if case.startswith("a-"):
        said = [r"dataerai", r"\bextra\b", r"not installed|isn't installed|is not installed",
                r"\b(single|one)\b.{0,60}\b(upload|PUT)|(upload|PUT)\w*\b.{0,60}\b(single|one)\b",
                r"whatever|regardless|any size|every file|all files|of any size|however large"]
    elif case.startswith("b-"):
        said = [r"daemon", rf"{DEFAULT_DAEMON_MIN}\s*(bytes|B)\b"]
    else:
        said = [r"daemon", rf"{re.escape(server.url)}|127\.0\.0\.1:{server.port}",
                re.escape(OTHER_ORIGIN_99), r"another|other|different",
                r"not be used|won't be used|not used|will not use|won't use|unused"]
    unsaid = [p for p in said if not re.search(p, shown, re.I | re.S)]
    if unsaid:
        problems.append(f"it does not say {unsaid}: {shown[-1500:]!r}")
    writes = _writes(server.requests())
    if writes:
        problems.append(f"the read-only check wrote: {writes}")
    if storage.requests():
        problems.append("the read-only check reached the storage")
    if root is not None:
        from .stand_in_sdk import StandInSdk

        if StandInSdk(root).calls("update_content"):
            problems.append("the read-only check asked the daemon to upload")
    return problems


def _judge_99_write(case: str, done, server: DataeraiServer, root: Path | None) -> list[str]:
    problems = []
    if case.startswith("b-"):
        from .stand_in_sdk import StandInSdk

        daemon = _daemon_findings(done)
        if not daemon or not all(_says_ok(b) for b in daemon):
            problems.append(f"no finding beyond the eight says the daemon's upload is OK: {daemon}")
        if not StandInSdk(root).calls("update_content"):
            problems.append("the daemon was not asked to upload")
        listed = [c for versions in server.contents.values() for c in versions
                  if c["status"] == "available" and len(c["files"]) >= 2
                  and any(str(f.get("checksum", "")).startswith("blake3:")
                          and f.get("checksum_verified_at") for f in _files_of(c))]
        if not listed:
            problems.append("no version made by the daemon lists its file, verified, beside another")
    elif case.startswith("c-"):
        from .stand_in_sdk import StandInSdk

        daemon = _daemon_findings(done)
        if not daemon or not any("FAILED" in b for b in daemon):
            problems.append(f"the daemon's finding does not say FAILED: {daemon}")
        if done.returncode != 1:
            problems.append(f"exit {done.returncode}, not 1")
        if StandInSdk(root).calls("update_content"):
            problems.append("a daemon signed in to another server was asked to upload")
    else:
        eighth = _findings(done.stdout).get(8, [])
        if len(eighth) != 1 or not _says_ok(eighth[0]):
            problems.append(f"finding 8 is not one finding saying OK: {eighth}")
        else:
            said = [r"\bmeasurement\b",
                    r"(does not|doesn't|do not|not) (yet )?have|lacks?|without|missing"
                    r"|not (yet )?(available|known|offered|support)",
                    r"electron|DSS-6870|\bnine\b"]
            unsaid = [p for p in said if not re.search(p, eighth[0], re.I | re.S)]
            if unsaid:
                problems.append(f"finding 8 does not say {unsaid}: {eighth[0]!r}")
    return problems


#: Each case, and whether the read-only check and ``--write`` are judged in it.
CASES_99 = {
    "a-no-sdk": ("read-only",),
    "b-daemon-usable": ("read-only", "write"),
    "c-daemon-signed-in-elsewhere": ("read-only", "write"),
    "d-29-record-types-only": ("write",),
}


def test_ac_0001_99_the_check_shows_how_this_control_pc_signs_in_and_which_way_a_large_file_will_go(
        tmp_path):
    """The read-only check says which way a large file goes; ``--write`` tries the daemon and the types.

    (b) and (c): the stand-in SDK, its daemon signed in with its own token as
    the server's user, acting on the server as measured (second live report,
    section D); in (c) its ``auth_status()`` names another server (D.9d,
    D.15c). Configured for Dataerai sets no threshold, so it is the default,
    1073741824 bytes, which the read-only check prints. (d): the server takes
    the 29 documented record types only, and refuses another 400 naming
    ``record_type`` (measured, Q16). Each run has its own instance.
    """
    started, roots = {}, {}
    try:
        for case, modes in CASES_99.items():
            for mode in modes:
                key = f"{case} {mode}"
                started[key] = _start_instance()
                if case.startswith("d-"):
                    started[key][0].record_types = set(DOCUMENTED_RECORD_TYPES)
                roots[key] = _sdk_for(started[key][0], tmp_path / f"sdk-{case}-{mode}", case)
        results = run_all({key: (lambda k=key: _check(
            started[k][0], tmp_path / k.replace(" ", "-"),
            *(("--write",) if k.endswith(" write") else ()), sdk_root=roots[k]))
            for key in started})
        wrong = {}
        for key, done in results.items():
            case, mode = key.split(" ")
            server, storage = started[key]
            if isinstance(done, BaseException):
                wrong[key] = [f"the check did not run to its end: {type(done).__name__}: {done}"]
                continue
            problems = (_judge_99_read_only(case, done, server, storage, roots[key])
                        if mode == "read-only" else _judge_99_write(case, done, server, roots[key]))
            if shows_secret(_shown(done), TOKEN):
                problems.append("the token is shown")
            if "Traceback" in _shown(done):
                problems.append("a traceback is printed")
            if problems:
                wrong[key] = problems
    finally:
        for server, storage in started.values():
            server.stop()
            storage.stop()
    assert wrong == {}, _report(wrong)


# === S-0001-8: a run deposits itself ============================================
#
# A run is made by ``run_single_frame`` with ``MockMicroscope`` (the
# requirement's "a run on disk"), with a run ID the test chooses so that its
# identifier, ``make_identifier(sample, run)``, is known before it is made.
# ``nimbus deposit`` runs in a child that reaches the loopback only and cannot
# import ``dataerai``, so every file goes by presigned ``PUT`` (Q18); a run
# made in this process deposits itself with ``dataerai`` unimportable too. The
# server and the storage store what they are sent, as ``dataerai_server``
# says: the lookup across the project and the create (first live report,
# items 3 and 11; second live report, section A), the folder-tree call
# (second live report, section B), the metadata lock (section C) and the
# upload by presigned ``PUT`` (first live report, item 9).

from .outside import acquire, closed_port, edit_manifest, make_run, read_manifest  # noqa: E402

SAMPLE_S3 = "fkf-tio2-20260808-03"
SAMPLE_S4 = "fkf-tio2-20260808-04"
DEPOSIT_S = 120


def _identifier(sample_id: str, run_id: str) -> str:
    from nimbus.catalog import make_identifier

    return make_identifier(sample_id, run_id)


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for piece in iter(lambda: handle.read(1 << 20), b""):
            digest.update(piece)
    return digest.hexdigest()


def _deposit(directory: Path, variables: dict[str, str], home: Path
             ) -> subprocess.CompletedProcess[str]:
    """``nimbus deposit <directory>`` as a person runs it, ``dataerai`` not importable."""
    return run_offline(["deposit", str(directory)], variables, home, blocked=("dataerai",),
                       timeout=DEPOSIT_S)


def _said(done: subprocess.CompletedProcess[str]) -> str:
    return f"exit {done.returncode}\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}"


def _the_asset(server: DataeraiServer, identifier: str) -> str:
    held = server.assets_titled(identifier)
    assert len(held) == 1, (identifier, held, _writes(server.requests()))
    return held[0]


def _child_of(server: DataeraiServer, sample_id: str) -> str:
    children = [c["id"] for c in server.children_of(COLLECTION_C) if c["title"] == sample_id]
    assert len(children) == 1, (sample_id, server.children_of(COLLECTION_C))
    return children[0]


def _listed_files(server: DataeraiServer, asset: str) -> dict[str, dict]:
    """The files the asset's current content lists, by name."""
    current = server.current_content(asset) or {}
    return {f.get("filename"): f for f in current.get("files", []) if isinstance(f, dict)}


def _stored(server: DataeraiServer, asset: str) -> dict:
    with server._lock:
        return json.loads(json.dumps(server.assets[asset]["metadata"]))


def _run_ids(tag: str, n: int) -> list[str]:
    return [f"run-20261209T1000{k:02d}-{tag}{k:02d}" for k in range(n)]


# --- AC-0001-50 ---------------------------------------------------------------


def _deposit_50(server: DataeraiServer, root: Path, home: Path):
    """A run of ``S`` on disk, deposited by ``nimbus deposit``; the run, ``I`` and what it said."""
    _microscopy_server(server)
    run = make_run(root, SAMPLE_S, _run_ids("a5", 1)[0])
    identifier = _identifier(SAMPLE_S, run.run_id)
    done = _deposit(run.directory, dataerai_env(server.url), home)
    return run, identifier, done


def test_ac_0001_50_nimbus_deposit_puts_a_run_into_dataerai(dataerai, storage, tmp_path):
    """One asset in the child of ``S``, its two files listed with their SHA-256, the manifest updated.

    The requests nimbus sends are also held to AC-0001-08, AC-0001-62 and
    AC-0001-69, which S-0001-11 says hold for every later story's requests.
    """
    run, identifier, done = _deposit_50(dataerai, tmp_path / "data", tmp_path / "home")

    assert done.returncode == 0, _said(done)
    assert f"deposited as {identifier}" in done.stdout, _said(done)
    asset = _the_asset(dataerai, identifier)
    assert dataerai.collection_of(asset) == _child_of(dataerai, SAMPLE_S)
    shas = {name: _sha256_of(run.directory / name) for name in (ACQ, PREVIEW)}
    listed = _listed_files(dataerai, asset)
    assert {name: (listed.get(name) or {}).get("checksum") for name in shas} == {
        name: f"sha256:{sha}" for name, sha in shas.items()}, listed
    payloads = _stored(dataerai, asset).get("nimbus_payloads")
    assert isinstance(payloads, list), payloads
    assert sorted((p.get("filename"), p.get("sha256")) for p in payloads
                  if isinstance(p, dict)) == sorted(shas.items()), payloads
    assert read_manifest(run.directory).get("deposit") == {"identifier": identifier,
                                                           "error": None}
    strays = [f"{r.method} {r.target}" for r in dataerai.requests() if not is_dataerai_path(r.path)]
    assert strays == [], strays
    assert _request_problems(dataerai) == {}


# --- AC-0001-51 ---------------------------------------------------------------


def test_ac_0001_51_depositing_again_changes_nothing_that_did_not_change(
        dataerai, storage, tmp_path):
    """After AC-0001-50's deposit, a second one sends only ``GET`` and nothing to the storage."""
    run, identifier, first = _deposit_50(dataerai, tmp_path / "data", tmp_path / "home")
    assert first.returncode == 0, ("AC-0001-50's deposit did not go through", _said(first))
    server_before, storage_before = len(dataerai.requests()), len(storage.requests())

    again = _deposit(run.directory, dataerai_env(dataerai.url), tmp_path / "home")

    assert again.returncode == 0, _said(again)
    assert len(dataerai.assets_titled(identifier)) == 1, dataerai.assets_titled(identifier)
    sent = dataerai.requests()[server_before:]
    assert sent, "the second deposit sent nothing at all, not even the lookup"
    assert [f"{r.method} {r.path}" for r in sent if r.method != "GET"] == []
    assert [f"{r.method} {r.target}" for r in storage.requests()[storage_before:]] == []


# --- AC-0001-52 ---------------------------------------------------------------


def test_ac_0001_52_a_finished_run_deposits_itself(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """``run_single_frame`` with Dataerai configured: the asset holds the archive; the manifest says so."""
    _microscopy_server(dataerai)
    catalog_env(dataerai_env(dataerai.url))
    run_id = _run_ids("a2", 1)[0]

    run, _, _ = acquire(tmp_path / "data", SAMPLE_S, run_id)

    identifier = _identifier(SAMPLE_S, run_id)
    asset = _the_asset(dataerai, identifier)
    listed = _listed_files(dataerai, asset)
    assert (listed.get(ACQ) or {}).get("checksum") == f"sha256:{_sha256_of(run.directory / ACQ)}", \
        listed
    deposit = read_manifest(run.directory).get("deposit") or {}
    assert deposit.get("identifier") == identifier, deposit
    assert "error" in deposit and deposit["error"] is None, deposit


# --- AC-0001-53 ---------------------------------------------------------------

#: A refusal of the storage, as an S3 store words one.
STORAGE_REFUSAL_53 = (b'<?xml version="1.0" encoding="UTF-8"?><Error><Code>AccessDenied</Code>'
                      b"<Message>Access Denied</Message></Error>")
CASES_53 = ["nothing-listens", "every-request-500", "every-request-401", "never-answers",
            "storage-refuses", "folder-tree-403", "lookup-lists-two", "project-unset"]


def _two_of_each_title(req: Received) -> Canned | None:
    """The lookup answered with two assets of the title asked for, both written by nimbus."""
    if not is_lookup(req):
        return None
    title = (req.query.get("title") or [""])[0]
    return asset_page([asset_item(str(uuid.uuid4()), title, PROJECT_P,
                                  {"nimbus_identifier": title}) for _ in range(2)])


def _fault_53(case: str, server: DataeraiServer, storage, silent) -> dict[str, str]:
    """Put the fault in place; the variables "configured for Dataerai" become, with it."""
    host = server.url
    changes: dict[str, str | None] = {}
    if case == "nothing-listens":
        host = f"http://127.0.0.1:{closed_port()}"
    elif case == "every-request-500":
        server.respond(lambda r: Canned(500, b"<h1>Server Error (500)</h1>",
                                        {"Content-Type": "text/html; charset=utf-8"}))
    elif case == "every-request-401":
        server.respond(lambda r: Canned(401, {"detail": "Authentication credentials were not provided."},
                                        {"WWW-Authenticate": 'Bearer realm="api"'}))
    elif case == "never-answers":
        host = silent.url
        changes[TIMEOUT_VAR] = "1"
    elif case == "storage-refuses":
        storage.respond(lambda r: Canned(403, STORAGE_REFUSAL_53,
                                         {"Content-Type": "application/xml"})
                        if r.method == "PUT" else None)
    elif case == "folder-tree-403":
        server.respond(lambda r: Canned(403, {"detail": "You do not have permission to perform "
                                                        "this action."})
                       if (r.method, r.path) == ("POST", FOLDER_TREE_C) else None)
    elif case == "lookup-lists-two":
        server.respond(_two_of_each_title)
    elif case == "project-unset":
        changes[PROJECT_VAR] = None
    return dataerai_env(host, **changes)


@pytest.mark.parametrize("case", CASES_53)
def test_ac_0001_53_a_failure_of_the_catalogue_never_costs_an_acquisition(
        case, dataerai, storage, silent, catalog_env, no_dataerai, run_on_disk, tmp_path):
    """The run is kept and says it was not deposited; ``nimbus deposit`` fails, then redoes it.

    The 401 is as measured (first live report, item 2), and so is the 403 of
    a token whose user may not add to the parent (second live report,
    section B, "Permissions"). Every request answered 500, a server that
    never answers, a storage that refuses and a lookup that lists two assets
    of one identifier stand for an instance that is down, hung, or holds
    what a person restored from Trash (second live report, section A). With
    the fault removed the host is the server, which then stores what it is
    sent.
    """
    _microscopy_server(dataerai)
    faulty = _fault_53(case, dataerai, storage, silent)
    catalog_env(faulty)
    run_id = _run_ids("c5", 1)[0]
    identifier = _identifier(SAMPLE_S, run_id)

    run, result, caught = acquire(tmp_path / "data", SAMPLE_S, run_id)

    assert result is not None
    assert sorted(p.name for p in run.directory.iterdir()) == sorted(
        p.name for p in run_on_disk.directory.iterdir()), "the run is not as one with no catalogue"
    archive = run.directory / ACQ
    assert archive.exists()
    manifest = read_manifest(run.directory)
    assert manifest.get("complete") is True, manifest
    deposit = manifest.get("deposit") or {}
    # Since the fourth review round of 2026-12-10 (S4) a deposit that fails
    # after the asset was made names the record beside its error; the storage
    # refuses only after that. Every other case made no asset, and names none.
    made = identifier if case == "storage-refuses" else None
    assert "identifier" in deposit and deposit["identifier"] == made, deposit
    assert isinstance(deposit.get("error"), str) and deposit["error"].strip(), deposit
    told = [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)]
    assert [t for t in told if "nimbus deposit" in t and str(run.directory) in t], told

    sha_before = _sha256_of(archive)
    failed = _deposit(run.directory, faulty, tmp_path / "home")
    assert _sha256_of(archive) == sha_before
    assert failed.returncode == 1, _said(failed)
    assert "FAILED:" in failed.stdout, _said(failed)

    dataerai.respond(None)
    storage.respond(None)
    fixed = _deposit(run.directory, dataerai_env(dataerai.url, **(
        {TIMEOUT_VAR: "1"} if case == "never-answers" else {})), tmp_path / "home")
    assert fixed.returncode == 0, _said(fixed)
    assert (read_manifest(run.directory).get("deposit") or {}) == {"identifier": identifier,
                                                                   "error": None}


# --- AC-0001-54 ---------------------------------------------------------------

CASES_54 = ["a-writes-answered-400-repeating-the-authorization",
            "b-transfer-credentials-and-a-storage-403-repeating-the-url",
            "c-token-as-the-content-type"]


def _files_text(root: Path) -> dict[str, str]:
    """Every file under ``root``, as text: what nimbus wrote there, the archive among them."""
    return {str(p): p.read_bytes().decode("latin-1") for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("case", CASES_54)
def test_ac_0001_54_the_token_and_the_storages_secrets_reach_no_file_and_no_output_of_a_deposit(
        case, dataerai, storage, catalog_env, no_dataerai, tmp_path, caplog, capsys):
    """Judged as AC-0001-74: the token and every run of 12 of it, in any case, shown nowhere.

    The token is AC-0001-74's, with capital letters. (a) and (c) stand for a
    hostile instance, or something in front of one: the measured instance
    gives a token back nowhere. (b): the transfer's answer holds
    ``credentials`` as measured (first live report, item 9, transcript item
    9.2), here AC-0001-66's three texts and signature; the storage's 403
    repeats the URL it was asked, as an S3 store's ``Resource`` does.
    Shown is what ``run_single_frame`` printed, logged and warned in this
    process, what ``nimbus deposit`` printed, logged (at ``DEBUG``) and
    warned in its child, and every file under the data root and the child's
    home.
    """
    _microscopy_server(dataerai)
    dataerai.accept_token(TOKEN_74)
    secrets = {"token": TOKEN_74}
    if case.startswith("a-"):
        dataerai.respond(lambda r: Canned(400, {"detail": "Refused for "
                                                + ", ".join(r.header_values("Authorization"))})
                         if r.method != "GET" else None)
    elif case.startswith("b-"):
        dataerai.credentials = dict(CREDENTIALS_66)
        dataerai.signature = SIGNATURE_66
        storage.respond(lambda r: Canned(403, (
            "<Error><Code>AccessDenied</Code><Message>Request has expired</Message>"
            f"<Resource>{r.target}</Resource></Error>").encode(),
            {"Content-Type": "application/xml"}) if r.method == "PUT" else None)
        secrets.update(CREDENTIALS_66)
        secrets["signature"] = SIGNATURE_66
    else:
        dataerai.decorate(_header_decorator("Content-Type", TOKEN_74))
    variables = dataerai_env(dataerai.url, **{PAT_VAR: TOKEN_74})
    catalog_env(variables)
    caplog.set_level(logging.DEBUG)
    capsys.readouterr()

    run, _, caught = acquire(tmp_path / "data", SAMPLE_S, _run_ids("d5", 1)[0])
    out = capsys.readouterr()
    shown = run_showing([["deposit", str(run.directory)]], variables, tmp_path / "home")

    places = {"output": out.out, "error output": out.err,
              "warnings": "\n".join(str(w.message) for w in caught),
              "log": "\n".join(f"{rec.getMessage()}\n{rec.exc_text or ''}"
                               for rec in caplog.records),
              "child's output": shown.stdout, "child's error output": shown.stderr,
              **_files_text(tmp_path / "data"), **_files_text(tmp_path / "home")}
    found = {f"{name} in {where}": shows_secret(text, secret)[:2]
             for name, secret in secrets.items() for where, text in places.items()
             if shows_secret(text, secret)}
    assert found == {}, found
    urls = [f"{r.method} {r.target[:120]}" for r in [*dataerai.requests(), *storage.requests()]
            if shows_secret(r.target, TOKEN_74)]
    assert urls == [], urls
    assert dataerai.requests(), "nothing reached the server, so nothing was given back"


# --- AC-0001-55 ---------------------------------------------------------------


def _names_the_archive(r: Received) -> bool:
    return ACQ in r.target or ACQ.encode() in r.body


def test_ac_0001_55_a_payload_is_referenced_for_its_size_only_where_a_site_set_a_threshold(
        dataerai, storage, tmp_path):
    """Unset, both files are uploaded; set to the archive's size ``A``, the archive is referenced.

    The archive is referenced by an entry of ``nimbus_external_payloads``, as
    the conventions' table says; the preview, smaller than ``A``, is uploaded.
    """
    _microscopy_server(dataerai)
    first, second = (make_run(tmp_path / "data", SAMPLE_S, run_id)
                     for run_id in _run_ids("e5", 2))
    archive = second.directory / ACQ
    size_a = archive.stat().st_size
    assert (second.directory / PREVIEW).stat().st_size < size_a

    unset = _deposit(first.directory, dataerai_env(dataerai.url), tmp_path / "home")
    assert unset.returncode == 0, _said(unset)
    asset = _the_asset(dataerai, _identifier(SAMPLE_S, first.run_id))
    assert set(_listed_files(dataerai, asset)) >= {ACQ, PREVIEW}, _listed_files(dataerai, asset)
    assert not _stored(dataerai, asset).get("nimbus_external_payloads"), _stored(dataerai, asset)

    server_before, storage_before = len(dataerai.requests()), len(storage.requests())
    at_a = _deposit(second.directory, dataerai_env(dataerai.url, **{MAX_BYTES_VAR: str(size_a)}),
                    tmp_path / "home")
    assert at_a.returncode == 0, _said(at_a)
    asset = _the_asset(dataerai, _identifier(SAMPLE_S, second.run_id))
    naming = [f"{r.method} {r.target}" for r in dataerai.requests()[server_before:]
              if (r.path.startswith(_content_path(asset)) or r.path.startswith("/api/transfers/"))
              and _names_the_archive(r)]
    naming += [f"storage {r.method} {r.target}" for r in storage.requests()[storage_before:]
               if _names_the_archive(r)]
    assert naming == [], naming
    referenced = _stored(dataerai, asset).get("nimbus_external_payloads")
    assert isinstance(referenced, list) and len(referenced) == 1, referenced
    entry = referenced[0]
    assert os.path.realpath(str(entry.get("uri"))) == os.path.realpath(archive), entry
    assert entry.get("size_bytes") == size_a, entry
    assert entry.get("sha256") == _sha256_of(archive), entry
    listed = _listed_files(dataerai, asset)
    assert (listed.get(PREVIEW) or {}).get("checksum") == \
        f"sha256:{_sha256_of(second.directory / PREVIEW)}", listed
    assert ACQ not in listed, listed


# --- AC-0001-100 --------------------------------------------------------------

#: The record type each of AC-0001-100's runs is written with, by the rule.
TYPES_100 = ["stem_imaging", "stem_imaging", "stem_imaging", "eds", "experiment"]


def _runs_100(root: Path) -> list:
    """Two runs of ``S`` and one of ``S2``; one whose manifest names ``eds_map``; one naming none.

    The last two are of samples of their own, so that ``S`` holds its two
    runs only. The last stands for "a run with no experiment given": its
    manifest names none, and ``deposit_run`` is given none.
    """
    samples = [SAMPLE_S, SAMPLE_S, SAMPLE_S2, SAMPLE_S3, SAMPLE_S4]
    runs = [make_run(root, sample, run_id) for sample, run_id in zip(samples, _run_ids("f1", 5))]
    edit_manifest(runs[3].directory, lambda m: m.update(experiment="eds_map"))
    edit_manifest(runs[4].directory, lambda m: m.pop("experiment", None))
    return runs


def test_ac_0001_100_a_run_lands_in_its_samples_collection_with_its_techniques_type(
        dataerai, storage, catalog_env, no_dataerai, tmp_path):
    """One child of ``C`` a sample; each asset of the type the rule gives; ``get`` gives ``experiment``.

    The server knows the nine record types of DSS-6870 besides the
    documented ones (Q16's recommendation; the instance measured did not
    have them).
    """
    _microscopy_server(dataerai)
    runs = _runs_100(tmp_path / "data")
    identifiers = [_identifier(r.sample_id, r.run_id) for r in runs]

    said = [_deposit(r.directory, dataerai_env(dataerai.url), tmp_path / "home") for r in runs[:4]]
    assert [d.returncode for d in said] == [0] * 4, [_said(d) for d in said]
    catalog_env(dataerai_env(dataerai.url))
    from nimbus.runs.storage import deposit_run

    last = runs[4]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        outcome = deposit_run(last.directory, sample_id=last.sample_id, run_id=last.run_id)
    assert outcome == {"identifier": identifiers[4], "error": None}, outcome

    assets = [_the_asset(dataerai, i) for i in identifiers]
    child_s, child_s2 = _child_of(dataerai, SAMPLE_S), _child_of(dataerai, SAMPLE_S2)
    in_s = {a for a, place in dataerai.placement.items()
            if place == child_s and a not in dataerai.trashed}
    in_s2 = {a for a, place in dataerai.placement.items()
             if place == child_s2 and a not in dataerai.trashed}
    assert (in_s, in_s2) == ({assets[0], assets[1]}, {assets[2]})
    assert [dataerai.assets[a]["record_type"] for a in assets] == TYPES_100
    backend = _dataerai_backend(dataerai, catalog_env)
    assert [getattr(backend.get(i), "record_type", None) for i in identifiers] == \
        ["experiment"] * 5


def _base_source(root: Path) -> Path:
    """The ``src`` folder of ``agents/base``, written under ``root``."""
    archive = subprocess.run(["git", "archive", CONTRACT_BASE_REF, "src"], cwd=REPO,
                             capture_output=True, check=True, timeout=60).stdout
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(root, filter="data")
    return root / "src"


def _kadi_deposit(directory: Path, home: Path, source: Path | None) -> list[tuple]:
    """``nimbus deposit`` with Kadi configured, from ``source`` (``None``: this checkout); what it sent.

    Each deposit has a server of its own that answers Kadi's record paths
    (``kadi_records``); what is compared is each request's method, target,
    body and headers but ``Host``, which names the server's port.
    """
    server = DataeraiServer(TOKEN).start()
    try:
        kadi_records(server)
        env = subprocess_env({HOST_VAR: server.url, PAT_VAR: TOKEN}, home)
        if source is not None:
            env["PYTHONPATH"] = str(source)
        home.mkdir(parents=True, exist_ok=True)
        subprocess.run([PYTHON, "-m", "nimbus.tools", "deposit", str(directory)], env=env,
                       cwd=str(home), capture_output=True, timeout=DEPOSIT_S)
        return [(r.method, r.target, r.body, [(k, v) for k, v in r.headers if k.lower() != "host"])
                for r in server.requests()]
    finally:
        server.stop()


def test_ac_0001_100_a_kadi_deposit_of_the_same_runs_sends_what_it_sent_on_the_base(tmp_path):
    """Each run directory of AC-0001-100, deposited with Kadi by ``agents/base`` and by this checkout.

    ``agents/base``'s ``src`` is written to the test's folder and put first
    on the child's import path. Each deposit is made from a copy of the run
    directory of its own, so neither sees what the other wrote in the
    manifest.
    """
    import shutil

    runs = _runs_100(tmp_path / "data")
    source = _base_source(tmp_path / "base")
    jobs = {}
    for n, run in enumerate(runs):
        for which, src in (("base", source), ("this", None)):
            copy = tmp_path / which / str(n) / run.directory.name
            shutil.copytree(run.directory, copy)
            jobs[f"{n} {which}"] = (lambda c=copy, h=tmp_path / f"home-{which}-{n}", s=src:
                                    _kadi_deposit(c, h, s))
    sent = run_all(jobs, workers=8)

    errors = {k: v for k, v in sent.items() if isinstance(v, BaseException)}
    assert errors == {}, errors
    for n in range(len(runs)):
        base, this = sent[f"{n} base"], sent[f"{n} this"]
        assert base, f"the base's Kadi deposit of run {n} sent nothing"
        assert all(target.startswith("/api/v1/") for _, target, _, _ in base), base
        assert this == base, (n, [(m, t) for m, t, _, _ in this], [(m, t) for m, t, _, _ in base])


# === S-0001-9 — the documentation a user reads =====================================
#
# These criteria are about what four files say. A test reads them as text and looks
# for the marks each statement leaves: the names, numbers and words the criterion
# itself uses, together in one table row, one sentence or one part under one heading
# (``documents``). It cannot judge that a sentence is clear or true; a person reading
# the files is the final check, and these tests are what that person need not do.


def _missing(text: str, marks: dict[str, list[str]], flags: int = re.IGNORECASE) -> list[str]:
    """The statements of ``marks`` that no sentence of ``text`` makes.

    Each statement is a list of patterns that must all match one sentence.
    """
    from .documents import sentences_with

    return [what for what, patterns in marks.items()
            if not sentences_with(text, *patterns, flags=flags)]


# --- AC-0001-56 ---------------------------------------------------------------

#: The catalogue table's rows, each by its variable, and the marks of its default.
#: The defaults are the requirement's own (its table "What a person sets", and
#: ``NIMBUS_CATALOG_INSECURE`` off where unset); each row must say one.
_CATALOGUE_ROWS = {
    "NIMBUS_CATALOG_BACKEND": [r"default|unset", r"`kadi`"],
    "NIMBUS_CATALOG_HOST": [r"default|unset|\bnone\b"],
    "NIMBUS_CATALOG_PAT": [r"default|unset|\bnone\b"],
    "NIMBUS_CATALOG_CA_BUNDLE": [r"default|unset", r"system trust store"],
    "NIMBUS_CATALOG_INSECURE": [r"default|unset"],
    "NIMBUS_CATALOG_EXTERNAL_BASE_URI": [r"default|unset|\bnone\b"],
    "NIMBUS_CATALOG_DATAERAI_PROJECT": [r"required|default"],
    "NIMBUS_CATALOG_DATAERAI_COLLECTION": [r"required|default"],
    "NIMBUS_CATALOG_UPLOAD_MAX_BYTES": [r"default|unset", r"\bnone\b|no (size )?limit|not set"],
    "NIMBUS_CATALOG_DATAERAI_DAEMON_MIN_BYTES": [r"default", r"\b1073741824\b"],
    "NIMBUS_CATALOG_DATAERAI_TIMEOUT_S": [r"default", r"\b30\b"],
}

_BOTH_BACKENDS = r"both backends|either backend|for (both|either)\b|kadi and dataerai|dataerai and kadi"


def test_ac_0001_56_the_catalogue_table_names_every_variable_with_its_default():
    """AC-0001-56, its first sentences: the catalogue table of ``DEPLOYMENT.md``.

    The catalogue table is the Markdown table that names ``NIMBUS_CATALOG_HOST`` in a
    row's first cell. Each of the eleven variables has a row whose first cell names it,
    and the row says its default (the marks in ``_CATALOGUE_ROWS``). The row of
    ``_INSECURE`` says the Dataerai backend refuses it; the row of ``_DATAERAI_COLLECTION``
    calls it the parent; the rows of ``_UPLOAD_MAX_BYTES`` and ``_CA_BUNDLE`` each say both
    backends read it. Somewhere the document says, in one sentence, that ``SSL_CERT_FILE``
    and ``SSL_CERT_DIR`` are not read, as the code does not read them, and no sentence
    says they widen trust.
    """
    from .documents import read_document, sentences_with, table_rows, tables

    text = read_document("DEPLOYMENT.md")
    found = [t for t in tables(text)
             if any(r and "`NIMBUS_CATALOG_HOST`" in r[0] for r in table_rows(t))]
    assert len(found) == 1, f"DEPLOYMENT.md has {len(found)} tables naming NIMBUS_CATALOG_HOST"
    rows = {}
    for cells in table_rows(found[0]):
        m = re.fullmatch(r"`(NIMBUS_CATALOG_[A-Z_]+)`", cells[0])
        if m:
            rows[m.group(1)] = " ".join(cells[1:])

    problems = []
    for name, marks in _CATALOGUE_ROWS.items():
        if name not in rows:
            problems.append(f"no row for {name}")
            continue
        problems += [f"the row of {name} does not say its default ({p})"
                     for p in marks if not re.search(p, rows[name], re.IGNORECASE)]
    said = {
        "NIMBUS_CATALOG_INSECURE": [r"dataerai", r"refus|reject"],
        "NIMBUS_CATALOG_DATAERAI_COLLECTION": [r"parent"],
        "NIMBUS_CATALOG_UPLOAD_MAX_BYTES": [_BOTH_BACKENDS],
        "NIMBUS_CATALOG_CA_BUNDLE": [_BOTH_BACKENDS],
    }
    for name, marks in said.items():
        problems += [f"the row of {name} does not say {p!r}"
                     for p in marks if name in rows and not re.search(p, rows[name], re.IGNORECASE)]

    # The code does not read them (``dataerai_http.py``): the sentence that is true
    # says they are not read, and none may say they widen trust.
    widen = sentences_with(text, r"`SSL_CERT_FILE`", r"`SSL_CERT_DIR`", r"widen|trust")
    denied = sentences_with(text, r"SSL_CERT_(FILE|DIR)`?,? (and `?SSL_CERT_(FILE|DIR)`? )?"
                                  r"(are|is) (not|never|ignored)")
    if not [s for s in widen if s in denied]:
        problems.append("no sentence says SSL_CERT_FILE and SSL_CERT_DIR are not read")
    problems += [f"says they widen trust: {s[:200]!r}" for s in widen
                 if not re.search(r"\bnot\b|n't\b|\bnever\b|\bignor", s, re.IGNORECASE)]
    assert problems == [], "\n".join(problems)


#: The seven things the part on Dataerai says, in the criterion's order. Each has a
#: lead, a mark that begins it, which must come after the previous lead; and the
#: statements it holds, each a list of patterns one sentence of the part must match.
_DATAERAI_PART = [
    ("1. what an administrator must have done", r"`PAT_MANAGEMENT_ENABLED`", {
        "the platform feature personal_access_tokens": [r"`personal_access_tokens`"],
        "API tokens switched on in both places": [r"`PAT_MANAGEMENT_ENABLED`|`personal_access_tokens`",
                                                  r"both|and the|as well"],
        "the user a member of an organisation": [r"member", r"organi[sz]ation"],
        "a project they may write to and an allocation": [r"project", r"allocation"],
        "a parent collection the user may add collections and assets to and upload to":
            [r"parent", r"collection", r"asset", r"upload"],
        "the collection role Write does not include uploading":
            [r"\bWrite\b", r"upload", r"\bnot\b|n't\b|\bwithout\b|\bexclud"],
        "REPO_AGENT_PUBLIC_ENDPOINT, reachable by the control PC":
            [r"`REPO_AGENT_PUBLIC_ENDPOINT`", r"reach"],
        "over https where the daemon is used": [r"https", r"daemon"],
        "the instance's terms accepted in a browser": [r"terms", r"browser"],
        "the electron-microscopy record types": [r"record types?", r"electron"],
        "what nimbus writes until the instance has them": [r"record types?|type", r"until|meanwhile|before"],
    }),
    ("2. the two ways to sign in", r"\b30\b[^.]{0,40}\b90\b[^.]{0,40}\b365\b", {
        "a token in NIMBUS_CATALOG_PAT, made in the web app": [r"`NIMBUS_CATALOG_PAT`|token", r"web app"],
        "with read and write": [r"read and write|read-write|read/write"],
        "for 30, 90 or 365 days": [r"\b30\b", r"\b90\b", r"\b365\b", r"days?"],
        "not renewed": [r"renew"],
        "dataerai auth login with pip install nimbus[dataerai]":
            [r"pip install[^`]*nimbus\[dataerai\]"],
        "dataerai auth login": [r"dataerai auth login"],
        "the variable wins": [r"`NIMBUS_CATALOG_PAT`", r"\bwins?\b|precedence|over the|in preference"],
        "a stored sign-in only for the server it was made for":
            [r"sign-in|signed in|sign in", r"\bonly\b", r"server|host"],
        "an unattended control PC signs in with a token (--pat-stdin)":
            [r"unattended", r"dataerai auth login --pat-stdin"],
    }),
    ("3. what the daemon needs", r"writable", {
        "the daemon needs its own stored sign-in": [r"daemon", r"sign-in|signed in|sign in"],
        "the daemon does not read a token from the environment":
            [r"daemon", r"environment", r"\bnot\b|n't\b|never"],
        "no directory above its configuration folder writable by group or others":
            [r"writable", r"group", r"other"],
    }),
    ("4. how the project and the parent collection are found",
     r"`nimbus check-catalog --places`", {
        "the project and the parent collection found with --places":
            [r"`nimbus check-catalog --places`", r"project|parent|collection"],
    }),
    ("5. how the instance is checked", r"`(nimbus check-catalog )?--write`", {
        "nimbus check-catalog and then --write": [r"`nimbus check-catalog( --write)?`"],
        "only --write shows whether the token may write and upload":
            [r"--write", r"\bonly\b", r"upload"],
        "the check leaves two records in Trash": [r"two records|both records", r"Trash"],
        "which hold quota until deleted there": [r"quota", r"delet"],
        "and one collection, nimbus-selfcheck": [r"`nimbus-selfcheck`", r"collection"],
    }),
    ("6. how a run is deposited and a failed one redone", r"`nimbus deposit\b", {
        "how a run is deposited": [r"`nimbus deposit\b"],
        "how a failed deposit is redone": [r"fail", r"again|redo|re-?run|retry|repeat"],
    }),
    ("7. the limits", r"`(NIMBUS_CATALOG)?_UPLOAD_MAX_BYTES`", {
        "no size limit unless _UPLOAD_MAX_BYTES is set":
            [r"_UPLOAD_MAX_BYTES`", r"no (size )?limit|unless|unset|not set"],
        "what a reference holds": [r"referenc", r"uri|sha256|checksum|size"],
        "which files go through the daemon": [r"daemon", r"_DAEMON_MIN_BYTES`|at or above|larger|over"],
        "without the daemon a file goes by one upload": [r"\bone\b[^.]{0,40}(upload|`?PUT`?)|single upload"],
        "which the storage may refuse for its size": [r"storage", r"refus|reject", r"size|large"],
        "an upload's address lives under an hour": [r"address|URL", r"hour"],
        "a killed upload is cleared at the latest an hour later":
            [r"killed|interrupted|stopped|abandoned", r"clear|remov", r"hour"],
        "quota is the instance's": [r"quota", r"instance"],
        "Trash does not free quota": [r"quota", r"Trash", r"\bnot\b|n't\b|until|never"],
        "a record is found by its title across the project": [r"title", r"project", r"found|find|look"],
        "a renamed asset is not found and is deposited afresh": [r"renamed"],
        "an asset in Trash is deposited afresh": [r"Trash", r"afresh|anew|a new|again"],
        "two assets of one title are refused until a person renames or removes one":
            [r"two assets|several assets|more than one asset", r"refus", r"renam|remov|delet"],
        "a record made by hand can be linked to and is never overwritten":
            [r"by hand|by a person|manually", r"never|not"],
        "a record made by hand can be linked to": [r"by hand|by a person|manually", r"link"],
        "an asset stays in the collection it was made in":
            [r"asset", r"collection", r"stays|remains|never moved|not moved|is not moved"],
        "metadata cannot make a request larger than 2621440 bytes": [r"\b2621440\b", r"metadata"],
        "a string that is JSON text shows as the structure": [r"JSON", r"structure|object|array"],
        "a float of 1e16 or more as an integer": [r"\b1e16\b", r"integer"],
        "a NUL as U+FFFD": [r"NUL|U\+0000", r"U\+FFFD"],
        "the metadata holds the path each file was uploaded from":
            [r"metadata", r"path", r"uploaded from|read from|`source`"],
        "description, type and tags are last-write-wins, the metadata is not":
            [r"last[- ]write[- ]wins", r"description", r"tags", r"metadata"],
        "links past the 500th outgoing one cannot be read back": [r"\b500(th)?\b", r"link"],
        "a token expires": [r"token", r"expir"],
    }),
]


def test_ac_0001_56_a_part_on_dataerai_says_each_thing_in_order():
    """AC-0001-56, its numbered list: the part of ``DEPLOYMENT.md`` on Dataerai.

    The part is the one under a heading that names Dataerai, with every heading under
    it. Each of the criterion's seven items begins with a lead (``_DATAERAI_PART``)
    that comes after the previous item's lead; and each statement of the item is made
    by a sentence of the part, a sentence that holds all of that statement's marks.
    Where a statement is what nimbus writes, or how something is redone, its marks are
    loose: the test looks for the subject, not for the wording.
    """
    from .documents import first_after, flat, parts_titled, read_document

    text = read_document("DEPLOYMENT.md")
    found = parts_titled(text, r"dataerai")
    problems, at = [], 0
    if found:
        part = max(found, key=lambda p: len(p.text)).text
    else:
        problems.append("DEPLOYMENT.md has no heading that names Dataerai; the rest is of the whole file")
        part = text
    for item, lead, statements in _DATAERAI_PART:
        where = first_after(flat(part), lead, at)
        if where < 0:
            problems.append(f"{item}: its lead {lead!r} is not in the part after the item before")
        else:
            at = where
        problems += [f"{item}: says nothing of {what}"
                     for what in _missing(part, statements)]
    assert problems == [], "\n".join(problems)


# --- AC-0001-57 ---------------------------------------------------------------


def test_ac_0001_57_the_readme_names_dataerai_and_its_extra():
    """AC-0001-57, of ``README.md``.

    One sentence says Dataerai deposition needs no extra; one says the ``dataerai``
    extra adds the stored sign-in and large uploads (a sentence, list item or code line
    naming the extra, a sign-in and large files or the daemon); and a part of the README
    that names Dataerai points to ``DEPLOYMENT.md``.
    """
    from .documents import parts, read_document

    text = read_document("README.md")
    problems = _missing(text, {
        "Dataerai deposition needs no extra":
            [r"dataerai", r"no extra|without (any |an |the )?(`dataerai` )?extra|needs? nothing"
                          r"|no (optional )?dependenc|standard library"],
        "the dataerai extra adds the stored sign-in and large uploads":
            [r"dataerai", r"extra|\[[^\]]*dataerai[^\]]*\]", r"sign-in|sign in|auth login",
             r"large|daemon|big"],
    })
    lines = [ln for ln in text.splitlines()
             if re.search(r"\[[^\]]*dataerai[^\]]*\]", ln, re.IGNORECASE)
             and re.search(r"sign-in|sign in|auth login", ln, re.IGNORECASE)
             and re.search(r"large|daemon", ln, re.IGNORECASE)]
    if lines:
        problems = [p for p in problems if not p.startswith("the dataerai extra")]
    if not [p for p in parts(text)
            if re.search(r"dataerai", p.title + p.text, re.IGNORECASE)
            and "DEPLOYMENT.md" in p.text and p.level <= 2]:
        problems.append("no part that names Dataerai points to DEPLOYMENT.md")
    assert problems == [], "\n".join(problems)


#: The places of ``llm.md`` that name the Dataerai backend, each by its heading.
_LLM_PARTS = {
    "its package map": r"package map",
    "its data path": r"data path",
    "its section on CatalogBackend": r"CatalogBackend",
    "its section on doubles and the first-contact check": r"test|double|first[- ]contact",
}


def test_ac_0001_57_llm_md_names_dataerai_where_the_architecture_is_told():
    """AC-0001-57, of ``llm.md``.

    The parts under the headings of its package map, its data path, its section on
    ``CatalogBackend`` and its section on how the package is tested (its doubles and the
    first-contact check, ``nimbus check-catalog``) each name Dataerai. The section on
    ``CatalogBackend`` names ``sample_id`` and ``experiment``. The table of variables
    (the table naming ``NIMBUS_CATALOG_HOST``) names Dataerai, and a row of it naming
    ``_UPLOAD_MAX_BYTES`` and ``_CA_BUNDLE`` says both backends read them. The
    paragraph on dependencies (from its bold ``Dependencies`` to the next heading or rule)
    names the ``dataerai`` extra.
    """
    from .documents import parts_titled, read_document, table_rows, tables

    text = read_document("llm.md")
    problems = []
    for where, heading in _LLM_PARTS.items():
        found = parts_titled(text, heading)
        if not found:
            problems.append(f"no heading for {where}")
        elif not any(re.search(r"dataerai", p.text, re.IGNORECASE) for p in found):
            problems.append(f"{where} does not name Dataerai")
    backend = parts_titled(text, r"CatalogBackend")
    if backend and not (re.search(r"`sample_id`", backend[0].text)
                        and re.search(r"`experiment`", backend[0].text)):
        problems.append("the section on CatalogBackend does not name sample_id and experiment")
    tested = parts_titled(text, r"test|double|first[- ]contact")
    if tested and not any(re.search(r"check[-_]catalog", p.text) for p in tested):
        problems.append("the section on doubles does not name the first-contact check")

    variables = [t for t in tables(text) if "NIMBUS_CATALOG_HOST" in t]
    if not variables:
        problems.append("no table of variables names NIMBUS_CATALOG_HOST")
    else:
        if not re.search(r"dataerai", variables[0], re.IGNORECASE):
            problems.append("the table of variables does not name Dataerai")
        both = [" | ".join(r) for r in table_rows(variables[0])
                if re.search(_BOTH_BACKENDS, " ".join(r), re.IGNORECASE)]
        for name in ("_UPLOAD_MAX_BYTES", "_CA_BUNDLE"):
            if not any(name in r for r in both):
                problems.append(f"the table does not say both backends read {name}")

    m = re.search(r"\*\*Dependencies\.?\*\*(.*?)(?=\n#|\n---)", text, re.DOTALL)
    if not m:
        problems.append("no paragraph on dependencies")
    elif not re.search(r"`dataerai`", m.group(1)):
        problems.append("the paragraph on dependencies does not name the dataerai extra")
    assert problems == [], "\n".join(problems)


def test_ac_0001_57_the_changelog_has_an_entry_under_unreleased():
    """AC-0001-57, of ``CHANGELOG.md``: under its heading that says Unreleased, an entry names Dataerai."""
    from .documents import parts_titled, read_document

    unreleased = parts_titled(read_document("CHANGELOG.md"), r"unreleased")
    assert unreleased, "CHANGELOG.md has no heading that says Unreleased"
    assert re.search(r"^\s*[-*] .*dataerai", unreleased[0].text,
                     re.IGNORECASE | re.MULTILINE), "no entry under Unreleased names Dataerai"


#: What none of the four files may say, each as patterns one sentence must all match,
#: and a negation that, in the same sentence, takes the statement back.
_NEVER_SAID = {
    "that Kadi is the only backend": [
        [r"kadi", r"\bonly\b[^.]{0,40}\b(backend|catalog(ue)?|implementation)\b"
                  r"|\b(backend|catalog(ue)?|implementation)\b[^.]{0,20}\bonly\b"
                  r"|\bsole\b|\bsingle (backend|catalog)"]],
    "that one implementation is planned": [
        [r"\bplanned\b", r"\bone\b|\bsingle\b|\bonly\b"],
        [r"only one (real )?(implementation|backend)"]],
    "that a backend must be able to choose a record's ID": [
        [r"identifier (I|you|it|we) (chose|choose)"],
        [r"client-(supplied|chosen|assigned) (identifier|id)"],
        [r"\b(must|required|requires?|needs? to)\b",
         r"\b(choose|chose|supply|assign)\b[^.]{0,40}\b(id|ids|identifier|identifiers)\b"]],
}

_NEGATED = r"\bnot\b|n't\b|\bno longer\b|\bneed not\b|\bnever\b|\bwithout\b"


def test_ac_0001_57_none_says_kadi_is_the_only_backend_or_that_a_backend_chooses_ids():
    """AC-0001-57, its last sentence: of ``README.md``, ``llm.md``, ``CHANGELOG.md`` and
    ``src/nimbus/catalog/backends/base.py``.

    No sentence says Kadi is the only backend, that one implementation is planned, or
    that a backend must be able to choose a record's ID: no sentence holds every mark of
    one of ``_NEVER_SAID``'s statements unless it takes it back (``_NEGATED``). The
    porting checklist that lists client-supplied identifiers as required, and the "one-line
    test" that asks for a record at an identifier the caller chose, are both such
    statements. ``CHANGELOG.md`` is read under its Unreleased heading only: an entry of
    a past release says what was true when it was released.
    """
    from .documents import parts_titled, read_document, sentences

    texts = {name: read_document(name) for name in
             ("README.md", "llm.md", "src/nimbus/catalog/backends/base.py")}
    unreleased = parts_titled(read_document("CHANGELOG.md"), r"unreleased")
    texts["CHANGELOG.md"] = unreleased[0].text if unreleased else read_document("CHANGELOG.md")
    problems = []
    for name, text in texts.items():
        for s in sentences(text):
            for what, ways in _NEVER_SAID.items():
                if any(all(re.search(p, s) if p.startswith("identifier (I")
                           else re.search(p, s, re.IGNORECASE) for p in way) for way in ways) \
                        and not re.search(_NEGATED, s, re.IGNORECASE):
                    problems.append(f"{name} says {what}: {s[:200]!r}")
    assert problems == [], "\n".join(problems)
