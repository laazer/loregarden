"""lg-carry-product-826: a cross-workspace prerequisite is ready when its output is published.

`unmet_prerequisites_for_start` skipped every prerequisite in another
workspace, so a `done` one was met whatever it had delivered. The readiness
signal is `Ticket.on_base_sha` — "a commit on this workspace's base holds this
ticket's work" — not git ancestry in the foreign repository, which has no
branch left to ask on all seven live done cross-workspace prerequisites.

Measured read-only against the live control-plane database for this stage
(2026-12-12), re-running the three blobert prerequisites through
`work_landed.landing_commit` rather than `git merge-base --is-ancestor`,
because `landing_commit` also finds a squash holder plain ancestry misses:

* 11 satisfied cross-workspace edges live; 4 of them (loregarden
  `lg-hive-office-2781`/`-2787`/`-2789`, `lg-hive-workplace-74`) are newly
  held on 3 blobert prerequisites (`blob-sprite-studio-186`/`-190`/`-192`,
  all landed on `integration/blob-sprite-studio-178`, `on_base_sha` empty);
* `landing_commit` answers "" for all three against blobert's `main`
  (990a7de6) and `origin/main` (029cddc6), so none of them is in fact
  published and every one of the 4 holds is the correct report;
* 0 satisfied cross-workspace prerequisites fall into the "nothing to publish"
  fallback — every one has a `landed_sha`;
* at most 3 of the newly held dependents share a parent.

The exemption these tests pin hardest is the one with no remedy: a satisfied
cross-workspace prerequisite with no `landed_sha` has nothing anybody could
publish, so holding it would wedge the dependent with no way out. Its live
proof is `test_auto_mode_subtree.py::
test_a_child_runs_once_its_cross_workspace_prerequisite_is_settled`, which
stays green unmodified.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.services import dependency_readiness
from loregarden.services.deferral_state import is_deferred
from loregarden.services.dependency_readiness import (
    UnmetPrerequisite,
    UnmetReason,
    unmet_prerequisites_for_start,
)
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from sqlalchemy import event
from sqlmodel import Session
from tests.worktree_helpers import commit_on, git, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """The dependent's own repository — tinkercg's, in AC1's naming."""
    return make_repo(tmp_path, "tinkercg")


@pytest.fixture(name="upstream_repo")
def upstream_repo_fixture(tmp_path):
    """The prerequisite's repository, on `trunk` rather than `main`.

    Deliberately a different default branch from the dependent's. AC1 requires
    the target to name the *prerequisite's* workspace base; an implementation
    that reports the dependent's own base is indistinguishable from a correct
    one while both repositories answer "main", which is exactly the confusion
    the slug-qualified target exists to end.
    """
    root = make_repo(tmp_path, "lore-eden")
    git(root, "branch", "-m", "main", "trunk")
    # `detect_default_branch` finds a non-conventional default only through
    # `origin/HEAD` with a local branch of that name, so the rename alone would
    # leave it falling back to "main" and the fixture would not differ from the
    # dependent's base at all.
    git(root, "update-ref", "refs/remotes/origin/trunk", "trunk")
    git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    return root


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return _workspace(session, "tinkercg", repo)


@pytest.fixture(name="orchestration_profiles")
def orchestration_profiles_fixture(tmp_path, monkeypatch):
    """A profile directory `resolve_orchestration_profile` reads instead of the tree's.

    The publish target names a base only when the workspace's profile declares
    one — it asks no repository, because this path runs on every
    `loregarden_get_ticket` poll and may add no git subprocess. So the base a
    target carries has to be declared here rather than detected from the
    prerequisite's checkout.
    """
    from loregarden.services import orchestration_profile

    root = tmp_path / "orchestration"
    root.mkdir()
    monkeypatch.setattr(orchestration_profile, "orchestration_dir", lambda: root)
    return root


