"""Which open tickets in a landing tree claim the same files.

Sibling tickets land on one integration branch, and when two of them edit the
same file the second to land conflicts. Over 60 days of live runs (2026-11-19)
`land_ticket.py` conflicted 11 times on the integration branch, and it was the
file that sibling tickets 782 and 801 were both editing while running at the
same time. Neither of their agents could know the other existed.

A ticket's claims come from three places, and only the last is a row of its own:

- **observed**: a path in any of the ticket's runs' `changed_paths_json`;
- **planned**: a path named in the newest plan artifact's `modules_touched`,
  unless the ticket has a `no_diff_reason` (it writes nothing here);
- **declared**: a path an agent named mid-run with `loregarden_claim_paths`
  (`DeclaredPathClaim`), the one source nothing else records.

For one path, observed outranks declared, which outranks planned: a fact over an
intent over a prediction. There is nothing to release on landing, and nothing to
drift out of step with the runs: a ticket stops claiming anything the moment it
lands or closes, because only open, unlanded tickets are read.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from loregarden.agents.plan_context import newest_plan
from loregarden.models.domain import (
    AgentRun,
    DeclaredPathClaim,
    Ticket,
    WorkItemType,
)
from loregarden.models.domain.path_claim_enums import (
    ClaimDropReason,
    ClaimOutcome,
    PathClaimSource,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.hierarchy_service import descendants_by_root
from loregarden.services.tree_root import subtree_root
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_CHANGED_PATHS = TypeAdapter(list[str])
#: The leading path-shaped token of a `modules_touched` entry. Planners annotate
#: entries ("client/src/lib/approvals.ts — the grouping logic", "x.py (new)"),
#: so only the first token is the path.
_LEADING_PATH = re.compile(r"[\w@./-]+")


#: A plan's `modules_touched` as the plan skill asks for it: a list of paths.
_PLANNED_FILES = TypeAdapter(list[str])
#: The other shape planners write: a count summary (`{"new": 3, "edited": 10}`),
#: which names no file and so predicts nothing.
_PLANNED_COUNTS = TypeAdapter(dict[str, int])
#: The most paths one `loregarden_claim_paths` call may declare. A claim is a
#: warning to siblings; a list longer than this warns about everything.
MAX_DECLARED_PATHS = 25


#: What each cause says, in the domain unit — plans, runs, files, siblings.
#: Read by the park's `impact`, the agent's prompt block and the card, so the
#: sentence a surface shows is the one the result carried rather than a
#: module-level default that reads the same whichever cause fired.
DROP_CAUSE_TEXT: Mapping[ClaimDropReason, str] = MappingProxyType(
    {
        ClaimDropReason.PLAN_NAMES_NO_FILES: (
            "a plan that names no file it will touch, so it predicts nothing"
        ),
        ClaimDropReason.PLAN_SHAPE_UNKNOWN: (
            "a plan whose modules_touched is a shape nothing here knows"
        ),
        ClaimDropReason.PLAN_IS_COUNT_SUMMARY: (
            "a plan whose modules_touched is a count summary, which names no file"
        ),
        ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH: (
            "a plan whose every modules_touched entry is prose rather than a path"
        ),
        ClaimDropReason.PLAN_CONTENT_UNREADABLE: (
            "a plan artifact whose stored body is not a readable plan"
        ),
        ClaimDropReason.RUN_PATHS_UNREADABLE: (
            "a run whose recorded changed files could not be read"
        ),
        ClaimDropReason.SIBLING_ENUMERATION_FAILED: (
            "the open tickets in this landing tree could not be listed"
        ),
    }
)


def describe_drops(drops: Mapping[ClaimDropReason, int]) -> str:
    """The causes a read carried, as one clause, ordered so two reads compare."""
    return "; ".join(
        DROP_CAUSE_TEXT[reason] if count == 1 else f"{DROP_CAUSE_TEXT[reason]}, {count} times"
        for reason, count in sorted(drops.items(), key=lambda item: item[0].value)
    )


class PlanFilesMissingError(ValueError):
    """A plan names no file it will touch, so no sibling can be warned about it."""


@dataclass(frozen=True)
class PathClaim:
    path: str
    source: PathClaimSource


@dataclass(frozen=True)
class SiblingOverlap:
    """An open ticket in the same landing tree, and its claims that overlap ours."""

    sibling: Ticket
    shared: tuple[PathClaim, ...]


def _refuse_a_verdict_its_rows_deny(
    *,
    outcome: ClaimOutcome,
    rows: int,
    drops: Mapping[ClaimDropReason, int],
    measured: bool,
) -> None:
    """Raise unless ``outcome`` is a verdict the rows and drops can support.

    The policy is the type: an UNAVAILABLE is unconstructible as an EMPTY, so
    no consumer can read "could not tell" as "nothing there" however it
    branches. The same four rules hold for both results.
    """
    for reason, count in drops.items():
        if count < 1:
            raise ValueError(
                f"drop count {count} for {reason.value}: a cause that did not fire is "
                "absent, never present-and-zero"
            )
    if (outcome is ClaimOutcome.FOUND) != (rows > 0):
        raise ValueError(
            f"{outcome.value} carrying {rows} rows: FOUND means rows were found, and "
            "rows found mean FOUND"
        )
    if outcome is ClaimOutcome.EMPTY:
        if drops:
            raise ValueError(
                f"{outcome.value} carrying {len(drops)} drop causes: a zero computed with "
                "something unread is UNAVAILABLE, not a trustworthy zero"
            )
        if not measured:
            raise ValueError(
                "EMPTY with an uncounted sibling total: a real zero is a measurement, and "
                "nobody can assert one without having counted what it was compared against"
            )
    if outcome is ClaimOutcome.UNAVAILABLE and not drops and measured:
        raise ValueError(
            "UNAVAILABLE carrying neither a drop cause nor an uncounted total: an "
            "unavailable that says nothing is the silence this type removes, renamed"
        )


@dataclass(frozen=True)
class ClaimsRead:
    """Every path one ticket claims, beside whether that answer is known.

    `claims` is the answer, `outcome` is the verdict on it, and `drops` itemises
    what went unread, by cause, recorded at the branch that dropped it. A cause
    that did not fire is absent, so `reason in drops` means what it says.
    """

    claims: Mapping[str, PathClaimSource]
    outcome: ClaimOutcome
    drops: Mapping[ClaimDropReason, int]

    def __post_init__(self) -> None:
        # Copied behind a proxy: a `Mapping` field on a frozen dataclass is not
        # deeply immutable, and one consumer mutating another's drops changes
        # an aggregate under a reader that already rendered it.
        object.__setattr__(self, "claims", MappingProxyType(dict(self.claims)))
        object.__setattr__(self, "drops", MappingProxyType(dict(self.drops)))
        _refuse_a_verdict_its_rows_deny(
            outcome=self.outcome, rows=len(self.claims), drops=self.drops, measured=True
        )


@dataclass(frozen=True)
class OverlapRead:
    """The sibling comparison: who overlaps, and what the comparison could not see.

    `drops` holds the SIBLINGS' dropped claims; this ticket's own stay on
    `ours.drops`. Conflating them makes a caveat count this ticket's missing
    plan as a sibling's.
    """

    overlaps: tuple[SiblingOverlap, ...]
    outcome: ClaimOutcome
    drops: Mapping[ClaimDropReason, int]
    ours: ClaimsRead
    #: Open siblings the comparison ran against. `None` when the enumeration
    #: failed: `0` means this ticket has no open siblings, which is a fact.
    siblings_considered: int | None
    #: Of those, how many claimed no file at all. `None` for the same reason.
    siblings_contributing_no_claims: int | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "drops", MappingProxyType(dict(self.drops)))
        _refuse_a_verdict_its_rows_deny(
            outcome=self.outcome,
            rows=len(self.overlaps),
            drops=self.drops,
            measured=self.siblings_considered is not None,
        )

    def nothing_to_order(self) -> OverlapRead:
        """This read, with its verdict EMPTY by policy rather than by count.

        For the ordering caller, where "the ticket has already written" and
        "every overlap is already ordered" are answers and not failures. The
        drops go with the verdict, because EMPTY asserts a trustworthy zero:
        the partial read that produced it is disclosed by the surfaces that
        read the overlap itself.
        """
        return OverlapRead(
            overlaps=(),
            outcome=ClaimOutcome.EMPTY,
            drops={},
            ours=self.ours,
            siblings_considered=self.siblings_considered or 0,
            siblings_contributing_no_claims=self.siblings_contributing_no_claims or 0,
        )


def sibling_overlaps(session: Session, ticket: Ticket) -> OverlapRead:
    """Open siblings whose claimed files overlap the files ``ticket`` claims.

    Siblings are the other open, unlanded tickets under the same landing-tree
    root, excluding ``ticket``'s own ancestors and descendants: their work
    contains this ticket's or is contained by it, so it cannot conflict with it.
    A ticket that has been split into children is not a sibling either: its
    work is its children's, each listed on its own, and its own plan's files
    would otherwise count every one of them twice.

    The verdict is the point. EMPTY is a measured zero: both sides were read
    and the files do not meet. UNAVAILABLE is every other zero — our own claims
    could not be read, a sibling's were dropped and nothing was found, or the
    tree could not be listed — and no consumer may take it for independence.
    """
    ours = ticket_claims(session, ticket)
    try:
        siblings = _open_siblings(session, ticket)
        by_sibling, drops = _sibling_claims(session, siblings)
    except Exception:  # noqa: BLE001 - carried on the result and logged below; a read that could not run must not answer zero
        logger.exception(
            "%s: %s, so no overlap with an open sibling can be ruled out",
            ticket.external_id,
            DROP_CAUSE_TEXT[ClaimDropReason.SIBLING_ENUMERATION_FAILED],
        )
        return OverlapRead(
            overlaps=(),
            outcome=ClaimOutcome.UNAVAILABLE,
            drops={ClaimDropReason.SIBLING_ENUMERATION_FAILED: 1},
            ours=ours,
            siblings_considered=None,
            siblings_contributing_no_claims=None,
        )
    overlaps = tuple(
        SiblingOverlap(sibling=sibling, shared=shared)
        for sibling in siblings
        if (
            shared := tuple(
                PathClaim(path, source)
                for path, source in sorted(by_sibling[sibling.id].items())
                if any(paths_overlap(path, mine) for mine in ours.claims)
            )
        )
    )
    if ours.outcome is ClaimOutcome.UNAVAILABLE:
        # Our own claims are what could not be read, so the siblings had
        # nothing to be compared against: the whole answer is unknown, and it
        # carries our cause beside theirs.
        drops.update(ours.drops)
        outcome = ClaimOutcome.UNAVAILABLE
    elif not ours.claims:
        # This ticket claims nothing and said so (it has no plan yet, or it
        # declared it writes nothing here), so nothing a sibling failed to
        # claim could have overlapped it: the zero is trustworthy whatever
        # they dropped, and reporting their drops here would put "could not
        # check" on every ticket that has not planned yet.
        drops = Counter()
        outcome = ClaimOutcome.EMPTY
    elif overlaps:
        outcome = ClaimOutcome.FOUND
    elif drops:
        outcome = ClaimOutcome.UNAVAILABLE
    else:
        outcome = ClaimOutcome.EMPTY
    return OverlapRead(
        overlaps=overlaps,
        outcome=outcome,
        drops=drops,
        ours=ours,
        siblings_considered=len(siblings),
        siblings_contributing_no_claims=sum(1 for claims in by_sibling.values() if not claims),
    )


def ticket_claims(session: Session, ticket: Ticket) -> ClaimsRead:
    """Every path ``ticket`` claims, the strongest source winning for one path."""
    planned = _planned_paths(session, ticket)
    observed, drops = _observed_paths(session, [ticket])
    declared = _declared_paths(session, [ticket.id])
    if planned.drop is not None:
        drops[planned.drop] += 1
    claims = _merge_claims(
        planned.paths,
        declared.get(ticket.id, set()),
        observed.get(ticket.id, set()),
    )
    if claims:
        outcome = ClaimOutcome.FOUND
    else:
        outcome = ClaimOutcome.UNAVAILABLE if drops else ClaimOutcome.EMPTY
    return ClaimsRead(claims=claims, outcome=outcome, drops=drops)


def _sibling_claims(
    session: Session, siblings: Sequence[Ticket]
) -> tuple[dict[str, dict[str, PathClaimSource]], Counter[ClaimDropReason]]:
    """Each sibling's claims, and every cause that cost one of them a claim.

    The drops are summed across siblings rather than deduplicated: the share a
    caveat discloses is "N of M siblings", which a set of reasons cannot answer.
    """
    observed, drops = _observed_paths(session, siblings)
    declared = _declared_paths(session, [s.id for s in siblings])
    by_sibling: dict[str, dict[str, PathClaimSource]] = {}
    for sibling in siblings:
        planned = _planned_paths(session, sibling)
        if planned.drop is not None:
            drops[planned.drop] += 1
        by_sibling[sibling.id] = _merge_claims(
            planned.paths,
            declared.get(sibling.id, set()),
            observed.get(sibling.id, set()),
        )
    return by_sibling, drops


def declare_paths(
    session: Session,
    ticket: Ticket,
    paths: Sequence[str],
    *,
    reason: str,
    run_id: str | None,
) -> list[str]:
    """Record ``paths`` as declared by ``ticket``'s run. Returns the paths stored.

    Refuses rather than trims: an agent told "claimed 3 of 5" has no way to know
    which two its siblings will not be warned about. A path the ticket already
    declared is not stored twice.
    """
    cleaned = [_repo_relative(p) for p in paths]
    if not cleaned:
        raise ValueError("claim_paths needs at least one path")
    if len(cleaned) > MAX_DECLARED_PATHS:
        raise ValueError(
            f"claim_paths takes at most {MAX_DECLARED_PATHS} paths, got {len(cleaned)}; "
            "name the files you will edit now, or claim the directory (a trailing /), which "
            "warns siblings but orders nobody behind you"
        )
    held = _declared_paths(session, [ticket.id]).get(ticket.id, set())
    new = [p for p in dict.fromkeys(cleaned) if p not in held]
    for path in new:
        session.add(DeclaredPathClaim(ticket_id=ticket.id, run_id=run_id, path=path, reason=reason))
    session.commit()
    return new


def validate_plan_files(content: dict) -> list[str]:
    """The files a plan's `modules_touched` names, or raise `PlanFilesMissingError`.

    Every plan names its files, so a sibling planned beside it can be warned and
    the scheduler can order them before either writes. An entry may carry a note
    after its path (``x.py — the parser``); a count summary names no file.
    """
    raw = content.get("modules_touched")
    hint = (
        "a plan must list the files it will touch as modules_touched: a list of "
        'repo-relative paths, e.g. ["server/loregarden/services/x.py", "client/src/lib/y.ts"]; '
        "name files, because a folder warns a sibling but does not order the two"
    )
    try:
        entries = _PLANNED_FILES.validate_python(raw)
    except ValidationError as exc:
        raise PlanFilesMissingError(f"{hint}; got {type(raw).__name__}") from exc
    files = [path for entry in entries if (path := _leading_path(entry))]
    if not files:
        raise PlanFilesMissingError(f"{hint}; none of the {len(entries)} entries names a path")
    return files


#: A URL scheme (`https://`, `file://`) or a Windows drive letter (`C:\\`). Both
#: name somewhere outside the repository while carrying neither a leading `/`
#: nor a `..` segment, so neither is caught by the two checks below.
_NOT_IN_THE_REPO = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def is_repo_relative(path: str) -> bool:
    """Whether `path` names a file inside the repository, by SHAPE alone.

    Nothing here touches the disk: the design stage names the file it is about
    before the implementer writes it (`ux_answers`), and a claim is declared
    for a path a later run creates. So a path not yet on disk is repo-relative,
    and only a path that cannot be inside the repository at all is refused.
    """
    cleaned = path.strip().removeprefix("./")
    if not cleaned or cleaned.startswith(("/", "~")) or ".." in cleaned.split("/"):
        return False
    return not _NOT_IN_THE_REPO.match(cleaned)


def _repo_relative(path: str) -> str:
    if not is_repo_relative(path):
        raise ValueError(f"claim_paths takes repo-relative paths, got {path!r}")
    return path.strip().removeprefix("./")


def _merge_claims(
    planned: Iterable[str], declared: Iterable[str], observed: Iterable[str]
) -> dict[str, PathClaimSource]:
    claims = dict.fromkeys(planned, PathClaimSource.PLANNED)
    claims.update(dict.fromkeys(declared, PathClaimSource.DECLARED))
    claims.update(dict.fromkeys(observed, PathClaimSource.OBSERVED))
    return claims


def paths_overlap(a: str, b: str) -> bool:
    """Same file, or one claim is a directory (trailing ``/``) holding the other."""
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def _open_siblings(session: Session, ticket: Ticket) -> list[Ticket]:
    if ticket.work_item_type is WorkItemType.INITIATIVE:
        # An initiative roots no landing tree, so nothing lands beside it. Any
        # other refusal from `subtree_root` is a hierarchy defect and is raised.
        return []
    root = subtree_root(session, ticket)
    tree = [root, *descendants_by_root(session, [root.id])[root.id]]
    parent_of = {t.id: t.parent_ticket_id for t in tree}
    split = set(parent_of.values())
    related = _ancestor_ids(ticket.id, parent_of) | {ticket.id}
    return sorted(
        (
            t
            for t in tree
            if t.id not in related
            and t.id not in split
            and ticket.id not in _ancestor_ids(t.id, parent_of)
            # States in which a ticket will never land again, so it claims nothing.
            and t.state not in CLOSED_TICKET_STATES
            and not t.landed_sha
        ),
        key=lambda t: t.external_id,
    )


def _ancestor_ids(ticket_id: str, parent_of: dict[str, str | None]) -> set[str]:
    found: set[str] = set()
    current = parent_of.get(ticket_id)
    while current and current not in found:
        found.add(current)
        current = parent_of.get(current)
    return found


def _observed_paths(
    session: Session, tickets: Sequence[Ticket]
) -> tuple[dict[str, set[str]], Counter[ClaimDropReason]]:
    """The paths each ticket's runs changed, and every run row that went unread.

    Takes tickets rather than ids so the one log line a dropped row emits names
    the ticket a person can act on, not only the run.
    """
    drops: Counter[ClaimDropReason] = Counter()
    if not tickets:
        return {}, drops
    by_id = {ticket.id: ticket for ticket in tickets}
    rows = session.exec(
        select(AgentRun.id, AgentRun.ticket_id, AgentRun.changed_paths_json).where(
            col(AgentRun.ticket_id).in_(list(by_id)),
            col(AgentRun.changed_paths_recorded_at).is_not(None),
        )
    ).all()
    found: dict[str, set[str]] = {}
    for run_id, ticket_id, raw in rows:
        try:
            paths = _CHANGED_PATHS.validate_json(raw or "[]")
        except ValidationError:
            # The other runs still answer; this one's files go unclaimed, so a
            # collision through it would be missed. Counted on the result as
            # well as said here, so the answer carries its own gap.
            owner = by_id.get(ticket_id or "")
            logger.warning(
                "%s: %s (run %s); its files go unclaimed",
                owner.external_id if owner else ticket_id,
                DROP_CAUSE_TEXT[ClaimDropReason.RUN_PATHS_UNREADABLE],
                run_id,
            )
            drops[ClaimDropReason.RUN_PATHS_UNREADABLE] += 1
            continue
        found.setdefault(ticket_id or "", set()).update(paths)
    return found, drops


def _declared_paths(session: Session, ticket_ids: Sequence[str]) -> dict[str, set[str]]:
    if not ticket_ids:
        return {}
    rows = session.exec(
        select(DeclaredPathClaim.ticket_id, DeclaredPathClaim.path).where(
            col(DeclaredPathClaim.ticket_id).in_(ticket_ids)
        )
    ).all()
    found: dict[str, set[str]] = {}
    for ticket_id, path in rows:
        found.setdefault(ticket_id, set()).add(path)
    return found


@dataclass(frozen=True)
class _PlannedRead:
    """The files a plan predicts, and the one cause that cost them if it named none."""

    paths: frozenset[str]
    drop: ClaimDropReason | None


#: A ticket that predicts nothing and dropped nothing doing it.
_NOTHING_PLANNED = _PlannedRead(paths=frozenset(), drop=None)


def _planned_paths(session: Session, ticket: Ticket) -> _PlannedRead:
    """The files ``ticket``'s newest plan predicts it will write, and what it cost.

    Nothing, and no drop, for a ticket with a `no_diff_reason`: it has declared
    that its branch carries no change, and the field does not say which of the
    two reasons holds — the deliverable is control-plane state in this
    repository (an artifact revision, a ticket edit, a workflow-template
    change), or it lands in another repository. Either reason means its plan
    predicts no write to this tree, so its `modules_touched` names no file
    here: it may name files elsewhere, name nothing at all, or say what it
    leaves alone. lg-carry-product-887's "server/loregarden/ — UNTOUCHED" was
    read as a claim on every server file and ordered it behind three unrelated
    siblings. Read the field, not its prose. What such a ticket really changes
    or declares still counts.

    Every other way of ending with no file is a DROP, named by its cause and
    logged once. 123 of the 339 newest-per-ticket plans this reads name no
    readable file (read-only, 2026-12-07); before this they were silent, and a
    third of every sibling comparison read as independence.
    """
    if ticket.no_diff_reason:
        return _NOTHING_PLANNED
    plan = newest_plan(session, ticket)
    if plan.content is None:
        # A ticket with no plan yet predicts nothing, which is not a failure.
        # A plan artifact whose body is not a plan is.
        if plan.unreadable:
            return _dropped(ticket, ClaimDropReason.PLAN_CONTENT_UNREADABLE)
        return _NOTHING_PLANNED
    raw = plan.content.get("modules_touched", [])
    try:
        entries = _PLANNED_FILES.validate_python(raw)
    except ValidationError:
        # Both arms of this one handler drop a claim, so both log: the
        # asymmetry where a count summary was silent and every other shape was
        # not is what made the live figure unreadable (79 logged, 480+ not).
        return _dropped(
            ticket,
            ClaimDropReason.PLAN_IS_COUNT_SUMMARY
            if _is_count_summary(raw)
            else ClaimDropReason.PLAN_SHAPE_UNKNOWN,
        )
    if not entries:
        return _dropped(ticket, ClaimDropReason.PLAN_NAMES_NO_FILES)
    paths = {path for entry in entries if (path := _leading_path(entry))}
    if not paths:
        return _dropped(ticket, ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH)
    return _PlannedRead(paths=frozenset(paths), drop=None)


def _dropped(ticket: Ticket, reason: ClaimDropReason) -> _PlannedRead:
    """Record and log one dropped plan, once — not once per dropped path."""
    logger.warning(
        "%s: %s, so its planned files are unclaimed and a sibling cannot be warned",
        ticket.external_id,
        DROP_CAUSE_TEXT[reason],
    )
    return _PlannedRead(paths=frozenset(), drop=reason)


def _is_count_summary(raw: object) -> bool:
    try:
        _PLANNED_COUNTS.validate_python(raw)
    except ValidationError:  # silent-ok: a predicate; failing validation is its "no" answer, and the caller logs that shape
        return False
    return True


def _leading_path(entry: str) -> str:
    """The path an annotated `modules_touched` entry names, or "" when it names none."""
    match = _LEADING_PATH.match(entry.strip())
    token = match.group(0).removeprefix("./").rstrip(".") if match else ""
    # A path has a directory or an extension; a bare word ("tests") is prose.
    return token if "/" in token or "." in token else ""
