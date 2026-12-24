"""Where a ticket's work has got to, the table it moves by, and its only writer.

A ticket's landing is three columns: `landed_sha` / `landed_branch` (the commit
the control plane merged it at, or published it from) and `on_base_sha` (the
base commit seen holding it). Five writers stamped them, each with its own
guard; `publish_tree` filed no receipt, and a re-landing kept the old delivery.
Now this module is their only writer (`test_landing_state.py::
test_no_module_writes_a_landing_directly`), in the `worktree_state` shape.

**The states**, read off the columns (`landing_state`):

==================  ==================================================
``unlanded``        no `landed_sha`, no `on_base_sha`
``landed``          a `landed_sha`; the base is not seen holding it
``delivered``       a `landed_sha`, and the base holds it
``delivered_only``  the base holds the work; no landing ran (a PR, by hand)
==================  ==================================================

**The table, and its writers**:

==================  ==================  =========================================
from                to                  writer
==================  ==================  =========================================
``unlanded``        ``landed``          `land` (`land_ticket`, `publish_tree`)
``landed``          ``landed``          `land`: a re-landing, or a republished tip
``delivered``       ``landed``          `land`: new work; the old delivery is not
                                        a fact about it, so it is cleared
``delivered_only``  ``landed``          `land`, the same
``landed``          ``delivered``       `deliver` (`base_delivery`,
                                        `delivery_record`)
``unlanded``        ``delivered_only``  `deliver` (`delivered_by_trailer`,
                                        `delivery_record`)
==================  ==================  =========================================

Every state may land; refused are a return to ``unlanded`` and a delivery
moved to another commit (written once). Rewriting what is recorded writes
nothing. `land` commits its receipt with the landing: the verdict it is handed,
or, with none on file, ``disabled``.
"""

from __future__ import annotations

import inspect
import json
from enum import Enum
from typing import TYPE_CHECKING

from loregarden.models.domain import Artifact, ArtifactKind, GateOutcome, Ticket
from loregarden.services.land_verify_inputs import InputParts, inputs_digest
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

if TYPE_CHECKING:
    from loregarden.services.land_verification import VerifyOutcome


class LandingState(str, Enum):
    UNLANDED = "unlanded"
    LANDED = "landed"
    DELIVERED = "delivered"
    DELIVERED_ONLY = "delivered_only"


_S = LandingState

#: Every legal move; see the module docstring for the writer behind each.
LANDING_TRANSITIONS: dict[LandingState, frozenset[LandingState]] = {
    _S.UNLANDED: frozenset({_S.LANDED, _S.DELIVERED_ONLY}),
    _S.LANDED: frozenset({_S.LANDED, _S.DELIVERED}),
    _S.DELIVERED: frozenset({_S.LANDED}),
    _S.DELIVERED_ONLY: frozenset({_S.LANDED}),
}


class IllegalLandingTransition(ValueError):
    """A move `LANDING_TRANSITIONS` does not allow. Nothing was written."""

    def __init__(
        self, *, ticket: Ticket, current: LandingState, target: LandingState, caller: str
    ) -> None:
        legal = sorted(state.value for state in LANDING_TRANSITIONS[current])
        super().__init__(
            f"ticket {ticket.external_id or ticket.id}: landing {current.value} -> "
            f"{target.value} is not a legal transition, refused for {caller}; "
            f"legal from {current.value}: {', '.join(legal) or 'nothing'}"
        )


def landing_state(ticket: Ticket) -> LandingState:
    if ticket.on_base_sha:
        return _S.DELIVERED if ticket.landed_sha else _S.DELIVERED_ONLY
    return _S.LANDED if ticket.landed_sha else _S.UNLANDED


def _check(ticket: Ticket, target: LandingState) -> None:
    current = landing_state(ticket)
    if target not in LANDING_TRANSITIONS[current]:
        caller = " <- ".join(info.frame.f_code.co_qualname for info in inspect.stack(0)[2:4])
        raise IllegalLandingTransition(ticket=ticket, current=current, target=target, caller=caller)


