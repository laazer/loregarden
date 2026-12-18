"""The queue's squash message names every ticket it delivers (lg-carry-product-3303).

`MergeQueueLoop._staged_message` composes the message of the single commit the
queue stages, and `pull_request_merge.squash_merge` passes no --subject/--body,
so GitHub names the squash after that commit. Nothing it returns today carries
a bare ``Ticket:`` line, so `delivered_by_trailer.TICKET_TRAILER` can never read a
queue-landed commit and every ticket landed that way sits in the done ledger's
"done, no landing recorded" bucket forever.

**Two traps these tests are shaped around.**

1. `FakeGitHub.merge` in ``test_merge_queue_loop.py`` (:263-275) commits with
   ``-m f'squash #{number}'`` and throws the staged message away. An assertion
   routed through it is green against origin/main and pins nothing, so nothing
   here touches it: the fake below has the one method `_staged_message` calls,
   and the end-to-end assertion reads the staged commit back out of real git.
2. A name a person can see is not a name a reader can read. Conformance is
   asserted by running `delivered_by_trailer.TICKET_TRAILER` over the output rather
   than by comparing strings, so the dashed ``- Ticket: `<id>` `` style that
   regex cannot read fails here even though it looks right.

git is real: a bare origin and a clone the workspace points at, so the commit
range read and the staging cut both run for real. GitHub is faked only at its
own boundary.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import (
    MergeQueueEntry,
    PullRequestState,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services.delivered_by_trailer import TICKET_TRAILER
from loregarden.services.merge_queue_github import StagedPullRequest
from loregarden.services.merge_queue_loop import MergeQueueLoop, MergeVerdict
from sqlmodel import Session

#: A 40-hex object no repository here has: git answers "bad object" for it, so
#: the commit-range read genuinely cannot be answered. Not a patched seam.
ABSENT_COMMIT = "deadbeef" * 5


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert result.returncode == 0, f"git {' '.join(args)} in {cwd}: {result.stderr.strip()}"
    return result.stdout.strip()


@pytest.fixture(name="origin")
def origin_fixture(tmp_path) -> Path:
    """A bare origin holding the clone's seed commit, with `origin/main` tracked."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "seed.txt").write_text("seed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    return origin


