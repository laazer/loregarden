"""Obligation and prohibition lines, and whether only a person can judge them."""

from __future__ import annotations

import re

_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n?", re.DOTALL)
_LIST_MARKER = re.compile(r"^(?:[-*]\s+|\d+\.\s+)")
_OBLIGATION = re.compile(r"\b(never|always|do not|don't|must not|must|shall not)\b", re.I)
_JUDGMENT = re.compile(r"\b(assume|guess|invent|infer)\b", re.I)
# A path has an extension, a trailing slash, two or more segments, or a leading
# ./ ../ /. `ticket/agent` is a pair of names, not a file.
_FILE = re.compile(
    r"(?:"
    r"\.\w{1,8}\b"
    r"|[\w.-]+/(?!\w)"
    r"|(?:[\w.-]+/){2,}"
    r"|(?:^|[\s`'\"(])(?:\.{1,2})?/[\w.-]+"
    r")"
)
# `run` is a command unless it is the noun in "run id" or "run context".
_COMMAND = re.compile(
    r"\b(?:pytest|git|npm|bash|command)\b|\brun\b(?!\s+ids?\b)(?!\s+context\b)",
    re.I,
)
_TOOL = re.compile(r"\bloregarden_[a-z0-9_]+\b", re.I)


def _strip_frontmatter(text: str) -> str:
    return _FRONTMATTER.sub("", text, count=1)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def extract_obligation_lines(text: str) -> list[str]:
    """Keep list items and Always/Never openers; skip headings, tables, prose."""
    found: list[str] = []
    seen: set[str] = set()
    for raw in _strip_frontmatter(text).splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("|"):
            continue
        listed = bool(_LIST_MARKER.match(stripped))
        body = _LIST_MARKER.sub("", stripped, count=1) if listed else stripped
        starts = body.startswith("Always") or body.startswith("Never")
        if not listed and not starts:
            continue
        if not starts and not _OBLIGATION.search(body):
            continue
        line = _normalize(body)
        if line and line not in seen:
            seen.add(line)
            found.append(line)
    return found


def is_reviewer_only(text: str) -> bool:
    """True when the forbidden act is a closed judgment a run record cannot settle."""
    if not _JUDGMENT.search(text):
        return False
    if _FILE.search(text) or _COMMAND.search(text) or _TOOL.search(text):
        return False
    return True
