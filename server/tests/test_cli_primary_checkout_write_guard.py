"""Reading from any checkout, and refusing a write from the primary one.

`mcp call` already lets a read-only tool past `shared_database_guard`
(`_is_read_only` -> `open_db_for_read`), so reads work from every checkout
today. The other half was missing: nothing versioned in this repository
refused a *write* from the primary checkout, so that refusal lived only in an
operator's unversioned global PreToolUse hook, which is blind to read-vs-write
and therefore denied the reads too. That is the friction lg-carry-product-825
exists to remove — a planning session had to build a worktree to read a ticket.

The predicate these tests pin is an AND of two resolved-path facts, and the
guard is a leaf: no session, no engine, no migration ledger. Both halves matter
and neither alone refuses, so most of this module is the matrix that separates
them — in particular `<primary>/data/cli-main-build`, the detached worktree the
refusal itself sends the operator to, which a containment predicate would call
"the primary" and refuse, leaving the message with no remedy that works.

Modelled on `test_cli_stale_write_guard.py`: the guard function is called
directly with patched topology, and the `_run_tool` ordering and the
`cli/main.py` exit contract are exercised separately.

Symbols this module expects the implementation to provide (none exist yet, so
the module fails to import until it does):

* `cli.mcp_tools.PrimaryCheckoutWriteError`, subclassing `cli.errors.UsageError`
* `cli.mcp_tools.refuse_primary_checkout_write(name)`
* `cli.mcp_tools.CODE_ROOT` and `cli.mcp_tools.primary_checkout`, imported from
  `db.shared_database_guard` so the predicate's two inputs are patchable here
* `db.shared_database_guard.CODE_ROOT`
* `config.DEFAULT_DATABASE_URL`, the single default-database-url constant
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

import pytest
from loregarden.cli import main as cli_main
from loregarden.cli import mcp_tools
from loregarden.cli.errors import EXIT_USAGE, UsageError
from loregarden.cli.mcp_tools import (  # type: ignore[attr-defined]
    PrimaryCheckoutWriteError,
    _is_read_only,
    _tool_def,
    refuse_primary_checkout_write,
)
from loregarden.config import DEFAULT_DATABASE_URL, Settings  # type: ignore[attr-defined]
from loregarden.db import migrations as db_migrations
from loregarden.db import shared_database_guard
from loregarden.mcp.tool_ids import READ_ONLY_MCP_TOOLS, McpTool
from loregarden.services.path_resolve import resolve_sqlite_path
from tests.repo_paths import OWN_CHECKOUT_ROOT

WRITE = McpTool.UPDATE_TICKET
READ = McpTool.GET_TICKET

#: What `refuse_stale_write` would say if it were ever consulted for these
#: writes. Every ordering test leaves the database "ahead" so that a guard
#: placed *after* the stale check would visibly take the main-build path.
AHEAD = ["0096_agent_run_token_usage", "0097_later_still"]

#: The read-only list as it stands. R1 says it is neither widened nor narrowed:
#: widening it is new write surface reachable from the primary checkout, and
#: narrowing it takes a read away from the planning session this ticket is for.
FROZEN_READ_ONLY_TOOLS = frozenset(
    {
        "loregarden_branch_moves",
        "loregarden_disk_usage",
        "loregarden_docker_capacity_status",
        "loregarden_doctor",
        "loregarden_fallback_chain",
        "loregarden_get_initiative_plan",
        "loregarden_get_ticket",
        "loregarden_get_ticket_by_external",
        "loregarden_instance_status",
        "loregarden_intervention_metric",
        "loregarden_list_artifacts",
        "loregarden_list_instances",
        "loregarden_list_operator_questions",
        "loregarden_list_tickets",
        "loregarden_list_ui_actions",
        "loregarden_memory_status",
        "loregarden_merge_queue_status",
        "loregarden_push_footprints",
        "loregarden_read_artifact",
        "loregarden_search_memory",
    }
)


# --------------------------------------------------------------------------
# Topology
# --------------------------------------------------------------------------


@pytest.fixture
def primary(tmp_path: Path) -> Path:
    """A stand-in primary checkout, resolved, with its `data/` present."""
    root = (tmp_path / "primary").resolve()
    (root / "data").mkdir(parents=True)
    return root


def live_database(primary_root: Path) -> Path:
    """The live control-plane database, derived the way the guard must derive it.

    Through `config`'s own default database url, never a second
    `data/loregarden.db` literal — a literal here would agree with a literal
    there right up until one of them changed.
    """
    return resolve_sqlite_path(DEFAULT_DATABASE_URL, primary_root).resolve()


@contextmanager
def checkout(code_root: Path, *, primary_root: Path, database: Path) -> Iterator[MagicMock]:
    """Run the guard as if this build's code sat in `code_root`.

    Yields the `primary_checkout` mock so a test can assert the topology
    question was asked, or was not.
    """
    with (
        patch.object(mcp_tools, "CODE_ROOT", code_root),
        patch.object(mcp_tools, "primary_checkout", return_value=primary_root) as topology,
        patch.object(mcp_tools, "resolved_database_path", return_value=database),
    ):
        yield topology


def expected_refusal(tool: str, primary_root: Path) -> str:
    """The refusal, copy verbatim from the acceptance criterion.

    `<that worktree>` ships as that literal placeholder: the guard runs in the
    primary checkout and cannot know which worktree the caller came from, and
    `LOREGARDEN_CALLER_REPO_ROOT` is empty on an ordinary invocation. `<primary>`
    and the `data/cli-main-build` path are resolved absolute paths.
    """
    return (
        f"Refusing to run {tool}: this is the primary checkout ({primary_root}), and the "
        "target is its live control-plane database. The primary checkout is routinely "
        "parked on another session's branch, so a write from here comes from a build that "
        "is not what main ships — 38 tickets were once created that way, each carrying "
        "ticket_number = 0, which broke id resolution for all of them. Three ways to make "
        f"this write: the run's attached MCP server (`mcp__loregarden__{tool}`; under "
        f"Codex, the `loregarden` server's `{tool}`); the worktree this work is being done "
        f"in (`<that worktree>/scripts/loregarden-cli.sh mcp call {tool} …`); or main's own "
        f"build at `{primary_root}/data/cli-main-build/scripts/loregarden-cli.sh mcp call "
        f"{tool} …`. Reads are not refused here: every read-only tool works from this "
        "checkout."
    )


def words(text: str) -> str:
    """Collapse whitespace, so source line wrapping is not part of the contract."""
    return " ".join(text.split())


# --------------------------------------------------------------------------
# R1 — reads work from every checkout
# --------------------------------------------------------------------------


def test_a_read_from_the_primary_checkout_is_not_refused(primary: Path) -> None:
    """R1. And the topology question is not even asked: a read cannot be wrong
    here whatever the answer, so the guard must not be able to fail a read by
    failing to resolve the repository."""
    with checkout(primary, primary_root=primary, database=live_database(primary)) as topology:
        refuse_primary_checkout_write(READ)
    topology.assert_not_called()


@pytest.mark.parametrize("tool", sorted(FROZEN_READ_ONLY_TOOLS))
def test_every_read_only_tool_is_allowed_from_the_primary_checkout(
    tool: str, primary: Path
) -> None:
    """R1 — "every tool in READ_ONLY_MCP_TOOLS", not a representative one. A
    guard that special-cased `get_ticket` would pass the test above."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        refuse_primary_checkout_write(tool)


