"""What a run's filing is before it becomes a ticket: a repeat, and whose work it is.

Two facts about a finding are decidable when it is filed, and both used to be
left for later, where nothing decided them.

**A repeat.** Reviewers file what they see, and each sees only its own run. Of
the 305 findings filed by 2026-12-17, one defect (the TypeScript gates checking
nothing once work is committed) was filed nine times, each one deferred into
the backlog on its own. A filing whose title and description read like an open
ticket's (`finding_similarity`, at `DUPLICATE_THRESHOLD`) is refused with the
matches listed. The filing agent decides: the same defect is recorded on the
open ticket as an occurrence (`record_occurrence`), and a different one is filed
again naming the matches it differs from and how.

**Own work.** A finding that names a file its source ticket's runs changed is
about work that ticket just built. 160 of the 305 did, and 62 of those were
deferred, so their tickets shipped with defects spec had been told about. The
paths are recorded on the finding (`TicketDiscovery.own_work_paths_json`); the
scope round shows them and refuses to defer such a finding while it can still
be amended (`scope_round`).

A path decides nothing on its own when it is generic (`GENERIC_NAMES`) or one
that many tickets change (`HOT_FILE_TICKETS` in `HOT_WINDOW_DAYS`): the
registry modules every invariant ticket touches say nothing about ownership.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from loregarden.models.domain import AgentRun, RunStatus, Ticket, TicketDiscovery, Workspace, utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.finding_similarity import SimilarityIndex
from loregarden.services.finding_split import check_split
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Scored against the 305 findings filed by 2026-12-17: at 0.4, 12 of the 13
#: later copies of known duplicates scored their earlier copy first and above it,
#: and 49 of the other 292 filings would have been asked, about half of them
#: duplicates nobody had labelled. At 0.3 all 13 are caught but 96 are asked.
DUPLICATE_THRESHOLD = 0.4
MAX_MATCHES = 3

HOT_FILE_TICKETS = 15
HOT_WINDOW_DAYS = 60
GENERIC_NAMES = frozenset(
    {
        "__init__.py",
        "conftest.py",
        "enums.py",
        "schemas.py",
        "tables.py",
        "index.ts",
        "index.tsx",
        "types.ts",
        "utils.ts",
    }
)
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|tsx?|cjs|css|sh|yaml|json))\b")
_PATHS = TypeAdapter(list[str])


class LikelyDuplicate(ValueError):
    """A filing that reads like an open ticket, refused until the filer says which it is."""


@dataclass(frozen=True)
class Match:
    ticket: Ticket
    score: float

    def line(self) -> str:
        return (
            f"- {self.ticket.external_id} ({self.ticket.state.value}, similarity "
            f"{self.score:.2f}): {self.ticket.title}"
        )


def _lineage(session: Session, ticket_id: str) -> set[str]:
    """The source ticket and its ancestors: a finding reads like the work it is about."""
    ids: set[str] = set()
    current = session.get(Ticket, ticket_id)
    while current is not None and current.id not in ids:
        ids.add(current.id)
        current = (
            session.get(Ticket, current.parent_ticket_id) if current.parent_ticket_id else None
        )
    return ids


def likely_duplicates(
    session: Session,
    run: AgentRun,
    *,
    workspace_id: str,
    title: str,
    description: str,
    siblings_too: bool = True,
) -> list[Match]:
    """Open tickets in the workspace this filing reads like, best first.

    ``siblings_too=False`` leaves out the other findings filed against the same
    source, for a piece split off its scope.
    """
    excluded = _lineage(session, run.ticket_id)
    if not siblings_too:
        excluded |= set(
            session.exec(
                select(TicketDiscovery.filed_ticket_id).where(
                    TicketDiscovery.source_ticket_id == run.ticket_id
                )
            ).all()
        )
    pool = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == workspace_id,
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
    ).all()
    by_id = {t.id: t for t in pool if t.id not in excluded}
    index = SimilarityIndex((t.id, t.title, t.description or "") for t in by_id.values())
    return [
        Match(by_id[key], score)
        for score, key in index.nearest(title, description, limit=MAX_MATCHES)
        if score >= DUPLICATE_THRESHOLD
    ]


def refuse_likely_duplicate(matches: list[Match], distinct_from: list[str], reason: str) -> None:
    """Refuse a filing that matches an open ticket the filer has not ruled out, with a reason."""
    named = {ref.strip() for ref in distinct_from if ref.strip()}
    open_matches = [m for m in matches if not {m.ticket.id, m.ticket.external_id} & named]
    if not open_matches and (not matches or reason.strip()):
        return
    listed = "\n".join(m.line() for m in matches)
    raise LikelyDuplicate(
        "Nothing was filed: this reads like a ticket already open.\n"
        f"{listed}\n"
        "If it is the same defect, add what you saw to that ticket with "
        "loregarden_record_occurrence (ticket_id, evidence): no new ticket is filed, and a "
        "defect seen again rises in priority. If it is a different defect, file it again with "
        "distinct_from naming every ticket above and distinct_reason saying how it differs."
    )


def _hot_paths(session: Session) -> set[str]:
    since = utcnow() - timedelta(days=HOT_WINDOW_DAYS)
    touched: dict[str, set[str]] = defaultdict(set)
    for ticket_id, raw in _changed_rows(session, since=since):
        for path in raw:
            touched[path].add(ticket_id or "")
    return {path for path, tickets in touched.items() if len(tickets) >= HOT_FILE_TICKETS}


def _changed_rows(
    session: Session, *, since: datetime | None = None, ticket_id: str | None = None
) -> list[tuple[str | None, list[str]]]:
    query = select(AgentRun.ticket_id, AgentRun.run_code, AgentRun.changed_paths_json).where(
        col(AgentRun.status) == RunStatus.SUCCEEDED
    )
    if since is not None:
        query = query.where(col(AgentRun.created_at) >= since)
    if ticket_id is not None:
        query = query.where(AgentRun.ticket_id == ticket_id)
    rows = []
    for owner, run_code, raw in session.exec(query).all():
        try:
            rows.append((owner, _PATHS.validate_json(raw or "[]")))
        except ValidationError:
            logger.warning("run %s has unreadable changed_paths_json", run_code)
    return rows


def own_work_paths(session: Session, run: AgentRun, *, title: str, description: str) -> list[str]:
    """The files this finding names that its source ticket's runs changed, sorted."""
    changed: set[str] = set()
    for _, paths in _changed_rows(session, ticket_id=run.ticket_id):
        changed.update(paths)
    if not changed:
        return []
    changed -= _hot_paths(session)
    owned: set[str] = set()
    for named in set(_PATH.findall(f"{title}\n{description}")):
        if "/" in named:
            owned.update(c for c in changed if c == named or c.endswith("/" + named))
        elif named not in GENERIC_NAMES:
            same_name = [c for c in changed if c.rsplit("/", 1)[-1] == named]
            if len(same_name) == 1:
                owned.add(same_name[0])
    return sorted(owned)


