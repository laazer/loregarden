import json
import logging
from pathlib import Path
from uuid import uuid4

import yaml
from loregarden.config import settings
from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    Ticket,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkflowTemplateVersion,
)
from sqlmodel import Session, select

try:
    from yaml import CSafeLoader as _SafeLoader
except ImportError:  # silent-ok: a PyYAML built without libyaml parses identically, only slower
    from yaml import SafeLoader as _SafeLoader

logger = logging.getLogger(__name__)

# Fields captured verbatim in each WorkflowTemplateVersion snapshot. Must match the
# migration backfill (0022) so restore round-trips cleanly.
_TEMPLATE_SNAPSHOT_FIELDS = (
    "slug",
    "name",
    "description",
    "stages_json",
    "transitions_json",
    "gate_commands_json",
    "source_path",
    "built_in",
)


def template_snapshot(tpl: WorkflowTemplate) -> dict:
    return tpl.model_dump(include=set(_TEMPLATE_SNAPSHOT_FIELDS))


def write_template_version(
    session: Session, tpl: WorkflowTemplate, *, created_by: str, change_note: str = ""
) -> None:
    session.add(
        WorkflowTemplateVersion(
            id=str(uuid4()),
            template_id=tpl.id,
            version=tpl.version,
            snapshot_json=json.dumps(template_snapshot(tpl)),
            created_by=created_by,
            change_note=change_note or "",
        )
    )


AC_CHECKLIST_PLACEHOLDER = "{{acceptance_criteria}}"
PLAYTEST_SCENES_PLACEHOLDER = "{{playtest_scenes}}"
TICKET_INTENT_PLACEHOLDER = "{{ticket_intent}}"

#: What a human gate asks for when the ticket carries no description to judge
#: against. Deliberately about feel rather than pass/fail: everything with a
#: yes/no answer has already been evidenced by an agent upstream.
GENERIC_INTENT_ITEM = (
    "Play it and judge what no agent can — whether it feels, reads, and behaves "
    "the way this change was meant to"
)

#: What the operator is told when the scenes this change touches could not be
#: read off the branch — a missing repo, an unknown branch, a git failure. The
#: step still has to happen, so it is stated generically rather than dropped.
UNRESOLVED_SCENES_ITEM = (
    "Open the scene(s) this change touches in the editor and run them — "
    "the branch diff could not be read, so identify them from the ticket's changes"
)

#: A description can run to 40 KB of spec. The gate quotes what the change is for.
MAX_INTENT_CHARS = 400


def _lead(text: str) -> str:
    """The first paragraph of prose in ``text``, cut at a word past the limit.

    Skips headings and ``**Label:** value`` lines, which is how an imported
    description opens; a description made only of those is quoted from its start.
    """
    paragraphs = [" ".join(p.split()) for p in text.split("\n\n")]
    prose = [p for p in paragraphs if p and not p.startswith(("#", "**"))]
    lead = prose[0] if prose else " ".join(text.split())
    if len(lead) <= MAX_INTENT_CHARS:
        return lead
    return lead[:MAX_INTENT_CHARS].rsplit(" ", 1)[0].rstrip() + " …"


def expand_gate_checklist(
    ticket: Ticket, checklist: list[str], *, scenes: list[str] | None = None
) -> list[str]:
    """Expand a stage's static checklist into ticket-specific items.

    An ``{{acceptance_criteria}}`` entry is replaced by one concrete play-test
    item per acceptance criterion, so each gate lists what actually needs
    exercising for this change instead of the same generic bullet every time.
    A ``{{playtest_scenes}}`` entry is replaced by one item per scene file the
    ticket's branch touches, so "run the affected scenes" names the files to
    open instead of leaving the operator to work them out.
    A ``{{ticket_intent}}`` entry is replaced by what this change set out to do,
    which is the part of a gate no agent can sign off. Anything with a yes/no
    answer belongs to a stage upstream, not here.

    ``scenes`` distinguishes *resolved and empty* (``[]`` — the branch changes no
    scene, so there is nothing to open and the placeholder drops) from
    *unresolved* (``None`` — the diff could not be read, so the step is kept in
    generic form rather than silently disappearing).

    Every other entry passes through unchanged.

    Idempotent: an already-expanded checklist contains no placeholder and is
    returned as-is. Callers apply this on both the write and read path so a raw
    token can never reach the UI, even if a gate was recorded while the workflow
    yaml and this code were out of sync.
    """
    try:
        criteria = json.loads(ticket.acceptance_criteria_json or "[]")
    except json.JSONDecodeError:
        # The placeholder then expands to nothing, and a gate with no play-test
        # steps looks exactly like a ticket that needed none.
        logger.warning(
            "Unreadable acceptance_criteria_json on ticket %s; play-test checklist will be empty",
            ticket.id,
            exc_info=True,
        )
        criteria = []
    expanded: list[str] = []
    for item in checklist:
        token = item.strip()
        if token == AC_CHECKLIST_PLACEHOLDER:
            expanded.extend(
                f"Play-test by hand — {str(c).strip()}" for c in criteria if str(c).strip()
            )
        elif token == TICKET_INTENT_PLACEHOLDER:
            intent = (ticket.description or "").strip()
            expanded.append(
                f"Play it and judge whether it delivers what the ticket asked for — {_lead(intent)}"
                if intent
                else GENERIC_INTENT_ITEM
            )
        elif token == PLAYTEST_SCENES_PLACEHOLDER:
            if scenes is None:
                expanded.append(UNRESOLVED_SCENES_ITEM)
            else:
                expanded.extend(f"Open `{scene}` and play through this change" for scene in scenes)
        else:
            expanded.append(item)
    return expanded


