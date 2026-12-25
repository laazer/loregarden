"""A checkout, a tree and done bugs whose fix-coverage references can be broken.

Shared by the suites for lg-carry-product-3506, which all need the same two
things: a repository holding the real "PR fix coverage" script (so what refuses
is what CI would say, never a second parser), and done bug tickets whose
recorded Prevention / Re-entry references name things in that checkout that a
later candidate can rename, move, delete, skip or de-register.

Everything here builds state; nothing here asserts. The suites assert.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services.land_ticket import land_ticket
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.repo_templates import from_template
from tests.tree_publish_helpers import repo_with_remote
from tests.worktree_helpers import commit_on, git, make_tree_ticket

#: A verify command that always passes, so the only thing that can refuse a
#: candidate here is the fix-coverage proof itself.
PASSING_SUITE = "python3 -c 'print(\"1 passed\")'"
#: A suite that genuinely goes red, for the host-pressure contrast.
FAILING_SUITE = (
    'python3 -c \'import sys; print("FAILED tests/test_x.py::test_y - assert 1 == 2"); '
    "sys.exit(1)'"
)

#: Every sibling `pr_fix_coverage_check.py` imports by bare name: a copied tree
#: missing one dies with ModuleNotFoundError, which reads as the check refusing.
CHECK_SCRIPTS = (
    ".github/scripts/pr_fix_coverage_check.py",
    ".github/scripts/fix_coverage_refs.py",
    ".github/scripts/body_fields.py",
)

#: The invariant the seeded registry registers, so a Re-entry answer naming it
#: resolves until a candidate de-registers or renames it.
REGISTERED_INVARIANT = "every_widget_is_settled"
REGISTRY = "server/loregarden/services/invariant_registry.py"

#: Where the seeded pytest prevention test lives, and what it is called.
PY_TEST_FILE = "server/tests/test_widget_guard.py"
PY_TEST_NAME = "test_every_widget_writer_settles"
#: The jest half of the same grammar. Inside `__tests__/`, or the check refuses
#: it for a reason that is not staleness.
JEST_FILE = "client/src/__tests__/widgetGuard.test.ts"
JEST_NAME = "every widget writer settles"

_ANSWER = "0 rows: `select count(*) from widgets where settled = 0` on live"
_LEARNING = "A widget written outside settle reads as handled when nothing handled it"


def seed_checkout(repo: Path) -> None:
    """Put the real check, a registry, a pytest test and a jest test on `main`."""
    for script in CHECK_SCRIPTS:
        (repo / script).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(OWN_CHECKOUT_ROOT / script, repo / script)
    _write(repo / REGISTRY, f'WIDGETS = Invariant(name="{REGISTERED_INVARIANT}")\n')
    _write(repo / PY_TEST_FILE, f"def {PY_TEST_NAME}():\n    pass\n")
    _write(
        repo / JEST_FILE,
        f"describe('widgets', () => {{\n  it('{JEST_NAME}', () => {{ expect(1).toBe(1) }})\n}})\n",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the check, a registry, a pytest test and a jest test")
    git(repo, "push", "-q", "origin", "main")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_workspace(session: Session, repo: Path, slug: str) -> Workspace:
    workspace = Workspace(slug=slug, name=slug, repo_path=str(repo))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def record_coverage(
    session: Session,
    ticket: Ticket,
    *,
    prevention: str = f"{PY_TEST_FILE}::{PY_TEST_NAME}",
    reentry: str = f"`{REGISTERED_INVARIANT}` catches a widget written outside settle",
) -> None:
    """Record ``ticket``'s four answers through the real recording tool.

    Through `execute_tool`, not a hand-written artifact row: the tool is the one
    writer of the record, and a fixture that writes the row directly can store a
    shape the writer would have refused.
    """
    execute_tool(
        session,
        "loregarden_record_fix_coverage",
        {
            "ticket_id": ticket.external_id,
            "existing": _ANSWER,
            "reentry": reentry,
            "prevention": prevention,
            "learning": _LEARNING,
        },
    )


@dataclass
class StaleTree:
    """A tree whose integration branch carries a done bug with a fix-coverage record."""

    session: Session
    workspace: Workspace
    repo: Path
    root: Ticket
    bug: Ticket
    branch: str


def tree_with_a_done_bug(
    session: Session,
    workspace: Workspace,
    repo: Path,
    *,
    root_id: str = "lg-tree-root",
    bug_id: str = "lg-stale-bug",
    prevention: str = f"{PY_TEST_FILE}::{PY_TEST_NAME}",
    reentry: str = f"`{REGISTERED_INVARIANT}` catches a widget written outside settle",
    chain: dict | None = None,
) -> StaleTree:
    """A root whose landed, done bug child carries a recorded fix coverage.

    The record resolves against the checkout as built; a caller breaks it by
    editing the checkout (a later landing's work) or by re-recording it.
    """
    root = make_tree_ticket(
        session,
        workspace,
        root_id,
        kind=WorkItemType.MILESTONE,
        git_automation_json=json.dumps(
            chain
            or {
                "commit": True,
                "push": True,
                "open_pr": False,
                "land_verify_commands": [PASSING_SUITE],
            }
        ),
    )
    bug = make_tree_ticket(session, workspace, bug_id, parent=root, kind=WorkItemType.BUG)
    branch = resolve_target_branch(session, bug, workspace, repo_root=repo)
    git(repo, "branch", bug.branch, branch)
    commit_on(repo, bug.branch, f"{bug_id}.txt", "the fix\n")
    record_coverage(session, bug, prevention=prevention, reentry=reentry)
    assert land_ticket(session, bug, workspace).ok
    park_at_terminal_stage(session, bug)
    session.add(bug)
    session.commit()
    session.refresh(bug)
    session.refresh(root)
    return StaleTree(
        session=session, workspace=workspace, repo=repo, root=root, bug=bug, branch=branch
    )


def park_at_terminal_stage(session: Session, ticket: Ticket) -> None:
    """Park ``ticket`` at its terminal stage, PENDING, and only then mark it done.

    The order matters and is easy to get backwards: giving a ticket that is
    ALREADY done a workflow instance closes every stage of it ("Closed with the
    ticket (done) while pending"), and `set_stage_status` then refuses
    `wont_do -> done`. A done ticket in production reached `done` through its
    workflow, so the instance exists first.
    """
    from tests.worktree_helpers import at_terminal_stage

    at_terminal_stage(session, ticket)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    session.refresh(ticket)


#: Where `repo_with_remote` puts its repository-and-origin pair inside the
#: template this module builds around it.
_PAIR = "with-remote"


def make_repo_with_check(tmp_path: Path) -> Path:
    """The seeded checkout, built once per process and copied per test.

    `seed_checkout` copies three scripts in and runs three git subprocesses to
    produce the same one commit, which charged every test in this family about
    half a second of setup. The remote's URL is absolute, so it is re-pointed
    after the copy exactly as `repo_with_remote` re-points its own.
    """
    root = from_template(
        tmp_path / "with-check",
        "repo_with_check",
        _build_with_check,
        repos=(f"{_PAIR}/project",),
    )
    repo = root / _PAIR / "project"
    git(repo, "remote", "set-url", "origin", str(root / _PAIR / "remote.git"))
    return repo


def _build_with_check(root: Path) -> None:
    root.mkdir()
    seed_checkout(repo_with_remote(root))


# ---- the six breaking routes ---------------------------------------------


def rename_in_place(repo: Path) -> None:
    """The reported instance: the test keeps its file and loses its name."""
    _write(repo / PY_TEST_FILE, "def test_every_widget_writer_settles_once():\n    pass\n")


def move_the_file(repo: Path) -> None:
    """lg-workflow-integrity-2759: the same test under a different path."""
    (repo / PY_TEST_FILE).unlink()
    _write(repo / "server/tests/test_widget_cards.py", f"def {PY_TEST_NAME}():\n    pass\n")


def delete_the_test(repo: Path) -> None:
    (repo / PY_TEST_FILE).unlink()


def rename_the_jest_test(repo: Path) -> None:
    _write(
        repo / JEST_FILE,
        "describe('widgets', () => {\n  it('settles every widget writer', "
        "() => { expect(1).toBe(1) })\n})\n",
    )


def skip_the_jest_test(repo: Path) -> None:
    _write(
        repo / JEST_FILE,
        f"describe('widgets', () => {{\n  it.skip('{JEST_NAME}', "
        "() => { expect(1).toBe(1) })\n})\n",
    )


def deregister_the_invariant(repo: Path) -> None:
    _write(repo / REGISTRY, "# the widget invariant was retired\n")


def rename_the_invariant(repo: Path) -> None:
    _write(repo / REGISTRY, 'WIDGETS = Invariant(name="every_widget_is_settled_once")\n')


def touch_something_unrelated(repo: Path) -> None:
    _write(repo / "server/loregarden/services/unrelated.py", "VALUE = 1\n")


# ---- a done bug, and the candidate another ticket's landing would verify ---


def done_bug_with_record(
    session: Session,
    workspace: Workspace,
    external_id: str,
    *,
    prevention: str = f"{PY_TEST_FILE}::{PY_TEST_NAME}",
    reentry: str = f"`{REGISTERED_INVARIANT}` catches a widget written outside settle",
    state: TicketState = TicketState.DONE,
    kind: WorkItemType = WorkItemType.BUG,
) -> Ticket:
    """A ticket carrying a recorded fix coverage, done by default.

    ``state`` and ``kind`` are parameters because the resolver's scope is the
    thing most easily got wrong: a record on a ticket that is not done, or on a
    ticket that is not a bug, is normal mid-flight state, not staleness.
    """
    ticket = make_tree_ticket(session, workspace, external_id, kind=kind)
    if kind is WorkItemType.BUG:
        record_coverage(session, ticket, prevention=prevention, reentry=reentry)
    if state is TicketState.DONE:
        park_at_terminal_stage(session, ticket)
        return ticket
    ticket.state = state
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def landing_candidate(
    session: Session,
    workspace: Workspace,
    repo: Path,
    external_id: str,
    edit,
    *,
    kind: WorkItemType = WorkItemType.TASK,
    prevention: str | None = None,
    reentry: str | None = None,
) -> tuple[Ticket, str]:
    """A ticket whose branch carries ``edit``, and the merge commit its land verifies.

    The candidate is left unreferenced, exactly as `merge_tips` leaves it before
    the target is moved, so the verification runs against a tree no branch names.

    ``prevention`` / ``reentry`` record this ticket's OWN fix coverage, for the
    case where the landing being verified is the record's owner's.
    """
    from loregarden.services.git.git_merge_noco import merge_tips, read_branch_tips

    ticket = make_tree_ticket(
        session,
        workspace,
        external_id,
        kind=kind,
        git_automation_json=json.dumps({"land_verify_commands": [PASSING_SUITE]}),
    )
    if prevention is not None or reentry is not None:
        record_coverage(
            session,
            ticket,
            **{k: v for k, v in (("prevention", prevention), ("reentry", reentry)) if v},
        )
    target = resolve_target_branch(session, ticket, workspace, repo_root=repo)
    git(repo, "branch", ticket.branch, target)
    _commit_edit(repo, ticket.branch, edit)
    before = git(repo, "rev-parse", target).stdout.strip()

    def bare(name, new, old):
        git(repo, "update-ref", f"refs/heads/{name}", new, old)
        return ""

    outcome = merge_tips(
        repo,
        read_branch_tips(repo, target, ticket.branch),
        target=target,
        source=ticket.branch,
        subject="candidate",
        move=bare,
    )
    assert outcome.ok, outcome.detail
    git(repo, "update-ref", f"refs/heads/{target}", before, outcome.sha)
    return ticket, outcome.sha


def _commit_edit(repo: Path, branch: str, edit) -> None:
    """Apply ``edit`` to ``repo`` on ``branch`` and commit it, leaving HEAD alone."""
    held = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", branch)
    try:
        edit(repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"work on {branch}")
    finally:
        git(repo, "checkout", "-q", held)


def write_test_file(repo: Path, path: str, name: str, *, commit: bool = True) -> None:
    """Put a pytest test called ``name`` at ``path`` on the current branch."""
    _write(repo / path, f"def {name}():\n    pass\n")
    if commit:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"add {path}")


def delete_path(repo: Path, path: str, *, commit: bool = True) -> None:
    (repo / path).unlink()
    if commit:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"remove {path}")