@pytest.fixture(name="upstream")
def upstream_fixture(session, upstream_repo, orchestration_profiles):
    """lore-eden, whose profile declares `trunk` as its base.

    Declared, not detected: `upstream_repo` is still on `trunk` so the two
    repositories genuinely differ, but the target is read from the profile.
    """
    (orchestration_profiles / "lore-eden.yaml").write_text(
        "slug: lore-eden\nname: lore-eden\ngit:\n  base_branch: trunk\n", encoding="utf-8"
    )
    return _workspace(session, "lore-eden", upstream_repo)


def _workspace(session: Session, slug: str, repo: Path) -> Workspace:
    workspace = Workspace(slug=slug, name=slug, repo_path=str(repo))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _ticket(
    session,
    workspace,
    external_id,
    *,
    parent=None,
    state=TicketState.IN_PROGRESS,
    kind=None,
    landed_sha="",
    landed_branch="",
    on_base_sha="",
):
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=external_id,
        branch=f"{workspace.slug}/{external_id}",
        parent_ticket_id=parent.id if parent else None,
        state=state,
        work_item_type=kind or WorkItemType.TASK,
        landed_sha=landed_sha,
        landed_branch=landed_branch,
        on_base_sha=on_base_sha,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _depends(session, dependent, prerequisite):
    TicketDependencyService(session).add_dependency(dependent.id, prerequisite.id)
    session.commit()


def _entries(session, ticket, workspace) -> list[tuple[str, UnmetReason, str]]:
    return [
        (entry.ticket.external_id, entry.reason, entry.target)
        for entry in unmet_prerequisites_for_start(session, ticket, workspace)
    ]


def _published(
    session, workspace, upstream, *, landed_sha="deadbeef", on_base_sha="", state=TicketState.DONE
):
    """A `lore-eden` prerequisite and the `tinkercg` dependent linked to it."""
    prerequisite = _ticket(
        session,
        upstream,
        "lor-shared-groundwork-53",
        state=state,
        landed_sha=landed_sha,
        landed_branch="integration/lor-shared-groundwork-52",
        on_base_sha=on_base_sha,
    )
    dependent = _ticket(session, workspace, "tin-slice-card-15")
    _depends(session, dependent, prerequisite)
    return prerequisite, dependent


# --- AC1: the rule -------------------------------------------------------------


def test_a_done_but_unpublished_lore_eden_prerequisite_holds_a_tinkercg_ticket(
    session, workspace, upstream
):
    """AC1. Today this returns `[]`: the cross-workspace `continue` skipped it."""
    _, dependent = _published(session, workspace, upstream)

    entries = _entries(session, dependent, workspace)

    assert entries == [
        ("lor-shared-groundwork-53", UnmetReason.NOT_ON_BASE, f"lore-eden:{base_branch(upstream)}")
    ]


def test_the_target_names_the_prerequisites_own_base_not_the_dependents(
    session, workspace, upstream, repo
):
    """The mutation this kills: `target = base_branch(ticket_workspace)`, or a
    bare `needs_landing_on: "main"`. Both repositories would have to answer
    "main" for that to pass, and here the prerequisite's answers `trunk`."""
    _, dependent = _published(session, workspace, upstream)
    dependent_base = base_branch(workspace)
    dependent_target = resolve_target_branch(session, dependent, workspace, repo_root=repo)

    ((_, _, target),) = _entries(session, dependent, workspace)

    assert target == "lore-eden:trunk", target
    assert base_branch(upstream) == "trunk", "fixture: the two bases must differ"
    assert dependent_base == "main", "fixture: the two bases must differ"
    assert target != dependent_base
    assert target != dependent_target
    assert target.startswith("lore-eden:"), (
        "two repositories both have a base branch, and the branch name alone names neither"
    )


def test_a_published_cross_workspace_prerequisite_is_met(session, workspace, upstream):
    _, dependent = _published(session, workspace, upstream, on_base_sha="cafef00d")

    assert _entries(session, dependent, workspace) == []


