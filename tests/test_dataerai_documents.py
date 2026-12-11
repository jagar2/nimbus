"""The decision record and the requirement of the Dataerai backend name only what exists.

``docs/adr/0001-dataerai-catalogue-backend.md`` says why the backend is built
as it is, and ``docs/requirements/dataerai-catalogue-backend.md`` what it must
do, each statement with the test that holds it. Both are read by people who
were not there when the backend was built, so a variable, a command, a file or
a link in them that the repository does not have is a claim nobody can check.
Each is held here to the source the way ``tests/test_quickstart.py`` holds the
quickstart: a ``NIMBUS_...`` variable to ``src/``, a ``nimbus <subcommand>``
to the table the command dispatches from, an option to a program that takes
it, a file to the checkout, and a relative link to a file and, where it names
one, to a heading of it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nimbus.tools.__main__ import COMMANDS

from .test_quickstart import _anchors, _code, _sources

REPO = Path(__file__).resolve().parent.parent
ADR = REPO / "docs" / "adr" / "0001-dataerai-catalogue-backend.md"
REQUIREMENT = REPO / "docs" / "requirements" / "dataerai-catalogue-backend.md"

documents = pytest.mark.parametrize("document", [ADR, REQUIREMENT], ids=["adr", "requirement"])


def _text(document: Path) -> str:
    return document.read_text(encoding="utf-8")


@documents
def test_every_variable_a_document_names_is_read_somewhere_in_the_package(document):
    named = set(re.findall(r"\b(?:NIMBUS|DATAERAI)_[A-Z0-9]+(?:_[A-Z0-9]+)*\b", _text(document)))
    assert {"NIMBUS_CATALOG_BACKEND", "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"} <= named, sorted(named)
    source = _sources("src")
    unknown = sorted(name for name in named if not re.search(rf"\b{name}\b", source))
    assert unknown == [], f"{document.name} names variables src/ does not: {unknown}"


def test_the_requirement_has_a_row_for_every_catalogue_variable_the_package_reads():
    read = set(re.findall(r"\bNIMBUS_CATALOG_[A-Z0-9_]+\b", _sources("src/nimbus/catalog")))
    rows = {m for line in _text(REQUIREMENT).splitlines() if line.startswith("| `NIMBUS_")
            for m in re.findall(r"^\| `(NIMBUS_[A-Z0-9_]+)`", line)}
    assert sorted(read - rows) == [], "the table of what a site sets lacks these variables"


@documents
def test_every_nimbus_subcommand_a_document_names_is_registered(document):
    # A command is code that begins with ``nimbus`` and a space; ``nimbus_deposit``
    # and ``nimbus-selfcheck`` are names of other things, and are not read as one.
    named = {m for code in _code(_text(document))
             for m in re.findall(r"^\s*nimbus +(\S+)", code, re.MULTILINE)}
    assert {"check-catalog", "deposit", "login", "logout"} <= named, sorted(named)
    unknown = sorted(named - set(COMMANDS))
    assert unknown == [], f"{document.name} names subcommands nimbus does not have: {unknown}"


@documents
def test_every_option_a_document_names_is_one_the_package_passes_or_takes(document):
    # nimbus's own options, and those of the programs it runs for a person
    # (``dataerai auth login --server``, ``systemd-run --user``): each is a
    # literal of the source, or the document names an option nothing uses.
    named = {m for code in _code(_text(document))
             for m in re.findall(r"(?<![\w-])--[a-z][a-z-]*", code)}
    assert {"--write", "--project", "--expired"} <= named, sorted(named)
    source = _sources("src")
    unknown = sorted(option for option in named if f'"{option}"' not in source)
    assert unknown == [], f"{document.name} names options the package neither takes nor passes: {unknown}"


@documents
def test_every_file_a_document_names_exists(document):
    named = set(re.findall(r"`((?:src|tests|demos|docs)/[\w./-]+?)/?`", _text(document)))
    assert any(name.startswith("tests/") for name in named), sorted(named)
    assert any(name.startswith("src/") for name in named), sorted(named)
    missing = sorted(name for name in named if not (REPO / name).exists())
    assert missing == [], f"{document.name} names files the repository does not have: {missing}"
    # A module named from inside the catalogue package, as ``backends/dataerai_http.py``.
    short = set(re.findall(r"`(backends/[\w.]+\.py)`", _text(document)))
    missing = sorted(name for name in short if not (REPO / "src/nimbus/catalog" / name).is_file())
    assert missing == [], f"{document.name} names backend modules that do not exist: {missing}"


@documents
def test_every_relative_link_of_a_document_leads_to_a_file_and_to_a_heading_of_it(document):
    links = re.findall(r"\]\(([^)\s]+)\)", _text(document))
    relative = [link for link in links if not re.match(r"[a-z][a-z0-9+.-]*:", link)]
    assert len(relative) >= 2, relative
    problems = []
    for link in relative:
        path, _, anchor = link.partition("#")
        target = (document.parent / path).resolve() if path else document
        if not target.is_file():
            problems.append(f"{link}: no such file")
        elif anchor and anchor not in _anchors(target.read_text(encoding="utf-8")):
            problems.append(f"{link}: {target.name} has no heading with that anchor")
    assert problems == [], "\n".join(problems)


def test_the_requirement_numbers_its_statements_once_each_and_refers_only_to_those():
    text = _text(REQUIREMENT)
    stated = [int(n) for n in re.findall(r"^\*\*R-(\d+)\.\*\*", text, re.MULTILINE)]
    assert stated == list(range(1, len(stated) + 1)), stated
    referred = {int(n) for n in re.findall(r"\bR-(\d+)\b", text)}
    assert sorted(referred - set(stated)) == [], "a statement is referred to that is not made"


@documents
def test_a_document_holds_nothing_of_the_machine_it_was_written_on(document):
    text = _text(document)
    found = (re.findall(r"/home/\S+", text)
             + re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)
             + re.findall(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", text))
    assert found == [], f"{document.name} holds a local path, an address or an ID: {found}"


def test_both_documents_are_linked_from_the_readme_and_the_package_map():
    for name in ("README.md", "llm.md"):
        text = (REPO / name).read_text(encoding="utf-8")
        for document in (ADR, REQUIREMENT):
            assert document.relative_to(REPO).as_posix() in text, (name, document.name)
