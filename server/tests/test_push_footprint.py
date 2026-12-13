"""A workspace's pre-push commands reserve the footprint recorded for each one.

Read at push time: the CLI asks the database every run, so resizing a command
is a row change and never a reinstall of the workspace's hooks.
"""

from __future__ import annotations

import argparse
import json

import pytest
from loregarden.cli import capacity as capacity_cli
from loregarden.cli.errors import UsageError
from loregarden.mcp.operation_tools import execute_operation_tool
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import DEFAULT_PUSH_COMMAND, DockerFootprint
from loregarden.services.capacity.capacity_environment import INSTRUMENT_ENV, INSTRUMENT_SELECT_ENV
from loregarden.services.operations.spec import Caller, Transport
from loregarden.services.push_footprint import (
    FALLBACK_FOOTPRINT,
    FootprintSpec,
    PushFootprintError,
    list_push_footprints,
    resolve_push_footprint,
    set_push_footprint,
)
from loregarden.testing.factories import make_workspace
from sqlmodel import Session

SLUG = "blobert"


def push_footprints_tool(session: Session, arguments: dict) -> str:
    return execute_operation_tool(
        session, McpTool.PUSH_FOOTPRINTS.value, arguments, Caller(Transport.MCP)
    )


def set_push_footprint_tool(session: Session, arguments: dict) -> str:
    return execute_operation_tool(
        session, McpTool.SET_PUSH_FOOTPRINT.value, arguments, Caller(Transport.MCP)
    )


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session):
    return make_workspace(db_session, slug=SLUG)


def test_a_command_reserves_its_own_row_then_the_default_then_the_fallback(
    db_session: Session, workspace
) -> None:
    del workspace
    fallback = resolve_push_footprint(db_session, SLUG, "godot-tests")
    assert fallback.footprint is FALLBACK_FOOTPRINT
    assert "loregarden_set_push_footprint" in fallback.source

    set_push_footprint(
        db_session, SLUG, FootprintSpec(DEFAULT_PUSH_COMMAND, DockerFootprint.SERVICE)
    )
    default = resolve_push_footprint(db_session, SLUG, "godot-tests")
    assert (default.footprint, default.source) == (DockerFootprint.SERVICE, f"{SLUG} default")

    set_push_footprint(db_session, SLUG, FootprintSpec("godot-tests", DockerFootprint.LIGHT))
    own = resolve_push_footprint(db_session, SLUG, "godot-tests")
    assert (own.footprint, own.source) == (DockerFootprint.LIGHT, f"{SLUG}/godot-tests")
    # Another command still takes the default.
    assert resolve_push_footprint(db_session, SLUG, "py-tests").footprint is DockerFootprint.SERVICE


def test_an_instrumented_pass_has_its_own_footprint_and_says_what_it_buys(
    db_session: Session, workspace
) -> None:
    """One instrumented command in a repo is a second footprint, not a bigger repo number."""
    del workspace
    set_push_footprint(db_session, SLUG, FootprintSpec(DEFAULT_PUSH_COMMAND, DockerFootprint.LIGHT))
    set_push_footprint(
        db_session,
        SLUG,
        FootprintSpec(
            "py-tests",
            DockerFootprint.CUSTOM,
            cpus=6.0,
            memory_mb=12288,
            instrument="--cov",
            instrument_for="changed lines of asset_generation/python, gated by diff-cover",
            instrument_select="tests/api tests/core",
        ),
    )
    covered = resolve_push_footprint(db_session, SLUG, "py-tests")
    assert (covered.cpus, covered.memory_mb, covered.instrument) == (6.0, 12288, "--cov")
    assert covered.instrument_select == "tests/api tests/core"
    assert (
        resolve_push_footprint(db_session, SLUG, "py-tests-ci").footprint is DockerFootprint.LIGHT
    )


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (FootprintSpec("", DockerFootprint.LIGHT), "name the lefthook command"),
        (FootprintSpec("x", DockerFootprint.CUSTOM, cpus=2.0), "both cpus and memory_mb"),
        (FootprintSpec("x", DockerFootprint.HEAVY, cpus=2.0), "for a custom footprint"),
        (FootprintSpec("x", DockerFootprint.NONE), "not a size a push can hold"),
        (
            FootprintSpec("x", DockerFootprint.LIGHT, instrument="--cov"),
            "missing instrument_for, instrument_select",
        ),
        (
            FootprintSpec("x", DockerFootprint.LIGHT, instrument="--cov", instrument_for="why"),
            "missing instrument_select",
        ),
        (
            FootprintSpec("x", DockerFootprint.LIGHT, instrument_select="tests/api"),
            "missing instrument, instrument_for",
        ),
        *[
            (
                FootprintSpec(
                    "x",
                    DockerFootprint.LIGHT,
                    instrument="--cov",
                    instrument_for="why",
                    instrument_select=select,
                ),
                "must be relative",
            )
            for select in ("/abs/tests", "tests/../src", "tests/a;rm", "$(x)", "-k foo", "!../x")
        ],
    ],
)
def test_a_footprint_that_does_not_say_enough_is_refused(
    db_session: Session, workspace, spec: FootprintSpec, message: str
) -> None:
    del workspace
    with pytest.raises(PushFootprintError, match=message):
        set_push_footprint(db_session, SLUG, spec)


def test_an_unknown_workspace_is_refused(db_session: Session) -> None:
    with pytest.raises(PushFootprintError, match="no workspace"):
        resolve_push_footprint(db_session, "nope", "x")


