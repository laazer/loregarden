"""A tree publish refused by a done ticket's stale fix-coverage record stands, and routes.

lg-carry-product-3506, criteria 2, 3, 7 and 8. The landing path already has all
of this: `landing_refused` keys a standing refusal on (tips, inputs_digest), and
`landing._offer_landing_repair` arms a repair turn on exactly the stage a ticket
is parked on. The publish path has neither, so on 2026-12-24
`integration/lg-carry-product-817` cut seven candidates in fourteen hours, every
one refused on the same stale pointer, and filed ten cards nobody could act on.

Every test here drives the real publish. `squash_onto` is wrapped rather than
replaced, because "did it cut?" is the one question these criteria turn on and
nothing else in the outcome answers it: the cut's sha depends on the committer
timestamp, so two cuts taken inside the same second are the same sha and a
sha-counting assertion would be blind.
"""

from __future__ import annotations

import json
import re
from unittest import mock

import pytest
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestrationRun,
    QueuedRun,
    StageStatus,
    Ticket,
    WorkItemType,
)
from loregarden.services import land_verification, landing_holds
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services.capacity.host_pressure import HostReading
from loregarden.services.git import git_automation
from loregarden.services.tree_publish_scheduler import publish_and_settle
from sqlmodel import Session, select
from tests.stale_pointer_helpers import (
    PY_TEST_FILE,
    PY_TEST_NAME,
    make_repo_with_check,
    make_workspace,
    park_at_terminal_stage,
    record_coverage,
    tree_with_a_done_bug,
    write_test_file,
)
from tests.tree_publish_helpers import clear_process_state, fake_gh
from tests.worktree_helpers import git, make_tree_ticket

SLOW = (
    "it drives the real publish — a cut from the base, a prepared tree and the real "
    "pr_fix_coverage_check — two or three times over; a faster version would have to "
    "replace the very path the criterion is about"
)

PY_REF = f"{PY_TEST_FILE}::{PY_TEST_NAME}"

#: The reading cut 98586a06910a was taken at, 2026-12-24 14:20.
SATURATED = HostReading(memory_available_pct=60.0, load_per_cpu=16.3, cpu_busy_fraction=1.0)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(scope="module", autouse=True)
def _warm_the_template(tmp_path_factory):
    make_repo_with_check(tmp_path_factory.mktemp("warm"))


@pytest.fixture(autouse=True)
def _clean_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(autouse=True)
def _reserve_without_dispatching(monkeypatch):
    """Reserve the repair orchestration without running it on this thread.

    Patched rather than left to the autouse `LOREGARDEN_SYNC_ORCHESTRATION`
    (`conftest.py:328`), as `test_driverless_orchestrations.py` is: under that
    switch `serve_stranded_resolver` dispatches the pinned repair agent inline,
    before the publish has even returned, so `next_agent` reads "" (the dispatch
    consumed the pin) and the dispatched agent re-enters `publish_and_settle`
    against the claim this publish still holds. In production the hand-off is a
    background thread and the pin is armed when the publish returns, which is the
    moment these tests read.

    The reservation itself is NOT patched: the `OrchestrationRun`/`QueuedRun` row
    is what `test_the_armed_turn_is_taken_up_rather_than_left_standing` asserts.
    """
    from loregarden.services import stranded_resolver_pins

    monkeypatch.setattr(stranded_resolver_pins, "schedule_interrupted_resumes", lambda _r: None)


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo_with_check(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-refusal")


@pytest.fixture(name="stale")
def stale_fixture(session, workspace, repo):
    """A tree whose landed, done bug child's Prevention reference has gone stale.

    Built in a fixture, not a test body: a broken fixture must be an ERROR, never
    a refusal that happens to look like the defect.
    """
    tree = tree_with_a_done_bug(session, workspace, repo, prevention=PY_REF)
    _break_the_reference(repo)
    return tree


def _break_the_reference(repo) -> None:
    """Main renames the test the record names — PR #1561's shape, nine days on."""
    (repo / PY_TEST_FILE).write_text("def test_every_widget_writer_settles_once():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rename the widget guard")
    git(repo, "push", "-q", "origin", "main")


@pytest.fixture(name="turns_spent")
def turns_spent_fixture(monkeypatch):
    """The root's own repair turns are used up, so a refusal reaches its card at once."""
    monkeypatch.setattr(landing_holds, "person_needed", lambda *_a, **_k: "the turns are spent")


def _publish(session, root, workspace):
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        return publish_and_settle(session, root, workspace)


def _cards(session, root) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
            )
        ).all()
    )


