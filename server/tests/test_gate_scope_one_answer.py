"""One answer to "what does `worktree` mean", shared by every diff-scoped TS gate.

`ts_git_diff.cjs`'s `scopeArgs("worktree")` was `["HEAD"]` — uncommitted changes
only — while `precommit_git_diff.resolve_scope` reads the same word as
union(uncommitted, branch-since-merge-base). The orchestrator commits the whole
working tree at every stage boundary, so at a transition gate the tree is always
clean and the JS answer selected nothing. Five gates then hit
`if (args.length === 0) process.exit(0)`, printed nothing at all, and the
dispatcher reported the run passed.

What these pin, criterion by criterion:

* **AC1** `ts_git_diff.cjs`'s scope half exists nowhere in `.lefthook/scripts`.
* **AC2** at `--scope worktree`, on a clean tree whose `client/src` work is
  committed, each of the five diff-scoped gates selects exactly what
  `gate_scope_json.py` resolves for that gate's own suffixes — not the empty
  list. Each gate is named in the parametrization, so a sixth gate that bypasses
  the shared module has to be added here to pass.
* **AC3** the touched-line set comes from the resolver's `additions`, proved by
  each gate *reporting* a committed violation. Selecting the file and then
  re-diffing it against `HEAD` yields an empty `added` set, filters every
  finding out, and reproduces this bug behind a plausible file count — so AC2's
  count assertions are not evidence on their own and are paired with these.
* **AC4** per-gate suffixes survive, asserted per gate in that gate's own file
  type, and in both directions: handing one gate the wrong `--suffix` list would
  make it grade nothing forever, the same defect in a new hat.
* **AC5** `ts_unreachable_check.cjs` keeps its whole-tree behaviour.
* **AC6** `--all` audit runs still work.

Black-box on the scripts. The shared module's name and shape are the
implementer's business; the answers it gives are not.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.repo_templates import from_template
from tests.toolchain import NPM_CI, require_commands, require_path

_ROOT = REPO_ROOT
_SCRIPTS = _ROOT / ".lefthook" / "scripts"
_NODE_MODULES = _ROOT / "client" / "node_modules"

#: `<label>: examined N file(s) — <description>`, the line `resolve_gate_scope`
#: already prints for `ts_organization_check.cjs`. The count is the whole point:
#: it is what makes "found nothing" and "read nothing" different outputs. Same
#: regex as `test_gate_scope_visibility.EXAMINED_RE`; the prose around it is the
#: gate's business.
EXAMINED_RE = re.compile(r"examined\s+(\d+)\s+file", re.IGNORECASE)

#: Where `ts_organization_check.cjs` looks for a TypeScript root, passed to the
#: resolver as `--select-root-candidate`. The shared module must use the same
#: list or the five gates confine discovery to a different tree than the sixth.
TS_SOURCE_ROOT_CANDIDATES = ("client/src", "src", "app", "frontend/src")

#: The five gates that read a diff through the shared helper, and the suffixes
#: each grades. `ts_motion_check.cjs` grades CSS *only*; theme and type grade
#: stylesheets and code; ux-states and silent-failures grade code only. These
#: differ on purpose: the three expected counts below are 2, 3 and 1, so a gate
#: handed the wrong suffix list cannot pass by coincidence.
GATE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "ts_ux_states_check.cjs": (".ts", ".tsx"),
    "ts_no_silent_failures_check.cjs": (".ts", ".tsx"),
    "ts_theme_check.cjs": (".ts", ".tsx", ".css"),
    "ts_type_check.cjs": (".ts", ".tsx", ".css"),
    "ts_motion_check.cjs": (".css",),
}

#: The resolver `ts_organization_check.cjs` already reaches, and the one answer
#: every gate must now resolve its scope through.
ORGANIZATION_GATE = "ts_organization_check.cjs"


# --------------------------------------------------------------------------- #
# fixture: a workspace whose branch work is committed and whose tree is clean
# --------------------------------------------------------------------------- #


def _clean_env() -> dict[str, str]:
    # GIT_DIR/GIT_WORK_TREE beat cwd, and a run nested in a worktree's hook
    # inherits them pointing at the real repository.
    return {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_clean_env())


#: index.css: the root stylesheet the type and motion gates read before they
#: grade anything. Without the `--fs-*` scale `ts_type_check.cjs` exits 0 on
#: purpose (asking for a token a repo does not define is a finding with no fix),
#: and without `--t-fast` the motion gate has no tokens to name. A fixture
#: missing either would make those two gates silent for a reason that has
#: nothing to do with this ticket.
_ROOT_STYLESHEET = """:root {
  --fs-micro: 11px;
  --fs-small: 12px;
  --fs-body: 13px;
  --fs-lead: 15px;
  --fs-title: 19px;
  --fs-display: 24px;
  --t-fast: 0.12s;
  --t-med: 0.2s;
  --t-slow: 0.3s;
  --tx: #eee;
}

