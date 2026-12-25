"""A done bug's fix-coverage references keep resolving, and the change that breaks one is refused.

lg-carry-product-3506. A reference is proved exactly once — at its own ticket's
landing — and never again, so a later change that renames, moves, deletes, skips
or de-registers what it names leaves a done ticket's record pointing at nothing.

Two halves, and they share one resolver:

* the landing that BREAKS a reference is refused, by the same
  `pr_fix_coverage_check` the owning ticket's own record went through, naming
  the owning ticket, the field and the unresolvable value (criterion 1);
* a reference broken by a route other than a landing is reported by the
  `fix_coverage_pointers_resolve` invariant (criterion 10).

The conformance test below is ONE test over the breaking routes, not one test
per route: the resolver asks `pr_fix_coverage_check.problems()` rather than
pattern-matching a known breakage, so a route nobody listed fails it too.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import GateOutcome, TicketState, WorkItemType
from loregarden.services.land_verification import land_verifier
from sqlmodel import Session
from tests.stale_pointer_helpers import (
    JEST_FILE,
    JEST_NAME,
    PY_TEST_FILE,
    PY_TEST_NAME,
    REGISTERED_INVARIANT,
    REGISTRY,
    delete_path,
    delete_the_test,
    deregister_the_invariant,
    done_bug_with_record,
    landing_candidate,
    make_repo_with_check,
    make_workspace,
    move_the_file,
    rename_in_place,
    rename_the_invariant,
    rename_the_jest_test,
    skip_the_jest_test,
    touch_something_unrelated,
    write_test_file,
)

SLOW = (
    "it drives a real landing — a detached worktree cut at the candidate, the tree's "
    "environments prepared in it and the real pr_fix_coverage_check run over the "
    "assembled body; a faster version would have to replace the very path the "
    "criterion is about"
)

PY_REF = f"{PY_TEST_FILE}::{PY_TEST_NAME}"
JEST_REF = f'{JEST_FILE}::"{JEST_NAME}"'


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(scope="module", autouse=True)
def _warm_the_template(tmp_path_factory):
    """Build the repository template once for this module, off the per-test clock.

    `from_template` builds on first use, and that build lands on whichever test
    runs first — about a second of setup charged to one arbitrary test. Module
    scope is not counted against the per-test ceiling, which is what it is for.
    """
    make_repo_with_check(tmp_path_factory.mktemp("warm"))


@pytest.fixture(autouse=True)
def _reserve_without_dispatching(monkeypatch):
    """Reserve the repair orchestration without running it on this thread.

    The same patch `test_publish_refusal.py` and `test_driverless_orchestrations.py`
    make, and for the same reason: under the autouse `LOREGARDEN_SYNC_ORCHESTRATION`
    (`conftest.py:328`) `serve_stranded_resolver` dispatches the pinned repair agent
    inline, before the landing has returned, so `next_agent` reads "" because the
    dispatch already consumed the pin. In production the hand-off is a background
    thread and the pin is armed when the landing returns, which is the moment a
    test of the routing reads. The reservation itself is NOT patched.
    """
    from loregarden.services import stranded_resolver_pins

    monkeypatch.setattr(stranded_resolver_pins, "schedule_interrupted_resumes", lambda _r: None)


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo_with_check(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "stale-pointers")


# ---- criterion 1: the landing that breaks a reference is refused -----------

#: (route id, the edit a candidate makes, the field it breaks, the reference it
#: breaks). Four of these are the census rows in artifact
#: 2c89b8b9-e190-4b50-bab9-d9e78daa7ca8; the other three are the routes the
#: census has no live instance of, so no route is covered only by accident.
ROUTES = [
    pytest.param(rename_in_place, "Prevention", PY_REF, PY_REF, id="prevention-renamed-in-place"),
    pytest.param(move_the_file, "Prevention", PY_REF, PY_REF, id="prevention-file-moved"),
    pytest.param(delete_the_test, "Prevention", PY_REF, PY_REF, id="prevention-deleted"),
    pytest.param(rename_the_jest_test, "Prevention", JEST_REF, JEST_REF, id="jest-renamed"),
    pytest.param(skip_the_jest_test, "Prevention", JEST_REF, JEST_REF, id="jest-skipped"),
    pytest.param(
        deregister_the_invariant,
        "Re-entry",
        f"`{REGISTERED_INVARIANT}`",
        REGISTERED_INVARIANT,
        id="reentry-deregistered",
    ),
    pytest.param(
        rename_the_invariant,
        "Re-entry",
        f"`{REGISTERED_INVARIANT}`",
        REGISTERED_INVARIANT,
        id="reentry-renamed",
    ),
]


@pytest.mark.slow(reason=SLOW)
@pytest.mark.parametrize(("edit", "field", "recorded", "named"), ROUTES)
def test_a_candidate_breaking_any_done_records_pointer_is_refused(
    session, workspace, repo, edit, field, recorded, named
):
    """Criterion 1, over every breaking route the class has.

    This ticket's own Prevention pointer names this test. The landing is made by
    a DIFFERENT ticket, which is not a bug and has no fix coverage of its own, so
    today the proof does not run for it at all — that is the defect: the only
    landing the record was ever proved at was its owner's.
    """
    answers = {"prevention": recorded} if field == "Prevention" else {"reentry": f"{recorded} why"}
    owner = done_bug_with_record(session, workspace, "lg-owner-1", **answers)
    breaker, candidate = landing_candidate(session, workspace, repo, "lg-breaker-1", edit)

    verdict = land_verifier(session, breaker, workspace)(candidate)

    assert not verdict.ok, f"{breaker.external_id} broke {owner.external_id}'s {field} reference"
    assert verdict.outcome is GateOutcome.FAILED
    assert verdict.agent_fixable, (
        "the record is a ticket's to correct, so a repair turn may take it"
    )
    assert owner.external_id in verdict.output, "the refusal names the ticket that owes the fix"
    assert field in verdict.output, "and the field of its record"
    assert named in verdict.output, "and the value that no longer resolves"


@pytest.mark.slow(reason=SLOW)
def test_a_candidate_touching_nothing_relevant_proves_only_its_own_block(session, workspace, repo):
    """The widened body is bounded by the candidate's own diff.

    Kills the mutation that passes criterion 1 by proving EVERY done bug's record
    at every landing: correct, and a full-repo scan per landing that whoever has
    to make the suite fast will delete.
    """
    owner = done_bug_with_record(session, workspace, "lg-owner-2", prevention=PY_REF)
    # Stale on MAIN, before the candidate's branch is cut from it: the record
    # does not resolve in the cut tree either, so a full-repo-scan implementation
    # refuses here and a diff-bounded one passes. Committed rather than left in
    # the working tree, because `landing_candidate` commits with `git add -A` and
    # would otherwise sweep the deletion into the candidate's own diff.
    delete_path(repo, PY_TEST_FILE)
    breaker, candidate = landing_candidate(
        session, workspace, repo, "lg-breaker-2", touch_something_unrelated
    )

    verdict = land_verifier(session, breaker, workspace)(candidate)

    assert verdict.ok, verdict.output
    assert owner.external_id not in verdict.output, (
        "a candidate that changes none of the files a record names proves none of it"
    )


@pytest.mark.slow(reason=SLOW)
def test_a_candidate_whose_changed_files_cannot_be_read_refuses_rather_than_shrinking_the_body(
    session, workspace, repo, monkeypatch
):
    """Criterion 1's second half, and this ticket's own inherited learning.

    A gate that examined nothing is indistinguishable from one that passed. When
    the candidate's changed-file list cannot be read, the body must not silently
    shrink to the landing ticket's own block (which, for a non-bug, is empty).
    """
    from loregarden.services.symbol_map import sources

    done_bug_with_record(session, workspace, "lg-owner-3", prevention=PY_REF)
    breaker, candidate = landing_candidate(
        session, workspace, repo, "lg-breaker-3", rename_in_place
    )
    monkeypatch.setattr(
        sources,
        "changed_paths",
        lambda *args, **kwargs: sources.ChangedPaths(
            outcome=sources.ChangedPathsOutcome.GIT_FAILED,
            changed=frozenset(),
            deleted=frozenset(),
        ),
    )

    verdict = land_verifier(session, breaker, workspace)(candidate)

    assert not verdict.ok, "an unreadable diff refuses; it does not report a pass"
    assert "could not" in verdict.detail.lower() or "could not" in verdict.output.lower(), (
        "and says the diff could not be read, rather than naming a record"
    )


@pytest.mark.slow(reason=SLOW)
def test_a_bug_whose_prevention_names_a_test_that_never_existed_is_refused_at_its_own_landing(
    session, workspace, repo
):
    """lg-work-model-2925's shape: a record that never resolved, not even at its
    own landed sha. The same detector names it; no second mechanism."""
    bug, candidate = landing_candidate(
        session,
        workspace,
        repo,
        "lg-owner-4",
        touch_something_unrelated,
        kind=WorkItemType.BUG,
        prevention=f"{PY_TEST_FILE}::test_a_name_nobody_wrote",
    )

    verdict = land_verifier(session, bug, workspace)(candidate)

    assert not verdict.ok and verdict.outcome is GateOutcome.FAILED
    assert verdict.agent_fixable
    assert "test_a_name_nobody_wrote" in verdict.output


@pytest.mark.slow(reason=SLOW)
def test_a_reentry_rename_in_a_module_the_registry_imports_is_refused(session, workspace, repo):
    """The Re-entry half of the class, as the real registry actually holds it.

    `invariant_registry.py` sits at its line cap, so most invariants are DEFINED
    in sibling modules and imported there as upper-case constants —
    `registered_invariants` reads every one of them, so a rename in any of those
    modules breaks a Re-entry reference exactly as a rename in the registry does.
    `fix_coverage_pointers._registry_was_touched` only looks for `invariant` in
    the changed file's NAME, and 35 of the ~95 modules the live registry imports
    constants from carry no such marker (`block_cause.py`,
    `stranded_resolver_pins.py`, `closed_ticket_cards.py`, ...). A candidate that
    renames an invariant in one of those is not refused, which criterion 1's
    "ANY done bug's fix-coverage reference" does not allow.
    """
    _define_the_invariant_in_a_family_module(repo)
    owner = done_bug_with_record(session, workspace, "lg-owner-family")
    breaker, candidate = landing_candidate(
        session, workspace, repo, "lg-breaker-family", _rename_in_the_family_module
    )

    verdict = land_verifier(session, breaker, workspace)(candidate)

    assert not verdict.ok, f"{breaker.external_id} broke {owner.external_id}'s Re-entry reference"
    assert verdict.outcome is GateOutcome.FAILED
    assert owner.external_id in verdict.output, "the refusal names the ticket that owes the fix"
    assert REGISTERED_INVARIANT in verdict.output, "and the invariant that no longer resolves"


#: A module whose name carries no `invariant` marker, mirroring the live
#: `loregarden.services.block_cause` the registry imports `BLOCK_CAUSE` from.
FAMILY_MODULE = "server/loregarden/services/block_cause.py"


def _write_module(repo, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _define_the_invariant_in_a_family_module(repo) -> None:
    """Move the seeded invariant out of the registry and import it back, as main does."""
    from tests.worktree_helpers import git

    _write_module(repo, FAMILY_MODULE, f'WIDGETS = Invariant(name="{REGISTERED_INVARIANT}")\n')
    _write_module(repo, REGISTRY, "from loregarden.services.block_cause import WIDGETS\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "define the invariant in a family module")
    git(repo, "push", "-q", "origin", "main")


def _rename_in_the_family_module(repo) -> None:
    _write_module(repo, FAMILY_MODULE, 'WIDGETS = Invariant(name="every_widget_settles_once")\n')


# ---- the resolver's scope -------------------------------------------------


def test_the_resolver_names_only_done_bugs_in_the_workspace_being_verified(
    session, workspace, repo
):
    """The out-of-scope list, as one assertion.

    12 of the 17 repo-wide non-resolving records are mid-flight records whose
    Prevention names a test the implement stage has not written yet; reading them
    as staleness would make the detector's first run report 17 names, 12 of them
    false.
    """
    from loregarden.services.fix_coverage_pointers import records_naming

    done = done_bug_with_record(session, workspace, "lg-scope-done", prevention=PY_REF)
    done_bug_with_record(
        session, workspace, "lg-scope-flight", prevention=PY_REF, state=TicketState.IN_PROGRESS
    )
    done_bug_with_record(
        session, workspace, "lg-scope-blocked", prevention=PY_REF, state=TicketState.BLOCKED
    )
    done_bug_with_record(
        session, workspace, "lg-scope-feature", prevention=PY_REF, kind=WorkItemType.FEATURE
    )
    other = make_workspace(session, repo, "another-workspace")
    done_bug_with_record(session, other, "lor-scope-elsewhere", prevention=PY_REF)

    named = records_naming(session, workspace, {PY_TEST_FILE}, root=repo)

    assert [record.external_id for record in named] == [done.external_id]
    assert named[0].field == "Prevention" and named[0].value == PY_REF


def test_the_resolver_tells_no_affected_records_apart_from_a_record_it_could_not_read(
    session, workspace, repo
):
    """Both answers are empty lists if you do not keep them apart, and the second
    one must refuse a landing rather than pass it."""
    from loregarden.services.fix_coverage_pointers import RecordUnreadable, records_naming

    bug = done_bug_with_record(session, workspace, "lg-scope-broken", prevention=PY_REF)
    unrelated = {"server/loregarden/services/unrelated.py"}
    assert records_naming(session, workspace, unrelated, root=repo) == []

    _corrupt_the_record(session, bug)

    with pytest.raises(RecordUnreadable):
        records_naming(session, workspace, {PY_TEST_FILE}, root=repo)


def _corrupt_the_record(session, ticket) -> None:
    from loregarden.models.domain import Artifact, ArtifactKind
    from sqlmodel import col, select

    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.FIX_COVERAGE)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    row.content_json = '{"prevention": "no test here"}'
    session.add(row)
    session.commit()


def test_the_resolver_never_decides_whether_a_reference_resolves(session, workspace, repo):
    """Exactly ONE answer to "does this pointer resolve" exists, and it is
    `pr_fix_coverage_check`. A resolver that also judges is a second authority
    that will drift from the check, which is the drift lg-carry-product-1384
    removed for the shape rules."""
    import inspect

    from loregarden.services import fix_coverage_pointers

    source = inspect.getsource(fix_coverage_pointers)
    for judging in ("is_file", "exists(", "def\\s", "_test_exists", "ast.parse"):
        assert judging not in source, (
            f"{judging!r} in fix_coverage_pointers: whether a reference resolves is "
            "pr_fix_coverage_check's answer alone"
        )


# ---- criterion 10: the invariant ------------------------------------------


def test_fix_coverage_pointers_resolve_is_registered_and_scheduled_exactly_once():
    """An invariant is TWO edits. Registered in one and not the other, it either
    never runs or runs twice, and `test_every_invariant_is_scheduled_exactly_once`
    only catches one of those directions."""
    from loregarden.services.invariant_registry import INVARIANTS
    from loregarden.services.reconciliation import PERIODIC_STEPS

    registered = [i for i in INVARIANTS if i.name == "fix_coverage_pointers_resolve"]
    scheduled = [s for s in PERIODIC_STEPS if s.name == "fix_coverage_pointers_resolve"]

    assert len(registered) == 1, "registered in invariant_registry.INVARIANTS"
    assert len(scheduled) == 1, "and scheduled in reconciliation.PERIODIC_STEPS"


def test_the_invariant_names_every_stale_reference_and_nothing_else(
    session, workspace, repo, tmp_path
):
    """Criterion 10, as the census shapes it: several records, several fields,
    several routes, all at once — and no record on another workspace's ticket or
    on a ticket that is not done.

    The census found 5 stale records carrying 7 broken references, spanning four
    routes. A detector that reports one of them per run, that reports the
    mid-flight records too, or that judges another workspace's record against
    this checkout's root, fails this.
    """
    from loregarden.services.invariant_registry import INVARIANTS

    write_test_file(repo, "server/tests/test_alpha.py", "test_alpha")
    write_test_file(repo, "server/tests/test_beta.py", "test_beta")
    two_broken = done_bug_with_record(
        session,
        workspace,
        "lg-census-1",
        prevention="server/tests/test_alpha.py::test_alpha",
        reentry=f"`{REGISTERED_INVARIANT}` catches a widget written outside settle",
    )
    broken_jest = done_bug_with_record(session, workspace, "lg-census-2", prevention=JEST_REF)
    resolves = done_bug_with_record(
        session,
        workspace,
        "lg-census-ok",
        prevention="server/tests/test_beta.py::test_beta",
        reentry="no detector: the state cannot recur once the writer is the only one",
    )
    mid_flight = done_bug_with_record(
        session,
        workspace,
        "lg-census-flight",
        prevention="server/tests/test_alpha.py::test_alpha",
        state=TicketState.IN_PROGRESS,
    )
    elsewhere = done_bug_with_record(
        session,
        make_workspace(session, make_repo_with_check(tmp_path / "other"), "census-other"),
        "lor-census-elsewhere",
        prevention=f"{PY_TEST_FILE}::{PY_TEST_NAME}",
    )
    # Three references broken by three routes, in THIS workspace's checkout only.
    delete_path(repo, "server/tests/test_alpha.py")
    rename_the_jest_test(repo)
    deregister_the_invariant(repo)

    invariant = next(i for i in INVARIANTS if i.name == "fix_coverage_pointers_resolve")
    violations = invariant.detect(session)

    reported = {violation.ticket_id for violation in violations}
    assert reported == {two_broken.id, broken_jest.id}, (
        "every stale record, and only the stale ones"
    )
    detail = " ".join(violation.detail for violation in violations)
    assert "server/tests/test_alpha.py::test_alpha" in detail, "the deleted pytest reference"
    assert REGISTERED_INVARIANT in detail, "the de-registered invariant, on the same record"
    assert JEST_NAME in detail, "and the renamed jest reference"
    for absent, why in (
        (resolves, "its references still resolve"),
        (mid_flight, "a record on a ticket that is not done is mid-flight state"),
        (elsewhere, "another workspace resolves against another checkout root"),
    ):
        assert absent.external_id not in detail, why


def test_the_invariant_reports_a_done_non_bug_ticket_that_carries_a_record(
    session, workspace, repo
):
    """The census row the resolver's `WorkItemType.BUG` filter drops.

    lg-work-model-2925 is DONE, carries a fix-coverage record, and its Prevention
    reference (`server/tests/test_conceptual_transitions.py::
    test_clearing_is_refused_when_the_referenced_ticket_is_unrelated`) resolves
    nowhere in the checkout — the census in artifact
    2c89b8b9-e190-4b50-bab9-d9e78daa7ca8 names it as one of its five stale
    records. Its `work_item_type` is FEATURE, so `fix_coverage_pointers.done_bugs`
    never looks at it and the invariant reports four of the census's five.
    `pr_fix_coverage_check` keys on the PR being a `fix:` PR, not on the ticket's
    type, so a record exists here to go stale.
    """
    from loregarden.models.domain import WorkItemType as Kind
    from loregarden.services.invariant_registry import INVARIANTS
    from tests.stale_pointer_helpers import park_at_terminal_stage, record_coverage
    from tests.worktree_helpers import make_tree_ticket

    write_test_file(repo, "server/tests/test_gamma.py", "test_gamma")
    feature = make_tree_ticket(session, workspace, "lg-census-feature", kind=Kind.FEATURE)
    record_coverage(session, feature, prevention="server/tests/test_gamma.py::test_gamma")
    park_at_terminal_stage(session, feature)
    delete_path(repo, "server/tests/test_gamma.py")

    invariant = next(i for i in INVARIANTS if i.name == "fix_coverage_pointers_resolve")
    detail = " ".join(violation.detail for violation in invariant.detect(session))

    assert "server/tests/test_gamma.py::test_gamma" in detail, (
        "a done ticket that carries a record has that record's references judged, "
        "whatever its work_item_type"
    )


# ---- criterion 3: the LANDING half of the routing -------------------------


@pytest.mark.slow(reason=SLOW)
def test_a_landing_refused_on_another_tickets_record_arms_a_turn_on_that_ticket(
    session, workspace, repo
):
    """Criterion 3 on the landing route, which has no `arm_record_turns` call.

    Criterion 3 says "a landing OR publish refused on a done ticket's stale
    record arms a repair turn on THAT ticket's own parked stage". The publish
    half does. The landing half arms `_offer_landing_repair` on the ticket that
    BROKE the reference, and the ticket that owes the correction is never
    reopened, never armed and never told — while "re-pointing another ticket's
    record" is what this ticket's own scope rules out, so the turn that was
    armed cannot be taken by anyone. The landing then wedges: every retry is
    refused by the same record until the turns are spent.
    """
    import json

    from loregarden.agents.registry import REPAIR_AGENT_ID
    from loregarden.models.domain import Ticket
    from loregarden.services.landing import land_before_done
    from loregarden.services.target_branch import resolve_target_branch
    from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
    from tests.stale_pointer_helpers import PASSING_SUITE, _commit_edit
    from tests.worktree_helpers import at_terminal_stage, git, make_tree_ticket

    owner = done_bug_with_record(session, workspace, "lg-owner-9", prevention=PY_REF)
    root = make_tree_ticket(
        session,
        workspace,
        "lg-tree-9",
        kind=WorkItemType.MILESTONE,
        git_automation_json=json.dumps({"land_verify_commands": [PASSING_SUITE]}),
    )
    breaker = make_tree_ticket(
        session,
        workspace,
        "lg-breaker-9",
        parent=root,
        git_automation_json=json.dumps({"land_verify_commands": [PASSING_SUITE]}),
    )
    target = resolve_target_branch(session, breaker, workspace, repo_root=repo)
    git(repo, "branch", breaker.branch, target)
    _commit_edit(repo, breaker.branch, rename_in_place)
    at_terminal_stage(session, breaker)
    session.refresh(breaker)
    instance = workflow_instance_for(session, breaker.id)
    _, stages = resolve_ticket_stages(session, breaker)
    assert instance is not None and stages and breaker.workflow_stage_key

    landed = land_before_done(
        session, breaker, instance, stages, stage_key=breaker.workflow_stage_key
    )

    assert not landed, "the landing is refused by lg-owner-9's stale Prevention pointer"
    session.expire_all()
    assert session.get(Ticket, owner.id).next_agent == REPAIR_AGENT_ID, (
        "the ticket that owes the stale record gets the turn, not the one that broke it"
    )
