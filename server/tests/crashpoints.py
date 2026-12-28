"""Crash-point testing: run a real flow, kill it at every step boundary, recover, check.

Why. Measured on main's last 800 commits, 45% of fixes landed within three days
of a feature touching the same files, and most of those broke at a process
boundary (a real git command, a database commit, a restart) that unit tests
stub out. A fix for a persisted bad state then registers an invariant that
finds the state after a person already met it. This module finds the state
first: it drives a flow against a real git repository and the real SQLite file,
stops it dead at the Nth boundary, runs what loregarden itself runs after a
crash, and lets the caller assert what must be true of the end state.

**What a boundary is.** Every step whose effect can outlive the process: a git
command (`git_subprocess._spawn_git`, the one spawn every `run_git` goes
through), a `gh` command (`git_subprocess._spawn_gh`), a database commit
(`Session.commit`), a filesystem move or delete (`os.rename`, `os.replace`,
`shutil.rmtree`), and any remote call a flow's fake declares with
`Tracer.remote`. Each is classified as a read or a write (`_git_boundary`,
`_gh_boundary`; every commit writes). Only writes are crash points: a crash
before a read leaves the same persisted state as a crash before the next write,
since nothing the read learned survives the process. A crash *before* write N
is also a crash *after* write N-1, so "before each write" is every distinct
crash a flow has; the clean run is the case after the last.

**Generated, not listed.** Each flow module pins `WRITE_POINTS`, the names of
the writes its clean run makes, copied from the flow's own output: when a change
adds, drops or reorders a write, the clean-run test fails and prints the new
tuple to paste (`assert_clean_run`). The crash tests are parametrized over
those names, so a step a later change adds becomes a crash point the moment the
pin is refreshed, without anyone describing it. Each crash test also asserts
that its run's writes up to the crash are the pinned prefix, so the flow is
checked deterministic at every point. Names say what they interrupt (`git
push#1`, `commit@merge_queue.transition#3`), so a known defect is pinned to a
name that survives steps moving around it.

**The crash.** `Crash` is a `BaseException`: like SIGKILL it is not absorbed by
the `except Exception` that recovery code is entitled to. A flow that swallows
it anyway (a bare `except:` or `except BaseException`) is itself reported
(`CrashRun.swallowed`), since a kill there would have been the end. After it fires, every later boundary raises it again: a killed process
runs no `finally:` or `__exit__`, so cleanup there must not get to act. Python
file writes other than the moves and deletes above are not boundaries.

Borrowed, and from where:

- SQLite's fault-injection loop (`test/malloc_common.tcl`, `do_faultsim_test`):
  arm the Nth fault, run, and stop counting when a run completes with the fault
  never having fired. Here the clean run gives N up front instead, so the
  points can be parametrized and spread over xdist workers.
- SQLite's crash tests (`test/crash*.test`, `crashsql`): fault the writes,
  then check the property by reopening and running the system's own recovery,
  never by reading the half-written state with knowledge a restarted process
  would not have.
- FoundationDB's simulation testing (`BUGGIFY`): faults come from inside the
  real code paths at their natural seams, and runs are deterministic so a
  failing point reproduces exactly. Here determinism is checked: every crash
  run must make the pinned writes, in order, up to its crash.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Protocol
from unittest import mock

import pytest
import yaml
from loregarden import main
from loregarden.models.domain import (
    DockerLease,
    DockerLeaseStatus,
    InvariantReentry,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services import doctor_landings, orchestration_profile, work_landed
from loregarden.services.capacity.docker_ledger import OCCUPYING, as_utc
from loregarden.services.capacity.docker_reaper import reap_docker_leases
from loregarden.services.git import git_merge_noco, git_subprocess
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import reentries
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, col, select

#: Package prefix a commit's label is read from: the first frame of ours above it.
_OURS = "loregarden."

#: git subcommands whose effect no later step can observe. `merge-tree` and
#: `commit-tree` write objects, but only unreachable ones until a ref names them.
_READ_ONLY_GIT = frozenset(
    {
        "cat-file",
        "check-ignore",
        "commit-tree",
        "diff",
        "diff-index",
        "diff-tree",
        "for-each-ref",
        "log",
        "ls-files",
        "ls-remote",
        "ls-tree",
        "merge-base",
        "merge-tree",
        "name-rev",
        "rev-list",
        "rev-parse",
        "show",
        "show-ref",
        "status",
    }
)
_CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "-l", "--list"})
_REMOTE_READS = frozenset({"", "show", "get-url"})
_GH_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class Crash(BaseException):
    """The process died here. Not an Exception, so no `except Exception` absorbs it."""

    def __init__(self, point: CrashPoint) -> None:
        self.point = point
        super().__init__(f"crashed before {point}")


@dataclass(frozen=True)
class CrashPoint:
    """One boundary in a flow: what it does, and which occurrence of that it is."""

    index: int
    kind: str
    label: str
    occurrence: int
    #: Whether its effect outlives the process. Only these are crashed at.
    writes: bool
    #: Its place among the writing boundaries (1-based); 0 for a read.
    write_index: int

    @property
    def name(self) -> str:
        return f"{self.label}#{self.occurrence}"

    def __str__(self) -> str:
        return f"{self.index}:{self.name}" + ("" if self.writes else " (read)")


@dataclass
class Tracer:
    """Counts boundaries as a flow crosses them; raises `Crash` before write ``crash_at``.

    Only the flow's own thread is traced. A background thread a flow starts
    (`ProgressSync`, say) commits on a wall-clock interval, so both how many of
    its writes land inside a run and where they fall between the flow's own are
    timing, not sequence: tracing them would make the pinned prefix a stopwatch
    reading, and arming a crash on one would raise `Crash` inside that thread
    instead of the flow. They are counted in `offthread` so a run that makes
    them does not look like a run that makes none.
    """

    crash_at: int | None = None
    trace: list[CrashPoint] = field(default_factory=list)
    #: Boundaries crossed off the flow's thread, by label: observed, not traced.
    offthread: Counter[str] = field(default_factory=Counter)
    _owner: int = field(default_factory=threading.get_ident)
    _seen: Counter[str] = field(default_factory=Counter)
    _writes: int = 0

    def hit(self, kind: str, label: str, *, writes: bool) -> None:
        if threading.get_ident() != self._owner:
            self.offthread[label] += 1
            return
        dead = self.fired
        if dead is not None:
            # A killed process runs no `finally:` and no `__exit__`. Python
            # still unwinds through them here, so every boundary they reach is
            # refused too: a cleanup that would have run git or committed must
            # not get to, or the crash is kinder than SIGKILL.
            raise Crash(dead)
        self._seen[label] += 1
        if writes:
            self._writes += 1
        point = CrashPoint(
            index=len(self.trace) + 1,
            kind=kind,
            label=label,
            occurrence=self._seen[label],
            writes=writes,
            write_index=self._writes if writes else 0,
        )
        self.trace.append(point)
        if writes and point.write_index == self.crash_at:
            raise Crash(point)

    def remote(self, label: str, *, writes: bool) -> None:
        """A call a fake makes on a remote's behalf: a boundary like any other."""
        self.hit("remote", label, writes=writes)

    @property
    def writes(self) -> list[CrashPoint]:
        return [point for point in self.trace if point.writes]

    @property
    def fired(self) -> CrashPoint | None:
        writes = self.writes
        if self.crash_at is None or len(writes) < self.crash_at:
            return None
        return writes[self.crash_at - 1]