# ---- criterion 2: the refusal stands until an input moves ------------------


@pytest.mark.slow(reason=SLOW)
def test_a_refusal_stands_across_a_second_read_and_clears_once_the_record_is_corrected(
    session, stale
):
    """Criterion 2, all three reads.

    Pass 1 cuts and is refused. Pass 2 must cut NOTHING: the refusal's (tips,
    inputs_digest) have not moved, and a failing check does not change its mind.
    Pass 3, after the record is corrected, must cut again — a refusal keyed on
    something that does not move when the record is corrected freezes the tree
    permanently, which is the state this ticket exists to end.
    """
    with mock.patch.object(
        publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
    ) as cut:
        first = _publish(session, stale.root, stale.workspace)
        assert not first.ok, "the stale record refuses the publish"
        assert cut.call_count == 1

        second = _publish(session, stale.root, stale.workspace)
        assert not second.ok, "it is still refused"
        assert cut.call_count == 1, (
            "nothing moved, so no second candidate is cut and no second suite is run"
        )

        record_coverage(session, stale.bug, prevention=f"{PY_TEST_FILE}::test_a_name_that_is_there")
        write_test_file(stale.repo, PY_TEST_FILE, "test_a_name_that_is_there")
        git(stale.repo, "push", "-q", "origin", "main")

        third = _publish(session, stale.root, stale.workspace)
        assert cut.call_count == 2, "correcting the record is a different landing; it earns a cut"
        assert third.ok, third.detail


@pytest.mark.slow(reason=SLOW)
def test_correcting_a_childs_record_clears_the_trees_refusal(session, stale):
    """The digest is taken over the ASSEMBLED tree_fix_section body.

    Kills the mutation that digests the ROOT's own fix-coverage record: the root
    is a milestone and has none, so every child's correction would leave the
    digest unmoved and the tree frozen — lg-carry-product-831's shape, which
    `land_verify_inputs` exists because of.
    """
    assert not _publish(session, stale.root, stale.workspace).ok

    with mock.patch.object(
        publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
    ) as cut:
        # Non-vacuous on purpose: without this read the test passes against an
        # implementation with no standing refusal at all, where "it cut again
        # after the correction" is true because it never stopped cutting.
        assert not _publish(session, stale.root, stale.workspace).ok
        assert cut.call_count == 0, "the refusal stands over the child's record"

        record_coverage(session, stale.bug, prevention=f"{PY_TEST_FILE}::test_a_name_that_is_there")
        write_test_file(stale.repo, PY_TEST_FILE, "test_a_name_that_is_there")
        git(stale.repo, "push", "-q", "origin", "main")

        assert _publish(session, stale.root, stale.workspace).ok
        assert cut.call_count == 1, "the correction moved an input the digest covers"


# ---- criterion 3: the turn is armed on the owning ticket -------------------


@pytest.mark.slow(reason=SLOW)
def test_the_repair_turn_is_armed_on_the_owning_ticket_not_the_tree_root(session, stale):
    """Criterion 3. The publish is on the root; the broken record is the child's,
    and the child is the only ticket that can correct it."""
    _publish(session, stale.root, stale.workspace)

    session.expire_all()
    bug = session.get(Ticket, stale.bug.id)
    root = session.get(Ticket, stale.root.id)

    assert bug.next_agent == REPAIR_AGENT_ID, "the turn is armed where the record lives"
    assert bug.workflow_stage_status is StageStatus.PENDING
    assert root.next_agent != REPAIR_AGENT_ID, "and not on the root, which owns no record here"
    assert PY_REF in _brief(session, bug), "the turn is told which reference it has to correct"


