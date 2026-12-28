"""Repositories, fixtures and call helpers for the verified-locations suite.

Holds no tests. Every repository a verified-locations test uses is built here,
in a fixture, never in a test body — the symbol-map suite's own rule
(`symbol_map_repos.py`), for the same reason: a broken setup inside a test body
fails in the call phase and is indistinguishable from a healthy failure.

The tree is shaped so that each of requirement VL's rejection rules has a file
only a *failed* rejection could pin. `pkg/stopwords.py`, `pkg/mcp_names.py`,
`pkg/tiny.py` and `pkg/prior_only.py` hold real, resolvable definitions and are
named by no other path in the tree: if any of their paths reaches the brief, the
rule that was supposed to drop its candidate did not run. Asserting the absence
of a token would not do this — the token appears in prose all over a ticket.
"""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

# `verified_locations_context` is the adapter under test, imported at module
# scope on purpose: until the implementer writes it, every module that reads
# this one fails to collect, and that is the honest state of the suite.
from loregarden.agents.verified_locations_context import (
    HEADING,
    build_verified_locations_context,
)
from loregarden.models.domain import AgentRun, Ticket, Workspace
from loregarden.services.git.git_subprocess import run_git
from loregarden.testing.factories import make_ticket
from sqlmodel import Session
from tests.repo_templates import from_template

__all__ = [
    "ALPHA",
    "ASSIGNED",
    "ASSIGNED_SYMBOL",
    "BETA",
    "BETA_TEST_FILE",
    "CAP_NAMES",
    "DOC_NOISE",
    "FILL_WIDTH",
    "GAMMA",
    "HEADING",
    "LINE_CHARS",
    "OUTLINE_FILE",
    "OUTLINE_SYMBOLS",
    "PRIOR_ART_HEADING",
    "REJECTED_PATHS",
    "SUBSTRING_PATH",
    "SUBSTRING_SYMBOL",
    "TEST_BODY_TOKEN",
    "TEST_FILES",
    "WIDE_SYMBOL_COUNT",
    "GitSpy",
    "brief",
    "build_verified_locations_context",
    "patch_run_git",
    "token_chars",
]


# --------------------------------------------------------------------------
# Repository scaffolding. Used only by fixtures.
# --------------------------------------------------------------------------


def _git(root: Path, *args: str, check: bool = True):
    return run_git(list(args), cwd=root, check=check, capture_output=True, text=True)