@pytest.fixture(name="repo")
def repo_fixture(origin) -> Path:
    return origin.parent / "repo"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo) -> Workspace:
    ws = Workspace(slug="mq", name="mq", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(session, workspace, external_id: str) -> Ticket:
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=f"t {external_id}",
        work_item_type=WorkItemType.FEATURE,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _branch(repo: Path, branch: str, messages: list[str], *, off: str = "main") -> str:
    """Commit one file per message on a new `branch`, and return its tip."""
    git(repo, "checkout", "-q", "-b", branch, off)
    for index, message in enumerate(messages):
        (repo / f"{branch.replace('/', '-')}-{index}.txt").write_text(f"{index}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return head


def _entry(session, workspace, *, head_sha: str, ticket: Ticket | None = None, pr: int = 7):
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        ticket_id=ticket.id if ticket is not None else None,
        pr_number=pr,
        pr_url=f"https://github.com/o/r/pull/{pr}",
        pr_head_branch="publish/integration/lg-1",
        source_branch="integration/lg-1",
        head_sha=head_sha,
        base_branch="main",
        position=1,
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


class OnePullRequest:
    """The one GitHub call `_staged_message` makes, and nothing else.

    Deliberately not `test_merge_queue_loop.FakeGitHub`: its `merge` commits
    with ``-m f'squash #{number}'`` and discards the staged message, so an
    assertion reached through it cannot fail.
    """

    def __init__(self, origin: Path, *, title: str = "", body: str = "") -> None:
        self.origin = origin
        self.title = title
        self.body = body

    def read_pull_request(self, number: int) -> StagedPullRequest:
        base = git(self.origin, "rev-parse", "refs/heads/main")
        return StagedPullRequest(
            number=number,
            url=f"https://github.com/o/r/pull/{number}",
            state=PullRequestState.OPEN,
            head_branch="publish/integration/lg-1",
            head_sha=base,
            head_tree=git(self.origin, "rev-parse", "refs/heads/main^{tree}"),
            base_branch="main",
            base_sha=base,
            title=self.title,
            body=self.body,
        )


def _loop(session, workspace, github) -> MergeQueueLoop:
    return MergeQueueLoop(session, workspace, github)


def _trailers(message: str) -> list[str]:
    """The ids `delivered_by_trailer` itself can read out of `message`, in order.

    The whole point of the fix is conformance to THIS reader, so the assertion
    runs it rather than comparing strings: a dashed or backticked line a person
    reads as a trailer yields nothing here, which is the truth about it.
    """
    return TICKET_TRAILER.findall(message)


def _assert_shape(message: str, base_message: str, expected: set[str], *, first: str = "") -> None:
    """Every property AC1 states, checked apart from one another.

    Order is pinned only where the spec's own case table pins it (the entry's
    own ticket leads), because the order the commit range is walked in is not
    decided anywhere; `test_the_same_entry_composes_the_same_message_twice`
    covers the determinism that under-specification would otherwise let go.
    """
    found = _trailers(message)
    assert set(found) == expected, f"trailers {found} are not the names the entry carries"
    assert len(found) == len(set(found)), f"a ticket is named twice: {found}"
    assert message.startswith(base_message), "the trailers must come after the body, not before it"
    if first:
        assert found[:1] == [first], f"{first} must lead; {found} does not"
    tail = message[len(base_message) :]
    assert all(not line.strip() or line.startswith("Ticket: ") for line in tail.splitlines()), (
        f"only blank lines and bare Ticket: lines may follow the body; got {tail!r}"
    )
    assert message == message.rstrip(), "no trailing whitespace"


#: The spec artifact's nine-case table (10276c79-2fe7-4b12-a6a8-76944e55f181),
#: one row per entry shape `_staged_message` can be handed.
#:
#: `ticket` is the entry's own ticket (None is a PR admitted by number);
#: `commits` are the messages of the commits the squash would collapse;
#: `expect` is the set of ids the message must carry as bare `Ticket:` lines.
CASES = [
    pytest.param(
        "lg-root-9",
        [
            "lg-child-1: the first child",
            "lg-child-2: the second child",
            "lg-child-3: the third child",
        ],
        "",
        "",
        {"lg-root-9", "lg-child-1", "lg-child-2", "lg-child-3"},
        "lg-root-9",
        False,
        id="1-tree-entry-whose-commits-name-only-children",
    ),
    pytest.param(
        "lg-root-9",
        ["a change that names nobody", "another change"],
        "",
        "",
        {"lg-root-9"},
        "lg-root-9",
        False,
        id="2-tree-entry-whose-commits-name-nothing",
    ),
    pytest.param(
        None,
        ["a change that names nobody"],
        "Fix the thing",
        "Does the thing.\n\nTicket: lg-body-1\n",
        {"lg-body-1"},
        "",
        False,
        id="3-pr-by-number-whose-body-declares-a-ticket",
    ),
    pytest.param(
        None,
        ["a change\n\nTicket: lg-trailer-1\n"],
        "Fix the thing",
        "Does the thing.\n",
        {"lg-trailer-1"},
        "",
        False,
        id="4-pr-by-number-whose-commits-name-by-bare-trailer-only",
    ),
    pytest.param(
        None,
        ["lg-prefix-1: a change the orchestrator committed"],
        "Fix the thing",
        "Does the thing.\n",
        {"lg-prefix-1"},
        "",
        False,
        id="5-pr-by-number-whose-commits-name-by-subject-prefix-only",
    ),
    pytest.param(
        None,
        ["lg-both-1: a change\n\nTicket: lg-both-1\n"],
        "Fix the thing",
        "Does the thing.\n",
        {"lg-both-1"},
        "",
        False,
        id="6-pr-by-number-naming-one-id-in-both-shapes",
    ),
    pytest.param(
        None,
        ["a change\n\nIt overlaps lg-prose-9 and sits under lg-prose-8.\n"],
        "Fix the thing",
        "Does the thing.\n",
        set(),
        "",
        False,
        id="7-pr-by-number-naming-an-id-only-in-prose",
    ),
    pytest.param(
        None,
        ["a change that names nobody"],
        "Fix the thing",
        "Does the thing.\n",
        set(),
        "",
        False,
        id="8-pr-by-number-naming-no-ticket-at-all",
    ),
    pytest.param(
        None,
        ["lg-unread-1: a change git will not be asked about"],
        "Fix the thing",
        "Does the thing.\n\nTicket: lg-body-1\n",
        {"lg-body-1"},
        "",
        True,
        id="9-git-cannot-read-the-commit-range",
    ),
]


@pytest.mark.parametrize(
    ("ticket_id", "commits", "pr_title", "pr_body", "expect", "first", "unreadable"), CASES
)
def test_every_entry_shape_names_its_tickets_in_the_shape_the_reader_matches(
    session,
    workspace,
    repo,
    origin,
    ticket_id,
    commits,
    pr_title,
    pr_body,
    expect,
    first,
    unreadable,
):
    """AC1 over the spec artifact's nine-case table, asserted through the reader.

    One row per shape `_staged_message` can be handed. Each asserts the ids
    `delivered_by_trailer.TICKET_TRAILER` reads out of the return value, that they
    are de-duplicated, and that they follow the message the function composes
    today rather than replacing or reordering any of it.
    """
    ticket = _ticket(session, workspace, ticket_id) if ticket_id else None
    head = _branch(repo, "integration/lg-1", commits)
    entry = _entry(
        session, workspace, head_sha=ABSENT_COMMIT if unreadable else head, ticket=ticket
    )
    github = OnePullRequest(origin, title=pr_title, body=pr_body)
    base_message = (
        f"{ticket.external_id}: {ticket.title}"
        if ticket is not None
        else (f"{pr_title}\n\n{pr_body.strip()}" if pr_body.strip() else pr_title)
    )

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None, "a readable entry is never held"
    _assert_shape(message, base_message, expect, first=first)


def test_an_entry_that_names_no_ticket_keeps_todays_message_byte_for_byte(
    session, workspace, repo, origin
):
    """AC3. The eighth case again, as the exact-equality assertion the criterion
    asks for: no `Ticket:` line, no added blank line, no trailing whitespace.

    Split out of the table because the table asserts shape rather than bytes,
    and a trailing newline an implementation appends unconditionally passes
    every shape assertion while changing every commit message on the base.
    """
    head = _branch(repo, "integration/lg-1", ["a change that names nobody"])
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(origin, title="Fix the thing", body="Does the thing.\n")

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message == "Fix the thing\n\nDoes the thing."


def test_the_tree_entrys_own_ticket_is_named_even_when_no_commit_names_it(
    session, workspace, repo, origin
):
    """AC2, and the one name a commits-only collector always loses.

    `origin/integration/lg-construction-view-2892`'s 15 commits name only its
    three children and never the root, measured in the spec artifact. The
    root's claim lives on the entry, not in history, so it must come from
    `entry_ticket`.
    """
    ticket = _ticket(session, workspace, "lg-construction-view-2892")
    head = _branch(
        repo,
        "integration/lg-1",
        ["lg-child-1: one", "lg-child-2: two", "lg-child-3: three"],
    )
    entry = _entry(session, workspace, head_sha=head, ticket=ticket)

    message = _loop(session, workspace, OnePullRequest(origin))._staged_message(entry)

    assert message is not None
    assert "lg-construction-view-2892" in _trailers(message), (
        "the root is named by no commit on its branch, so a commits-only "
        "collector reports exactly the name the done ledger needs"
    )


def test_a_dashed_backticked_body_line_lands_as_a_bare_trailer(session, workspace, repo, origin):
    """AC4's second half: the body's names come from `named_tickets`, not a third regex.

    ``- Ticket: `lg-x-3` `` is read by `merge_queue_landed_tickets._TICKET_LINE`
    and by nothing in `delivered_by_trailer.TICKET_TRAILER`, and `Tickets: a, b` is
    read only by that reader's leading-id list. An implementation that copied
    `TICKET_TRAILER` to read the body instead of reusing `named_tickets` collects
    nothing here, and one that copies the dashed style into the output emits a
    line the sweep still cannot read.
    """
    head = _branch(repo, "integration/lg-1", ["a change that names nobody"])
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(
        origin,
        title="Fix the thing",
        body="Does the thing.\n\n- Ticket: `lg-dashed-3`\nTickets: lg-plural-4, lg-plural-5\n",
    )

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert set(_trailers(message)) == {"lg-dashed-3", "lg-plural-4", "lg-plural-5"}


def test_a_commit_the_local_base_already_holds_yields_no_trailer(session, workspace, repo, origin):
    """AC5: the local base ref is excluded, not only the remote one.

    `lg-already-landed-7` is on the clone's own `main` and has not been pushed,
    so it is unreachable from `origin/main` but reachable from the entry's head.
    A range that excludes only the remote ref emits a trailer for it.
    """
    (repo / "landed.txt").write_text("landed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lg-already-landed-7: already on the base")
    head = _branch(repo, "integration/lg-1", ["lg-new-1: the work being landed"])
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(origin, title="Fix the thing", body="Does the thing.\n")

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert set(_trailers(message)) == {"lg-new-1"}


def test_a_commit_the_remote_base_already_holds_yields_no_trailer(session, workspace, repo, origin):
    """AC5 from the other side: the remote base ref is excluded too.

    `origin/main` carries `lg-already-landed-8` and the clone's own `main` does
    not, which is the ordinary state of a clone that has fetched but not merged.
    A range that excludes only the local ref emits a trailer for it.
    """
    git(repo, "checkout", "-q", "-b", "integration/lg-1", "main")
    (repo / "landed.txt").write_text("landed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lg-already-landed-8: already on the base")
    landed = git(repo, "rev-parse", "HEAD")
    (repo / "work.txt").write_text("work\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lg-new-1: the work being landed")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "push", "-q", "origin", f"{landed}:refs/heads/main")
    git(repo, "fetch", "-q", "origin")
    assert git(repo, "rev-parse", "refs/remotes/origin/main") == landed
    assert git(repo, "rev-parse", "refs/heads/main") != landed, "the clone's main stays behind"
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(origin, title="Fix the thing", body="Does the thing.\n")

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert set(_trailers(message)) == {"lg-new-1"}


def test_a_range_git_cannot_read_still_stages_and_says_what_git_said(
    session, workspace, repo, origin
):
    """AC5's last sentence, and the ninth case in detail.

    The entry stages with the names it did have, and git's own words reach the
    cycle report. The failure is real — the head is an object no repository
    here holds — so nothing is patched, and an implementation that degrades to
    a silent empty list passes neither assertion.
    """
    entry = _entry(session, workspace, head_sha=ABSENT_COMMIT)
    github = OnePullRequest(
        origin, title="Fix the thing", body="Does the thing.\n\nTicket: lg-body-1\n"
    )
    loop = _loop(session, workspace, github)

    message = loop._staged_message(entry)

    assert message is not None, "a range git cannot read holds nothing: the entry still stages"
    assert set(_trailers(message)) == {"lg-body-1"}, "the names it did have are still emitted"
    said = " ".join(loop.report.errors + loop.report.actions)
    assert ABSENT_COMMIT[:12] in said or "bad object" in said or "unknown revision" in said, (
        f"git's own words must reach the cycle report; it said nothing: {said!r}"
    )


def test_the_same_entry_composes_the_same_message_twice(session, workspace, repo, origin):
    """Determinism. The order the commit range is walked in is not pinned by the
    spec, so the shape assertions compare sets — which a collector iterating a
    set would satisfy while writing a different message on every cycle, and a
    restage would then land a message the checks never ran on.
    """
    ticket = _ticket(session, workspace, "lg-root-9")
    head = _branch(
        repo,
        "integration/lg-1",
        ["lg-child-1: one", "lg-child-2: two", "lg-child-3: three", "lg-child-4: four"],
    )
    entry = _entry(session, workspace, head_sha=head, ticket=ticket)
    loop = _loop(session, workspace, OnePullRequest(origin))

    first = loop._staged_message(entry)
    second = loop._staged_message(entry)

    assert first == second


def test_the_staged_commit_the_queue_cuts_carries_the_trailer(session, workspace, repo, origin):
    """AC6's second half: the artifact read back out of real git, not the fake.

    `cut` is the mechanical applier `_staged_message` hands the message to, and
    the commit it writes is what GitHub names the squash after. Asserting on
    the commit message in the repository is the only assertion here that would
    also catch a `cut` that discarded the message — which is exactly what
    `FakeGitHub.merge` does, and why no assertion in this file goes through it.
    """
    ticket = _ticket(session, workspace, "lg-root-9")
    head = _branch(repo, "integration/lg-1", ["lg-child-1: one"])
    entry = _entry(session, workspace, head_sha=head, ticket=ticket)
    loop = _loop(session, workspace, OnePullRequest(origin))

    message = loop._staged_message(entry)
    assert message is not None
    staged = loop.cut(entry, message)

    assert staged.verdict is MergeVerdict.CLEAN, staged.detail
    landed = git(repo, "log", "-1", "--format=%B", staged.sha)
    assert set(_trailers(landed)) == {"lg-root-9", "lg-child-1"}


def test_a_bare_trailer_the_body_already_carries_is_not_emitted_twice(
    session, workspace, repo, origin
):
    """AC1 says ONE line per distinct ticket, de-duplicated — and the body is
    part of the message, not a separate document.

    79 of main's last 300 commits already carry a readable bare `Ticket:` line
    because `_staged_message` copies a PR body that had one. A collector that
    appends its own copy of every name it found turns those into two lines for
    one ticket. This passes against origin/main (today's message carries the
    body's single line) and is here to fail the fix, not the defect.
    """
    head = _branch(repo, "integration/lg-1", ["lg-body-1: the work"])
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(
        origin, title="Fix the thing", body="Does the thing.\n\nTicket: lg-body-1\n"
    )

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert _trailers(message) == ["lg-body-1"], f"named once, not twice: {message!r}"


def test_a_dotted_trailer_on_a_squashed_commit_lands_as_the_readable_id(
    session, workspace, repo, origin
):
    """C8 where it meets C1: the collector may only emit a name the sweep can resolve.

    ``Ticket: lg-dotted-1.`` is the shape 6 of main's last 1200 trailer lines
    carry. Before C8 the reader took the period into the id, so the collector
    read `lg-dotted-1.` and wrote that onto the squash — a trailer resolving
    to no ticket, on the commit that was supposed to be the delivery record.
    The emitted line is graded by the reader itself, so the only way through is
    for the reader to return the id and only the id.
    """
    head = _branch(repo, "integration/lg-1", ["a change\n\nTicket: lg-dotted-1.\n"])
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(origin, title="Fix the thing", body="Does the thing.\n")

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert _trailers(message) == ["lg-dotted-1"], (
        f"the emitted trailer must resolve to a ticket; got {message!r}"
    )


def test_a_squashed_commit_declaring_no_ticket_contributes_no_name(
    session, workspace, repo, origin
):
    """C8 again: ``Ticket: none`` is a real line on main and names no ticket.

    *The weakness:* a reader widened to swallow the trailing period and the
    parenthetical swallows `none` with them, and the collector then emits
    ``Ticket: none`` onto a squash — a name nothing resolves, written by the
    very change that exists to stop unresolvable trailers. Passes against
    origin/main — where the parenthetical stops the match by accident rather
    than by decision — and is here to fail the fix.
    """
    head = _branch(
        repo,
        "integration/lg-1",
        ["a change\n\nTicket: none (side session from operator report)\n"],
    )
    entry = _entry(session, workspace, head_sha=head)
    github = OnePullRequest(origin, title="Fix the thing", body="Does the thing.\n")
    base_message = "Fix the thing\n\nDoes the thing."

    message = _loop(session, workspace, github)._staged_message(entry)

    assert message is not None
    assert _trailers(message) == []
    assert message == base_message, f"an entry naming nothing gets today's message: {message!r}"