def safe_load_yaml_file(path: Path):
    """`yaml.safe_load` of ``path``, through libyaml's parser when PyYAML has it.

    The same safe constructor and the same values, about five times faster.
    Every app start reads every template, and every stage resolution reads the
    workspace override.
    """
    with path.open(encoding="utf-8") as f:
        return yaml.load(f, Loader=_SafeLoader)  # noqa: S506 — a safe loader


def load_workflow_yaml(path: Path) -> dict:
    return safe_load_yaml_file(path)


def sync_workflow_templates(session: Session) -> list[WorkflowTemplate]:
    """Seed built-in workflow templates from YAML **when missing**.

    The DB is the source of truth for workflow templates. This is a one-time seed:
    an existing slug is left untouched (never overwritten from YAML), so DB edits
    and version history survive. Returns the templates newly seeded this call.
    """
    templates_dir = settings.workflow_templates_dir
    if not templates_dir.exists():
        return []

    seeded: list[WorkflowTemplate] = []
    for path in sorted(templates_dir.glob("*.yaml")):
        data = load_workflow_yaml(path)
        slug = data["slug"]
        existing = session.exec(
            select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)
        ).first()
        if existing:
            continue
        tpl = WorkflowTemplate(
            slug=slug,
            name=data.get("name", slug),
            description=data.get("description", ""),
            stages_json=json.dumps(data.get("stages", [])),
            transitions_json=json.dumps(data.get("transitions", [])),
            source_path=str(path.relative_to(settings.repo_root)),
            version=1,
            built_in=True,
        )
        session.add(tpl)
        session.flush()
        write_template_version(session, tpl, created_by="seed")
        seeded.append(tpl)
    if seeded:
        session.commit()
    for tpl in seeded:
        session.refresh(tpl)
    return seeded


def get_template_stages(template: WorkflowTemplate) -> list[WorkflowStageDef]:
    raw = json.loads(template.stages_json or "[]")
    return [WorkflowStageDef.model_validate(item) for item in raw]


def get_template_stages_at_version(
    session: Session, template: WorkflowTemplate, version: int | None
) -> list[WorkflowStageDef]:
    """Resolve stage definitions from a pinned template version snapshot, so an
    in-flight ticket runs against the definition it started under even if the
    template is later edited. Falls back to the live template when unpinned
    (pre-versioning rows) or when the snapshot is missing."""
    snap = _pinned_snapshot(session, template, version)
    if snap is None:
        return get_template_stages(template)
    raw = json.loads(snap.get("stages_json") or "[]")
    return [WorkflowStageDef.model_validate(item) for item in raw]


def get_template_transitions_at_version(
    session: Session, template: WorkflowTemplate, version: int | None
) -> list[dict[str, str]]:
    """The transitions that go with `get_template_stages_at_version`'s stages.

    The two must come from the same version. Transitions used to be read from the
    live template whatever the pin, so an edit that added a stage (`implement` →
    `verify`) sent every ticket pinned before it to a stage it does not have.
    """
    snap = _pinned_snapshot(session, template, version)
    raw = template.transitions_json if snap is None else snap.get("transitions_json") or "[]"
    return StateMachine.parse_transitions(raw)


def get_template_gate_commands_at_version(
    session: Session, template: WorkflowTemplate, version: int | None
) -> list[str]:
    """The workflow-level gate commands that go with `get_template_stages_at_version`.

    Same version, same reason as the transitions: a ticket pinned before a
    publish that added a workflow gate keeps running without it, as it keeps
    running without a stage gate added then. A snapshot written before the field
    existed has no key, which is the empty list it meant.
    """
    snap = _pinned_snapshot(session, template, version)
    raw = template.gate_commands_json if snap is None else snap.get("gate_commands_json") or "[]"
    return [str(command) for command in json.loads(raw or "[]")]


def _pinned_snapshot(
    session: Session, template: WorkflowTemplate, version: int | None
) -> dict | None:
    """The snapshot a pin resolves to, or None where the live template answers."""
    if version is None or version == template.version:
        return None
    row = session.exec(
        select(WorkflowTemplateVersion).where(
            WorkflowTemplateVersion.template_id == template.id,
            WorkflowTemplateVersion.version == version,
        )
    ).first()
    return json.loads(row.snapshot_json or "{}") if row else None


def stage_display_name(template: WorkflowTemplate, stage_key: str) -> str:
    for stage in get_template_stages(template):
        if stage.key == stage_key:
            return stage.name
    return stage_key.replace("_", " ").title()