def _init(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Fixture")
    _git(root, "config", "user.email", "fixture@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    return root


def _write(root: Path, rel: str, body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD").stdout.strip()


#: Every filler line is padded to exactly this width, so a count of a file's
#: own token in the brief converts to the characters that file's excerpt spent.
#: Without a fixed width there is no way to attribute a budget to a file from
#: outside the implementation, and R6's two caps are per-file and total.
FILL_WIDTH = 60
#: Filler width plus the newline: what one line costs in a rendered excerpt.
LINE_CHARS = FILL_WIDTH + 1

ALPHA = "pkg/alpha.py"
#: A module-level assignment: the symbol map records it (`SymbolKind.CONSTANT`,
#: `python_ast._constant_name`) and R2's anchored predicate — `def`/`class` only
#: — cannot. The one shape that tells "definitions came from the map" apart from
#: "definitions came from grep" in MATCHES mode.
ASSIGNED = "pkg/assigned.py"
ASSIGNED_SYMBOL = "assigned_handler"
#: A longer identifier that CONTAINS a candidate. `-F` without `-w` matches it,
#: and then the brief pins a file the ticket never named.
SUBSTRING_PATH = "pkg/alpha_v2.py"
SUBSTRING_SYMBOL = "alpha_handler_v2"
BETA = "pkg/beta.py"
GAMMA = "pkg/gamma.py"
#: The documentation hit R3 excludes by pathspec. It names `alpha_handler` and
#: is the only `.md` in the tree that does.
DOC_NOISE = "docs/alpha_notes.md"
OUTLINE_FILE = "pkg/wide.py"
#: More than R5's cap of 40, so the cut has something to report.
WIDE_SYMBOL_COUNT = 45
OUTLINE_SYMBOLS = tuple(f"wide_{n:02d}" for n in range(WIDE_SYMBOL_COUNT))

#: Appears inside every fixture test file and nowhere else. R4 says test files
#: are listed by name only and spend none of the excerpt budget, so this token
#: reaching the brief means a test file's *contents* were excerpted.
TEST_BODY_TOKEN = "TESTBODYONLY"
TEST_FILES = (
    "server/tests/test_alpha_one.py",
    "server/tests/test_alpha_two.py",
    "server/tests/alpha_three_test.py",
    "web/__tests__/alpha.test.ts",
    "web/__tests__/alpha.spec.tsx",
    "server/tests/test_alpha_six.py",
)
#: `beta_handler`'s own test file, and nothing else's. R4 lists test files per
#: pinned SYMBOL; a brief that pools every hit and prints the same list under
#: every symbol passes any assertion made about one symbol alone.
BETA_TEST_FILE = "server/tests/test_beta_only.py"

#: One path per rejection rule in R1. None of these is named anywhere else in
#: the tree, so its presence in a brief identifies which rule failed.
REJECTED_PATHS = {
    "loregarden_ prefix": "pkg/mcp_names.py",
    "stopword set": "pkg/stopwords.py",
    "under three characters": "pkg/tiny.py",
    "prior-art section cut": "pkg/prior_only.py",
    "path basename": "pkg/dup_stem.py",
}

#: The auto-generated section R1 cuts, verbatim from the spec.
PRIOR_ART_HEADING = "## Prior art — moved to a document"

#: Fifteen resolvable names against R1's cap of twelve, one file each so the
#: surviving candidates can be counted by the paths they pin.
CAP_NAMES = tuple(f"cap_symbol_{n:02d}" for n in range(15))


def _filler(token: str, count: int, start: int = 0) -> list[str]:
    return [f"# {token} {i:04d}".ljust(FILL_WIDTH) for i in range(start, start + count)]


def _windowed_module(token: str, name: str, lines_each_side: int = 60) -> str:
    """A module whose one definition sits in the middle of its own filler.

    A4 centres the excerpt on the pinned line, so there has to be something on
    both sides of it that the brief could have shown instead.
    """
    body = [
        *_filler(token, lines_each_side),
        f"def {name}():",
        f'    return "{name}"',
        *_filler(token, lines_each_side, start=lines_each_side),
    ]
    return "\n".join(body) + "\n"


def token_chars(block: str, token: str) -> int:
    """Characters of *token*'s file that *block* shows, from the line count."""
    return block.count(token) * LINE_CHARS


def _build_vl_repo(root: Path) -> None:
    root = _init(root)

    # Three large pinned files, for R6's round-robin and the two caps.
    _write(root, ALPHA, _windowed_module("ALPHAFILL", "alpha_handler"))
    _write(root, BETA, _windowed_module("BETAFILL", "beta_handler"))
    _write(root, GAMMA, _windowed_module("GAMMAFILL", "gamma_handler"))

    # R1's rejections. Each definition is real and would resolve.
    _write(
        root,
        REJECTED_PATHS["loregarden_ prefix"],
        "def loregarden_read_artifact():\n    return 1\n",
    )
    _write(
        root,
        REJECTED_PATHS["stopword set"],
        "def finding():\n    return 1\n\n\ndef work():\n    return 2\n\n\ndef filter():\n    return 3\n",
    )
    _write(root, REJECTED_PATHS["under three characters"], "def ab():\n    return 1\n")
    _write(root, REJECTED_PATHS["prior-art section cut"], "def prior_art_symbol():\n    return 1\n")
    _write(root, REJECTED_PATHS["path basename"], "def dup_stem():\n    return 1\n")

    # R5's outline cap.
    _write(
        root,
        OUTLINE_FILE,
        "".join(f"def {name}():\n    return {n}\n\n\n" for n, name in enumerate(OUTLINE_SYMBOLS)),
    )

    # R1's rank order: one name with two definition sites, two with one each.
    _write(root, "pkg/multi_a.py", "def multi_sited():\n    return 1\n")
    _write(root, "pkg/multi_b.py", "def multi_sited():\n    return 2\n")
    _write(root, "pkg/solo_early.py", "def solo_early():\n    return 1\n")
    _write(root, "pkg/solo_late.py", "def solo_late():\n    return 1\n")

    # R1's cap of twelve.
    for name in CAP_NAMES:
        _write(root, f"pkg/{name}.py", f"def {name}():\n    return 1\n")

    # R3's noise: documentation and configuration that name a pinned symbol.
    _write(root, DOC_NOISE, "# Notes\n\n`alpha_handler` is discussed at length here.\n")
    _write(root, "docs/deep/more_alpha.md", "alpha_handler again\n")
    _write(root, "agent_context/alpha_role.md", "alpha_handler in a role body\n")
    _write(root, "project_board/alpha_board.md", "alpha_handler on the board\n")
    _write(root, "alpha_config.json", '{"symbol": "alpha_handler"}\n')
    _write(root, "alpha_config.yaml", "symbol: alpha_handler\n")
    _write(root, "alpha_config.yml", "symbol: alpha_handler\n")
    _write(root, "alpha_config.toml", 'symbol = "alpha_handler"\n')
    _write(root, "alpha.lock", "alpha_handler\n")
    _write(root, "alpha_setup.cfg", "[x]\nsymbol = alpha_handler\n")
    _write(root, "alpha_setup.ini", "[x]\nsymbol = alpha_handler\n")
    _write(root, "alpha_notes.txt", "alpha_handler\n")
    _write(root, "node_modules/alpha_pkg/index.ts", "export const alpha_handler = 1;\n")
    _write(root, ".lefthook/alpha_hook.sh", "echo alpha_handler\n")

    # R4's test files, with a body token that must never be excerpted.
    for path in TEST_FILES:
        _write(root, path, f"# {TEST_BODY_TOKEN}\n# exercises alpha_handler\n")

    # A map-only definition shape: recorded by `python_ast` as a CONSTANT,
    # invisible to a `def`/`class` predicate.
    _write(root, ASSIGNED, f"{ASSIGNED_SYMBOL} = object()\n")

    # A longer identifier containing `alpha_handler`, defined at a real `def`.
    _write(root, SUBSTRING_PATH, f"def {SUBSTRING_SYMBOL}():\n    return 1\n")

    # `beta_handler`'s own test file, so per-symbol lists can be told apart.
    _write(root, BETA_TEST_FILE, f"# {TEST_BODY_TOKEN}\n# exercises beta_handler\n")

    # A plain usage site, so a usage pin has somewhere legitimate to point.
    _write(root, "pkg/caller.py", "from pkg.alpha import alpha_handler\n\nalpha_handler()\n")

    _commit(root, "feat: the verified-locations tree")


#: Repo-relative paths R3's pathspec must keep out of usage pins and test-file
#: discovery, each a real file in the tree above naming `alpha_handler`.
NOISE_PATHS = (
    DOC_NOISE,
    "docs/deep/more_alpha.md",
    "agent_context/alpha_role.md",
    "project_board/alpha_board.md",
    "alpha_config.json",
    "alpha_config.yaml",
    "alpha_config.yml",
    "alpha_config.toml",
    "alpha.lock",
    "alpha_setup.cfg",
    "alpha_setup.ini",
    "alpha_notes.txt",
    "node_modules/alpha_pkg/index.ts",
    ".lefthook/alpha_hook.sh",
)


# --------------------------------------------------------------------------
# Fixtures.
# --------------------------------------------------------------------------


@pytest.fixture(name="vl_repo")
def vl_repo_fixture(tmp_path: Path) -> Path:
    return from_template(tmp_path / "vl", "verified_locations_main", _build_vl_repo)


@pytest.fixture(name="session")
def session_fixture(isolated_db) -> Iterator[Session]:
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session: Session, vl_repo: Path) -> Workspace:
    workspace = Workspace(slug="vlocs", name="vlocs", repo_path=str(vl_repo))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


# --------------------------------------------------------------------------
# Calling the adapter.
# --------------------------------------------------------------------------

#: One of A3's four implementer agent ids, used wherever a test is about
#: something other than the gate itself.
IMPLEMENTER = "backend_implementer"


def brief(
    session: Session,
    workspace: Workspace,
    repo_root: Path,
    *,
    title: str = "A ticket",
    description: str = "",
    criteria: tuple[str, ...] = (),
    agent_id: str = IMPLEMENTER,
    stage_key: str = "implement",
    external_id: str = "vl-1",
) -> str:
    """The block the adapter builds for a ticket with this text.

    Positional order is the spec's: `(session, ticket, workspace, repo_root, run)`.
    """
    ticket = make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        title=title,
        description=description,
        acceptance_criteria=list(criteria) or ["A criterion."],
    )
    run = AgentRun(
        run_code=f"run_{external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id=agent_id,
        stage_key=stage_key,
    )
    session.add(run)
    session.commit()
    return build_verified_locations_context(session, ticket, workspace, repo_root, run)


def ticket_and_run(
    session: Session,
    workspace: Workspace,
    *,
    agent_id: str = IMPLEMENTER,
    stage_key: str = "implement",
    external_id: str = "vl-r",
    **ticket_kwargs: Any,
) -> tuple[Ticket, AgentRun]:
    """A ticket and a run, for a test that calls the adapter itself."""
    ticket = make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        acceptance_criteria=ticket_kwargs.pop("acceptance_criteria", None) or ["A criterion."],
        **ticket_kwargs,
    )
    run = AgentRun(
        run_code=f"run_{external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id=agent_id,
        stage_key=stage_key,
    )
    session.add(run)
    session.commit()
    return ticket, run