@media (prefers-reduced-motion: reduce) {
  * {
    animation-duration: 0.01ms !important;
  }
}
"""

#: Committed on `main`, so no branch diff ever touches its lines: the file AC6's
#: `--all` run must still report, and AC3's touched-line scoping must not.
_LEGACY_UX_VIOLATION = """export function Legacy() {
  return <button onClick={() => undefined} />;
}
"""

_BASE_FILES = {
    "client/index.html": '<script type="module" src="/src/main.tsx"></script>\n',
    # Imports everything but `orphan.ts`, so the unreachable gate has exactly one
    # finding in this tree and AC5 can name it.
    "client/src/main.tsx": (
        'import "./base";\nimport "./legacy";\n'
        'import { Button } from "./components/ui/Button";\n'
        "export const App = () => <Button />;\n"
    ),
    "client/src/base.ts": "export const x = 1;\n",
    "client/src/components/ui/Button.tsx": "export const Button = () => null;\n",
    "client/src/legacy.tsx": _LEGACY_UX_VIOLATION,
    "client/src/orphan.ts": "export const orphan = 1;\n",
    "client/src/index.css": _ROOT_STYLESHEET,
    "src/pkg/base.py": "x = 1\n",
    "docs/notes.md": "# Notes\n",
}


def _build_repo(root: Path) -> None:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main", ".")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    for relpath, body in _BASE_FILES.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "checkout", "-q", "-b", "ticket-branch")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A workspace on a ticket branch off `main`, with nothing committed yet.

    Built in a fixture so a broken setup is an ERROR rather than a gate that
    found nothing — which is the exact confusion this whole file exists to end.
    A copy of one built once per process (`tests/repo_templates.py`).
    """
    return from_template(tmp_path / "repo", "gate_scope_one_answer", _build_repo)


def _commit(repo: Path, files: dict[str, str]) -> None:
    """What the orchestrator leaves behind at a stage boundary: branch work
    committed, working tree clean. The state at which the bug fires."""
    for relpath, body in files.items():
        target = repo / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "agent work")
    assert _porcelain(repo) == "", "the fixture must leave a clean tree, or the bug cannot fire"


def _porcelain(repo: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=_clean_env(),
    ).stdout.strip()


# --------------------------------------------------------------------------- #
# running things
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _toolchain() -> None:
    """An absent toolchain fails, never skips: a skip nobody reads is
    indistinguishable from a pass (`tests/toolchain.py`)."""
    require_commands("node", "git")
    require_path(_NODE_MODULES / "@typescript-eslint" / "typescript-estree", NPM_CI)
    require_path(_NODE_MODULES / "postcss", NPM_CI)
    require_path(_NODE_MODULES / "typescript", NPM_CI)


def _run_gate(
    gate: str, repo: Path, *extra: str, scope: str = "worktree"
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["node", str(_SCRIPTS / gate), "--repo", str(repo), "--scope", scope, *extra],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )


def _out(result: subprocess.CompletedProcess) -> str:
    """Both streams: these gates print findings to stderr and verdicts to stdout."""
    return result.stdout + result.stderr


def _examined(result: subprocess.CompletedProcess) -> int | None:
    """The count the gate said it examined, or None when it said nothing at all.

    None and 0 are different answers, and conflating them is the bug: a gate
    that examined nothing and a gate that printed no verdict look identical to
    a caller reading only the exit code.
    """
    match = EXAMINED_RE.search(_out(result))
    return None if match is None else int(match.group(1))


def _resolved_files(repo: Path, suffixes: tuple[str, ...], scope: str = "worktree") -> list[str]:
    """What `gate_scope_json.py` -> `precommit_git_diff.resolve_scope` selects.

    The resolver is the one answer AC1 requires every gate to go through, so it
    is also the oracle these tests measure the gates against — rather than this
    file re-deriving "what worktree means", which is how the two copies started
    disagreeing in the first place.
    """
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPTS / "gate_scope_json.py"),
            "--emit-scope-json",
            "--repo",
            str(repo),
            "--scope",
            scope,
            "--base",
            "main",
            "--label",
            "gate",
            *[arg for suffix in suffixes for arg in ("--suffix", suffix)],
            *[
                arg
                for dir_ in TS_SOURCE_ROOT_CANDIDATES
                for arg in ("--select-root-candidate", dir_)
            ],
        ],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)["files"]


