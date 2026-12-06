import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlmodel.pool import StaticPool


def test_sqlite_db_path_resolves_relative_to_repo_root(monkeypatch, tmp_path):
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(tmp_path))
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", "sqlite:///data/loregarden.db")

    from loregarden.cli.init_db import sqlite_db_path

    assert sqlite_db_path() == tmp_path / "data" / "loregarden.db"


def test_resolve_workspace_root_relative(tmp_path, monkeypatch):
    monkeypatch.setattr("loregarden.services.workspace_paths.settings.repo_root", tmp_path)
    project = tmp_path / "sample-project"
    project.mkdir()
    from loregarden.models.domain import Workspace
    from loregarden.services.workspace_paths import resolve_workspace_root

    ws = Workspace(slug="sample", name="Sample", repo_path="sample-project")
    assert resolve_workspace_root(ws) == project.resolve()


def test_resolve_workspace_root_absolute(tmp_path):
    from loregarden.models.domain import Workspace
    from loregarden.services.workspace_paths import (
        resolve_agent_context_dir,
        resolve_workspace_root,
        workspace_repo_exists,
    )

    ws = Workspace(slug="sample", name="Sample", repo_path=str(tmp_path))
    assert resolve_workspace_root(ws) == tmp_path.resolve()
    assert resolve_agent_context_dir(ws) == tmp_path / "agent_context"
    assert workspace_repo_exists(ws) is True


def test_workspace_repo_exists_missing(tmp_path):
    from loregarden.models.domain import Workspace
    from loregarden.services.workspace_paths import workspace_repo_exists

    missing = Workspace(slug="y", name="Y", repo_path=str(tmp_path / "nope"))
    assert workspace_repo_exists(missing) is False


def test_create_workspace_exposes_repo_metadata(client):
    res = client.post(
        "/api/workspaces",
        json={
            "slug": "sample-ref",
            "name": "Sample Ref",
            "workflow_template_slug": "extended-tdd",
            "repo_path": ".",
        },
    )
    assert res.status_code == 201

    workspaces = client.get("/api/workspaces").json()
    sample = next(w for w in workspaces if w["slug"] == "sample-ref")
    assert sample["workflow_template_slug"] == "extended-tdd"
    assert sample["repo_path"] == "."
    assert "repo_root" in sample
    assert "repo_exists" in sample


def test_create_workspace_with_orchestration_profile(client, db_session):
    res = client.post(
        "/api/workspaces",
        json={
            "slug": "blobert-ref",
            "name": "Blobert Ref",
            "workflow_template_slug": "blobert-tdd",
            "repo_path": ".",
            "orchestration_profile_slug": "blobert",
        },
    )
    assert res.status_code == 201

    from loregarden.models.domain import Workspace
    from sqlmodel import select

    row = db_session.exec(select(Workspace).where(Workspace.slug == "blobert-ref")).first()
    assert row is not None
    assert row.orchestration_profile_slug == "blobert"


def test_cli_executor_fails_when_workspace_repo_missing(tmp_path):
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.models.domain import AgentRun, RunStatus, Ticket, Workspace
    from loregarden.services.seed import seed_database
    from sqlmodel import Session, SQLModel, create_engine

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session)
        ws = Workspace(
            slug="ghost",
            name="Ghost",
            repo_path=str(tmp_path / "missing"),
        )
        session.add(ws)
        session.commit()
        session.refresh(ws)

        ticket = Ticket(
            external_id="ghost-task",
            workspace_id=ws.id,
            title="Ghost task",
            description="",
        )
        session.add(ticket)
        session.commit()
        session.refresh(ticket)

        run = AgentRun(
            run_code="run_ghost",
            ticket_id=ticket.id,
            workspace_id=ws.id,
            agent_id="planner",
            stage_key="plan",
            status=RunStatus.RUNNING,
        )
        session.add(run)
        session.commit()

        completed = CliAgentExecutor(session).execute(run, ticket)
        assert completed.status == RunStatus.FAILED
        assert "does not exist" in (completed.stderr or "")


def test_init_db_cli_creates_seeded_database(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh.db"
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(tmp_path))
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", f"sqlite:///{db_path}")

    server_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    proc = subprocess.run(
        [sys.executable, "-m", "loregarden.cli.init_db"],
        cwd=str(server_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert db_path.is_file()
    assert "seeded bootstrap data" in proc.stdout

    from loregarden.models.domain import Ticket, Workspace
    from sqlmodel import Session, create_engine, select

    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        workspaces = session.exec(select(Workspace)).all()
        tickets = session.exec(select(Ticket)).all()
    assert {ws.slug for ws in workspaces} == {"loregarden"}
    assert len(tickets) >= 5


def test_init_db_empty_skips_seed(tmp_path, monkeypatch):
    db_path = tmp_path / "empty.db"
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(tmp_path))
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", f"sqlite:///{db_path}")

    server_dir = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "loregarden.cli.init_db", "--empty"],
        cwd=str(server_dir),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "schema only" in proc.stdout

    from loregarden.models.domain import Ticket
    from sqlmodel import Session, create_engine, select

    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        assert session.exec(select(Ticket)).first() is None


