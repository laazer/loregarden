"""The corpus: which document declares which mode, and who it reaches (AC1, AC11).

This table IS the definition of "agent-facing document". Nothing outside it is
scanned, which is why an unrouted file has to be a visible omission rather than
a silent one — a corpus that quietly stops describing the tree is the failure
this ticket is about, one level up.

**Routed means reachable from a code root, not mentioned.** `DOC_REFERENCE`
alone never routes anything: the retired pipeline-stages decoy named
`checkpoint_protocol_v1.md`, and two decoys citing each other would otherwise
route each other. The check is reachability from the kinds that start a path —
the shape the `ts-unreachable` gate already uses for this question.
`READ_BY_PEOPLE` routes nothing at all and is excluded, with the exclusion
stated in the row rather than implied.

**One resolution mode per document.** `PLACEHOLDER` for a document the control
plane renders into a prompt (the placeholder is resolved at the render choke
point, before the cap). `GENERATED_BLOCK` for the full table, which lives in
`docs/thresholds.md` alone. `STATED_PROVENANCE` for a document that is neither
rendered nor generated and still quotes a threshold: it carries a footnote
written by the same renderer, so a hand-edited one cannot drift.

`PLACEHOLDER` is also the recorded mode for a document that quotes nothing: the
column is never blank. A document that gains a quote and is NOT rendered must
move to `STATED_PROVENANCE`, which the staleness check then holds to the
registry.

**Visibility markers get no second convention.** A sentence only one consumer
should see is a marked block inside the single source, using the markers
already at `agents/mcp_context.py:70-85`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain import (
    Skill,
    SkillVersion,
    StudioAgent,
    StudioAgentVersion,
)
from sqlmodel import Session, col, select


class ResolutionMode(StrEnum):
    """How a document's Tier-1 quotes reach their live value."""

    #: `{{lg:threshold:KEY}}`, resolved at render by the prompt choke points.
    PLACEHOLDER = "placeholder"
    #: A marker-delimited block written by `scripts/generate_threshold_docs.py`.
    GENERATED_BLOCK = "generated_block"
    #: A marker-delimited footnote from the same renderer (AC3).
    STATED_PROVENANCE = "stated_provenance"


class ConsumerKind(StrEnum):
    """How a document reaches somebody. Only the first four start a path."""

    #: A module embeds the text into a prompt.
    PROMPT_EMBED = "prompt_embed"
    #: A role file names it, or a role body tells its agent to read it.
    ROLE_FILE = "role_file"
    #: Seeded into `skills.body` and served from there.
    SKILL_SEED = "skill_seed"
    #: An agent reads it out of the worktree it is standing in.
    READ_IN_TREE = "read_in_tree"
    #: Another source document names it. Routes nothing on its own.
    DOC_REFERENCE = "doc_reference"
    #: A person reads it. Routes nothing, and is excluded from the check.
    READ_BY_PEOPLE = "read_by_people"


#: The kinds a path may start from. `DOC_REFERENCE` and `READ_BY_PEOPLE` may not.
CODE_ROOT_KINDS = frozenset(
    {
        ConsumerKind.PROMPT_EMBED,
        ConsumerKind.ROLE_FILE,
        ConsumerKind.SKILL_SEED,
        ConsumerKind.READ_IN_TREE,
    }
)


@dataclass(frozen=True)
class DocConsumer:
    """One consumer of a document.

    For `DOC_REFERENCE`, `locator` is the source document that names this one —
    so the reference routes only when that document is itself routed.
    """

    kind: ConsumerKind
    locator: str


@dataclass(frozen=True)
class SourceDoc:
    """One corpus document: its mode, its consumers, and its markers."""

    path: str
    mode: ResolutionMode
    consumers: tuple[DocConsumer, ...]
    #: The `<!-- loregarden:… -->` markers this source actually uses.
    visibility_markers: tuple[str, ...] = ()
    #: Why this row is excluded from the routing check, when it is.
    exclusion_reason: str = ""
    #: For `STATED_PROVENANCE`: the keys its footnote lists. Empty means every
    #: row in the registry, which is what a fixture document declares.
    keys: tuple[str, ...] = field(default_factory=tuple)


_COMMON = "agent_context/agents/common_assets"
_MCP_CONTEXT = "server/loregarden/agents/mcp_context.py"
_CLI_EXECUTOR = "server/loregarden/agents/executors/cli.py"
_CODE_MAP = "server/loregarden/services/code_map.py"
_AGENT_REGISTRY = "server/loregarden/agents/registry.py"
_SKILL_SERVICE = "server/loregarden/services/skill_service.py"


