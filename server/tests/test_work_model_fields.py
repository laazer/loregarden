"""Work-model enum, conceptual completeness, estimate bounds, clean refusals, and API/MCP round-trips.

Covers AC5, AC6, AC7, AC8, and AC11.
"""

from __future__ import annotations

import json
from enum import StrEnum

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkItemType,
    WorkKind,
    Workspace,
)
from loregarden.models.domain.work_kinds import WorkKind as DirectWorkKind
from loregarden.models.domain.work_kinds import kind_for_type
from loregarden.services.conceptual_transitions import clear_conceptual, mark_conceptual
from loregarden.services.operations.ticket_writes import TicketCreateArgs, TicketUpdateArgs
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tickets.ticket_relations import TicketRelationService
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA
from pydantic import ValidationError
from sqlmodel import Session, select

EXPECTED_KINDS = {"build", "fix", "investigate", "scaffold", "renovate"}
WORK_MODEL_FIELDS = (
    "kind",
    "is_conceptual",
    "estimate_low_cycles",
    "estimate_high_cycles",
    "risk_cause",
    "risk_effect",
    "risk_impact",
    "is_integration_point",
    "is_theme",
)


def _call_mcp(session: Session, name: str, args: dict) -> dict:
    return json.loads(execute_tool(session, name, normalize_tool_arguments(name, args)))


def _milestone(session: Session) -> Ticket:
    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ms = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == ws.id,
            Ticket.work_item_type == WorkItemType.MILESTONE,
        )
    ).first()
    assert ms is not None
    return ms


def _rest_milestone(client: TestClient) -> dict:
    return next(
        t
        for t in client.get("/api/tickets?workspace=loregarden").json()
        if t["work_item_type"] == "milestone"
    )


def _ticket_count(session: Session) -> int:
    return len(session.exec(select(Ticket)).all())


# ---- AC5: WorkKind enum, Ticket defaults, and create_ticket default/refusal ----


def test_work_kind_enum_shape_and_reexport():
    """AC5: StrEnum with exact five members in work_kinds.py, re-exported from models.domain."""
    assert WorkKind is DirectWorkKind
    assert issubclass(WorkKind, StrEnum)
    assert {m.value for m in WorkKind} == EXPECTED_KINDS
    assert Ticket.model_fields["kind"].annotation is WorkKind


def test_ticket_constructor_defaults():
    """AC5: Ticket(...) with no new args has kind=build and every flag false."""
    ticket = Ticket(workspace_id="ws", title="Plain ticket")
    assert ticket.kind is WorkKind.BUILD
    assert ticket.is_conceptual is False
    assert ticket.is_integration_point is False
    assert ticket.is_theme is False
    assert ticket.estimate_low_cycles is None
    assert ticket.estimate_high_cycles is None
    assert ticket.risk_cause == ""
    assert ticket.risk_effect == ""
    assert ticket.risk_impact == ""


@pytest.mark.parametrize("wtype", list(WorkItemType))
def test_kind_for_type_maps_bug_to_fix_and_all_others_to_build(wtype: WorkItemType):
    """AC5: kind_for_type matches the backfill rule for every WorkItemType."""
    expected = WorkKind.FIX if wtype is WorkItemType.BUG else WorkKind.BUILD
    assert kind_for_type(wtype) is expected