def test_a_workspace_no_test_placed_cannot_reach_the_real_checkout(db_session):
    """The factory's default `repo_path` must not resolve into this checkout.

    `resolve_workspace_root` resolves a relative path against
    `settings.repo_root`, so "." and "" both name the tree the suite is running
    in. A test that reaches git through such a workspace operates on the
    developer's own repository — `test_promote_targets_the_requested_run_not_
    the_head` did exactly that once its fixture became valid enough to dispatch,
    and checked a branch out mid-run.
    """
    from loregarden.services.workspace_paths import (
        resolve_workspace_root,
        settings,
        workspace_repo_exists,
    )
    from tests.factories import make_workspace

    workspace = make_workspace(db_session, slug="unplaced")
    root = resolve_workspace_root(workspace)

    assert root != settings.repo_root
    assert settings.repo_root not in root.parents
    # And it is not a repository at all, so a git call fails saying so rather
    # than succeeding somewhere unintended.
    assert not workspace_repo_exists(workspace)


# ---------------------------------------------------------------------------------
# lg-carry-product-2117 — the workspace-root reason vocabulary
#
# AC-7  the enum, its home, exactly three members
# AC-8  one producer, and `resolve_workspace_root` keeps its signature
# AC-9  the mypy override without which `assert_never` type-checks clean here
# AC-10 every consumer of the reason is exhaustive, at four sites
# AC-12 `workspace_repo_exists` keeps today's answer, and marks its wrong rung
#
# Nothing below may resolve the empty string against this checkout:
# `resolve_repo_path("")` maps it onto `settings.repo_root`, which under pytest
# is the tree the suite is running in. `stand_in_root` repoints it first.
# ---------------------------------------------------------------------------------

#: AC-7's member list, written out rather than derived from the enum, so a
#: member added, renamed or re-valued fails here instead of agreeing with itself.
REASON_VALUES = {"ordinary", "empty_repo_path", "root_not_a_directory"}

#: AC-7's home for the vocabulary. NOT `models/domain/enums.py`, which is 1438
#: lines against `MAX_FILE_LINES = 1500` and is gated on the whole staged file.
REASON_MODULE = "loregarden.models.domain.workspace_root_enums"

#: AC-10's four sites: every function in the tree that answers "why is this
#: workspace's root what it is". `(module, attribute)`; the fourth is the
#: remedy mapping, reached through `remedy_for_reason`.
REASON_CONSUMERS = (
    ("loregarden.services.workspace_readiness", "_repo_gap"),
    ("loregarden.services.workspace_bootstrap", "bootstrap_workspace"),
    ("loregarden.services.workspace_paths", "workspace_repo_exists"),
    ("loregarden.services.organization_gate_service", "remedy_for_reason"),
)

#: AC-10: none of the four may fall through. A `.get(reason, default)` or an
#: `else` in the reason branch is the defect the AC's reference case is made of.
#: Matched on word boundaries so a comment saying "elsewhere" is not a finding.
FALL_THROUGH = (
    r"\.get\(",
    r"\belse\b",
    r"\bin\s*\(",
    r"\bstartswith\b",
    r"\bendswith\b",
    r"\bcase\s+_\s*:",
)

#: AC-9's five modules. The enum's own module plus every module that branches
#: on the reason — because `.lefthook/scripts/mypy-changed.sh` is staged-files
#: only with `follow_imports = silent`, so a member added alone re-checks none
#: of them.
ARG_TYPE_MODULES = {
    REASON_MODULE,
    "loregarden.services.workspace_paths",
    "loregarden.services.organization_gate_service",
    "loregarden.services.workspace_readiness",
    "loregarden.services.workspace_bootstrap",
}


@pytest.fixture(name="stand_in_root")
def stand_in_root_fixture(tmp_path, monkeypatch) -> Path:
    """A throwaway directory standing in for `settings.repo_root`.

    The same guard `_standing_in_for_loregarden` gives the doctor's tests and
    `stand_in_checkout` gives bootstrap's: every empty-`repo_path` assertion
    here is *about* that resolution, so none of them may run against the real
    checkout.
    """
    from loregarden.config import settings

    root = tmp_path / "loregarden-stand-in"
    root.mkdir()
    monkeypatch.setattr(settings, "repo_root", root)
    return root


