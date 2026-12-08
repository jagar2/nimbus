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

import os

import pytest

from nimbus.runs.storage import DATA_ROOT_ENV_VAR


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