def test_a_satisfied_prerequisite_with_nothing_to_publish_still_falls_back_to_state(
    session, workspace, upstream
):
    """AC1's exemption. Nothing is published and no sweep or command could
    clear such a hold, so it would wedge the dependent with no remedy."""
    _, dependent = _published(session, workspace, upstream, landed_sha="")

    assert _entries(session, dependent, workspace) == []


def test_a_deferred_cross_workspace_prerequisite_does_not_hold(session, workspace, upstream):
    """Ordering: the new branch sits after the `is_deferred` check.

    A deferred prerequisite holds nothing (`ticket_deferral`), and one can be
    deferred while carrying a `landed_sha` from an earlier landing. The
    mutation killed: moving the cross-workspace rule above that check, which
    starts holding every deferred prerequisite in another workspace.
    """
    prerequisite, dependent = _published(session, workspace, upstream, state=TicketState.BACKLOG)
    prerequisite.deferred_at = utcnow()
    session.add(prerequisite)
    session.commit()
    assert is_deferred(prerequisite), "fixture: the prerequisite must read deferred"

    assert _entries(session, dependent, workspace) == []


def test_a_wont_do_cross_workspace_prerequisite_does_not_hold(session, workspace, upstream):
    """Ordering: the new branch sits after the `WONT_DO` check. A `wont_do`
    prerequisite is satisfied and can never be published, so a rule placed
    above that check holds the dependent forever."""
    _, dependent = _published(session, workspace, upstream, state=TicketState.WONT_DO)

    assert _entries(session, dependent, workspace) == []


def test_an_unfinished_cross_workspace_prerequisite_is_not_done_not_not_on_base(
    session, workspace, upstream
):
    """Ordering the other way: the state check still precedes the new rule.

    A prerequisite in progress that happens to carry a `landed_sha` from an
    earlier landing must read `not_done` — "landed, not published" would tell
    the operator to wait for a publish when the work is not finished.
    """
    _, dependent = _published(session, workspace, upstream, state=TicketState.IN_PROGRESS)

    assert _entries(session, dependent, workspace) == [
        ("lor-shared-groundwork-53", UnmetReason.NOT_DONE, "")
    ]


def test_a_same_workspace_prerequisite_is_never_judged_by_on_base_sha(session, workspace, repo):
    """The same-workspace path is unchanged.

    The mutation: dropping the `workspace_id !=` guard and applying the
    published rule to everybody. A same-workspace prerequisite whose work the
    dependent's target already holds is met, `on_base_sha` empty or not —
    `done` does not mean "on main" here, and gating it would hold every
    dependent in a tree that has not published yet (the 679 case).
    """
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE, landed_sha="x")
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    a.landed_sha = git(repo, "rev-parse", a.branch).stdout.strip()
    session.add(a)
    session.commit()

    assert a.on_base_sha == ""
    assert _entries(session, b, workspace) == []