def _workspace_at(repo_path) -> "object":
    from loregarden.models.domain import Workspace

    return Workspace(slug="reasoned", name="Reasoned", repo_path=str(repo_path))


# ---- AC-7: the enum, its home, and exactly three members -------------------------


def test_the_reason_vocabulary_has_exactly_three_members():
    from loregarden.models.domain import WorkspaceRootReason

    assert {r.value for r in WorkspaceRootReason} == REASON_VALUES


def test_the_reason_name_imports_from_the_domain_package():
    """AC-7: star-exported from `models/domain/__init__.py` like the other topic
    modules, so consumers import it the way they import every other enum."""
    import loregarden.models.domain as domain

    assert hasattr(domain, "WorkspaceRootReason")


def test_the_reason_lives_in_its_own_topic_module():
    from loregarden.models.domain import WorkspaceRootReason

    assert WorkspaceRootReason.__module__ == REASON_MODULE


def test_the_reason_is_a_str_enum_so_its_value_is_a_stable_machine_token():
    from enum import StrEnum

    from loregarden.models.domain import WorkspaceRootReason

    assert issubclass(WorkspaceRootReason, StrEnum)


def test_each_member_carries_its_own_docstring_comment():
    """Weakness this kills: three members can be declared with no `#:` comment
    at all and every value assertion above still passes, leaving the operator-
    facing vocabulary undocumented at the one place it is defined."""
    import importlib
    import inspect

    source = inspect.getsource(importlib.import_module(REASON_MODULE))

    assert source.count("#:") >= len(REASON_VALUES), source


# ---- AC-8: one producer, three rungs, in one precedence --------------------------


def test_the_producer_reports_ordinary_for_a_recorded_directory(tmp_path):
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    root, reason = resolve_workspace_root_with_reason(_workspace_at(tmp_path))

    assert reason is WorkspaceRootReason.ORDINARY
    assert root == tmp_path.resolve()


def test_an_empty_repo_path_is_the_empty_reason_and_still_returns_a_path(stand_in_root):
    """AC-8 rung 1: nothing is raised and nothing is None — the returned Path is
    still the resolved stand-in root, which is exactly why the reason exists."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    root, reason = resolve_workspace_root_with_reason(_workspace_at(""))

    assert reason is WorkspaceRootReason.EMPTY_REPO_PATH
    assert root == stand_in_root.resolve()


def test_a_whitespace_only_repo_path_is_empty_and_not_ordinary(stand_in_root):
    """Weakness this kills: `if not workspace.repo_path` (no `.strip()`) passes
    the empty-string rung and calls `"   "` ordinary, so a workspace recorded
    with a stray space is reported as pointing at loregarden's own checkout."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    _, reason = resolve_workspace_root_with_reason(_workspace_at("   "))

    assert reason is WorkspaceRootReason.EMPTY_REPO_PATH


def test_an_empty_repo_path_outranks_a_stand_in_root_that_is_not_a_directory(tmp_path, monkeypatch):
    """Weakness this kills: the two fallbacks tested in the wrong precedence.
    Checking `is_dir()` first passes every other rung here, because the stand-in
    root is normally a directory — so only an empty `repo_path` whose resolution
    *also* misses a directory separates the two orders."""
    from loregarden.config import settings
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    monkeypatch.setattr(settings, "repo_root", tmp_path / "no-such-checkout")

    _, reason = resolve_workspace_root_with_reason(_workspace_at(""))

    assert reason is WorkspaceRootReason.EMPTY_REPO_PATH


def test_a_recorded_path_that_does_not_exist_is_root_not_a_directory(tmp_path):
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    missing = tmp_path / "gone"
    root, reason = resolve_workspace_root_with_reason(_workspace_at(missing))

    assert reason is WorkspaceRootReason.ROOT_NOT_A_DIRECTORY
    assert root == missing.resolve()


def test_a_file_at_the_recorded_path_is_root_not_a_directory(tmp_path):
    """Weakness this kills: `exists()` in place of `is_dir()`. A regular file at
    the recorded path reads as ordinary, and every later rung then runs git in
    whatever directory contains it."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    not_a_dir = tmp_path / "a-file"
    not_a_dir.write_text("not a checkout\n", encoding="utf-8")

    _, reason = resolve_workspace_root_with_reason(_workspace_at(not_a_dir))

    assert reason is WorkspaceRootReason.ROOT_NOT_A_DIRECTORY


def test_a_recorded_dot_is_ordinary_and_not_the_empty_reason(stand_in_root):
    """AC-8 and the out-of-scope note: only the empty string is the empty rung.
    loregarden's own recorded "." is a path, resolves to the primary checkout,
    and stays ORDINARY here — a fourth member for it is sibling 823's decision.

    Weakness this kills: refusing every relative path, or treating
    `repo_path or "."` as "records nothing", collapses `.` into EMPTY_REPO_PATH
    and turns `test_a_recorded_dot_is_still_a_path_to_the_doctor` red."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    root, reason = resolve_workspace_root_with_reason(_workspace_at("."))

    assert reason is WorkspaceRootReason.ORDINARY
    assert root == stand_in_root.resolve()


