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
import time
import tomllib
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest

from .dataerai_server import (
    Canned,
    DataeraiServer,
    Received,
    is_dataerai_path,
    route_problems,
    shape_problems,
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
    for gap, least, most in zip(gaps, (0.5, 1.0, 2.0), (2.0, 3.0, 5.0)):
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
    assert took <= 2.0, f"the check took {took:.1f} s"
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
    """(d): with the variable set, its token is sent and the SDK is never asked."""
    _microscopy_server(dataerai)
    dataerai.accept_token(T2)
    stand_in_sdk.configure(mode="given", signed_in=True, token=T2, server_url=dataerai.url)
    catalog_env(dataerai_env(dataerai.url))

    seen = _check_seeing_everything(capsys, caplog)

    assert dataerai.requests(), (seen["code"], _text_of(seen))
    assert all(b == [f"Bearer {TOKEN}"] for b in _bearers(dataerai)), _bearers(dataerai)
    assert stand_in_sdk.calls() == [], stand_in_sdk.calls()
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