def test_create_ticket_derives_default_kind_and_preserves_explicit_kind(db_session: Session):
    """AC5: create_ticket defaults kind from work_item_type and keeps an explicit kind."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)

    bug = svc.create_ticket(
        workspace_slug="loregarden",
        title="Default bug kind",
        work_item_type=WorkItemType.BUG,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
    )
    feature = svc.create_ticket(
        workspace_slug="loregarden",
        title="Default feature kind",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
    )
    explicit = svc.create_ticket(
        workspace_slug="loregarden",
        title="Explicit investigate bug",
        work_item_type=WorkItemType.BUG,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
        kind=WorkKind.INVESTIGATE,
    )

    assert bug.kind is WorkKind.FIX
    assert feature.kind is WorkKind.BUILD
    assert explicit.kind is WorkKind.INVESTIGATE


def test_create_ticket_refuses_unknown_kind_listing_all_members_and_writes_nothing(
    db_session: Session,
):
    """AC5 + AC8: invalid kind is refused with a reason listing all five members; no row written."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)
    before = _ticket_count(db_session)

    with pytest.raises(ValueError) as exc_info:
        svc.create_ticket(
            workspace_slug="loregarden",
            title="Bad kind ticket",
            work_item_type=WorkItemType.FEATURE,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=ms.id,
            kind="refactor",  # type: ignore[arg-type]
        )

    msg = str(exc_info.value)
    for member in EXPECTED_KINDS:
        assert member in msg
    assert _ticket_count(db_session) == before


# ---- AC6: Conceptual completeness ----


def test_conceptual_create_accepts_complete_record_including_zero_cycle_range(db_session: Session):
    """AC6 + break pass: zero-cycle range (0, 0) must not be treated as missing/falsy."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)

    ticket = svc.create_ticket(
        workspace_slug="loregarden",
        title="Zero-cycle conceptual piece",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
        is_conceptual=True,
        estimate_low_cycles=0,
        estimate_high_cycles=0,
        risk_cause="API contract undecided",
        risk_effect="Rework on consumers",
        risk_impact="2 cycles slip",
    )
    assert ticket.is_conceptual is True
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (0, 0)
    assert (ticket.risk_cause, ticket.risk_effect, ticket.risk_impact) == (
        "API contract undecided",
        "Rework on consumers",
        "2 cycles slip",
    )


def test_conceptual_create_refuses_naming_every_missing_part(db_session: Session):
    """AC6 + AC8: missing all parts names all four; writes no row."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)
    before = _ticket_count(db_session)

    with pytest.raises(ValueError) as exc_info:
        svc.create_ticket(
            workspace_slug="loregarden",
            title="Incomplete conceptual",
            work_item_type=WorkItemType.FEATURE,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=ms.id,
            is_conceptual=True,
        )

    msg = str(exc_info.value).lower()
    for part in ("estimate range", "risk cause", "risk effect", "risk impact"):
        assert part in msg
    assert _ticket_count(db_session) == before


