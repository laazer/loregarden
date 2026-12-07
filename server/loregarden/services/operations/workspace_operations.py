"""Registering a workspace, creating its repository, and bootstrapping it.

Three operations, because the three callers are asking three different things:

- `WORKSPACE_CREATE` records the row. MCP, the CLI and the add-workspace modal
  all ask for exactly that, and none of them names a GitHub account — so the
  argument does not exist on this operation at all.
- `WORKSPACE_REPOSITORY_CREATE` is the Workspaces table's *Create repository*
  button: one atomic `initialize_repository` at a path that has no repository,
  refusing with the inspection detail when something is already there. The
  button is offered only on a row that says the repository is missing, so a
  second click is a stale click and keeps saying so (criterion 12).
- `WORKSPACE_BOOTSTRAP` is the agent's and the operator's: the whole ladder,
  re-runnable, reporting every rung, and the only way to reach GitHub. It is
  not offered over REST, because a route that installed into whatever is at the
  path would duplicate the table's separate install-PR action.

Creating on GitHub is opt-in (`create_github`) and names its account
explicitly. The two routes the client calls cannot reach it: they run the first
two operations, which have no such argument. An orchestrated pipeline agent
cannot set it either — `ORCHESTRATED_DENIED_MCP_ARGUMENTS` refuses it in
`mcp.tools.execute_tool`, which is the only place that holds, since the
permission bridge blanket-approves every non-denied tool on an `auto_approve`
run and a direct `/mcp` POST never reaches the bridge.
"""

from __future__ import annotations

from loregarden.models.domain import Workspace
from loregarden.services.memory_scope import require_bare_segment
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.organization_gate_service import workspace_for_slug
from loregarden.services.workflow_service import WorkflowService
from loregarden.services.workspace_bootstrap import BootstrapReport, bootstrap_workspace
from loregarden.services.workspace_github import GithubTarget
from loregarden.services.workspace_repository import initialize_repository, inspect_workspace
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlmodel import Session

#: The default every caller of `create_workspace` has always got.
DEFAULT_WORKFLOW_TEMPLATE = "loregarden-tdd"


class _Arguments(BaseModel):
    """Unknown keys are refused, as every operation tool's schema says."""

    model_config = ConfigDict(
        extra="forbid", use_attribute_docstrings=True, str_strip_whitespace=True
    )


class WorkspaceCreateRequest(_Arguments):
    slug: str = Field(min_length=1)
    """Workspace slug, e.g. tinkercg. Unique; the tool refuses an existing one."""
    name: str = Field(min_length=1)
    """Display name, e.g. TinkerCG."""
    repo_path: str = Field(default=".", min_length=1)
    """Absolute path to this project's checkout. It need not exist yet — bootstrap creates it. Never the empty string."""
    workflow_template_slug: str = DEFAULT_WORKFLOW_TEMPLATE
    """Which workflow its tickets run."""
    orchestration_profile_slug: str = ""
    """Optional orchestration profile; the workspace default when empty."""

    @field_validator("slug")
    @classmethod
    def _slug_is_one_path_segment(cls, value: str) -> str:
        """The slug becomes a directory name, so it is asked the one slug rule HERE.

        `memory_scope.require_bare_segment` is that rule, and this calls it
        rather than restating it: two spellings of one hazard drift, and the
        second one to drift is the one nobody is reading. It used to be asked
        only downstream, inside `graph_path_for_workspace`, so a slug like
        `../other` was written to the `workspaces` row and refused later, at the
        first memory write, as a `ValueError` raised at a caller who had not
        supplied it (lg-carry-product-2951).

        The words are this boundary's own, though. That function's message
        argues about relocating a live workspace's graph file, which has not
        happened at creation time, and `api/operation_routes` answers with
        `include_context=False` — so every word the caller reads has to be in
        the message itself.

        `''` never reaches here: `min_length=1` refuses it first, and
        `str_strip_whitespace` makes a whitespace-only slug the same refusal.
        That matters, because `require_bare_segment("")` legitimately RETURNS
        `''` — downstream it means "the shared base file".
        """
        try:
            require_bare_segment(value)
        except ValueError as exc:
            raise ValueError(
                f"workspace slug {value!r} cannot be a directory name: a workspace slug "
                "must be a single path segment, because it becomes the directory holding "
                "that workspace's memory graph. Allowed are letters, digits, `_`, `.` and "
                "`-`; it must start with a letter, digit or `_`; `.` and `..` are refused"
            ) from exc
        return value


class WorkspaceSlug(_Arguments):
    workspace_slug: str = Field(min_length=1)
    """Workspace slug, e.g. tinkercg."""


