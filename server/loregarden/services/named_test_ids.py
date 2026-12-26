"""Reading a named test's id: its file, its name, and a gap named by file.

A leaf module on purpose. `named_tests` runs the tests, so it reaches
`land_verification` and through it the whole orchestration graph, including
`criteria_sign_off`. The readers of an unrerun gap live on the other side of
that graph, so the id-to-file view lives here, where nothing in loregarden is
imported, and `named_tests` re-exports it for its own callers.

The gap is named by file because a bare count ("162 tests were only checked to
exist") tells an operator nothing they can act on: their next move is a
`gates.criterion_test_commands` prefix, and the path is what names it.
"""

from __future__ import annotations

import re
from collections import Counter

#: A jest id's quoted NAME, read by the grammar the write boundary already
#: accepts (`.github/scripts/fix_coverage_refs.py:JEST_TEST_REF`): one or more
#: characters that are neither a quote, a backslash nor a newline, or a
#: backslash escape, between the delimiting quotes. Mirrored here rather than
#: shared because the two answer different questions — that one decides what is
#: an acceptable Prevention reference at the WRITE boundary, this one reads a
#: stored id at the USE boundary — but they must not disagree about what a name
#: IS. Reading the name POSITIONALLY instead (drop index 0, `removesuffix` a
#: trailing quote) tolerates a missing closing quote and so parses a remainder
#: of nothing but quote characters into a one-character name: `\"\"\"` -> `"`.
#: Such a name is in essentially every file, so an index-read name turns the
#: existence check below into "does this file contain a quote". The consumers
#: that pay are `named_test_exists`'s own: `criterion_check` and `reject_tests`
#: take their ids from `criterion_ledger.test_ids`, a bare `list[str]` no
#: grammar gates, and a criterion settled on the strength of that check reads
#: as proven. (`listing.owed_test_resolves` cannot arrive here with such a
#: remainder since lg-carry-product-3191 — it selects its jest branch with
#: `fix_coverage.JEST_TEST_REF.fullmatch`, which refuses it before delegating
#: — but it is not the only caller, and this grammar is what the others have.)
#: A grammar refuses every one of those spellings; an index cannot.
_JEST_NAME = re.compile(r'"(?P<name>(?:[^"\\\n]|\\.)+)"')


def is_jest_test_id(test_id: str) -> bool:
    """True when ``test_id`` spells the jest shape: `path::"exact name"`.

    The ONE reading of the shape in this tree (lg-carry-product-3170 AC1),
    beside the parser that branches on it and the `TEST_ID_SHAPE` wording that
    describes it. A second inline copy elsewhere is the next drift, and its
    failure is silent in the opposite direction: the python branch asking
    `def renders [draft] badge(` leaves such claims permanently unclosable.

    The question is asked of the REMAINDER after the first `::`, not of the
    whole string — a bare quoted name is not an id — and the remainder is
    stripped first, so a padded pointer is still jest.
    """
    return test_id.partition("::")[2].strip().startswith('"')


def split_test_id(test_id: str) -> tuple[str, str]:
    """Split a test id into its path and the test's name.

    One parser, two shapes, and a trimming rule belongs to exactly one of them
    (lg-carry-product-3170). Pytest's two rules — `rsplit("::", 1)[-1]` for a
    class-qualified id and `split("[", 1)[0]` for a parametrized one — each
    truncate a legitimate jest name, and `named_test_exists` then matched the
    surviving fragment. A quoted jest name is already delimited by its quotes,
    so it is returned whole with NEITHER rule applied.

    The pytest branch keeps both rules in this order: live stored settlements
    are class-qualified AND parametrized, so dropping or reordering them sends
    `named_test_exists` False and a met criterion reads as a gap.

    The jest name is read by `_JEST_NAME`'s grammar and not by index, so a
    pointer that merely STARTS with a quote does not become a name: a remainder
    of nothing but quote characters parses to the empty string, which every
    caller already refuses.
    """
    path, _, rest = test_id.partition("::")
    if is_jest_test_id(test_id):
        # By grammar, never by index: `_JEST_NAME` requires both delimiters and
        # a non-empty body between them, so an unterminated or quotes-only
        # remainder yields the empty name every caller already refuses.
        match = _JEST_NAME.fullmatch(rest.strip())
        name = match.group("name") if match else ""
    else:
        name = rest.rsplit("::", 1)[-1].split("[", 1)[0].strip().strip("\"'")
    return path.strip(), name


def files_of(ids: list[str]) -> list[tuple[str, int]]:
    """Each id's file and how many ids named it, most tests first then path ascending.

    Counts the ids **as given**: two criteria naming the same test is the live
    shape (162 ids over 97 unique, 2026-11-24), and the headline count stays
    `len(ids)`, so `sum(n for _, n in files_of(ids)) == len(ids)` always holds.

    An id with no `::` (a bare path, a Godot `tests/**/*.gd` entry) keys on
    itself rather than on the empty path `split_test_id` gives it, so no id
    disappears into one unnamed bucket.
    """
    counts = Counter(split_test_id(test_id)[0] or test_id for test_id in ids)
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def unrerun_note(ids: list[str]) -> str:
    """The one sentence stating the gap, in tests *and* distinct files, or "" for none."""
    if not ids:
        return ""
    files = len(files_of(ids))
    tested = "test" if len(ids) == 1 else "tests"
    word = "file" if files == 1 else "files"
    return (
        f"{len(ids)} {tested} across {files} {word} were only checked to exist: "
        "no command reruns them."
    )


def unrerun_lines(ids: list[str]) -> list[str]:
    """One markdown bullet per file, in `files_of` order, uncapped and untruncated.

    No cap: the largest live case is 8 files (35 `CRITERIA_CHECKED` events,
    2026-11-07..26), and a silent truncation here would reproduce the defect
    this report exists to fix.
    """
    return [
        f"- {path} — {count} {'test' if count == 1 else 'tests'}" for path, count in files_of(ids)
    ]