def test_a_relative_path_still_resolves_against_the_primary_checkout(stand_in_root):
    """The mechanism behind the ticket: a relative `repo_path` resolves against
    `settings.repo_root`, not the cwd. The new producer must not change it."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    (stand_in_root / "sample-project").mkdir()

    root, reason = resolve_workspace_root_with_reason(_workspace_at("sample-project"))

    assert root == (stand_in_root / "sample-project").resolve()
    assert reason is WorkspaceRootReason.ORDINARY


@pytest.mark.parametrize("recorded", ["", ".", "sample-project", "a-file"])
def test_resolve_workspace_root_returns_exactly_what_the_producer_returns(recorded, stand_in_root):
    """AC-8: `resolve_workspace_root(workspace) -> Path` keeps its exact
    signature and return value, so its ~254 call sites stay untouched.

    Weakness this kills: a producer that resolves the path a second, different
    way — the two answers drift and only one of them is what callers see."""
    import inspect

    from loregarden.services.workspace_paths import (
        resolve_workspace_root,
        resolve_workspace_root_with_reason,
    )

    (stand_in_root / "sample-project").mkdir()
    (stand_in_root / "a-file").write_text("x\n", encoding="utf-8")
    workspace = _workspace_at(recorded)

    assert list(inspect.signature(resolve_workspace_root).parameters) == ["workspace"]
    assert resolve_workspace_root(workspace) == resolve_workspace_root_with_reason(workspace)[0]


def test_the_producer_is_deterministic(tmp_path):
    """Same workspace, same answer: nothing in the rung ladder may depend on
    call order, a cache, or the cwd."""
    from loregarden.services.workspace_paths import resolve_workspace_root_with_reason

    workspace = _workspace_at(tmp_path)

    assert resolve_workspace_root_with_reason(workspace) == resolve_workspace_root_with_reason(
        workspace
    )


def test_the_stringly_reason_is_deleted_rather_than_kept_beside_the_enum():
    """AC-8: `empty_repo_path_reason` is DELETED, not left as a second answer to
    the same question. Posture is internal — both callers migrate here."""
    from loregarden.services import workspace_paths

    stringly = "empty_repo_path" + "_reason"  # split so this test is not its own hit
    assert not hasattr(workspace_paths, stringly)

    server = Path(__file__).resolve().parents[1]
    offenders = [
        f"{path.relative_to(server)}:{number}"
        for path in sorted(server.rglob("*.py"))
        if path != Path(__file__).resolve()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if stringly in line
    ]
    assert offenders == [], offenders


# ---- AC-12: `workspace_repo_exists` keeps today's answer for every member --------


def test_workspace_repo_exists_answers_every_member_the_way_it_answers_today(
    stand_in_root, tmp_path
):
    """AC-12: byte-identical answers, so `GET /api/workspaces`' `repo_exists`
    does not move for any of the 8 active workspaces and criterion 2 holds.

    EMPTY_REPO_PATH -> True is today's answer and is wrong for the operator;
    the next test is what keeps it from passing as deliberate."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.workspace_paths import (
        resolve_workspace_root_with_reason,
        workspace_repo_exists,
    )

    cases = {
        WorkspaceRootReason.ORDINARY: (tmp_path, True),
        WorkspaceRootReason.ROOT_NOT_A_DIRECTORY: (tmp_path / "gone", False),
        WorkspaceRootReason.EMPTY_REPO_PATH: ("", True),
    }
    assert set(cases) == set(WorkspaceRootReason), "a member with no pinned answer"

    for expected_reason, (recorded, expected) in cases.items():
        workspace = _workspace_at(recorded)
        assert resolve_workspace_root_with_reason(workspace)[1] is expected_reason, recorded
        assert workspace_repo_exists(workspace) is expected, recorded


def test_workspace_repo_exists_marks_its_wrong_rung_with_a_ceiling():
    """AC-12: the EMPTY_REPO_PATH arm must not pass as deliberate. A ceiling
    names the quantity at which it stops holding and the ticket that closes it,
    in the shape `.lefthook/scripts/py_ceiling_marker_check.py` enforces."""
    import inspect

    from loregarden.services.workspace_paths import workspace_repo_exists

    source = inspect.getsource(workspace_repo_exists)

    assert "ceiling:" in source, source
    assert "lg-carry-product-823" in source, source
    assert "upgrade:" in source, source