def _operands(args: Sequence[str]) -> list[str]:
    return [arg for arg in args if not arg.startswith("-")]


def _git_boundary(args: Sequence[str]) -> tuple[str, bool]:
    """A git command's label, and whether it writes."""
    _options, command = git_subprocess._split_global_options(args)  # noqa: SLF001
    head = command[0] if command else "?"
    rest = command[1:]
    if head == "worktree" and rest:
        return f"git worktree {rest[0]}", rest[0] != "list"
    if head == "config":
        return "git config", not (_CONFIG_READS & set(rest) or len(_operands(rest)) == 1)
    if head == "symbolic-ref":
        return "git symbolic-ref", len(_operands(rest)) > 1
    if head == "remote":
        # Bare, `-v`, `show` and `get-url` list; `add`, `remove`, `set-url` and the rest write.
        verb = next(iter(_operands(rest)), "")
        return "git remote", verb not in _REMOTE_READS
    return f"git {head}", head not in _READ_ONLY_GIT


def _gh_boundary(args: Sequence[str]) -> tuple[str, bool]:
    """A gh command's label, and whether it writes: `gh api` reads unless given a method."""
    if not args or args[0] != "api":
        return f"gh {' '.join(args[:2])}", True
    method = "GET"
    for flag, value in zip(args, args[1:]):
        if flag in {"-X", "--method"}:
            method = value.upper()
    return f"gh api {method}", method in _GH_WRITE_METHODS


