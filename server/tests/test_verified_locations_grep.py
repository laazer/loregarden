"""The git seam and the freshness switch: criteria 9, 10 and 11 of VL.

Criterion 10 is the one this module exists for. `\\b` is silently inert under
`git grep -E`: the pattern matches nothing and git exits 1, which is
indistinguishable from "symbol not found". Verified live on this tree at this
commit:

    git grep -c -I -E "^def run_git\\b" -- server   -> no output, exit 1
    git grep -c -I -P "^def run_git\\b" -- server   -> git_subprocess.py:1

So a predicate written with `-E` degrades the whole brief to zero pins while
every "no noise pins" assertion in this suite stays green. The assertion that
catches it has to be POSITIVE, on a symbol known to be present, which is why
`test_the_anchored_predicate_finds_a_known_symbol_in_this_repository` runs
against this repository's own tree rather than a fixture.

R3's exclusions and the one-invocation constraint are about the *invocation*, so
they are asserted on argv through `GitSpy`: a pathspec applied after the fact
still pays to read every documentation hit and still lets one through a
truncated result, and neither is visible in the rendered block.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_enums import Freshness, SymbolKind
from loregarden.models.domain.symbol_map_tables import SymbolMapPartition
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.symbol_map import build_symbol_map, map_status
from sqlmodel import Session, select
from tests.verified_locations_repos import (
    ALPHA,
    CAP_NAMES,
    NOISE_PATHS,
    brief,
    commit_change,
    edit,
    patch_run_git,
)

pytest_plugins = ["tests.verified_locations_repos"]

#: The real `run_git`, captured before any test patches the module attribute
#: that holds it. A fake that re-imported the name would get its own
#: replacement back and recurse.
REAL_RUN_GIT = run_git

#: This repository's own root: `server/tests/` is two levels down.
REPO_ROOT = Path(__file__).resolve().parents[2]
#: A symbol this repository really defines, at a line-anchored `def`. The
#: definition site criterion 10 asserts the predicate finds.
KNOWN_SYMBOL = "run_git"
KNOWN_DEFINITION = "server/loregarden/services/git/git_subprocess.py"


def _definition_line(path: str, name: str) -> int:
    """The 1-indexed line of `def <name>(` in *path*, read from this tree.

    Read rather than written down: a pin asserted against a hard-coded number
    starts failing the day the file is edited, and this file is edited often.
    """
    lines = (REPO_ROOT / path).read_text().splitlines()
    for number, line in enumerate(lines, start=1):
        if line.startswith(f"def {name}("):
            return number
    raise AssertionError(f"{path} no longer defines {name} at the top level")


#: R3's excluded extensions and trees. Each must appear in a pathspec argument
#: of the grep itself.
EXCLUDED_GLOBS = (
    "*.md",
    "*.json",
    "*.yaml",
    "*.yml",
    "*.toml",
    "*.lock",
    "*.cfg",
    "*.ini",
    "*.txt",
)
EXCLUDED_TREES = ("docs/", "agent_context/", "project_board/", "node_modules/", ".lefthook/")

#: R5's outline row. Grep-only mode carries none, and "carries no outline" can
#: only be asserted against the shape an outline has — held to `SymbolKind`'s
#: own values so an excerpt line cannot be mistaken for one.
OUTLINE_ROW = re.compile(
    rf"^[ \t]*\d+ {{2}}({'|'.join(kind.value for kind in SymbolKind)}) {{2}}\S+[ \t]*$",
    re.MULTILINE,
)

#: How the brief may name the map as a source. R2 says both sources are named;
#: it does not say in which words.
MAP_SOURCE = re.compile(r"symbol[ -]?map|definitions_for", re.I)


def _names(freshness: Freshness, block: str) -> bool:
    """Whether *block* names *freshness*, in any reasonable spelling of it."""
    return bool(re.search(freshness.name.replace("_", "[ _-]?"), block, re.I))


def _reports_figure(block: str, figure: int) -> bool:
    """Whether *block* reports *figure* as a count of files, not as a stray digit."""
    near = r"[^\n]{0,40}"
    return bool(
        re.search(rf"\b{figure}\b{near}(file|behind|path)", block, re.I)
        or re.search(rf"(behind|files? behind|by){near}\b{figure}\b", block, re.I)
    )


def _partition(session: Session, workspace: Workspace) -> SymbolMapPartition:
    return session.exec(
        select(SymbolMapPartition).where(SymbolMapPartition.workspace_id == workspace.id)
    ).one()


def _fake_grep(returncode: int, stdout: str = "", stderr: str = ""):
    """A `run_git` whose `grep` answers with *returncode* and nothing else changes."""

    def fake(args, **kwargs):
        if "grep" in list(args)[:2]:
            return subprocess.CompletedProcess(
                args=list(args), returncode=returncode, stdout=stdout, stderr=stderr
            )
        return REAL_RUN_GIT(args, **kwargs)

    return fake


@pytest.fixture(name="mapped")
def mapped_fixture(session, workspace, vl_repo):
    build_symbol_map(session, workspace.id, vl_repo)
    assert map_status(session, workspace.id, vl_repo).freshness is Freshness.MATCHES
    return vl_repo


@pytest.fixture(name="self_workspace")
def self_workspace_fixture(session: Session) -> Workspace:
    """A workspace standing on this repository, with no map partition for it.

    Criterion 10 is about this tree: a fixture repo proves the predicate finds
    what the fixture put there, which a predicate that matches nothing by
    accident can also satisfy once the fixture is written to suit it.
    """
    workspace = Workspace(slug="vl-self", name="vl-self", repo_path=str(REPO_ROOT))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


@pytest.fixture(name="unborn_repo")
def unborn_repo_fixture(tmp_path: Path) -> Path:
    """A git repository with no commit at HEAD (VL risk 7)."""
    root = tmp_path / "unborn"
    root.mkdir()
    REAL_RUN_GIT(["init", "-q", "-b", "main"], cwd=root, check=True, capture_output=True)
    (root / "pkg").mkdir()
    (root / "pkg" / "alpha.py").write_text("def alpha_handler():\n    return 1\n")
    return root


# --------------------------------------------------------------------------
# Criterion 10 — the anchored-definition predicate.
# --------------------------------------------------------------------------


def test_the_anchored_predicate_finds_a_known_symbol_in_this_repository(session, self_workspace):
    """Criterion 10, the positive assertion, on this repository's own tree.

    Every other assertion about pins in this suite is satisfied by a predicate
    that finds nothing. This one is not. It runs in grep-only mode — the
    workspace has no partition for this checkout — so the pin can only have come
    from the anchored predicate.
    """
    body = brief(
        session,
        self_workspace,
        REPO_ROOT,
        description=f"Change `{KNOWN_SYMBOL}`.",
        external_id="vl-self-1",
    )

    expected = _definition_line(KNOWN_DEFINITION, KNOWN_SYMBOL)
    assert f"{KNOWN_DEFINITION}:{expected}" in body, (
        f"the predicate did not pin {KNOWN_SYMBOL} at its own `def` line "
        f"({KNOWN_DEFINITION}:{expected}); a dump of usage hits is not a pin"
    )


def test_the_predicate_is_run_under_perl_regexps_not_posix_ere(
    session, workspace, vl_repo, git_spy
):
    """Criterion 10's mechanism. `-E` plus `\\b` is the defect's exact shape:
    git's POSIX ERE engine has no `\\b`, so the pattern matches nothing and exits
    1, and nothing in the brief can tell that from "symbol not found"."""
    brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    anchored = [call for call in git_spy.greps if any("def" in arg for arg in call.args)]
    assert anchored, "no line-anchored definition grep was run at all"
    for call in anchored:
        assert "-P" in call.args, call.args
    for call in git_spy.greps:
        if "-E" in call.args:
            assert not any("\\b" in arg for arg in call.args), (
                f"`\\b` under -E matches nothing and exits 1: {call.args}"
            )


def test_a_docstring_mention_is_a_usage_and_never_a_definition_pin(session, workspace, vl_repo):
    """Verified live: `git grep -w -F definitions_for` hits the `symbol_map`
    package docstring before the function. A bare text hit is a usage; a pin
    needs a map definition or an anchored hit."""
    edit(
        vl_repo,
        "pkg/mentions.py",
        '"""A module whose docstring says alpha_handler and defines nothing."""\n',
    )

    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert not re.search(r"pkg/mentions\.py:\d+", body), "a docstring line became a pin"


def test_exit_one_reads_as_no_match_and_a_higher_exit_reads_as_a_failure(
    session, workspace, vl_repo, monkeypatch
):
    """Criterion 10's second half. `git grep` exits 1 on no match: that is "not
    found", not a failure. Collapsing the two is the same defect one layer down
    — a tree where every symbol is missing and a git that could not run would
    produce the same brief."""
    patch_run_git(monkeypatch, _fake_grep(1))
    no_match = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    monkeypatch.undo()
    patch_run_git(monkeypatch, _fake_grep(128, stderr="fatal: not a git repository"))
    failed = brief(
        session, workspace, vl_repo, description="Change `alpha_handler`.", external_id="vl-128"
    )

    assert no_match.strip() and failed.strip(), "neither case may return an empty block"
    assert no_match != failed, "no match and failure must be distinguishable in the text"
    assert re.search(r"(fail|error|128)", failed, re.I), failed
    assert "128" not in no_match, "a no-match read as a failure is the collapse this forbids"


# --------------------------------------------------------------------------
# Criterion 11 / R3 — the pathspec, and the cross-check.
# --------------------------------------------------------------------------


def test_documentation_and_configuration_are_excluded_by_pathspec_on_the_grep(
    session, workspace, vl_repo, git_spy
):
    """Criterion 11. A post-filter still pays to read every documentation hit
    and still lets one in through a truncated result, so the exclusion is
    asserted on the invocation."""
    brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert git_spy.greps, "no grep was run"
    for call in git_spy.greps:
        joined = " ".join(call.args)
        for glob in EXCLUDED_GLOBS:
            assert glob in joined, f"{glob} is not excluded by {call.args}"
        for tree in EXCLUDED_TREES:
            assert tree in joined, f"{tree} is not excluded by {call.args}"


def test_no_documentation_or_configuration_hit_reaches_the_block(session, workspace, vl_repo):
    """The behavioural half of criterion 11: fourteen real files in the tree
    name `alpha_handler`, one per extension and tree R3 lists."""
    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert [path for path in NOISE_PATHS if path in body] == []


def test_a_map_definition_the_checkout_does_not_confirm_is_reported_not_pinned(
    session, workspace, mapped
):
    """Criterion 11's first half, in the mode where it can happen: HEAD has not
    moved, so `map_status` is still MATCHES, but the working copy has shifted
    every line of the file the map describes."""
    recorded = (mapped / ALPHA).read_text().splitlines().index("def alpha_handler():") + 1
    edit(mapped, ALPHA, "# shifted\n# shifted\n" + (mapped / ALPHA).read_text())
    assert map_status(session, workspace.id, mapped).freshness is Freshness.MATCHES

    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert f"map says {ALPHA}:{recorded}, not confirmed in the checkout" in body
    assert not OUTLINE_ROW.search(body), "an unconfirmed definition is not a pin, so no outline"


# --------------------------------------------------------------------------
# Criterion 9 / R2 — the freshness switch.
# --------------------------------------------------------------------------


def test_a_matching_map_names_both_sources(session, workspace, mapped):
    """Criterion 9's MATCHES arm: definitions from the map, usages from the live
    grep, and the brief says which came from where."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert MAP_SOURCE.search(body), body
    assert re.search(r"grep", body, re.I), body