class WorkspaceBootstrapRequest(WorkspaceSlug):
    create_github: bool = False
    """Also create the private GitHub repository, set `origin` and push `main`. Off unless you say so; denied to orchestrated agent runs."""
    github_account: str = ""
    """The GitHub account to act as, by name. Required with create_github: that account's own token is used, never whichever `gh` account is active."""
    github_repo_name: str = ""
    """Repository name on GitHub; the workspace slug when empty."""

    @model_validator(mode="after")
    def _account_is_named(self) -> WorkspaceBootstrapRequest:
        if self.create_github and not self.github_account:
            raise ValueError(
                "create_github needs github_account: the account is passed explicitly, "
                "and there is no 'use whichever gh account is active'"
            )
        return self

    def target(self, workspace: Workspace) -> GithubTarget | None:
        """The repository to create, or None when the caller did not opt in."""
        if not self.create_github:
            return None
        return GithubTarget(
            account=self.github_account, name=self.github_repo_name or workspace.slug
        )


class WorkspaceCreated(BaseModel):
    id: str
    slug: str
    name: str
    workflow_template_slug: str
    repo_path: str
    repo_root: str
    repo_state: str
    #: What a caller does next when the repository is not there yet.
    next_step: str


class RepositoryCreated(BaseModel):
    """What the Workspaces table reads back after creating a repository."""

    slug: str
    repo_root: str
    #: Empty when `lefthook install` activated the hooks; otherwise what to run.
    follow_up: str


def _create(session: Session, request: WorkspaceCreateRequest, _caller: Caller) -> WorkspaceCreated:
    workspace = WorkflowService(session).create_workspace(
        slug=request.slug,
        name=request.name,
        workflow_template_slug=request.workflow_template_slug,
        repo_path=request.repo_path,
        orchestration_profile_slug=request.orchestration_profile_slug,
    )
    found = inspect_workspace(workspace)
    return WorkspaceCreated(
        id=workspace.id,
        slug=workspace.slug,
        name=workspace.name,
        workflow_template_slug=request.workflow_template_slug,
        repo_path=workspace.repo_path,
        repo_root=str(found.root),
        repo_state=found.state,
        next_step=found.detail,
    )


def _rest_create(_session: Session, created: WorkspaceCreated) -> dict:
    """The four keys the add-workspace modal has always read back."""
    return {
        "id": created.id,
        "slug": created.slug,
        "name": created.name,
        "workflow_template_slug": created.workflow_template_slug,
    }


def _create_repository(
    session: Session, request: WorkspaceSlug, _caller: Caller
) -> RepositoryCreated:
    workspace = workspace_for_slug(session, request.workspace_slug)
    created = initialize_repository(workspace)
    return RepositoryCreated(
        slug=workspace.slug, repo_root=str(created.root), follow_up=created.follow_up
    )


def _bootstrap(
    session: Session, request: WorkspaceBootstrapRequest, _caller: Caller
) -> BootstrapReport:
    workspace = workspace_for_slug(session, request.workspace_slug)
    return bootstrap_workspace(workspace, github_target=request.target(workspace))


#: Why the ladder is not a route. Criterion 12 of lg-carry-product-822: the
#: button is offered only on a row that says the repository is missing, so its
#: answer to a second click is a refusal, not an "already done" report.
_LADDER_IS_NOT_THE_BUTTON = (
    "the Workspaces table's Create repository button runs "
    "workspace_repository_create, which refuses when something is already at the "
    "path; the re-runnable ladder is an MCP/CLI answer, and widening the route to "
    "install into whatever is there would duplicate the table's install-PR action"
)

#: Why the button is not a tool. An agent gets the ladder, which does
#: everything this does and reports it rung by rung.
_BUTTON_IS_NOT_A_TOOL = {
    Transport.MCP: "agents bootstrap a workspace with loregarden_bootstrap_workspace, "
    "whose `repo` rung is this same initialize_repository and which also reports "
    "the rungs after it",
    Transport.CLI: "the CLI runs MCP's tools; loregarden_bootstrap_workspace is the one "
    "that creates a workspace's repository",
}

WORKSPACE_OPERATIONS = (
    Operation(
        id=OperationId.WORKSPACE_CREATE,
        effect=Effect.WRITE,
        args=WorkspaceCreateRequest,
        handler=_create,
        replies={Transport.REST: _rest_create},
    ),
    Operation(
        id=OperationId.WORKSPACE_REPOSITORY_CREATE,
        effect=Effect.WRITE,
        args=WorkspaceSlug,
        handler=_create_repository,
        unavailable_on=_BUTTON_IS_NOT_A_TOOL,
    ),
    Operation(
        id=OperationId.WORKSPACE_BOOTSTRAP,
        effect=Effect.WRITE,
        args=WorkspaceBootstrapRequest,
        handler=_bootstrap,
        unavailable_on={Transport.REST: _LADDER_IS_NOT_THE_BUTTON},
    ),
)