def _committer() -> str:
    """The first loregarden frame above the commit call, as `module.function`.

    A commit the flow module makes itself (a step it stands in for) is named
    after the flow module's function instead.
    """
    frame = sys._getframe(2)  # noqa: SLF001
    ours = None
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if module.startswith(_OURS) and not module.startswith("loregarden.db."):
            return f"{module.rsplit('.', 1)[-1]}.{frame.f_code.co_name}"
        if ours is None and module.rsplit(".", 1)[-1].startswith("test_"):
            ours = f"{module.rsplit('.', 1)[-1]}.{frame.f_code.co_name}"
        frame = frame.f_back
    return ours or "unknown"


#: Per-process memos of git answers. A restarted process starts without them,
#: and a run that inherits one skips the git command it memoizes, which moves
#: every later crash point: each is keyed by commit ids, which every copy of a
#: template repository shares.
_PROCESS_MEMOS = (
    git_merge_noco._commit_is_ancestor,  # noqa: SLF001
    git_merge_noco._commit_merge_base,  # noqa: SLF001
    work_landed._landing_commit,  # noqa: SLF001
    doctor_landings._added_by,  # noqa: SLF001
)


def forget_process_memos() -> None:
    """Empty what a restart empties, so a run or a recovery starts as a new process would."""
    for memo in _PROCESS_MEMOS:
        memo.cache_clear()


@contextmanager
def boundaries(tracer: Tracer) -> Iterator[Tracer]:
    """Route every git spawn, gh spawn, database commit and directory move through ``tracer``.

    The directory operations are the ones a flow removes or parks a checkout
    with (`os.rename`, `os.replace`, `shutil.rmtree`): a crash between the
    move and the bookkeeping after it is the case a worktree row goes stale in.
    """
    spawn_git = git_subprocess._spawn_git  # noqa: SLF001
    spawn_gh = git_subprocess._spawn_gh  # noqa: SLF001
    commit = OrmSession.commit
    rename, replace, rmtree = os.rename, os.replace, shutil.rmtree

    def traced_rename(src, dst, *args, **kwargs):
        tracer.hit("fs", "fs rename", writes=True)
        return rename(src, dst, *args, **kwargs)

    def traced_replace(src, dst, *args, **kwargs):
        tracer.hit("fs", "fs replace", writes=True)
        return replace(src, dst, *args, **kwargs)

    def traced_rmtree(path, *args, **kwargs):
        tracer.hit("fs", "fs rmtree", writes=True)
        return rmtree(path, *args, **kwargs)

    def traced_git(args, cwd, child_env, **kwargs):
        label, writes = _git_boundary(args)
        tracer.hit("git", label, writes=writes)
        return spawn_git(args, cwd, child_env, **kwargs)

    def traced_gh(args, **kwargs):
        label, writes = _gh_boundary(args)
        tracer.hit("gh", label, writes=writes)
        return spawn_gh(args, **kwargs)

    def traced_commit(self):
        tracer.hit("commit", f"commit@{_committer()}", writes=True)
        return commit(self)

    with (
        mock.patch.object(git_subprocess, "_spawn_git", traced_git),
        mock.patch.object(git_subprocess, "_spawn_gh", traced_gh),
        mock.patch.object(OrmSession, "commit", traced_commit),
        mock.patch.object(os, "rename", traced_rename),
        mock.patch.object(os, "replace", traced_replace),
        mock.patch.object(shutil, "rmtree", traced_rmtree),
    ):
        yield tracer


@dataclass(frozen=True)
class CrashRun:
    """What one armed run did."""

    tracer: Tracer
    #: The crash fired and something caught it: the flow went on past a kill.
    swallowed: bool

    @property
    def point(self) -> CrashPoint | None:
        return self.tracer.fired