# --------------------------------------------------------------------------
# The git seam.
# --------------------------------------------------------------------------


@dataclass
class GitCall:
    args: list[str]
    kwargs: dict[str, Any]

    @property
    def is_grep(self) -> bool:
        return "grep" in self.args[:2]


class GitSpy:
    """Every `run_git` the brief made, in order.

    R3 and the one-invocation constraint are both about the *invocation*: a
    pathspec applied after the fact still pays to read every documentation hit
    and still lets one through a truncated result, and a grep per candidate name
    is the cost this whole feature exists to avoid. Neither is visible in the
    rendered block, so this records argv.
    """

    def __init__(self, inner: Callable[..., subprocess.CompletedProcess]) -> None:
        self._inner = inner
        self.calls: list[GitCall] = []

    def __call__(self, args, **kwargs):
        self.calls.append(GitCall(args=list(args), kwargs=dict(kwargs)))
        return self._inner(args, **kwargs)

    @property
    def greps(self) -> list[GitCall]:
        return [call for call in self.calls if call.is_grep]


def _package_modules(name: str) -> list[ModuleType]:
    """Every module in the package *name*, imported."""
    package = importlib.import_module(name)
    found = [package]
    for info in pkgutil.walk_packages(package.__path__, prefix=f"{name}."):
        found.append(importlib.import_module(info.name))
    return found