@pytest.mark.parametrize("tool", sorted(FROZEN_READ_ONLY_TOOLS))
def test_every_read_only_tool_is_allowed_from_a_linked_worktree(
    tool: str, primary: Path, tmp_path: Path
) -> None:
    """R1 — "from the primary checkout AND from any linked worktree"."""
    worktree = (tmp_path / "worktree").resolve()
    worktree.mkdir()
    with checkout(worktree, primary_root=primary, database=live_database(primary)):
        refuse_primary_checkout_write(tool)


def test_the_read_only_list_is_neither_widened_nor_narrowed() -> None:
    """R1. Widening it is new write surface reachable from the primary checkout;
    narrowing it takes away a read this ticket exists to make available. Either
    is an easy way to make the tests above pass for the wrong reason."""
    assert {tool.value for tool in READ_ONLY_MCP_TOOLS} == set(FROZEN_READ_ONLY_TOOLS)


def test_a_read_still_opens_the_database_read_only_and_reaches_the_tool(primary: Path) -> None:
    """R1 end to end through `_run_tool`: a read from the primary checkout takes
    `open_db_for_read` (which migrates nothing), is not refused, and executes."""
    session = MagicMock()
    with (
        checkout(primary, primary_root=primary, database=live_database(primary)),
        patch.object(mcp_tools.db_session, "open_db_for_read") as read_open,
        patch.object(mcp_tools.db_session, "init_db") as write_open,
        patch.object(mcp_tools, "Session") as session_factory,
        patch.object(mcp_tools, "orchestration_scheduler"),
        patch.object(mcp_tools, "execute_tool", return_value="{}") as execute,
    ):
        session_factory.return_value.__enter__.return_value = session
        result = mcp_tools._run_tool(READ, {}, orchestrated=False, run_id="", allow_stale=False)
    assert result == "{}"
    read_open.assert_called_once()
    write_open.assert_not_called()
    assert execute.call_args.args[1] == READ