def land(
    session: Session,
    ticket: Ticket,
    *,
    sha: str,
    branch: str,
    source: str,
    target: str = "",
    verdict: tuple[str, VerifyOutcome] | None = None,
) -> bool:
    """Record ``ticket`` landed on ``branch`` at ``sha``, with its receipt. Commits.

    ``source`` and ``target`` are what merged into what, for the receipt;
    ``target`` defaults to ``branch``. ``verdict`` is a (candidate, outcome) not
    yet filed: `publish_tree` verifies the cut it pushes, not the tip it
    records. Returns whether anything was written: the landing on record is kept.
    """
    if (ticket.landed_sha, ticket.landed_branch) == (sha, branch):
        return False
    # No `_check`: every state may land (the table says so, and its test pins it).
    ticket.landed_sha = sha
    ticket.landed_branch = branch
    ticket.on_base_sha = ""
    session.add(ticket)
    if verdict is None and receipt_on_file(session, ticket, sha):
        session.commit()
        return True
    candidate, outcome = verdict or (sha, None)
    # One commit for the landing and its receipt: no crash leaves either alone.
    record_land_verification(
        session,
        ticket,
        branch=source,
        target=target or branch,
        candidate_sha=candidate,
        outcome=outcome,
        # A landing that went through: never a refusal, so nothing compares
        # its inputs. The verdict that let it through filed its own receipt,
        # with them, in `land_ticket._filing`.
        inputs={},
    )
    return True


def deliver(session: Session, ticket: Ticket, sha: str, *, commit: bool = True) -> bool:
    """Record the base holding ``ticket``'s work at ``sha``. Returns whether it wrote.

    The same commit again writes nothing; a different one is refused, because a
    delivery is written once. ``commit=False`` leaves a batch to its caller.
    """
    if ticket.on_base_sha == sha:
        return False
    target = _S.DELIVERED if ticket.landed_sha else _S.DELIVERED_ONLY
    _check(ticket, target)
    ticket.on_base_sha = sha
    session.add(ticket)
    if commit:
        session.commit()
    return True


#: The receipt's three verdict words, and the whole of the client contract:
#: `verdictTone` colours `passed` good (it is in `PASSING`) and `failed` bad (it
#: is in `FAILING`), and `disabled` falls through to warn — the right tone for a
#: landing nobody verified. Three, not four, because the client colours three;
#: `GateOutcome`'s fourth value survives in `content_json.outcome`.
RECEIPT_PASSED = "passed"
RECEIPT_FAILED = "failed"
RECEIPT_DISABLED = "disabled"

#: What `content_json.outcome` says for a landing that produced no verdict at
#: all: the target already held the branch, so there was no candidate merge for a
#: suite to run against and no suite ran. `disabled` by status, because nobody
#: verified it, and distinguishable here from a workspace that configured
#: nothing.
RECEIPT_ALREADY_CONTAINED = "already_contained"

#: Every `GateOutcome` value onto three words, and TOTAL on purpose: it is
#: subscripted, so a member missing here raises instead of filing a guess.
#: `SKIPPED` is `disabled` for the same reason as the no-verdict recording: no
#: suite ran, and nobody verified the landing.
#:
#: UNAVAILABLE is `failed` and not a word of its own: the land was refused
#: either way, so bad tone is right for both, and "the tests never ran" — which
#: routes to a different person than "the tests failed" — keeps its distinction
#: in `outcome` and `detail` rather than buying a fourth pill word the client
#: does not colour.
_RECEIPT_STATUS: dict[GateOutcome, str] = {
    GateOutcome.PASSED: RECEIPT_PASSED,
    GateOutcome.FAILED: RECEIPT_FAILED,
    GateOutcome.UNAVAILABLE: RECEIPT_FAILED,
    GateOutcome.TIMEOUT: RECEIPT_FAILED,
    GateOutcome.DISABLED: RECEIPT_DISABLED,
    GateOutcome.SKIPPED: RECEIPT_DISABLED,
}