# --------------------------------------------------------------------------- #
# AC1 — one scope answer in the tree
# --------------------------------------------------------------------------- #

#: The four exports that were `ts_git_diff.cjs`'s copy of scope policy. Whatever
#: the shared module is called, none of these may come back: a second answer to
#: `worktree` is the root cause, not the two gates that reported it.
_DELETED_SCOPE_SYMBOLS = ("scopeArgs", "changedPaths", "filesToCheck", "stagedAdditions")


@pytest.mark.parametrize("symbol", _DELETED_SCOPE_SYMBOLS)
def test_the_second_scope_answer_is_gone_from_every_gate_script(symbol: str) -> None:
    hits = subprocess.run(
        ["grep", "-rn", symbol, str(_SCRIPTS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert hits.stdout == "", (
        f"{symbol} still names a scope rule in .lefthook/scripts:\n{hits.stdout}"
    )


def test_ts_git_diff_is_deleted() -> None:
    """Keeping the file and emptying it leaves the next change somewhere to put
    a second scope answer back."""
    assert not (_SCRIPTS / "ts_git_diff.cjs").exists()


def test_every_typescript_gate_resolves_its_scope_through_the_shared_module() -> None:
    """Named gates, not a glob over the directory: a new gate that hand-rolls a
    diff must be added to this list to be noticed, which is the point."""
    for gate in (*GATE_SUFFIXES, ORGANIZATION_GATE, "ts_unreachable_check.cjs"):
        body = (_SCRIPTS / gate).read_text()
        assert 'require("./ts_git_diff.cjs")' not in body, gate


# --------------------------------------------------------------------------- #
# AC2 — the five diff-scoped gates select the same list
# --------------------------------------------------------------------------- #

#: Clean work of all three kinds, so the suffix filters give three different
#: counts (2 code files, 3 code+css, 1 css). A fixture of one kind would let a
#: gate carrying the wrong suffix list pass.
_MIXED_CLEAN_WORK = {
    "client/src/added_code.ts": "export const added = 1;\n",
    "client/src/added_view.tsx": "export const View = () => <p>added</p>;\n",
    "client/src/added_style.css": ".added {\n  color: var(--tx);\n}\n",
}


@pytest.mark.parametrize("gate", sorted(GATE_SUFFIXES))
def test_a_clean_tree_still_selects_the_committed_client_changes(repo: Path, gate: str) -> None:
    """AC2: the committed branch diff, not the empty list `git diff HEAD` gives."""
    _commit(repo, _MIXED_CLEAN_WORK)
    expected = _resolved_files(repo, GATE_SUFFIXES[gate])

    result = _run_gate(gate, repo)

    assert expected, "the oracle selected nothing; the fixture, not the gate, is wrong"
    assert _examined(result) == len(expected), _out(result)


@pytest.mark.parametrize("gate", sorted(GATE_SUFFIXES))
def test_a_clean_tree_is_never_an_empty_selection(repo: Path, gate: str) -> None:
    """The bug itself, stated as its own assertion: zero files examined over a
    branch that changed this gate's own file type."""
    _commit(repo, _MIXED_CLEAN_WORK)

    result = _run_gate(gate, repo)

    examined = _examined(result)
    assert examined is not None, f"{gate} printed no examined count at all:\n{_out(result)}"
    assert examined > 0, _out(result)


def test_the_organization_gate_still_selects_what_the_resolver_resolves(repo: Path) -> None:
    """The baseline the other five are measured against: the one gate that
    already went through the resolver must not change what it selects."""
    _commit(repo, _MIXED_CLEAN_WORK)
    expected = _resolved_files(repo, (".ts", ".tsx"))

    result = _run_gate(ORGANIZATION_GATE, repo)

    assert _examined(result) == len(expected) == 2, _out(result)


def test_the_gates_disagree_about_suffixes_and_only_about_suffixes(repo: Path) -> None:
    """Every gate's count differs from the next only by its own filter.

    Asserted together rather than per gate because the failure this kills is a
    migration that makes all five agree *on the wrong thing* — one shared
    suffix list, applied to everyone.
    """
    _commit(repo, _MIXED_CLEAN_WORK)

    counts = {gate: _examined(_run_gate(gate, repo)) for gate in GATE_SUFFIXES}

    assert counts == {
        "ts_ux_states_check.cjs": 2,
        "ts_no_silent_failures_check.cjs": 2,
        "ts_theme_check.cjs": 3,
        "ts_type_check.cjs": 3,
        "ts_motion_check.cjs": 1,
    }


# --------------------------------------------------------------------------- #
# AC3 / AC4 — the touched lines, and the suffixes, per gate
# --------------------------------------------------------------------------- #

_UX_VIOLATION = """export function Panel() {
  return <button onClick={() => undefined} />;
}
"""

_SILENT_VIOLATION = """export async function load(): Promise<void> {
  try {
    await Promise.resolve("x");
  } catch {
  }
}
"""

#: (gate, relpath, body, fragment of the finding).
#:
#: Every row commits a violation of that gate's *own* rule in that gate's *own*
#: file type and asserts the gate reports it at `--scope worktree` over a clean
#: tree. That is AC3 (the touched-line set came from the resolver, not from a
#: re-diff against HEAD, which would empty it and filter every finding out) and
#: AC4 (theme and type grade both kinds; motion grades CSS) in one shape,
#: because they fail together: both are "the gate selected the file and then
#: graded nothing in it".
OWN_RULE_IN_OWN_FILE_TYPE = [
    pytest.param(
        "ts_ux_states_check.cjs",
        "client/src/v_ux.tsx",
        _UX_VIOLATION,
        "no text and no aria-label",
        id="ux-states-tsx",
    ),
    pytest.param(
        "ts_no_silent_failures_check.cjs",
        "client/src/v_silent.ts",
        _SILENT_VIOLATION,
        "empty catch block",
        id="silent-failures-ts",
    ),
    pytest.param(
        "ts_theme_check.cjs",
        "client/src/v_theme.css",
        ".a {\n  color: white;\n}\n",
        "hardcodes 'white'",
        id="theme-css",
    ),
    pytest.param(
        "ts_theme_check.cjs",
        "client/src/v_theme.tsx",
        "export const A = () => <button>go</button>;\n",
        "raw <button>",
        id="theme-tsx",
    ),
    pytest.param(
        "ts_type_check.cjs",
        "client/src/v_type.css",
        ".a {\n  font-size: 14px;\n}\n",
        "var(--fs-body)",
        id="type-css",
    ),
    pytest.param(
        "ts_type_check.cjs",
        "client/src/v_type.tsx",
        "export const A = () => <div style={{ fontSize: 14 }} />;\n",
        "fontSize hardcodes",
        id="type-tsx",
    ),
    pytest.param(
        "ts_motion_check.cjs",
        "client/src/v_motion.css",
        ".a {\n  transition: width var(--t-med) ease;\n}\n",
        "transitions 'width'",
        id="motion-css",
    ),
]


@pytest.mark.parametrize(("gate", "relpath", "body", "fragment"), OWN_RULE_IN_OWN_FILE_TYPE)
def test_a_committed_violation_is_reported_on_a_clean_tree(
    repo: Path, gate: str, relpath: str, body: str, fragment: str
) -> None:
    _commit(repo, {relpath: body})

    result = _run_gate(gate, repo)

    assert fragment in _out(result), _out(result)
    assert result.returncode == 1, _out(result)


@pytest.mark.parametrize(("gate", "relpath", "body", "fragment"), OWN_RULE_IN_OWN_FILE_TYPE)
def test_worktree_and_branch_scope_agree_about_a_committed_violation(
    repo: Path, gate: str, relpath: str, body: str, fragment: str
) -> None:
    """The repro, as an assertion: `--scope branch --base main` already found
    these, `--scope worktree` found nothing, and one scope word may not mean two
    things. Pinning the pair rather than `worktree` alone kills the mutation
    that fixes `worktree` by breaking `branch`.
    """
    _commit(repo, {relpath: body})

    worktree = _run_gate(gate, repo)
    branch = _run_gate(gate, repo, "--base", "main", scope="branch")

    assert (fragment in _out(worktree)) == (fragment in _out(branch)) is True, (
        f"worktree:\n{_out(worktree)}\nbranch:\n{_out(branch)}"
    )
    assert worktree.returncode == branch.returncode == 1


def test_a_violation_nothing_committed_touched_is_still_not_reported(repo: Path) -> None:
    """The other direction. These gates are touched-line scoped on purpose, and
    arming them must not start failing every branch on standing findings:
    `client/src/legacy.tsx` carries an unlabelled control on `main`, and a branch
    that touches a different file does not own it.
    """
    _commit(repo, {"client/src/added_code.ts": "export const added = 1;\n"})

    result = _run_gate("ts_ux_states_check.cjs", repo)

    assert "legacy.tsx" not in _out(result), _out(result)
    assert result.returncode == 0, _out(result)


@pytest.mark.parametrize(
    ("gate", "relpath", "body"),
    [
        pytest.param(
            "ts_motion_check.cjs",
            "client/src/v_ux.tsx",
            _UX_VIOLATION,
            id="motion-ignores-tsx",
        ),
        pytest.param(
            "ts_ux_states_check.cjs",
            "client/src/v_motion.css",
            ".a {\n  transition: width var(--t-med) ease;\n}\n",
            id="ux-states-ignores-css",
        ),
        pytest.param(
            "ts_no_silent_failures_check.cjs",
            "client/src/v_motion.css",
            ".a {\n  transition: width var(--t-med) ease;\n}\n",
            id="silent-failures-ignores-css",
        ),
    ],
)
def test_a_gate_examines_zero_files_when_the_branch_is_all_other_suffixes(
    repo: Path, gate: str, relpath: str, body: str
) -> None:
    """AC4's other direction, and AC9's: widening a gate's suffixes is as wrong
    as narrowing them. `ts_motion_check.cjs` grading `.tsx` would report motion
    rules against components; it must say `examined 0` instead — a real answer,
    not silence.
    """
    _commit(repo, {relpath: body})

    result = _run_gate(gate, repo)

    assert _examined(result) == 0, _out(result)
    assert result.returncode == 0, _out(result)


# --------------------------------------------------------------------------- #
# AC5 — the whole-tree gate stays whole-tree
# --------------------------------------------------------------------------- #


def test_the_unreachable_gate_still_reports_a_file_no_diff_touched(repo: Path) -> None:
    """`ts_unreachable_check.cjs` lists the tree with `git ls-files` and never
    consults a diff, so it has no scope bug — but it took `isTestFile`,
    `parseArgv` and `tsSourceRoot` from the deleted module, and a migration that
    re-points those onto the resolver's own file list would quietly turn it into
    a diff-scoped gate. `client/src/orphan.ts` is committed on `main`; this
    branch does not touch it.
    """
    _commit(repo, {"client/src/base.ts": "export const x = 2;\n"})

    result = _run_gate("ts_unreachable_check.cjs", repo)

    assert "client/src/orphan.ts" in _out(result), _out(result)
    assert result.returncode == 1, _out(result)


# --------------------------------------------------------------------------- #
# AC6 — --all audit runs
# --------------------------------------------------------------------------- #


def _tracked_sources(repo: Path, suffixes: tuple[str, ...]) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "client/src"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=_clean_env(),
    ).stdout.split()
    return [p for p in listed if p.endswith(suffixes)]


def test_all_still_grades_every_source_file_and_every_line(repo: Path) -> None:
    """The command AC11's audit was run with. `--all` grades every entry of the
    resolver payload's `source_files` with an unbounded touched-line set, so the
    untouched violation on `main` must be reported and the count must name the
    whole tree — not the diff.
    """
    _commit(repo, {"client/src/added_code.ts": "export const added = 1;\n"})
    every = _tracked_sources(repo, (".ts", ".tsx"))

    result = _run_gate("ts_ux_states_check.cjs", repo, "--all")

    assert "legacy.tsx" in _out(result), _out(result)
    assert _examined(result) == len(every), f"expected {every}\n{_out(result)}"
    assert result.returncode == 1, _out(result)


def test_all_reports_more_than_the_diff_scoped_run_does(repo: Path) -> None:
    """Stated as a comparison so a `--all` that silently became diff-scoped —
    `source_files` dropped for `files` — fails here rather than looking like a
     clean audit."""
    _commit(repo, {"client/src/added_code.ts": "export const added = 1;\n"})

    audit = _examined(_run_gate("ts_ux_states_check.cjs", repo, "--all"))
    scoped = _examined(_run_gate("ts_ux_states_check.cjs", repo))

    assert audit is not None and scoped is not None
    assert audit > scoped == 1