# --------------------------------------------------------------------------
# R2 — the refusal, and its exact predicate
# --------------------------------------------------------------------------


def test_a_write_from_the_primary_checkout_is_refused_with_the_verbatim_copy(
    primary: Path,
) -> None:
    """R2 and the error-state copy criterion, asserted as equality rather than
    as substrings: every remedy, the 38-tickets sentence that says why, and the
    closing "reads are not refused here" are each load-bearing, and a substring
    assertion over two of them passes a message missing the third."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError) as excinfo:
            refuse_primary_checkout_write(WRITE)
    assert words(str(excinfo.value)) == words(expected_refusal(WRITE, primary))


def test_the_refusal_names_all_three_remedies(primary: Path) -> None:
    """R2. Which remedy is reachable depends on the caller — a chat turn has no
    attached MCP server, a pipeline agent has one, an operator at a terminal has
    a worktree — so a message that named only one would read as "no way out" to
    whoever lacks it. Spelled out separately from the equality test above so a
    later edit to the copy cannot quietly drop one of the three."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError) as excinfo:
            refuse_primary_checkout_write(WRITE)
    message = words(str(excinfo.value))
    assert f"mcp__loregarden__{WRITE}" in message
    assert f"<that worktree>/scripts/loregarden-cli.sh mcp call {WRITE}" in message
    assert f"{primary}/data/cli-main-build/scripts/loregarden-cli.sh mcp call {WRITE}" in message


def test_a_write_from_a_linked_worktree_is_not_refused_by_this_guard(
    primary: Path, tmp_path: Path
) -> None:
    """R2 predicate (a). `scripts/loregarden-cli.sh` exports
    `LOREGARDEN_REPO_ROOT=<primary>` from every checkout, so a predicate keyed on
    `settings.repo_root` refuses every worktree's writes while its reads still
    pass — the exact inversion of this ticket. Keyed on the code root, a
    worktree is not the primary."""
    worktree = (tmp_path / "worktree").resolve()
    worktree.mkdir()
    with checkout(worktree, primary_root=primary, database=live_database(primary)):
        refuse_primary_checkout_write(WRITE)


def test_the_predicate_ignores_settings_repo_root(primary: Path, tmp_path: Path) -> None:
    """R2 — "`settings.repo_root` is not in the predicate". Point it somewhere
    else entirely: the refusal must be unchanged, because the code root and the
    target are what decide."""
    elsewhere = (tmp_path / "elsewhere").resolve()
    elsewhere.mkdir()
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with patch.object(mcp_tools.settings, "repo_root", elsewhere):
            with pytest.raises(PrimaryCheckoutWriteError) as excinfo:
                refuse_primary_checkout_write(WRITE)
    assert words(str(excinfo.value)) == words(expected_refusal(WRITE, primary))


def test_a_write_from_mains_own_build_under_the_primary_is_not_refused(primary: Path) -> None:
    """R2 predicate (a), the case the whole design turns on: `data/cli-main-build`
    is a detached worktree nested UNDER the primary, pinned to origin/main, and it
    is where the refusal sends the operator. A containment predicate
    (`is_relative_to`) calls it the primary and refuses it, leaving the message
    recommending a command the same guard rejects."""
    main_build = (primary / "data" / "cli-main-build").resolve()
    main_build.mkdir(parents=True)
    with checkout(main_build, primary_root=primary, database=live_database(primary)):
        refuse_primary_checkout_write(WRITE)


def test_an_unresolved_spelling_of_the_primary_is_still_the_primary(primary: Path) -> None:
    """R2 — "`CODE_ROOT.resolve() == primary_checkout(CODE_ROOT).resolve()`".
    Dropping either `.resolve()` passes every other test in this module, because
    every other path here is already resolved. This one is not."""
    unresolved = primary / "data" / ".." / "data" / ".."
    with checkout(unresolved, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError):
            refuse_primary_checkout_write(WRITE)


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("data/sandbox/loregarden.db", id="task-sandbox-copy"),
        pytest.param("data/snapshots/2026-12-13/loregarden.db", id="snapshot"),
        pytest.param("data/instances/inst_1/loregarden.db", id="launched-instance"),
        pytest.param("data/loregarden.db.test", id="test-database"),
    ],
)
def test_a_write_to_a_copy_from_the_primary_checkout_is_not_refused(
    relative: str, primary: Path
) -> None:
    """R2 predicate (b). The refusal is about the *live* database, not about the
    primary checkout as a place to work: `task sandbox`, a snapshot, a launched
    instance's database and a test database are all legitimate write targets
    from here, and refusing them would stop ordinary development."""
    with checkout(primary, primary_root=primary, database=(primary / relative).resolve()):
        refuse_primary_checkout_write(WRITE)