# ---- AC-10: every consumer of the reason is exhaustive ---------------------------


def _reason_branch(module_name: str, attribute: str) -> list[str]:
    """The lines of one consumer that speak about the reason.

    AC-10's own verification is a grep over these four functions, so this reads
    the same lines a reviewer would: the ones naming the enum or the reason.
    """
    import importlib
    import inspect

    found = getattr(importlib.import_module(module_name), attribute)
    return [line for line in inspect.getsource(found).splitlines() if "reason" in line.lower()]


@pytest.mark.parametrize(("module_name", "attribute"), REASON_CONSUMERS)
def test_every_reason_consumer_is_closed_over_the_enum(module_name, attribute):
    """AC-10: either a `match` whose last arm is `assert_never`, or a dict keyed
    by all three members and read by direct subscript. Nothing else closes the
    class, and an open one is the defect the reference case is made of."""
    import importlib
    import inspect
    import re

    from loregarden.models.domain import WorkspaceRootReason

    module = importlib.import_module(module_name)
    source = inspect.getsource(getattr(module, attribute))
    module_source = inspect.getsource(module)

    # A bare `case _:` is the catch-all AC-10 forbids, and it does not mention
    # the reason, so the line-level check below cannot see it.
    assert not re.search(r"\bcase\s+_\s*:", source), source

    static = "assert_never" in source
    mapped = "dict[WorkspaceRootReason" in module_source and all(
        f"WorkspaceRootReason.{member.name}" in module_source for member in WorkspaceRootReason
    )
    assert static or mapped, f"{module_name}.{attribute} closes the reason neither way:\n{source}"


@pytest.mark.parametrize(("module_name", "attribute"), REASON_CONSUMERS)
def test_no_reason_consumer_falls_through(module_name, attribute):
    """AC-10: no `else`, no `.get(reason, default)`, no `if reason in (...)`, no
    comparison against a member's string value, no prefix or substring test.

    Weakness this kills: an exhaustive `match` with a `case _:` default beside
    it type-checks clean, reads as careful, and silently absorbs a new member —
    which is how two documented reasons in the reference reached the agent as
    "retry" for a path that is categorically forbidden."""
    import re

    from loregarden.models.domain import WorkspaceRootReason

    branch = _reason_branch(module_name, attribute)
    assert branch, f"{module_name}.{attribute} never mentions the reason at all"

    offenders = [
        line.strip()
        for line in branch
        if any(re.search(pattern, line) for pattern in FALL_THROUGH)
        or any(
            f'"{member.value}"' in line or f"'{member.value}'" in line
            for member in WorkspaceRootReason
        )
    ]
    assert offenders == [], offenders


def test_the_reason_branch_never_compares_a_member_against_its_string_value():
    """AC-1's whole point: a consumer comparing string literals does not fail
    type-checking on a typo. Measured over all four sites at once."""
    from loregarden.models.domain import WorkspaceRootReason

    offenders = []
    for module_name, attribute in REASON_CONSUMERS:
        for line in _reason_branch(module_name, attribute):
            for member in WorkspaceRootReason:
                if f'"{member.value}"' in line or f"'{member.value}'" in line:
                    offenders.append(f"{module_name}.{attribute}: {line.strip()}")
    assert offenders == [], offenders


# ---- AC-9: the override without which exhaustiveness has words but no effect -----


def _mypy_config() -> dict:
    import tomllib

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]["mypy"]


def test_arg_type_is_still_disabled_repo_wide():
    """The premise of AC-9, asserted rather than assumed: `assert_never` reports
    an unhandled member AS `arg-type`, and this list switches `arg-type` off.
    If this ever stops being true the override below is dead weight, and the
    next reader should find that out here rather than by reasoning."""
    assert "arg-type" in _mypy_config()["disable_error_code"]


def test_an_override_re_enables_arg_type_for_the_enum_and_every_consumer():
    """AC-9: without this block a non-exhaustive `match` type-checks clean, so
    criterion 1 has words and no effect. The block must name the enum's own
    module *and* every module that branches on it."""
    overrides = _mypy_config().get("overrides", [])
    enabling = [block for block in overrides if "arg-type" in block.get("enable_error_code", [])]
    assert enabling, f"no [[tool.mypy.overrides]] re-enables arg-type: {overrides}"

    named = {module for block in enabling for module in block["module"]}
    assert ARG_TYPE_MODULES <= named, ARG_TYPE_MODULES - named


