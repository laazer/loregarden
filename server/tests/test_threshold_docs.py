"""The corpus table, the generated block's currency, and the stated footnote.

AC1 (every document declares one resolution mode), AC3 (a document that can be
neither rendered nor generated states its numbers mechanically), AC8/AC9 (the
clauses the block carries) and AC10's staleness check.

The staleness tests do not shell out to the generator: the renderer is shared,
so the test compares the file against the same function the script writes with.
A test that ran the script would prove the script is idempotent, not that the
committed block is current.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from loregarden.services.code_map import verify_code_map
from loregarden.services.thresholds.documents import (
    SOURCE_DOCS,
    ConsumerKind,
    DocConsumer,
    ResolutionMode,
)
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.render import (
    BLOCK_BEGIN,
    BLOCK_END,
    render_stated_provenance,
    render_threshold_block,
    stale_documents,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.threshold_fixtures import doc, write

REPO = Path(OWN_CHECKOUT_ROOT)

#: The two documents an agent reads straight out of the worktree, so the two
#: that must carry a generated footnote rather than a placeholder.
READ_IN_TREE_DOCS = ("AGENTS.md", "CLAUDE.md")

#: The one home of the whole table.
THRESHOLDS_DOC = "docs/thresholds.md"


# --------------------------------------------------------------------------
# AC1 — the table, and one mode per document
# --------------------------------------------------------------------------


def test_every_source_doc_declares_a_resolution_mode():
    undeclared = [row.path for row in SOURCE_DOCS if row.mode not in set(ResolutionMode)]
    assert undeclared == [], undeclared


def test_every_source_doc_declares_exactly_one_mode():
    """AC1: 'exactly one resolution mode per document'.

    Weakness: a `modes` collection, or a mode left at a permissive default,
    means two mechanisms can both claim a document and neither has to work.
    """
    for row in SOURCE_DOCS:
        assert isinstance(row.mode, ResolutionMode), row.path


def test_every_source_doc_path_exists_in_the_tree():
    missing = [row.path for row in SOURCE_DOCS if not (REPO / row.path).exists()]
    assert missing == [], missing


def test_source_docs_has_no_duplicate_paths():
    """Weakness: a duplicated path lets two rows declare two different modes and
    the audit counts one document twice."""
    paths = [row.path for row in SOURCE_DOCS]
    assert len(set(paths)) == len(paths), [p for p in paths if paths.count(p) > 1]


def test_the_table_is_not_empty_and_names_the_two_in_tree_documents():
    """A zero may be the detector: an empty `SOURCE_DOCS` makes every corpus
    assertion in this suite vacuously true."""
    paths = {row.path for row in SOURCE_DOCS}
    assert len(SOURCE_DOCS) >= 10, len(SOURCE_DOCS)
    assert set(READ_IN_TREE_DOCS) <= paths, sorted(set(READ_IN_TREE_DOCS) - paths)


@pytest.mark.parametrize("path", READ_IN_TREE_DOCS)
def test_an_in_tree_document_carries_a_footnote_for_only_the_rows_it_quotes(path: str):
    """Nothing renders `AGENTS.md`, so a placeholder there would reach an agent
    as a literal `{{lg:` brace. Empty `keys` means every row, which is the whole
    table back in a file every run pays for."""
    row = next(r for r in SOURCE_DOCS if r.path == path)
    assert row.mode is ResolutionMode.STATED_PROVENANCE
    assert row.keys


def test_the_whole_table_has_one_home_and_both_rules_files_point_at_it():
    """It was 21 KB in each of two files, and one of them past the size Codex reads."""
    whole = [row.path for row in SOURCE_DOCS if row.mode is ResolutionMode.GENERATED_BLOCK]
    assert whole == [THRESHOLDS_DOC]
    assert THRESHOLDS_DOC in (REPO / "CLAUDE.md").read_text(encoding="utf-8")


def test_a_prompt_rendered_document_is_in_placeholder_mode():
    """The mirror of the test above: a document the control plane renders must
    not carry a generated block, because the block would go stale in the
    database copy an agent actually reads."""
    rendered = [
        row
        for row in SOURCE_DOCS
        if any(
            consumer.kind in {ConsumerKind.PROMPT_EMBED, ConsumerKind.SKILL_SEED}
            for consumer in row.consumers
        )
    ]
    assert rendered, "no document reaches a prompt; the table describes the wrong corpus"
    for row in rendered:
        assert row.mode is ResolutionMode.PLACEHOLDER, row.path


# --------------------------------------------------------------------------
# AC10 — the generated block is current
# --------------------------------------------------------------------------


def test_generated_block_is_current():
    """AC10: fails on a hand-edited block in any document that carries one."""
    assert stale_documents(REPO) == (), stale_documents(REPO)


def test_generator_check_is_read_only_and_names_every_stale_document(tmp_path):
    """AC3: the boundary check refuses drift without repairing it.

    Mutation killer: invoking the generator without ``--check`` or swallowing
    its non-zero result would either rewrite the fixture or report success.
    """
    generated_paths = (
        "AGENTS.md",
        "CLAUDE.md",
        "docs/thresholds.md",
        "agent_context/agents/common_assets/test_selection_v1.md",
        "agent_context/agents/common_assets/ux_surfaces_v1.md",
        "agent_context/agents/common_assets/motion_v1.md",
    )
    for rel in generated_paths:
        destination = tmp_path / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, destination)
    (tmp_path / "server").symlink_to(REPO / "server", target_is_directory=True)
    target = tmp_path / THRESHOLDS_DOC
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (REPO / THRESHOLDS_DOC).read_text(encoding="utf-8")
    target.write_text(original.replace("registered rows", "hand edited rows", 1), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/generate_threshold_docs.py"),
            "--check",
            "--root",
            str(tmp_path),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert f"stale: {THRESHOLDS_DOC}" in result.stdout
    assert "scripts/generate_threshold_docs.py" in (result.stdout + result.stderr)
    assert target.read_text(encoding="utf-8") == original.replace(
        "registered rows", "hand edited rows", 1
    )


def test_generator_check_names_malformed_document_and_recovery_command(tmp_path):
    """AC3: malformed managed blocks are actionable gate failures, not tracebacks."""
    (tmp_path / "server").symlink_to(REPO / "server", target_is_directory=True)
    (tmp_path / "AGENTS.md").write_text(
        f"# Fixture\n\n{BLOCK_BEGIN}\nmissing end marker\n", encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/generate_threshold_docs.py"),
            "--check",
            "--root",
            str(tmp_path),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "AGENTS.md" in output
    assert "scripts/generate_threshold_docs.py" in output
    assert "Traceback" not in output


def test_lefthook_declares_the_read_only_generator_gate():
    """AC3: pre-commit must run the same cheap check as the transition gate.

    Mutation killer: adding only the transition check leaves ordinary commits
    able to create the stale state.
    """
    hook = (REPO / "lefthook.yml").read_text(encoding="utf-8")
    assert "generate_threshold_docs.py" in hook
    assert "--check" in hook


@pytest.mark.parametrize("path", [*READ_IN_TREE_DOCS, THRESHOLDS_DOC])
def test_the_generated_block_is_present_and_marker_delimited(path: str):
    text = (REPO / path).read_text(encoding="utf-8")
    assert text.count(BLOCK_BEGIN) == 1, path
    assert text.count(BLOCK_END) == 1, path
    assert text.index(BLOCK_BEGIN) < text.index(BLOCK_END), path


def test_a_hand_edited_block_is_reported_stale(tmp_path):
    """Weakness: `stale_documents` that always returns `()` passes
    `test_generated_block_is_current` forever. This provokes the drift.
    """
    current = render_threshold_block(THRESHOLDS, repo_root=REPO)
    rel = "AGENTS.md"
    write(tmp_path, rel, f"# Fixture\n\n{BLOCK_BEGIN}\n{current}\n{BLOCK_END}\n")
    docs = (doc(rel),)
    assert stale_documents(tmp_path, docs=docs, thresholds=THRESHOLDS) == ()

    edited = current.replace("|", "|", 1).replace("not evaluated", "measured", 1)
    write(tmp_path, rel, f"# Fixture\n\n{BLOCK_BEGIN}\n{edited}\n{BLOCK_END}\n")
    assert rel in stale_documents(tmp_path, docs=docs, thresholds=THRESHOLDS)


def test_a_reordered_block_is_reported_stale(tmp_path):
    """Weakness: a staleness check comparing sorted sets of lines passes a block
    whose rows were reordered, and AC12 clause (g) made the sort part of the
    contract so the diff stays readable."""
    current = render_threshold_block(THRESHOLDS, repo_root=REPO)
    lines = current.splitlines()
    body = [i for i, line in enumerate(lines) if line.startswith("|")][2:]
    assert len(body) >= 2
    lines[body[0]], lines[body[1]] = lines[body[1]], lines[body[0]]
    rel = "AGENTS.md"
    write(tmp_path, rel, f"{BLOCK_BEGIN}\n" + "\n".join(lines) + f"\n{BLOCK_END}\n")
    assert rel in stale_documents(tmp_path, docs=(doc(rel),), thresholds=THRESHOLDS)


def test_a_missing_block_is_reported_stale_not_skipped(tmp_path):
    """Weakness: 'no markers found' read as 'nothing to compare' makes deleting
    the block the way to make the check pass."""
    rel = "AGENTS.md"
    write(tmp_path, rel, "# Fixture\n\nNo block at all.\n")
    assert rel in stale_documents(tmp_path, docs=(doc(rel),), thresholds=THRESHOLDS)


def test_an_unreadable_document_is_reported_not_treated_as_current(tmp_path):
    rel = "AGENTS.md"
    assert rel in stale_documents(tmp_path, docs=(doc(rel),), thresholds=THRESHOLDS)


def test_block_states_the_change_clause_the_rerun_and_what_it_cannot_see():
    """AC8 and AC9, read off the committed documents rather than the renderer,
    so a block generated by an older renderer fails."""
    text = (REPO / THRESHOLDS_DOC).read_text(encoding="utf-8")
    block = text.split(BLOCK_BEGIN, 1)[1].split(BLOCK_END, 1)[0]
    for row in THRESHOLDS:
        assert f"`{row.key}`" in block, row.key
        assert row.change_condition in block, row.key
        assert row.rerun_after in block, row.key
        assert row.cannot_see in block, row.key


def test_the_block_names_the_generator_and_the_test_that_fails_while_stale():
    """AC10: the sentence is emitted by the renderer, which controls its shape."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    assert "scripts/generate_threshold_docs.py" in block
    assert "test_threshold_docs.py::test_generated_block_is_current" in block


