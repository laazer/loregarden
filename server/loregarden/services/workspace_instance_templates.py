"""Every workspace's instance templates, from the three places they are defined.

- **code** — loregarden's own `server` and `client`, in `local_instances.py`,
  which snapshot the database and boot sandboxed. Only the `loregarden`
  workspace has these.
- **file** — the workspace's committed `.loregarden/instances.yaml`, read from
  its primary checkout — or, asked on a ticket's behalf, from the ticket's own
  tree first (`ticket_template_file`), since a file committed by a tree still
  in flight is not on the primary checkout's branch yet. When neither has it,
  from the base branch as landed, since the checkout may be on another branch.
- **stored** — rows a person created on the Instances page.

Templates are named `<workspace>/<name>` so two workspaces' `api` do not
collide. Within a workspace a name is taken once, in that order: a stored row
whose name a file or code template already uses is *shadowed* — kept, shown
with a warning, never launched — so a template committed to the repo cannot
be replaced by one typed into a form.

Read on every call rather than cached: a file edited in a worktree, or a row
saved a second ago, is what the next launch should see. A file that does not
parse is reported on its workspace, not skipped — a template set that silently
went empty is a launch button that silently disappeared.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from lore_eden.instances import (
    FileInstanceRegistry,
    InstanceTemplate,
    LaunchContext,
    LaunchRequest,
    LaunchSpec,
    SpecTemplate,
    TemplateFileError,
    TemplateInfo,
    TemplateSpec,
    UnknownTemplateError,
    list_worktrees,
    validate_spec,
)
from loregarden.db import session as db
from loregarden.models.domain import InstanceTemplateRecord, Ticket, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.instance_launch_env import without_control_plane_venv
from loregarden.services.tickets.ticket_template_file import (
    TEMPLATE_FILE,
    TemplateFileCopy,
    landed_copy,
    primary_copy,
    ticket_copy,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

SEPARATOR = "/"


class TemplateOrigin(StrEnum):
    CODE = "code"
    FILE = "file"
    STORED = "stored"


def qualified(workspace_slug: str, name: str) -> str:
    return f"{workspace_slug}{SEPARATOR}{name}"


@dataclass
class TemplateEntry:
    name: str
    qualified_name: str
    origin: TemplateOrigin
    #: The launchable template; None when shadowed or invalid.
    template: InstanceTemplate | None
    #: The spec, for file and stored entries — what the page shows and edits.
    spec: TemplateSpec | None = None
    #: A stored row whose name a file or code template already took.
    shadowed_by: TemplateOrigin | None = None
    #: Why a stored row cannot be used, when it does not validate.
    error: str = ""
    record_id: str | None = None


@dataclass
class WorkspaceTemplates:
    slug: str
    name: str
    repo_root: Path
    template_file: Path
    #: Whether the file exists — an empty one declares no templates but is there.
    file_exists: bool = False
    #: Where the file entries were read: `template_file`, or the ticket's own
    #: copy (a worktree path, or `<branch>:<file>`) when asked for a ticket.
    file_source: str = ""
    #: Why the file could not be read or parsed; empty when fine or absent.
    file_error: str = ""
    #: File entries ignored because code already took the name.
    conflicts: list[str] = field(default_factory=list)
    entries: list[TemplateEntry] = field(default_factory=list)

    def launchable(self) -> list[TemplateEntry]:
        return [entry for entry in self.entries if entry.template is not None]


#: Code templates by workspace slug: loregarden's own, registered by
#: `local_instances` so this module does not import it (it imports this one).
CodeTemplates = Callable[[], dict[str, list[InstanceTemplate]]]


def _stored_entries(
    session: Session, workspace: Workspace, make: Callable[[TemplateSpec], InstanceTemplate]
) -> list[TemplateEntry]:
    rows = session.exec(
        select(InstanceTemplateRecord)
        .where(InstanceTemplateRecord.workspace_id == workspace.id)
        .order_by(InstanceTemplateRecord.name)
    ).all()
    entries = []
    for row in rows:
        entry = TemplateEntry(
            name=row.name,
            qualified_name=qualified(workspace.slug, row.name),
            origin=TemplateOrigin.STORED,
            template=None,
            record_id=row.id,
        )
        try:
            entry.spec = validate_spec(json.loads(row.spec_json))
        except (TemplateFileError, ValueError) as exc:
            # Stored before a rule tightened, or edited outside the API. Shown
            # with the reason on the page; the rest of the workspace still works.
            logger.warning("stored instance template %s is invalid: %s", entry.qualified_name, exc)
            entry.error = str(exc)
        else:
            entry.template = make(entry.spec)
        entries.append(entry)
    return entries


class _DeactivatedVenv:
    """A template whose built spec does not carry the control plane's venv.

    Wraps every file and stored template — the ones that run another
    workspace's toolchain — at the one place they are made, so a new caller
    cannot get an un-wrapped one. loregarden's own code templates are not
    built here and keep the activation they want (lg-carry-product-3529).
    """

    def __init__(self, inner: InstanceTemplate) -> None:
        self._inner = inner

    def describe(self) -> TemplateInfo:
        return self._inner.describe()

    def build(self, request: LaunchRequest, ctx: LaunchContext) -> LaunchSpec:
        return without_control_plane_venv(self._inner.build(request, ctx))


def _spec_maker(
    slug: str, repo: Path, registry: FileInstanceRegistry
) -> Callable[[TemplateSpec], InstanceTemplate]:
    def make(spec: TemplateSpec) -> InstanceTemplate:
        return _DeactivatedVenv(
            SpecTemplate(
                spec,
                name=qualified(slug, spec.name),
                project=slug,
                worktrees=lambda: list_worktrees(repo),
                registry=registry,
            )
        )

    return make


def _code_entries(templates: list[InstanceTemplate]) -> list[TemplateEntry]:
    entries = []
    for template in templates:
        name = template.describe().name
        entries.append(
            TemplateEntry(
                name=name.split(SEPARATOR, 1)[-1],
                qualified_name=name,
                origin=TemplateOrigin.CODE,
                template=template,
            )
        )
    return entries


def _add_file_entries(
    found: WorkspaceTemplates,
    make: Callable[[TemplateSpec], InstanceTemplate],
    copy: TemplateFileCopy,
) -> None:
    try:
        specs = copy.specs()
    except TemplateFileError as exc:
        logger.warning("instance template file for %s is unusable: %s", found.slug, exc)
        found.file_error = str(exc)
        return
    taken = {entry.name for entry in found.entries}
    for spec in specs:
        if spec.name in taken:
            found.conflicts.append(
                f"{TEMPLATE_FILE}: {spec.name!r} is already a code template; the file's entry is ignored"
            )
            continue
        found.entries.append(
            TemplateEntry(
                name=spec.name,
                qualified_name=qualified(found.slug, spec.name),
                origin=TemplateOrigin.FILE,
                template=make(spec),
                spec=spec,
            )
        )


def collect_one(
    session: Session,
    workspace: Workspace,
    registry: FileInstanceRegistry,
    code: list[InstanceTemplate],
    ticket: Ticket | None = None,
) -> WorkspaceTemplates:
    """One workspace's templates, with what is wrong with any of them.

    With ``ticket`` (one of this workspace's), the file is read from the
    ticket's own tree when that tree commits one, and from the primary
    checkout otherwise, or the landed base branch when that checkout has none.
    """
    root = resolve_workspace_root(workspace)
    primary = primary_copy(root)
    own = ticket_copy(session, ticket, root) if ticket is not None else None
    committed = own
    if committed is None and not (root / TEMPLATE_FILE).is_file():
        committed = landed_copy(workspace, root)
    copy = committed or primary
    found = WorkspaceTemplates(
        slug=workspace.slug,
        name=workspace.name,
        repo_root=root,
        template_file=root / TEMPLATE_FILE,
        file_exists=committed is not None or (root / TEMPLATE_FILE).is_file(),
        file_source=copy.location,
    )
    make = _spec_maker(workspace.slug, root, registry)
    found.entries.extend(_code_entries(code))
    _add_file_entries(found, make, copy)
    taken = {entry.name: entry.origin for entry in found.entries}
    for entry in _stored_entries(session, workspace, make):
        if entry.name in taken:
            entry.shadowed_by = taken[entry.name]
            entry.template = None
        found.entries.append(entry)
    return found


def _own_ticket(workspace: Workspace, ticket: Ticket | None) -> Ticket | None:
    """``ticket`` when it belongs to ``workspace``: another workspace's tree is not this one's."""
    if ticket is not None and ticket.workspace_id == workspace.id:
        return ticket
    return None


def collect(
    session: Session,
    registry: FileInstanceRegistry,
    code_templates: CodeTemplates,
    ticket: Ticket | None = None,
) -> list[WorkspaceTemplates]:
    """Every workspace's templates, ``ticket``'s own workspace read from its tree."""
    code = code_templates()
    return [
        collect_one(
            session,
            workspace,
            registry,
            code.get(workspace.slug, []),
            _own_ticket(workspace, ticket),
        )
        for workspace in sorted(active_workspaces(session), key=lambda ws: ws.name)
    ]


class WorkspaceTemplateSource:
    """A lore-eden `TemplateSource` over every workspace, read fresh per call.

    `for_ticket` returns one scoped to a ticket, whose own workspace's file is
    read from the ticket's tree — what a run's launch and listing must see.
    """

    def __init__(
        self,
        registry: FileInstanceRegistry,
        code_templates: CodeTemplates,
        ticket_id: str | None = None,
    ) -> None:
        self._registry = registry
        self._code_templates = code_templates
        self._ticket_id = ticket_id

    def for_ticket(self, ticket_id: str) -> WorkspaceTemplateSource:
        """This source, with ``ticket_id``'s workspace read from that ticket's tree."""
        return WorkspaceTemplateSource(self._registry, self._code_templates, ticket_id)

    def _ticket(self, session: Session) -> Ticket | None:
        if self._ticket_id is None:
            return None
        ticket = session.get(Ticket, self._ticket_id)
        if ticket is None:
            logger.warning(
                "instance templates were asked for ticket %s, which no longer exists; "
                "reading every workspace's primary checkout",
                self._ticket_id,
            )
        return ticket

    def collect(self, session: Session | None = None) -> list[WorkspaceTemplates]:
        """Every workspace's templates; in ``session`` when a request has one."""
        if session is not None:
            return collect(session, self._registry, self._code_templates, self._ticket(session))
        with Session(db.engine) as own:
            return collect(own, self._registry, self._code_templates, self._ticket(own))

    def for_workspace(
        self, session: Session, workspace: Workspace, ticket: Ticket | None = None
    ) -> WorkspaceTemplates:
        """One workspace's templates, read fresh, without touching the others.

        Separate from `collect` because the callers that ask about a single
        workspace — the review lane asking whether the instance it named
        resolves — would otherwise read every other workspace's
        `.loregarden/instances.yaml` off disk to answer one question. With
        ``ticket``, the file comes from that ticket's tree when it has one.
        """
        return collect_one(
            session,
            workspace,
            self._registry,
            self._code_templates().get(workspace.slug, []),
            _own_ticket(workspace, ticket),
        )

    def get(self, name: str) -> InstanceTemplate:
        for workspace in self.collect():
            for entry in workspace.entries:
                if entry.qualified_name == name and entry.template is not None:
                    return entry.template
        raise UnknownTemplateError(name)

    def describe_all(self) -> list[TemplateInfo]:
        return [
            entry.template.describe()
            for workspace in self.collect()
            for entry in workspace.launchable()
            if entry.template is not None
        ]
