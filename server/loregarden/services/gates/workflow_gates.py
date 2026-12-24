"""The workflow-level gate commands a ticket's transitions run.

A workflow's `gate_commands` run on every handoff of that workflow, whatever the
stage, so a stage added later is gated without being edited. They resolve from
the template version the ticket is pinned to, as its stages do
(`workflow_loader.get_template_gate_commands_at_version`).
"""

from __future__ import annotations

import logging

from loregarden.core.workflow_loader import get_template_gate_commands_at_version
from loregarden.models.domain import Ticket, WorkflowInstance, WorkflowTemplate
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def workflow_gate_commands_for(session: Session, ticket: Ticket) -> list[str]:
    """The workflow-level gate commands for `ticket`'s workflow, or [] when it has none.

    A ticket with no workflow instance has no workflow to gate it: that is the
    empty answer, not a failure. An instance naming a template that is gone is a
    failure, logged at warning, since its stages cannot resolve either and the
    run fails louder elsewhere.
    """
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).first()
    if instance is None:
        return []
    template = session.get(WorkflowTemplate, instance.template_id)
    if template is None:
        logger.warning(
            "Ticket %s's workflow instance names template %s, which is missing; "
            "running no workflow-level gate commands",
            ticket.external_id or ticket.id,
            instance.template_id,
        )
        return []
    return get_template_gate_commands_at_version(session, template, instance.template_version)