@pytest.mark.slow(reason=SLOW)
def test_a_ticket_with_two_stale_fields_has_its_turn_name_both(session, workspace, repo):
    """Criterion 8's "every named record still gets its own repair turn" read at
    the granularity the census names: lg-carry-product-2759 carries two stale
    records on ONE ticket (Re-entry and Prevention). `arm_record_turns` dedupes
    `refusal.named` by `external_id` before arming, so a ticket with two broken
    fields gets one turn whose brief is built from whichever record
    `next(...)` happens to find first — here the Prevention one, because
    "Prevention" sorts before "Re-entry". The owner is never told its Re-entry
    pointer is stale too."""
    from tests.stale_pointer_helpers import REGISTERED_INVARIANT, deregister_the_invariant

    tree = tree_with_a_done_bug(session, workspace, repo, prevention=PY_REF)
    _break_the_reference(repo)
    deregister_the_invariant(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "deregister the invariant too")
    git(repo, "push", "-q", "origin", "main")

    _publish(session, tree.root, tree.workspace)

    session.expire_all()
    bug = session.get(Ticket, tree.bug.id)
    assert bug.next_agent == REPAIR_AGENT_ID, "a turn is armed on the one ticket owing both"
    brief = _brief(session, bug)
    assert PY_REF in brief, "told about the stale Prevention pointer"
    assert REGISTERED_INVARIANT in brief, "and the stale Re-entry pointer too"


def _brief(session, ticket) -> str:
    from loregarden.models.domain import Artifact, ArtifactKind

    rows = session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.CONTEXT
        )
    ).all()
    return " ".join(row.content_json or "" for row in rows)


@pytest.mark.slow(reason=SLOW)
def test_the_armed_turn_is_taken_up_rather_than_left_standing(session, stale):
    """Criterion 3's second half, and spec assumption A5, which is UNVERIFIED.

    A turn armed on a stage only an orchestration's loop consumes is a dead
    guard. `stranded_resolver_pins.stranded_resolver_tickets` excludes
    `SETTLED_TICKET_STATES`, and a done ticket is settled, so the periodic sweep
    will NEVER serve this pin: the refusal arm has to start (or queue) the
    orchestration itself.
    """
    _publish(session, stale.root, stale.workspace)

    session.expire_all()
    runs = session.exec(
        select(OrchestrationRun).where(OrchestrationRun.ticket_id == stale.bug.id)
    ).all()
    queued = session.exec(select(QueuedRun).where(QueuedRun.ticket_id == stale.bug.id)).all()

    assert runs or queued, (
        "an armed repair turn on a done ticket is consumed by nothing unless the refusal "
        "starts or queues an orchestration for it"
    )


@pytest.mark.slow(reason=SLOW)
@pytest.mark.usefixtures("turns_spent")
def test_the_turns_are_bounded_by_max_conflict_resolve_attempts(session, stale):
    """The bound `_offer_landing_repair` is under. Without it a refusal that
    cannot be fixed re-arms the same stage forever, which is the loop this
    ticket is about wearing the fix's hat."""
    _set_attempts(session, stale.root, 1)
    _publish(session, stale.root, stale.workspace)
    session.expire_all()
    assert session.get(Ticket, stale.bug.id).next_agent == REPAIR_AGENT_ID, (
        "one attempt granted, one turn armed — without this the zero case passes vacuously"
    )

    _spend_the_turn(session, stale.bug)
    _set_attempts(session, stale.root, 1)
    _publish(session, stale.root, stale.workspace)

    session.expire_all()
    bug = session.get(Ticket, stale.bug.id)
    assert bug.next_agent != REPAIR_AGENT_ID, "a spent budget blocks for a person, it does not arm"
    assert _cards(session, stale.root), "and the card still says whose record is wrong"


