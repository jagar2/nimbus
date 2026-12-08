"""Acceptance tests of REQ-0001, a Dataerai backend for nimbus's catalogue seam.

Written from the requirement's criteria and Dataerai's OpenAPI description,
through nimbus's outside only: the ``nimbus`` command, the names
``nimbus.catalog`` exports, ``deposit_run``, the environment, the files of a
run directory, and the HTTP requests that reach the local servers in
``dataerai_server``. A name the requirement adds to nimbus is imported inside
the test that needs it, so the suite collects before the story is built.

The requirement is ``proposed``; these follow the planner's recommendation on
each of its open questions, Q1 to Q12.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import tomllib
import warnings
from pathlib import Path

import pytest

from .dataerai_server import DataeraiServer, is_dataerai_path, shape_problems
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


# --- AC-0001-09 ---------------------------------------------------------------

CORE_DEPENDENCIES = {"numpy", "pyzmq", "tqdm", "zarr", "h5py"}
UNIMPORTABLE = ["dataerai", "kadi_apy", "httpx", "requests", "urllib3", "aiohttp",
                "boto3", "botocore"]


def _distribution(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def test_ac_0001_09_the_core_dependencies_do_not_grow():
    """No new dependency, no Dataerai software, no copy of the API's description."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    core = {_distribution(r) for r in pyproject["project"]["dependencies"]}
    assert core == CORE_DEPENDENCIES

    lists = [pyproject["project"]["dependencies"],
             pyproject.get("build-system", {}).get("requires", [])]
    lists += list(pyproject["project"].get("optional-dependencies", {}).values())
    lists += [[r for r in group if isinstance(r, str)]
              for group in pyproject.get("dependency-groups", {}).values()]
    named = {_distribution(r) for group in lists for r in group}
    assert not [n for n in named if n.startswith("dataerai")], sorted(named)

    importing = re.compile(r"^\s*(import|from)\s+dataerai\b", re.M)
    offenders = [str(p.relative_to(REPO)) for p in (REPO / "src").rglob("*.py")
                 if importing.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert offenders == []

    # The text is built so that this file does not hold it. The requirements
    # folder is left out: the criterion's own text there names the string.
    marker = "operation" + "Id:"
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True,
                             check=True).stdout.decode().split("\0")
    holding = [name for name in tracked
               if name and not name.startswith(".agent-registry/docs/")
               and (REPO / name).is_file()
               and marker.encode() in (REPO / name).read_bytes()]
    assert holding == []


def test_ac_0001_09_the_check_holds_with_other_http_libraries_unimportable(dataerai, home):
    """AC-0001-05 still holds with Dataerai's and the HTTP libraries' modules unimportable."""
    _microscopy_server(dataerai)

    result = run_blocked(UNIMPORTABLE, "nimbus", ["check-catalog"],
                         dataerai_env(dataerai.url), home)

    _assert_read_only_check_landed(dataerai, dataerai.url, result)


def test_ac_0001_09_the_backend_is_lazy_and_needs_the_token_on_use(dataerai, home):
    """Import and construction open no connection; the first operation names the token."""
    result = run_blocked(UNIMPORTABLE, "construct", ["fkf-tio2-20260808-01-run-1"],
                         dataerai_env(dataerai.url, **{PAT_VAR: None}), home)

    assert result.returncode == 0, result.stdout + result.stderr
    outcome = json.loads(result.stdout.strip().splitlines()[-1])
    assert outcome["error"] is None, outcome
    assert outcome["import_attempts"] == [], outcome
    assert outcome["construct_attempts"] == [], outcome
    assert outcome["operation_error"] and PAT_VAR in outcome["operation_error"], outcome
    assert outcome["operation_attempts"] == [], outcome
    assert dataerai.requests() == []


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
