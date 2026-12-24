"""Creating the private GitHub repository, as a named account, only when opted into.

lg-carry-product-822 criterion 4, and criteria 6 and 7 for the three steps that
reach GitHub. No test here reaches github.com: every `gh` call goes through
`git_subprocess.run_gh`, which spawns `gh_binary()` — `LOREGARDEN_GH_BIN` when
set — so the stub below is the whole of GitHub for these tests, and `origin`
points at a bare repository in ``tmp_path``.

The stub answers `gh api user` / `gh auth status` from the **token in its own
environment**, the way GitHub does: a call made without the named account's
token is answered as the machine's active account, which here is deliberately
somebody else. That is what makes "that account's token, never whichever `gh`
account is active" testable rather than asserted.

One contract these tests pin, because nothing else can and a hardcoded
`https://github.com/<owner>/<name>` would make the suite reach the network: the
`origin` step takes the remote URL from `gh`'s own answer about the repository,
not from a template built in loregarden.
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
from loregarden.config import settings
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Workspace
from loregarden.services import workspace_bootstrap, workspace_repository
from loregarden.services.git import git_subprocess
from loregarden.services.operations import Transport
from sqlmodel import Session, select

BOOTSTRAP_TOOL = "loregarden_bootstrap_workspace"
CREATE_TOOL = "loregarden_create_workspace"

DONE, ALREADY, SKIPPED, FAILED = "done", "already", "skipped", "failed"
REPO_STEP, GITHUB_STEP, ORIGIN_STEP, PUSH_STEP = "repo", "github_repo", "origin", "push"
GITHUB_STEPS = (GITHUB_STEP, ORIGIN_STEP, PUSH_STEP)

ACCOUNT = "named-account"
#: Whatever `gh auth switch` last left active. Never the account to act as.
ACTIVE_ELSEWHERE = "whoever-is-active"

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}

#: A `gh` whose answers come from its own environment, and which records every
#: call with the token it was handed.
GH_STUB = """#!/usr/bin/env python3
import json, os, sys