def test_a_same_workspace_done_prerequisite_that_never_landed_is_still_not_landed(
    session, workspace, repo
):
    """The existing reason keeps its own name; `not_on_base` does not swallow it."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")

    assert _entries(session, b, workspace) == [("a", UnmetReason.NOT_LANDED, target)]


def test_a_mixed_list_reports_each_prerequisite_with_its_own_reason(
    session, workspace, upstream, repo
):
    """Combination of edge factors: one dependent, one of each reason.

    A rule written as an `if/elif` chain over the wrong variable collapses
    these into one reason, and each of the three single-reason tests above
    still passes.
    """
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    dependent = _ticket(session, workspace, "mixed", parent=ms)
    target = resolve_target_branch(session, dependent, workspace, repo_root=repo)
    open_one = _ticket(session, workspace, "open", parent=ms)
    unlanded = _ticket(session, workspace, "unlanded", parent=ms, state=TicketState.DONE)
    git(repo, "branch", unlanded.branch, target)
    commit_on(repo, unlanded.branch, "u.txt", "work\n")
    unpublished = _ticket(
        session,
        upstream,
        "lor-shared-groundwork-55",
        state=TicketState.DONE,
        landed_sha="deadbeef",
        landed_branch="integration/lor-shared-groundwork-52",
    )
    for prerequisite in (open_one, unlanded, unpublished):
        _depends(session, dependent, prerequisite)

    assert sorted(_entries(session, dependent, workspace)) == sorted(
        [
            ("open", UnmetReason.NOT_DONE, ""),
            ("unlanded", UnmetReason.NOT_LANDED, target),
            ("lor-shared-groundwork-55", UnmetReason.NOT_ON_BASE, "lore-eden:trunk"),
        ]
    )


def test_two_prerequisites_in_the_same_foreign_workspace_each_get_the_target(
    session, workspace, upstream
):
    """Determinism over a batched lookup: batching the workspaces must not
    hand one row's target to another, or drop the second row's."""
    dependent = _ticket(session, workspace, "tin-slice-card-17")
    for external_id in ("lor-shared-groundwork-53", "lor-shared-groundwork-55"):
        _depends(
            session,
            dependent,
            _ticket(
                session,
                upstream,
                external_id,
                state=TicketState.DONE,
                landed_sha=f"sha-{external_id}",
                landed_branch="integration/lor-shared-groundwork-52",
            ),
        )

    entries = _entries(session, dependent, workspace)

    assert sorted(entries) == [
        ("lor-shared-groundwork-53", UnmetReason.NOT_ON_BASE, "lore-eden:trunk"),
        ("lor-shared-groundwork-55", UnmetReason.NOT_ON_BASE, "lore-eden:trunk"),
    ]


def test_the_same_fixture_answers_the_same_way_twice(session, workspace, upstream):
    """Determinism: the judgement is a read, so asking twice answers twice."""
    _, dependent = _published(session, workspace, upstream)

    first = _entries(session, dependent, workspace)
    second = _entries(session, dependent, workspace)

    assert first == second != []


# --- the bounds the implementer may not trade away -------------------------------


def test_the_foreign_workspaces_are_resolved_in_one_batched_select(
    session, workspace, upstream, isolated_db
):
    """`blocked_by_summaries` runs on every `loregarden_get_ticket` poll, so a
    per-row `Workspace` query is a per-poll cost. Three foreign prerequisites,
    one `workspaces` select."""
    dependent = _ticket(session, workspace, "tin-slice-card-5")
    for external_id in ("lor-a", "lor-b", "lor-c"):
        _depends(
            session,
            dependent,
            _ticket(
                session,
                upstream,
                external_id,
                state=TicketState.DONE,
                landed_sha=f"sha-{external_id}",
            ),
        )
    statements: list[str] = []

    @event.listens_for(isolated_db, "before_cursor_execute")
    def _record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if "workspaces" in statement.lower() and statement.lstrip().lower().startswith("select"):
            statements.append(statement)

    try:
        entries = _entries(session, dependent, workspace)
    finally:
        event.remove(isolated_db, "before_cursor_execute", _record)

    assert len(entries) == 3
    assert len(statements) <= 1, (
        f"the foreign workspaces are resolved in one batched select, not {len(statements)}: "
        f"{statements}"
    )


def test_no_branch_tips_are_read_for_a_cross_workspace_prerequisite(
    session, workspace, upstream, monkeypatch
):
    """No new git subprocess on this path. With nothing but foreign
    prerequisites there is no repository to ask, and asking anyway would ask
    the wrong one: `resolve_workspace_root_with_reason`'s EMPTY_REPO_PATH rung
    silently resolves a blank `repo_path` onto loregarden's own checkout."""
    _, dependent = _published(session, workspace, upstream)
    # `read_branch_tips` is not the only way git gets onto this path: naming the
    # publish target once reached `base_branch`, whose default-branch detection
    # shells `git for-each-ref` through `repo_default_branch.run_git`. Patching
    # the tips alone could never see that, so both are recorded here.
    seen = _recording_run_git(monkeypatch)

    with mock.patch.object(
        dependency_readiness, "read_branch_tips", side_effect=AssertionError("git was asked")
    ) as tips:
        entries = _entries(session, dependent, workspace)

    assert tips.call_count == 0
    assert seen == [], f"git was run in {seen} on a path that may add no subprocess"
    assert [reason for _, reason, _ in entries] == [UnmetReason.NOT_ON_BASE]


