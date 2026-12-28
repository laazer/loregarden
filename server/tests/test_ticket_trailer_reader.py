"""The one reader of a bare ``Ticket:`` line, and the proof there is only one.

`delivered_by_trailer` exports `TICKET_TRAILER`, and what it returns decides
whether a trailer settles a done ticket. `merge_queue_squash_names` now *emits*
lines for it to read, so a read that is not an external id is worse than no
read: the queue would write a trailer resolving to nothing and the done ledger
would stay exactly as wrong as it was, with a line on the commit that looks
like the fix worked (lg-carry-product-3303, C8 and C9).

**Two shapes of defect these tests are built around.**

1. *The reader takes more than the id.* Over main's last 1200 commits, 186
   lines open with ``Ticket:``; 16 of them carry something after the id — 6 a
   trailing period, 9 a parenthetical, 1 a pair of backticks — and the charset
   in force before this change (``[A-Za-z0-9][A-Za-z0-9._-]*``) read
   ``lg-milestone-that-2463.`` for one, and nothing at all for the other ten.
   The frozen table below holds every distinct shape that census found.
2. *The reader takes an id that is not the named ticket.* The cure for (1) is
   leniency, and leniency read off the whole line is worse than the disease:
   ``Ticket: none. This closes the gap noted on lg-milestone-that-2622
   (already done).`` is a real line on main that declares no ticket and names
   someone else's, and a reader searching the line for an id settles
   lg-milestone-that-2622 against a commit that did not deliver it. The id has
   to sit where the line says the ticket is, immediately after ``Ticket:``.

`merge_queue_landed_tickets._TICKET_LINE` is deliberately excluded from the
one-reader check by name: it reads a *pull request body* to close tickets, and
is case-insensitive, dash-tolerant and multi-id on purpose. Settling the done
ledger off a commit is a different job (lg-carry-product-3433 owns collapsing
the two).
"""

from __future__ import annotations

import re
import subprocess

import pytest
from loregarden.services.delivered_by_trailer import TICKET_TRAILER
from tests.repo_paths import REPO_ROOT, BaseRefNotFound, existing_base_ref

#: The external-id shape, spelled here rather than imported so that a reader
#: which narrowed *this* vocabulary to make its own tests pass is still graded
#: against what an id actually looks like in this control plane.
EXTERNAL_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+$")


def ids_in(message: str) -> list[str]:
    """Every id the one exported reader reads out of ``message``.

    The reader is a compiled regex today and may become a function; the spec
    left that open, so this adapts rather than pinning the shape. Nothing else
    in this file touches `TICKET_TRAILER` directly.
    """
    reader = TICKET_TRAILER
    found = reader.findall(message) if hasattr(reader, "findall") else reader(message)
    return list(found)


# (label, the line as main carries it, what the reader must return)
#
# Every distinct non-plain shape in the census of main's last 1200 commits is
# here, with a plain exemplar first. The ids are the real ones so a failure
# names a commit someone can go and read.
SHAPES: list[tuple[str, str, list[str]]] = [
    ("plain", "Ticket: lg-carry-product-2918", ["lg-carry-product-2918"]),
    ("trailing period", "Ticket: lg-milestone-that-2463.", ["lg-milestone-that-2463"]),
    (
        "trailing period, second",
        "Ticket: lg-reference-sources-1912.",
        ["lg-reference-sources-1912"],
    ),
    ("backticked", "Ticket: `lg-carry-product-831`", ["lg-carry-product-831"]),
    (
        "parenthetical",
        "Ticket: lg-carry-product-817 (unblocks its publish)",
        ["lg-carry-product-817"],
    ),
    (
        "parenthetical with a semicolon and a date",
        "Ticket: lg-carry-product-887 (closed by hand on 2026-12-03; this PR is its prevention)",
        ["lg-carry-product-887"],
    ),
    (
        "parenthetical naming a second id — the named ticket is the one before it",
        "Ticket: lg-findings-are-3407 (milestone lg-findings-are-3406, initiative init-re-run-8)",
        ["lg-findings-are-3407"],
    ),
    (
        "parenthetical naming a pull request",
        "Ticket: lg-verdict-outcome-2756 (follow-up to #944)",
        ["lg-verdict-outcome-2756"],
    ),
    (
        "parenthetical, initiative only",
        "Ticket: lg-loregarden-rework-3400 (initiative init-re-run-8)",
        ["lg-loregarden-rework-3400"],
    ),
    # `none` is not an external-id shape, so it declares no ticket. Reading it
    # would put the literal name `none` into a squash message as a collected
    # name, which is the one thing C8 exists to stop.
    ("no ticket declared", "Ticket: none", []),
    (
        "no ticket declared, with a parenthetical",
        "Ticket: none (side session from operator report)",
        [],
    ),
    (
        "no ticket declared, and prose naming a different ticket",
        "Ticket: none. This closes the gap noted on lg-milestone-that-2622 (already done).",
        [],
    ),
]


