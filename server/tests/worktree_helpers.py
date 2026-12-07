"""Shared scaffolding for the worktree tests.

Every one of them needs the same two things — a throwaway repository with one
commit on `main`, and a way to ask which branch a directory is on — and four
copies of that is how the DRY gate starts failing.
"""

from __future__ import annotations

import pathlib
import subprocess
from contextlib import AbstractContextManager
from pathlib import Path
from unittest.mock import patch

from loregarden.agents.mcp_context import (
    STAGE_REPORT_SECTION_TITLE,
    WORKFLOW_ENFORCEMENT_DOC_REL,
)
from tests.repo_templates import from_template


def git(cwd: Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def make_repo(tmp_path: Path, name: str = "project") -> Path:
    """A repository on `main` with one commit, ready to cut worktrees from.

    A copy of one built once per process; see `tests/repo_templates.py`.
    """
    return from_template(tmp_path / name, "make_repo", _build_repo)


def _build_repo(root: Path) -> None:
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    (root / "seed.txt").write_text("seed\n")
    # Seeded before the commit so the tree stays clean: an untracked
    # agent_context would make `git status --porcelain` non-empty and trip the
    # "checks do not write to the repository" invariant.
    seed_stage_report_contract(root)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "seed")


def head_branch(path: Path | str) -> str:
    return git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def make_ticket(
    session,
    workspace,
    external_id: str = "LG-1",
    title: str = "Add the thing",
    branch: str = "",
):
    """A ticket on its own branch, which is all these tests need one for.

    `branch` is explicit for the callers that read the branch name back — the
    removal and receipt tests cut a real ref with it — because the default
    spelling folds the title in and those tests want the id alone.
    """
    from loregarden.models.domain import Ticket

    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=title,
        branch=branch or f"loregarden/{external_id.lower()}-{title.lower().replace(' ', '-')}",
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def make_ticket_on_id_branch(session, workspace, external_id: str = "LG-1"):
    """A ticket whose branch is its id alone: `loregarden/lg-1`.

    The spelling the removal and receipt suites share. One definition rather
    than one per module, because a receipt is matched on the branch NAME
    (AC2), so two suites disagreeing about how a test ticket spells its branch
    is two suites testing slightly different things.
    """
    return make_ticket(
        session,
        workspace,
        external_id=external_id,
        branch=f"loregarden/{external_id.lower()}",
    )


def make_run(session, workspace, ticket, code: str, agent_id: str = "backend_implementer"):
    """A running implementer run on `ticket`, which is what a worktree hangs off.

    `ticket` may be None: a Home chat thread's run carries no ticket, and the
    receipt suites need one of those to reach the chat owner arm. One
    definition rather than a near-copy per module — the DRY gate counts them.
    """
    from loregarden.models.domain import AgentRun, RunStatus

    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id if ticket else None,
        workspace_id=workspace.id,
        agent_id=agent_id,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def make_tree_ticket(session, workspace, external_id, *, parent=None, kind=None, **fields):
    """An in-progress ticket with a branch named after it, for publish and landing tests.

    ``workspace`` may be None, which is the only way to build an initiative:
    ``ck_tickets_workspace_binding`` holds ``workspace_id IS NULL`` iff the work
    item is an initiative.
    """
    from loregarden.models.domain import Ticket, TicketState, WorkItemType
    from loregarden.services.acceptance_criteria import serialize_criteria
    from sqlalchemy import update
    from tests.factories import DEFAULT_CRITERIA

    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id if workspace else None,
        title=f"Ticket {external_id}",
        branch=f"loregarden/{external_id}",
        state=TicketState.IN_PROGRESS,
        work_item_type=kind or WorkItemType.TASK,
        acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA),
        **fields,
    )
    session.add(ticket)
    session.commit()
    if parent is not None:
        # The parent edge is planted with a Core UPDATE, which does not go through
        # the ORM flush and so is not judged by `started_brick_children_guard`.
        # Deliberate: these are publish and landing tests, whose trees were refined
        # BEFORE anything ran and are reconstructed here in the opposite order —
        # the parent fixtures are already done or in flight. Reconstructing history
        # is not the same act as refining a running brick, which AC4 refuses, and
        # `test_started_brick_children.py` is where that refusal is proven.
        session.exec(
            update(Ticket).where(Ticket.id == ticket.id).values(parent_ticket_id=parent.id)
        )
        session.commit()
    session.refresh(ticket)
    return ticket


def commit_on(repo: Path, branch: str, filename: str, content: str) -> str:
    """One commit adding `filename` to `branch`, without disturbing the checkout.

    Straight into the repository when `branch` is what it has checked out;
    otherwise written onto the branch by `git fast-import`, with no checkout.
    Returns the new commit.
    """
    message = f"{filename} on {branch}"
    if branch == git(repo, "branch", "--show-current").stdout.strip():
        (repo / filename).parent.mkdir(parents=True, exist_ok=True)
        (repo / filename).write_text(content)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        return git(repo, "rev-parse", "HEAD").stdout.strip()
    return _import_commit(repo, branch, filename, content.encode(), message)