def test_a_database_with_the_live_name_under_another_root_is_not_the_live_one(
    primary: Path, tmp_path: Path
) -> None:
    """R2 predicate (b). A predicate that compared file names, or the tail of the
    path, would call a worktree's own `data/loregarden.db` live. It is the
    branch's copy; writing it is safe."""
    other = (tmp_path / "worktree").resolve()
    with checkout(primary, primary_root=primary, database=live_database(other)):
        refuse_primary_checkout_write(WRITE)


def test_the_live_database_is_derived_from_the_primary_not_from_the_code_root(
    primary: Path, tmp_path: Path
) -> None:
    """R2 predicate (b) — "derived from the primary checkout". Main's build has
    a `data/loregarden.db` of its own, a different file from the primary's;
    neither is refused to it, because predicate (a) has already let it through.

    Honest about what this does NOT pin: where predicate (b) is actually reached
    the code root and the primary are equal, so deriving the live path from
    either names the same file and no test can tell them apart. "Derived from
    the primary" is held by `test_the_default_database_url_is_one_constant…`
    and the source census, not by behaviour."""
    main_build = (primary / "data" / "cli-main-build").resolve()
    main_build.mkdir(parents=True)
    with checkout(main_build, primary_root=primary, database=live_database(main_build)):
        refuse_primary_checkout_write(WRITE)
    with checkout(main_build, primary_root=primary, database=live_database(primary)):
        refuse_primary_checkout_write(WRITE)


@pytest.mark.parametrize(
    ("primary_code_root", "live_target", "refused"),
    [
        pytest.param(True, True, True, id="both-halves-true"),
        pytest.param(True, False, False, id="primary-checkout-alone"),
        pytest.param(False, True, False, id="live-database-alone"),
        pytest.param(False, False, False, id="neither"),
    ],
)
def test_neither_condition_alone_refuses(
    primary_code_root: bool,
    live_target: bool,
    refused: bool,
    primary: Path,
    tmp_path: Path,
) -> None:
    """R2 — "Neither condition alone refuses". The whole matrix in one place,
    because an `or` where the spec says `and` passes the two true-true and
    false-false tests above on its own."""
    worktree = (tmp_path / "worktree").resolve()
    worktree.mkdir()
    code_root = primary if primary_code_root else worktree
    database = live_database(primary) if live_target else (primary / "data" / "copy.db").resolve()
    with checkout(code_root, primary_root=primary, database=database):
        if refused:
            with pytest.raises(PrimaryCheckoutWriteError):
                refuse_primary_checkout_write(WRITE)
        else:
            refuse_primary_checkout_write(WRITE)


def test_an_unrecognised_tool_name_counts_as_a_write(primary: Path) -> None:
    """Absence of evidence is not read-only. `_is_read_only` fails closed and the
    guard must inherit that, or a tool added without a `tool_ids` entry becomes a
    write the primary checkout may make."""
    assert _is_read_only("loregarden_not_a_real_tool") is False
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError):
            refuse_primary_checkout_write("loregarden_not_a_real_tool")


def test_the_refusal_is_unconditional_on_worktree_topology(primary: Path) -> None:
    """R2 — a repository whose only working tree is the primary has its `mcp call`
    writes refused too. `shared_database_guard._shared_from_worktree` returns
    False there, which is why this guard cannot be built on top of it: the two
    predicates are mirror images, not the same question."""
    with patch.object(shared_database_guard, "main_working_tree", return_value=primary):
        assert shared_database_guard._shared_from_worktree(live_database(primary), primary) is False
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError):
            refuse_primary_checkout_write(WRITE)


def test_an_unreadable_topology_is_not_a_permission(primary: Path) -> None:
    """`primary_checkout` raises rather than returning None when it cannot tell
    which repository a checkout belongs to. The guard must let that out: catching
    it and returning turns "I cannot tell" into "go ahead", which is the one
    failure mode that leaves no trace at all."""
    unreadable = shared_database_guard.UnshippedMigrationError("cannot tell")
    with (
        patch.object(mcp_tools, "CODE_ROOT", primary),
        patch.object(mcp_tools, "primary_checkout", side_effect=unreadable),
        patch.object(mcp_tools, "resolved_database_path", return_value=live_database(primary)),
    ):
        with pytest.raises(shared_database_guard.UnshippedMigrationError):
            refuse_primary_checkout_write(WRITE)


