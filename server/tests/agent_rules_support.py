"""Scaffolding for the agent-rules suites. Builds rows; asserts nothing.

The planned modules are imported inside the tests, so a missing implementation
fails each test on its own assertion rather than at collection.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from importlib import import_module

import pytest
from loregarden.models.domain import McpToolCall, StudioAgent, Workspace, utcnow
from loregarden.models.domain.run_enums import RunStatus
from loregarden.testing.factories import make_agent_run, make_workspace
from sqlmodel import Session, select

RULES_PATH = "/api/studio/agents/{slug}/rules"
BREAKS_PATH = "/api/studio/agents/{slug}/rules/{rule_id}/breaks"
INDEX_COUNTS_PATH = "/api/studio/agent-rule-breaks"

STOPPED_BY = {
    "shared_stash": "Shared-stash hook",
    "unleased_suite": "Unleased-suite hook",
    "hook_bypass": "Hook-bypass hook",
    "broad_kill": "Broad-kill hook",
    "control_plane_http": "Control-plane HTTP hook",
    "background_work": "Background-work hook",
    "stage_report": "Stage-report hook",
}


def require(module: str):
    """Import a planned module, or fail this test because it is not built yet."""
    try:
        return import_module(module)
    except ImportError as exc:
        pytest.fail(f"{module} is not built yet: {exc}")


def extract_lines(text: str) -> list[str]:
    extract = require("loregarden.services.agent_rules.extract")
    fn = getattr(extract, "extract_obligation_lines", None)
    if fn is None:
        pytest.fail("extract.extract_obligation_lines is not built yet")
    return list(fn(text))


def reviewer_only(text: str) -> bool:
    extract = require("loregarden.services.agent_rules.extract")
    fn = getattr(extract, "is_reviewer_only", None)
    if fn is None:
        pytest.fail("extract.is_reviewer_only is not built yet")
    return bool(fn(text))


def fill_missing(session: Session) -> None:
    fill = require("loregarden.services.agent_rules.fill")
    fn = getattr(fill, "fill_missing", None)
    if fn is None:
        pytest.fail("fill.fill_missing is not built yet")
    fn(session)


def match_rule(rule, run):
    matcher = require("loregarden.services.agent_rules.matcher")
    fn = getattr(matcher, "match_rule", None)
    if fn is None:
        pytest.fail("matcher.match_rule is not built yet")
    return fn(rule, run)


def agent_rule_model():
    tables = require("loregarden.models.domain.agent_rules_tables")
    model = getattr(tables, "AgentRule", None)
    if model is None:
        pytest.fail("agent_rules_tables.AgentRule is not built yet")
    return model


def add_agent(session: Session, slug: str, **fields) -> StudioAgent:
    existing = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).first()
    if existing:
        return existing
    agent = StudioAgent(
        slug=slug,
        name=fields.pop("name", slug),
        role_body=fields.pop("role_body", ""),
        **fields,
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent


def workspace(session: Session, **fields) -> Workspace:
    ws = make_workspace(
        session,
        slug=fields.pop("slug", "proj"),
        repo_path=fields.pop("repo_path", "/tmp/agent-rules-repo"),
    )
    for key, value in fields.items():
        setattr(ws, key, value)
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def ended_run(session: Session, workspace_id: str, **fields):
    now = utcnow()
    defaults = {
        "status": RunStatus.SUCCEEDED,
        "started_at": now - timedelta(minutes=10),
        "finished_at": now - timedelta(minutes=1),
        "stdout": "",
        "changed_paths_json": "[]",
        "changed_paths_recorded_at": None,
        "start_repo_path": "/tmp/agent-rules-repo",
        "stage_key": "implement",
    }
    defaults.update(fields)
    return make_agent_run(session, workspace_id=workspace_id, **defaults)


def bash_transcript(command: str, *, denied: bool = False) -> str:
    call = {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "Bash",
                    "input": {"command": command},
                }
            ]
        },
    }
    result = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "is_error": denied,
                    "content": "denied" if denied else "ok",
                }
            ]
        },
    }
    return json.dumps(call) + "\n" + json.dumps(result)


def write_transcript(path: str, *, tool: str = "Write") -> str:
    call = {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "w1",
                    "name": tool,
                    "input": {"file_path": path, "content": "x"},
                }
            ]
        },
    }
    return json.dumps(call)


def required_tool_rule(
    session: Session, *, agent_slug: str = "planner", tool: str = "loregarden_complete_stage"
):
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=False,
        agent_slug=agent_slug,
        source_kind="role_body",
        text=f"Call {tool}",
        stopped_by="Nothing",
        matcher_json=json.dumps({"kind": "required_tool", "tool": tool}),
        reviewer_only=False,
        guard_key="",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    return rule


def record_tool_call(session: Session, run, tool_name: str, *, decision: str = "auto") -> None:
    session.add(
        McpToolCall(
            run_id=run.id,
            ticket_id=run.ticket_id or "",
            agent_id=run.agent_id,
            tool_name=tool_name,
            decision=decision,
        )
    )
    session.commit()


def files_rule(session: Session, *, agent_slug: str = "backend_implementer"):
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=False,
        agent_slug=agent_slug,
        source_kind="folder_limit",
        text="Write only under server/",
        stopped_by="Path-scope settlement",
        matcher_json=json.dumps({"kind": "files"}),
        reviewer_only=False,
        guard_key="",
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    return rule


def commands_rule(session: Session, guard_key: str = "shared_stash"):
    AgentRule = agent_rule_model()
    rule = AgentRule(
        every_agent=True,
        agent_slug="",
        source_kind="guard",
        text="Do not git stash",
        stopped_by=STOPPED_BY[guard_key],
        matcher_json=json.dumps({"kind": "commands", "guard": guard_key}),
        reviewer_only=False,
        guard_key=guard_key,
        created_at=utcnow(),
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    return rule


def own_rows(session: Session, slug: str):
    AgentRule = agent_rule_model()
    return list(
        session.exec(
            select(AgentRule)
            .where(AgentRule.every_agent == False)
            .where(AgentRule.agent_slug == slug)  # noqa: E712
        ).all()
    )


def every_agent_rows(session: Session):
    AgentRule = agent_rule_model()
    return list(session.exec(select(AgentRule).where(AgentRule.every_agent == True)).all())  # noqa: E712


def utc(minutes_ago: int = 0) -> datetime:
    return utcnow() - timedelta(minutes=minutes_ago)