@pytest.mark.parametrize("freshness", [Freshness.SHA_MISMATCH, Freshness.NO_PARTITION])
def test_grep_only_mode_names_its_cause_its_lag_and_carries_no_outline(
    session, workspace, vl_repo, freshness
):
    """Criterion 9's grep-only arm. R9: this is a live production branch — the
    render/handoff caller at `cli.py:632` does not refresh the map first — not a
    rare one."""
    if freshness is Freshness.SHA_MISMATCH:
        build_symbol_map(session, workspace.id, vl_repo)
        commit_change(vl_repo, "pkg/newcomer.py", "def newcomer():\n    return 1\n")
    status = map_status(session, workspace.id, vl_repo)
    assert status.freshness is freshness

    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert _names(freshness, body), body
    assert not OUTLINE_ROW.search(body), "grep-only mode has no outline"
    assert _reports_figure(body, status.files_behind), (
        f"files_behind={status.files_behind} is not reported as a count of files"
    )


def test_a_map_a_peer_is_building_falls_back_to_grep_too(session, workspace, mapped):
    """Criterion 9's third grep-only cause. BUILDING is reachable rather than
    vocabulary: `refresh_started_at` is stamped before any row is written."""
    partition = _partition(session, workspace)
    partition.refresh_started_at = utcnow()
    session.add(partition)
    session.commit()
    assert map_status(session, workspace.id, mapped).freshness is Freshness.BUILDING

    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert _names(Freshness.BUILDING, body), body
    assert not OUTLINE_ROW.search(body)