def run_crashing(
    flow: Callable[[Tracer], object], session: Session, crash_at: int | None
) -> CrashRun:
    """Run ``flow`` armed to crash before write ``crash_at``; None runs it clean.

    ``session`` is the flow's own. It is rolled back and closed afterwards, as
    the process's death would have done; recovery opens its own.
    """
    tracer = Tracer(crash_at)
    crashed = False
    forget_process_memos()
    with boundaries(tracer):
        try:
            flow(tracer)
        except Crash:
            crashed = True
        finally:
            session.rollback()
            session.close()
    return CrashRun(tracer, swallowed=tracer.fired is not None and not crashed)


def expect_known_defect(
    request: pytest.FixtureRequest, point: CrashPoint, known: dict[str, str]
) -> None:
    """Mark this case xfail(strict) when ``point`` is a known defect's crash point.

    ``known`` maps a crash point's name to the open ticket's reason. Applied at
    run time because the name comes from the run itself; pytest honors an xfail
    added in the call phase when setup saw none.
    """
    reason = known.get(point.name)
    if reason is not None:
        request.node.add_marker(pytest.mark.xfail(strict=True, reason=reason))


def defect_violations(session: Session) -> list[str]:
    """Every DEFECT invariant's re-entries, detected only: nothing is repaired.

    A crash that leaves a state a DEFECT invariant says no writer can produce
    has found a writer that invariant's `prevented_by` test does not cover.
    """
    found: list[str] = []
    for invariant in INVARIANTS:
        if invariant.reentry is not InvariantReentry.DEFECT:
            continue
        for violation in reentries(invariant, list(invariant.detect(session))):
            found.append(f"{invariant.name}: {violation.subject_id}: {violation.detail[:200]}")
    session.rollback()
    return found


def refs(repo: Path) -> dict[str, str]:
    """Every ref in ``repo`` and what it points at, read with plain git (not a boundary)."""
    listed = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname) %(objectname)"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(line.split(" ", 1) for line in listed.splitlines() if line)


def live_leases(session: Session) -> list[str]:
    """Capacity leases still waiting or held: after recovery, a dead process's are not."""
    rows = session.exec(
        select(DockerLease).where(
            col(DockerLease.status).in_([DockerLeaseStatus.WAITING, DockerLeaseStatus.HELD])
        )
    ).all()
    return [f"{lease.holder_label} ({lease.status.value})" for lease in rows]


def linked_worktrees(repo: Path) -> list[str]:
    """Every worktree git has registered in ``repo`` besides ``repo`` itself."""
    listed = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    paths = [line.split(" ", 1)[1] for line in listed.splitlines() if line.startswith("worktree ")]
    return [path for path in paths if Path(path).resolve() != repo.resolve()]


def describe(points: Sequence[CrashPoint]) -> str:
    return "\n".join(map(str, points))


def describe_offthread(tracer: Tracer) -> str:
    """The boundaries the run crossed off the flow's thread, if any."""
    if not tracer.offthread:
        return ""
    made = ", ".join(f"{label}x{count}" for label, count in sorted(tracer.offthread.items()))
    return f"\noff the flow's thread (not traced): {made}"


class Scenario(Protocol):
    """One flow in one fresh world: what a flow module gives the generic tests below."""

    def run(self, crash_at: int | None) -> CrashRun:
        """The flow, armed to crash before write ``crash_at`` (`run_crashing`)."""
        ...

    def recover(self) -> None:
        """What loregarden runs after the crash, in fresh sessions."""
        ...

    def check(self, where: object) -> None:
        """Assert the end-state properties; ``where`` names the crash point."""
        ...

    def snapshot(self) -> object:
        """Everything recovery could move, comparable with ==."""
        ...


def assert_recovers(scenario: Scenario, where: object) -> None:
    """Recover and check; then recover again, which must change nothing."""
    scenario.recover()
    scenario.check(where)
    before = scenario.snapshot()
    scenario.recover()
    after = scenario.snapshot()
    assert after == before, (
        f"{where}: a second recovery changed the end state\nbefore: {before}\nafter:  {after}"
    )


