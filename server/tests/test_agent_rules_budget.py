"""The agent-rules files stay inside a byte budget, and carry the rules for editing them."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT

pytestmark = pytest.mark.registry

REPO = Path(REPO_ROOT)
_GATE = REPO / ".lefthook/scripts/agent_rules_budget_check.py"

#: `project_doc_max_bytes`, Codex's default, read 2026-12-21 at
#: https://developers.openai.com/codex/guides/agents-md
CODEX_PROJECT_DOC_MAX_BYTES = 32 * 1024


def _load():
    spec = importlib.util.spec_from_file_location("agent_rules_budget_check", _GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load()


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_GATE), *args], capture_output=True, text=True, cwd=repo, check=False
    )


def _tracked_rules_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return [rel for rel in listed if Path(rel).name in gate.RULES_FILES]


# ---- this repository ----------------------------------------------------------


def test_this_repositorys_rules_files_fit_their_budgets():
    """The gate sees only a changed file; this sees every one, so a file that
    arrives over budget by a route with no hook still fails."""
    tracked = _tracked_rules_files()
    assert {"CLAUDE.md", "AGENTS.md"} <= set(tracked)
    over = [gate.finding_for(rel, (REPO / rel).stat().st_size) for rel in tracked]
    assert [finding for finding in over if finding] == []


def test_a_root_and_a_nested_file_fit_codexs_limit_together():
    assert (
        gate.AGENTS_MD_BUDGET_BYTES + gate.NESTED_RULES_BUDGET_BYTES < CODEX_PROJECT_DOC_MAX_BYTES
    )


@pytest.mark.parametrize(
    ("rel", "heading"), [("CLAUDE.md", "Editing this file"), ("AGENTS.md", "EDITING THIS FILE")]
)
def test_a_rules_file_states_its_own_budget_and_editing_rules(rel: str, heading: str):
    """The stated number is the enforced one, and each rule the section owes is there."""
    text = (REPO / rel).read_text(encoding="utf-8")
    section = re.search(rf"(?ms)^## {heading}\n(.*?)(?=^## )", text)
    assert section is not None
    body = " ".join(section.group(1).split())
    assert f"{gate.budget_for(rel):,} bytes" in body
    assert "because" in body
    for owed in ("same mistake repeats", "one because-clause", "Point at a check"):
        assert owed in body, owed


def test_every_check_the_rules_table_names_exists():
    """A pointer to a check that is not there is a rule nobody enforces."""
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    table = text.split("## Rules a check enforces", 1)[1].split("\n## ", 1)[0]
    rows = [line.split("|")[2] for line in table.splitlines() if line.startswith("| ")][1:]
    named = [name for cell in rows for name in re.findall(r"`([^`]+)`", cell)]
    assert len(named) > len(rows) - 1
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    missing = [n for n in named if not any(f"/{path}".endswith(f"/{n}") for path in tracked)]
    assert missing == []


# ---- the gate -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "budget"),
    [
        ("CLAUDE.md", gate.CLAUDE_MD_BUDGET_BYTES),
        ("AGENTS.md", gate.AGENTS_MD_BUDGET_BYTES),
        ("client/AGENTS.md", gate.NESTED_RULES_BUDGET_BYTES),
        ("server/loregarden/CLAUDE.md", gate.NESTED_RULES_BUDGET_BYTES),
    ],
)
def test_a_file_at_its_budget_passes_and_one_byte_over_is_refused(
    tmp_path: Path, rel: str, budget: int
):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    scope = ("--repo", str(tmp_path), "--scope", "worktree")

    path.write_text("x" * budget, encoding="utf-8")
    assert _run(tmp_path, *scope).returncode == 0

    path.write_text("x" * (budget + 1), encoding="utf-8")
    result = _run(tmp_path, *scope)
    assert result.returncode == 1, result.stdout
    [finding] = [line for line in result.stdout.splitlines() if line.startswith(" - ")]
    assert finding.startswith(f" - {rel}: ")
    assert f"{budget + 1:,}" in finding
    assert f"{budget:,}" in finding.split("budget", 1)[1]


def test_the_budget_counts_bytes_not_characters():
    text = "…" * gate.NESTED_RULES_BUDGET_BYTES
    assert gate.finding_for("client/AGENTS.md", len(text)) is None
    assert gate.finding_for("client/AGENTS.md", len(text.encode("utf-8"))) is not None


def test_other_markdown_has_no_budget(tmp_path: Path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/thresholds.md").write_text("x" * 50_000, encoding="utf-8")
    assert _run(tmp_path, "docs/thresholds.md").returncode == 0
