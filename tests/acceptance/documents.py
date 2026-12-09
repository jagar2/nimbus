"""Reading nimbus's documents as a person reads them, for the criteria about them.

A criterion about a document says what the document *says*. A test can only look for the
marks a statement leaves in the text: the names, numbers and words the criterion itself
uses, found together in one sentence, one table row, or one part under one heading. These
helpers find those places; what counts as a mark for each statement is the test's, and
its docstring says so. Nothing here reads nimbus's code to learn what it does.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .outside import REPO

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def read_document(name: str) -> str:
    """The text of a file of the repository, by its path from the top of the checkout."""
    return (REPO / name).read_text(encoding="utf-8")


def flat(text: str) -> str:
    """``text`` with every run of white space made one space, so a line break does not count."""
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Part:
    """A heading of a Markdown document and everything under it, down to the next heading
    of its level or a higher one."""

    level: int
    title: str
    text: str


def parts(text: str) -> list[Part]:
    """Every heading of a Markdown document with what lies under it.

    A line in a fenced code block is never a heading, so ``# a comment`` in a shell
    example does not cut a part.
    """
    lines = text.splitlines()
    heads: list[tuple[int, int, str]] = []
    fenced = False
    for n, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _HEADING.match(line)
        if m:
            heads.append((n, len(m.group(1)), m.group(2)))
    found = []
    for i, (n, level, title) in enumerate(heads):
        end = len(lines)
        for m_, level_, _ in heads[i + 1:]:
            if level_ <= level:
                end = m_
                break
        found.append(Part(level, title, "\n".join(lines[n + 1:end])))
    return found


def parts_titled(text: str, pattern: str) -> list[Part]:
    """The parts whose heading matches ``pattern``, case aside."""
    return [p for p in parts(text) if re.search(pattern, p.title, re.IGNORECASE)]


def table_rows(text: str) -> list[list[str]]:
    """Every row of every Markdown table in ``text``, as its cells, separator rows left out."""
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not (s.startswith("|") and s.count("|") >= 2):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def tables(text: str) -> list[str]:
    """Each Markdown table of ``text``, as its lines."""
    found, current = [], []
    for line in text.splitlines() + [""]:
        if line.strip().startswith("|"):
            current.append(line)
        elif current:
            found.append("\n".join(current))
            current = []
    return found


def sentences(text: str) -> list[str]:
    """``text`` cut into sentences, each flat.

    A paragraph, a list item and a table row each end a sentence, as does a full stop,
    question mark, exclamation mark, colon or semicolon followed by a space and then a
    capital, a backtick, an asterisk, a quotation mark or an opening bracket. ``e.g.``
    followed by a small letter does not.
    """
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+\.)\s)|\n(?=\s*\|)", text)
    found = []
    for block in blocks:
        for s in re.split(r"(?<=[.!?:;])\s+(?=[A-Z`*\"'(\[])", flat(block)):
            if s:
                found.append(s)
    return found


def sentences_with(text: str, *patterns: str, flags: int = re.IGNORECASE) -> list[str]:
    """The sentences of ``text`` that match every one of ``patterns``."""
    return [s for s in sentences(text)
            if all(re.search(p, s, flags) for p in patterns)]


def first_after(text: str, pattern: str, start: int, flags: int = re.IGNORECASE) -> int:
    """Where ``pattern`` first matches in ``text`` at or after ``start``; -1 where it does not."""
    m = re.compile(pattern, flags).search(text, start)
    return m.start() if m else -1


def repo_path(name: str) -> Path:
    """A file of the repository, by its path from the top of the checkout."""
    return REPO / name