def _set_attempts(session, root, attempts: int) -> None:
    root.git_automation_json = json.dumps(
        {**json.loads(root.git_automation_json), "max_conflict_resolve_attempts": attempts}
    )
    root.next_agent = ""
    session.add(root)
    session.commit()


def _spend_the_turn(session, bug) -> None:
    """Record the repair run the armed turn would have produced.

    `repair_turns_spent` counts the repair agent's runs on the stage, so a test
    that only re-publishes never spends anything and the bound is never reached.
    """
    from loregarden.models.domain import AgentRun

    session.add(
        AgentRun(
            run_code=f"run_spent_{bug.external_id}",
            ticket_id=bug.id,
            workspace_id=bug.workspace_id,
            agent_id=REPAIR_AGENT_ID,
            stage_key=bug.workflow_stage_key,
        )
    )
    bug.next_agent = ""
    session.add(bug)
    session.commit()


# ---- criterion 7: one standing refusal, one card ---------------------------

#: D4's repeat line, with the timestamp left open.
REPEAT_LINE = re.compile(r"Refused 3 times since [^;]+; no new cut was taken\.")


@pytest.mark.slow(reason=SLOW)
@pytest.mark.usefixtures("turns_spent")
def test_three_refusals_at_unchanged_inputs_leave_one_card_with_a_count_and_one_cut(session, stale):
    """Criterion 7 / D4. Ten cards were filed for one cause on 2026-12-24, all
    byte-distinct (the cut sha and the host reading vary), so
    `report_publish_failure`'s `card.impact != impact` equality never matched.
    The dedupe is keyed on the refusal, not on the rendered text.
    """
    with mock.patch.object(
        publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
    ) as cut:
        for _ in range(3):
            assert not _publish(session, stale.root, stale.workspace).ok

    cards = _cards(session, stale.root)
    assert len(cards) == 1, f"one standing refusal files one card, not {len(cards)}"
    assert REPEAT_LINE.search(cards[0].impact), (
        f"the refreshed card counts itself; impact was {cards[0].impact!r}"
    )
    assert cut.call_count == 1, "and no second cut was taken"


# ---- criterion 8: three named, the rest counted ---------------------------


@pytest.fixture(name="four_stale")
def four_stale_fixture(session, workspace, repo):
    """A tree carrying four done bugs whose Prevention references all go stale.

    Each names its own test file, so the four break independently and the card's
    ordering is not an artefact of them sharing one reference.
    """
    names = ["lg-stale-d", "lg-stale-b", "lg-stale-a", "lg-stale-c"]
    for index in range(len(names)):
        write_test_file(repo, f"server/tests/test_s{index}.py", f"test_s{index}")
    tree = tree_with_a_done_bug(
        session, workspace, repo, bug_id=names[0], prevention="server/tests/test_s0.py::test_s0"
    )
    landed = git(repo, "rev-parse", tree.branch).stdout.strip()
    bugs = [tree.bug]
    for index, external_id in list(enumerate(names))[1:]:
        extra = make_tree_ticket(
            session, workspace, external_id, parent=tree.root, kind=WorkItemType.BUG
        )
        record_coverage(session, extra, prevention=f"server/tests/test_s{index}.py::test_s{index}")
        extra.landed_branch, extra.landed_sha = tree.branch, landed
        session.add(extra)
        session.commit()
        park_at_terminal_stage(session, extra)
        bugs.append(extra)
    for index in range(len(names)):
        (repo / f"server/tests/test_s{index}.py").write_text("def test_renamed():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rename all four")
    git(repo, "push", "-q", "origin", "main")
    return tree, bugs