argv = sys.argv[1:]
with open(os.environ["GH_STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "token": os.environ.get("GH_TOKEN", "")}) + "\\n")

token = os.environ.get("GH_TOKEN", "")
prefix = "tok-"
# Who GitHub says you are: the token's owner, or the active account without one.
whoami = os.environ.get("GH_STUB_FORCE_LOGIN") or (
    token[len(prefix):] if token.startswith(prefix) else os.environ["GH_STUB_ACTIVE"]
)

def out(text):
    sys.stdout.write(text)
    raise SystemExit(0)

if argv[:2] == ["auth", "token"]:
    user = argv[argv.index("--user") + 1] if "--user" in argv else os.environ["GH_STUB_ACTIVE"]
    out(prefix + user + "\\n")
if argv[:2] == ["auth", "status"]:
    out(json.dumps({"hosts": {"github.com": [
        {"login": whoami, "active": True, "state": "success"}
    ]}}))
if argv[:2] == ["api", "user"]:
    out(whoami + "\\n" if "--jq" in argv else json.dumps({"login": whoami}))
if argv[:2] == ["repo", "view"]:
    if os.environ.get("GH_STUB_REPO_EXISTS") != "1":
        sys.stderr.write("could not resolve to a Repository\\n")
        raise SystemExit(1)
    out(json.dumps({
        "url": os.environ["GH_STUB_URL"],
        "sshUrl": os.environ["GH_STUB_URL"],
        "isPrivate": True,
    }))
if argv[:2] == ["repo", "create"]:
    code = int(os.environ.get("GH_STUB_CREATE_EXIT", "0"))
    if code:
        sys.stderr.write("GraphQL: Name already exists on this account\\n")
        raise SystemExit(code)
    out(os.environ["GH_STUB_URL"] + "\\n")
sys.stderr.write("gh stub: unhandled " + " ".join(argv) + "\\n")
raise SystemExit(1)
"""


@pytest.fixture(autouse=True)
def _commit_identity_and_no_lefthook():
    with (
        mock.patch.dict(os.environ, GIT_IDENTITY),
        mock.patch.object(workspace_repository.shutil, "which", return_value=None),
    ):
        yield


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


class GhStub:
    """The stub `gh`, its call log, and the knobs the tests turn."""

    def __init__(self, log: Path, remote: Path) -> None:
        self.log = log
        self.remote = remote

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [
            json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line
        ]

    def of(self, *subcommand: str) -> list[dict[str, Any]]:
        n = len(subcommand)
        return [call for call in self.calls() if call["argv"][:n] == list(subcommand)]

    def index_of(self, *subcommand: str) -> int:
        """Where the first such call sits in the sequence, or -1."""
        n = len(subcommand)
        for position, call in enumerate(self.calls()):
            if call["argv"][:n] == list(subcommand):
                return position
        return -1

    @property
    def url(self) -> str:
        return f"file://{self.remote}"


@pytest.fixture(name="gh")
def gh_fixture(tmp_path, monkeypatch) -> GhStub:
    stub = tmp_path / "gh-stub.py"
    stub.write_text(GH_STUB, encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "gh-calls.jsonl"
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    monkeypatch.setenv(git_subprocess.GH_BINARY_ENV, str(stub))
    monkeypatch.setenv("GH_STUB_LOG", str(log))
    monkeypatch.setenv("GH_STUB_ACTIVE", ACTIVE_ELSEWHERE)
    monkeypatch.setenv("GH_STUB_URL", f"file://{remote}")
    monkeypatch.setattr(git_subprocess, "_gh_tokens", {})
    return GhStub(log, remote)


@pytest.fixture(name="git_calls")
def git_calls_fixture():
    """Every `git` the server ran, with the environment its child was given.

    `run_git` builds that environment and nothing else can observe it, so this
    is how "the push carries the named account's token" is checked without
    reaching a real remote. The real git still runs.
    """
    recorded: list[dict[str, Any]] = []
    real = git_subprocess._spawn_git

    def recording(args, cwd, child_env, **kwargs):
        recorded.append({"args": list(args), "cwd": cwd, "env": dict(child_env)})
        return real(args, cwd, child_env, **kwargs)

    with mock.patch.object(git_subprocess, "_spawn_git", side_effect=recording):
        yield recorded


def _call(
    session: Session, tool: str, arguments: dict[str, Any], *, orchestrated: bool = False
) -> dict:
    return json.loads(
        execute_tool(
            session, tool, dict(arguments), orchestrated=orchestrated, transport=Transport.MCP
        )
    )


def _register(session: Session, slug: str, root: Path) -> None:
    template = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert template is not None
    session.add(
        Workspace(
            slug=slug,
            name=slug.title(),
            repo_path=str(root),
            workflow_template_id=template.workflow_template_id,
        )
    )
    session.commit()


def _bootstrap(
    session: Session, slug: str, *, orchestrated: bool = False, **arguments: Any
) -> dict:
    return _call(
        session,
        BOOTSTRAP_TOOL,
        {"workspace_slug": slug, **arguments},
        orchestrated=orchestrated,
    )


def _states(report: dict) -> dict[str, str]:
    assert "steps" in report, f"no step ladder in the report: {report}"
    return {step["step"]: step["state"] for step in report["steps"]}


def _opted_in(**extra: Any) -> dict[str, Any]:
    return {
        "create_github": True,
        "github_account": ACCOUNT,
        "github_repo_name": "tinker",
        **extra,
    }


@pytest.fixture(name="workspace_root")
def workspace_root_fixture(db_session: Session, tmp_path: Path) -> Path:
    root = tmp_path / "product" / "tinker"
    _register(db_session, "tinker", root)
    return root


# ---- the opt-in -------------------------------------------------------------------


def test_nothing_reaches_gh_without_the_opt_in(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    report = _bootstrap(db_session, "tinker")

    assert report["ok"] is True, report
    assert gh.calls() == []
    states = _states(report)
    assert [states[step] for step in GITHUB_STEPS] == [SKIPPED] * 3, report
    assert _git(workspace_root, "remote").strip() == ""


def test_opting_in_without_naming_the_account_creates_nothing(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """The account is passed explicitly; there is no "use whoever is active"."""
    try:
        report = _bootstrap(db_session, "tinker", create_github=True)
    except ValueError as exc:
        assert "account" in str(exc), exc
    else:
        assert report["ok"] is False, report
        assert _states(report)[GITHUB_STEP] == FAILED, report
    assert gh.of("repo", "create") == []


def test_an_orchestrated_run_cannot_opt_in(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """Refused in `mcp.tools.execute_tool`, which is the only place that holds:
    the permission bridge blanket-approves every non-denied tool on an
    `auto_approve` run, writes no `approvals` row, and a direct `/mcp` POST never
    reaches it. This call goes nowhere near the bridge."""
    with pytest.raises(ValueError, match="create_github"):
        _bootstrap(db_session, "tinker", orchestrated=True, **_opted_in())

    assert gh.calls() == []


def test_an_orchestrated_run_can_still_bootstrap_the_local_repository(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """Only the opt-in argument is denied, not the tool: lg-carry-product-887 is
    a stage run and has to be able to make its repository."""
    report = _bootstrap(db_session, "tinker", orchestrated=True, create_github=False)

    assert report["ok"] is True, report
    assert _states(report)[REPO_STEP] == DONE, report
    assert gh.calls() == []


# ---- the named account ------------------------------------------------------------


def test_the_account_is_checked_before_anything_is_created(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    report = _bootstrap(db_session, "tinker", **_opted_in())

    created = gh.index_of("repo", "create")
    checked = max(gh.index_of("api", "user"), gh.index_of("auth", "status"))
    assert created >= 0, gh.calls()
    assert checked >= 0, "the account was never checked"
    assert checked < created, gh.calls()
    assert _states(report)[GITHUB_STEP] == DONE, report


def test_the_repository_is_created_private_under_the_named_account(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    _bootstrap(db_session, "tinker", **_opted_in())

    (create,) = gh.of("repo", "create")
    assert "--private" in create["argv"], create
    assert f"{ACCOUNT}/tinker" in create["argv"], create
    assert "--public" not in create["argv"], create


def test_every_github_call_acts_as_the_named_account_not_the_active_one(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """A call made without the account's token is answered as whoever is active,
    so an empty or ambient token here is the wrong-account bug this prevents."""
    _bootstrap(db_session, "tinker", **_opted_in())

    acting = gh.of("repo", "create") + gh.of("repo", "view")
    assert acting, gh.calls()
    assert {call["token"] for call in acting} == {f"tok-{ACCOUNT}"}, acting


def test_an_account_gh_cannot_act_as_fails_before_the_create(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub, monkeypatch
) -> None:
    """The token resolves but answers for a different login — a stale keyring
    entry, or a token pasted for the wrong account."""
    monkeypatch.setenv("GH_STUB_FORCE_LOGIN", "somebody-else")

    report = _bootstrap(db_session, "tinker", **_opted_in())

    assert report["ok"] is False, report
    assert gh.of("repo", "create") == [], gh.calls()
    assert _states(report)[GITHUB_STEP] == FAILED, report
    # Criterion 7: what already succeeded is still on disk.
    assert _states(report)[REPO_STEP] == DONE, report
    assert _git(workspace_root, "rev-list", "--count", "HEAD").strip() == "1"


# ---- criterion 7: a failure names itself and undoes nothing -----------------------


def test_a_failed_create_leaves_the_local_repository_and_skips_the_rest(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub, monkeypatch
) -> None:
    monkeypatch.setenv("GH_STUB_CREATE_EXIT", "1")

    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert report["ok"] is False, report
    assert report["failed_step"] == GITHUB_STEP, report
    assert states[REPO_STEP] == DONE, report
    assert [states[step] for step in (ORIGIN_STEP, PUSH_STEP)] == [SKIPPED, SKIPPED], report
    assert "already exists" in json.dumps(report), report
    assert _git(workspace_root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert _git(workspace_root, "rev-list", "--count", "HEAD").strip() == "1"
    assert _git(workspace_root, "status", "--porcelain") == ""
    assert _git(workspace_root, "remote").strip() == ""


# ---- origin and the push ----------------------------------------------------------


def test_origin_is_set_from_ghs_own_answer_and_main_lands_on_it(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """The remote URL comes from `gh`, never from a URL built here — which is
    also what keeps the suite off the network."""
    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert report["ok"] is True, report
    assert states[ORIGIN_STEP] == DONE, report
    assert states[PUSH_STEP] == DONE, report
    assert _git(workspace_root, "remote", "get-url", "origin").strip() == gh.url
    assert (
        _git(gh.remote, "rev-parse", "main").strip()
        == _git(workspace_root, "rev-parse", "HEAD").strip()
    )


def test_the_push_carries_the_named_accounts_token(
    client: TestClient,
    db_session: Session,
    workspace_root: Path,
    gh: GhStub,
    git_calls: list[dict[str, Any]],
) -> None:
    """An https `origin` resolves its credential through a helper, so a bare
    `git push` authenticates as whatever the ambient helper holds. The push must
    carry the same account's token as the create."""
    _bootstrap(db_session, "tinker", **_opted_in())

    pushes = [call for call in git_calls if "push" in call["args"]]
    assert pushes, [call["args"] for call in git_calls]
    assert [call["env"].get("GH_TOKEN") for call in pushes] == [f"tok-{ACCOUNT}"] * len(pushes)


def test_a_push_whose_remote_main_does_not_match_is_not_reported_as_done(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """`git push` exiting 0 is not evidence that `main` landed, and a push that
    went somewhere else must not read as done. Here the push is made to succeed
    without pushing — the shape of a push that authenticated as another account
    and landed in that account's repository."""
    real = git_subprocess._spawn_git

    def no_op_push(args, cwd, child_env, **kwargs):
        if "push" in args:
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=0, stdout="", stderr=""
            )
        return real(args, cwd, child_env, **kwargs)

    with mock.patch.object(git_subprocess, "_spawn_git", side_effect=no_op_push):
        report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert states[PUSH_STEP] == FAILED, report
    assert report["ok"] is False, report
    assert states[ORIGIN_STEP] == DONE, report


@pytest.mark.parametrize(
    ("existing", "state"),
    [
        ("git@github.com:laazer/tinkercg.git", ALREADY),
        ("ssh://git@github.com/laazer/tinkercg.git", ALREADY),
        ("https://github.com/Laazer/TinkerCG.git", ALREADY),
        ("git@github.com:laazer/other.git", FAILED),
        ("git@github.com:someone-else/tinkercg.git", FAILED),
    ],
)
def test_a_rerun_reads_origin_in_either_spelling_as_already_and_another_repo_as_failed(
    tmp_path: Path, existing: str, state: str
) -> None:
    """tinkercg's operator switched gh's https origin to SSH (2026-12-06), so the
    server's background `git ls-remote` stopped asking the macOS keychain for a
    password. A re-run must read that as the same repository, and still refuse
    to repoint an origin naming a different one."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "remote", "add", "origin", existing)

    outcome = workspace_bootstrap._origin(tmp_path, "https://github.com/laazer/tinkercg")

    assert outcome.state.value == state, outcome
    assert _git(tmp_path, "remote", "get-url", "origin").strip() == existing


# ---- criterion 6: the GitHub steps on a re-run ------------------------------------


def test_a_repository_that_already_exists_on_github_is_not_created_again(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub, monkeypatch
) -> None:
    _bootstrap(db_session, "tinker", **_opted_in())
    head = _git(workspace_root, "rev-parse", "HEAD")
    monkeypatch.setenv("GH_STUB_REPO_EXISTS", "1")
    gh.log.unlink()

    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert report["ok"] is True, report
    assert DONE not in states.values(), report
    assert [states[step] for step in GITHUB_STEPS] == [ALREADY] * 3, report
    assert gh.of("repo", "create") == [], gh.calls()
    assert _git(workspace_root, "rev-parse", "HEAD") == head
    assert _git(workspace_root, "status", "--porcelain") == ""


# ---- the token seam `run_git` gains ----------------------------------------------


def test_run_git_hands_a_named_token_to_its_child_and_nothing_otherwise(
    git_calls: list[dict[str, Any]], tmp_path: Path, monkeypatch
) -> None:
    """The seam criterion 4's push needs: without it a push authenticates as the
    ambient credential helper's account, whoever that is."""
    monkeypatch.delenv(git_subprocess.GH_TOKEN_ENV, raising=False)
    root = tmp_path / "plain"
    root.mkdir()
    git_subprocess.run_git(["init", "-q"], cwd=root, capture_output=True, text=True)
    git_subprocess.run_git(
        ["status", "--porcelain"], cwd=root, gh_token="tok-x", capture_output=True, text=True
    )

    assert [call["env"].get("GH_TOKEN") for call in git_calls] == [None, "tok-x"]


def test_a_workspace_with_an_empty_repo_path_never_reaches_gh(
    client: TestClient, db_session: Session, tmp_path: Path, gh: GhStub, monkeypatch
) -> None:
    """Criterion 8 beside criterion 4: refused before any step, so it cannot push
    loregarden's own repository to somebody's account."""
    stand_in = tmp_path / "loregarden-stand-in"
    stand_in.mkdir()
    _git(stand_in, "init", "-q", "-b", "main")
    (stand_in / "README.md").write_text("x\n", encoding="utf-8")
    _git(stand_in, "add", "--all")
    _git(stand_in, "commit", "-q", "-m", "initial")
    monkeypatch.setattr(settings, "repo_root", stand_in)
    loregarden = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert loregarden is not None
    db_session.add(
        Workspace(
            slug="ws",
            name="Ws",
            repo_path="",
            workflow_template_id=loregarden.workflow_template_id,
        )
    )
    db_session.commit()

    try:
        report = _bootstrap(db_session, "ws", **_opted_in())
    except (ValueError, LookupError, RuntimeError) as exc:
        assert "repo_path" in str(exc), exc
    else:
        assert report["ok"] is False, report
        assert DONE not in _states(report).values(), report

    assert gh.calls() == []
    assert _git(stand_in, "remote").strip() == ""
    assert _git(stand_in, "status", "--porcelain") == ""


# ---- the break pass: what would still pass a wrong implementation -----------------


def _before_and_after(report: dict, failed: str) -> tuple[list[str], list[str]]:
    """The states of the steps either side of `failed`, in the ladder's own order."""
    order = [step["step"] for step in report["steps"]]
    at = order.index(failed)
    states = [step["state"] for step in report["steps"]]
    return states[:at], states[at + 1 :]


def test_nothing_before_a_failure_is_rewritten_as_skipped_or_undone(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub, monkeypatch
) -> None:
    """Criterion 7 over the whole ladder rather than its first rung: a report
    that marked every step but the failing one `skipped` would still satisfy an
    assertion about one named step."""
    monkeypatch.setenv("GH_STUB_CREATE_EXIT", "1")

    report = _bootstrap(db_session, "tinker", **_opted_in())

    before, after = _before_and_after(report, GITHUB_STEP)
    assert before, report
    assert set(before) <= {DONE, ALREADY, SKIPPED}, report
    assert DONE in before, report
    assert set(after) == {SKIPPED}, report
    assert (workspace_root / "AGENTS.md").is_file()
    assert (workspace_root / "lefthook.yml").is_file()


def test_a_gh_that_is_not_installed_fails_the_step_rather_than_passing_it(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub, monkeypatch
) -> None:
    """A failing dependency, not an absent one: `run_gh` raises
    `FileNotFoundError` here, and a handler that swallowed it would report a
    GitHub repository that does not exist."""
    monkeypatch.setenv(git_subprocess.GH_BINARY_ENV, str(workspace_root / "no-such-gh"))

    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert report["ok"] is False, report
    assert states[GITHUB_STEP] == FAILED, report
    assert [states[step] for step in (ORIGIN_STEP, PUSH_STEP)] == [SKIPPED, SKIPPED], report
    assert _git(workspace_root, "remote").strip() == ""


def test_an_account_of_only_whitespace_is_refused_like_an_empty_one(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """A guard written as `account == ""` passes `"   "` through, and `gh` then
    acts as whoever is active — the exact substitution criterion 4 forbids."""
    try:
        report = _bootstrap(db_session, "tinker", create_github=True, github_account="   ")
    except ValueError as exc:
        assert "account" in str(exc), exc
    else:
        assert report["ok"] is False, report
        assert _states(report)[GITHUB_STEP] == FAILED, report
    assert gh.of("repo", "create") == [], gh.calls()


def test_an_unnamed_repository_takes_the_workspaces_own_slug(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """`github_repo_name` is optional, and the fallback must be the slug — never
    an empty name, which would create `<account>/` or whatever `gh` makes of it."""
    _bootstrap(db_session, "tinker", create_github=True, github_account=ACCOUNT)

    (create,) = gh.of("repo", "create")
    assert f"{ACCOUNT}/tinker" in create["argv"], create


def test_the_cli_can_opt_in_too(
    client: TestClient, db_session: Session, workspace_root: Path, gh: GhStub
) -> None:
    """Criterion 4's "the caller has explicitly opted in" is reachable from
    `loregarden-cli.sh mcp call`, where `create_github=true` arrives as text and
    is coerced from the tool's own schema."""
    from loregarden.cli.mcp_tools import parse_pair_arguments
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    advertised = [tool for tool in TOOL_DEFINITIONS if tool["name"] == BOOTSTRAP_TOOL]
    assert advertised, f"{BOOTSTRAP_TOOL} is not advertised by mcp/tools.py"
    arguments = parse_pair_arguments(
        advertised[0],
        [
            "workspace_slug=tinker",
            "create_github=true",
            f"github_account={ACCOUNT}",
            "github_repo_name=tinker",
        ],
    )

    report = json.loads(
        execute_tool(db_session, BOOTSTRAP_TOOL, arguments, transport=Transport.CLI)
    )

    assert report["ok"] is True, report
    assert _states(report)[GITHUB_STEP] == DONE, report
    assert {call["token"] for call in gh.of("repo", "create")} == {f"tok-{ACCOUNT}"}


# ---- criterion 12: the push neither leaks the token nor runs the target's gates ---
#
# `push_main` runs `git push -u origin main` with the named account's token in
# the child's environment, and git spawns the target repository's `pre-push`
# hook as a child of that command. So the hook inherits `GH_TOKEN` — a product
# repository's own hook, which loregarden does not own, reading the account
# token this ticket went to such lengths to scope. The same spawn runs that
# repository's pre-push gates, whose verdict is not this push's business.
#
# The token must still reach the push itself: an https `origin` authenticates
# through it (`test_the_push_carries_the_named_accounts_token`). It is the hook
# that must not see it.

#: A `pre-push` hook that records what it was given, then exits with
#: `PRE_PUSH_EXIT` (default 0).
PRE_PUSH_HOOK = """#!/usr/bin/env python3
import json, os, sys

with open(os.environ["PRE_PUSH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"gh_token": os.environ.get("GH_TOKEN", "")}) + "\\n")
raise SystemExit(int(os.environ.get("PRE_PUSH_EXIT", "0")))
"""


def _hooks_dir(root: Path) -> Path:
    """Where git would run this repository's hooks from."""
    found = Path(_git(root, "rev-parse", "--git-path", "hooks").strip())
    return found if found.is_absolute() else root / found


def _install_pre_push(root: Path, log: Path, monkeypatch, *, exit_code: int = 0) -> None:
    """A stub `pre-push` in the *target* repository, in the directory git runs."""
    hooks = _hooks_dir(root)
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-push"
    hook.write_text(PRE_PUSH_HOOK, encoding="utf-8")
    hook.chmod(0o755)
    monkeypatch.setenv("PRE_PUSH_LOG", str(log))
    monkeypatch.setenv("PRE_PUSH_EXIT", str(exit_code))


def _hook_runs(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture(name="bootstrapped")
def bootstrapped_fixture(db_session: Session, workspace_root: Path, gh: GhStub) -> Path:
    """The local repository, made but never pushed — so a `pre-push` hook can be
    installed into it before the push rung ever runs."""
    report = _bootstrap(db_session, "tinker")
    assert report["ok"] is True, report
    assert _git(workspace_root, "remote").strip() == ""
    return workspace_root


def test_the_bootstrap_push_does_not_hand_the_account_token_to_the_targets_pre_push(
    client: TestClient,
    db_session: Session,
    bootstrapped: Path,
    gh: GhStub,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Criterion 12. The hook belongs to the product repository, not to
    loregarden, and a push that lets it read `GH_TOKEN` hands the named
    account's credential to code this tool did not write."""
    log = tmp_path / "pre-push.jsonl"
    _install_pre_push(bootstrapped, log, monkeypatch)

    report = _bootstrap(db_session, "tinker", **_opted_in())

    assert _states(report)[PUSH_STEP] == DONE, report
    assert [run["gh_token"] for run in _hook_runs(log)] == [], _hook_runs(log)
    # It really was pushed: a push that never happened also leaks nothing.
    assert (
        _git(gh.remote, "rev-parse", "main").strip()
        == _git(bootstrapped, "rev-parse", "HEAD").strip()
    )


def test_a_failing_pre_push_in_the_target_does_not_fail_the_push_rung(
    client: TestClient,
    db_session: Session,
    bootstrapped: Path,
    gh: GhStub,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Criterion 12's other half: bootstrapping a product repository must not
    run that repository's own pre-push gates. Their verdict is about the code
    somebody will later push there, not about this first commit landing, and a
    red one would strand the workspace with `origin` set and nothing on it."""
    log = tmp_path / "pre-push.jsonl"
    _install_pre_push(bootstrapped, log, monkeypatch, exit_code=1)

    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert states[PUSH_STEP] == DONE, report
    assert report["ok"] is True, report
    assert _hook_runs(log) == [], _hook_runs(log)
    assert (
        _git(gh.remote, "rev-parse", "main").strip()
        == _git(bootstrapped, "rev-parse", "HEAD").strip()
    )


def test_ls_remote_still_carries_the_token_and_the_read_back_still_happens(
    client: TestClient,
    db_session: Session,
    bootstrapped: Path,
    gh: GhStub,
    git_calls: list[dict[str, Any]],
) -> None:
    """The mutant the criterion-12 fix invites. `ls-remote` needs the token and
    spawns no hook, so stripping the token from every git call — or dropping the
    read-back that proves `main` landed in *this* repository — would pass both
    tests above while undoing criterion 4's identity guarantee."""
    _bootstrap(db_session, "tinker", **_opted_in())

    reads = [call for call in git_calls if "ls-remote" in call["args"]]
    pushes = [call for call in git_calls if "push" in call["args"]]
    assert pushes, [call["args"] for call in git_calls]
    assert reads, [call["args"] for call in git_calls]
    assert [call["env"].get("GH_TOKEN") for call in reads] == [f"tok-{ACCOUNT}"] * len(reads)
    assert [call["env"].get("GH_TOKEN") for call in pushes] == [f"tok-{ACCOUNT}"] * len(pushes)

    # The read-back is after the push, not instead of it.
    def positions(wanted: str) -> list[int]:
        return [at for at, call in enumerate(git_calls) if wanted in call["args"]]

    assert max(positions("ls-remote")) > max(positions("push")), [
        call["args"] for call in git_calls
    ]


def test_the_push_rung_leaves_the_targets_own_hook_wiring_alone(
    client: TestClient,
    db_session: Session,
    bootstrapped: Path,
    gh: GhStub,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A repointed hooks directory, or a deleted hook, written into the target to
    silence its gates would pass the two tests above and leave the product
    repository permanently ungated — the opposite of what bootstrap is for. The
    push must be quiet for its own command only."""
    log = tmp_path / "pre-push.jsonl"
    _install_pre_push(bootstrapped, log, monkeypatch)

    _bootstrap(db_session, "tinker", **_opted_in())

    configured = subprocess.run(
        ["git", "config", "--local", "--get-all", "core.hooksPath"],
        cwd=bootstrapped,
        capture_output=True,
        text=True,
        check=False,
    )
    assert configured.stdout.strip() == "", configured.stdout
    assert (_hooks_dir(bootstrapped) / "pre-push").is_file()


# ---- criterion 11 beside criterion 4: the GitHub rungs are actually reached -------


def test_an_existing_repository_with_no_lefthook_yml_still_reaches_the_github_rungs(
    client: TestClient, db_session: Session, tmp_path: Path, gh: GhStub
) -> None:
    """Criterion 11's last clause, proved by running them rather than by reading
    a skip reason: on the by-hand or cloned product repository the `blocks` rung
    must not fail, because everything that reaches GitHub sits behind it. At HEAD
    `blocks` fails on a repository with no `lefthook.yml` and all three are
    skipped with `not reached`, so the repository is never created."""
    root = tmp_path / "cloned" / "tinker"
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("mine\n", encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "-q", "-m", "mine")
    _register(db_session, "tinker", root)

    report = _bootstrap(db_session, "tinker", **_opted_in())

    states = _states(report)
    assert report["ok"] is True, report
    assert states["blocks"] == DONE, report
    assert [states[step] for step in GITHUB_STEPS] == [DONE] * 3, report
    assert gh.of("repo", "create"), gh.calls()
    assert _git(root, "rev-parse", "main").strip() == _git(gh.remote, "rev-parse", "main").strip()


# ---- the push rung's own refusals -------------------------------------------------


@pytest.mark.parametrize(
    ("token", "remote", "has_main", "said"),
    [
        (("", "gh has no such account"), ("", ""), True, "gh has no such account"),
        (("tok", ""), ("", ""), False, "no local `main`"),
        (("tok", ""), ("", "could not read `origin`"), True, "could not read `origin`"),
    ],
    ids=["no-token", "no-local-main", "unreadable-origin"],
)
def test_a_push_that_cannot_be_judged_fails_with_the_reason_and_pushes_nothing(
    tmp_path: Path, token: tuple[str, str], remote: tuple[str, str], has_main: bool, said: str
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    if has_main:
        _git(root, "commit", "-q", "--allow-empty", "-m", "first")
    github = workspace_bootstrap.github

    with (
        mock.patch.object(github, "account_token", return_value=token),
        mock.patch.object(github, "remote_head", return_value=remote),
        mock.patch.object(github, "push_main") as pushed,
    ):
        outcome = workspace_bootstrap._push(
            root, workspace_bootstrap.GithubTarget(account=ACCOUNT, name="tinker")
        )

    assert outcome.state == FAILED
    assert said in outcome.detail
    pushed.assert_not_called()
