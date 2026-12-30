"""First fill of stored rules from live sources. Later prompt saves do not rewrite."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

from loregarden.agents.chat_role_prompt import (
    chat_posture_blocks,
    chat_ui_primitives_blocks,
)
from loregarden.agents.guard_coverage import GUARD_RULE_TEXT, RuntimeGuard
from loregarden.agents.mcp_context import (
    load_loregarden_mcp_doc,
    load_memory_protocol_doc,
    load_stage_report_contract_doc,
    load_ui_primitives_doc,
)
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRule,
    CliAdapter,
    ContractAudience,
    ControlPlaneTransport,
    StudioAgent,
    Workspace,
    utcnow,
)
from loregarden.models.domain.agent_rules_tables import AgentRuleCheck, AgentRuleSourceKind
from loregarden.models.domain.chat_rail_enums import ChatSurface
from loregarden.services.agent_rules.checks import checked_rule_ids, release_rules
from loregarden.services.agent_rules.extract import (
    extract_obligation_lines,
    is_reviewer_only,
    prompt_rewrite_map,
)
from loregarden.services.agent_scope import AGENT_PATH_SCOPES
from loregarden.services.instruction_chain.reach import HARNESS_REACH
from loregarden.services.provider_fallback import parse_chain
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

STOPPED_BY_GUARD = {
    RuntimeGuard.SHARED_STASH: "Shared-stash hook",
    RuntimeGuard.UNLEASED_SUITE: "Unleased-suite hook",
    RuntimeGuard.HOOK_BYPASS: "Hook-bypass hook",
    RuntimeGuard.BROAD_KILL: "Broad-kill hook",
    RuntimeGuard.CONTROL_PLANE_HTTP: "Control-plane HTTP hook",
    RuntimeGuard.BACKGROUND_WORK: "Background-work hook",
    RuntimeGuard.STAGE_REPORT: "Stage-report hook",
}

_INSTRUCTION_PATTERNS = frozenset(
    {
        "CLAUDE.md",
        "AGENTS.md",
        "AGENTS.override.md",
        ".claude/CLAUDE.md",
        ".claude/rules/**/*.md",
        ".cursor/rules/*.mdc",
    }
)
_CHECKOUT_SCOPES = frozenset({"checkout_chain", "every_ancestor", "git_root_to_cwd"})
_CHAT_SLUGS = frozenset({"triage"})
_JSON_LIST = TypeAdapter(list[object])


def _norm(text: str) -> str:
    return " ".join(text.split())


def _workspace(session: Session) -> Workspace | None:
    named = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    return named or session.exec(select(Workspace)).first()


def _adapters(workspace: Workspace | None) -> set[str]:
    if workspace is None:
        return set()
    names = {workspace.cli_adapter} if workspace.cli_adapter else set()
    names.update(entry.adapter.value for entry in parse_chain(workspace))
    return {name for name in names if name}


def _prompt_stopped(text: str) -> tuple[str, bool]:
    reviewer = is_reviewer_only(text)
    return ("Needs a reviewer" if reviewer else "Nothing", reviewer)


def _add_rule(
    session: Session,
    *,
    every_agent: bool,
    agent_slug: str,
    source_kind: AgentRuleSourceKind,
    text: str,
    stopped_by: str,
    matcher_json: str | None = None,
    reviewer_only: bool = False,
    guard_key: str = "",
    seen: set[tuple[bool, str, str, str]],
) -> None:
    key = (every_agent, agent_slug, source_kind.value, _norm(text))
    if key in seen or not _norm(text):
        return
    seen.add(key)
    session.add(
        AgentRule(
            every_agent=every_agent,
            agent_slug=agent_slug,
            source_kind=source_kind,
            text=_norm(text),
            stopped_by=stopped_by,
            matcher_json=matcher_json,
            reviewer_only=reviewer_only,
            guard_key=guard_key,
            created_at=utcnow(),
        )
    )


def _existing_keys(session: Session) -> set[tuple[bool, str, str, str]]:
    keys: set[tuple[bool, str, str, str]] = set()
    for row in session.exec(select(AgentRule)).all():
        keys.add((row.every_agent, row.agent_slug, str(row.source_kind), _norm(row.text)))
    return keys


def _has_own_rows(session: Session, slug: str) -> bool:
    return (
        session.exec(
            select(AgentRule.id)
            .where(AgentRule.every_agent == False)  # noqa: E712
            .where(AgentRule.agent_slug == slug)
        ).first()
        is not None
    )


def _own_row_slugs(session: Session) -> set[str]:
    return {
        slug
        for slug in session.exec(
            select(AgentRule.agent_slug).where(AgentRule.every_agent == False)  # noqa: E712
        ).all()
        if slug
    }


@lru_cache(maxsize=1)
def _stage_embed_text() -> str:
    parts = [
        load_loregarden_mcp_doc(transport=ControlPlaneTransport.MCP),
        load_memory_protocol_doc(),
        load_ui_primitives_doc(settings.agent_context_dir),
        load_stage_report_contract_doc(settings.agent_context_dir, audience=ContractAudience.OTHER),
    ]
    return "\n\n".join(part for part in parts if part)


@lru_cache(maxsize=1)
def _chat_embed_text() -> str:
    # Posture blocks are whole paragraphs; a Never opener must not swallow the
    # next one. Primitive blocks are one markdown line each, so a blank line
    # between them ends R15 continuation and stores a mid-clause prefix.
    posture = "\n\n".join(chat_posture_blocks(surface=ChatSurface.HOME, interactive=True))
    primitives = "\n".join(chat_ui_primitives_blocks())
    return "\n\n".join(part for part in (posture, primitives) if part)


def _checkout_files(root: Path, adapters: set[str]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for row in HARNESS_REACH:
        if row.local or row.scope not in _CHECKOUT_SCOPES:
            continue
        if row.harness not in adapters or row.pattern not in _INSTRUCTION_PATTERNS:
            continue
        matches = (
            sorted(root.glob(row.pattern))
            if any(ch in row.pattern for ch in "*?[")
            else [root / row.pattern]
        )
        for path in matches:
            if path.is_file() and path not in seen:
                seen.add(path)
                files.append(path)
    return files


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("could not read instruction file %s", path, exc_info=True)
        return ""


def _check_rows(raw: str, *, gate: bool) -> list[str]:
    try:
        entries = _JSON_LIST.validate_python(json.loads(raw or "[]"))
    except (json.JSONDecodeError, ValidationError):
        logger.warning("unreadable stored checks: %r", raw, exc_info=True)
        return []
    texts: list[str] = []
    for entry in entries:
        if gate:
            try:
                item = _Gate.model_validate(entry)
            except ValidationError:
                logger.warning("skipping unreadable gate check: %r", entry)
                continue
            texts.append(f"[{item.kind}] {item.title}: {item.impact}")
        else:
            try:
                item = _Handoff.model_validate(entry)
            except ValidationError:
                logger.warning("skipping unreadable handoff check: %r", entry)
                continue
            texts.append(f"[{item.kind}] {item.prompt}")
    return texts


class _Gate(BaseModel):
    kind: str = ""
    title: str = ""
    impact: str = ""


class _Handoff(BaseModel):
    kind: str = ""
    prompt: str = ""


def _has_every_agent_rows(session: Session) -> bool:
    return (
        session.exec(select(AgentRule.id).where(AgentRule.every_agent == True)).first()  # noqa: E712
        is not None
    )


def _has_checkout_rows(session: Session) -> bool:
    return (
        session.exec(
            select(AgentRule.id)
            .where(AgentRule.every_agent == True)  # noqa: E712
            .where(AgentRule.source_kind == AgentRuleSourceKind.CHECKOUT_FILE)
        ).first()
        is not None
    )


def _fill_checkout_files(session: Session, seen: set[tuple[bool, str, str, str]]) -> None:
    workspace = _workspace(session)
    if workspace is None:
        return
    adapters = _adapters(workspace)
    root = resolve_workspace_root(workspace)
    if not root.is_dir():
        logger.warning("checkout fill skipped; workspace root is not a directory: %s", root)
        return
    for path in _checkout_files(root, adapters or {adapter.value for adapter in CliAdapter}):
        for line in extract_obligation_lines(_read_text(path)):
            stopped, reviewer = _prompt_stopped(line)
            _add_rule(
                session,
                every_agent=True,
                agent_slug="",
                source_kind=AgentRuleSourceKind.CHECKOUT_FILE,
                text=line,
                stopped_by=stopped,
                reviewer_only=reviewer,
                seen=seen,
            )


@lru_cache(maxsize=1)
def chat_only_embed_texts() -> frozenset[str]:
    """Obligation lines chat embeds that a stage run never receives."""
    stage = set(extract_obligation_lines(_stage_embed_text()))
    chat = set(extract_obligation_lines(_chat_embed_text()))
    return frozenset(chat - stage)


_PROMPT_KINDS = frozenset(
    {
        AgentRuleSourceKind.ROLE_BODY,
        AgentRuleSourceKind.EVERY_AGENT_EMBED,
        AgentRuleSourceKind.CHECKOUT_FILE,
    }
)
_PROMPT_REPAIR_STAMP: dict[str, frozenset[tuple[str, str]]] = {}
_EMPTY_OWN_ATTEMPT: dict[tuple[str, str], tuple[str, str, str]] = {}


def _session_url(session: Session) -> str:
    bind = session.get_bind()
    return str(bind.url) if bind is not None else ""


def _own_fill_token(agent: StudioAgent) -> tuple[str, str, str]:
    return (
        agent.role_body or "",
        agent.gate_checks_json or "",
        agent.handoff_checks_json or "",
    )


def _prompt_repair_stamp(session: Session) -> tuple[str, frozenset[tuple[str, str]]]:
    bind = session.get_bind()
    url = str(bind.url) if bind is not None else ""
    stamp = frozenset(
        (row.id, row.text)
        for row in session.exec(select(AgentRule)).all()
        if row.source_kind in _PROMPT_KINDS
    )
    return url, stamp


def _repair_reviewer_flags(session: Session) -> None:
    """Recompute Needs a reviewer from stored prompt text after a classifier fix."""
    for row in session.exec(select(AgentRule)).all():
        if row.source_kind not in _PROMPT_KINDS:
            continue
        stopped, reviewer = _prompt_stopped(row.text)
        if row.reviewer_only == reviewer and row.stopped_by == stopped:
            continue
        row.reviewer_only = reviewer
        row.stopped_by = stopped
        session.add(row)


def _merge_maps(*maps: dict[str, str]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for mapping in maps:
        for old, new in mapping.items():
            merged.setdefault(old, new)
    return merged


def _checkout_rewrite_map(session: Session) -> dict[str, str]:
    workspace = _workspace(session)
    if workspace is None:
        return {}
    root = resolve_workspace_root(workspace)
    if not root.is_dir():
        logger.warning("checkout repair skipped; workspace root is not a directory: %s", root)
        return {}
    adapters = _adapters(workspace) or {adapter.value for adapter in CliAdapter}
    mapping: dict[str, str] = {}
    for path in _checkout_files(root, adapters):
        mapping = _merge_maps(mapping, prompt_rewrite_map(_read_text(path)))
    return mapping


def _source_rewrite_map(
    session: Session,
    row: AgentRule,
    agents: dict[str, StudioAgent],
    embed_map: dict[str, str],
    checkout_map: dict[str, str],
) -> dict[str, str]:
    if row.source_kind == AgentRuleSourceKind.ROLE_BODY:
        agent = agents.get(row.agent_slug)
        return prompt_rewrite_map(agent.role_body or "") if agent is not None else {}
    if row.source_kind == AgentRuleSourceKind.EVERY_AGENT_EMBED:
        return embed_map
    if row.source_kind == AgentRuleSourceKind.CHECKOUT_FILE:
        return checkout_map
    return {}


def _dedup_prompt_rows(session: Session) -> None:
    kept: dict[tuple[bool, str, str, str], AgentRule] = {}
    checked = checked_rule_ids(session)
    for row in session.exec(select(AgentRule)).all():
        if row.source_kind not in _PROMPT_KINDS:
            continue
        key = (row.every_agent, row.agent_slug, str(row.source_kind), _norm(row.text))
        prior = kept.get(key)
        if prior is None or (row.id in checked and prior.id not in checked):
            kept[key] = row
            row = prior
        if row is not None and row.id not in checked:
            session.delete(row)


def _repair_prompt_texts(session: Session) -> None:
    """Rewrite stored pre-R15 prompt fragments to whole stripped sentences."""
    url, stamp = _prompt_repair_stamp(session)
    if url and _PROMPT_REPAIR_STAMP.get(url) == stamp:
        return
    agents = {agent.slug: agent for agent in session.exec(select(StudioAgent)).all()}
    embed_map = _merge_maps(
        prompt_rewrite_map(_stage_embed_text()),
        prompt_rewrite_map(_chat_embed_text()),
    )
    checkout_map = _checkout_rewrite_map(session)
    for row in session.exec(select(AgentRule)).all():
        if row.source_kind not in _PROMPT_KINDS:
            continue
        mapping = _source_rewrite_map(session, row, agents, embed_map, checkout_map)
        repaired = mapping.get(_norm(row.text), mapping.get(row.text, ""))
        if not repaired or repaired == row.text:
            continue
        row.text = repaired
        stopped, reviewer = _prompt_stopped(repaired)
        row.stopped_by = stopped
        row.reviewer_only = reviewer
        session.add(row)
    session.flush()
    _dedup_prompt_rows(session)
    if url:
        _PROMPT_REPAIR_STAMP[url] = _prompt_repair_stamp(session)[1]


def _repair_guard_texts(session: Session) -> None:
    """Rewrite a first-fill fragment that stored the enum key as the rule."""
    for row in session.exec(
        select(AgentRule).where(AgentRule.source_kind == AgentRuleSourceKind.GUARD)
    ).all():
        try:
            guard = RuntimeGuard(row.guard_key)
        except ValueError:
            logger.warning("unknown guard_key %r on rule %s", row.guard_key, row.id)
            continue
        fragment = guard.value.replace("_", " ")
        if row.text == fragment:
            row.text = GUARD_RULE_TEXT[guard]
            session.add(row)


def _fill_every_agent(session: Session, seen: set[tuple[bool, str, str, str]]) -> None:
    if not _has_every_agent_rows(session):
        agents = list(session.exec(select(StudioAgent)).all())
        stage_any = True
        chat_any = any(agent.slug in _CHAT_SLUGS for agent in agents)
        blobs: list[str] = []
        if stage_any:
            blobs.append(_stage_embed_text())
        if chat_any:
            blobs.append(_chat_embed_text())
        for blob in blobs:
            for line in extract_obligation_lines(blob):
                stopped, reviewer = _prompt_stopped(line)
                _add_rule(
                    session,
                    every_agent=True,
                    agent_slug="",
                    source_kind=AgentRuleSourceKind.EVERY_AGENT_EMBED,
                    text=line,
                    stopped_by=stopped,
                    reviewer_only=reviewer,
                    seen=seen,
                )
        for guard in GUARD_RULE_TEXT:
            _add_rule(
                session,
                every_agent=True,
                agent_slug="",
                source_kind=AgentRuleSourceKind.GUARD,
                text=GUARD_RULE_TEXT[guard],
                stopped_by=STOPPED_BY_GUARD[guard],
                matcher_json=json.dumps({"kind": "commands", "guard": guard.value}),
                guard_key=guard.value,
                seen=seen,
            )
    if not _has_checkout_rows(session):
        _fill_checkout_files(session, seen)


def refresh_gate_handoff(
    session: Session,
    agent: StudioAgent,
    seen: set[tuple[bool, str, str, str]] | None = None,
) -> None:
    """Replace this agent's stored gate and handoff rows from its current JSON.

    A row somebody put a check on stays: the check would go with it.
    """
    checked = checked_rule_ids(session)
    for row in session.exec(
        select(AgentRule)
        .where(AgentRule.every_agent == False)  # noqa: E712
        .where(AgentRule.agent_slug == agent.slug)
        .where(
            col(AgentRule.source_kind).in_(
                (AgentRuleSourceKind.GATE_CHECK, AgentRuleSourceKind.HANDOFF_CHECK)
            )
        )
    ).all():
        if row.id not in checked:
            session.delete(row)
    session.flush()
    if seen is None:
        seen = _existing_keys(session)
    for text in _check_rows(agent.gate_checks_json, gate=True):
        _add_rule(
            session,
            every_agent=False,
            agent_slug=agent.slug,
            source_kind=AgentRuleSourceKind.GATE_CHECK,
            text=text,
            stopped_by="Nothing",
            seen=seen,
        )
    for text in _check_rows(agent.handoff_checks_json, gate=False):
        _add_rule(
            session,
            every_agent=False,
            agent_slug=agent.slug,
            source_kind=AgentRuleSourceKind.HANDOFF_CHECK,
            text=text,
            stopped_by="Nothing",
            seen=seen,
        )


def _fill_own(session: Session, agent: StudioAgent, seen: set[tuple[bool, str, str, str]]) -> None:
    if _has_own_rows(session, agent.slug):
        return
    for line in extract_obligation_lines(agent.role_body or ""):
        stopped, reviewer = _prompt_stopped(line)
        _add_rule(
            session,
            every_agent=False,
            agent_slug=agent.slug,
            source_kind=AgentRuleSourceKind.ROLE_BODY,
            text=line,
            stopped_by=stopped,
            reviewer_only=reviewer,
            seen=seen,
        )
    for prefix in AGENT_PATH_SCOPES.get(agent.slug, ()):
        _add_rule(
            session,
            every_agent=False,
            agent_slug=agent.slug,
            source_kind=AgentRuleSourceKind.FOLDER_LIMIT,
            text=f"Write only under {prefix}/",
            stopped_by="Path-scope settlement",
            matcher_json=json.dumps({"kind": "files"}),
            seen=seen,
        )
    refresh_gate_handoff(session, agent, seen)


def fill_missing(session: Session) -> None:
    """Write every-agent rows once, and own rows for each agent that has none."""
    seen = _existing_keys(session)
    _fill_every_agent(session, seen)
    _repair_guard_texts(session)
    _repair_prompt_texts(session)
    _repair_reviewer_flags(session)
    filled = _own_row_slugs(session)
    url = _session_url(session)
    for agent in session.exec(select(StudioAgent)).all():
        if agent.slug in filled:
            if url:
                _EMPTY_OWN_ATTEMPT.pop((url, agent.slug), None)
            continue
        token = _own_fill_token(agent)
        if url and _EMPTY_OWN_ATTEMPT.get((url, agent.slug)) == token:
            continue
        _fill_own(session, agent, seen)
        session.flush()
        if url and not _has_own_rows(session, agent.slug):
            _EMPTY_OWN_ATTEMPT[(url, agent.slug)] = token
    session.commit()


def drop_own_rows(session: Session, slug: str) -> None:
    """Delete an agent's own rules and checks, as the agent is deleted."""
    own = session.exec(
        select(AgentRule)
        .where(AgentRule.every_agent == False)  # noqa: E712
        .where(AgentRule.agent_slug == slug)
    ).all()
    for row in release_rules(session, list(own)):
        session.delete(row)
    for check in session.exec(
        select(AgentRuleCheck).where(AgentRuleCheck.agent_slug == slug)
    ).all():
        session.delete(check)