def test_grep_only_still_pins_definitions_from_the_live_tree(session, workspace, vl_repo):
    """Grep-only is not no-pins. Falling back to grep and then finding nothing
    is the degradation criterion 10 exists to catch, in the mode where grep is
    the only source there is."""
    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    expected = (vl_repo / ALPHA).read_text().splitlines().index("def alpha_handler():") + 1
    assert f"{ALPHA}:{expected}" in body, "the definition line itself, not any hit in the file"


# --------------------------------------------------------------------------
# The one-invocation constraint.
# --------------------------------------------------------------------------


def test_the_usage_grep_is_one_invocation_across_every_candidate(
    session, workspace, vl_repo, git_spy
):
    """Verified live: `git grep -n -I -w -F --untracked -e a -e b -- <pathspec>`
    exits 0 with multi-symbol output. One call is the whole economy of this
    feature."""
    named = " ".join(f"`{name}`" for name in CAP_NAMES[:5])
    brief(session, workspace, vl_repo, description=f"Change {named}.")

    batched = [call for call in git_spy.greps if call.args.count("-e") > 1]
    assert len(batched) >= 1, [call.args for call in git_spy.greps]


def test_the_grep_count_does_not_grow_with_the_number_of_candidates(
    session, workspace, vl_repo, git_spy
):
    """The mutation this kills: a grep per candidate name. Every other
    assertion in this suite passes under it — only the cost changes, and cost is
    what the ticket is about."""
    brief(
        session,
        workspace,
        vl_repo,
        description=f"Change `{CAP_NAMES[0]}` and `{CAP_NAMES[1]}`.",
        external_id="vl-two",
    )
    two = len(git_spy.greps)
    git_spy.calls.clear()

    named = " ".join(f"`{name}`" for name in CAP_NAMES[:12])
    brief(session, workspace, vl_repo, description=f"Change {named}.", external_id="vl-twelve")
    twelve = len(git_spy.greps)

    assert twelve == two, f"{two} greps for 2 candidates, {twelve} for 12"