def _import_commit(repo: Path, branch: str, filename: str, data: bytes, message: str) -> str:
    """One commit on `branch` setting `filename` to `data`, as a regular file.

    A throwaway worktree did the same with a full checkout, an add, a commit
    and a removal: 250-500ms on a loaded machine against about 90ms here, and
    `commit_on` runs in a couple of hundred tests. Author and committer are
    the repository's own (`git var`), as a commit there would record them.
    """
    idents = dict(
        line.split("=", 1)
        for line in git(repo, "var", "-l").stdout.splitlines()
        if line.startswith(("GIT_AUTHOR_IDENT=", "GIT_COMMITTER_IDENT="))
    )
    body = message.encode()
    stream = b"".join(
        [
            f"commit refs/heads/{branch}\nmark :1\n".encode(),
            f"author {idents['GIT_AUTHOR_IDENT']}\n".encode(),
            f"committer {idents['GIT_COMMITTER_IDENT']}\n".encode(),
            f"data {len(body)}\n".encode(),
            body,
            f"\nfrom refs/heads/{branch}^0\nM 100644 inline {filename}\n".encode(),
            f"data {len(data)}\n".encode(),
            data,
            b"\n\nget-mark :1\n",
        ]
    )
    imported = subprocess.run(
        ["git", "fast-import", "--quiet", "--cat-blob-fd=1"],
        cwd=repo,
        input=stream,
        check=True,
        capture_output=True,
    )
    return imported.stdout.decode().strip()


def delete_on(repo: Path, branch: str, filename: str) -> str:
    """One commit deleting `filename` from `branch` (not checked out), as a merge resolution might."""
    tree = repo.parent / f"tmp-del-{branch.replace('/', '-')}"
    git(repo, "worktree", "add", "-q", str(tree), branch)
    git(tree, "rm", "-q", filename)
    git(tree, "commit", "-q", "-m", f"drop {filename} on {branch}")
    sha = git(tree, "rev-parse", "HEAD").stdout.strip()
    git(repo, "worktree", "remove", "--force", str(tree))
    return sha


def make_orch_run(session, ticket):
    """A running orchestration on `ticket`, for driving `complete_orchestration`."""
    from loregarden.models.domain import OrchestrationRun, OrchestrationRunStatus

    run = OrchestrationRun(
        run_code=f"orch-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def at_terminal_stage(session, ticket):
    """Give `ticket` a two-stage workflow (work → done) parked at `done`, pending.

    The shape the orchestrator leaves a ticket in the instant before it derives
    `done`: `advance_stage` from here finds no route and finishes the workflow —
    which is where landing runs (768).
    """
    import json
    from uuid import uuid4

    from loregarden.models.domain import (
        StageStatus,
        WorkflowInstance,
        WorkflowStageDef,
        WorkflowTemplate,
    )
    from loregarden.services.workflow_state import initial_stages_json, set_stage_status

    stages = [
        WorkflowStageDef(key="work", name="Work", order=1, agent_id="backend_implementer"),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True, stage_type="agent"),
    ]
    template = WorkflowTemplate(
        slug=f"terminal-{uuid4()}",
        name="Terminal stage test template",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps([{"from": "work", "to": "done", "when": "pass"}]),
    )
    session.add(template)
    session.commit()
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key="done",
        stages_json=initial_stages_json(stages),
    )
    session.add(instance)
    session.commit()
    set_stage_status(ticket, instance, stages, "work", StageStatus.DONE)
    # The terminal stage is left PENDING: marking it done derives `done` on
    # the ticket, and that is the orchestrator's move, after landing.
    ticket.workflow_stage_key = "done"
    ticket.workflow_stage_status = StageStatus.PENDING
    session.add(ticket)
    session.add(instance)
    session.commit()
    session.refresh(ticket)
    return ticket


def blocking_text(session, ticket) -> str:
    """Everything a blocked ticket recorded: the inline issue plus its error artifact.

    `record_blocking_issue` keeps a short message inline and files a long one
    as an ERROR artifact behind a pointer, so a test that wants git's own words
    has to read both.
    """
    from loregarden.models.domain import Artifact, ArtifactKind
    from sqlmodel import select

    errors = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.ERROR)
    ).all()
    return " ".join([ticket.blocking_issues or "", *(e.content_json or "" for e in errors)])


def seed_stage_report_contract(repo_root) -> None:
    """Give a throwaway repo the workflow-enforcement doc a real workspace has.

    `DoctorCheck.STAGE_REPORT_CONTRACT` refuses to dispatch when this is missing,
    because a workspace without it hands every agent an empty report format and
    every stage then fails on a report it was never told how to write (the
    blobert 0-vs-3303 measurement). A fixture repo without it is not a neutral
    fixture — it is a workspace that could not actually run.
    """
    path = pathlib.Path(repo_root) / "agent_context" / WORKFLOW_ENFORCEMENT_DOC_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    divider = "-" * 30
    path.write_text(
        f"intro\n\n{divider}\n{STAGE_REPORT_SECTION_TITLE}\n{divider}\n"
        "Report the stage with a status line and a summary.\n",
        encoding="utf-8",
    )