def test_an_unreadable_topology_does_not_refuse_a_write_to_a_copy(primary: Path) -> None:
    """R2 predicate (b). The predicate is an AND, so a target that is not the
    live database makes it false whatever the topology answer is — and
    `task sandbox` copies, snapshots, launched instances and test databases are
    named in the criterion as targets that are *not* refused.

    The guard asks the topology question first, unconditionally, so a checkout
    git cannot answer for — a linked worktree whose admin directory under
    `.git/worktrees/` has been pruned, which `git rev-parse --git-common-dir`
    exits 128 for — has every `mcp call` write refused, including writes to its
    own sandbox copy, with a migration-flavoured `UnshippedMigrationError` at
    `EXIT_ERROR` rather than the refusal this ticket defines. Before this guard
    existed the same write went through: `assert_may_change_shared_schema`
    short-circuits on "no missing tables, no pending migrations" and never asks
    git at all.

    Deciding (b) first — pure resolved-path arithmetic, no subprocess — fixes it
    and keeps `test_an_unreadable_topology_is_not_a_permission` true, because
    that test targets the live database, where (b) holds and the question is
    still asked.
    """
    sandbox = (primary / "data" / "sandbox" / "loregarden.db").resolve()
    with (
        patch.object(mcp_tools, "CODE_ROOT", primary),
        patch.object(
            mcp_tools,
            "primary_checkout",
            side_effect=shared_database_guard.UnshippedMigrationError("cannot tell"),
        ),
        patch.object(mcp_tools, "resolved_database_path", return_value=sandbox),
    ):
        refuse_primary_checkout_write(WRITE)


@pytest.mark.parametrize(
    "alias",
    [
        pytest.param("case", id="case-variant-directory"),
        pytest.param("hardlink", id="hardlinked-name"),
    ],
)
def test_another_name_for_the_live_database_is_still_the_live_database(
    alias: str, primary: Path
) -> None:
    """R2 predicate (b), asked as identity rather than as a string.

    `resolved_database_path()` is whatever `LOREGARDEN_DATABASE_URL` says, and
    the guard compares its *resolved string* to the live path's. `Path.resolve()`
    normalizes symlinks, `..` and relative segments but does NOT fold case, and
    APFS — the filesystem this control plane develops and runs on — does: so
    `<primary>/DATA/loregarden.db` and `<primary>/data/loregarden.db` are one
    file with one inode whose resolved strings differ, and the string comparison
    answers "not the live database" for a write that lands in it. A hardlinked
    name is the same hole without the filesystem's help.

    `services.path_resolve.collides` is this exact comparison, already written
    once in the module `mcp_tools` already imports, for the same reason: a
    one-character case typo in `--into` deleted the live database outright.
    Comparing `(st_dev, st_ino)` is one condition instead of an enumeration of
    the ways two names reach one file.
    """
    live = live_database(primary)
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_bytes(b"SQLite format 3\x00")
    if alias == "case":
        target = (primary / "DATA" / "loregarden.db").resolve()
        if not target.exists():
            pytest.skip("case-insensitive filesystem required for this spelling")
    else:
        target = (primary / "data" / "control-plane.db").resolve()
        target.hardlink_to(live)
    assert target != live, "the alias must be a different spelling, or it proves nothing"
    assert target.stat().st_ino == live.stat().st_ino, "the alias must be the same file"
    with checkout(primary, primary_root=primary, database=target):
        with pytest.raises(PrimaryCheckoutWriteError):
            refuse_primary_checkout_write(WRITE)


def test_the_guard_reads_no_database(primary: Path) -> None:
    """The guard is a leaf: a resolved Path and a git topology question. It is
    reached from `_run_tool` for every write, and a database read there would
    make the refusal depend on the thing it is refusing to touch."""
    with (
        checkout(primary, primary_root=primary, database=live_database(primary)),
        patch.object(mcp_tools, "unknown_migration_ids") as ledger,
        patch.object(mcp_tools.db_session, "init_db") as init,
    ):
        with pytest.raises(PrimaryCheckoutWriteError):
            refuse_primary_checkout_write(WRITE)
    ledger.assert_not_called()
    init.assert_not_called()


# --------------------------------------------------------------------------
# Unwaivable, and raised before anything else acts on the write
# --------------------------------------------------------------------------


