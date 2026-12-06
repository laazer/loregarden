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
