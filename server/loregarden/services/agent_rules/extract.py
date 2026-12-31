"""Obligation and prohibition lines, and whether only a person can judge them."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n?", re.DOTALL)
_LIST_MARKER = re.compile(r"^(?:[-*]\s+|\d+\.\s+)")
_OBLIGATION = re.compile(r"\b(never|always|do not|don't|must not|must|shall not)\b", re.I)
_JUDGMENT = re.compile(r"\b(assume|guess|invent|infer)\b", re.I)
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BACKTICK = re.compile(r"`([^`]+)`")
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


class PromptItem(NamedTuple):
    """One source item: R15 sentence, pre-R15 first line, and that physical line."""

    r15: str
    pre_r15: str
    first_line: str


def _strip_frontmatter(text: str) -> str:
    return _FRONTMATTER.sub("", text, count=1)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def strip_rule_markers(text: str) -> str:
    """Drop ** pairs and backtick pairs; keep the inner words.

    Code spans go first so a glob such as `/tests/**` does not close a bold
    pair. Criterion 9 still forbids a leftover `**` or backtick, so those
    sequences are removed after the pair replacements.
    """
    stripped = _BACKTICK.sub(r"\1", text)
    previous = None
    while previous != stripped:
        previous = stripped
        stripped = _BOLD.sub(r"\1", stripped)
    return _normalize(stripped.replace("**", "").replace("`", ""))


def _starts_always_or_never(text: str) -> bool:
    return text.startswith("Always") or text.startswith("Never")


def _is_boundary(stripped: str) -> bool:
    if not stripped:
        return True
    if stripped.startswith("#") or stripped.startswith("|") or stripped.startswith("```"):
        return True
    return bool(_LIST_MARKER.match(stripped))


def _pre_r15_line(body: str, listed: bool) -> str:
    """The first-fill text the line-by-line extractor stored for this opener."""
    starts = _starts_always_or_never(body)
    if not listed and not starts:
        return ""
    if not starts and not _OBLIGATION.search(body):
        return ""
    return _normalize(body)


def _item_body(stripped: str) -> tuple[str, bool]:
    listed = bool(_LIST_MARKER.match(stripped))
    body = _LIST_MARKER.sub("", stripped, count=1) if listed else stripped
    return body, listed


def _keep_r15(joined: str) -> bool:
    if not joined:
        return False
    if _starts_always_or_never(joined):
        return True
    return bool(_OBLIGATION.search(joined))


@lru_cache(maxsize=512)
def extract_prompt_items(text: str) -> tuple[PromptItem, ...]:
    """Join wrapped list items and Always/Never openers, then strip markers."""
    lines = _strip_frontmatter(text).splitlines()
    found: list[PromptItem] = []
    seen: set[str] = set()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if _is_boundary(stripped) and not _LIST_MARKER.match(stripped):
            index += 1
            continue
        body, listed = _item_body(stripped)
        opener = strip_rule_markers(body)
        if not listed and not _starts_always_or_never(opener):
            index += 1
            continue
        parts = [body]
        index += 1
        while index < len(lines) and not _is_boundary(lines[index].strip()):
            parts.append(lines[index].strip())
            index += 1
        first_line = _normalize(body)
        r15 = strip_rule_markers(" ".join(parts))
        if not _keep_r15(r15) or r15 in seen:
            continue
        seen.add(r15)
        found.append(
            PromptItem(r15=r15, pre_r15=_pre_r15_line(body, listed), first_line=first_line)
        )
    return tuple(found)


#: Where a rule added in Agent Studio goes in a prompt.
RULES_HEADING = "## Rules added in Agent Studio"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _blocks(text: str) -> list[str]:
    """The prompt's items and paragraphs, wrapped lines joined and markers dropped."""
    blocks: list[list[str]] = [[]]
    for line in _strip_frontmatter(text).splitlines():
        stripped = line.strip()
        if _is_boundary(stripped):
            blocks.append([])
        blocks[-1].append(_LIST_MARKER.sub("", stripped, count=1))
    return [joined for parts in blocks if (joined := strip_rule_markers(" ".join(parts)))]


def prompt_states(prompt: str, rule: str) -> bool:
    """Whether the prompt says ``rule``, as an item, a paragraph or a sentence of one.

    Not when a longer rule merely contains it: "Never push" is not said by "Never
    push to main".
    """

    def plain(text: str) -> str:
        return strip_rule_markers(text).casefold().rstrip(".!")

    wanted = plain(rule)
    return any(
        wanted in {plain(block), *(plain(part) for part in _SENTENCE_END.split(block))}
        for block in _blocks(prompt)
    )


def with_rule(prompt: str, rule: str) -> str:
    """The prompt with ``rule`` as the last item under `RULES_HEADING`."""
    lines = prompt.rstrip().splitlines()
    if RULES_HEADING not in lines:
        return "\n".join([*lines, "", RULES_HEADING, "", f"- {rule}", ""])
    start = lines.index(RULES_HEADING) + 1
    end = next((at for at in range(start, len(lines)) if lines[at].startswith("#")), len(lines))
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join([*lines[:end], f"- {rule}", *lines[end:], ""])


def extract_obligation_lines(text: str) -> list[str]:
    """Keep list items and Always/Never openers as whole stripped sentences."""
    return [item.r15 for item in extract_prompt_items(text)]


def prompt_rewrite_map(text: str) -> dict[str, str]:
    """Map a stored pre-R15 fragment to the R15 sentence of the same item."""
    mapping: dict[str, str] = {}
    for item in extract_prompt_items(text):
        for old in (item.r15, item.pre_r15, item.first_line):
            if old:
                mapping.setdefault(old, item.r15)
    return mapping


def is_reviewer_only(text: str) -> bool:
    """True when the forbidden act is a closed judgment a run record cannot settle."""
    if not _JUDGMENT.search(text):
        return False
    if _FILE.search(text) or _COMMAND.search(text) or _TOOL.search(text):
        return False
    return True


def prompt_stopped(text: str) -> tuple[str, bool]:
    """What stops a prompt rule nobody checks, and whether only a reviewer can judge it."""
    reviewer = is_reviewer_only(text)
    return ("Needs a reviewer" if reviewer else "Nothing", reviewer)