def make_agent_stage_ticket(
    session,
    workspace,
    *,
    external_id: str,
    stage_key: str = "work",
    agent_id: str = "backend_implementer",
):
    """A ticket parked, PENDING, on one single-agent stage of a two-stage workflow.

    The shape both handoff boundaries need: a stage that resolves a CLI agent,
    so `start_stage_execution` opens a run and `render_stage_prompt` has
    something to render. `at_terminal_stage` is its sibling for the landing
    tests; this one leaves the ticket *before* the work rather than after it.
    """
    import json
    from uuid import uuid4

    from loregarden.models.domain import (
        StageStatus,
        Ticket,
        TicketState,
        WorkflowInstance,
        WorkflowStageDef,
        WorkflowTemplate,
        WorkItemType,
    )
    from loregarden.services.workflow_state import initial_stages_json

    stages = [
        WorkflowStageDef(
            key=stage_key, name="Work", order=1, stage_type="agent", agent_id=agent_id
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True, stage_type="agent"),
    ]
    template = WorkflowTemplate(
        slug=f"handoff-tpl-{uuid4()}",
        name="Handoff template",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps([{"from": stage_key, "to": "done", "when": "pass"}]),
    )
    session.add(template)
    session.commit()
    session.refresh(template)

    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title="Hand this stage over",
        branch=f"loregarden/{external_id}",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=stage_key,
        workflow_stage_status=StageStatus.PENDING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=stage_key,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


def cut_ticket_worktree(session, workspace, ticket, repo):
    """The ticket's worktree as an earlier stage would leave it: cut, on the
    ticket's branch, holding one commit of its own.

    Every handoff test starts from a tree that already exists, so that the
    refresh-on-*creation* path (`worktree_service._add_worktree`) cannot be what
    makes a "the tree was refreshed" assertion pass.
    """
    from pathlib import Path

    from loregarden.agents.executors.cli import CliAgentExecutor

    root, stopped = CliAgentExecutor(session)._prepare_tree(
        make_run(session, workspace, ticket, f"earlier-{ticket.external_id}"),
        ticket,
        workspace,
        workspace_root=Path(repo),
        skip_git_branch=False,
        advance_workflow=False,
    )
    assert stopped is None, stopped.stderr if stopped else None
    assert root != Path(repo), "fixture: the ticket must have its own worktree"
    (root / "own.txt").write_text("the ticket's own earlier stage\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "stage one")
    return root


# ---------------------------------------------------------------------------
# Receipts (lg-external-harness-1026)
#
# The receipt gate makes "the work this checkout held actually finished" a
# premise of removing it, and the receipt is the landing record we already
# write: `tickets.landed_sha` / `landed_branch`, re-verified in git. So every
# test that wants a worktree *removed* now has to give the tree one, and these
# are the two ways of doing it honestly — by actually merging the branch into
# its target, never by writing a sha into the column and hoping.
# ---------------------------------------------------------------------------


def land_branch_onto(repo: Path, branch: str, target: str = "main") -> str:
    """Merge `branch` into `target` for real. Returns the commit on `target`.

    A real merge rather than a hand-written sha, because that is exactly what
    the gate re-verifies: the returned commit must contain the branch tip and
    must itself be reachable from `refs/heads/<target>`. A fixture that fakes
    this proves nothing about the premise it is standing in for.
    """
    held = git(repo, "branch", "--show-current").stdout.strip()
    if held == target:
        git(repo, "merge", "-q", "--no-ff", "-m", f"Land {branch} on {target}", branch)
        return git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = repo.parent / f"tmp-land-{target.replace('/', '-')}"
    git(repo, "worktree", "add", "-q", str(tree), target)
    git(tree, "merge", "-q", "--no-ff", "-m", f"Land {branch} on {target}", branch)
    sha = git(tree, "rev-parse", "HEAD").stdout.strip()
    git(repo, "worktree", "remove", "--force", str(tree))
    return sha


def judged_on_the_record_alone() -> AbstractContextManager[object]:
    """Turn off the ticket arm's content proof, leaving only the landing record.

    For a test whose subject is the RECORD: a forged or half-written
    `landed_sha` / `landed_branch`. Those tests land the branch for real to get
    a real digest, and a real landing puts the branch's work in `main`, which
    the content proof would accept on its own. Without this they would pass
    for a reason they are not about.
    """
    return patch("loregarden.services.worktree_receipt._branch_holding_the_work", return_value="")


def grant_receipt(session, ticket, repo: Path, *, branch: str = "", target: str = "main") -> str:
    """Land the ticket's branch and record the landing, as `land_ticket` would.

    The one call a test makes when its subject is "the checkout goes", not "the
    receipt gate". Returns the recorded `landed_sha`.
    """
    sha = land_branch_onto(repo, branch or ticket.branch, target)
    ticket.landed_sha = sha
    ticket.landed_branch = target
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return sha