@contextmanager
def run_tool_harness() -> Iterator[dict[str, MagicMock]]:
    """`_run_tool` with the database left deliberately ahead of this build.

    Everything a write would otherwise reach is patched and asserted against:
    the stale guard's remedy (`run_on_main_build`) and the tool itself
    (`execute_tool`) must both be untouched.
    """
    with (
        patch.object(mcp_tools.db_session, "init_db") as init,
        patch.object(mcp_tools, "unknown_migration_ids", return_value=AHEAD),
        patch.object(mcp_tools, "run_on_main_build", return_value="{}") as main_build,
        patch.object(mcp_tools, "execute_tool", return_value="{}") as execute,
        patch.object(mcp_tools, "orchestration_scheduler"),
        patch.object(mcp_tools, "Session"),
    ):
        yield {"init_db": init, "run_on_main_build": main_build, "execute_tool": execute}


@pytest.mark.parametrize("orchestrated", [False, True])
@pytest.mark.parametrize("allow_stale", [False, True])
def test_no_flag_waives_the_refusal_and_every_caller_gets_the_same_words(
    orchestrated: bool, allow_stale: bool, primary: Path
) -> None:
    """R2 — "`--allow-stale` does not apply and no new flag, environment variable
    or `--force` permits it; an orchestrated and an unorchestrated caller get the
    same refusal". `refuse_stale_write` takes both of those arguments and varies
    its message on them, so copying its signature here is the natural mistake."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with run_tool_harness():
            with pytest.raises(PrimaryCheckoutWriteError) as excinfo:
                mcp_tools._run_tool(
                    WRITE,
                    {"ticket_id": "lg-carry-product-825"},
                    orchestrated=orchestrated,
                    run_id="",
                    allow_stale=allow_stale,
                )
    assert words(str(excinfo.value)) == words(expected_refusal(WRITE, primary))


def test_the_refusal_precedes_the_stale_guard_and_mains_build(primary: Path) -> None:
    """R2 ordering. With the database ahead, a guard placed *after*
    `refuse_stale_write` never raises at all: the stale guard catches the write
    first and `run_on_main_build` quietly performs it, so the refusal that says
    "this will not write from here" would be a message about a write that
    succeeded."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with run_tool_harness() as patched:
            with pytest.raises(PrimaryCheckoutWriteError):
                mcp_tools._run_tool(WRITE, {}, orchestrated=False, run_id="", allow_stale=False)
    patched["run_on_main_build"].assert_not_called()
    patched["execute_tool"].assert_not_called()


def test_a_refused_write_is_not_a_stale_build_error(primary: Path) -> None:
    """Sibling of the ordering test, from the type side: `_run_tool` catches
    `StaleBuildError` and hands the call to main's build, so a refusal that
    subclassed it would be swallowed by that `except` and never surface."""
    assert not issubclass(PrimaryCheckoutWriteError, mcp_tools.StaleBuildError)


# --------------------------------------------------------------------------
# The process contract: bare stderr, exit 2, nothing on stdout
# --------------------------------------------------------------------------


def test_the_error_is_a_usage_error() -> None:
    """Error-state properties — carried by a new exception subclassing
    `cli.errors.UsageError`, so `cli/main.py`'s existing branch handles it with
    no new exit-code handling."""
    assert issubclass(PrimaryCheckoutWriteError, UsageError)


def test_the_cli_exits_two_with_the_refusal_bare_on_stderr(
    primary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Error-state properties — exit 2 (`EXIT_USAGE`), bare on stderr, nothing on
    stdout. An empty read result also exits 0 with JSON on stdout, so exit code
    is the only thing that separates "nothing matched" from "refused"; a refusal
    printed to stdout, or exiting 0, makes a pipeline agent report a write it
    never made."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with run_tool_harness():
            code = cli_main.main(
                ["mcp", "call", "loregarden_update_ticket", "ticket_id=lg-carry-product-825"]
            )
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert captured.out == ""
    assert words(captured.err) == words(expected_refusal(WRITE, primary))
    assert "PrimaryCheckoutWriteError" not in captured.err


def test_the_refusal_offers_no_retry_of_the_same_command(primary: Path) -> None:
    """`retry_offered` is FALSE: the identical command will always be refused, so
    the message must not invite one. `refuse_stale_write`'s copy ends in exactly
    such an invitation, which is what makes this worth pinning."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with pytest.raises(PrimaryCheckoutWriteError) as excinfo:
            refuse_primary_checkout_write(WRITE)
    message = words(str(excinfo.value)).lower()
    assert "retry" not in message
    assert "try again" not in message
    assert "--allow-stale" not in message
    assert "--force" not in message


# --------------------------------------------------------------------------
# The tool name the refusal spells
# --------------------------------------------------------------------------


def test_the_cli_resolves_an_unprefixed_spelling_to_the_canonical_name() -> None:
    """The premise of the next test: `_tool_def` accepts `get_ticket`, and what
    `_run_tool` receives is the canonical prefixed name."""
    assert _tool_def("get_ticket")["name"] == "loregarden_get_ticket"
    assert _tool_def("update_ticket")["name"] == "loregarden_update_ticket"


def test_the_refusal_spells_the_mcp_tool_name_claude_code_actually_exposes(
    primary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lookup is the friction this ticket exists to remove, so a remedy
    naming a tool that does not exist is worse than no remedy. Typed
    unprefixed, the refusal must still say `mcp__loregarden__loregarden_update_ticket`
    — never `mcp__loregarden__update_ticket`, which Claude Code does not expose."""
    with checkout(primary, primary_root=primary, database=live_database(primary)):
        with run_tool_harness():
            code = cli_main.main(["mcp", "call", "update_ticket", "ticket_id=lg-carry-product-825"])
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "mcp__loregarden__loregarden_update_ticket" in words(captured.err)
    assert "mcp__loregarden__update_ticket" not in words(captured.err)
    assert words(captured.err) == words(expected_refusal(WRITE, primary))


# --------------------------------------------------------------------------
# Placement and single derivation — censuses over the real source
# --------------------------------------------------------------------------


def _calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)  # py-org: allow-isinstance - ast node walking
        and getattr(node.func, "id", getattr(node.func, "attr", None)) == name
    ]