# ---------------------------------------------------------------------------------
# AC-13 — the four sites that asked the same question with a bare `is_dir()`
#
# They never see `WorkspaceRootReason`: each resolves the root and calls
# `is_dir()` on it directly, so the vocabulary is closed at AC-10's four
# branching consumers and open in a fifth spelling at these. Each must call
# `workspace_repo_exists(workspace)` — the consumer that already carries the
# `match`, the `assert_never` and the `# ceiling:` — so the class is closed in
# ONE place and these four branch on a bool.
#
# BEHAVIOUR IS IDENTICAL AT ALL FOUR BY CONSTRUCTION: `workspace_repo_exists`
# returns `resolve_workspace_root(ws).is_dir()` for all three members (AC-12
# pinned EMPTY_REPO_PATH to True for exactly that reason). So a purely
# behavioral test cannot distinguish the swap from the code it replaces, and
# the verification of AC-13 is necessarily structural. The behavioral tests
# here carry the other half of the criterion — that the centralisation moved no
# answer at any of the four — and would go red on a swap that also flipped a
# sense, dropped the archived filter, or changed which candidate wins.
# ---------------------------------------------------------------------------------

#: AC-13's four sites. `(module, attribute)`. The planner's is the public
#: `planner_workspace`; `:205` is inside it.
BARE_IS_DIR_SITES = (
    ("loregarden.services.baxter_chat_scope", "_checked_out"),
    ("loregarden.services.initiative_planner_service", "planner_workspace"),
    ("loregarden.services.initiative_suggestion_agent", "_runnable_workspace"),
    ("loregarden.services.reference_survey.area_suggest", "_runnable_workspace"),
)

#: The three AC-13 modules whose ONLY use of the bare resolver is the
#: `.is_dir()` it replaces, so after the swap they must not import it at all.
#: `baxter_chat_scope` is deliberately absent: it keeps a second, legitimate
#: use at `:98` (`resolve_workspace_root(workspace) == control_plane`), which is
#: a path comparison rather than the usability question.
MODULES_THAT_DROP_THE_BARE_RESOLVER = (
    "loregarden.services.initiative_planner_service",
    "loregarden.services.initiative_suggestion_agent",
    "loregarden.services.reference_survey.area_suggest",
)

#: Both spellings of "resolve a workspace root". `resolve_repo_path` is the
#: inner one `resolve_workspace_root` delegates to, and asking it the usability
#: question is the same open vocabulary one call deeper.
ROOT_PRODUCERS = frozenset({"resolve_workspace_root", "resolve_repo_path"})


def _server_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _is_dir_on_a_resolved_root(source: str) -> list[int]:
    """Line numbers where this module calls `.is_dir()` on a resolved workspace root.

    Both spellings, because the one-line form is what AC-13's own grep matches
    and the two-line form (`root = resolve_workspace_root(ws)` then
    `root.is_dir()`) is what it misses.
    """
    import ast

    tree = ast.parse(source)
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id in ROOT_PRODUCERS:
                bound.update(t.id for t in node.targets if isinstance(t, ast.Name))

    hits: list[int] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "is_dir"
        ):
            continue
        receiver = node.func.value
        direct = (
            isinstance(receiver, ast.Call)
            and isinstance(receiver.func, ast.Name)
            and receiver.func.id in ROOT_PRODUCERS
        )
        if direct or (isinstance(receiver, ast.Name) and receiver.id in bound):
            hits.append(node.lineno)
    return hits