# --- AC3(a): one predicate reads the column --------------------------------------


def test_is_on_base_is_true_only_once_the_base_holds_the_work():
    from loregarden.services.base_delivery import is_on_base

    assert is_on_base(Ticket(title="t", on_base_sha="cafef00d")) is True
    assert is_on_base(Ticket(title="t", on_base_sha="")) is False


def test_is_on_base_is_not_satisfied_by_a_landed_sha_alone():
    """The 679 case: three weeks of `done` tickets on an unpublished branch.

    The mutation this kills is `bool(ticket.landed_sha)`, which passes every
    other test of the predicate and makes the whole rule a no-op — every row
    the rule exists for has a `landed_sha`.
    """
    from loregarden.services.base_delivery import is_on_base

    assert is_on_base(Ticket(title="t", landed_sha="deadbeef", landed_branch="integration/x")) is (
        False
    )


def test_dependency_readiness_reads_the_column_through_the_predicate_only():
    """AC3(a): four sites already read `on_base_sha` raw and this change adds
    no fifth. Asserted on the module's own source, because a second raw reader
    is invisible to every behavioural test — it answers the same today and
    diverges the first time the bar changes."""
    source = inspect.getsource(dependency_readiness)

    assert "is_on_base" in source
    assert "on_base_sha" not in source, (
        "the column is read through `base_delivery.is_on_base`, not raw here"
    )


def test_the_module_says_what_it_now_does_about_a_cross_workspace_prerequisite():
    """AC1's docstring rewrite and `# ceiling:` comment.

    The docstring stated the opposite of the new rule, and a stale docstring
    on the module that decides holds is what the next agent reads first. The
    ceiling — a prerequisite closed by hand, cross-workspace, with a real
    branch carrying unlanded work and no `landed_sha`, reads ready — is
    recorded as a comment per `workspace_paths.workspace_repo_exists`, with
    zero such rows live.
    """
    source = inspect.getsource(dependency_readiness)
    docstring = dependency_readiness.__doc__ or ""

    assert "# ceiling:" in source, "the deliberate ceiling is recorded, not left to be rediscovered"
    assert (
        "judged by state alone, because there is no branch in this repository" not in docstring
    ), "the third exemption bullet now states the opposite of what the module does"
    assert "publish" in docstring.lower() or "on_base" in docstring.lower(), (
        "the docstring says why the bar is the base rather than ancestry in the foreign repository"
    )


def test_the_new_reason_has_its_own_value_and_is_not_an_alias():
    """The enum has four comparison sites on the server and three on the
    client; a value that collides with an existing one makes every `is`
    comparison in them answer for the wrong reason."""
    values = {reason.value for reason in UnmetReason}

    assert UnmetReason.NOT_ON_BASE.value == "not_on_base"
    assert len(values) == len(list(UnmetReason))
    assert {"not_done", "not_landed", "not_on_base"} <= values


# --- AC2: the reason reaches `blocked_by` ----------------------------------------


def test_the_blocked_by_entry_carries_the_new_reason_and_the_slug_qualified_target(
    session, workspace, upstream
):
    """AC2. `ticket_state_payload.py:107-121` copies `reason` and `target` for
    every reason, so no edit is expected there — which is a claim this test
    settles by calling the function, not by reading the code."""
    from loregarden.services.tickets.ticket_state_payload import blocked_by_summaries

    _, dependent = _published(session, workspace, upstream)

    entries = blocked_by_summaries(session, dependent)

    assert [entry["external_id"] for entry in entries] == ["lor-shared-groundwork-53"]
    assert entries[0]["reason"] == "not_on_base"
    assert entries[0]["needs_landing_on"] == "lore-eden:trunk"


