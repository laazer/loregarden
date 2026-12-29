"""The text-overflow gate, exercised as the thing it is: a node script.

Black-box over a real git repo and real `--scope` flags, like the motion gate's
tests. Both failure directions are pinned: a gate that accuses a count, an enum
label or screen-reader text is noise nobody keeps, and one that misses a ticket
id in a `flex: none` box is the Past decisions row that shipped clipped.
"""

import subprocess
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.repo_templates import from_template
from tests.stylesheet_gate_helpers import build_client_repo, clean_env, git
from tests.toolchain import NPM_CI, require_commands, require_path

_GATE = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "ts_text_overflow_check.cjs"
_NODE_MODULES = OWN_CHECKOUT_ROOT / "client" / "node_modules"

# A row flex parent, and the shapes a child can take inside it.
_STYLES = """.row { display: flex; gap: 8px; }
.stack { display: flex; flex-direction: column; }
.rigid { flex: none; }
.rigid-clipped { flex: none; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.shrinks { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rigid-ellipsis { flex: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nowrap { white-space: nowrap; }
.capped { flex: none; max-width: 12em; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
"""


@pytest.fixture(autouse=True)
def _toolchain() -> None:
    require_commands("node")
    require_path(_NODE_MODULES / "postcss", NPM_CI)
    require_path(_NODE_MODULES / "typescript", NPM_CI)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A workspace whose committed index.css holds the class shapes above.

    Built in a fixture so a broken setup is an ERROR, not a gate that found nothing.
    """
    return from_template(
        tmp_path / "repo", "text_overflow_gate", lambda r: build_client_repo(r, _STYLES)
    )


def _write(repo: Path, name: str, body: str) -> Path:
    path = repo / "client" / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def _component(child: str, parent: str = "row") -> str:
    return (
        "export function Row({ item }: { item: { title: string; id: string; count: number } }) {\n"
        f'  return (\n    <div className="{parent}">\n'
        f"      {child}\n"
        "    </div>\n  );\n}\n"
    )


def _run(repo: Path, scope: str = "worktree") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["node", str(_GATE), "--repo", str(repo), "--scope", scope],
        capture_output=True,
        text=True,
        env=clean_env(),
    )


# --------------------------------------------------------------------------- #
# 1. rigid data
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "child",
    [
        '<span className="rigid">{item.id}</span>',
        '<span className="rigid">{`${item.id} · ${item.title}`}</span>',
        '<span className="nowrap">{item.title}</span>',
        '<span className="rigid-ellipsis">{item.title}</span>',
        "<span className={`rigid rigid--${item.id}`}>{item.title}</span>",
    ],
)
def test_data_in_a_box_that_cannot_shrink_or_wrap_is_reported(repo: Path, child: str):
    _write(repo, "Row.tsx", _component(child))
    result = _run(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Row.tsx:4: renders data in" in result.stderr


@pytest.mark.parametrize(
    "child",
    [
        '<span className="rigid-clipped">{item.id}</span>',
        '<span className="shrinks">{item.id}</span>',
        '<span className="capped">{item.title}</span>',
        '<span className="sr-only">{item.title}</span>',
        '<span className="rigid">Fixed words</span>',
        '<span className="rigid">{item.count}</span>',
        '<span className="rigid">{formatRelativeAge(item.id)}</span>',
        '<span className="rigid">{duration(item.count)}</span>',
        '<span className="rigid">{STATE_LABELS[item.id]}</span>',
        '<span className="rigid">{children}</span>',
    ],
)
def test_bounded_or_fixed_text_passes(repo: Path, child: str):
    _write(repo, "Row.tsx", _component(child))
    result = _run(repo)
    assert result.returncode == 0, result.stderr


def test_flex_none_in_a_column_fixes_height_not_width(repo: Path):
    _write(repo, "Row.tsx", _component('<span className="rigid">{item.id}</span>', parent="stack"))
    assert _run(repo).returncode == 0


def test_a_waiver_with_a_reason_passes_and_a_thin_one_fails(repo: Path):
    waived = '{/* overflow-ok: one of four fixed outcome labels */}\n      <span className="rigid">{item.id}</span>'
    _write(repo, "Row.tsx", _component(waived))
    assert _run(repo).returncode == 0

    _write(
        repo,
        "Row.tsx",
        _component('{/* overflow-ok: fine */}\n      <span className="rigid">{item.id}</span>'),
    )
    result = _run(repo)
    assert result.returncode == 1
    assert "'overflow-ok:' with no substantive reason" in result.stderr


def test_an_untouched_violation_is_not_reported(repo: Path):
    path = _write(repo, "Row.tsx", _component('<span className="rigid">{item.id}</span>'))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "legacy")
    path.write_text(path.read_text() + "\nexport const unrelated = 1;\n")
    assert _run(repo).returncode == 0


def test_a_stylesheet_that_makes_a_rendered_class_rigid_is_reported(repo: Path):
    _write(repo, "Row.tsx", _component('<span className="title">{item.title}</span>'))
    _write(repo, "row.css", ".title { color: red; }\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base row")

    _write(repo, "row.css", ".title { color: red; flex: none; }\n")
    result = _run(repo)
    assert result.returncode == 1
    assert "row.css:1: '.title' cannot shrink" in result.stderr
    assert "client/src/Row.tsx:4 renders data in it" in result.stderr


def test_an_ellipsis_is_live_when_another_rule_lets_the_box_shrink(repo: Path):
    _write(repo, "a.css", ".meta { flex: none; }\n.name { flex: 0 1 auto; min-width: 0; }\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "meta")
    _write(repo, "b.css", ".name { overflow: hidden; text-overflow: ellipsis; }\n")
    _write(repo, "Row.tsx", _component('<span className="meta name">{item.title}</span>'))
    result = _run(repo)
    assert result.returncode == 0, result.stderr


# --------------------------------------------------------------------------- #
# 1b. rigid only at a position
# --------------------------------------------------------------------------- #

# Home's Running now card: the line's words shrink, and what sits on the right does not.
_LINE_CSS = """.line { display: flex; }
.line > :first-child { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.line > :last-child { flex: none; }
"""
_WORDS = '<span className="words">{item.title}</span>'
_COUNT = '<span className="n">{item.count}</span>'


def test_an_only_child_that_the_last_child_rule_makes_rigid_is_reported(repo: Path):
    _write(repo, "line.css", _LINE_CSS)
    _write(repo, "Row.tsx", _component(f"{_WORDS}\n      {{item.count ? {_COUNT} : null}}", "line"))
    result = _run(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "Row.tsx:4: renders data in '.words', which as the only child of '.line'" in result.stderr
    )
    assert "line.css:3: '.line > :last-child' as the only child of '.line'" in result.stderr


@pytest.mark.parametrize(
    ("last_rule", "children"),
    [
        # The sibling always renders, so the words are never last.
        (".line > :last-child { flex: none; }", f"{_WORDS}\n      {_COUNT}"),
        (
            ".line > :last-child:not(:first-child) { flex: none; }",
            f"{_WORDS}\n      {{item.count ? {_COUNT} : null}}",
        ),
        ("", f"{_WORDS}\n      {{item.count > 1 && {_COUNT}}}"),
    ],
)
def test_words_that_shrink_wherever_they_sit_pass(repo: Path, last_rule: str, children: str):
    _write(repo, "line.css", "\n".join([*_LINE_CSS.splitlines()[:2], last_rule, ""]))
    _write(repo, "Row.tsx", _component(children, "line"))
    result = _run(repo)
    assert result.returncode == 0, result.stderr


def test_a_child_with_no_class_is_judged_by_the_rule_that_reaches_its_tag(repo: Path):
    _write(repo, "line.css", ".line { display: flex; }\n.line > span { flex: none; }\n")
    _write(repo, "Row.tsx", _component("<span>{item.title}</span>", "line"))
    result = _run(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Row.tsx:4: renders data in <span>, which" in result.stderr


# --------------------------------------------------------------------------- #
# 2. dead ellipsis, 3. silent clip
# --------------------------------------------------------------------------- #


def test_an_ellipsis_with_no_overflow_hidden_is_reported(repo: Path):
    _write(repo, "a.css", ".a { white-space: nowrap; text-overflow: ellipsis; }\n")
    result = _run(repo)
    assert result.returncode == 1
    assert "ellipsis never draws without overflow: hidden" in result.stderr


def test_a_select_draws_its_own_ellipsis(repo: Path):
    _write(
        repo,
        "a.css",
        ".picker select { text-overflow: ellipsis; }\n.git-ref-select { text-overflow: ellipsis; }\n",
    )
    assert _run(repo).returncode == 0


def test_nowrap_clipped_with_no_ellipsis_is_reported(repo: Path):
    _write(repo, "a.css", ".a { white-space: nowrap; overflow: hidden; }\n")
    result = _run(repo)
    assert result.returncode == 1
    assert "cut mid-word" in result.stderr


def test_the_bounding_may_come_from_another_rule_for_the_class(repo: Path):
    _write(
        repo,
        "a.css",
        ".a { white-space: nowrap; overflow: hidden; }\n.a { text-overflow: ellipsis; }\n",
    )
    assert _run(repo).returncode == 0
