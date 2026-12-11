"""Shared fixtures.

The data root is set for the whole session because archiving is now the
default: every experiment writes a run directory, and requiring 46 call sites
to each pass ``data_root=tmp_path`` would mean the tests encode a detail they
do not care about.

Tests that *are* about the root — that an unset one refuses — override this
with ``monkeypatch.delenv``, which takes precedence.

The catalog is switched off for the same reason the session is: a developer
whose shell configures one would otherwise deposit every test run into it.
"""

from __future__ import annotations

import importlib.abc
import os
import sys
from pathlib import Path

import pytest

from nimbus.runs.storage import DATA_ROOT_ENV_VAR

#: The verifier's acceptance tests, which govern their own Dataerai stand-ins.
ACCEPTANCE = Path(__file__).resolve().parent / "acceptance"


@pytest.fixture(autouse=True)
def _no_session(tmp_path_factory, monkeypatch):
    """No test inherits whoever is logged in on this machine.

    ``nimbus login`` writes ``~/.nimbus/session.json``, and the operator and
    the data folder are both resolved from it. That is the intent in
    production — a session should affect later commands — but it means a
    developer who is logged in would otherwise see every layout test fail,
    with runs landing in their own folder. Isolated here rather than in each
    test, for the same reason the data root is.
    """
    from nimbus.metadata import operator

    monkeypatch.setattr(
        operator,
        "SESSION_PATH",
        tmp_path_factory.mktemp("nimbus-session") / "session.json",
    )
    operator.reset_warning_state()


@pytest.fixture(autouse=True)
def _data_root(tmp_path_factory, monkeypatch):
    root = tmp_path_factory.mktemp("nimbus-data")
    monkeypatch.setenv(DATA_ROOT_ENV_VAR, str(root))
    return root


@pytest.fixture(autouse=True)
def _no_catalog(monkeypatch):
    """No test deposits into whatever catalog this machine is configured for.

    Finishing a run deposits it whenever ``NIMBUS_CATALOG_HOST`` is set, so a
    developer with a real instance in their shell profile would otherwise push
    a record per test into it, under fixture sample ids. Tests that exercise
    the environment set the variables they need with ``monkeypatch.setenv``,
    which runs after this.

    **Every ``NIMBUS_CATALOG_*`` variable, by its prefix**, not a list of
    names. A list falls behind the first time a variable is added: a shell set
    for Dataerai would keep ``NIMBUS_CATALOG_BACKEND=dataerai`` while a test
    set a Kadi host, and that test would then speak to the wrong catalogue.
    """
    for name in list(os.environ):
        if name.startswith("NIMBUS_CATALOG_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_token_remembered_from_another_test():
    """Each test starts with no token remembered for hiding (``config.remember_secret``).

    The backend names every token a request was given, so that anything
    shown later in the process hides it. Tests share a process, and one
    test's token is no secret of the next: left remembered, a fixture's
    token that shares twelve characters with a bucket's or a path's name in
    another test would be hidden there, and that test would fail for what an
    earlier one did.
    """
    from nimbus.catalog import config

    config.forget_secrets()
    yield
    config.forget_secrets()


class _NoDataeraiSdk(importlib.abc.MetaPathFinder):
    """Makes ``import dataerai`` fail, whatever is installed or on the path."""

    def find_spec(self, name, path, target=None):  # noqa: ANN001, ANN201
        if name.split(".")[0] == "dataerai":
            raise ImportError(f"{name} is kept from the tests by tests/conftest.py")
        return None


@pytest.fixture(autouse=True)
def _no_dataerai_sign_in(request, monkeypatch):
    """No test reaches a Dataerai sign-in stored on this machine, or its daemon.

    With ``NIMBUS_CATALOG_PAT`` unset the Dataerai backend asks Dataerai's
    SDK for a stored sign-in, and the SDK reads ``DATAERAI_*`` variables, a
    credentials file under ``XDG_CONFIG_HOME`` and the keyring. A developer
    who has run ``dataerai auth login``, or whose shell sets those, would
    otherwise have a test send their token to a test's server. So every
    ``DATAERAI_*`` variable is cleared, by its prefix as the catalogue's are,
    and the SDK is made unimportable: a test of the sign-in hands the backend
    a stand-in of its own (``dataerai_signin._sdk_rest``).

    The acceptance tests are left to their own ``conftest.py``, which clears
    the same variables and puts a stand-in SDK on the path where a criterion
    asks for one.
    """
    for name in list(os.environ):
        if name.startswith("DATAERAI_"):
            monkeypatch.delenv(name, raising=False)
    if ACCEPTANCE in Path(str(request.node.path)).resolve().parents:
        return
    for name in [m for m in sys.modules if m == "dataerai" or m.startswith("dataerai.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [_NoDataeraiSdk(), *sys.meta_path])