def test_a_published_prerequisite_is_not_in_blocked_by_at_all(session, workspace, upstream):
    """The control. Without it the test above passes for a payload that lists
    every cross-workspace prerequisite as blocking."""
    from loregarden.services.tickets.ticket_state_payload import blocked_by_summaries

    _, dependent = _published(session, workspace, upstream, on_base_sha="cafef00d")

    assert blocked_by_summaries(session, dependent) == []


# --- AC3(d): the sibling exemption is correct unchanged --------------------------


def test_the_sibling_exemption_does_not_release_an_unpublished_prerequisite(
    session, workspace, upstream, repo
):
    """`child_readiness.py:103` filters sibling entries keyed on `NOT_DONE`.

    A `NOT_ON_BASE` entry must survive it. The mutation: widening that filter
    to "any reason", which releases exactly the children this ticket holds.
    """
    from loregarden.services.child_readiness import partition_children

    parent = _ticket(session, workspace, "parent", kind=WorkItemType.MILESTONE)
    child = _ticket(session, workspace, "child", parent=parent)
    prerequisite = _ticket(
        session,
        upstream,
        "lor-shared-groundwork-53",
        state=TicketState.DONE,
        landed_sha="deadbeef",
        landed_branch="integration/lor-shared-groundwork-52",
    )
    _depends(session, child, prerequisite)

    runnable, _parked, waiting = partition_children(session, workspace, [child])

    assert runnable == []
    assert [entry.reason for held in waiting for entry in held.unmet] == [UnmetReason.NOT_ON_BASE]


# --- the parent's hold line (the `ui-design` stage's copy, verbatim) --------------


def _entry(
    reason: UnmetReason, *, external_id="lor-shared-groundwork-53", target="lore-eden:trunk"
) -> UnmetPrerequisite:
    return UnmetPrerequisite(
        Ticket(
            title=external_id,
            external_id=external_id,
            state=TicketState.DONE,
            landed_sha="deadbeef",
            landed_branch="integration/lor-shared-groundwork-52",
        ),
        reason,
        target,
    )


def test_the_hold_line_clause_says_landed_but_not_published_and_names_its_deliverer():
    """Criterion 14, verbatim. It supersedes the plan's step 3 wording."""
    from loregarden.services.hold_line import _why

    assert _why(_entry(UnmetReason.NOT_ON_BASE)) == (
        "done, landed on integration/lor-shared-groundwork-52, "
        "not published to lore-eden:trunk; its tree's publish is what delivers it"
    )


def test_the_not_published_clause_names_no_remedy_command_and_no_cadence():
    """Two traps in one clause.

    `loregarden_land_ticket` does not publish to the base, and this hold is
    cleared by the publish sweep (`unpublished_trees`, a registered invariant
    with an automatic repair), so no remedy rides along — `_why`'s own
    docstring makes self-clearing the test for that. And "hourly" would
    hardcode `RETRY_AFTER_SECONDS` in a string no test pins to the constant.
    """
    from loregarden.services.hold_line import _why

    clause = _why(_entry(UnmetReason.NOT_ON_BASE))

    assert "loregarden_land_ticket" not in clause
    assert "hourly" not in clause
    assert "hour" not in clause
    assert "land it:" not in clause


def test_the_not_published_clause_is_not_the_not_landed_one():
    """The two holds have different remedies, so they read differently. The
    mutation: `reason in (NOT_LANDED, NOT_ON_BASE)` sharing one branch, which
    prints the landing remedy on a hold no command clears."""
    from loregarden.services.hold_line import _why

    assert _why(_entry(UnmetReason.NOT_ON_BASE)) != _why(_entry(UnmetReason.NOT_LANDED))
    assert ", not landed on " not in _why(_entry(UnmetReason.NOT_ON_BASE))


def test_a_plain_not_done_prerequisite_still_reads_as_its_state():
    from loregarden.services.hold_line import _why

    assert _why(_entry(UnmetReason.NOT_DONE)) == "done"