# --------------------------------------------------------------------------
# The never-raises / never-empty-on-failure contract (VL Constraints; criteria
# on sibling lg-code-knowledge-3243).
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "boom",
    [
        OSError("git is not on PATH"),
        subprocess.CalledProcessError(128, ["git", "grep"]),
        subprocess.TimeoutExpired(["git", "grep"], 5),
    ],
    ids=["oserror", "called-process-error", "timeout"],
)
def test_a_failing_git_produces_a_block_that_says_so_rather_than_raising(
    session, workspace, vl_repo, monkeypatch, caplog, boom
):
    """VL Constraints. Returning "" would be indistinguishable from "nothing to
    pin", which is the exact defect sibling lg-code-knowledge-1113 exists to
    forbid, and what `sibling_claims_context` was rewritten to stop doing."""

    def explode(args, **kwargs):
        raise boom

    patch_run_git(monkeypatch, explode)

    with caplog.at_level("WARNING"):
        body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert body.strip(), "a failure must not return an empty block"
    assert re.search(r"(could not|fail|error)", body, re.I), body
    warnings = [record for record in caplog.records if record.levelno >= 30]
    assert warnings, "a failure nobody sees is worse than a crash"
    assert any(record.exc_info for record in warnings), "logged without its traceback"


def test_a_tree_with_no_commit_at_head_still_produces_a_block(session, unborn_repo):
    """VL risk 7. `head_sha` raises `UnbornHeadError` on a checkout with no
    commit; `map_status` is specified never to raise, but the grep seam is new."""
    workspace = Workspace(slug="vl-unborn", name="vl-unborn", repo_path=str(unborn_repo))
    session.add(workspace)
    session.commit()

    body = brief(
        session,
        workspace,
        unborn_repo,
        description="Change `alpha_handler`.",
        external_id="vl-unborn-1",
    )

    assert body.strip()


