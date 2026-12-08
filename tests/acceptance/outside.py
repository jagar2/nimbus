"""Helpers that use nimbus from its outside, shared by the acceptance tests.

The command, its ``main``, the environment, a run directory on disk, and a
guard that sees every connection the test process opens. Nothing here reads
how nimbus does what it does.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The repository's top, where ``.venv`` and ``pyproject.toml`` are.
REPO = Path(__file__).resolve().parents[2]
PYTHON = str(REPO / ".venv" / "bin" / "python")

#: The token the tests give. Distinctive, so finding it anywhere is not chance.
TOKEN = "nimbus-acceptance-token-7f3a9c41e2"

#: The project ``P`` and the collection ``C`` of "configured for Dataerai".
PROJECT_P = "3f0c8a52-6d1e-4b7a-9c20-5e8f1a2b3c4d"
COLLECTION_C = "9b7e6d5c-4a3b-4c2d-8e1f-0a9b8c7d6e5f"

#: The namespace of the identifier convention, as the requirement states it.
IDENTIFIER_NAMESPACE = uuid.UUID("e1ba6560-7374-5c41-b40d-782614d98bfa")

#: Proxy variables a shell may carry; a test talks to the loopback directly.
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def asset_id(identifier: str) -> uuid.UUID:
    """``U`` of an identifier ``I``, by the requirement's convention."""
    return uuid.uuid5(IDENTIFIER_NAMESPACE, identifier)


def dataerai_env(host: str, **changes: str | None) -> dict[str, str]:
    """The variables of "configured for Dataerai", with ``changes`` applied.

    A change of ``None`` unsets that variable. Keys are the variables' full
    names.
    """
    env: dict[str, str | None] = {
        "NIMBUS_CATALOG_BACKEND": "dataerai",
        "NIMBUS_CATALOG_HOST": host,
        "NIMBUS_CATALOG_PAT": TOKEN,
        "NIMBUS_CATALOG_DATAERAI_PROJECT": PROJECT_P,
        "NIMBUS_CATALOG_DATAERAI_COLLECTION": COLLECTION_C,
    }
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


