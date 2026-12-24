"""The terminal instance template, and the page that serves `mcp call`'s states.

`lg-carry-product-825`'s surface is a process's stdout and stderr: one JSON
document, or one bare refusal with exit 2. A visual review lane can only record
what it drove through an instance template, and loregarden declared only `server`
and `client` — both web panes — so the lane had no record shape it could honestly
write and the ticket stalled twice on exactly that. A person's answer was to
declare a terminal template, which is `.loregarden/instances.yaml` plus
`scripts/cli_terminal_surface.py`.

What is pinned here is what a later edit could quietly break while the page still
looked fine: that the file parses and still names the template the lane's record
cites, that every scenario goes through `mcp call`, that the write scenario
persists nothing where the guard does not refuse it, and that each checkout choice
is entered in the way that makes its predicate true. The HTML itself is not
asserted — a capture is what judges that, which is the whole point of the lane.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from lore_eden.instances import load_template_file
from loregarden.db.shared_database_guard import CODE_ROOT
from loregarden.mcp.tool_ids import READ_ONLY_MCP_TOOLS, McpTool
from loregarden.services.tickets.ticket_template_file import TEMPLATE_FILE

#: The name the visual lane's record cites as `loregarden/cli-terminal`. Changing
#: it orphans every record that named the old one, so it is spelled out here.
TEMPLATE_NAME = "cli-terminal"

SCRIPT = CODE_ROOT / "scripts" / "cli_terminal_surface.py"


def _surface():
    """The script, imported by path: `scripts/` is not an importable package."""
    spec = importlib.util.spec_from_file_location("cli_terminal_surface", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before it is executed: `dataclasses` resolves a deferred
    # annotation through `sys.modules[cls.__module__]`, and a module absent from
    # there fails on `Scenario` rather than on anything this file asserts.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def surface():
    return _surface()


def test_the_workspace_declares_the_terminal_template() -> None:
    """The file parses, and it declares the name a lane's record can cite.

    Not "a template exists": the record stores `loregarden/cli-terminal` as a
    string, and `resolves_for_workspace` compares it to the file's own names, so
    a rename here silently turns every past record into one naming a template
    that does not resolve — the exact hold this template was declared to clear.
    """
    specs = load_template_file(CODE_ROOT / TEMPLATE_FILE)
    by_name = {spec.name: spec for spec in specs}
    assert TEMPLATE_NAME in by_name, f"{TEMPLATE_FILE} no longer declares {TEMPLATE_NAME!r}"
    spec = by_name[TEMPLATE_NAME]
    assert spec.command[0] == "python3"
    assert SCRIPT.name in " ".join(spec.command), "the template must launch the script it ships"
    assert "{port}" in spec.command, "the launcher picks the port; a fixed one collides"
    # Readiness must not pay a scenario's 2.6-11s wait, nor run a command.
    assert spec.health_path == "/health"


def test_the_template_file_is_tracked(surface) -> None:
    """A template nobody committed resolves on one machine and nowhere else.

    `.loregarden/*` is gitignored for local state, so the declaration only
    reaches the lane through the negation beside it.
    """
    ignore = (CODE_ROOT / ".gitignore").read_text()
    assert f"!{TEMPLATE_FILE.as_posix()}" in ignore


def test_every_scenario_goes_through_mcp_call(surface) -> None:
    """`mcp call` and nothing else, naming a tool this build actually has.

    The guard lives in `_run_tool`, which only `mcp call` reaches, so a scenario
    reaching any other subcommand would picture a surface the ticket's criteria
    say nothing about.
    """
    assert surface.SCENARIOS, "a surface with no scenario captures nothing"
    for scenario in surface.SCENARIOS:
        assert scenario.args[:2] == ["mcp", "call"], scenario.name
        tool = McpTool.try_parse(scenario.args[2])
        assert tool is not None, f"{scenario.name} names {scenario.args[2]!r}, not a tool"


def test_the_write_scenario_is_a_write_that_persists_nothing(surface) -> None:
    """The refusal scenario must be safe to open from a checkout that is NOT refused.

    It has to be a write, or the guard never looks at it; and wherever the guard
    lets it through it must fail inside the tool instead of writing a real row,
    or this page would be a button that edits the live database.
    """
    write = next(s for s in surface.SCENARIOS if s.name == "refused-write")
    tool = McpTool.try_parse(write.args[2])
    assert tool not in READ_ONLY_MCP_TOOLS, "a read-only tool is never refused, so it shows nothing"
    run_ids = [arg for arg in write.args if arg.startswith("run_id=")]
    assert run_ids == ["run_id=run_000000"], (
        "the scenario's safety rests on a run id nothing resolves; a real one would make this "
        "page write a claim row every time it is captured"
    )


def test_a_worktree_is_entered_through_its_own_cli(surface, tmp_path: Path) -> None:
    """`this` and `primary` run the checkout's own wrapper, from that checkout."""
    argv, cwd, env = surface._invocation("this", tmp_path, surface.SCENARIOS[0])
    assert argv[0] == str(tmp_path / surface.CLI)
    assert cwd == tmp_path
    assert "VIRTUAL_ENV" not in env, (
        "the launcher runs with the dev server's venv active and `uv run` warns about it; that "
        "warning is this harness's noise on a captured stderr, not the surface's"
    )


def test_the_mirror_is_entered_as_a_module_with_its_own_package_first(
    surface, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mirror has no environment of its own, and must not inherit the repo root.

    `scripts/loregarden-cli.sh` exports `LOREGARDEN_REPO_ROOT=<primary>` from every
    checkout, so an inherited value would point the mirror's config at a tree that
    is not its own and predicate (b) would compare against the wrong database.
    Installing an environment for it is the 67-package wait this ticket removes.
    """
    monkeypatch.setitem(os.environ, "LOREGARDEN_REPO_ROOT", str(tmp_path / "somewhere-else"))
    argv, cwd, env = surface._invocation("mirror", tmp_path, surface.SCENARIOS[0])
    assert argv[1:3] == ["-m", "loregarden.cli.main"]
    assert cwd == tmp_path / "server"
    assert env["PYTHONPATH"] == str(tmp_path / "server")
    assert "LOREGARDEN_REPO_ROOT" not in env


def test_the_mirror_is_its_own_primary_checkout(
    surface, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Built, the mirror answers the predicate the refusal turns on.

    A linked worktree can never be its own primary checkout, and the primary
    checkout runs whatever main ships, so before this guard lands there is no
    checkout on the machine where "the code root IS the primary checkout" is true
    of the code under review. The mirror is the one place it is — and if that
    stops holding, the lane captures a page that cannot show the refusal.
    """
    worktree = tmp_path / "worktree"
    for relative in surface.MIRRORED:
        (worktree / relative).mkdir(parents=True, exist_ok=True)
    (worktree / "server" / "loregarden" / "__init__.py").write_text("")
    # Built under the test's own path, not the shared one a launched instance is
    # serving from: this test deletes and recreates whatever it is pointed at.
    monkeypatch.setattr(surface, "MIRROR", tmp_path / "mirror")
    built = surface._mirror(worktree)
    assert built is not None, "the mirror could not be built"
    assert surface._primary_checkout(built) == built.resolve(), (
        "the mirror is not its own primary checkout, so the refusal scenario cannot fire in it"
    )


def test_a_checkout_that_cannot_be_resolved_is_not_guessed(surface, tmp_path: Path) -> None:
    """No git, no answer — and no fallback to the launching worktree.

    A refusal captured from the wrong checkout is the one wrong thing this page
    could show, because it would read as proof of a guard that never ran.
    """
    assert surface._primary_checkout(tmp_path) is None
