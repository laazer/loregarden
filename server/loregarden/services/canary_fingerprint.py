"""What a workspace's nightly canary exercises, as one comparable fingerprint.

From 2026-12-11 to 12-18, 49 of 56 canaries passed, each spending millions of
tokens to say again what the night before had said. A night whose inputs equal
those of the workspace's last passing canary can only repeat that pass, so
`nightly_canary` records it as skipped instead (within a staleness bound).

The fingerprint is a JSON object of one digest per input, so a run can say
which input moved. The inputs are what a canary's runs read:

- ``workspace``: the workspace row's configuration (adapter, model and effort
  pins, fallback chain, worktree setup, permission allowlist, template and
  profile choice), every column but its identity and counters.
- ``profile``: the resolved orchestration profile, as parsed.
- ``workflow``: the template's stages with the workspace's overrides applied,
  its transitions and its gate commands.
- ``agents`` and ``skills``: the definition of every agent and skill a stage
  names (role body, model pin, tools, checks), as the executor reads them.
- ``gate_scripts`` and ``common_assets``: the bytes of this checkout's
  `.lefthook/scripts` (every workspace's gates dispatch through it) and of the
  common assets embedded in every agent's prompt, read live from disk.
- ``canary_runtime``: the model and effort the canary itself runs on.

Not the build the server runs. Server code changed on 31 of the 31 days to
2026-12-19, so a build component would never let a night skip; the gate
scripts and common assets above are the parts of it every workspace reads,
and the staleness bound (`nightly_canary_max_skip_days`) catches the rest.

What it cannot see: the control plane's own code beyond those (above), the
workspace's own repository (its code, tests, hooks and
lockfiles), which the zero-token readiness and marker preflight check every
night before any skip; the providers themselves (a model, CLI or account that
changed behaviour with no pin moving); and machine state (disk, capacity,
credentials).

`FingerprintUnavailable` means an input could not be read. The caller then
runs the canary, which is the function the skip would have saved, and says so.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from loregarden.agents.registry import AGENTS
from loregarden.config import settings
from loregarden.models.domain import Skill, WorkflowStageDef, Workspace
from loregarden.services.canary_runtime import canary_runtime_json
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.studio_agent_prompt import studio_agent_config
from loregarden.services.workflow_service import resolve_workspace_stages
from sqlmodel import Session, col, select

#: Bumped when what a component covers changes, so a fingerprint from before the
#: change never equals one from after it.
FINGERPRINT_VERSION = "2"
#: Workspace columns that name or count it rather than configure its pipeline.
#: `last_ticket_number` moves with every ticket, the canary's own included.
_WORKSPACE_IDENTITY = frozenset(
    {"id", "slug", "name", "ticket_prefix", "last_ticket_number", "created_at", "archived_at"}
)
_COMMON_ASSETS = Path("agents") / "common_assets"
_GATE_SCRIPTS = Path(".lefthook") / "scripts"
_LITTER = frozenset({".DS_Store"})


class FingerprintUnavailable(RuntimeError):
    """An input of the canary could not be read, so no fingerprint stands for it."""


def _digest(value: object) -> str:
    blob = json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _is_source(path: Path) -> bool:
    """Not bytecode or Finder litter, which change without anything a run reads changing."""
    return path.is_file() and "__pycache__" not in path.parts and path.name not in _LITTER


def _directory_digest(root: Path) -> str:
    """Every source file's path and bytes under ``root``; a missing directory is its own answer."""
    if not root.is_dir():
        return _digest("absent")
    sha = hashlib.sha256()
    try:
        for path in sorted(p for p in root.rglob("*") if _is_source(p)):
            sha.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            sha.update(path.read_bytes() + b"\0")
    except OSError as exc:
        raise FingerprintUnavailable(f"{root} could not be read: {exc}") from exc
    return sha.hexdigest()[:16]


def _stage_refs(stages: list[WorkflowStageDef]) -> tuple[set[str], set[str]]:
    """The agent ids and skill names the stages name."""
    agents: set[str] = set()
    skills: set[str] = set()
    for stage in stages:
        members = [stage, *stage.classify_routes, *stage.parallel_agents]
        agents.update(member.agent_id for member in members if member.agent_id)
        skills.update(member.skill_name for member in members if member.skill_name)
    return agents, skills


def _agent_definitions(session: Session, agent_ids: set[str]) -> dict[str, dict]:
    """Each agent as the executor reads it: the studio row, else the registry seed."""
    return {
        agent_id: studio_agent_config(session, agent_id) or AGENTS.get(agent_id) or {"absent": True}
        for agent_id in sorted(agent_ids)
    }


def _skill_bodies(session: Session, names: set[str]) -> dict[str, str]:
    if not names:
        return {}
    rows = session.exec(select(Skill).where(col(Skill.slug).in_(sorted(names)))).all()
    bodies = {row.slug: row.body for row in rows}
    return {name: bodies.get(name, "absent") for name in sorted(names)}


def pipeline_fingerprint(
    session: Session, workspace: Workspace, profile: OrchestrationProfile
) -> str:
    """The fingerprint of what ``workspace``'s canary would exercise tonight.

    Raises `FingerprintUnavailable` when an input cannot be read.
    """
    try:
        template, stages = resolve_workspace_stages(session, workspace)
    except (OSError, ValueError) as exc:
        raise FingerprintUnavailable(f"its workflow stages could not be read: {exc}") from exc
    agent_ids, skill_names = _stage_refs(stages)
    agents = _agent_definitions(session, agent_ids)
    skill_names |= {
        str(agent["default_skill"]) for agent in agents.values() if agent.get("default_skill")
    }
    components = {
        "version": FINGERPRINT_VERSION,
        "workspace": _digest(workspace.model_dump(mode="json", exclude=_WORKSPACE_IDENTITY)),
        "profile": _digest(profile.model_dump(mode="json")),
        "workflow": _digest(
            {
                "template": template.slug if template else "",
                "stages": [stage.model_dump(mode="json") for stage in stages],
                "transitions": template.transitions_json if template else "",
                "gate_commands": template.gate_commands_json if template else "",
            }
        ),
        "agents": _digest(agents),
        "skills": _digest(_skill_bodies(session, skill_names)),
        "gate_scripts": _directory_digest(settings.repo_root / _GATE_SCRIPTS),
        "common_assets": _directory_digest(settings.agent_context_dir / _COMMON_ASSETS),
        "canary_runtime": _digest(canary_runtime_json()),
    }
    return json.dumps(components, sort_keys=True)


def changed_inputs(before: str, after: str) -> list[str]:
    """The components whose digest differs, by name; every one when ``before`` is unreadable."""
    try:
        old = json.loads(before) if before else {}
    except (
        json.JSONDecodeError
    ):  # silent-ok: an unreadable old fingerprint reads as everything changed, so the canary runs
        old = {}
    new = json.loads(after)
    return sorted(key for key in new if old.get(key) != new[key])