def test_not_on_base_ranks_between_not_landed_and_not_done():
    """Criterion 14's rank, which supersedes the plan's "with NOT_DONE".

    Less actionable than a landing one command clears, further along than a
    prerequisite nobody has started. A two-valued key cannot express that, so
    the mutation this kills is leaving `_sort_key` as `0 if NOT_LANDED else 1`.
    """
    from loregarden.services.hold_line import _sort_key

    ranks = {
        reason: _sort_key(_entry(reason, external_id="same"), {})[0]
        for reason in (UnmetReason.NOT_LANDED, UnmetReason.NOT_ON_BASE, UnmetReason.NOT_DONE)
    }

    assert ranks[UnmetReason.NOT_LANDED] < ranks[UnmetReason.NOT_ON_BASE]
    assert ranks[UnmetReason.NOT_ON_BASE] < ranks[UnmetReason.NOT_DONE]


def test_the_rendered_hold_line_carries_the_not_published_clause_intact(session, workspace):
    """The clause survives composition: it is longer than the not-landed one
    (121 characters at live values against 110), and the composer's budget is
    what decides whether a prerequisite is named at all."""
    from loregarden.services.hold_line import HeldChild, render_hold_line
    from tests.hold_line_helpers import assert_plain_single_line, parse_hold_line

    child = _ticket(session, workspace, "lg-hive-office-2781", kind=WorkItemType.TASK)
    upstream_ws = _workspace(session, "blobert", Path("/nowhere"))
    prerequisite = _ticket(
        session,
        upstream_ws,
        "blob-sprite-studio-186",
        state=TicketState.DONE,
        landed_sha="2df4b102a147885fff7acaa257c77e57813bd283",
        landed_branch="integration/blob-sprite-studio-178",
    )
    held = [
        HeldChild(
            ticket=child,
            unmet=[UnmetPrerequisite(prerequisite, UnmetReason.NOT_ON_BASE, "blobert:main")],
        )
    ]

    message = render_hold_line(session, held)

    assert_plain_single_line(message)
    parsed = parse_hold_line(message)
    assert [p.key for p in parsed.children[0].prerequisites] == ["blobert:blob-sprite-studio-186"]
    assert parsed.children[0].prerequisites[0].why == (
        "done, landed on integration/blob-sprite-studio-178, "
        "not published to blobert:main; its tree's publish is what delivers it"
    )


# --- AC3(b): the history rail and the override record ----------------------------


def test_describe_unmet_does_not_call_an_unpublished_prerequisite_merely_done():
    """ "Held because it is done" is wrong on the history rail and in the
    `override_prerequisites` decision record. Without its own branch,
    `describe_unmet` falls through to "<id> (done)"."""
    from loregarden.services.dependency_hold import describe_unmet

    described = describe_unmet(_entry(UnmetReason.NOT_ON_BASE))

    assert described != "lor-shared-groundwork-53 (done)"
    assert "lor-shared-groundwork-53" in described
    assert "landed" in described
    assert "not published" in described
    assert "lore-eden:trunk" in described


def test_describe_unmet_keeps_its_own_clause_for_a_prerequisite_that_never_landed():
    """The control: widening the existing `not_landed` branch to cover both
    reasons passes the test above and tells the operator to land work that is
    already landed."""
    from loregarden.services.dependency_hold import describe_unmet

    assert describe_unmet(_entry(UnmetReason.NOT_LANDED, target="integration/x")) == (
        "lor-shared-groundwork-53 (done, not landed on integration/x)"
    )


def test_the_recorded_hold_says_why_rather_than_that_it_is_done(session, workspace, upstream):
    """Driven through the real `refuse_held_dispatch`, not a hand-built entry:
    the reason text an operator reads comes off the history rail, and a test
    that composes it directly never proves the dispatch path reaches it.
    """
    from loregarden.services.dependency_hold import DependencyHold, refuse_held_dispatch

    _, dependent = _published(session, workspace, upstream)

    with pytest.raises(DependencyHold) as raised:
        refuse_held_dispatch(session, dependent, stage_key="triage")

    message = str(raised.value)
    assert "lor-shared-groundwork-53" in message
    assert "not published" in message
    assert "(done)" not in message