def test_a_symbol_map_reader_that_raises_does_not_take_the_prompt_with_it(
    session, workspace, mapped, monkeypatch
):
    """The map surface is specified never to raise. The adapter is specified
    never to raise regardless, which is a different promise and is this one."""
    import loregarden.agents.verified_locations_context as adapter
    import loregarden.services.symbol_map as surface

    def explode(*args, **kwargs):
        raise RuntimeError("the partition table is gone")

    readers = ("definitions_for", "outline_for", "map_status", "suggest_names")
    for module in (adapter, surface):
        for name in readers:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, explode)

    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert body.strip()
    assert re.search(r"(could not|fail|error)", body, re.I), body


# --------------------------------------------------------------------------
# The constraints VL states as import rules.
# --------------------------------------------------------------------------


def _package_sources() -> list[Path]:
    import loregarden.services.verified_locations as package

    return sorted(Path(package.__file__).parent.rglob("*.py"))


def test_the_computation_package_does_not_import_the_agents_layer():
    """VL: "New package; nothing in it imports from `loregarden.agents`." The
    adapter depends on the computation, not the other way round."""
    offenders = [
        path.name
        for path in _package_sources()
        if re.search(r"^\s*(from|import)\s+loregarden\.agents", path.read_text(), re.M)
    ]
    assert offenders == []


def test_the_symbol_map_is_read_only_through_its_own_package_surface():
    """VL: the nine-function surface, "nothing deeper". An import of
    `symbol_map.store` or `symbol_map.freshness` reaches past the contract that
    guarantees every read carries its own freshness verdict."""
    offenders = [
        (path.name, reached)
        for path in _package_sources()
        for reached in re.findall(
            r"(?:from|import)\s+loregarden\.services\.symbol_map\.(\w+)", path.read_text()
        )
    ]
    assert offenders == []


def test_git_is_shelled_only_through_run_git():
    """VL: the `py-git-subprocess` gate enforces it; this says so in the suite
    too, because the gate runs on the diff and this runs on the package."""
    offenders = [
        path.name
        for path in _package_sources()
        if re.search(r"^\s*import\s+subprocess", path.read_text(), re.M)
    ]
    assert offenders == []


def test_the_git_seam_imports_the_chokepoint_at_its_migrated_path():
    """VL constraint: the seam shells git ONLY through the chokepoint, and the
    chokepoint is `loregarden.services.git.git_subprocess` — `services/git_*`
    moved into `services/git/` on main (4505cf6db).

    This is a POSITIVE assertion on the import, for the same reason criterion 10
    is positive on a known-present symbol: the seam's import runs at module
    scope, `agents/executors/cli.py` imports it at module scope, and
    `tests/conftest.py` imports the FastAPI app — so a stale module path here is
    not a localized failure. It takes down the app, the CLI, the MCP server and
    the collection of every test in this suite, and nothing in the suite can
    report it, because nothing in the suite runs.

    Asserted on the resolved module object rather than on the source text: a
    seam that re-exported a same-named `run_git` of its own would satisfy a
    grep for the import line while bypassing the `py-git-subprocess`
    chokepoint entirely.
    """
    import importlib

    from loregarden.services.git import git_subprocess as chokepoint

    seam = importlib.import_module("loregarden.services.verified_locations.git_seam")

    assert seam.run_git is chokepoint.run_git, (
        f"the git seam must hold the chokepoint's own run_git; it holds {seam.run_git!r}"
    )
