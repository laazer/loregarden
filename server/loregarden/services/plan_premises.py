"""A plan checks what its ticket claims before anything is built on it.

A ticket's description is written once and believed by every later stage.
blob-sprite-studio-218 said the editor API listens on 127.0.0.1; its launch
script binds 0.0.0.0, so the fix it specified would have left the API open to
the network. The plan is the first stage to read the code, so it is where a
claim is checked, and a false one is corrected on the ticket, because later
stages read the ticket and not the plan's footnotes.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.reference_survey.scope_share import survey_share
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError
from sqlmodel import Session

PREMISES_FIELD = "premises_checked"


class PlanPremiseError(ValueError):
    """A plan rests on a ticket nobody checked, or leaves a false claim standing on it."""


class CheckedPremise(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    #: What the ticket says, in its words.
    claim: str
    #: Where it was checked: file:line, a command, a query.
    checked: str
    holds: bool
    #: For a false claim, the sentence now on the ticket that corrects it.
    correction: str = ""


class _ScopeStatement(BaseModel):
    """The one field of a plan this check reads; the rest of the plan is ignored."""

    model_config = ConfigDict(str_strip_whitespace=True)

    survey_scope: str = ""


_PREMISES = TypeAdapter(list[CheckedPremise])

_HINT = (
    f"a plan must list the ticket's claims about the code that it checked, as {PREMISES_FIELD}: "
    '[{"claim": "the API binds 127.0.0.1", "checked": "web/start.sh:34", "holds": false, '
    '"correction": "start.sh binds 0.0.0.0"}]. Check the ones the approach rests on; for new '
    "work, that it does not exist yet is one"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def validate_plan_premises(ticket: Ticket, content: dict) -> list[CheckedPremise]:
    """The claims a plan checked, or raise `PlanPremiseError`.

    A claim that does not hold must already be corrected on the ticket: its
    `correction` has to appear in the description or a criterion.
    """
    try:
        premises = _PREMISES.validate_python(content.get(PREMISES_FIELD))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or PREMISES_FIELD
        raise PlanPremiseError(f"{_HINT}; {where}: {first['msg']}") from exc
    if not premises or any(not p.claim or not p.checked for p in premises):
        raise PlanPremiseError(f"{_HINT}; every entry needs a claim and where it was checked")
    on_ticket = _flat(
        "\n".join([ticket.description or "", *load_criteria(ticket.acceptance_criteria_json)])
    )
    for premise in premises:
        if premise.holds:
            continue
        if not premise.correction or _flat(premise.correction) not in on_ticket:
            raise PlanPremiseError(
                f"the claim {premise.claim!r} does not hold, and the ticket does not say so. "
                "Correct the description or criterion with loregarden_update_ticket, then attach "
                "the plan with `correction` set to the sentence you wrote there"
            )
    return premises


def validate_survey_scope(session: Session, ticket: Ticket, content: dict) -> None:
    """A ticket surveys outgrew is not planned until the plan says what it kept.

    This is how the tickets already outgrown are repaired: one at a time, by the
    planner that has read them, not by a sweep that cannot tell which criteria matter.
    """
    share = survey_share(session, ticket)
    if not share.outgrown:
        return
    if _ScopeStatement.model_validate(content).survey_scope:
        return
    raise PlanPremiseError(
        f"surveys have added {share.from_surveys} acceptance criteria to this ticket, more than "
        f"the {share.own} of its own. Keep the ones its description asks for, move the rest to a "
        "follow-up ticket (loregarden_create_ticket, then loregarden_update_ticket here), and "
        f"attach the plan with survey_scope: which you kept and why, and the ticket the rest "
        "went to"
    )
