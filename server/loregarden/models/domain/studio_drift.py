"""What a Studio publish would change about the workflow that actually runs."""

from __future__ import annotations

from enum import Enum

from sqlmodel import Field, SQLModel


class StageFieldDrift(SQLModel):
    """One field of one stage that differs between draft and template.

    Values are rendered with `repr` rather than typed: this crosses the API to be
    displayed, and a stage field may be a bool, a string, or a list of routes.
    """

    field: str
    draft: str
    template: str


class StrandedInstances(SQLModel):
    """Live tickets that would lose the stage they are currently sitting on."""

    count: int = 0
    stage_keys: list[str] = Field(default_factory=list)
    ticket_ids: list[str] = Field(default_factory=list)


class UngatedEdgeReason(str, Enum):
    """Why a draft edge may run none of a workspace's transition-script gates."""

    #: The draft adds this edge; the script has never been asked about it, and a
    #: script that keys on stage names will not model it.
    NEW_EDGE = "new_edge"
    #: The last time this edge ran there, the script rejected its name.
    LAST_UNMODELED = "last_unmodeled"


class UngatedEdge(SQLModel):
    """One draft edge whose workspace transition-script gates may not run.

    A workspace transition script that does not recognise an edge's name passes
    it with none of its gates run (`gate_runner._is_undefined_transition`). A
    stage renamed or added here is the way an edge gets a name no script knows,
    which is how blob-sprite-studio-185's lint gate stopped running
    (lg-milestone-that-2831).
    """

    workspace_slug: str
    from_stage: str
    to_stage: str
    reason: UngatedEdgeReason


class WorkflowDrift(SQLModel):
    """The difference between a draft and the template it publishes to.

    `published=False` means the draft has never been published, which is not
    drift — there is nothing to have drifted from.
    """

    slug: str
    published_template_slug: str = ""
    published: bool = False
    drifted: bool = False
    stages_added: list[str] = Field(default_factory=list)
    stages_removed: list[str] = Field(default_factory=list)
    stages_changed: dict[str, list[StageFieldDrift]] = Field(default_factory=dict)
    draft_transition_count: int = 0
    template_transition_count: int = 0
    #: The workflow-level gate commands each side runs on every handoff. A
    #: difference is drift: publishing adds or drops a gate on every stage.
    draft_gate_commands: list[str] = Field(default_factory=list)
    template_gate_commands: list[str] = Field(default_factory=list)
    template_version: int = 0
    stranded: StrandedInstances = Field(default_factory=StrandedInstances)
    #: Draft edges a workspace's transition script may not gate.
    ungated_edges: list[UngatedEdge] = Field(default_factory=list)
    #: Workspaces running this template whose orchestration profile could not
    #: be read, so their gate coverage is unknown: "<slug>: <why>".
    unreadable_profiles: list[str] = Field(default_factory=list)
