"""Creating a workspace and bootstrapping its repository, through every transport.

lg-carry-product-822. The local half of the ladder: criteria 1, 2, 3, 5, 6, 7
(local refusal), 8, 10, 11 and 12. The GitHub half is `test_workspace_github.py`;
the doctor's half is `test_workspace_readiness.py`.

Driven through the surfaces the criteria name — the MCP tool, the CLI's in-process
dispatch of that same tool, and the two REST routes the client calls — against
directories in ``tmp_path``, so what is asserted is the repository that lands on
disk and the reply a caller actually reads.

Two things this file deliberately does not do:

- It never imports `services.workspace_bootstrap`. Every assertion goes through
  `execute_tool`, so the step vocabulary these tests pin (`steps[].step`,
  `steps[].state`, `ok`, `failed_step`) is the vocabulary an MCP/CLI caller
  matches on, not an internal dataclass a refactor may rename.
- It never lets a test resolve a workspace root to this checkout.
  `resolve_repo_path("")` maps the empty string to `settings.repo_root`, which is
  the real project checkout under pytest, so the criterion-8 tests repoint
  `settings.repo_root` at a throwaway repository first. Without that, a buggy
  implementation would git-commit into the checkout the test is running from.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.cli.mcp_tools import parse_pair_arguments
from loregarden.config import settings
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool
from loregarden.models.domain import Workspace
from loregarden.services import workspace_repository
from loregarden.services.operations import Transport
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT

CREATE_TOOL = "loregarden_create_workspace"
BOOTSTRAP_TOOL = "loregarden_bootstrap_workspace"

#: The step states a caller matches on. `done` is "done now"; `already` is
#: "was already true"; `skipped` ran nothing and says why; `failed` names a reason.
DONE, ALREADY, SKIPPED, FAILED = "done", "already", "skipped", "failed"

#: The local steps. The GitHub three live in `test_workspace_github.py`.
REPO_STEP = "repo"
BLOCKS_STEP = "blocks"
HOOKS_STEP = "hooks_active"

#: The rungs criterion 11 requires to be *reached* rather than skipped behind a
#: failed `blocks`. Named here because what distinguishes the two is the skip's
#: own reason, not the state alone.
AFTER_BLOCKS = (HOOKS_STEP, "github_repo", "origin", "push")

#: How the ladder says a rung never ran because an earlier one failed.
NOT_REACHED = "not reached"

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


@pytest.fixture(autouse=True)
def _commit_identity():
    """A commit identity CI may lack."""
    with mock.patch.dict(os.environ, GIT_IDENTITY):
        yield


@pytest.fixture(autouse=True)
def _no_real_lefthook():
    """No real ``lefthook install`` against a temp repo.

    Absent lefthook is also the case criterion 10's non-empty ``follow_up``
    describes, so it is the default here; `lefthook_succeeds` is the other half.
    """
    with mock.patch.object(workspace_repository.shutil, "which", return_value=None):
        yield


@pytest.fixture(name="lefthook_succeeds")
def lefthook_succeeds_fixture(tmp_path):
    """A `lefthook` that installs cleanly, for the empty-``follow_up`` case."""
    stub = tmp_path / "lefthook-stub"
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    with mock.patch.object(workspace_repository.shutil, "which", return_value=str(stub)):
        yield


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _tool(name: str) -> dict[str, Any]:
    found = [tool for tool in TOOL_DEFINITIONS if tool["name"] == name]
    assert found, f"{name} is not advertised by mcp/tools.py"
    return found[0]


def _call(
    session: Session,
    tool: str,
    arguments: dict[str, Any],
    *,
    transport: Transport = Transport.MCP,
    orchestrated: bool = False,
) -> dict:
    """One tool call, as the MCP endpoint or the CLI makes it, parsed."""
    return json.loads(
        execute_tool(session, tool, dict(arguments), orchestrated=orchestrated, transport=transport)
    )


def _call_as_cli(session: Session, name: str, *pairs: str) -> dict:
    """The CLI's own path: `mcp call <tool> key=value`, coerced from the schema."""
    arguments = parse_pair_arguments(_tool(name), list(pairs))
    return json.loads(execute_tool(session, name, arguments, transport=Transport.CLI))


