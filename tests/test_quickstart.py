"""QUICKSTART.md names only what exists.

The quickstart is the first page a newcomer follows, command by command, so a
variable, a subcommand, an option or a link in it that the package does not
have is a step that fails on the first day. Each is held here to the source:
a ``NIMBUS_...`` variable to ``src/``, a ``nimbus <subcommand>`` to the table
the command dispatches from, an option to the tool or demo script that takes
it, and a relative link to a file, and to a heading of it where it names one.
"""

from __future__ import annotations

import re
from pathlib import Path

from nimbus.tools.__main__ import COMMANDS

REPO = Path(__file__).resolve().parent.parent
GUIDE = REPO / "QUICKSTART.md"


def _guide() -> str:
    return GUIDE.read_text(encoding="utf-8")


def _code(text: str) -> list[str]:
    """What the guide sets as code: its fenced blocks, and its spans outside them."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.DOTALL | re.MULTILINE)
    prose = re.sub(r"^```[^\n]*\n.*?^```", "", text, flags=re.DOTALL | re.MULTILINE)
    return blocks + re.findall(r"`([^`\n]+)`", prose)


def _sources(*folders: str) -> str:
    return "\n".join(path.read_text(encoding="utf-8")
                     for folder in folders for path in sorted((REPO / folder).rglob("*.py")))


def _anchors(markdown: str) -> set[str]:
    """The anchor of each heading, as a Markdown renderer makes it from the heading's text."""
    found = set()
    for heading in re.findall(r"^#{1,6} +(.+?) *$", markdown, re.MULTILINE):
        kept = re.sub(r"[^\w\- ]", "", heading.lower())
        found.add(kept.replace(" ", "-"))
    return found


def test_every_variable_the_guide_names_is_read_somewhere_in_the_package():
    named = set(re.findall(r"\bNIMBUS_[A-Z0-9]+(?:_[A-Z0-9]+)*\b", _guide()))
    assert {"NIMBUS_DATA_ROOT", "NIMBUS_CATALOG_HOST", "NIMBUS_CATALOG_BACKEND",
            "NIMBUS_CATALOG_PAT", "NIMBUS_CATALOG_DATAERAI_PROJECT",
            "NIMBUS_CATALOG_DATAERAI_COLLECTION",
            "NIMBUS_CATALOG_DATAERAI_PERSONAL_SIGN_IN"} <= named, sorted(named)
    source = _sources("src")
    unknown = sorted(name for name in named if not re.search(rf"\b{name}\b", source))
    assert unknown == [], f"QUICKSTART.md names variables src/ does not: {unknown}"


def test_every_nimbus_subcommand_the_guide_names_is_registered():
    # A command is code that begins with ``nimbus``: a span of it, or a line of a block.
    # A message quoted from nimbus's output may say "nimbus user" and is not one.
    named = {m for code in _code(_guide())
             for m in re.findall(r"^\s*nimbus +(\S+)", code, re.MULTILINE)}
    assert {"check-archive", "check-catalog", "deposit", "login", "logout"} <= named, sorted(named)
    unknown = sorted(named - set(COMMANDS))
    assert unknown == [], f"QUICKSTART.md names subcommands nimbus does not have: {unknown}"


def test_every_option_the_guide_names_is_taken_by_a_tool_or_a_demo_script():
    named = {m for code in _code(_guide()) for m in re.findall(r"(?<![\w-])--[a-z][a-z-]*", code)}
    assert {"--places", "--write", "--project"} <= named, sorted(named)
    source = _sources("src/nimbus/tools", "demos/dataerai")
    unknown = sorted(option for option in named if f'"{option}"' not in source)
    assert unknown == [], f"QUICKSTART.md names options no tool or demo script takes: {unknown}"


def test_every_relative_link_of_the_guide_leads_to_a_file_and_to_a_heading_of_it():
    links = re.findall(r"\]\(([^)\s]+)\)", _guide())
    relative = [link for link in links if not re.match(r"[a-z][a-z0-9+.-]*:", link)]
    assert len(relative) >= 5, relative
    problems = []
    for link in relative:
        path, _, anchor = link.partition("#")
        target = (REPO / path) if path else GUIDE
        if not target.is_file():
            problems.append(f"{link}: no such file")
        elif anchor and anchor not in _anchors(target.read_text(encoding="utf-8")):
            problems.append(f"{link}: {path or 'QUICKSTART.md'} has no heading with that anchor")
    assert problems == [], "\n".join(problems)


def test_the_guide_is_linked_from_the_readme_and_the_package_map():
    for name in ("README.md", "llm.md"):
        assert "QUICKSTART.md" in (REPO / name).read_text(encoding="utf-8"), name