@pytest.mark.slow(reason=SLOW)
@pytest.mark.usefixtures("turns_spent")
def test_four_stale_records_are_named_three_then_counted_and_all_four_get_a_turn(
    session, four_stale
):
    """Criterion 8 / D3. Three named, ordered by owning external id, then a
    count that points at the artifact — and a turn for every one of the four,
    listed or not. A card listing all of them is past the brief's height clamp
    and reads as a wall; a card that arms only the three it listed drops the
    fourth ticket's fix on the floor."""
    tree, bugs = four_stale

    _publish(session, tree.root, tree.workspace)

    [card] = _cards(session, tree.root)
    named = sorted(bug.external_id for bug in bugs)
    positions = [card.impact.find(external_id) for external_id in named]
    assert all(position >= 0 for position in positions[:3]), f"three named: {card.impact!r}"
    assert positions[:3] == sorted(positions[:3]), "ordered by owning external id"
    assert positions[3] == -1, "the fourth is counted, not named"
    assert "1 more stale fix-coverage record" in card.impact, "and the fourth counted"
    assert "Publish verification output" in card.impact, "and points at the full list"

    session.expire_all()
    armed = [
        session.get(Ticket, bug.id).external_id
        for bug in bugs
        if session.get(Ticket, bug.id).next_agent == REPAIR_AGENT_ID
    ]
    assert sorted(armed) == named, "every named record gets its own repair turn"


# ---- criterion 5: the 2026-12-24 loop itself ------------------------------


@pytest.mark.slow(reason=SLOW)
@pytest.mark.usefixtures("turns_spent")
def test_the_817_publish_loop_stops_on_the_shared_input_not_on_candidate_identity(session, stale):
    """Criterion 5. `integration/lg-carry-product-817` took seven cuts on
    2026-12-24 — cca9d6281f35, 9a8a2a78cf42, 855fae4093f9, 06472f0b07eb,
    31e6d893cf9a, 98586a06910a, 3cfe893e3be9 — every one refused by
    `pr_fix_coverage_check` on lg-carry-product-3279's Prevention pointer, and
    none of them routed to 3279.

    What repeated is NOT the candidate: the shas all differ, because the base
    moves between cuts, and six carry FAILED while 98586a06910a carries
    UNAVAILABLE. What repeated is the verdict-determining input — the stale
    record in the assembled fix-coverage body. So the host is held at its limit
    for every pass here, reproducing the one cut that escaped as UNAVAILABLE,
    and the assertions are about the input and the routing, never about the
    candidates being identical.
    """
    with (
        mock.patch.object(land_verification, "sample_host", return_value=SATURATED),
        mock.patch.object(
            publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
        ) as cut,
    ):
        outcomes = [_publish(session, stale.root, stale.workspace) for _ in range(3)]

    assert not any(outcome.ok for outcome in outcomes), "every pass is refused"
    assert cut.call_count == 1, (
        "the loop stops at the standing refusal; it does not take a fresh cut per pass"
    )
    assert len(_cards(session, stale.root)) == 1, "and files one card, not one per pass"

    session.expire_all()
    assert session.get(Ticket, stale.bug.id).next_agent == REPAIR_AGENT_ID, (
        "a refusal taken while the host was at its limit is still the record's to fix: "
        "UNAVAILABLE strips agent_fixable, which is how the 14:20 cut escaped routing"
    )
    outputs = _verification_outputs(session, stale.root)
    assert outputs, "the refusal's own output is filed"
    assert all(PY_REF in output for output in outputs), (
        "every refusal names the same record — that is the identity, not the sha"
    )


def _verification_outputs(session, root) -> list[str]:
    from loregarden.models.domain import Artifact, ArtifactKind

    rows = session.exec(
        select(Artifact).where(
            Artifact.ticket_id == root.id,
            Artifact.kind == ArtifactKind.LOG,
            Artifact.title.like("Publish verification output%"),
        )
    ).all()
    return [json.loads(row.content_json or "{}").get("output", "") for row in rows]
