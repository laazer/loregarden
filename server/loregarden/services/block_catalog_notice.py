"""Recording that a `ui-design` pass's component check examined nothing.

`look_up_blocks` tells four outcomes apart and writes the reason it could not
look (897's C7). `ux_answers._catalog_undecided` then dropped that reason on the
floor: deciding NOT to hold the stage on an unreadable library is right — an
agent cannot fix a library it cannot see — but the refusal to run was
unobservable, so on any machine or CI job without the `lore-eden` workspace row
a `ui-design` stage passed a component check that examined zero blocks and
nothing anywhere said so. Examined-and-found-nothing and examined-nothing were
indistinguishable from outside AND from inside.

**The row is a notice, not a failure, and the stage still passes.** Three
channels were available and two of them lie:

- the verdict cannot carry it — `stage_verdict.derive_verdict` drops every
  PASS-outcome signal from `producers` and empties `unresolved` on PASS, so a
  non-holding `detail` reaches nothing;
- `ticket.blocking_issues` is the only pass-time text channel in the writers,
  and a note there on a PASSING stage renders in the workflow pane as a block —
  the exact confusion `db/versions/handoff_notice_kind.py` was written to undo.

So it is an artifact of its own kind, on `ArtifactKind.HANDOFF_NOT_VALIDATED`'s
precedent: a check nobody ran reads as one that passed unless the record says
otherwise.

**Pull-only.** No toast, no inbox card, no `event_hub` notification beyond the
row's own creation event. It is found by opening the Outputs tab, filtering its
Kind list, or grepping the stage log for `block_catalog_lookup`'s warning. A
notification channel for "a check did not run" needs its own firing threshold
and is a larger decision than this.

`write_artifact` directly rather than `OrchestrationCallbackService`: the
callbacks reach `stage_verdict`, which reads `ux_answers`, which calls this —
importing them here would close that cycle.
"""

from __future__ import annotations

import json

from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.models.domain import AgentRun, Artifact, ArtifactKind, Ticket
from loregarden.services.artifact_write import write_artifact
from loregarden.services.block_catalog_lookup import LIBRARY_LEG
from sqlmodel import Session, select

#: The stage whose pass this notice is about. The component check runs from
#: `missing_ux_answers`, which is handed the agent id and not the stage key, so
#: the key is named here rather than threaded through four verdict writers to
#: carry one string the agent id already implies.
UI_DESIGN_STAGE_KEY = "ui-design"

#: D5, verbatim. The meaning sits in the first clause because `.out-title-text`
#: is `white-space: nowrap` with an ellipsis, so everything after the em dash may
#: be cut at a narrow column.
NOTICE_TITLE = "Component set not checked — the shared block library could not be read"

#: D8: ONE remedy destination for all three could-not-look arms. `/workspaces`
#: is where `lore-eden` and its `repo_path` are registered, which resolves the
#: absent row and the bad path, and is adjacent for an unreadable file under a
#: correct path. Three strings that resolve to the same screen are three strings
#: to drift, and the arm-specific truth is carried verbatim in `reason` directly
#: below this note.
NOTICE_NOTE = (
    "Nothing is wrong with this ticket. The check that resolves this design output's "
    "`standard_components` against the shared block library did not run, so the stage "
    "passed without examining a single block — which is not the same as examining the "
    "library and finding nothing over the same ground. Register `lore-eden` and its "
    "`repo_path` at [/workspaces](/workspaces) and the check runs on the next pass. "
    "The reason below is the library query's own words for which of those is missing."
)


#: `Session.info` key a session that can only read carries. Deriving a verdict files the
#: notice below, and the stage-report `Stop` hook derives one on a read-only database.
READ_ONLY = "read_only"


def record_component_set_not_checked(
    session: Session, ticket: Ticket, reason: str
) -> Artifact | None:
    """File the notice for `ticket`, once per `ui-design` pass. None if already filed,
    or if ``session`` can only read (the verdict after the run files it then).

    D7's dedupe key is the PRODUCING RUN, not the ticket and not the reason text.
    A claimed pass derives the verdict two or three times (`orchestration_callbacks`,
    `run_report_settlement` twice, `parallel_stage`) and `write_artifact` has no
    upsert, so an undeduped writer files a row per derivation — a count an
    operator reads as "this happened three times" when it happened once is a new
    lie in place of the old silence. Keying on the reason instead would collapse
    two different arms inside one pass and drop one arm across two passes; the
    key is the pass.
    """
    if session.info.get(READ_ONLY):
        return None
    run_id = _producing_run_id(session, ticket)
    already = session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == ArtifactKind.COMPONENT_SET_NOT_CHECKED.value,
            Artifact.run_id == run_id,
        )
    ).first()
    if already is not None:
        return None
    return write_artifact(
        session,
        ticket,
        Artifact(
            ticket_id=ticket.id,
            run_id=run_id,
            kind=ArtifactKind.COMPONENT_SET_NOT_CHECKED,
            title=NOTICE_TITLE,
            # D6: exactly these five keys, and no `status`. `reportVerdict`
            # (client/src/lib/ticketTimeline.ts) returns a verdict for ANY body
            # carrying both `status` and `stage_key`, which paints a VerdictPill
            # on a stage that passed. `held` is the BOOLEAN false: the string
            # "false" is truthy to every reader that tests it.
            content_json=json.dumps(
                {
                    "note": NOTICE_NOTE,
                    "reason": reason,
                    "stage_key": UI_DESIGN_STAGE_KEY,
                    "held": False,
                    "leg": LIBRARY_LEG,
                }
            ),
        ),
    )


def _producing_run_id(session: Session, ticket: Ticket) -> str | None:
    """The newest `ui-design` run of this ticket by the design agent, or None.

    `parallel_stage.latest_member_run`'s own pattern. The newest run of the
    ticket outright would be whatever ran last — the implementer, the reviewer —
    so the notice would name a run that never read the catalog and the dedupe
    would key on a stranger.

    `None` when nothing resolves (an out-of-band or unit-test call), never `""`:
    `Artifact.run_id` is a nullable FK to `agent_runs.id`, and the empty string
    violates it. Every run-less write therefore collapses to a single row.
    """
    run = session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == UI_DESIGN_STAGE_KEY,
            AgentRun.agent_id == UI_DESIGN_AGENT_ID,
        )
        .order_by(AgentRun.created_at.desc())
    ).first()
    return run.id if run is not None else None