def _embed(path: str, markers: tuple[str, ...] = ()) -> SourceDoc:
    return SourceDoc(
        path=path,
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.PROMPT_EMBED, locator=_MCP_CONTEXT),),
        visibility_markers=markers,
    )


SOURCE_DOCS: tuple[SourceDoc, ...] = (
    SourceDoc(
        path="AGENTS.md",
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(DocConsumer(kind=ConsumerKind.READ_IN_TREE, locator=_CODE_MAP),),
        keys=("AGENTS_MD_BUDGET_BYTES", "NESTED_RULES_BUDGET_BYTES"),
    ),
    SourceDoc(
        path="CLAUDE.md",
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(DocConsumer(kind=ConsumerKind.READ_IN_TREE, locator=_CLI_EXECUTOR),),
        keys=("CLAUDE_MD_BUDGET_BYTES",),
    ),
    # The full table, once. It was in both files above, where every run paid for
    # it twice over; they point here instead.
    SourceDoc(
        path="docs/thresholds.md",
        mode=ResolutionMode.GENERATED_BLOCK,
        consumers=(DocConsumer(kind=ConsumerKind.DOC_REFERENCE, locator="CLAUDE.md"),),
    ),
    _embed(f"{_COMMON}/loregarden_mcp_v1.md", ("loregarden:transport",)),
    _embed(f"{_COMMON}/memory_protocol_v1.md"),
    _embed(f"{_COMMON}/ui_primitives_v1.md"),
    _embed(f"{_COMMON}/workflow_enforcement_v1.md", ("loregarden:audience",)),
    SourceDoc(
        path=f"{_COMMON}/gdscript_reviewer_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.ROLE_FILE, locator=_AGENT_REGISTRY),),
    ),
    # Read out of the tree by the agent its role file sent there, so neither
    # rendered nor generated: it carries the footnote AC3 asks for.
    SourceDoc(
        path=f"{_COMMON}/test_selection_v1.md",
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/5_backend_implementer/backend_implementer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_fullstack_implementer/fullstack_implementer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.DOC_REFERENCE, locator=f"{_COMMON}/workflow_enforcement_v1.md"
            ),
        ),
        keys=("BASH_TOOL_TIMEOUT_MS",),
    ),
    # Role doctrine consolidation (3fe02e1e2, integration/lg-code-knowledge-273)
    # moved the Cards/REPEATED/LONG_LIST/SKELETON_WAIT_MS quotes out of
    # `ui_design_decision_v1.md` into this shared file. It is read directly by
    # the agent its role file sent there, so neither rendered nor generated.
    SourceDoc(
        path=f"{_COMMON}/ux_surfaces_v1.md",
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/misc_agents/ui_design_decision_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/misc_agents/visual_qa_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_frontend_implementer/frontend_implementer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_fullstack_implementer/fullstack_implementer_v1.md",
            ),
        ),
        keys=("CARDS_AT_MOST", "REPEATED", "LONG_LIST", "SKELETON_WAIT_MS"),
    ),
    # Named by four role files and, since lg-code-knowledge-1684, by
    # `services/review_directive/catalog.py`, which routes the waiver-truth risk
    # class at it. It quotes no number: §*Order and severity* is a table of tiers,
    # and the per-lane finding budget is quoted by the rendered directive through
    # `REVIEW_FINDING_BUDGET_PER_LANE`, not written here.
    SourceDoc(
        path=f"{_COMMON}/code_review_rules_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/misc_agents/architecture_reviewer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/misc_agents/security_reviewer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/9_static_qa/static_qa_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/5_backend_implementer/backend_implementer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_fullstack_implementer/fullstack_implementer_v1.md",
            ),
        ),
    ),
    SourceDoc(
        path=f"{_COMMON}/motion_v1.md",
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_frontend_implementer/frontend_implementer_v1.md",
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/6_fullstack_implementer/fullstack_implementer_v1.md",
            ),
        ),
        keys=(
            "T_FAST",
            "T_MED",
            "T_SLOW",
            "T_STAGGER",
            "STAGGER_SEQUENCE_MS",
            "ENTRANCE_DURATION_MS",
        ),
    ),
    SourceDoc(
        path=f"{_COMMON}/checkpoint_protocol_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/9_learning/learning_v1.md",
            ),
            DocConsumer(kind=ConsumerKind.DOC_REFERENCE, locator=f"{_COMMON}/loregarden_mcp_v1.md"),
        ),
    ),
    # Routed, not retired: its rule is live where the retired decoy's was dead.
    SourceDoc(
        path=f"{_COMMON}/ticket_template_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE, locator="agent_context/agents/2_spec/spec_v1.md"
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE, locator="agent_context/agents/1_planner/planner_v1.md"
            ),
            DocConsumer(
                kind=ConsumerKind.ROLE_FILE,
                locator="agent_context/agents/misc_agents/ticket_scoper_v1.md",
            ),
        ),
    ),
    # The skill the absorb-adapt stage reads, served from `skills.body`.
    SourceDoc(
        path="agent_context/skills/absorb-adapt/SKILL.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.SKILL_SEED, locator=_SKILL_SERVICE),),
    ),
    SourceDoc(
        path="agent_context/agents/misc_agents/visual_qa_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.ROLE_FILE, locator=_AGENT_REGISTRY),),
    ),
    SourceDoc(
        path="agent_context/agents/misc_agents/playtester_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.ROLE_FILE, locator=_AGENT_REGISTRY),),
    ),
    SourceDoc(
        path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(DocConsumer(kind=ConsumerKind.ROLE_FILE, locator=_AGENT_REGISTRY),),
    ),
    # A human-facing index, outside every render path. It routes nothing, and
    # retiring it is scope this ticket did not ask for — so the exclusion is
    # written down rather than left as a silence.
    SourceDoc(
        path="agent_context/agents/readme.md",
        mode=ResolutionMode.PLACEHOLDER,
        consumers=(
            DocConsumer(kind=ConsumerKind.READ_BY_PEOPLE, locator="agent_context/agents/readme.md"),
        ),
        exclusion_reason=(
            "a human-facing index of the agent tree: no module embeds it, no role file sends "
            "an agent to it, and deleting it is scope this ticket did not ask for"
        ),
    ),
)