def paths_json(paths: list[str]) -> str:
    return json.dumps(paths)


@dataclass(frozen=True)
class Intake:
    """What the filing check found, written onto the finding's discovery row."""

    own_work_paths: list[str]
    distinct_from: list[str]
    distinct_reason: str
    #: Which of the source's own scope this carries, when a scope-writing role
    #: split it off (`finding_split`); "" for a finding.
    split_scope: str = ""
    #: Whether the filer saw it live; None for a split piece, which is scope, not a defect.
    observed: bool | None = None
    #: The evidence it named, or its words saying it was reasoned.
    observation: str = ""


@dataclass(frozen=True)
class Filing:
    """What a run's filing says, as far as the intake check reads it."""

    workspace_slug: str
    title: str
    description: str
    distinct_from: list[str]
    distinct_reason: str
    split_from_scope: str = ""
    observation: str = ""


#: What a filer writes in `observation` when it reasoned the defect out of code
#: and saw nothing live. Any observation saying "reasoned" or "not observed" reads the same.
REASONED = "reasoned, not observed"


class ObservationMissing(ValueError):
    """A run's finding that does not say whether anything live showed it."""


def read_observation(raw: str) -> tuple[bool, str]:
    """``(observed, text)`` from a filing's ``observation``. Raises `ObservationMissing`.

    A filer that names evidence observed the defect; one that says it reasoned
    did not. Saying nothing is refused: the default would decide where the
    finding lands, and the filer is the only one who knows.
    """
    text = raw.strip()
    if not text:
        raise ObservationMissing(
            "Nothing was filed: a finding must say in `observation` what shows it is live "
            "(a run id, a row id, a PR, a log line) or say `reasoned, not observed` if you "
            "reasoned it from code. A reasoned finding is filed in the workspace's "
            "'Findings to triage' milestone, and enters a milestone only on a person's decision."
        )
    low = text.lower()
    return not ("reasoned" in low or "not observed" in low), text


def intake_filing(session: Session, run: AgentRun, filing: Filing) -> Intake:
    """Check a run's filing before anything is written. Raises `LikelyDuplicate`.

    Compared within the workspace the filing names. A slug that names none is
    refused by `TicketService.create_ticket` right after this; until then the
    run's own ticket's workspace stands in, so the check still runs.
    """
    split_scope = check_split(session, run, filing.split_from_scope)
    # A split piece is its source's own scope, not a claim about a defect.
    observed, observation = (None, "") if split_scope else read_observation(filing.observation)
    named = session.exec(
        select(Workspace).where(Workspace.slug == filing.workspace_slug.strip())
    ).first()
    source = session.get(Ticket, run.ticket_id)
    workspace_id = named.id if named else (source.workspace_id if source else "")
    matches = likely_duplicates(
        session,
        run,
        workspace_id=workspace_id,
        title=filing.title,
        description=filing.description,
        # Pieces split off one source read alike, and are not each other's repeats.
        siblings_too=not split_scope,
    )
    refuse_likely_duplicate(matches, filing.distinct_from, filing.distinct_reason)
    return Intake(
        own_work_paths=own_work_paths(
            session, run, title=filing.title, description=filing.description
        ),
        distinct_from=[m.ticket.external_id for m in matches],
        distinct_reason=filing.distinct_reason.strip() if matches else "",
        split_scope=split_scope,
        observed=observed,
        observation=observation,
    )