def test_ac13s_own_grep_finds_no_module_but_the_producer():
    """AC-13's completeness instrument, run as the criterion writes it.

    `grep -rn 'resolve_workspace_root(.*)\\.is_dir()' server/loregarden` must
    name no file but `services/workspace_paths.py`. It returns ZERO lines once
    the four swaps land rather than one, because the producer's own rung is
    written `if not root.is_dir()` on a bound name — a stricter outcome than
    the criterion's words, not a looser one, and the spec round of 2026-12-06
    recorded that the right reading is "no other file" rather than "exactly one
    line". Nothing may insert a decoy `.is_dir()` call to make the count come out at
    one.
    """
    import re

    pattern = re.compile(r"resolve_workspace_root\(.*\)\.is_dir\(\)")
    server = _server_dir()
    offenders = [
        f"{path.relative_to(server)}:{number}"
        for path in sorted((server / "loregarden").rglob("*.py"))
        if path != server / "loregarden" / "services" / "workspace_paths.py"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert offenders == [], offenders


@pytest.mark.parametrize("module_name", [module for module, _ in BARE_IS_DIR_SITES])
def test_no_ac13_module_asks_the_usability_question_with_an_is_dir_at_all(module_name):
    """Weakness this kills: the criterion's grep is a one-line regex, so

        root = resolve_workspace_root(workspace)
        if root.is_dir():

    satisfies it exactly while leaving the question open at that site. Ten
    sites in the tree already spell it that way (`agents/executors/cli.py:259`,
    `services/gate_runner.py:486`, …) and AC-13 names none of them, so this is
    scoped to AC-13's own four modules rather than the tree: it proves the swap
    happened, not that an unrelated module is wrong.
    """
    import importlib
    import inspect

    source = inspect.getsource(importlib.import_module(module_name))
    hits = _is_dir_on_a_resolved_root(source)

    assert hits == [], f"{module_name} still calls is_dir() on a resolved root at {hits}"


@pytest.mark.parametrize(("module_name", "attribute"), BARE_IS_DIR_SITES)
def test_each_of_the_four_sites_reaches_the_one_closed_consumer(module_name, attribute):
    """AC-13: each must call `workspace_repo_exists(workspace)`.

    Weakness this kills: deleting the `.is_dir()` satisfies the test above on
    its own — a site that drops the check entirely, or reimplements it with
    `os.path.isdir`, `Path(workspace.repo_path).exists()` or a `try: chdir`,
    passes every grep AC-13 names while the vocabulary stays open.
    """
    import importlib
    import inspect

    source = inspect.getsource(getattr(importlib.import_module(module_name), attribute))

    assert "workspace_repo_exists(" in source, source


@pytest.mark.parametrize("module_name", [module for module, _ in BARE_IS_DIR_SITES])
def test_each_site_reaches_the_real_consumer_and_not_a_local_copy_of_it(module_name):
    """AC-13's whole point is that the vocabulary is closed in ONE place.

    Weakness this kills: every other test here is satisfied by a module-local

        def workspace_repo_exists(workspace) -> bool:
            return resolve_workspace_root(workspace).is_dir()

    which passes the name check, passes the no-`is_dir()` check if written with
    `resolve_repo_path` or `os.path`, keeps behaviour identical so every
    agreement test stays green — and is the open vocabulary again in a fifth
    spelling. Identity is the only assertion that separates reaching the
    closed consumer from reimplementing it, which is why it is asserted rather
    than inferred from the import line.
    """
    import importlib

    from loregarden.services import workspace_paths

    module = importlib.import_module(module_name)

    assert getattr(module, "workspace_repo_exists", None) is workspace_paths.workspace_repo_exists


@pytest.mark.parametrize("module_name", MODULES_THAT_DROP_THE_BARE_RESOLVER)
def test_the_three_modules_with_no_other_use_drop_the_bare_resolver(module_name):
    """AC-13: one import edit and one call swap, with no new import edge.

    Weakness this kills: an import left behind is the next bare `is_dir()`
    waiting to be written, and it also hides a half-done swap — a module that
    still imports the resolver may still be reaching it on another path.
    """
    import importlib
    import inspect

    module = importlib.import_module(module_name)
    source = inspect.getsource(module)

    assert "resolve_workspace_root" not in source, source
    assert hasattr(module, "workspace_repo_exists"), f"{module_name} never imported the consumer"


def test_baxter_keeps_the_resolved_root_only_for_its_path_comparison():
    """The one deliberate survivor, recorded so it is not read as a missed site.

    `baxter_chat_scope:98` compares the resolved root against the control-plane
    root. That is a path *comparison*, not "is this workspace usable", so
    AC-13's grep does not match it and `workspace_repo_exists` (a bool) cannot
    answer it. It stays.

    Weakness this kills: asserting the module simply still imports the resolver
    would pass if `_checked_out` were never swapped at all. This pins both
    halves — the comparison is still there, and no `is_dir()` is.
    """
    import inspect

    from loregarden.services import baxter_chat_scope

    source = inspect.getsource(baxter_chat_scope)

    assert "resolve_workspace_root(workspace) == control_plane" in source, source
    assert _is_dir_on_a_resolved_root(source) == [], source


# ---- AC-13: behaviour is identical at all four, measured per member --------------


@pytest.fixture(name="only_workspace")
def only_workspace_fixture(db_session):
    """Make the workspace under test the sole live candidate.

    Two of the four predicates scan every non-archived workspace and return the
    first that is usable, so the seeded `loregarden` row would answer for them
    and the test would measure that row instead of the one it placed.
    """
    from loregarden.models.domain import Workspace
    from loregarden.models.domain.enums import utcnow
    from sqlmodel import select

    def place(repo_path: str):
        from tests.factories import make_workspace

        for existing in db_session.exec(select(Workspace)).all():
            existing.archived_at = utcnow()
            db_session.add(existing)
        db_session.commit()
        workspace = make_workspace(db_session, slug="ac13", repo_path=repo_path)
        workspace.archived_at = None
        db_session.add(workspace)
        db_session.commit()
        db_session.refresh(workspace)
        return workspace

    return place


def _four_answers(db_session, workspace) -> dict[str, bool]:
    """Each of AC-13's four predicates, reduced to the bool it is gating on.

    Driven through the real functions against a real session rather than
    mocked: the whole claim of AC-13 is that routing them through
    `workspace_repo_exists` changes no answer, and a mock of that call would
    assert the swap against itself.
    """
    from loregarden.models.domain import Ticket, WorkItemType
    from loregarden.services import baxter_chat_scope, initiative_planner_service
    from loregarden.services import initiative_suggestion_agent as suggestion_agent
    from loregarden.services.reference_survey import area_suggest
    from tests.factories import make_ticket

    initiative = make_ticket(
        db_session,
        workspace_id=None,
        external_id="ac13-init",
        title="AC-13 initiative",
        work_item_type=WorkItemType.INITIATIVE,
    )
    make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="ac13-milestone",
        title="AC-13 milestone",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )

    def found(call) -> bool:
        try:
            return call() is not None
        except (ValueError, area_suggest.AreaMapperRunError):
            return False

    assert isinstance(initiative, Ticket)
    return {
        "baxter_checked_out": baxter_chat_scope._checked_out(workspace),
        "planner_workspace": found(
            lambda: initiative_planner_service.planner_workspace(db_session, initiative)
        ),
        "suggestion_runnable": found(
            lambda: suggestion_agent._runnable_workspace(db_session, [workspace.slug])
        ),
        "area_suggest_runnable": found(lambda: area_suggest._runnable_workspace(db_session)),
    }