def test_setting_a_command_twice_replaces_it(db_session: Session, workspace) -> None:
    del workspace
    set_push_footprint(db_session, SLUG, FootprintSpec("x", DockerFootprint.LIGHT))
    set_push_footprint(db_session, SLUG, FootprintSpec("x", DockerFootprint.STACK))
    rows = json.loads(push_footprints_tool(db_session, {"workspace_slug": SLUG}))["footprints"]
    assert [(row["command"], row["footprint"]) for row in rows] == [("x", "stack")]


def _args(**overrides) -> argparse.Namespace:
    fields = {
        "push_command": "py-tests",
        "workspace": SLUG,
        "footprint": None,
        "cpus": 0.0,
        "memory_mb": 0,
    }
    return argparse.Namespace(**{**fields, **overrides})


def test_the_cli_reads_the_footprint_on_every_run_so_a_change_needs_no_reinstall(
    db_session: Session, workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    del workspace
    set_push_footprint(db_session, SLUG, FootprintSpec("py-tests", DockerFootprint.LIGHT))
    assert capacity_cli._size(_args()) == (DockerFootprint.LIGHT, 0.0, 0, {})

    reply = json.loads(
        set_push_footprint_tool(
            db_session, {"workspace_slug": SLUG, "command": "py-tests", "footprint": "heavy"}
        )
    )
    assert reply["footprint"]["footprint"] == "heavy"
    assert capacity_cli._size(_args()) == (DockerFootprint.HEAVY, 0.0, 0, {})
    assert f"footprint heavy from {SLUG}/py-tests" in capsys.readouterr().err


def test_the_cli_refuses_a_push_command_for_an_unknown_workspace(
    db_session: Session, workspace
) -> None:
    del db_session, workspace
    with pytest.raises(UsageError, match="no workspace"):
        capacity_cli._size(_args(workspace="nope"))


def test_the_set_tool_refuses_a_footprint_that_does_not_say_enough(
    db_session: Session, workspace
) -> None:
    del workspace
    with pytest.raises(PushFootprintError, match="both cpus and memory_mb"):
        set_push_footprint_tool(
            db_session, {"workspace_slug": SLUG, "command": "x", "footprint": "custom"}
        )
    cleared = json.loads(
        set_push_footprint_tool(db_session, {"workspace_slug": SLUG, "command": "x", "clear": True})
    )
    assert cleared == {"cleared": False, "command": "x"}


def _instrumented(select: str) -> FootprintSpec:
    return FootprintSpec(
        "py-tests",
        DockerFootprint.HEAVY,
        instrument="--cov",
        instrument_for="changed lines under diff-cover",
        instrument_select=select,
    )


def test_the_held_command_is_told_its_instrument_and_the_tests_it_runs_over(
    db_session: Session, workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    """Changing which tests carry the instrument is a row update the runner reads."""
    del workspace
    set_push_footprint(db_session, SLUG, _instrumented("tests/api  tests/core"))
    *_, env = capacity_cli._size(_args())
    assert env == {INSTRUMENT_ENV: "--cov", INSTRUMENT_SELECT_ENV: "tests/api tests/core"}
    assert "over tests/api tests/core" in capsys.readouterr().err

    set_push_footprint(db_session, SLUG, _instrumented("tests/materials"))
    *_, env = capacity_cli._size(_args())
    assert env[INSTRUMENT_SELECT_ENV] == "tests/materials"


def test_a_row_from_before_selections_is_reported_and_exports_nothing(
    db_session: Session, workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    del workspace
    set_push_footprint(db_session, SLUG, FootprintSpec("py-tests", DockerFootprint.HEAVY))
    row = list_push_footprints(db_session, SLUG)[0]
    row.instrument, row.instrument_for = "--cov", "recorded before selections existed"
    db_session.add(row)
    db_session.commit()

    *_, env = capacity_cli._size(_args())
    assert env == {}
    assert "no instrument_select recorded" in capsys.readouterr().err


def test_a_command_without_an_instrument_is_told_nothing(db_session: Session, workspace) -> None:
    del workspace
    set_push_footprint(db_session, SLUG, FootprintSpec("py-tests", DockerFootprint.LIGHT))
    *_, env = capacity_cli._size(_args())
    assert INSTRUMENT_ENV not in env and INSTRUMENT_SELECT_ENV not in env


def test_the_set_tool_records_and_lists_the_selection(db_session: Session, workspace) -> None:
    del workspace
    set_push_footprint_tool(
        db_session,
        {
            "workspace_slug": SLUG,
            "command": "py-tests",
            "footprint": "heavy",
            "instrument": "--cov",
            "instrument_for": "changed lines under diff-cover",
            "instrument_select": "tests/api",
        },
    )
    rows = json.loads(push_footprints_tool(db_session, {"workspace_slug": SLUG}))["footprints"]
    assert rows[0]["instrument_select"] == "tests/api"


def test_a_selection_can_exclude_paths_from_what_it_includes(
    db_session: Session, workspace
) -> None:
    del workspace
    set_push_footprint(
        db_session, SLUG, _instrumented("tests !tests/creature_definition/test_x.py")
    )
    *_, env = capacity_cli._size(_args())
    assert env[INSTRUMENT_SELECT_ENV] == "tests !tests/creature_definition/test_x.py"


def test_a_selection_that_only_excludes_is_refused(db_session: Session, workspace) -> None:
    del workspace
    with pytest.raises(PushFootprintError, match="includes none"):
        set_push_footprint(db_session, SLUG, _instrumented("!tests/slow"))