def assert_clean_run(scenario: Scenario, pinned: Sequence[str], flow: str) -> None:
    """The clean run makes exactly the writes its module pins, then recovers.

    The pin is the flow's own output: a step a change adds or removes fails here
    with the new list to paste, so no write goes uncrashed and no parametrized
    case names a write the flow no longer makes.
    """
    run = scenario.run(None)
    made = [point.name for point in run.tracer.writes]
    assert made == list(pinned), (
        f"the {flow} flow's writes changed; set its WRITE_POINTS to\n"
        + "(\n"
        + "".join(f"    {name!r},\n" for name in made)
        + ")\n"
        + f"full trace:\n{describe(run.tracer.trace)}"
        + describe_offthread(run.tracer)
    )
    assert_recovers(scenario, "after the last write")


def assert_crash_recovers(
    scenario: Scenario,
    pinned: Sequence[str],
    name: str,
    request: pytest.FixtureRequest,
    known: dict[str, str],
) -> None:
    """Crash before the pinned write ``name``; the crash must propagate and recovery hold.

    The writes the armed run made up to the crash must be the pin's prefix: a
    run that reached a different write by the same index is a flow whose trace
    depends on what ran before it in this process, and its crash points mean
    nothing until that is fixed.
    """
    crash_at = list(pinned).index(name) + 1
    run = scenario.run(crash_at)
    made = [point.name for point in run.tracer.writes]
    assert made == list(pinned[:crash_at]), (
        f"crashing before {name}: this run's writes were not the pinned prefix:\n"
        + "\n".join(
            difflib.unified_diff(list(pinned[:crash_at]), made, "pinned", "this run", lineterm="")
        )
        + describe_offthread(run.tracer)
    )
    point = run.point
    assert point is not None and point.name == name, f"{name}: the crash never fired"
    expect_known_defect(request, point, known)
    assert not run.swallowed, f"{point}: the crash was caught and the flow went on"
    assert_recovers(scenario, point)


def add_workspace(session: Session, slug: str, repo: Path) -> Workspace:
    """A workspace as production has one: with a workflow template.

    Recovery's invariant pass files a bug for a DEFECT re-entry, and that needs
    the workspace's template; without one the pass raises and the finding is
    lost, which would hide exactly what a crash point found.
    """
    template = WorkflowTemplate(
        slug=f"{slug}-flow",
        name=slug,
        version=1,
        stages_json=json.dumps(
            [
                {"key": "implement", "name": "Implement", "agent_id": "implementer", "order": 1},
                {"key": "done", "name": "Done", "agent_id": "", "order": 2, "terminal": True},
            ]
        ),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=slug, name=slug, repo_path=str(repo), workflow_template_id=template.id
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def arm_land_verification(
    monkeypatch: pytest.MonkeyPatch, root: Path, slugs: Sequence[str], suite: str
) -> None:
    """Give each workspace a profile whose `land_verify_commands` is ``suite``.

    The profile, not a ticket override: `land_verification_ran` judges a
    workspace by its profile, and a workspace verifying nothing is a violation.
    """
    profiles = root / "orchestration"
    profiles.mkdir(exist_ok=True)
    for slug in slugs:
        (profiles / f"{slug}.yaml").write_text(
            yaml.safe_dump({"slug": slug, "git": {"land_verify_commands": [suite]}})
        )
    monkeypatch.setattr(orchestration_profile, "orchestration_dir", lambda: profiles)


def boot_recovery(engine) -> None:
    """What a restarted server runs before it serves, from a fresh process's state."""
    forget_process_memos()
    with Session(engine) as session:
        main._recover_previous_boot(session)  # noqa: SLF001


def reaper_pass_after_expiry(engine) -> None:
    """The periodic capacity reaper, run once every lease still occupying has expired.

    A dead holder's lease is reclaimed by its TTL, by design (`docker_reaper`):
    the reaper will not take a live pid's word for dead, and the harness's
    "dead" process is this live one. So the pass is dated past the last expiry,
    standing in for the minutes a restarted server would wait.
    """
    with Session(engine) as session:
        expiries = [
            as_utc(lease.expires_at)
            for lease in session.exec(
                select(DockerLease).where(col(DockerLease.status).in_(OCCUPYING))
            )
            if lease.expires_at is not None
        ]
        if expiries:
            reap_docker_leases(session, now=max(expiries) + timedelta(seconds=1))