def routed_paths(docs=SOURCE_DOCS) -> frozenset[str]:
    """Every document reachable from a consumer that is not a `DOC_REFERENCE`.

    A fixed point rather than a per-row check: AC11 says REACHABILITY, so a
    document the prompt-embedded module reaches *through* another document is
    routed, and a cycle of references with no code root is not.
    """
    declared = {row.path: row for row in docs}
    routed = {
        path
        for path, row in declared.items()
        if any(consumer.kind in CODE_ROOT_KINDS for consumer in row.consumers)
    }
    growing = True
    while growing:
        growing = False
        for path, row in declared.items():
            if path in routed:
                continue
            for consumer in row.consumers:
                if consumer.kind is not ConsumerKind.DOC_REFERENCE:
                    continue
                if consumer.locator != path and consumer.locator in routed:
                    routed.add(path)
                    growing = True
                    break
    return frozenset(routed)


#: Where a new prompt module would name a common asset. The reverse direction of
#: AC11 is checked over these: a doc wired in here and never declared fails.
#: Role files and skills reach an agent through their database rows rather than
#: their files, and `db_bodies` is the table's limb for those.
_CONSUMER_SCAN_GLOBS = (
    ("server/loregarden", "*.py"),
    (".lefthook/scripts", "*"),
    ("scripts", "*"),
    ("agent_context/orchestration", "*.yaml"),
)

_COMMON_ASSET_RE = re.compile(r"agents/common_assets/[A-Za-z0-9_.-]+\.md")


def documents_consumers_name(repo_root: Path) -> set[str]:
    """The common assets this control plane's own modules name, as corpus paths."""
    repo_root = Path(repo_root)
    found: set[str] = set()
    for folder, pattern in _CONSUMER_SCAN_GLOBS:
        root = repo_root / folder
        if not root.is_dir():
            continue
        for path in root.rglob(pattern):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            found.update(f"agent_context/{hit}" for hit in _COMMON_ASSET_RE.findall(text))
    return found


#: How a database body is named in the corpus, so a quote in one is reported at
#: an address an operator can find.
SKILL_BODY_PREFIX = "skills.body"
ROLE_BODY_PREFIX = "studio_agents.role_body"