def _register(session: Session, slug: str, repo_path: Path | str) -> dict:
    return _call(
        session,
        CREATE_TOOL,
        {"slug": slug, "name": slug.title(), "repo_path": str(repo_path)},
    )


def _bootstrap(session: Session, slug: str, **arguments: Any) -> dict:
    return _call(session, BOOTSTRAP_TOOL, {"workspace_slug": slug, **arguments})


def _states(report: dict) -> dict[str, str]:
    """`{step: state}` from a bootstrap report."""
    assert "steps" in report, f"no step ladder in the report: {report}"
    return {step["step"]: step["state"] for step in report["steps"]}


def _workspace(session: Session, slug: str) -> Workspace:
    found = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    assert found is not None, f"no workspace {slug}"
    return found


# ---- criterion 1: one operation, MCP and the CLI ---------------------------------


def test_a_workspace_is_created_and_bootstrapped_over_mcp(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    root = tmp_path / "over-mcp" / "tinker"
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    assert report["ok"] is True, report
    assert _states(report)[REPO_STEP] == DONE, report
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"


def test_the_cli_runs_the_same_two_tools_with_the_same_result(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """`loregarden-cli.sh mcp call` is criterion 1's CLI half: the same tool names,
    the same arguments coerced from the same schema, in-process."""
    root = tmp_path / "over-cli" / "tinker"
    _call_as_cli(db_session, CREATE_TOOL, "slug=tinker-cli", "name=Tinker", f"repo_path={root}")

    report = _call_as_cli(db_session, BOOTSTRAP_TOOL, "workspace_slug=tinker-cli")

    assert report["ok"] is True, report
    assert _states(report)[REPO_STEP] == DONE, report
    assert _git(root, "rev-list", "--count", "HEAD").strip() == "1"


# ---- criterion 2: the tinkercg case ----------------------------------------------


def test_bootstrap_fills_in_a_registered_workspace_and_registers_no_second_one(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """The `tinkercg` shape: the row exists, the repository does not. Bootstrap
    writes at the recorded repo_path and adds no workspace."""
    root = tmp_path / "already-registered" / "tinkercg"
    db_session.add(
        Workspace(
            slug="tinkercg",
            name="TinkerCG",
            repo_path=str(root),
            workflow_template_id=_workspace(db_session, "loregarden").workflow_template_id,
        )
    )
    db_session.commit()
    before = len(db_session.exec(select(Workspace)).all())

    report = _bootstrap(db_session, "tinkercg")

    assert report["ok"] is True, report
    assert len(db_session.exec(select(Workspace)).all()) == before
    registered = _workspace(db_session, "tinkercg")
    db_session.refresh(registered)
    assert registered.repo_path == str(root)
    assert (root / ".git").is_dir()


# ---- criterion 3: what lands on disk ---------------------------------------------


def test_a_bootstrapped_repository_is_on_main_with_one_commit_and_both_blocks(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """No file is seeded by hand first: the tool writes `lefthook.yml` itself,
    which is friction F-A on lg-carry-product-817."""
    root = tmp_path / "fresh" / "tinker"
    _register(db_session, "tinker", root)

    _bootstrap(db_session, "tinker")

    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert _git(root, "rev-list", "--count", "HEAD").strip() == "1"
    assert _git(root, "status", "--porcelain") == ""
    assert set(_git(root, "ls-files").split()) == {
        ".lefthook/scripts/loregarden.sh",
        "AGENTS.md",
        "lefthook.yml",
    }
    integration = client.get("/api/workspace-integration/tinker").json()
    assert {item["state"] for item in integration["installers"]} == {"current"}


def test_workspace_check_exits_zero_on_a_bootstrapped_repository(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """`task workspace:check -- <repo>` is these two `--check` runs, with a
    non-zero exit if either fails (Taskfile.yml). Run as the task runs them."""
    root = tmp_path / "checked" / "tinker"
    _register(db_session, "tinker", root)
    _bootstrap(db_session, "tinker")

    for script in ("install-workspace-hooks.sh", "install-workspace-docs.sh"):
        done = subprocess.run(
            ["bash", str(OWN_CHECKOUT_ROOT / "scripts" / script), "--check", str(root)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, f"{script}: {done.stdout}\n{done.stderr}"


# ---- criterion 5: no template ----------------------------------------------------


def test_bootstrap_takes_no_template_argument(client: TestClient) -> None:
    """Criterion 5 read as the schema sees it: there is no template to pass, so
    this ticket cannot depend on LE-APP-TEMPLATE (lor-what-new-61)."""
    properties = _tool(BOOTSTRAP_TOOL)["inputSchema"]["properties"]

    assert [key for key in properties if "template" in key] == []


def test_bootstrap_needs_nothing_but_the_slug(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    root = tmp_path / "no-template" / "tinker"
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    assert report["ok"] is True, report
    assert (root / "AGENTS.md").is_file()


# ---- criterion 6: a re-run changes nothing and says so ---------------------------


def test_a_second_bootstrap_changes_nothing_and_reports_nothing_as_done_now(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    root = tmp_path / "twice" / "tinker"
    _register(db_session, "tinker", root)
    first = _states(_bootstrap(db_session, "tinker"))
    head = _git(root, "rev-parse", "HEAD")

    second = _states(_bootstrap(db_session, "tinker"))

    assert _git(root, "rev-parse", "HEAD") == head
    assert _git(root, "status", "--porcelain") == ""
    assert DONE not in second.values(), second
    assert [step for step, state in first.items() if state == DONE], first
    assert {step: second[step] for step, state in first.items() if state == DONE} == {
        step: ALREADY for step, state in first.items() if state == DONE
    }, second


def test_a_repository_someone_made_by_hand_reads_as_already_done(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Each step observes the world, not a flag this tool wrote: a repository
    that is already a repository is `already`, however it got there."""
    root = tmp_path / "by-hand" / "tinker"
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("mine\n", encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "-q", "-m", "mine")
    head = _git(root, "rev-parse", "HEAD")
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    assert _states(report)[REPO_STEP] == ALREADY, report
    assert _git(root, "rev-parse", "HEAD") == head


def test_a_rerun_does_not_overwrite_an_uncommitted_lefthook_edit(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """The re-run path installs through the guarded installer, not the one
    `initialize_repository` uses on a brand-new tree, which would clobber a
    person's uncommitted edit to the file it rewrites."""
    root = tmp_path / "dirty" / "tinker"
    _register(db_session, "tinker", root)
    _bootstrap(db_session, "tinker")
    edited = (root / "lefthook.yml").read_text(encoding="utf-8") + "\n# mine\n"
    (root / "lefthook.yml").write_text(edited, encoding="utf-8")
    head = _git(root, "rev-parse", "HEAD")

    _bootstrap(db_session, "tinker")

    assert (root / "lefthook.yml").read_text(encoding="utf-8") == edited
    assert _git(root, "rev-parse", "HEAD") == head


# ---- criterion 7: a refusal writes nothing and skips the rest ---------------------


@pytest.mark.parametrize("kind", ["busy", "inside_repo"])
def test_a_path_that_cannot_hold_a_repository_fails_the_first_step_and_skips_the_rest(
    client: TestClient, db_session: Session, tmp_path: Path, kind: str
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    if kind == "busy":
        root = outer
        (root / "notes.txt").write_text("x", encoding="utf-8")
    else:
        _git(outer, "init", "-q")
        root = outer / "sub"
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    states = _states(report)
    assert report["ok"] is False, report
    assert report["failed_step"] == REPO_STEP, report
    assert states[REPO_STEP] == FAILED, report
    assert set(states.values()) - {FAILED} <= {SKIPPED}, states
    assert str(root) in json.dumps(report), report
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before


# ---- criterion 8: an empty repo_path is not a path -------------------------------


@pytest.fixture(name="stand_in_checkout")
def stand_in_checkout_fixture(tmp_path, monkeypatch):
    """A throwaway repository standing in for loregarden's own checkout.

    `resolve_repo_path("")` resolves the empty string against `settings.repo_root`,
    which under pytest is the real project checkout. A test that let the tool
    reach it would commit into the tree it is running from, so the empty-path
    criterion is exercised against this stand-in instead.
    """
    root = tmp_path / "loregarden-stand-in"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("loregarden\n", encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "-q", "-m", "initial")
    monkeypatch.setattr(settings, "repo_root", root)
    return root


def _refusal(call) -> str:
    """The refusal a caller reads, whether it is raised or reported in the ladder."""
    try:
        reported = call()
    except (ValueError, LookupError, RuntimeError) as exc:
        return str(exc)
    assert reported.get("ok") is False, f"an empty repo_path was not refused: {reported}"
    assert DONE not in _states(reported).values(), reported
    assert ALREADY not in _states(reported).values(), reported
    return json.dumps(reported)


def test_an_empty_repo_path_is_refused_by_name_and_loregardens_own_repo_is_untouched(
    client: TestClient, db_session: Session, stand_in_checkout: Path
) -> None:
    """Measured on the live database 2026-12-05: `ws` and `other-tenant` are
    active with repo_path = "", and resolve to loregarden's own root, which is a
    git repository — so bootstrap would install a hook block into loregarden
    itself and report it already done."""
    db_session.add(
        Workspace(
            slug="ws",
            name="Ws",
            repo_path="",
            workflow_template_id=_workspace(db_session, "loregarden").workflow_template_id,
        )
    )
    db_session.commit()
    head = _git(stand_in_checkout, "rev-parse", "HEAD")

    refusal = _refusal(lambda: _bootstrap(db_session, "ws"))

    assert "ws" in refusal, refusal
    assert "repo_path" in refusal, refusal
    assert _git(stand_in_checkout, "rev-parse", "HEAD") == head
    assert _git(stand_in_checkout, "status", "--porcelain") == ""
    assert not (stand_in_checkout / "AGENTS.md").exists()


def test_a_recorded_dot_still_means_the_checkouts_own_root(
    client: TestClient, db_session: Session, stand_in_checkout: Path
) -> None:
    """Only the empty string is refused. `loregarden`'s own recorded "." is a
    path, and a mutant that refuses every relative path would break it."""
    loregarden = _workspace(db_session, "loregarden")
    loregarden.repo_path = "."
    db_session.add(loregarden)
    db_session.commit()

    report = _bootstrap(db_session, "loregarden")

    assert _states(report)[REPO_STEP] == ALREADY, report


# ---- criteria 10 and 12: the two routes the client calls -------------------------


def _register_over_rest(client: TestClient, slug: str, repo_path: Path) -> None:
    """Register through the route `AddWorkspaceFlow`'s first step calls.

    The route tests use it rather than the MCP tool so that what they can fail
    on is the route's own contract — which criteria 10 and 12 say must not
    change — and not whether the new tool exists yet.
    """
    response = client.post(
        "/api/workspaces",
        json={"slug": slug, "name": slug.title(), "repo_path": str(repo_path)},
    )
    assert response.status_code == 201, response.text


#: What `WorkspacesTable` and `AddWorkspaceFlow` read from the route today.
REPO_ROUTE_KEYS = frozenset({"slug", "name", "repo_path", "repo_root", "repo_state", "follow_up"})


def test_the_repository_route_still_returns_the_summary_and_a_follow_up(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Criterion 10: `follow_up` names what the operator must still run when
    `lefthook install` did not activate the hooks, and the toast reads the
    summary beside it."""
    root = tmp_path / "route" / "tinker"
    _register_over_rest(client, "tinker", root)

    response = client.post("/api/workspaces/tinker/repository")

    assert response.status_code == 200, response.text
    body = response.json()
    assert REPO_ROUTE_KEYS <= set(body), sorted(body)
    assert body["repo_state"] == "repository"
    assert "lefthook install" in body["follow_up"]


def test_the_follow_up_is_empty_when_lefthook_activated_the_hooks(
    client: TestClient, db_session: Session, tmp_path: Path, lefthook_succeeds
) -> None:
    """The other half of criterion 10: empty `follow_up`, which is what makes
    `WorkspacesTable` fall back to `repo_root` in its toast."""
    root = tmp_path / "activated" / "tinker"
    _register_over_rest(client, "tinker", root)

    body = client.post("/api/workspaces/tinker/repository").json()

    assert body["follow_up"] == ""


def test_a_stale_click_on_the_button_still_refuses_with_409_while_mcp_reports_already(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Criterion 12: the all-already report is the MCP/CLI caller's answer. The
    button is offered only on a row that says the repository is missing, so a
    second click keeps today's 409 carrying the inspection detail."""
    root = tmp_path / "stale" / "tinker"
    _register_over_rest(client, "tinker", root)
    assert client.post("/api/workspaces/tinker/repository").status_code == 200

    stale = client.post("/api/workspaces/tinker/repository")

    assert stale.status_code == 409, stale.text
    assert str(root) in stale.json()["detail"]
    assert "is a git repository" in stale.json()["detail"]
    report = _bootstrap(db_session, "tinker")
    assert DONE not in _states(report).values(), report


# ---- criterion 11: no client route can reach GitHub ------------------------------


@pytest.fixture(name="gh_log")
def gh_log_fixture(tmp_path, monkeypatch) -> Path:
    """A `gh` that records every call and then fails, so a reached `gh` is visible."""
    log = tmp_path / "gh-calls.log"
    stub = tmp_path / "gh-recording"
    stub.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\nexit 1\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("LOREGARDEN_GH_BIN", str(stub))
    return log


def test_the_add_workspace_route_makes_no_gh_call_and_takes_no_account(
    client: TestClient, tmp_path: Path, gh_log: Path
) -> None:
    root = tmp_path / "from-the-modal" / "tinker"

    response = client.post(
        "/api/workspaces",
        json={
            "slug": "tinker",
            "name": "Tinker",
            "repo_path": str(root),
            # What the modal cannot offer, sent anyway: the route must not grow
            # a way to opt in through it.
            "create_github": True,
            "github_account": "someone",
        },
    )

    assert response.status_code == 201, response.text
    assert not gh_log.exists(), gh_log.read_text(encoding="utf-8")


def test_the_create_repository_route_makes_no_gh_call_even_when_asked(
    client: TestClient, db_session: Session, tmp_path: Path, gh_log: Path
) -> None:
    """Criterion 11: the Workspaces table's Create repository action cannot reach
    `gh repo create`. Opting in is reachable only from MCP or the CLI."""
    root = tmp_path / "from-the-table" / "tinker"
    _register_over_rest(client, "tinker", root)

    response = client.post(
        "/api/workspaces/tinker/repository",
        json={"create_github": True, "github_account": "someone"},
    )

    assert response.status_code == 200, response.text
    assert not gh_log.exists(), gh_log.read_text(encoding="utf-8")
    assert _git(root, "remote").strip() == ""


# ---- the break pass: what would still pass a wrong implementation -----------------


def test_the_same_run_twice_more_reports_the_same_thing(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Determinism. A ladder that alternated between `already` and `done`, or
    whose report depended on how many times it had run, would satisfy the
    single-re-run test above on one of the two runs."""
    root = tmp_path / "thrice" / "tinker"
    _register(db_session, "tinker", root)
    _bootstrap(db_session, "tinker")

    second = _states(_bootstrap(db_session, "tinker"))
    third = _states(_bootstrap(db_session, "tinker"))

    assert second == third, (second, third)
    assert _git(root, "rev-list", "--count", "HEAD").strip() == "1"


def test_an_unknown_workspace_is_refused_and_nothing_is_created(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """A slug nobody registered must not be treated as a path, or as a workspace
    to create on the way past."""
    _tool(BOOTSTRAP_TOOL)
    before = len(db_session.exec(select(Workspace)).all())

    with pytest.raises((ValueError, LookupError, KeyError), match="no-such-workspace"):
        _bootstrap(db_session, "no-such-workspace")

    assert len(db_session.exec(select(Workspace)).all()) == before


def test_a_blank_slug_is_refused(client: TestClient, db_session: Session) -> None:
    """The empty string is not a slug any more than it is a path. Pydantic's
    `min_length` is the usual answer; what matters is that it is not resolved."""
    _tool(BOOTSTRAP_TOOL)
    with pytest.raises((ValueError, LookupError, KeyError)):
        _bootstrap(db_session, "")


def test_the_add_is_not_undone_when_creating_its_repository_fails(
    client: TestClient, tmp_path: Path
) -> None:
    """Criterion 10's second sentence: `AddWorkspaceFlow` toasts "Added <name>,
    but creating its repository …" precisely because the first step stands."""
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").write_text("x", encoding="utf-8")
    _register_over_rest(client, "tinker", busy)

    refused = client.post("/api/workspaces/tinker/repository")

    assert refused.status_code == 409, refused.text
    listed = {workspace["slug"] for workspace in client.get("/api/workspaces").json()}
    assert "tinker" in listed
    assert sorted(p.name for p in busy.iterdir()) == ["notes.txt"]


# ---- criterion 11: an existing repository with no lefthook.yml --------------------
#
# The by-hand or cloned product repository: its `repo` rung reads `already`, and
# the `blocks` rung is then the one that has to seed `lefthook.yml` before it can
# decide whether the hooks installer is available. At HEAD it decides first and
# fails, which skips every rung after it.


#: A lefthook config of somebody's own, with no loregarden block in it.
SOMEBODY_ELSES_LEFTHOOK = "pre-commit:\n  commands:\n    mine:\n      run: true\n"


def _repo_by_hand(root: Path, *files: str) -> str:
    """A repository somebody else made: on `main`, one commit, no managed blocks."""
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("mine\n", encoding="utf-8")
    for name in files:
        (root / name).write_text(SOMEBODY_ELSES_LEFTHOOK, encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "-q", "-m", "mine")
    return _git(root, "rev-parse", "HEAD")


def test_an_existing_repository_with_no_lefthook_yml_gets_both_blocks_installed(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Criterion 11. The `blocks` rung must seed `SEED_LEFTHOOK` *before* it
    decides the hooks installer is unavailable: an empty-of-lefthook repository
    is the case the seed exists for, and reporting `failed` there is reporting
    the tool's own ordering as the workspace's problem."""
    root = tmp_path / "cloned" / "tinker"
    head = _repo_by_hand(root)
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    states = _states(report)
    assert states[REPO_STEP] == ALREADY, report
    assert states[BLOCKS_STEP] == DONE, report
    assert report["failed_step"] is None, report
    assert report["ok"] is True, report
    assert (root / "lefthook.yml").is_file()
    assert (root / "AGENTS.md").is_file()
    # Nothing of theirs was rewritten, and no commit was made on their behalf.
    assert _git(root, "rev-parse", "HEAD") == head
    assert (root / "README.md").read_text(encoding="utf-8") == "mine\n"


def test_the_rungs_after_blocks_are_reached_rather_than_skipped_behind_it(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Criterion 11's second half, asserted on the skip's *reason* rather than
    its state: the GitHub rungs are legitimately `skipped` without the opt-in,
    so a ladder that failed `blocks` and skipped the rest would still show three
    skips here. What must not appear is `not reached`."""
    root = tmp_path / "reached" / "tinker"
    _repo_by_hand(root)
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    details = {step["step"]: step["detail"] for step in report["steps"]}
    for step in AFTER_BLOCKS:
        assert NOT_REACHED not in details[step], (step, details[step])
    assert "lefthook" in details[HOOKS_STEP].lower(), details[HOOKS_STEP]


def test_a_rerun_on_that_repository_reads_already_and_changes_nothing(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """Criterion 11: `done` on the first run, `already` on the second — and the
    seeded `lefthook.yml` must not read as a dirty watched path on the way, or
    the second run would be refused by the guard the first run armed.

    `git status --porcelain` is deliberately *not* asserted empty here: on a
    repository the tool did not create, the blocks it installs are left
    uncommitted for its owner to review. What must not change is their content.
    """
    root = tmp_path / "rerun" / "tinker"
    head = _repo_by_hand(root)
    _register(db_session, "tinker", root)
    first = _states(_bootstrap(db_session, "tinker"))
    assert first[BLOCKS_STEP] == DONE, first
    installed = {
        name: (root / name).read_text(encoding="utf-8") for name in ("lefthook.yml", "AGENTS.md")
    }

    second = _states(_bootstrap(db_session, "tinker"))

    assert second[BLOCKS_STEP] == ALREADY, second
    assert DONE not in second.values(), second
    assert FAILED not in second.values(), second
    assert {name: (root / name).read_text(encoding="utf-8") for name in installed} == installed
    assert _git(root, "rev-parse", "HEAD") == head


def test_an_uncommitted_edit_to_an_existing_lefthook_yml_is_still_refused(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """The mutant the criterion-11 fix invites. Seeding before the availability
    check makes a freshly written untracked `lefthook.yml` look exactly like a
    person's uncommitted edit to `install_guarded`'s watched path, and the
    cheapest way to stop the guard complaining is to pass `lefthook.yml` as
    `ignoring` unconditionally — which also silently overwrites the edit this
    test makes. Only the path *this run seeded* may be excused.
    """
    root = tmp_path / "edited" / "tinker"
    _repo_by_hand(root, "lefthook.yml")
    _register(db_session, "tinker", root)
    edited = SOMEBODY_ELSES_LEFTHOOK + "\n# work in progress\n"
    (root / "lefthook.yml").write_text(edited, encoding="utf-8")

    report = _bootstrap(db_session, "tinker")

    assert _states(report)[BLOCKS_STEP] == FAILED, report
    assert report["ok"] is False, report
    assert (root / "lefthook.yml").read_text(encoding="utf-8") == edited
    assert "lefthook.yml" in json.dumps(report), report


def test_a_committed_lefthook_yml_with_no_block_is_installed_into_not_replaced(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """The other half of the seed's guard: where a lefthook config already
    exists and is clean, the seed must not be written over it. A `blocks` rung
    that wrote `SEED_LEFTHOOK` unconditionally would pass every assertion
    above while discarding the owner's own hooks."""
    root = tmp_path / "theirs" / "tinker"
    _repo_by_hand(root, "lefthook.yml")
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker")

    assert _states(report)[BLOCKS_STEP] == DONE, report
    assert "mine" in (root / "lefthook.yml").read_text(encoding="utf-8")


# ---- lg-carry-product-2117 AC-11: bootstrap still creates a root that does not
# ---- exist yet, now that the refusal is a match over the reason -------------------


def test_a_root_that_does_not_exist_yet_is_created_rather_than_refused(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """AC-11. The pre-ladder refusal becomes a `match` over `WorkspaceRootReason`,
    and its `ROOT_NOT_A_DIRECTORY` arm must FALL THROUGH to the ladder: `_repo`
    is the rung whose whole job is calling `initialize_repository` to create the
    repository at that path.

    Weakness this kills: the obvious reading of "an exhaustive match that refuses
    the two fallbacks". Refusing a non-existent root makes bootstrapping any new
    workspace impossible, which is the normal case — `tinkercg`'s own row existed
    before its repository did. Only EMPTY_REPO_PATH refuses.
    """
    root = tmp_path / "not-created-yet" / "tinker"
    assert not root.exists()
    _register(db_session, "tinker-absent", root)

    report = _bootstrap(db_session, "tinker-absent")

    assert report["ok"] is True, report
    assert _states(report)[REPO_STEP] == DONE, report
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"


def test_the_refusal_still_fires_for_the_empty_string_only(
    client: TestClient, db_session: Session, stand_in_checkout: Path, tmp_path: Path
) -> None:
    """The pair of the test above, asserted side by side so the precedence
    between the two fallbacks cannot be read as an accident: one is refused
    before any rung runs, the other reaches the ladder.

    Told apart by `repo_root`, which `_refused` leaves empty because it never
    resolved one — not by `ok`, which a missing installer can also pull down
    under the stand-in checkout.
    """
    head = _git(stand_in_checkout, "rev-parse", "HEAD")
    db_session.add(
        Workspace(
            slug="empty-row",
            name="Empty",
            repo_path="",
            workflow_template_id=_workspace(db_session, "loregarden").workflow_template_id,
        )
    )
    db_session.commit()
    absent = tmp_path / "absent-root"
    _register(db_session, "absent-root", absent)

    refusal = _refusal(lambda: _bootstrap(db_session, "empty-row"))
    reached = _bootstrap(db_session, "absent-root")

    assert "empty-row" in refusal, refusal
    assert "repo_path" in refusal, refusal
    assert reached["repo_root"] == str(absent), reached
    assert "repo_path" not in json.dumps(reached), reached
    assert _git(stand_in_checkout, "rev-parse", "HEAD") == head
    assert _git(stand_in_checkout, "status", "--porcelain") == ""
