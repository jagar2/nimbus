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


def acquire(root: Path, sample_id: str = "fkf-tio2-20260808-01",
            run_id: str | None = None) -> tuple[RunOnDisk, Any, list[Any]]:
    """``run_single_frame`` with ``MockMicroscope``, as a person calls it, in this process.

    The run, what ``run_single_frame`` returned, and every warning raised while
    it ran. A catalogue configured in the environment is deposited into, as a
    finished run deposits itself; nothing here judges the run.
    """
    import warnings

    import numpy as np

    from nimbus.experiments.single_frame import run_single_frame
    from nimbus.microscopes.mock import MockMicroscope

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = run_single_frame(
            MockMicroscope(rng=np.random.default_rng(0)), sample_id=sample_id,
            shape=(16, 16), dwell=1e-5, data_root=root, run_id=run_id,
        )
    directory = Path(result.directory)
    manifest = read_manifest(directory)
    return (RunOnDisk(directory, manifest.get("sample_id", sample_id),
                      manifest.get("run_id", run_id or ""), manifest),
            result, list(caught))


def make_run(root: Path, sample_id: str = "fkf-tio2-20260808-01",
             run_id: str | None = None) -> RunOnDisk:
    """A completed run made by ``run_single_frame`` with ``MockMicroscope``.

    Call with no catalogue in the environment: a run deposits itself when it
    finishes. ``run_id``, where given, is the run's own, so its identifier is
    known before it is made.
    """
    run, _, _ = acquire(root, sample_id, run_id)
    assert run.manifest.get("complete") is True, run.manifest
    return run


def read_manifest(directory: Path) -> dict[str, Any]:
    """The manifest of a run directory, as JSON."""
    from nimbus.runs.storage import MANIFEST_NAME

    return json.loads((Path(directory) / MANIFEST_NAME).read_text(encoding="utf-8"))


def edit_manifest(directory: Path, change: Any) -> dict[str, Any]:
    """Change a run's manifest as a person editing the file would; the manifest afterwards."""
    from nimbus.runs.storage import MANIFEST_NAME

    manifest = read_manifest(directory)
    change(manifest)
    (Path(directory) / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2),
                                                  encoding="utf-8")
    return manifest