def test_run_tool_is_the_only_cli_path_that_executes_a_tool() -> None:
    """R2 placement. The guard lives in `_run_tool`, so "every write from the
    primary checkout is refused" holds only while `_run_tool` is the one CLI
    dispatch. A second dispatch added later would skip the guard silently; it
    fails here instead. (`mcp serve` and the HTTP route reach `execute_tool`
    without passing through `cli/`, and are sibling lg-carry-product-824's scope.)"""
    cli_dir = OWN_CHECKOUT_ROOT / "server" / "loregarden" / "cli"
    sites: list[str] = []
    for path in sorted(cli_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(  # py-org: allow-isinstance - ast node walking
                function, _FUNCTION_NODES
            ):
                continue
            if _calls_named(function, "execute_tool"):
                sites.append(f"{path.relative_to(cli_dir)}::{function.name}")
    assert sites == ["mcp_tools.py::_run_tool"]


def test_the_guard_is_called_from_run_tool() -> None:
    """The companion to the census above: one call site, and it is the one."""
    source = (OWN_CHECKOUT_ROOT / "server" / "loregarden" / "cli" / "mcp_tools.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    callers = [
        function.name
        for function in ast.walk(tree)
        if isinstance(  # py-org: allow-isinstance - ast node walking
            function, _FUNCTION_NODES
        )
        and _calls_named(function, "refuse_primary_checkout_write")
    ]
    assert callers == ["_run_tool"]


def test_the_code_root_is_named_once_and_exported_from_the_shared_guard() -> None:
    """R2 single derivation. Three derivations of "the checkout this build's code
    sits in" existed (`db/migrations._CODE_ROOT`, `config._find_repo_root`, and
    the guard's own parameter). A fourth, or a surviving private one, is how two
    answers to one question drift apart."""
    guard_module_file = Path(shared_database_guard.__file__).resolve()
    assert shared_database_guard.CODE_ROOT == guard_module_file.parents[3]
    assert not hasattr(db_migrations, "_CODE_ROOT")
    assert mcp_tools.CODE_ROOT is shared_database_guard.CODE_ROOT


def test_no_second_code_root_derivation_under_db() -> None:
    """The same rule as source rather than as behaviour: `parents[3]` from a
    module's own `__file__` is the derivation, and it belongs in exactly one
    file. Deleting `_CODE_ROOT` and writing the same expression inline somewhere
    else passes the test above."""
    db_dir = OWN_CHECKOUT_ROOT / "server" / "loregarden" / "db"
    pattern = re.compile(r"Path\(__file__\)\.resolve\(\)\.parents\[3\]")
    derivations = sorted(
        path.name
        for path in db_dir.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    )
    assert derivations == ["shared_database_guard.py"]


def test_the_default_database_url_is_one_constant_the_setting_defaults_to() -> None:
    """R2 single derivation, the other half. A second `data/loregarden.db`
    literal in the guard agrees with config's until one of them changes, after
    which the guard stops recognising the live database and silently permits
    every write from the primary checkout — a failure with no symptom."""
    assert Settings.model_fields["database_url"].default == DEFAULT_DATABASE_URL
    config_source = (OWN_CHECKOUT_ROOT / "server" / "loregarden" / "config.py").read_text(
        encoding="utf-8"
    )
    assert config_source.count("data/loregarden.db") == 1


def test_the_guard_does_not_respell_the_live_database_path() -> None:
    """Same rule, at the guard. The point of the constant is that the guard
    reads it."""
    source = (OWN_CHECKOUT_ROOT / "server" / "loregarden" / "cli" / "mcp_tools.py").read_text(
        encoding="utf-8"
    )
    assert "data/loregarden.db" not in source
    assert "DEFAULT_DATABASE_URL" in source


# --------------------------------------------------------------------------
# R1 — the docs that offer the CLI say so
# --------------------------------------------------------------------------

#: Every in-repo occurrence R1 enumerates, matched by the line's own text so the
#: test survives the files being edited above it.
CLI_OFFERINGS = {
    "CLAUDE.md": ["loregarden-cli.sh mcp call <tool> key=value"],
    "AGENTS.md": [
        "loregarden-cli.sh mcp call loregarden_check_organization",
        "loregarden-cli.sh mcp call loregarden_append_learning",
    ],
    "agent_context/agents/common_assets/loregarden_mcp_v1.md": [
        "loregarden-cli.sh mcp call <tool> key=value"
    ],
}

#: How far from the offering the statement may sit and still be read as part of
#: it. AGENTS.md's two offerings are twelve lines apart, so one statement
#: between them reaches both.
STATEMENT_WINDOW = 15


#: What the statement has to say, whatever words it says it in. R1 fixes the
#: content, not the phrasing: reads work from any checkout, a write from the
#: primary one is refused, and the refusal names three commands.
STATEMENT_MARKERS = (r"any checkout", r"refus", r"three")

#: How many consecutive lines the statement may span. Enough for a wrapped
#: sentence, not enough to swallow the paragraph it sits in.
STATEMENT_LINES = 4


def _bare(line: str) -> str:
    """One markdown or shell-comment line as plain words."""
    return words(re.sub(r"^[\s#*>-]+", "", line).replace("`", "").replace("**", ""))


def _statement(lines: list[str], around: list[int]) -> str:
    """The statement carrying "any checkout", near one of the CLI offerings.

    Grown a line at a time from the one naming checkouts until it has said
    everything R1 asks of it, so a statement wrapped over two lines in one file
    and written on one line in another reads as the same statement — which is
    what "the same statement" has to mean across a bullet list, a prose
    paragraph and a comment inside a fenced command index.
    """
    for index, line in enumerate(lines):
        if not re.search(STATEMENT_MARKERS[0], line, re.I):
            continue
        if all(abs(index - site) > STATEMENT_WINDOW for site in around):
            continue
        text = ""
        for extra in range(STATEMENT_LINES):
            following = lines[index + extra] if index + extra < len(lines) else ""
            if extra and not following.strip():
                break
            text = _bare(f"{text} {following}")
            if all(re.search(marker, text, re.I) for marker in STATEMENT_MARKERS):
                break
        return text
    return ""


@pytest.mark.parametrize("doc", sorted(CLI_OFFERINGS))
def test_each_doc_offering_the_cli_states_what_reads_and_writes_do(doc: str) -> None:
    """R1 — the docs that offer the CLI say so. Today CLAUDE.md:52 and
    `loregarden_mcp_v1.md:64` offer `mcp call <tool>` as the fallback for *any*
    tool, which is the sentence that sent a planning session to build a worktree;
    the refusal is useless to an agent that was told the opposite before it ran."""
    path = OWN_CHECKOUT_ROOT / doc
    lines = path.read_text(encoding="utf-8").splitlines()
    sites = [
        index
        for index, line in enumerate(lines)
        if any(fragment in line for fragment in CLI_OFFERINGS[doc])
    ]
    assert len(sites) == len(CLI_OFFERINGS[doc]), f"{doc}: offerings moved or changed"
    statement = _statement(lines, sites)
    assert statement, f"{doc}: no statement about reads from any checkout near its `mcp call`"
    assert re.search(r"refus", statement, re.I), statement
    assert re.search(r"three", statement, re.I), statement


def test_the_three_docs_carry_the_same_statement() -> None:
    """R1 — "carries the same statement". Three wordings of one rule is how an
    agent reading one of them learns something the others contradict; this is the
    same single-derivation rule the code half of this ticket is about."""
    statements = {}
    for doc, fragments in CLI_OFFERINGS.items():
        lines = (OWN_CHECKOUT_ROOT / doc).read_text(encoding="utf-8").splitlines()
        sites = [
            index
            for index, line in enumerate(lines)
            if any(fragment in line for fragment in fragments)
        ]
        statements[doc] = _statement(lines, sites)
    assert len(set(statements.values())) == 1, statements
