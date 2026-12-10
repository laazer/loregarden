"""No live workspace or open ticket pins a Codex model the account cannot run.

The writers refuse such a pin (`codex_model_availability`), but a pin that was
valid when it was saved goes bad without any write: Codex stopped serving
gpt-5.5 to ChatGPT accounts, and blobert's workspace pin then failed every Codex
stage on blob-sprite-studio-191 (lg-free-model-2915). So this reads the saved
pins against the account's current catalogue on every reconcile pass.

Reported, not repaired: which model a workspace should run is the operator's
choice. Chat, studio and planner sessions are left out: they pin a model for one
conversation, and the next save of that conversation is refused if it is stale.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket
from loregarden.models.domain.enums import DiscoveryStatus
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.cli_settings import parse_runtime_settings
from loregarden.services.codex_discovery import list_codex_models
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _saved_pins(session: Session) -> Iterator[tuple[str, str | None, str, str]]:
    """(subject id, ticket id, what holds it, pin) for every non-empty saved pin."""
    for workspace in active_workspaces(session):
        if workspace.codex_model:
            yield workspace.id, None, f"workspace '{workspace.slug}'", workspace.codex_model
    open_tickets = select(Ticket).where(col(Ticket.state).not_in(CLOSED_TICKET_STATES))
    for ticket in session.exec(open_tickets).all():
        overrides = (
            ("orchestration", ticket.orchestration_runtime_json),
            ("triage", ticket.triage_runtime_json),
        )
        for which, runtime_json in overrides:
            pin = parse_runtime_settings(runtime_json).codex_model
            if pin:
                yield ticket.id, ticket.id, f"ticket {ticket.external_id} ({which} runtime)", pin


def _detect(session: Session) -> list[Violation]:
    """`entered_at` is None: the pin went bad when Codex changed its catalogue,
    which no row records, so it is dated by the pass that sees it."""
    pins = list(_saved_pins(session))
    if not pins:
        return []
    answer = list_codex_models()
    if answer.status not in (DiscoveryStatus.FRESH, DiscoveryStatus.STALE):
        # Nothing is known about the pins yet. A probe still running settles
        # before the next pass; a catalogue that cannot be read says why.
        if answer.status == DiscoveryStatus.UNAVAILABLE:
            logger.warning("Cannot check %d saved Codex model pin(s): %s", len(pins), answer.detail)
        return []
    available = {model.slug for model in answer.found}
    return [
        Violation(
            subject_id=subject_id,
            ticket_id=ticket_id,
            entered_at=None,
            detail=f"{holder} pins Codex model {pin!r}, which the signed-in account cannot run",
        )
        for subject_id, ticket_id, holder, pin in pins
        if pin not in available
    ]


NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL = Invariant(
    name="no_pin_names_an_unavailable_codex_model",
    ticket="lg-free-model-2915",
    statement=(
        "no live workspace or open ticket pins a Codex model the signed-in Codex account cannot run"
    ),
    detect=_detect,
    repair=None,
    unrepaired_action=(
        "pick a Codex model the account lists, or the profile default, in the runtime "
        "settings of the workspace or ticket it names"
    ),
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 2),
    expected_because=(
        "Codex retires models from an account's catalogue without any write here, so a pin "
        "that was valid when saved goes bad on its own"
    ),
)
