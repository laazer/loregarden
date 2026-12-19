"""The names jest gives the tests in a source file, for names that are in no file.

`named_tests.named_test_exists` first looks for a jest id's name literally in
its file. Two kinds of real name are never there, and both sent tickets back to
verify for tests that existed (248 distinct `not found` ids in the 30 days to
2026-12-16):

- **A `.each` expansion.** `it.each(PAIRS)("%s clears 4.5:1", ...)` runs one
  test per row, named by filling the template: `.chat-wb-status clears 4.5:1`.
- **A full name.** Jest names a test inside `describe("the composer's file
  picker", ...)` as `the composer's file picker renders a real file input`,
  the describe titles then the test's own, joined by spaces. That is what its
  `-t` matches, so it is what an agent names.

A title is read as a pattern. Its placeholders (`%s %d %i %f %j %o %p %#`, a template
literal's `${...}`, and
`$name` / `$name.path`) match any run of characters, and `%%` is a literal
percent sign, as jest fills them. A title with fewer than `MIN_LITERAL_CHARS`
literal characters matches nothing: a bare `"%s"` title would otherwise make
every name in its file exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Fewer literal characters than this and a title could match any name.
MIN_LITERAL_CHARS = 4

_CALL = re.compile(
    r"\b(?P<kind>describe|it|test)(?:\.(?:only|skip|concurrent|failing|todo))*"
    r"(?P<each>\.each)?\b"
)
_TITLE_OPEN = re.compile(r"\s*\(\s*([\"'`])")
_PLACEHOLDER = re.compile(r"%%|%[sdifjop#]|\$\{[^}]*\}|\$[A-Za-z_][\w.]*")  # like-ok: jest printf
_QUOTES = "\"'`"


@dataclass
class JestTitles:
    """The title patterns of a file's `describe` blocks and of its tests."""

    describes: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)


def _skip_string(text: str, start: int) -> int:
    """Index just past the string literal opening at ``start``."""
    quote = text[start]
    index = start + 1
    while index < len(text) and text[index] != quote:
        index += 2 if text[index] == "\\" else 1
    return index + 1


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _past_table(text: str, start: int) -> int:
    """Index just past the `(...)` or `` `...` `` table an `.each` opens at ``start``, or -1."""
    if start >= len(text):
        return -1
    if text[start] == "`":
        return _skip_string(text, start)
    if text[start] != "(":
        return -1
    depth, index = 0, start
    while index < len(text):
        char = text[index]
        if char in _QUOTES:
            index = _skip_string(text, index)
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return -1


def _title_at(text: str, start: int) -> str | None:
    """The quoted first argument of the call opening at ``start``, or None."""
    match = _TITLE_OPEN.match(text, start)
    if match is None:
        return None
    open_at = match.end(1) - 1
    return text[open_at + 1 : _skip_string(text, open_at) - 1]


def _pattern(title: str) -> str | None:
    """``title`` as a regex source, or None when too little of it is literal."""
    parts: list[str] = []
    literal_chars = 0
    position = 0
    for placeholder in _PLACEHOLDER.finditer(title):
        literal = title[position : placeholder.start()]
        literal_chars += len(literal)
        parts.append(re.escape(literal))
        if placeholder.group() == "%%":  # like-ok: jest escaped percent, not SQL
            literal_chars += 1
            parts.append("%")
        else:
            parts.append(".+?")
        position = placeholder.end()
    tail = title[position:]
    literal_chars += len(tail)
    parts.append(re.escape(tail))
    return "".join(parts) if literal_chars >= MIN_LITERAL_CHARS else None


def jest_titles(text: str) -> JestTitles:
    """Every `describe`, `it` and `test` title in a jest source file, as patterns."""
    titles = JestTitles()
    for call in _CALL.finditer(text):
        start = call.end()
        if call.group("each"):
            start = _past_table(text, _skip_space(text, start))
            if start < 0:
                continue
        title = _title_at(text, start)
        pattern = _pattern(title) if title is not None else None
        if pattern is None:
            continue
        (titles.describes if call.group("kind") == "describe" else titles.tests).append(pattern)
    return titles


def names_a_jest_test(text: str, name: str) -> bool:
    """Whether jest would give one of the tests in ``text`` the name ``name``.

    A test's own title (a `.each` one filled in), optionally after one or more
    describe titles, each followed by a space.
    """
    titles = jest_titles(text)
    if not titles.tests:
        return False
    test = "|".join(f"(?:{t})" for t in titles.tests)
    prefix = ""
    if titles.describes:
        describe = "|".join(f"(?:{d})" for d in titles.describes)
        prefix = f"(?:(?:{describe}) )*"
    return re.fullmatch(f"{prefix}(?:{test})", name, re.DOTALL) is not None
