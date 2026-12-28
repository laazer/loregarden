"""Where a `**Label:**` field's answer begins and ends in a PR description.

Two gates read bold-labelled fields out of a section of a pull request body —
`pr_fix_coverage_check.py` ("Fix coverage") and `pr_ux_section_check.py`
("User-facing surfaces") — and each carried its own copy of the pattern. The
first copy ended a value at the end of its own line, so an answer written as
indented sub-bullets under a bare `- **Real data:**` line was judged on its
first sub-bullet and every later one was dropped; an answer merely long enough
to wrap was judged on its opening clause. `lg-carry-product-3280` fixed that in
the fix-coverage gate and `lg-carry-product-3286` asks for the parser to live
once, read by both.

The terminator is the caller's OWN closed set of field names, never "any bold
label": a bold-labelled sub-bullet (`  - **unit:** a/test_a.py::test_a`) sits
*inside* a value and must not truncate the field it belongs to.

Standard library only, Python 3.9: the precheck hook loads this under the system
`python3`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

#: A heading ends the last field's value; `**Label:**` answers never span one.
_NEXT_HEADING = re.compile(r"^#{1,3}\s", re.MULTILINE)


def _label_ahead(labels: Iterable[str]) -> str:
    """The start of a label line, for any label in the closed set.

    Built from the caller's own names so there is no second list to drift.
    """
    names = "|".join(re.escape(label) for label in labels)
    return r"^[ \t]*[-*]?[ \t]*\*\*[ \t]*(?:" + names + r")[ \t]*[.:]?\*\*"


def field_pattern(labels: Iterable[str]) -> re.Pattern[str]:
    """The compiled `**Label:** value` pattern, terminated by `labels`.

    The whitespace inside the marker is `[ \t]`, never `\\s`: `\\s` lets the run
    before the value group cross the newline, and the terminator's `^` can then
    no longer match.
    """
    return re.compile(
        r"^[ \t]*[-*]?[ \t]*\*\*(?P<name>[^*]+?)[ \t]*[.:]?\*\*[ \t]*[.:]?[ \t]*"
        r"(?P<value>.*?)(?=" + _label_ahead(labels) + r"|\Z)",
        re.MULTILINE | re.DOTALL | re.IGNORECASE,
    )


def fields(text: str, labels: Iterable[str]) -> dict[str, str]:
    """Every labelled field in `text`, lowercased name to whole value.

    A value stops at the next label from `labels`, at the next markdown heading,
    or at the end of the text — whichever comes first.
    """
    found: dict[str, str] = {}
    for match in field_pattern(labels).finditer(text):
        value = match["value"]
        heading = _NEXT_HEADING.search(value)
        if heading is not None:
            value = value[: heading.start()]
        found[match["name"].strip().lower()] = value.strip()
    return found