def patch_run_git(monkeypatch, replacement) -> None:
    """Replace `run_git` wherever the brief could be holding it.

    Patched on the attribute of every module that has one rather than only on
    `git_subprocess`, so the test does not depend on whether the implementer
    wrote `from … import run_git` or `git_subprocess.run_git(…)`. The symbol map's
    own `sources` module is deliberately NOT patched: it imported the symbol, so
    `head_sha` keeps running for real and the spy records only the brief's calls.
    """
    modules = [
        importlib.import_module("loregarden.services.git.git_subprocess"),
        importlib.import_module("loregarden.agents.verified_locations_context"),
        *_package_modules("loregarden.services.verified_locations"),
    ]
    patched = 0
    for module in modules:
        if hasattr(module, "run_git"):
            monkeypatch.setattr(module, "run_git", replacement)
            patched += 1
    assert patched > 1, (
        "no module of the verified-locations package holds a `run_git` to patch, so this "
        "test would assert against a seam it never replaced"
    )


@pytest.fixture(name="git_spy")
def git_spy_fixture(monkeypatch) -> GitSpy:
    spy = GitSpy(run_git)
    patch_run_git(monkeypatch, spy)
    return spy


def edit(root: Path, rel: str, body: str) -> None:
    """Change a tracked file in the working copy, leaving HEAD where it is.

    This is how R2's cross-check is reached without changing the freshness
    verdict: `map_status` compares HEAD, so an uncommitted edit keeps the map
    MATCHES while the working copy no longer confirms its line numbers.
    """
    _write(root, rel, body)


def commit_change(root: Path, rel: str, body: str) -> str:
    """Change a file AND commit it, so HEAD moves and the map falls behind."""
    _write(root, rel, body)
    return _commit(root, f"chore: move {rel}")
