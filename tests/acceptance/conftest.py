"""Fixtures shared by the acceptance tests of every story.

Every test here starts with no ``NIMBUS_CATALOG_*`` or ``DATAERAI_*`` variable
and no proxy variable of the shell it runs in, so none reads a real instance's
settings or a real Dataerai sign-in, and none talks to anything but its own
local servers. A test sets what its
criterion says, through ``catalog_env``.
"""

from __future__ import annotations

import importlib.abc
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from .dataerai_server import DataeraiServer, SilentServer, StorageServer
from .stand_in_sdk import StandInSdk, forget_dataerai_modules, install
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
        if name.startswith(("NIMBUS_CATALOG_", "DATAERAI_")) or name in PROXY_VARS:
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
def storage(dataerai: DataeraiServer) -> Iterator[StorageServer]:
    """The storage a transfer's address points at, on its own free port, known to ``dataerai``."""
    server = StorageServer().start()
    dataerai.storage = server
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


@pytest.fixture
def stand_in_sdk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StandInSdk]:
    """The stand-in SDK on this process's import path, signed in to nothing until configured.

    ``stand_in_sdk.root`` may also be put on a child's ``PYTHONPATH``.
    """
    root = tmp_path / "stand-in-sdk"
    sdk = install(root, mode="given", signed_in=False)
    forget_dataerai_modules()
    monkeypatch.syspath_prepend(str(root))
    try:
        yield sdk
    finally:
        sdk.release()
        forget_dataerai_modules()


class _BlockDataerai(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):  # noqa: ANN001, ANN201
        if name.split(".")[0] == "dataerai":
            raise ImportError(f"{name} is made unimportable by the acceptance test")
        return None


@pytest.fixture
def no_dataerai(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """``import dataerai`` fails in this process, whatever is installed."""
    forget_dataerai_modules()
    monkeypatch.setattr(sys, "meta_path", [_BlockDataerai(), *sys.meta_path])
    try:
        yield
    finally:
        forget_dataerai_modules()