def test_starting_past_it_records_the_reason_the_operator_was_shown(session, workspace, upstream):
    """`override_prerequisites` is the decision record for "Start anyway"."""
    from loregarden.services.dependency_hold import override_prerequisites

    _, dependent = _published(session, workspace, upstream)

    overridden = override_prerequisites(session, dependent, stage_key="triage", actor="operator")

    assert [entry.reason for entry in overridden] == [UnmetReason.NOT_ON_BASE]
    assert [entry.target for entry in overridden] == ["lore-eden:trunk"]


# --- security review (run_ab7aab): the publish target must ask no foreign repository ---


def _recording_run_git(monkeypatch) -> list[Path]:
    """Record every repository `base_branch`'s default-branch detection asks git about."""
    from loregarden.services import repo_default_branch

    # `default_branch` reuses an answer for CACHE_SECONDS per repository, so a
    # warm entry from an earlier test would make this check examine nothing.
    repo_default_branch._cache.clear()
    seen: list[Path] = []
    real = repo_default_branch.run_git

    def recording(args, **kwargs):
        seen.append(Path(kwargs.get("cwd", ".")))
        return real(args, **kwargs)

    monkeypatch.setattr(repo_default_branch, "run_git", recording)
    return seen


def test_naming_the_publish_target_runs_no_git_in_the_foreign_repository(
    session, workspace, upstream, monkeypatch
):
    """The bound the spec says may not be traded away: no git subprocess on this path.

    `blocked_by_summaries` runs on every `loregarden_get_ticket` poll, and
    `_publish_targets` reaches `base_branch(foreign_workspace)`, which falls
    through to `default_branch(resolve_workspace_root(foreign_workspace))`
    whenever the profile does not set `git.base_branch` — which no
    `agent_context/orchestration/*.yaml` in this tree does. So every foreign
    workspace's own checkout is shelled into to name the target.
    """
    _, dependent = _published(session, workspace, upstream)
    seen = _recording_run_git(monkeypatch)

    entries = _entries(session, dependent, workspace)

    assert [reason for _, reason, _ in entries] == [UnmetReason.NOT_ON_BASE]
    assert seen == [], f"git was run in {seen} to name the publish target"


def test_a_foreign_workspace_with_no_repo_path_is_not_asked_through_loregardens_own_checkout(
    session, workspace, monkeypatch
):
    """The wrong-repository face of the same call.

    `resolve_workspace_root_with_reason`'s EMPTY_REPO_PATH rung maps a blank
    `repo_path` onto loregarden's own checkout (two *active* workspaces, `ws`
    and `other-tenant`, are recorded that way). Reaching `base_branch` for such
    a prerequisite therefore runs git in loregarden's own repository and reports
    *its* default branch as that workspace's publish target — the wrong-repo
    answer the plan chose `on_base_sha` over git ancestry to avoid, and which
    `unmet_prerequisites_for_start`'s own comment says this path does not do.
    """
    from loregarden.config import settings

    ghost = Workspace(slug="other-tenant", name="other-tenant", repo_path="")
    session.add(ghost)
    session.commit()
    session.refresh(ghost)
    prerequisite = _ticket(
        session,
        ghost,
        "oth-ghost-work-1",
        state=TicketState.DONE,
        landed_sha="deadbeef",
        landed_branch="integration/oth-ghost-work-0",
    )
    dependent = _ticket(session, workspace, "tin-slice-card-16")
    _depends(session, dependent, prerequisite)
    seen = _recording_run_git(monkeypatch)

    ((_, reason, target),) = _entries(session, dependent, workspace)

    assert reason is UnmetReason.NOT_ON_BASE
    own = settings.repo_root.resolve()
    assert own not in [path.resolve() for path in seen], (
        f"git was run in loregarden's own checkout ({own}) to answer for workspace "
        f"'other-tenant', whose repo_path is empty; it reported target {target!r}"
    )