#: Writers that are this control plane rather than a person. Anything else in a
#: version's `created_by` means somebody edited that body and owns it.
#: `db/versions/thresholds_in_skill_bodies.py` reads the same tuple from here, so
#: the audit cannot call a body operator-owned that the migration then rewrites.
#:
#: `reconcile` is the studio-agent reconciler and MUST be in this list: it wrote
#: 642 of the 765 `studio_agent_versions` rows on the live database (measured
#: 2026-11-26), so a list missing it calls 33 of 33 role bodies operator-owned
#: and the migration writes none of them. `0137` made that exact mistake and
#: refreshed 2 of 27 bodies; `migrations_block_kind_prompts.AUTOMATED_EDITORS`
#: records the lesson and is held in step by
#: `test_thresholds_in_skill_bodies_migration.py::test_the_machine_authors_are_the_ones_this_tree_writes`.
#: It is spelt out here rather than imported because that constant's module
#: imports `agents.registry`, and `scripts/generate_threshold_docs.py` imports
#: this one. `reconciler` is kept beside it: nothing writes it, and dropping it
#: would be a change to the skill gate this ticket did not ask for.
MACHINE_AUTHORS = ("migration", "seed", "reconcile", "reconciler")


def db_bodies(session: Session) -> dict[str, str | None]:
    """The bodies an agent actually reads, by address.

    `None` means an operator owns that body: this ticket rewrites nobody's text,
    so nothing here checks it either, and the audit publishes it as a document
    nothing evaluated. That is a different fact from "could not read it".

    Ownership is read the same two ways for both kinds, because
    `db/versions/thresholds_in_skill_bodies.py` leaves a body alone on exactly
    those two conditions: `built_in = 0`, or a person's row in the version
    history even while `built_in` stays 1. A role body read one way and
    rewritten another is the drift this ticket exists to stop, one level up.
    """
    bodies: dict[str, str | None] = {}
    person_edited_skills = _skills_a_person_edited(session)
    person_edited_agents = _agents_a_person_edited(session)
    for skill in session.exec(select(Skill)).all():
        owned = not skill.built_in or skill.id in person_edited_skills
        bodies[f"{SKILL_BODY_PREFIX}:{skill.slug}"] = None if owned else skill.body
    for agent in session.exec(select(StudioAgent)).all():
        owned = not agent.built_in or agent.id in person_edited_agents
        bodies[f"{ROLE_BODY_PREFIX}:{agent.slug}"] = None if owned else agent.role_body
    return bodies


def _skills_a_person_edited(session: Session) -> set[str]:
    """Skill ids a person's edit is in the version history of.

    One query for the whole history rather than one per skill: `db_bodies` is on
    the doctor check's path and asks this of every row in the table.
    """
    return set(
        session.exec(
            select(col(SkillVersion.skill_id)).where(
                col(SkillVersion.created_by).notin_(MACHINE_AUTHORS)
            )
        ).all()
    )


def _agents_a_person_edited(session: Session) -> set[str]:
    """Agent ids a person's edit is in the version history of."""
    return set(
        session.exec(
            select(col(StudioAgentVersion.agent_id)).where(
                col(StudioAgentVersion.created_by).notin_(MACHINE_AUTHORS)
            )
        ).all()
    )


__all__ = [
    "CODE_ROOT_KINDS",
    "MACHINE_AUTHORS",
    "ROLE_BODY_PREFIX",
    "SKILL_BODY_PREFIX",
    "SOURCE_DOCS",
    "ConsumerKind",
    "DocConsumer",
    "ResolutionMode",
    "SourceDoc",
    "db_bodies",
    "documents_consumers_name",
    "routed_paths",
]


#: The modules that put a common asset in front of an agent: the prompt builder,
#: and the registry that names a role file.
_ASSET_EMBEDDERS = (_MCP_CONTEXT, _AGENT_REGISTRY)


def common_assets_without_a_reader(repo_root: Path) -> list[str]:
    """Common assets no role file names and no prompt module embeds.

    Read from the tree rather than from `SOURCE_DOCS`, so an asset nobody
    declared is caught too: 21 KB of pipeline rules reached no agent for months
    because the only files naming them were a human index and each other. Another
    asset naming one counts only when that asset has a reader itself.
    """
    repo_root = Path(repo_root)
    agents = repo_root / "agent_context" / "agents"
    assets = {path.name: path for path in sorted((agents / "common_assets").glob("*.md"))}
    readers = [repo_root / module for module in _ASSET_EMBEDDERS]
    readers += [
        path
        for path in agents.rglob("*.md")
        if path.name.lower() != "readme.md" and path.parent != agents / "common_assets"
    ]
    unread = dict(assets)
    while readers:
        text = readers.pop().read_text(encoding="utf-8")
        for name in [name for name in unread if name in text]:
            readers.append(unread.pop(name))
    return [path.relative_to(repo_root).as_posix() for path in unread.values()]