@pytest.mark.parametrize(("label", "line", "expected"), SHAPES, ids=[s[0] for s in SHAPES])
def test_the_reader_returns_the_id_and_only_the_id(label, line, expected):
    """C8: every ``Ticket:`` line shape main's history carries reads as its id, or as nothing.

    Asserted on a realistic message rather than the bare line, because the
    trailer sits in the middle of a body as often as at the end and a reader
    that lost its MULTILINE flag passes a bare-line table.
    """
    message = f"fix(queue): a subject\n\nSome prose about the change.\n\n{line}\n\nMore prose.\n"

    assert ids_in(message) == expected, label


@pytest.mark.parametrize(("label", "line", "expected"), SHAPES, ids=[s[0] for s in SHAPES])
def test_everything_the_reader_returns_is_an_external_id(label, line, expected):
    """C8: the reader can never hand `merge_queue_squash_names` a name that resolves to nothing.

    The companion to the table above, stated as the property rather than the
    expected value: a widened charset that reads `lg-x-7.` or `none` fails here
    even if someone rewrote the table to match it.
    """
    for read in ids_in(f"subject\n\n{line}\n"):
        assert EXTERNAL_ID.match(read), f"{label}: {read!r} is not an external id"


def test_a_line_the_census_does_not_hold_is_not_read_as_a_truncated_id():
    """A token that is not an id must read as nothing, never as a prefix of itself.

    *The weakness:* the straight cure for the trailing period is to match the
    id shape and stop. That alone has no right-hand boundary, so
    ``lg-foo-12-bar`` — a token ending in no number — reads as ``lg-foo-12``,
    an id that may well exist and that this commit says nothing about. No line
    on main is this shape, so only a mutation test finds it; the criterion's
    "the id and only the id" is what makes a prefix of a longer token wrong.
    """
    assert ids_in("subject\n\nTicket: lg-foo-12-bar\n") == []


def test_the_id_must_sit_where_the_line_says_the_ticket_is():
    """An id later on the line is prose, whatever the line opens with.

    *The weakness:* `re.search` over the whole line, or a pattern with no
    anchor between ``Ticket:`` and the id. Both read the real main line
    ``Ticket: none. … lg-milestone-that-2622 …`` as a delivery claim for a
    ticket that commit did not deliver.
    """
    assert ids_in("subject\n\nTicket: see lg-x-7\n") == []
    assert ids_in("subject\n\nTicket: deferred, was lg-x-7\n") == []


def test_a_trailer_mentioned_mid_line_is_not_a_trailer():
    """*The weakness:* a dropped ``^`` anchor. Prose quoting the trailer is not one."""
    assert ids_in("subject\n\nthe body said Ticket: lg-x-7 and moved on\n") == []


def test_the_dashed_and_bulleted_styles_stay_unreadable():
    """The emitters this ticket does not migrate must not start reading as trailers.

    `github_pr_service` and `publish_tree` write ``- Ticket: `<id>` ``, which
    this reader has never matched; lg-carry-product-3433 owns changing them.
    Widening the reader to accept the dash instead would silently settle off
    bodies nobody re-checked, so the un-readability is pinned here.
    """
    assert ids_in("subject\n\n- Ticket: `lg-x-7`\n") == []
    assert ids_in("subject\n\n* Ticket: lg-x-7\n") == []
    assert ids_in("subject\n\n> Ticket: lg-x-7\n") == []


def test_an_empty_or_absent_trailer_reads_as_nothing():
    """Null and empty: a header with no value is not a ticket."""
    assert ids_in("") == []
    assert ids_in("subject with no body") == []
    assert ids_in("subject\n\nTicket:\n") == []
    assert ids_in("subject\n\nTicket: \n") == []


def test_an_uppercase_id_is_not_an_external_id():
    """No external id in this control plane carries a capital, and none of main's 186 lines does.

    *The weakness:* the charset in force before this change was
    ``[A-Za-z0-9][A-Za-z0-9._-]*``, which reads anything. A reader keeping the
    letter case loose keeps reading ``Ticket: NONE`` and ``Ticket: TBD`` too.
    """
    assert ids_in("subject\n\nTicket: LG-X-7\n") == []
    assert ids_in("subject\n\nTicket: TBD\n") == []


def test_several_trailers_in_one_message_all_read_in_order():
    """The squash message carries one line per ticket, so reading one of three is a defect."""
    message = "subject\n\nbody\n\nTicket: lg-x-7\nTicket: lg-y-8\nTicket: lg-z-9\n"

    assert ids_in(message) == ["lg-x-7", "lg-y-8", "lg-z-9"]


def test_whitespace_around_the_id_is_not_part_of_it():
    """A trailing tab or space is how an editor leaves a line, not part of the name."""
    assert ids_in("subject\n\nTicket: lg-x-7   \n") == ["lg-x-7"]
    assert ids_in("subject\n\nTicket:\tlg-x-7\t\n") == ["lg-x-7"]
    assert ids_in("subject\n\nTicket:lg-x-7\n") == ["lg-x-7"]