def test_verify_code_map_still_passes_over_the_new_block():
    """AC10: `verify_code_map` reads backticked paths and symbols, and the block
    adds a table full of both."""
    assert verify_code_map(REPO) == [], verify_code_map(REPO)


# --------------------------------------------------------------------------
# AC3 — stated provenance
# --------------------------------------------------------------------------


def test_stated_provenance_footnote_matches_the_renderer(tmp_path):
    """AC3: fails on a hand-edited footnote.

    Exercised against a fixture because the mode may land with zero live
    documents; a mode with no instances and no fixture is dead code by the
    `ts-unreachable` standard.
    """
    rel = "docs/stated.md"
    footnote = render_stated_provenance(THRESHOLDS[:2], repo_root=REPO)
    row = doc(
        rel,
        mode=ResolutionMode.STATED_PROVENANCE,
        consumers=(DocConsumer(kind=ConsumerKind.READ_IN_TREE, locator="AGENTS.md"),),
    )
    write(tmp_path, rel, f"# Stated\n\n{BLOCK_BEGIN}\n{footnote}\n{BLOCK_END}\n")
    assert stale_documents(tmp_path, docs=(row,), thresholds=THRESHOLDS[:2]) == ()

    write(
        tmp_path,
        rel,
        f"# Stated\n\n{BLOCK_BEGIN}\n{footnote.replace('|', '!', 1)}\n{BLOCK_END}\n",
    )
    assert rel in stale_documents(tmp_path, docs=(row,), thresholds=THRESHOLDS[:2])


def test_a_stated_provenance_footnote_lists_key_value_and_locator(tmp_path):
    footnote = render_stated_provenance(THRESHOLDS[:1], repo_root=REPO)
    row = THRESHOLDS[0]
    assert row.key in footnote
    assert row.where_the_constant_lives in footnote


def test_the_audit_reports_the_count_of_documents_in_each_mode():
    """AC3/AC5: '0 documents in STATED_PROVENANCE mode' is a measured zero with
    a detector behind it, not an absence — so all three modes are keys."""
    from loregarden.services.thresholds.audit import run_audit

    audit = run_audit(REPO, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies={})
    assert set(audit.mode_counts) == set(ResolutionMode)
    assert sum(audit.mode_counts.values()) == len(SOURCE_DOCS)