def test_all_four_predicates_agree_with_the_consumer_on_an_empty_repo_path(
    db_session, only_workspace, stand_in_root
):
    """AC-13's own named case: `repo_path` is the empty string.

    This is the member whose answer is wrong for the operator and pinned to
    today's True by AC-12's `# ceiling:`, so it is the one a centralisation
    could quietly move. The empty string resolves against `settings.repo_root`,
    which `stand_in_root` repoints at a throwaway directory first — resolving
    it against the real checkout is what the AC forbids.

    Weakness this kills: a swap that "fixed" the empty rung while centralising
    it would make Baxter decline to host an initiative chat for `ws` and give
    each of the other three its own "nothing is checked out" error. That is
    sibling lg-carry-product-823's decision, not this ticket's.
    """
    from loregarden.services.workspace_paths import workspace_repo_exists

    workspace = only_workspace("")

    assert workspace_repo_exists(workspace) is True
    assert _four_answers(db_session, workspace) == dict.fromkeys(
        ("baxter_checked_out", "planner_workspace", "suggestion_runnable", "area_suggest_runnable"),
        True,
    )


def test_all_four_predicates_agree_with_the_consumer_on_an_ordinary_root(
    db_session, only_workspace, tmp_path
):
    """The ordinary member: a recorded directory is usable at all four."""
    from loregarden.services.workspace_paths import workspace_repo_exists

    root = tmp_path / "ordinary-checkout"
    root.mkdir()
    workspace = only_workspace(str(root))

    assert workspace_repo_exists(workspace) is True
    assert all(_four_answers(db_session, workspace).values())


def test_all_four_predicates_agree_with_the_consumer_on_a_root_that_is_not_a_directory(
    db_session, only_workspace, tmp_path
):
    """The third member, and the one that proves the predicates still refuse.

    Weakness this kills: `return True`, `or True`, or a dropped check at any of
    the four passes every agreement test that only ever places a usable
    workspace. Only a row that must be refused separates "routed through the
    consumer" from "stopped asking".
    """
    from loregarden.services.workspace_paths import workspace_repo_exists

    workspace = only_workspace(str(tmp_path / "no-such-checkout"))

    assert workspace_repo_exists(workspace) is False
    assert not any(_four_answers(db_session, workspace).values())


def test_a_file_at_the_recorded_root_is_refused_at_all_four(db_session, only_workspace, tmp_path):
    """Weakness this kills: `exists()` reintroduced at any of the four while
    centralising. A regular file at the recorded path reads as usable, and the
    CLI is then started in whatever directory contains it."""
    from loregarden.services.workspace_paths import workspace_repo_exists

    not_a_dir = tmp_path / "a-file"
    not_a_dir.write_text("not a checkout\n", encoding="utf-8")
    workspace = only_workspace(str(not_a_dir))

    assert workspace_repo_exists(workspace) is False
    assert not any(_four_answers(db_session, workspace).values())


def test_baxter_still_refuses_a_workspace_that_is_absent(db_session):
    """`_checked_out` takes `Workspace | None` and must keep its None guard.

    Weakness this kills: rewriting the body as a bare
    `workspace_repo_exists(workspace)` drops `workspace is not None` and raises
    `AttributeError` instead of answering False — on the path that picks a host
    for a global chat thread, where no host is a legitimate outcome.
    """
    from loregarden.services import baxter_chat_scope

    assert baxter_chat_scope._checked_out(None) is False