def closed_port() -> int:
    """A loopback port nothing listens on, as far as can be told: bound, then let go."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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


# --- many runs at once, memory, and what is shown --------------------------------


def run_all(jobs: dict[str, Any], workers: int = 16) -> dict[str, Any]:
    """Call each of ``jobs`` (a name and a function of nothing) in a pool of threads.

    For cases that each start a child and mostly wait, so a criterion with many
    cases costs the time of its slowest few and not of all of them. A job that
    raises gives its exception as its result.
    """
    from concurrent.futures import ThreadPoolExecutor

    def _call(fn: Any) -> Any:
        try:
            return fn()
        except BaseException as exc:  # noqa: BLE001 - reported by the test, by case
            return exc

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs)))) as pool:
        futures = {name: pool.submit(_call, fn) for name, fn in jobs.items()}
        return {name: future.result() for name, future in futures.items()}


@dataclass
class Measured:
    """A child that was run to its end, with what it cost."""

    returncode: int
    stdout: str
    stderr: str
    #: Peak resident memory of the child, in bytes (``ru_maxrss`` of ``wait4``).
    peak_rss: int
    #: Wall time from start to end, in seconds.
    took: float
    #: True when the child was killed for running past its time.
    timed_out: bool = False


#: Run by ``python -I -c`` as the parent of the measured ``nimbus``: started fresh,
#: so the child it forks inherits this small interpreter's resident memory and
#: not the test process's. Linux carries the peak resident memory of the image a
#: process had before ``exec`` into its ``ru_maxrss`` (``exec_mmap`` keeps the old
#: image's high-water mark), so a child forked straight from a test process that
#: has grown to 400 MiB is measured at 400 MiB before it has run a line. Arguments:
#: the file the result is written to, the address-space limit or ``-``, the
#: seconds after which the child is killed, then the command.
MEASURING_PARENT = r'''
import json, os, resource, signal, subprocess, sys, threading
result, limit, timeout, *command = sys.argv[1:]
def _limit():
    if limit != "-":
        resource.setrlimit(resource.RLIMIT_AS, (int(limit), int(limit)))
proc = subprocess.Popen(command, preexec_fn=_limit)
killed = []
def _kill():
    killed.append(True)
    try:
        os.kill(proc.pid, signal.SIGKILL)
    except OSError:
        pass
timer = threading.Timer(float(timeout), _kill)
timer.start()
try:
    _, status, usage = os.wait4(proc.pid, 0)
finally:
    timer.cancel()
with open(result, "w") as out:
    json.dump({"code": os.waitstatus_to_exitcode(status), "maxrss": usage.ru_maxrss,
               "killed": bool(killed)}, out)
'''


def run_measured(args: list[str], variables: dict[str, str], home: Path, *,
                 timeout: float = 120, address_space: int | None = None,
                 encoding: str = "utf-8") -> Measured:
    """``nimbus <args>`` in a child, with its own peak memory and its time measured.

    The peak is that child's alone (``os.wait4``), so children run at once do
    not mix; the child is forked by a fresh interpreter (``MEASURING_PARENT``),
    so the peak is not the test process's either. With ``address_space``, the
    child is held to that many bytes of virtual memory (``RLIMIT_AS``); its
    numerical libraries are then given one thread each, which reserves less
    address space and changes nothing nimbus does.
    """
    import signal
    import tempfile
    import threading
    import time

    home.mkdir(parents=True, exist_ok=True)
    env = subprocess_env(variables, home)
    if address_space is not None:
        for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
            env[name] = "1"

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, \
            tempfile.TemporaryDirectory() as scratch:
        result = Path(scratch) / "result.json"
        limit = "-" if address_space is None else str(address_space)
        started = time.monotonic()
        proc = subprocess.Popen([PYTHON, "-I", "-c", MEASURING_PARENT, str(result), limit,
                                 str(timeout), PYTHON, "-m", "nimbus.tools", *args],
                                env=env, cwd=str(home), stdout=out, stderr=err,
                                start_new_session=True)

        def _kill() -> None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass

        timer = threading.Timer(timeout + 30, _kill)
        timer.start()
        try:
            proc.wait()
        finally:
            timer.cancel()
        took = time.monotonic() - started
        if result.exists():
            done = json.loads(result.read_text())
            code, peak, killed = done["code"], done["maxrss"] * 1024, done["killed"]
        else:
            code, peak, killed = proc.returncode, 0, True
        proc.returncode = code
        out.seek(0)
        err.seek(0)
        return Measured(code, out.read().decode(encoding, "replace"),
                        err.read().decode(encoding, "replace"), peak, took, killed)


#: Run in a child by ``python -c``: run ``nimbus`` once for each command given,
#: with every warning shown and every log record written to the error output,
#: an exception that escapes ``main`` written with the text of all its causes,
#: and the exit code of each command written, as JSON, to the file named first.
SHOWING_CHILD = r'''
import json, logging, sys, traceback, warnings

warnings.simplefilter("always")
logging.basicConfig(level=logging.DEBUG, stream=sys.stderr,
                    format="LOG %(levelname)s %(name)s %(message)s")
from nimbus.tools.__main__ import main

codes = []
for command in json.loads(sys.argv[2]):
    print(f"=== nimbus {' '.join(command)}", flush=True)
    print(f"=== nimbus {' '.join(command)}", file=sys.stderr, flush=True)
    try:
        code = main(command)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except BaseException as exc:
        seen = exc
        while seen is not None:
            print(f"ESCAPED {type(seen).__name__}: {seen!s} {seen!r}", file=sys.stderr)
            seen = seen.__cause__ or seen.__context__
        traceback.print_exc()
        code = "escaped"
    sys.stdout.flush()
    sys.stderr.flush()
    codes.append(code)
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(codes, handle)
'''


@dataclass
class Shown:
    """What a run of ``SHOWING_CHILD`` showed."""

    codes: list[Any]
    stdout: str
    stderr: str
    #: The text of every file under the child's home, by its path.
    files: dict[str, str]

    @property
    def everything(self) -> str:
        return "\n".join([self.stdout, self.stderr, *self.files.values()])


def run_showing(commands: list[list[str]], variables: dict[str, str], home: Path,
                timeout: float = 90) -> Shown:
    """Each of ``commands`` as ``nimbus`` runs it, one after another, in one child.

    The child's home is ``home``, and its working folder; every file there
    after the run is read, so a file nimbus writes is seen.
    """
    home.mkdir(parents=True, exist_ok=True)
    codes_file = home.parent / f"{home.name}-codes.json"
    result = subprocess.run(
        [PYTHON, "-c", SHOWING_CHILD, str(codes_file), json.dumps(commands)],
        env=subprocess_env(variables, home), cwd=str(home),
        capture_output=True, timeout=timeout,
    )
    codes = json.loads(codes_file.read_text(encoding="utf-8")) if codes_file.exists() else [
        f"child exited {result.returncode}"]
    files = {}
    for path in home.rglob("*"):
        if path.is_file():
            files[str(path)] = path.read_bytes().decode("utf-8", "replace")
    return Shown(codes, result.stdout.decode("utf-8", "replace"),
                 result.stderr.decode("utf-8", "replace"), files)


def secret_runs(secret: str, length: int = 12) -> list[str]:
    """Every run of ``length`` characters of ``secret`` in a row, in lower case."""
    lowered = secret.lower()
    if len(lowered) <= length:
        return [lowered]
    return sorted({lowered[i:i + length] for i in range(len(lowered) - length + 1)})


def shows_secret(text: str, secret: str, length: int = 12) -> list[str]:
    """The runs of ``secret`` that ``text`` holds, without regard to letter case."""
    lowered = text.lower()
    return [run for run in secret_runs(secret, length) if run in lowered]


#: Run in a child by ``python -c``: see every connection nimbus tries, allow
#: only those to the loopback ports named, refuse every other at once, run
#: ``nimbus`` with the arguments given, and write the exit code and the
#: addresses tried, as JSON, to the file named first.
SEEING_CHILD = r'''
import json, socket, sys

allowed = {int(p) for p in sys.argv[2].split(",") if p}
attempts = []
_connect = socket.socket.connect


def _seen(sock, address):
    if isinstance(address, tuple):
        attempts.append([str(address[0]), int(address[1])])
        if not (str(address[0]) in ("127.0.0.1", "::1") and int(address[1]) in allowed):
            raise ConnectionRefusedError(111, "refused by the acceptance test")
    return _connect(sock, address)


socket.socket.connect = _seen
from nimbus.tools.__main__ import main

try:
    code = main(sys.argv[3:])
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump({"code": code, "attempts": attempts}, handle)
'''


#: Run in a child by ``python -I -c``: make the modules named first unimportable,
#: put the folder named second (if any) first on the import path, let no name
#: but the loopback's resolve (any other is answered as a name that does not
#: exist) and no connection but to the loopback be made, then run ``nimbus``
#: with the arguments that follow and exit with its code.
OFFLINE_CHILD = r'''
import importlib.abc, socket, sys

BLOCKED = {m for m in sys.argv[1].split(",") if m}


class _Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is made unimportable by the acceptance test")
        return None


sys.meta_path.insert(0, _Block())
if sys.argv[2]:
    sys.path.insert(0, sys.argv[2])


def _loopback(host):
    host = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
    return (host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")
            or host.startswith("127.") or host.endswith(".localhost"))


_getaddrinfo = socket.getaddrinfo


def _resolve(host, *args, **kwargs):
    if host is not None and not _loopback(host):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return _getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _resolve
_connect = socket.socket.connect


def _only_loopback(sock, address):
    if isinstance(address, tuple) and not _loopback(address[0]):
        raise ConnectionRefusedError(111, "refused by the acceptance test")
    return _connect(sock, address)


socket.socket.connect = _only_loopback
from nimbus.tools.__main__ import main

sys.exit(main(sys.argv[3:]))
'''


def run_offline(args: list[str], variables: dict[str, str], home: Path, *,
                blocked: tuple[str, ...] = (), path: Path | None = None,
                timeout: float = 240) -> subprocess.CompletedProcess[str]:
    """``nimbus <args>`` in a child that reaches the loopback only and resolves no other name.

    ``blocked`` modules are unimportable in it; ``path``, where given, is put
    first on its import path (the stand-in SDK's folder). A host other than
    the loopback fails as a name that does not resolve, without a lookup
    leaving the machine.
    """
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [PYTHON, "-I", "-c", OFFLINE_CHILD, ",".join(blocked), str(path or ""), *args],
        env=subprocess_env(variables, home), cwd=str(home),
        capture_output=True, text=True, timeout=timeout,
    )


def run_seeing(args: list[str], variables: dict[str, str], home: Path,
               allowed_ports: tuple[int, ...] = (), timeout: float = 60
               ) -> tuple[dict[str, Any], subprocess.CompletedProcess[str]]:
    """``nimbus <args>`` in a child that records every connection it tries.

    Only the loopback ports in ``allowed_ports`` are reached; any other
    address is refused at once, before a packet leaves.
    """
    home.mkdir(parents=True, exist_ok=True)
    seen_file = home.parent / f"{home.name}-seen.json"
    result = subprocess.run(
        [PYTHON, "-c", SEEING_CHILD, str(seen_file), ",".join(map(str, allowed_ports)), *args],
        env=subprocess_env(variables, home), cwd=str(home),
        capture_output=True, text=True, timeout=timeout,
    )
    seen = json.loads(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else {
        "code": None, "attempts": None}
    return seen, result
