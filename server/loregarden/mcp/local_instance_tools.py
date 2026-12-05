"""Local-instance MCP tools: lore-eden's, under loregarden's names.

The tools — list, launch, status, restart, stop — are written once in
`lore_eden.instances.tools`, over the same manager the Instances panel uses,
so an agent and a person at the UI see and act on the same instances. This
module only names them into loregarden's catalogue and dispatch table.

A verify or visual_qa stage uses them to exercise the change it is reviewing:
launch a branch server from its worktree, launch a client against it, check
what a person would see, stop both. The templates are the only thing that can
run — the tools never take a command — and a branch server boots sandboxed on
a snapshot of main's database (see `services/local_instances.py`).

Launch and listing are run-aware: a call from a ticket's run reads that
ticket's workspace templates from the ticket's own tree first
(`WorkspaceTemplateSource.for_ticket`), because a template file committed by a
tree still in flight is not on the primary checkout's branch yet. A call with
no run — a person's terminal, the CLI — sees the primary checkouts, unchanged.
"""

from __future__ import annotations

import copy
from typing import Any

from lore_eden.instances import InstanceManager, instance_tools
from lore_eden.instances.tools import launch_instance
from sqlmodel import Session

from loregarden.mcp.tool_ids import LOCAL_INSTANCE_MCP_TOOLS, McpTool
from loregarden.models.domain import AgentRun
from loregarden.services.instance_launch_record import record_launch_outcome
from loregarden.services.local_instances import get_instance_manager, get_template_source

_PREFIX = "loregarden_"

# Looked up per call, not captured, so a test can substitute the manager.
_PAIRS = instance_tools(lambda: get_instance_manager(), prefix=_PREFIX)

TOOL_DEFINITIONS: list[dict[str, Any]] = [definition.as_payload() for definition, _ in _PAIRS]

#: Tools whose answer depends on the calling run: `mcp/tools.py` dispatches them.
RUN_AWARE = frozenset({McpTool.LAUNCH_INSTANCE.value, McpTool.LIST_INSTANCES.value})

#: `EXTENDED_TOOLS` residents. The session is not used: instances live in the
#: registry on disk, not in this database.
HANDLERS: dict[str, Any] = {
    definition.name: handler for definition, handler in _PAIRS if definition.name not in RUN_AWARE
}


def _manager_for_run(session: Session, run_id: str) -> InstanceManager:
    """The manager, its templates scoped to the calling run's ticket when it has one.

    A shallow copy, so the registry and the children it has started stay the
    shared manager's own: only which template file is read changes. A
    manager on some other source (a fixed catalogue) has no tickets to scope
    to, and is used as it is.
    """
    manager = get_instance_manager()
    source = get_template_source()
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None or not run.ticket_id or manager.templates is not source:
        return manager
    scoped = copy.copy(manager)
    scoped.templates = source.for_ticket(run.ticket_id)
    return scoped


def launch_for_run(
    session: Session, _svc: Any, arguments: dict[str, Any], *, orchestrated: bool, run_id: str
) -> str:
    """Launch from the run's ticket's templates, recording the run as the instance's owner.

    The idle sweep (`services/instance_idle.py`) never stops an instance whose
    owning run is still live. A call with no run (a person's terminal, the
    CLI) launches with no owner, and the instance is judged on use alone.

    The reply is kept against the run's ticket, so a lane that could not
    capture because the machine refused the launch is told apart from one
    that did not try (`services.instance_launch_record`).
    """
    del orchestrated  # who may call is decided upstream; ownership needs only the run
    reply = launch_instance(_manager_for_run(session, run_id), arguments, owner=run_id or None)
    record_launch_outcome(session, run_id, str(arguments["template"]), reply)
    return reply


def list_for_run(
    session: Session, _svc: Any, arguments: dict[str, Any], *, orchestrated: bool, run_id: str
) -> str:
    """List instances and the templates the run's ticket can launch."""
    del orchestrated  # who may call is decided upstream
    manager = _manager_for_run(session, run_id)
    listing = next(
        handler
        for definition, handler in instance_tools(lambda: manager, prefix=_PREFIX)
        if definition.name == McpTool.LIST_INSTANCES.value
    )
    return listing(session, arguments)


# lore-eden decides the tool names; `McpTool` is where loregarden's policy sets
# key on them. Refuse to import if the two disagree, rather than advertise a
# tool no policy covers — it would fall through to the approval inbox with
# nothing saying why.
_unmatched = {definition.name for definition, _ in _PAIRS} ^ {
    tool.value for tool in LOCAL_INSTANCE_MCP_TOOLS
}
if _unmatched:
    raise RuntimeError(f"lore-eden instance tools and McpTool disagree on: {sorted(_unmatched)}")
