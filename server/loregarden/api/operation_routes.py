"""REST's way into an operation: `operation_call`, with refusals as HTTP statuses."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from fastapi import HTTPException
from loregarden.services.agent_rules.check_spec import RuleCheckInvalid
from loregarden.services.agent_rules.checks import BuiltInRule
from loregarden.services.agent_rules.view import AgentRulesNotFound
from loregarden.services.capacity.capacity_priority import LeaseNotWaiting
from loregarden.services.capacity.docker_leases import UnknownLease
from loregarden.services.dependency_hold import DependencyHold
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.initiative_autopilot import AutopilotRefusedError
from loregarden.services.initiative_membership import MembershipConflictError
from loregarden.services.memory_errors import MemoryGraphNotConfiguredError
from loregarden.services.memory_links import MemoryRelationError
from loregarden.services.merge_queue import QueueNotFound, QueueRefusal
from loregarden.services.operations import (
    Caller,
    OperationId,
    OperationUnavailable,
    Transport,
    run_operation,
)
from loregarden.services.operations.chat_history_operations import (
    ChatSessionNotFound,
    UnknownCursorError,
)
from loregarden.services.operations.chat_wait_operations import WaitLogUnreadable, WaitNotFound
from loregarden.services.operations.disk_operations import (
    DiskNodeNotFound,
    DiskScanUnreadable,
    NoDiskScan,
)
from loregarden.services.operations.github_issue_operations import IssueNotLinked
from loregarden.services.operations.initiatives import PlanNotFound
from loregarden.services.operations.review_operations import CaptureNotFound
from loregarden.services.operations.ticket_lists import ArtifactNotFound
from loregarden.services.organization_gate_service import UnknownWorkspaceError
from loregarden.services.pull_request_merge import MergeFailed, MergeRefused
from loregarden.services.runs.run_resolution import RunNotFound
from loregarden.services.studio_role_file import RoleFileUnreadable
from loregarden.services.tickets.ticket_dependencies import DependencyCycleError
from loregarden.services.tickets.ticket_growth_guard import SizeCapError
from loregarden.services.tickets.ticket_ids import TicketNotFound
from loregarden.services.tickets.ticket_plans import (
    TicketPlanCommitRunning,
    TicketPlanInvalid,
    TicketPlanNotDraft,
    TicketPlanNotFound,
)
from loregarden.services.tickets.ticket_revision_guard import TicketRevisionConflict
from loregarden.services.wait_wake import WaitNotOpen
from loregarden.services.work_admission import WorkQueued
from loregarden.services.workspace_integration import InstallerError
from loregarden.services.workspace_repository import RepositoryInitError
from pydantic import ValidationError
from sqlmodel import Session

_REST = Caller(transport=Transport.REST)


class _Status(NamedTuple):
    code: int
    #: Put before the exception's own words.
    prefix: str = ""
    #: The detail when the exception carries no words.
    when_empty: str = ""


#: Each refusal's status, found along the raised exception's MRO, so the most
#: specific class wins: a `TicketNotFound` is a `ValueError`, and a 404.
_STATUSES: Mapping[type[Exception], _Status] = {
    OperationUnavailable: _Status(404),
    TicketNotFound: _Status(404, when_empty="Ticket not found"),
    AgentRulesNotFound: _Status(404),
    BuiltInRule: _Status(403),
    RunNotFound: _Status(404),
    PlanNotFound: _Status(404),
    # 409, as on the ticket routes: the same request with
    # ignore_prerequisites=true starts it.
    DependencyHold: _Status(409),
    DependencyCycleError: _Status(409),
    # The initiative already covers the ticket; the plan cannot run.
    MembershipConflictError: _Status(409),
    AutopilotRefusedError: _Status(409),
    # The merge queue: an entry or workspace that is not there, a move the
    # entry's state refuses (nothing changed), and a GitHub read that failed,
    # which is never answered as an empty result.
    QueueNotFound: _Status(404),
    QueueRefusal: _Status(409),
    GitHubReadError: _Status(502, prefix="Could not read from GitHub: "),
    # Machine, memory, GitHub issues and workspace integration: what is not
    # there, a bad edge, a state of this installation (not a bad request), and
    # a disk scan whose stored result cannot be read.
    UnknownLease: _Status(404),
    # A holder or an ended lease has no place in line to move.
    LeaseNotWaiting: _Status(409),
    NoDiskScan: _Status(404),
    DiskNodeNotFound: _Status(404),
    IssueNotLinked: _Status(404),
    CaptureNotFound: _Status(404),
    ArtifactNotFound: _Status(404),
    UnknownWorkspaceError: _Status(404),
    MemoryRelationError: _Status(422),
    MemoryGraphNotConfiguredError: _Status(409),
    InstallerError: _Status(409),
    # Nothing was created: the detail is what is actually at the path, which is
    # what the Workspaces table renders inline in its open confirm dialog.
    RepositoryInitError: _Status(409),
    DiskScanUnreadable: _Status(500),
    WaitNotFound: _Status(404),
    # A ticket wait that is settled, or whose ticket is no longer parked.
    WaitNotOpen: _Status(409, prefix="Nothing to wake: "),
    # A Home chat page: a thread, or a cursor message in it, that is not there.
    ChatSessionNotFound: _Status(404),
    UnknownCursorError: _Status(404),
    WaitLogUnreadable: _Status(500),
    # The checkout lacks a file its own registry names.
    RoleFileUnreadable: _Status(500),
    # A merge: nothing was attempted; GitHub was asked to merge and did not.
    MergeRefused: _Status(409),
    MergeFailed: _Status(502),
    # A chat's ticket plan: not there; created or replaced already, or being
    # created now (nothing changed); a draft with problems, every one listed.
    TicketPlanNotFound: _Status(404),
    TicketPlanNotDraft: _Status(409),
    TicketPlanCommitRunning: _Status(409),
    TicketPlanInvalid: _Status(422),
    ValueError: _Status(400),
}

#: How a route words one kind of refusal, where it always answered that kind
#: with its own status (a survey route's 422, a memory route's 409).
Refusal = Callable[[Exception], HTTPException]


def refusal(status: int) -> Refusal:
    """Answer the refusal with `status` and its message."""
    return lambda exc: HTTPException(status, str(exc))


#: Refusals whose detail is a dict the client reads fields back from (the
#: size cap's numbers, the current revision), on every route.
_WORDED: Mapping[type[Exception], Callable[[Any], HTTPException]] = {
    SizeCapError: lambda exc: HTTPException(400, detail=exc.payload),
    TicketRevisionConflict: lambda exc: HTTPException(409, detail=exc.payload),
    # Which field of the check is wrong, so the form can focus it.
    RuleCheckInvalid: lambda exc: HTTPException(422, detail=exc.payload),
}
_REFUSALS = (*_WORDED, *_STATUSES)


def _refused(exc: Exception, refusals: Mapping[type[Exception], Refusal]) -> HTTPException:
    for cls in type(exc).__mro__:
        if cls in refusals:
            return refusals[cls](exc)
        if cls in _WORDED:
            return _WORDED[cls](exc)
        if cls in _STATUSES:
            status = _STATUSES[cls]
            detail = f"{status.prefix}{exc}" if str(exc) else status.when_empty
            return HTTPException(status.code, detail)
    raise AssertionError(f"{type(exc).__name__} is not in _STATUSES")  # _REFUSALS caught it


def run_rest_operation(
    session: Session,
    operation_id: OperationId,
    arguments: Mapping[str, Any],
    *,
    refusals: Mapping[type[ValueError], Refusal] | None = None,
) -> Any:
    """Run an operation for a REST route.

    The handlers refuse the way the rest of the codebase does, with a
    `ValueError` carrying the reason; here that reads as a 400 rather than a
    500, a ticket or run that is not there as a 404, and work that waits for
    a lane (or on a prerequisite) as a 409, as is an edge that would close a
    dependency cycle (`_STATUSES`). `refusals` lets a route keep the status it
    always gave a refusal of its own kind; along the exception's MRO, the most
    specific class named by either wins.
    """
    try:
        return run_operation(session, operation_id, arguments, _REST)
    except WorkQueued as queued:
        raise HTTPException(409, detail=queued.as_dict()) from queued
    except ValidationError as exc:  # a ValueError, answered with its field errors
        # No context: a validator's own `ValueError` rides in `ctx`, cannot be
        # encoded as JSON, and turned a 422 into a bare 500. Its words are in `msg`.
        raise HTTPException(422, exc.errors(include_url=False, include_context=False)) from exc
    except _REFUSALS as exc:
        raise _refused(exc, refusals or {}) from exc
