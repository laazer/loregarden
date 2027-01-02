"""A run's filing is checked when it is filed: a repeat of an open ticket, or its source's own work.

Of the 305 findings filed by 2026-12-17, one defect (the TypeScript gates seeing
no files once work is committed) was filed nine times, each deferred to the
backlog on its own; and 62 findings about files their source ticket had just
changed were deferred, so the ticket shipped with a defect its spec was told
about. `services.finding_intake` decides both at filing time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    FindingOccurrence,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDiscovery,
    TicketState,
)
from loregarden.services.discovered_work import undecided
from loregarden.services.finding_intake import (
    DUPLICATE_THRESHOLD,
    HOT_FILE_TICKETS,
    LikelyDuplicate,
)
from loregarden.services.finding_similarity import SimilarityIndex
from loregarden.services.orchestrator_decisions import decisions_of
from loregarden.services.scope_round import MAX_AMEND_ROUNDS, open_round_if_due
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket
from tests.test_scope_round import _decide
from tests.test_scope_round_after_gate import (  # noqa: F401 — the fixtures, by name
    _mark,
    _orch_run,
    _run,
    signed_fixture,
    source_fixture,
)

REPEATS = json.loads((Path(__file__).parent / "fixtures" / "finding_repeats.json").read_text())
OWN_FILE = "server/loregarden/services/widget_cache.py"


def _file(session: Session, run: AgentRun, title: str, description: str = "", **extra) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_create_ticket",
            normalize_tool_arguments(
                "loregarden_create_ticket",
                {
                    "workspace_slug": "loregarden",
                    "title": title,
                    "acceptance_criteria": ["It works."],
                    "description": description,
                    "work_item_type": "bug",
                    "parent": run.ticket_id,
                    # Observed: these tests are about placement beside the source.
                    "observation": "seen live in the fixture's run",
                    **extra,
                },
            ),
            orchestrated=True,
            run_id=run.id,
        )
    )


def _occur(session: Session, run: AgentRun | None, ticket: Ticket, evidence: str) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_record_occurrence",
            normalize_tool_arguments(
                "loregarden_record_occurrence", {"ticket_id": ticket.id, "evidence": evidence}
            ),
            orchestrated=run is not None,
            run_id=run.id if run else "",
        )
    )


def _changed(session: Session, ticket: Ticket, paths: list[str], code: str) -> AgentRun:
    """A finished run of ``ticket`` that changed ``paths``."""
    run = _run(session, ticket, "backend_implementer", code)
    run.status = RunStatus.SUCCEEDED
    run.changed_paths_json = json.dumps(paths)
    session.add(run)
    session.commit()
    return run


def _discovery(session: Session, filed: dict) -> TicketDiscovery:
    return session.exec(
        select(TicketDiscovery).where(TicketDiscovery.filed_ticket_id == filed["id"])
    ).one()


# -- the scorer, on real findings ---------------------------------------------------------


@pytest.mark.parametrize("pair", REPEATS["repeats"], ids=lambda p: p["later"]["id"])
def test_a_real_repeat_scores_its_earlier_copy_first_and_over_the_threshold(pair):
    pool = [pair["earlier"], *REPEATS["others"]]
    index = SimilarityIndex((d["id"], d["title"], d["description"]) for d in pool)
    later = pair["later"]

    best = index.nearest(later["title"], later["description"], limit=1)

    assert best and best[0][1] == pair["earlier"]["id"]
    assert best[0][0] >= DUPLICATE_THRESHOLD


def test_no_other_real_finding_reads_like_another():
    others = REPEATS["others"]
    for doc in others:
        index = SimilarityIndex(
            (d["id"], d["title"], d["description"]) for d in others if d["id"] != doc["id"]
        )
        best = index.nearest(doc["title"], doc["description"], limit=1)
        assert not best or best[0][0] < DUPLICATE_THRESHOLD, (doc["id"], best)


# -- the duplicate check at filing --------------------------------------------------------

LEAK = "The widget cache never evicts stale entries after the workspace is renamed"
LEAK_BODY = "WidgetCache keys entries by workspace slug, so a renamed workspace keeps stale rows."


def test_a_filing_that_reads_like_an_open_ticket_is_refused_and_names_it(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    first = _file(db_session, reviewer, LEAK, LEAK_BODY)
    before = len(db_session.exec(select(Ticket)).all())

    with pytest.raises(LikelyDuplicate) as refused:
        _file(db_session, reviewer, LEAK + " again", LEAK_BODY)

    assert first["external_id"] in str(refused.value)
    assert "loregarden_record_occurrence" in str(refused.value)
    assert len(db_session.exec(select(Ticket)).all()) == before, "nothing was filed"


def test_a_different_defect_is_filed_when_it_names_the_match_and_how_it_differs(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    first = _file(db_session, reviewer, LEAK, LEAK_BODY)

    with pytest.raises(LikelyDuplicate):
        _file(db_session, reviewer, LEAK, LEAK_BODY, distinct_from=[first["external_id"]])

    filed = _file(
        db_session,
        reviewer,
        LEAK,
        LEAK_BODY,
        distinct_from=[first["external_id"]],
        distinct_reason="This one is the eviction timer, not the slug key.",
    )

    row = _discovery(db_session, filed)
    assert json.loads(row.distinct_from_json) == [first["external_id"]]
    assert row.distinct_reason == "This one is the eviction timer, not the slug key."


def test_a_closed_ticket_and_the_sources_own_lineage_are_not_matches(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    done = make_workspace_ticket(db_session, "closed-one", state=TicketState.DONE)
    done.title, done.description = LEAK, LEAK_BODY
    source.title, source.description = LEAK, LEAK_BODY
    db_session.add_all([done, source])
    db_session.commit()

    filed = _file(db_session, reviewer, LEAK, LEAK_BODY)

    assert json.loads(_discovery(db_session, filed).distinct_from_json) == []


def test_an_operator_filing_is_not_checked(db_session, source):
    _file(db_session, _run(db_session, source, "architecture_reviewer", "r1"), LEAK, LEAK_BODY)

    created = json.loads(
        execute_tool(
            db_session,
            "loregarden_create_ticket",
            normalize_tool_arguments(
                "loregarden_create_ticket",
                {
                    "workspace_slug": "loregarden",
                    "title": LEAK,
                    "acceptance_criteria": ["It works."],
                    "description": LEAK_BODY,
                    "parent": source.parent_ticket_id,
                    "work_item_type": "bug",
                },
            ),
        )
    )

    assert created["title"] == LEAK


# -- a sighting recorded on the open ticket -----------------------------------------------


def test_a_sighting_is_recorded_on_the_open_ticket_and_raises_its_priority(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    ticket = db_session.get(Ticket, _file(db_session, reviewer, LEAK, LEAK_BODY)["id"])
    ticket.priority = 3
    db_session.add(ticket)
    db_session.commit()

    second = _occur(db_session, reviewer, ticket, "Seen again in widget_cache.py:40")
    assert (second["times_seen"], second["priority"]) == (2, 2)
    third = _occur(db_session, None, ticket, "And from the operator's console")
    assert (third["times_seen"], third["priority"]) == (3, 1)

    rows = db_session.exec(
        select(FindingOccurrence).where(FindingOccurrence.ticket_id == ticket.id)
    ).all()
    assert {(r.agent_run_id, r.source_ticket_id) for r in rows} == {
        (reviewer.id, source.id),
        (None, None),
    }
    shown = json.loads(
        execute_tool(
            db_session,
            "loregarden_get_ticket",
            normalize_tool_arguments("loregarden_get_ticket", {"ticket_id": ticket.id}),
        )
    )["occurrences"]
    assert [(o["evidence"], o["seen_on"]) for o in shown] == [
        ("Seen again in widget_cache.py:40", source.external_id),
        ("And from the operator's console", ""),
    ]


def test_a_sighting_never_lowers_a_priority_already_higher(db_session, source):
    ticket = make_workspace_ticket(db_session, "urgent-one")
    ticket.priority = 1
    db_session.add(ticket)
    db_session.commit()

    assert _occur(db_session, None, ticket, "seen")["priority"] == 1


def test_a_sighting_of_a_closed_ticket_is_refused_as_a_regression(db_session, source):
    done = make_workspace_ticket(db_session, "closed-one", state=TicketState.DONE)

    with pytest.raises(ValueError, match="regression"):
        _occur(db_session, None, done, "back again")


def test_a_sighting_needs_evidence(db_session, source):
    with pytest.raises(ValueError, match="evidence is required"):
        _occur(db_session, None, make_workspace_ticket(db_session, "open-one"), "  ")


# -- own work -----------------------------------------------------------------------------


def test_a_finding_naming_a_file_its_source_changed_is_recorded_as_its_own_work(db_session, source):
    _changed(db_session, source, [OWN_FILE, "server/tests/test_widget_cache.py"], "i1")
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")

    filed = _file(db_session, reviewer, "Eviction is skipped", "widget_cache.py drops it.")

    assert json.loads(_discovery(db_session, filed).own_work_paths_json) == [OWN_FILE]
    assert filed["own_work_paths"] == [OWN_FILE]


def test_a_finding_about_other_files_is_not_own_work(db_session, source):
    _changed(db_session, source, [OWN_FILE], "i1")
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")

    filed = _file(db_session, reviewer, "Elsewhere", "server/loregarden/services/other.py")

    assert json.loads(_discovery(db_session, filed).own_work_paths_json) == []
    assert "own_work_paths" not in filed


def test_a_file_many_tickets_change_decides_nothing(db_session, source):
    hot = "server/loregarden/services/invariant_registry.py"
    _changed(db_session, source, [hot], "i1")
    for index in range(HOT_FILE_TICKETS):
        _changed(
            db_session, make_workspace_ticket(db_session, f"other-{index}"), [hot], f"o{index}"
        )
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")

    filed = _file(db_session, reviewer, "Registry drift", "invariant_registry.py is stale.")

    assert json.loads(_discovery(db_session, filed).own_work_paths_json) == []


def test_a_generic_file_name_decides_nothing(db_session, source):
    _changed(db_session, source, ["server/loregarden/services/widgets/__init__.py"], "i1")
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")

    filed = _file(db_session, reviewer, "Exports", "__init__.py exports too much.")

    assert json.loads(_discovery(db_session, filed).own_work_paths_json) == []


# -- the scope round on own work ----------------------------------------------------------


def _own_finding(session: Session, source: Ticket) -> Ticket:
    _changed(session, source, [OWN_FILE], "i1")
    reviewer = _run(session, source, "architecture_reviewer", "r1")
    filed = _file(session, reviewer, "Eviction is skipped", f"{OWN_FILE} drops it.")
    return session.get(Ticket, filed["id"])


def _implement_due(session: Session, source: Ticket) -> None:
    instance = workflow_instance_for(session, source.id)
    _, stages = resolve_ticket_stages(session, source)
    set_stage_status(source, instance, stages, "implement", StageStatus.PENDING)
    session.commit()


def test_a_spec_run_may_not_defer_its_own_work_while_it_can_amend(db_session, source):
    _implement_due(db_session, source)
    finding = _own_finding(db_session, source)
    spec = _run(db_session, source, "spec", "s1")

    with pytest.raises(ValueError, match="own work"):
        _decide(db_session, spec, finding, "defer")

    assert _decide(db_session, spec, finding, "amend", criterion="Eviction runs")["decision"] == (
        "amend"
    )


def test_an_operator_may_defer_own_work(db_session, source):
    finding = _own_finding(db_session, source)

    assert _decide(db_session, None, finding, "defer")["decision"] == "defer"


def test_own_work_deferred_from_a_built_ticket_is_raised_to_priority_1(db_session, source):
    finding = _own_finding(db_session, source)
    finding.priority = 3
    db_session.add(finding)
    db_session.commit()

    _decide(db_session, _run(db_session, source, "spec", "s1"), finding, "defer")

    db_session.expire_all()
    assert db_session.get(Ticket, finding.id).priority == 1


def test_past_the_amend_cap_a_spec_run_may_defer_its_own_work(db_session, source):
    _implement_due(db_session, source)
    finding = _own_finding(db_session, source)
    reviewer = _run(db_session, source, "architecture_reviewer", "r2")
    for index in range(MAX_AMEND_ROUNDS):
        other = db_session.get(Ticket, _file(db_session, reviewer, f"R{index}")["id"])
        _decide(
            db_session,
            _run(db_session, source, "spec", f"s{index}"),
            other,
            "amend",
            criterion=f"criterion {index}",
        )

    late = _run(db_session, source, "spec", "late")

    assert _decide(db_session, late, finding, "defer")["decision"] == "defer"


def test_own_work_deferred_after_the_gate_is_raised_and_says_it_shipped(db_session, signed):
    finding = _own_finding(db_session, signed)
    finding.priority = 3
    db_session.add(finding)
    db_session.commit()

    open_round_if_due(db_session, _orch_run(db_session, signed), signed)

    db_session.expire_all()
    finding = db_session.get(Ticket, finding.id)
    assert finding.priority == 1
    assert undecided(db_session, finding.id) is None
    row = db_session.exec(
        select(TicketDiscovery).where(TicketDiscovery.filed_ticket_id == finding.id)
    ).one()
    assert "shipped with this defect" in row.decision_reason
    deferred = [
        payload
        for _, payload in decisions_of(db_session, [signed.id])
        if payload.get("decision") == OrchestratorDecision.DEFERRED_AFTER_GATE.value
    ]
    assert deferred[0]["own_work"] == [finding.external_id]