@pytest.mark.parametrize(
    ("overrides", "expected_missing", "expected_present"),
    [
        (
            {"estimate_low_cycles": None, "estimate_high_cycles": None},
            "estimate range",
            ("risk cause", "risk effect", "risk impact"),
        ),
        (
            {"risk_cause": "   \t\n  "},
            "risk cause",
            ("estimate range", "risk effect", "risk impact"),
        ),
        (
            {"risk_effect": ""},
            "risk effect",
            ("estimate range", "risk cause", "risk impact"),
        ),
        (
            {"risk_impact": "   "},
            "risk impact",
            ("estimate range", "risk cause", "risk effect"),
        ),
    ],
)
def test_conceptual_create_names_only_the_missing_part(
    db_session: Session,
    overrides: dict,
    expected_missing: str,
    expected_present: tuple[str, ...],
):
    """AC6 + break pass: whitespace-only risk text is blank; error names only missing part."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)
    kwargs = {
        "workspace_slug": "loregarden",
        "title": "Almost conceptual",
        "acceptance_criteria": ["It works."],
        "work_item_type": WorkItemType.FEATURE,
        "parent_ticket_id": ms.id,
        "is_conceptual": True,
        "estimate_low_cycles": 1,
        "estimate_high_cycles": 3,
        "risk_cause": "Cause",
        "risk_effect": "Effect",
        "risk_impact": "Impact",
        **overrides,
    }

    with pytest.raises(ValueError) as exc_info:
        svc.create_ticket(**kwargs)

    msg = str(exc_info.value).lower()
    assert expected_missing in msg
    for present in expected_present:
        assert present not in msg


def test_conceptual_update_judged_on_resulting_state(db_session: Session):
    """AC6 + AC8: the patch judges the state it leaves, and cannot touch the flag.

    `is_conceptual` left `UpdateTicketRequest` with lg-work-model-2853 (AC2/AC3):
    changing it is the recorded "resolved" moment, which earns a validation
    reference, a baseline and a domain event, so `conceptual_transitions` is its
    only writer and a patch naming it is refused outright. What this test still
    pins is the resulting-state rule either side of that transition: blanking a
    risk part or clearing a bound on a CONCEPTUAL piece is refused with the
    revision unchanged, and the same patch is accepted once the piece is resolved.
    """
    svc = TicketService(db_session)
    orch = OrchestrationService(db_session)
    ms = _milestone(db_session)

    # Non-conceptual with no estimate or risk is accepted
    ticket = svc.create_ticket(
        workspace_slug="loregarden",
        title="Plain feature",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=ms.id,
        acceptance_criteria=["The resolved piece says what done means"],
    )
    rev0 = ticket.revision

    # The patch cannot set the flag at all: the request model forbids the field.
    with pytest.raises(ValidationError):
        UpdateTicketRequest(is_conceptual=True)
    db_session.refresh(ticket)
    assert ticket.is_conceptual is False
    assert ticket.revision == rev0

    # Marking it conceptual while it lacks the parts -> refused, revision unchanged
    with pytest.raises(ValueError, match="estimate range"):
        mark_conceptual(db_session, ticket, reason="the importer shape is unknown", actor="tester")
    db_session.refresh(ticket)
    assert ticket.is_conceptual is False
    assert ticket.revision == rev0

    # The parts through the patch, then the transition through its own writer
    orch.update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            estimate_low_cycles=2,
            estimate_high_cycles=4,
            risk_cause="Unclear scope",
            risk_effect="Extra iteration",
            risk_impact="Moderate delay",
        ),
    )
    mark_conceptual(db_session, ticket, reason="the importer shape is unknown", actor="tester")
    db_session.refresh(ticket)
    assert ticket.is_conceptual is True
    rev1 = ticket.revision

    # Blanking risk_effect on a conceptual ticket -> refused, revision & field unchanged
    with pytest.raises(ValueError, match="risk effect"):
        orch.update_ticket_manual(ticket, UpdateTicketRequest(risk_effect="   "))
    db_session.refresh(ticket)
    assert ticket.risk_effect == "Extra iteration"
    assert ticket.revision == rev1

    # Clearing both estimate bounds on a conceptual ticket -> refused, revision & bounds unchanged
    with pytest.raises(ValueError, match="estimate range"):
        orch.update_ticket_manual(
            ticket,
            UpdateTicketRequest(estimate_low_cycles=None, estimate_high_cycles=None),
        )
    db_session.refresh(ticket)
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (2, 4)
    assert ticket.revision == rev1

    # Resolved through its own writer, the same patch is accepted
    evidence = svc.create_ticket(
        workspace_slug="loregarden",
        title="The spike that tried it",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
    )
    evidence.state = TicketState.DONE
    db_session.add(evidence)
    db_session.commit()
    # lg-work-model-2925 AC2: a shared parent makes this a SIBLING, which the
    # admitted set does not accept — the spike sitting beside the piece is no
    # evidence that it tried the piece's approach. Migrated to the explicit
    # `related` edge rather than waived: this test is about the manual-edit
    # rules downstream of a clear, and it needs a clear that is legal.
    TicketRelationService(db_session).add_relation(ticket.id, evidence.id, created_by="tester")
    clear_conceptual(
        db_session,
        ticket,
        validation_reference={"kind": "ticket", "ticket_id": evidence.id},
        baseline_estimate_cycles=3,
        actor="tester",
    )
    orch.update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            estimate_low_cycles=None,
            estimate_high_cycles=None,
            risk_cause="",
            risk_effect="",
            risk_impact="",
        ),
    )
    db_session.refresh(ticket)
    assert ticket.is_conceptual is False
    assert ticket.baseline_estimate_cycles == 3
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (None, None)


# ---- AC7: Estimate range ----


@pytest.mark.parametrize(
    ("low", "high"),
    [(None, None), (0, 0), (3, 3), (0, 5), (2, 8)],
)
def test_valid_estimate_ranges_accepted_on_non_conceptual_ticket(
    db_session: Session, low: int | None, high: int | None
):
    """AC7: both null, 0 <= low == high, and 0 <= low < high are all accepted."""
    svc = TicketService(db_session)
    ms = _milestone(db_session)

    ticket = svc.create_ticket(
        workspace_slug="loregarden",
        title=f"Range {low}-{high}",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
        estimate_low_cycles=low,
        estimate_high_cycles=high,
    )
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (low, high)


@pytest.mark.parametrize(
    ("low", "high", "reason_hint"),
    [
        (2, None, "bound"),
        (None, 5, "bound"),
        (-1, 2, "negative"),
        (-3, -1, "negative"),
        (5, 2, "high"),
    ],
)
def test_invalid_estimate_ranges_refused_on_create_and_update(
    db_session: Session, low: int | None, high: int | None, reason_hint: str
):
    """AC7 + AC8: invalid estimate bounds refused on any ticket, naming the rule broken."""
    svc = TicketService(db_session)
    orch = OrchestrationService(db_session)
    ms = _milestone(db_session)
    before = _ticket_count(db_session)

    with pytest.raises(ValueError) as create_exc:
        svc.create_ticket(
            workspace_slug="loregarden",
            title="Bad range create",
            work_item_type=WorkItemType.FEATURE,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=ms.id,
            estimate_low_cycles=low,
            estimate_high_cycles=high,
        )
    assert reason_hint in str(create_exc.value).lower()
    assert _ticket_count(db_session) == before

    ticket = svc.create_ticket(
        workspace_slug="loregarden",
        title="Good then bad range",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
        estimate_low_cycles=1,
        estimate_high_cycles=4,
    )
    rev_before = ticket.revision

    with pytest.raises(ValueError) as update_exc:
        orch.update_ticket_manual(
            ticket,
            UpdateTicketRequest(estimate_low_cycles=low, estimate_high_cycles=high),
        )
    assert reason_hint in str(update_exc.value).lower()
    db_session.refresh(ticket)
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (1, 4)
    assert ticket.revision == rev_before


def test_partial_update_pushing_low_above_existing_high_is_refused(db_session: Session):
    """Break pass (AC7): updating only estimate_low_cycles above existing high must fail."""
    svc = TicketService(db_session)
    orch = OrchestrationService(db_session)
    ms = _milestone(db_session)

    ticket = svc.create_ticket(
        workspace_slug="loregarden",
        title="Partial range edit",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=ms.id,
        estimate_low_cycles=1,
        estimate_high_cycles=3,
    )
    rev_before = ticket.revision

    with pytest.raises(ValueError):
        orch.update_ticket_manual(ticket, UpdateTicketRequest(estimate_low_cycles=5))

    db_session.refresh(ticket)
    assert (ticket.estimate_low_cycles, ticket.estimate_high_cycles) == (1, 3)
    assert ticket.revision == rev_before


# ---- AC8 + AC11: Schemas, MCP round-trip, and REST round-trip ----


def test_args_and_mcp_schemas_expose_all_nine_fields():
    """AC11: the create args and schemas carry all nine fields; the patch carries eight.

    `is_conceptual` is a create-time initial value only. lg-work-model-2853 (AC2,
    AC3) made changing it the recorded "resolved" moment, earning a validation
    reference, a baseline and a domain event, so it left the patch models and the
    update tool's schema and lives on `loregarden_set_ticket_conceptual` alone.
    """
    missing = set(WORK_MODEL_FIELDS) - set(TicketCreateArgs.model_fields)
    assert not missing, f"TicketCreateArgs missing fields: {missing}"
    for model in (TicketUpdateArgs, UpdateTicketRequest):
        patchable = set(WORK_MODEL_FIELDS) - {"is_conceptual"}
        missing = patchable - set(model.model_fields)
        assert not missing, f"{model.__name__} missing fields: {missing}"
        assert "is_conceptual" not in model.model_fields

    by_name = {d["name"]: d for d in TOOL_DEFINITIONS}
    create_props = by_name["loregarden_create_ticket"]["inputSchema"]["properties"]
    missing = set(WORK_MODEL_FIELDS) - set(create_props)
    assert not missing, f"loregarden_create_ticket schema missing properties: {missing}"
    update_props = by_name["loregarden_update_ticket"]["inputSchema"]["properties"]
    missing = (set(WORK_MODEL_FIELDS) - {"is_conceptual"}) - set(update_props)
    assert not missing, f"loregarden_update_ticket schema missing properties: {missing}"
    assert "is_conceptual" not in update_props
    for props in (create_props, update_props):
        assert set(props["kind"].get("enum", [])) == EXPECTED_KINDS


def test_mcp_round_trip_create_get_update_and_clean_refusals(db_session: Session):
    """AC8 + AC11: MCP create/get/update round-trip; partial update leaves omitted fields alone;
    refusals write nothing and leave revision unchanged.
    """
    ms = _milestone(db_session)

    # Fresh ticket defaults through loregarden_get_ticket
    plain = _call_mcp(
        db_session,
        "loregarden_create_ticket",
        {
            "workspace_slug": "loregarden",
            "title": "MCP plain bug",
            "acceptance_criteria": ["It works."],
            "work_item_type": "bug",
            "parent": ms.external_id,
        },
    )
    plain_detail = _call_mcp(
        db_session,
        "loregarden_get_ticket",
        {"ticket_id": plain["external_id"], "workspace_slug": "loregarden"},
    )
    assert plain_detail["kind"] == "fix"
    assert plain_detail["is_conceptual"] is False
    assert plain_detail["is_integration_point"] is False
    assert plain_detail["is_theme"] is False
    assert plain_detail["estimate_low_cycles"] is None
    assert plain_detail["estimate_high_cycles"] is None
    assert plain_detail["risk_cause"] == ""
    assert plain_detail["risk_effect"] == ""
    assert plain_detail["risk_impact"] == ""

    # Conceptual ticket round-trip with every field set
    created = _call_mcp(
        db_session,
        "loregarden_create_ticket",
        {
            "workspace_slug": "loregarden",
            "title": "MCP conceptual piece",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent": ms.external_id,
            "kind": "investigate",
            "is_conceptual": True,
            "estimate_low_cycles": 2,
            "estimate_high_cycles": 5,
            "risk_cause": "Unknown perf ceiling",
            "risk_effect": "Needs rewrite",
            "risk_impact": "Delays launch",
            "is_integration_point": False,
            "is_theme": True,
        },
    )
    fetched = _call_mcp(
        db_session,
        "loregarden_get_ticket",
        {"ticket_id": created["external_id"], "workspace_slug": "loregarden"},
    )
    assert fetched["kind"] == "investigate"
    assert fetched["is_conceptual"] is True
    assert fetched["estimate_low_cycles"] == 2
    assert fetched["estimate_high_cycles"] == 5
    assert fetched["risk_cause"] == "Unknown perf ceiling"
    assert fetched["risk_effect"] == "Needs rewrite"
    assert fetched["risk_impact"] == "Delays launch"
    assert fetched["is_integration_point"] is False
    assert fetched["is_theme"] is True

    # Partial update changes only sent fields
    _call_mcp(
        db_session,
        "loregarden_update_ticket",
        {"ticket_id": created["external_id"], "kind": "renovate", "estimate_high_cycles": 6},
    )
    after_update = _call_mcp(
        db_session,
        "loregarden_get_ticket",
        {"ticket_id": created["external_id"], "workspace_slug": "loregarden"},
    )
    assert after_update["kind"] == "renovate"
    assert after_update["estimate_low_cycles"] == 2
    assert after_update["estimate_high_cycles"] == 6
    assert after_update["risk_cause"] == "Unknown perf ceiling"
    assert after_update["is_theme"] is True

    # Refusal on MCP update writes nothing and does not bump revision
    row_before = db_session.get(Ticket, created["id"])
    assert row_before is not None
    rev_before = row_before.revision
    with pytest.raises(ValueError, match="risk cause"):
        _call_mcp(
            db_session,
            "loregarden_update_ticket",
            {"ticket_id": created["external_id"], "risk_cause": ""},
        )
    db_session.refresh(row_before)
    assert row_before.revision == rev_before
    assert row_before.risk_cause == "Unknown perf ceiling"


def test_rest_round_trip_and_400_refusals(client: TestClient):
    """AC8 + AC11: REST POST/GET/PATCH round-trip; invalid payloads answer HTTP 400 carrying
    the reason and leave nothing written / revision unchanged.
    """
    ms = _rest_milestone(client)

    # Create conceptual ticket via REST POST
    res = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "REST conceptual piece",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent_ticket_id": ms["id"],
            "kind": "scaffold",
            "is_conceptual": True,
            "estimate_low_cycles": 1,
            "estimate_high_cycles": 3,
            "risk_cause": "New protocol",
            "risk_effect": "Adapter churn",
            "risk_impact": "One extra cycle",
            "is_integration_point": False,
            "is_theme": False,
        },
    )
    assert res.status_code == 201, res.text
    created = res.json()

    detail = client.get(f"/api/tickets/{created['id']}").json()
    assert detail["kind"] == "scaffold"
    assert detail["is_conceptual"] is True
    assert detail["estimate_low_cycles"] == 1
    assert detail["estimate_high_cycles"] == 3
    assert detail["risk_cause"] == "New protocol"
    assert detail["risk_effect"] == "Adapter churn"
    assert detail["risk_impact"] == "One extra cycle"
    assert detail["is_integration_point"] is False
    assert detail["is_theme"] is False

    # Partial PATCH updates only sent fields
    patch_res = client.patch(
        f"/api/tickets/{created['id']}",
        json={"kind": "build", "is_theme": True},
    )
    assert patch_res.status_code == 200, patch_res.text
    updated = client.get(f"/api/tickets/{created['id']}").json()
    assert updated["kind"] == "build"
    assert updated["is_theme"] is True
    assert updated["risk_cause"] == "New protocol"
    assert updated["estimate_low_cycles"] == 1
    rev_before = updated["revision"]

    # Refusal on REST POST -> HTTP 400 carrying the reason, nothing created
    before_ids = {t["id"] for t in client.get("/api/tickets?workspace=loregarden").json()}
    bad_post = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "REST bad conceptual",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent_ticket_id": ms["id"],
            "is_conceptual": True,
        },
    )
    assert bad_post.status_code == 400, bad_post.text
    assert "estimate range" in bad_post.text.lower()
    after_ids = {t["id"] for t in client.get("/api/tickets?workspace=loregarden").json()}
    assert after_ids == before_ids

    # Refusal on REST PATCH (invalid range) -> HTTP 400 carrying reason, revision unchanged
    bad_patch = client.patch(
        f"/api/tickets/{created['id']}",
        json={"estimate_low_cycles": 10, "estimate_high_cycles": 2},
    )
    assert bad_patch.status_code == 400, bad_patch.text
    after_bad = client.get(f"/api/tickets/{created['id']}").json()
    assert after_bad["revision"] == rev_before
    assert (after_bad["estimate_low_cycles"], after_bad["estimate_high_cycles"]) == (1, 3)

    # Refusal on REST PATCH (invalid kind) -> HTTP 400 carrying members, revision unchanged
    bad_kind_patch = client.patch(
        f"/api/tickets/{created['id']}",
        json={"kind": "not_a_kind"},
    )
    assert bad_kind_patch.status_code == 400, bad_kind_patch.text
    for member in EXPECTED_KINDS:
        assert member in bad_kind_patch.text
    assert client.get(f"/api/tickets/{created['id']}").json()["revision"] == rev_before


# ---- verify: an estimate bound sent as null over REST is judged, not dropped ----


def _rest_piece(client: TestClient, **fields) -> dict:
    res = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "REST null-bound probe",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent_ticket_id": _rest_milestone(client)["id"],
            **fields,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.parametrize("cleared", ["estimate_low_cycles", "estimate_high_cycles"])
def test_rest_patch_clearing_one_bound_of_a_conceptual_ticket_is_refused(
    client: TestClient, cleared: str
):
    """AC6/AC8: clearing a bound on a conceptual ticket answers 400 and keeps the revision."""
    created = _rest_piece(
        client,
        is_conceptual=True,
        estimate_low_cycles=1,
        estimate_high_cycles=3,
        risk_cause="a",
        risk_effect="b",
        risk_impact="c",
    )
    before = client.get(f"/api/tickets/{created['id']}").json()

    res = client.patch(f"/api/tickets/{created['id']}", json={cleared: None})

    assert res.status_code == 400, f"{cleared}=null answered {res.status_code}, not 400"
    assert "estimate range" in res.text.lower()
    after = client.get(f"/api/tickets/{created['id']}").json()
    assert after["revision"] == before["revision"]


def test_rest_patch_null_bounds_clear_the_estimate_of_a_plain_ticket(client: TestClient):
    """AC7/AC11: both bounds sent null clear the range; a 200 must not leave it set."""
    created = _rest_piece(client, estimate_low_cycles=1, estimate_high_cycles=3)

    res = client.patch(
        f"/api/tickets/{created['id']}",
        json={"estimate_low_cycles": None, "estimate_high_cycles": None},
    )

    assert res.status_code == 200, res.text
    after = client.get(f"/api/tickets/{created['id']}").json()
    assert (after["estimate_low_cycles"], after["estimate_high_cycles"]) == (None, None)


def test_mcp_update_null_bound_is_judged_on_the_resulting_state(db_session: Session):
    """A bound sent as null clears the estimate: refused on a conceptual ticket, applied on a plain one."""
    ms = _milestone(db_session)
    conceptual = _call_mcp(
        db_session,
        "loregarden_create_ticket",
        {
            "workspace_slug": "loregarden",
            "title": "MCP null-bound conceptual",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent": ms.external_id,
            "is_conceptual": True,
            "estimate_low_cycles": 1,
            "estimate_high_cycles": 3,
            "risk_cause": "a",
            "risk_effect": "b",
            "risk_impact": "c",
        },
    )
    row = db_session.get(Ticket, conceptual["id"])
    assert row is not None
    rev_before = row.revision
    with pytest.raises(ValueError, match="estimate range"):
        _call_mcp(
            db_session,
            "loregarden_update_ticket",
            {"ticket_id": conceptual["external_id"], "estimate_low_cycles": None},
        )
    db_session.refresh(row)
    assert (row.revision, row.estimate_low_cycles, row.estimate_high_cycles) == (rev_before, 1, 3)

    plain = _call_mcp(
        db_session,
        "loregarden_create_ticket",
        {
            "workspace_slug": "loregarden",
            "title": "MCP null-bound plain",
            "acceptance_criteria": ["It works."],
            "work_item_type": "feature",
            "parent": ms.external_id,
            "estimate_low_cycles": 1,
            "estimate_high_cycles": 3,
        },
    )
    _call_mcp(
        db_session,
        "loregarden_update_ticket",
        {
            "ticket_id": plain["external_id"],
            "estimate_low_cycles": None,
            "estimate_high_cycles": None,
        },
    )
    plain_row = db_session.get(Ticket, plain["id"])
    assert plain_row is not None
    db_session.refresh(plain_row)
    assert (plain_row.estimate_low_cycles, plain_row.estimate_high_cycles) == (None, None)
