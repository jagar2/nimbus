"""Fixtures shared by the acceptance tests of every story.

Every test here starts with no ``NIMBUS_CATALOG_*`` variable and no proxy
variable of the shell it runs in, so none reads a real instance's settings and
none talks to anything but its own local servers. A test sets what its
criterion says, through ``catalog_env``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from .dataerai_server import DataeraiServer, SilentServer
from .outside import (
    PROXY_VARS,
    TOKEN,
    CertificateSet,
    ConnectionGuard,
    RunOnDisk,
    copy_run,
    make_pki,
    make_run,
    set_catalog_env,
)


@pytest.fixture(autouse=True)
def _no_shell_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """No catalogue and no proxy from the shell reaches a test."""
    for name in list(os.environ):
        if name.startswith("NIMBUS_CATALOG_") or name in PROXY_VARS:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def catalog_env(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, str]], None]:
    """Make the given variables the only ``NIMBUS_CATALOG_*`` of this process."""

    def _set(variables: dict[str, str]) -> None:
        set_catalog_env(monkeypatch, variables)

    return _set


@pytest.fixture
def dataerai() -> Iterator[DataeraiServer]:
    """The server, on a free loopback port, knowing the token."""
    server = DataeraiServer(TOKEN).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def guard(monkeypatch: pytest.MonkeyPatch) -> ConnectionGuard:
    """Every TCP connection this process opens, seen; none but the loopback allowed."""
    seen = ConnectionGuard()
    seen.install(monkeypatch)
    return seen


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A home folder for a child process, so nothing of the user's is read or written."""
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture(scope="session")
def pki(tmp_path_factory: pytest.TempPathFactory) -> CertificateSet:
    """A CA made for the tests, another CA, and server certificates, made once."""
    return make_pki(tmp_path_factory.mktemp("acceptance-pki"))


@pytest.fixture
def silent() -> Iterator[SilentServer]:
    """A server on a free loopback port that accepts connections and never answers."""
    server = SilentServer().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def second_server() -> Iterator[DataeraiServer]:
    """Another server like ``dataerai``, on its own free port, to see what reaches it."""
    server = DataeraiServer(TOKEN).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="session")
def _run_template_root(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return {"root": tmp_path_factory.mktemp("acceptance-run-template"), "run": None}


@pytest.fixture
def run_on_disk(_run_template_root: dict[str, object], tmp_path: Path) -> RunOnDisk:
    """A fresh copy of a completed run made by ``run_single_frame`` with ``MockMicroscope``.

    The run is made once a session, with no catalogue configured (the autouse
    fixtures have cleared it), and copied for each test that asks.
    """
    if _run_template_root["run"] is None:
        _run_template_root["run"] = make_run(Path(str(_run_template_root["root"])))
    template = _run_template_root["run"]
    assert isinstance(template, RunOnDisk)
    return copy_run(template, tmp_path / "runs")
