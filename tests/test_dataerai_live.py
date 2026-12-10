"""End to end against a real Dataerai instance. Skipped unless one is named.

Every other test of the Dataerai backend runs against a stand-in server, and a
stand-in is only as right as the measurements it was built from. These run the
commands a person runs, in a child process, against an instance that exists.

They are skipped unless all four of these are set, so the ordinary suite stays
offline:

- ``NIMBUS_E2E_DATAERAI_HOST``: the instance, e.g. ``https://dataerai.example.org``
- ``NIMBUS_E2E_DATAERAI_PAT``: a token that may write
- ``NIMBUS_E2E_DATAERAI_PROJECT``: the project's ID
- ``NIMBUS_E2E_DATAERAI_COLLECTION``: the parent collection's ID

Point them at a throw-away instance or project: the check leaves two records in
the instance's Trash and a collection ``nimbus-selfcheck``, and the deposit
leaves one asset, with its files, in a collection named after the sample. An
instance on plain ``http`` on the loopback also needs
``NIMBUS_E2E_DATAERAI_INSECURE=1``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

_NAMES = {
    "NIMBUS_CATALOG_HOST": "NIMBUS_E2E_DATAERAI_HOST",
    "NIMBUS_CATALOG_PAT": "NIMBUS_E2E_DATAERAI_PAT",
    "NIMBUS_CATALOG_DATAERAI_PROJECT": "NIMBUS_E2E_DATAERAI_PROJECT",
    "NIMBUS_CATALOG_DATAERAI_COLLECTION": "NIMBUS_E2E_DATAERAI_COLLECTION",
}
_MISSING = sorted(name for name in _NAMES.values() if not os.environ.get(name))

pytestmark = pytest.mark.skipif(
    bool(_MISSING),
    reason="no real Dataerai instance named: set " + ", ".join(_MISSING),
)

SAMPLE = "fkf-tio2-20260808-01"

#: Run in a child: the record of the identifier given, read through the backend.
READ_BACK = (
    "import sys, warnings\n"
    "warnings.simplefilter('ignore')\n"
    "from nimbus.catalog import CatalogConfig, backend_for\n"
    "record = backend_for(CatalogConfig.from_env()).get(sys.argv[1])\n"
    "assert record is not None, 'not found'\n"
    "print(record.identifier); print(record.record_type); print(len(record.extras) > 0)\n"
)


def _environment() -> dict[str, str]:
    """The child's environment: the caller's, with the catalogue set to the instance named."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("NIMBUS_CATALOG_")}
    env["NIMBUS_CATALOG_BACKEND"] = "dataerai"
    for ours, theirs in _NAMES.items():
        env[ours] = os.environ[theirs]
    if os.environ.get("NIMBUS_E2E_DATAERAI_INSECURE"):
        env["NIMBUS_CATALOG_INSECURE"] = os.environ["NIMBUS_E2E_DATAERAI_INSECURE"]
    return env


def _nimbus(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "nimbus.tools", *args],
        env=_environment(), capture_output=True, text=True, timeout=600, check=False,
    )


def _said(done: subprocess.CompletedProcess[str]) -> str:
    """What the command printed, the token never among it."""
    text = done.stdout + done.stderr
    assert os.environ["NIMBUS_E2E_DATAERAI_PAT"] not in text, "the token was printed"
    return text


@pytest.fixture(scope="module")
def run_directory(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A finished mock single-frame run on disk, made with no catalogue configured."""
    import numpy as np

    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.microscopes.mock import MockMicroscope

    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("NIMBUS_CATALOG_")}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = run_single_frame(
                MockMicroscope(rng=np.random.default_rng(0)), sample_id=SAMPLE,
                shape=(32, 32), dwell=1e-5, data_root=tmp_path_factory.mktemp("runs"),
            )
    finally:
        os.environ.update(saved)
    return Path(result.directory)


def test_the_read_only_check_passes_and_says_where_deposits_land():
    done = _nimbus("check-catalog")
    said = _said(done)

    assert done.returncode == 0, said
    assert os.environ["NIMBUS_E2E_DATAERAI_PROJECT"] in said, said
    assert os.environ["NIMBUS_E2E_DATAERAI_COLLECTION"] in said, said
    assert "Only reads were sent" in said, said


def test_places_lists_the_project_and_the_parent_collection():
    done = _nimbus("check-catalog", "--places")
    said = _said(done)

    assert done.returncode == 0, said
    assert os.environ["NIMBUS_E2E_DATAERAI_PROJECT"] in said, said
    assert os.environ["NIMBUS_E2E_DATAERAI_COLLECTION"] in said, said


def test_every_assumption_the_backend_makes_holds_on_this_instance():
    done = _nimbus("check-catalog", "--write")
    said = _said(done)

    assert done.returncode == 0, said
    assert "Every assumption held" in said, said


def test_a_run_is_deposited_once_and_reads_back(run_directory: Path):
    first = _nimbus("deposit", str(run_directory))
    said = _said(first)
    assert first.returncode == 0, said
    lines = [line for line in said.splitlines() if line.startswith("deposited as ")]
    assert len(lines) == 1, said
    identifier = lines[0].removeprefix("deposited as ").strip()
    assert identifier.startswith(SAMPLE), identifier

    again = _nimbus("deposit", str(run_directory))
    assert again.returncode == 0, _said(again)
    assert f"deposited as {identifier}" in _said(again), _said(again)

    # Read it back through the backend, in a child with the instance's settings,
    # so nothing of the catalogue's is set in this process.
    read = subprocess.run(
        [sys.executable, "-c", READ_BACK, identifier],
        env=_environment(), capture_output=True, text=True, timeout=300, check=False,
    )
    assert read.returncode == 0, _said(read)
    # The record keeps its own type, ``experiment``, whatever type the asset was given.
    assert read.stdout.split() == [identifier, "experiment", "True"], _said(read)
