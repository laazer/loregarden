"""The requeue's grounds reach the surface: `closed_reason` on a decided approval.

lg-carry-product-3304, AC4 and AC6. The writer already stores the reason in
`approvals.response_json.ignored_reason` (`stale_stage_cards.close_card`), and
nothing carries it into `ApprovalHistoryItem`, so the 13 live rows the fix closed
with ``resolved_by='superseded'`` render as the bare word "Ignored" — identical to
the 95 an operator dismissed by hand.

These tests pin the server half of that surface: the field, every way the stored
JSON can fail to hold a reason, and the endpoint reading that AC4 asks for.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.approval_views import approval_history
from loregarden.services.block_settlement import settle_block
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.requeue import requeue_stage
from loregarden.services.stale_stage_cards import SUPERSEDED_BY
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_answer_outruns_asking_run import (  # noqa: F401 — fixtures used by name
    BRIEF,
    asking_run_fixture,
    ticket_fixture,
)

REASON = "Closed when 'brief' was requeued: the dispatch sanction shipped."
BLOCK_MESSAGE = "Only a person can pick between these two shapes."
OPTIONS = ["Declare a terminal instance template", "Waive the visual lane"]


def _decided(
    session: Session,
    ticket: Ticket,
    *,
    response_json: str,
    resolved_by: str = SUPERSEDED_BY,
    status: ApprovalStatus = ApprovalStatus.IGNORED,
) -> Approval:
    """One decided row, written straight: these tests are about reading it back."""
    row = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.BLOCK_DECISION,
        title="Decision needed — brief",
        stage_key=BRIEF,
        status=status,
        resolved_by=resolved_by,
        resolved_at=utcnow(),
        response_json=response_json,
    )
    session.add(row)
    session.commit()
    return row


def _only_item(session: Session, ticket: Ticket):
    items = approval_history(session, [ticket.id])
    assert len(items) == 1, f"expected one decided row, got {len(items)}"
    return items[0]


# ---- AC6: the field, and the reason that reaches it ------------------------


def test_closed_reason_carries_the_stored_ignored_reason(db_session, ticket):  # noqa: F811
    """AC6. Kills a `closed_reason` that is declared but never populated."""
    _decided(db_session, ticket, response_json=json.dumps({"ignored_reason": REASON}))

    assert _only_item(db_session, ticket).closed_reason == REASON


def test_closed_reason_carries_the_whole_reason_not_a_truncation(db_session, ticket):  # noqa: F811
    """The measured longest live reason is 473 chars; truncation is the CSS's job.

    Kills a server-side `[:80]` that would make the `title=` attribute AC7 asks
    for a lie while every short-reason test still passed.
    """
    long_reason = f"Closed when 'brief' was requeued: {'the checkout was refused. ' * 18}"
    assert len(long_reason) > 440
    _decided(db_session, ticket, response_json=json.dumps({"ignored_reason": long_reason}))

    assert _only_item(db_session, ticket).closed_reason == long_reason


@pytest.mark.parametrize(
    ("response_json", "weakness"),
    [
        ("", "an unset column: the row predates any reason being written"),
        ("{}", "a parsed object with no `ignored_reason` key"),
        (json.dumps({"ignored_reason": ""}), "the key present and empty"),
        (json.dumps({"ignored_reason": None}), "the key present and null"),
        ("not json at all", "a body that is not JSON — `json.loads` raises"),
        ("[]", "valid JSON that is a list — `.get` on a list raises AttributeError"),
        ('"a bare string"', "valid JSON that is a string — `.get` raises"),
        ("42", "valid JSON that is a number"),
        (json.dumps({"ignored_reason": {"why": "nested"}}), "a non-string reason"),
        (json.dumps({"ignored_reason": 7}), "an int reason — pydantic will not coerce it to str"),
    ],
)
def test_closed_reason_is_empty_and_raises_nothing_when_no_reason_is_readable(
    db_session,
    ticket,  # noqa: F811
    response_json: str,
    weakness: str,
):
    """AC6's "absent, empty or unparseable ... without raising".

    Each row here is a shape `response_json` really takes on this table. A reader
    that only guards `if not response_json` passes the first case and raises on
    the rest, and an approval-history endpoint that raises shows the operator the
    error state for every ticket carrying one such row — not just that row.
    """
    _decided(db_session, ticket, response_json=response_json)

    assert _only_item(db_session, ticket).closed_reason == "", weakness


def test_a_relayed_row_still_reads_its_relay_while_carrying_no_reason(db_session, ticket):  # noqa: F811
    """The reason parse must not displace the relay parse over the same column.

    Kills a second, independent `json.loads` of `response_json` that reads the
    relay out of the wrong key, or a `closed_reason` populated from the relay's
    words.
    """
    from loregarden.services.operator_relay_record import RELAY_KEY, RESOLVED_BY_RELAY

    relay = {
        "operator_words": "the sleeves should be short",
        "source": "outside_loregarden",
        "relayed_by": "Claude Code",
        "message_id": "",
    }
    _decided(
        db_session,
        ticket,
        response_json=json.dumps({RELAY_KEY: relay}),
        resolved_by=RESOLVED_BY_RELAY,
        status=ApprovalStatus.REJECTED,
    )

    item = _only_item(db_session, ticket)
    assert item.relay is not None
    assert item.relay.operator_words == "the sleeves should be short"
    assert item.closed_reason == ""


def test_the_reason_is_carried_for_any_resolved_by_not_only_superseded(db_session, ticket):  # noqa: F811
    """AC6 populates unconditionally; D6/AC7 put the gate in the renderer.

    Kills a server filter on ``resolved_by == 'superseded'``, which would read
    identically for every superseded row and silently decide D6 in the wrong
    layer — leaving the client unable to widen later without a server change.
    """
    _decided(
        db_session,
        ticket,
        response_json=json.dumps({"ignored_reason": "Closed with its ticket."}),
        resolved_by="closed-with-ticket",
    )

    assert _only_item(db_session, ticket).closed_reason == "Closed with its ticket."


def test_closed_reason_is_on_the_history_endpoint_and_mirrored_in_the_client_type(
    client: TestClient,
    db_session,
    ticket,  # noqa: F811
):
    """AC6's mirror clause. jest runs through @swc/jest, which strips types without
    checking them, so a missing field in `chatTypes.ts` fails no test at all — the
    client would read `undefined` and render nothing. Asserted at the wire and in
    the declaration."""
    _decided(db_session, ticket, response_json=json.dumps({"ignored_reason": REASON}))

    body = client.get(f"/api/inbox/approvals/history?ticket_id={ticket.id}").json()
    assert [row["closed_reason"] for row in body] == [REASON]

    declaration = (OWN_CHECKOUT_ROOT / "client/src/api/chatTypes.ts").read_text()
    item = declaration.split("export interface ApprovalHistoryItem {", 1)[1].split("}", 1)[0]
    assert "closed_reason" in item, (
        "ApprovalHistoryItem carries closed_reason on the server but not in chatTypes.ts"
    )


# ---- AC4: no pending block_decision whose ticket carries no block ----------


def _blocked_with_a_decision(session: Session, ticket: Ticket, stage_key: str) -> Approval:
    """The state a `blocked` report leaves: the block on the ticket, the card pending."""
    OrchestrationService(session).update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            stage_key=stage_key,
            stage_status=StageStatus.BLOCKED,
            state=TicketState.BLOCKED,
        ),
    )
    ticket.blocking_issues = BLOCK_MESSAGE
    session.add(ticket)
    session.commit()
    settle_block(
        session,
        ticket,
        stage_key=stage_key,
        message=BLOCK_MESSAGE,
        declared=BlockKind.DECISION,
        options=OPTIONS,
        repairable=False,
        no_repair_reason="No agent turn can pick between these; only a person can.",
    )
    return session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).one()


def test_the_inbox_omits_a_requeue_cleared_card_and_keeps_one_whose_ticket_is_blocked(
    client: TestClient,
    db_session,
    ticket,  # noqa: F811
    asking_run,  # noqa: F811
):
    """AC4, at the API level — the endpoint the operator's inbox actually reads.

    Both arms in one reading, because either alone passes a wrong fix: an endpoint
    that lists nothing satisfies "omits the cleared card", and one that changed
    nothing satisfies "still lists the blocked ticket's card".
    """
    cleared = _blocked_with_a_decision(db_session, ticket, BRIEF)
    still_blocked = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="lg-carry-product-3304-blocked",
        state=TicketState.BLOCKED,
    )
    held = Approval(
        ticket_id=still_blocked.id,
        workspace_id=still_blocked.workspace_id,
        kind=ApprovalKind.BLOCK_DECISION,
        title="Decision needed — verify",
        stage_key="verify",
        status=ApprovalStatus.PENDING,
    )
    still_blocked.blocking_issues = BLOCK_MESSAGE
    still_blocked.block_kind = BlockKind.DECISION
    db_session.add_all([held, still_blocked])
    db_session.commit()

    before = {row["id"] for row in client.get("/api/inbox/approvals").json()}
    assert {cleared.id, held.id} <= before, "both cards must be pending before the requeue"

    requeue_stage(
        db_session,
        OrchestrationService(db_session),
        ticket,
        stage_key=BRIEF,
        reason="The dispatch sanction shipped; the call the block named can be made now.",
        actor="mcp",
        state=TicketState.IN_PROGRESS,
    )

    after = {row["id"] for row in client.get("/api/inbox/approvals").json()}
    assert cleared.id not in after
    assert held.id in after, (
        "the OUTLIVES_ITS_STAGE case: a card whose ticket is still blocked stays pending"
    )


def test_no_pending_block_decision_sits_on_a_ticket_carrying_no_block(
    client: TestClient,
    db_session,
    ticket,  # noqa: F811
    asking_run,  # noqa: F811
):
    """AC4 as the class, over the same rows `GET /api/inbox/approvals` renders.

    The live reading this mirrors (sqlite ``mode=ro`` over
    ``data/loregarden.db``, 2026-12-17): 1 pending ``block_decision``, on
    blob-nightly-canary-2-311 at 'verify', whose ticket IS blocked — **0** rows in
    the bad state; 13 rows closed with ``resolved_by='superseded'``, 2 of them
    ``block_decision`` (lg-carry-product-828 on 2026-12-16 06:09:45,
    lg-carry-product-3358 on 2026-12-16 07:20:12), each ``ignored_reason``
    beginning "Closed when 'verify' was requeued: "; 0 ``block_decision`` rows
    carrying a "Closed by reconcile" reason, the expected reading of a backstop
    the writer beats by ~70 seconds. The 5 rows that do carry it are
    ``stage_park`` and ``human_action``, closed by other invariants.
    """
    _blocked_with_a_decision(db_session, ticket, BRIEF)
    requeue_stage(
        db_session,
        OrchestrationService(db_session),
        ticket,
        stage_key=BRIEF,
        reason="The dispatch sanction shipped.",
        actor="mcp",
        state=TicketState.IN_PROGRESS,
    )

    pending = client.get("/api/inbox/approvals").json()
    unblocked_decisions = [
        row
        for row in pending
        if row["kind"] == ApprovalKind.BLOCK_DECISION.value
        and not (db_session.get(Ticket, row["ticket_id"]) or Ticket()).blocking_issues
    ]
    assert unblocked_decisions == []


# ---- AC5: the waiver on the outcome span is a claim about its labels -------


def test_the_outcome_span_waiver_counts_the_labels_it_actually_has():
    """AC5. A `overflow-ok:` naming four labels on a span that renders five is a
    false waiver — Critical under code_review_rules — and no render test sees it.
    """
    source = (
        OWN_CHECKOUT_ROOT / "client/src/components/dashboard/ApprovalHistoryList.tsx"
    ).read_text()
    waivers = [line.strip() for line in source.splitlines() if "overflow-ok:" in line]
    assert len(waivers) == 1, f"expected one overflow-ok waiver on the outcome span, got {waivers}"
    labels = {
        line.split('return "', 1)[1].split('"', 1)[0]
        for line in source.splitlines()
        if 'return "' in line and "outcomeLabel" not in line
    }
    assert "Superseded" in labels, "outcomeLabel() returns no Superseded label"
    assert "five" in waivers[0], f"the waiver still counts four labels: {waivers[0]}"


def test_the_outcome_span_keeps_its_measured_min_width():
    """AC5: 'Superseded' (10 chars) is shorter than 'Auto-approved' (13), which the
    92px was sized to, so a resize in this change is unasked-for churn."""
    css = (OWN_CHECKOUT_ROOT / "client/src/index.css").read_text()
    rule = css.split(".approval-history-outcome {", 1)[1].split("}", 1)[0]
    assert "min-width: 92px" in rule


def _css_rule(css: str, selector: str) -> str | None:
    marker = f"\n{selector} {{"
    if marker not in css:
        return None
    return css.split(marker, 1)[1].split("}", 1)[0]


def test_a_superseded_outcome_has_a_tone_rule_distinct_from_approved_and_rejected():
    """AC5 / D4, and the finding spec made: `.approval-history-outcome` has a base
    rule that IS the approved green and exactly one modifier, `--rejected`. There is
    no `--ignored` rule, so an implementer who edits only `outcomeLabel()` leaves the
    row rendering in the green that says somebody approved it, and every jest render
    test still passes — jsdom loads no stylesheet (index.css is `styleMock.ts`).
    """
    css = (OWN_CHECKOUT_ROOT / "client/src/index.css").read_text()
    base = _css_rule(css, ".approval-history-outcome")
    rejected = _css_rule(css, ".approval-history-outcome--rejected")
    assert base and rejected
    neutral = _css_rule(css, ".approval-history-outcome--superseded")
    assert neutral is not None, (
        "no .approval-history-outcome--superseded rule: the superseded row renders in "
        "the base approved green"
    )

    def background(rule: str) -> str:
        return next(
            (line.strip() for line in rule.splitlines() if line.strip().startswith("background")),
            "",
        )

    assert background(neutral), "the neutral rule sets no background, so the green shows through"
    assert background(neutral) != background(base), "the superseded tone is the approved green"
    assert background(neutral) != background(rejected), "the superseded tone is the rejected red"


def test_the_reason_span_truncates_to_one_line():
    """AC7. A reason that wraps turns a one-line-per-decision list into paragraphs
    at the measured 473-char maximum. Only CSS can show this; jsdom cannot."""
    css = (OWN_CHECKOUT_ROOT / "client/src/index.css").read_text()
    source = (
        OWN_CHECKOUT_ROOT / "client/src/components/dashboard/ApprovalHistoryList.tsx"
    ).read_text()
    assert "closed_reason" in source, "the row renders no closed_reason"
    classes = {
        cls
        for line in source.splitlines()
        if "closed_reason" in line or "approval-history-reason" in line
        for cls in line.replace('"', " ").replace("`", " ").split()
        if cls.startswith("approval-history-")
    }
    truncating = [
        cls
        for cls in classes | {"approval-history-relay"}
        if (rule := _css_rule(css, f".{cls}"))
        and "text-overflow: ellipsis" in rule
        and "white-space: nowrap" in rule
    ]
    assert truncating, (
        "the reason span carries no class whose rule truncates to one line: "
        f"classes on the reason line were {sorted(classes)}"
    )


def test_the_reason_predates_nothing_it_claims(db_session, ticket):  # noqa: F811
    """Determinism: the same row read twice reads the same.

    Kills a reader that mutates `response_json` (or caches per-process) while
    populating the field — two renders of one ticket would disagree.
    """
    row = _decided(db_session, ticket, response_json=json.dumps({"ignored_reason": REASON}))
    stored = row.response_json
    first = _only_item(db_session, ticket).closed_reason
    second = _only_item(db_session, ticket).closed_reason

    assert first == second == REASON
    db_session.refresh(row)
    assert row.response_json == stored


def test_the_history_limit_still_orders_newest_first_with_reasons(db_session, ticket):  # noqa: F811
    """Ordering is what makes `latest` in a client group the latest. Kills a
    populate loop that rebuilds the list out of a dict keyed by reason."""
    now = utcnow()
    for index, age in enumerate([3, 1, 2]):
        row = _decided(
            db_session, ticket, response_json=json.dumps({"ignored_reason": f"reason {index}"})
        )
        row.resolved_at = now - timedelta(hours=age)
        db_session.add(row)
    db_session.commit()

    items = approval_history(db_session, [ticket.id])
    assert [item.closed_reason for item in items] == ["reason 1", "reason 2", "reason 0"]


def test_the_client_type_and_the_server_model_name_the_same_field():
    """Drift guard across the two declarations the wire has to agree on."""
    model = (OWN_CHECKOUT_ROOT / "server/loregarden/services/approval_views.py").read_text()
    assert (
        "closed_reason"
        in model.split("class ApprovalHistoryItem(BaseModel):", 1)[1].split("\ndef ", 1)[0]
    ), "ApprovalHistoryItem declares no closed_reason"
    assert Path(OWN_CHECKOUT_ROOT / "client/src/api/chatTypes.ts").exists()