def set_catalog_env(monkeypatch: Any, variables: dict[str, str]) -> None:
    """Make ``variables`` the only ``NIMBUS_CATALOG_*`` variables of this process."""
    for name in list(os.environ):
        if name.startswith("NIMBUS_CATALOG_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)


def subprocess_env(variables: dict[str, str], home: Path) -> dict[str, str]:
    """An environment for a child: this one, no catalogue or Dataerai sign-in but ``variables``.

    ``HOME`` is ``home`` and ``XDG_CONFIG_HOME`` is under it, unless
    ``variables`` say otherwise, so no stored sign-in of the user's is read.
    """
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("NIMBUS_CATALOG_", "DATAERAI_")) and k not in PROXY_VARS
           and k not in ("XDG_CONFIG_HOME", "PYTHONPATH")}
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env.update(variables)
    env["HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_nimbus(args: list[str], variables: dict[str, str], home: Path,
               timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """``nimbus <args>`` as a person runs it, in a child process."""
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [PYTHON, "-m", "nimbus.tools", *args],
        env=subprocess_env(variables, home),
        cwd=str(home),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def nimbus_main(args: list[str], capsys: Any) -> tuple[int, str, str]:
    """``nimbus <args>`` through its ``main``, in this process.

    An argument the command does not know makes argparse exit; that is
    returned as the exit code, not raised, so a test fails on its assertion.
    """
    from nimbus.tools.__main__ import main

    capsys.readouterr()
    try:
        code = main(list(args))
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    out = capsys.readouterr()
    return code, out.out, out.err


# --- a run on disk ------------------------------------------------------------


@dataclass
class RunOnDisk:
    directory: Path
    sample_id: str
    run_id: str
    manifest: dict[str, Any] = field(default_factory=dict)


def make_run(root: Path, sample_id: str = "fkf-tio2-20260808-01") -> RunOnDisk:
    """A completed run made by ``run_single_frame`` with ``MockMicroscope``.

    Call with no catalogue in the environment: a run deposits itself when it
    finishes.
    """
    import numpy as np

    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.microscopes.mock import MockMicroscope
    from nimbus.runs.storage import MANIFEST_NAME

    result = run_single_frame(
        MockMicroscope(rng=np.random.default_rng(0)), sample_id=sample_id,
        shape=(16, 16), dwell=1e-5, data_root=root,
    )
    directory = Path(result.directory)
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest.get("complete") is True, manifest
    return RunOnDisk(directory, manifest["sample_id"], manifest["run_id"], manifest)


def copy_run(template: RunOnDisk, root: Path) -> RunOnDisk:
    """A fresh copy of a run on disk, so a test may change it."""
    target = root / template.sample_id / template.directory.name
    shutil.copytree(template.directory, target)
    return RunOnDisk(target, template.sample_id, template.run_id, dict(template.manifest))


# --- connections ----------------------------------------------------------------


LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS or host.startswith("127.") or host == "::ffff:127.0.0.1"


class ConnectionGuard:
    """Sees every TCP connection this process opens; refuses all but the loopback."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, int]] = []

    def install(self, monkeypatch: Any) -> None:
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        guard = self

        def _check(address: Any) -> None:
            if isinstance(address, tuple) and len(address) >= 2:
                host, port = str(address[0]), int(address[1])
                guard.attempts.append((host, port))
                if not is_loopback(host):
                    raise OSError(101, f"acceptance tests reach only the loopback, not {host}")

        def connect(sock: socket.socket, address: Any) -> Any:
            _check(address)
            return original_connect(sock, address)

        def connect_ex(sock: socket.socket, address: Any) -> Any:
            _check(address)
            return original_connect_ex(sock, address)

        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


#: Run in a child by ``python -c``: make modules unimportable, then do one thing.
BLOCKED_CHILD = r'''
import importlib.abc, json, socket, sys

BLOCKED = set(sys.argv[1].split(","))


class _Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is made unimportable by the acceptance test")
        return None


sys.meta_path.insert(0, _Block())
attempts = []
_connect = socket.socket.connect


def _recording_connect(sock, address):
    if isinstance(address, tuple):
        attempts.append(list(address[:2]))
    return _connect(sock, address)


socket.socket.connect = _recording_connect

if sys.argv[2] == "nimbus":
    from nimbus.tools.__main__ import main
    sys.exit(main(sys.argv[3:]))

if sys.argv[2] == "lazy":
    # Put the stand-in SDK first on the path, see every process started, then
    # import nimbus and its catalogue and construct the backend; say what was
    # imported, connected and started.
    import os, subprocess
    sys.path.insert(0, sys.argv[3])
    started = []
    _execute_child = subprocess.Popen._execute_child

    def _seen_child(self, args, *rest, **kw):
        started.append(repr(args)[:200])
        return _execute_child(self, args, *rest, **kw)

    subprocess.Popen._execute_child = _seen_child
    for _name in ("fork", "forkpty", "posix_spawn", "posix_spawnp", "system", "execv",
                  "execve", "spawnv", "spawnve"):
        if hasattr(os, _name):
            _original = getattr(os, _name)

            def _seen(*a, _n=_name, _o=_original, **k):
                started.append(_n)
                return _o(*a, **k)

            setattr(os, _name, _seen)
    result = {"error": None}
    try:
        import nimbus  # noqa: F401
        import nimbus.catalog as catalog
        result["dataerai_after_import"] = sorted(
            m for m in sys.modules if m == "dataerai" or m.startswith("dataerai."))
        backend = catalog.DataeraiCatalog(catalog.CatalogConfig.from_env())
    except BaseException as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["dataerai_modules"] = sorted(
        m for m in sys.modules if m == "dataerai" or m.startswith("dataerai."))
    result["attempts"] = list(attempts)
    result["started"] = started
    print(json.dumps(result))
    sys.exit(0)

# "construct": import the catalogue, build the backend, try one operation.
result = {"import_attempts": None, "construct_attempts": None, "error": None,
          "operation_error": None}
try:
    import nimbus.catalog as catalog
    result["import_attempts"] = list(attempts)
    backend = catalog.DataeraiCatalog(catalog.CatalogConfig.from_env())
    result["construct_attempts"] = list(attempts)
except BaseException as exc:
    result["error"] = f"{type(exc).__name__}: {exc}"
else:
    try:
        backend.get(sys.argv[3])
    except BaseException as exc:
        texts, seen = [], exc
        while seen is not None:
            texts.append(f"{type(seen).__name__}: {seen}")
            seen = seen.__cause__ or seen.__context__
        result["operation_error"] = " | ".join(texts)
    result["operation_attempts"] = list(attempts)
print(json.dumps(result))
'''


def run_blocked(blocked: list[str], mode: str, args: list[str],
                variables: dict[str, str], home: Path,
                timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Run ``BLOCKED_CHILD`` with ``blocked`` modules made unimportable.

    ``mode`` is ``nimbus`` (``args`` are the command's), ``construct`` (``args``
    is an identifier to ``get``), or ``lazy`` (``args`` is a folder to put first
    on the import path, the stand-in SDK's).
    """
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [PYTHON, "-I", "-c", BLOCKED_CHILD, ",".join(blocked), mode, *args],
        env=subprocess_env(variables, home),
        cwd=str(home),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# --- certificates ---------------------------------------------------------------


@dataclass
class CertificateSet:
    """Certificates made for a test by ``make_pki``, as PEM files."""


    #: The CA that signs both server certificates.
    ca: Path
    #: A CA that signs nothing here.
    other_ca: Path
    #: A server certificate for ``127.0.0.1`` and ``localhost``, and its key.
    server_cert: Path
    server_key: Path
    #: A server certificate for another name only, signed by ``ca``, and its key.
    wrong_name_cert: Path
    wrong_name_key: Path


def _openssl(args: list[str], cwd: Path) -> None:
    openssl = shutil.which("openssl")
    if openssl is None:
        raise RuntimeError("these acceptance tests make their certificates with openssl, "
                           "which is not on PATH")
    subprocess.run([openssl, *args], cwd=str(cwd), check=True, capture_output=True,
                   env={"PATH": os.environ.get("PATH", ""), "HOME": str(cwd)})


def _make_ca(directory: Path, name: str) -> tuple[Path, Path]:
    cert, key = directory / f"{name}.pem", directory / f"{name}.key"
    _openssl(["req", "-x509", "-new", "-newkey", "ec", "-pkeyopt",
              "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key.name,
              "-out", cert.name, "-days", "2", "-subj", f"/CN=nimbus acceptance {name}",
              "-addext", "basicConstraints=critical,CA:TRUE",
              "-addext", "keyUsage=critical,keyCertSign,cRLSign"], directory)
    return cert, key


def _make_leaf(directory: Path, name: str, ca: tuple[Path, Path], alt_names: str,
               serial: int) -> tuple[Path, Path]:
    cert, key, csr = (directory / f"{name}.pem", directory / f"{name}.key",
                      directory / f"{name}.csr")
    ext = directory / f"{name}.ext"
    ext.write_text(
        f"subjectAltName={alt_names}\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid:always\n", encoding="utf-8")
    _openssl(["req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
              "-nodes", "-keyout", key.name, "-out", csr.name,
              "-subj", f"/CN={name}"], directory)
    _openssl(["x509", "-req", "-in", csr.name, "-CA", ca[0].name, "-CAkey", ca[1].name,
              "-set_serial", str(serial), "-days", "2", "-out", cert.name,
              "-extfile", ext.name], directory)
    return cert, key


def make_pki(directory: Path) -> CertificateSet:
    """Two CAs and two server certificates, in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    ca = _make_ca(directory, "ca")
    other_ca = _make_ca(directory, "other-ca")
    server = _make_leaf(directory, "server", ca, "IP:127.0.0.1,DNS:localhost", 1001)
    wrong = _make_leaf(directory, "wrong-name", ca, "DNS:dataerai.example.org", 1002)
    return CertificateSet(ca[0], other_ca[0], server[0], server[1], wrong[0], wrong[1])


def server_tls_context(cert: Path, key: Path) -> Any:
    import ssl

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    return context


def interpreter_is_repo_venv() -> bool:
    return Path(sys.executable).resolve() == Path(PYTHON).resolve()