def record_land_verification(
    session: Session,
    ticket: Ticket,
    *,
    branch: str,
    target: str,
    candidate_sha: str,
    outcome: VerifyOutcome | None,
    inputs: InputParts,
    tips: tuple[str, str] | None = None,
) -> Artifact:
    """File the one row that answers "was a suite run against this landing?" (1419).

    One per verdict, and one for each landing `land` records with none on file.
    `outcome=None` is a landing that produced no verdict at all. The title and
    `content_json.status` carry the same three words so the Title column, the
    Outputs tab's `matches()` search and `reportVerdict`'s pill all read it
    without a client change; `stage_key` is the other key `reportVerdict`
    requires, and without both it renders nothing. The body carries the FULL
    output, never the inline excerpt `_trailing` cuts for the block message —
    the operator already has those twenty lines there.

    ``tips`` is the (target, source) pair the candidate merged, recorded here
    because nothing references a refused candidate, so `git gc` prunes it and
    `landing_refused.candidate_tips` can no longer read its parents. Without the
    pair on the receipt, a pruned refusal reads as "unknown tips" and the
    landing is retried at the same tips forever — defect 2284 again, measured on
    2026-12-22 as 13,774 warnings and a capacity queue full of re-runs. The two
    keys are deliberately NOT added to
    `land_verification_receipt_writer._SERVICE_WRITTEN_RECEIPT_KEYS`: that set
    is a forgery discriminator over every receipt ever written, and a key added
    today would report every older receipt as a forgery.

    ``inputs`` is what the verdict depended on besides the tips
    (`land_verify_inputs`), required so no writer can file a refusal that
    stands on tips alone: `landing_refused` lets a refusal stand only while the
    inputs read now digest the same. The parts are kept beside the digest so a
    person can see which input moved. The same exemption from the key set
    applies.
    """
    status = _RECEIPT_STATUS[outcome.outcome] if outcome is not None else RECEIPT_DISABLED
    receipt = Artifact(
        ticket_id=ticket.id,
        kind=ArtifactKind.LAND_VERIFICATION,
        title=f"Land verification — {status} — {branch}",
        content_json=json.dumps(
            {
                "status": status,
                "stage_key": ticket.workflow_stage_key,
                "outcome": (
                    outcome.outcome.value if outcome is not None else RECEIPT_ALREADY_CONTAINED
                ),
                "branch": branch,
                "target": target,
                "candidate_sha": candidate_sha,
                # "" when the caller had no repository to read the candidate's
                # parents from, which `landing_refused` reads as "not recorded"
                # and falls back to the commit for.
                "target_sha": tips[0] if tips else "",
                "source_sha": tips[1] if tips else "",
                # "" when nothing was verified: a landing with no inputs is no
                # refusal, and `landing_refused` never lets "" stand.
                "inputs": inputs_digest(inputs) if inputs else "",
                "input_parts": inputs,
                "command": outcome.command if outcome is not None else "",
                # None, never 0: nothing exited, and a 0 here would read as a
                # clean run in the one field an operator checks first.
                "exit_code": outcome.exit_code if outcome is not None else None,
                "output": outcome.output if outcome is not None else "",
            }
        ),
    )
    session.add(receipt)
    session.commit()
    return receipt


def receipt_on_file(session: Session, ticket: Ticket, candidate_sha: str) -> bool:
    """Whether a receipt about exactly ``candidate_sha`` is already filed for ``ticket``.

    A landing whose first pass filed its verdict and then died past the ref move
    is re-landed as already contained, with the very commit that verdict was
    about (lg-workflow-integrity-3253). `land` asks this before filing a
    `disabled` row for it, so the passing verdict stays the landing's answer.
    """
    bodies = session.exec(
        select(Artifact.content_json).where(
            col(Artifact.ticket_id) == ticket.id,
            col(Artifact.kind) == ArtifactKind.LAND_VERIFICATION,
        )
    ).all()
    return any(_receipt_candidate(body) == candidate_sha for body in bodies)


def _receipt_candidate(body: str | None) -> str:
    """The commit a receipt body is about; "" for a body that names none.

    An unreadable body is about no commit, and that is an answer rather than a
    failure: `land_verification_receipt_is_service_written` reports such a row.
    """
    try:
        return _ReceiptSubject.model_validate_json(body or "").candidate_sha
    # silent-ok: an unreadable body names no commit; the writer invariant reports it
    except ValidationError:
        return ""


class _ReceiptSubject(BaseModel):
    """The one receipt key `receipt_on_file` reads."""

    candidate_sha: str = ""