def test_the_reader_reads_the_same_message_the_same_way_twice():
    """Determinism: the reader holds no state between reads of one message."""
    message = "subject\n\nTicket: lg-x-7\nTicket: `lg-y-8`\nTicket: none\n"

    assert ids_in(message) == ids_in(message) == ["lg-x-7", "lg-y-8"]


def test_every_ticket_line_on_main_reads_as_an_external_id_or_as_nothing():
    """C8 over the live census, as the property the 186 lines have to satisfy.

    The frozen table above is the pin; this is the guard that the census did
    not miss a shape. It asserts the invariant rather than a count, so main
    moving on cannot turn it red, and it names the offending line when it does
    fail. The unreadable shapes already on main are out of scope to repair —
    this says only that the reader never turns one into a name.
    """
    try:
        base = existing_base_ref(REPO_ROOT)
    except BaseRefNotFound as missing:
        pytest.skip(f"no base ref to read the census from: {missing}")
    history = subprocess.run(
        ["git", "log", "-1200", "--format=%B", base],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if history.returncode != 0:
        pytest.skip(f"git could not read {base}: {history.stderr.strip()}")
    lines = [line for line in history.stdout.splitlines() if line.startswith("Ticket:")]
    assert lines, f"no Ticket: lines on {base}, so this guard graded nothing"
    misread = [
        (line, read)
        for line in lines
        for read in ids_in(f"subject\n\n{line}\n")
        if not EXTERNAL_ID.match(read)
    ]
    assert misread == [], f"the reader returned a non-id for {len(misread)} of {len(lines)} lines"


#: ``module.SYMBOL`` deliberately left out of the one-reader count, with the
#: reason it is a different job. Excluded *by name*, so a new second spelling
#: cannot hide behind a general-purpose exemption.
READER_EXEMPTIONS = {
    "merge_queue_landed_tickets._TICKET_LINE": (
        "reads a pull request body to CLOSE tickets: case-insensitive, "
        "dash-tolerant and multi-id on purpose (lg-carry-product-3433)"
    ),
}

#: A string literal that reads a ``Ticket:`` line anchored at the start of one.
#: Deliberately loose about case, about the leading ``r``, and about the ``s``
#: and ``?`` in ``tickets?:`` — the thing being counted is "another spelling of
#: the trailer", not one exact pattern. The ``:`` has to follow the word, so
#: `tickets/ticket_import.py`'s ``^(?:Parent…|Parent ticket):`` is not one.
_TRAILER_REGEX_LITERAL = re.compile(r"""r?["'][^"']*\^[^"']*[Tt]ickets?\??:""")

#: The module-level name a literal is bound to. Found by walking back from the
#: literal rather than read off its own line, because `re.compile(` and its
#: pattern land on separate lines as soon as the formatter wraps them — and a
#: check that reports `module.line 57` when that happens pins the formatting
#: instead of the count.
_BINDING = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+?)?=")


def _trailer_readers() -> list[str]:
    """Every ``module.SYMBOL`` in `server/loregarden` reading a ``^Ticket:`` line."""
    package = REPO_ROOT / "server" / "loregarden"
    assert package.is_dir(), f"{package} is not a directory, so this test graded nothing"
    found: list[str] = []
    for source in sorted(package.rglob("*.py")):
        lines = source.read_text().splitlines()
        for number, line in enumerate(lines, start=1):
            if not _TRAILER_REGEX_LITERAL.search(line):
                continue
            name = f"line {number}"
            for earlier in reversed(lines[:number]):
                bound = _BINDING.match(earlier)
                if bound is not None:
                    name = bound.group("name")
                    break
            found.append(f"{source.stem}.{name}")
    return found


def test_exactly_one_reader_of_a_bare_ticket_line_exists_in_the_tree():
    """C9: a second spelling of the trailer is the defect this ticket exists to close.

    `unpublished_push_invariant._TRAILER` (``^Ticket:\\s*(\\S+)\\s*$``) was left
    un-migrated when `TICKET_TRAILER` was made public, and it reads a dotted or
    backticked trailer as a name no ticket has. Two readings of one line is how
    the done ledger got here; the count, not the diff, is what keeps it at one.
    """
    readers = [r for r in _trailer_readers() if r not in READER_EXEMPTIONS]

    assert readers == ["delivered_by_trailer.TICKET_TRAILER"], (
        "every reader of a bare `Ticket:` line must be the one "
        "`delivered_by_trailer` exports; found "
        f"{readers}. Exempt by name in READER_EXEMPTIONS only with a reason."
    )


def test_the_exemption_it_names_is_still_in_the_tree():
    """An exemption for a symbol nobody has is a hole left open for the next copy.

    *The weakness:* the one-reader count above goes green for free if
    `_TICKET_LINE` is renamed or collapsed and the exemption is left behind —
    and the next second spelling can then be named `_TICKET_LINE` and inherit
    the pass.
    """
    present = set(_trailer_readers())

    assert set(READER_EXEMPTIONS) <= present, (
        f"READER_EXEMPTIONS names {sorted(set(READER_EXEMPTIONS) - present)}, "
        "which no longer compiles a `^Ticket:` regex: drop the exemption"
    )
