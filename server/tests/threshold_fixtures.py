"""Corpus builders for the threshold tests (lg-code-knowledge-1354).

Shared by `test_threshold_scan.py`, `test_threshold_docs.py`,
`test_threshold_render.py`, `test_agent_doc_routing.py` and the doctor tests.

Every builder takes the root it writes under, so a caller passes `tmp_path` and
the fixture is a real tree on disk rather than a mock of one: the scanner reads
files, and a test that handed it a dict would prove only that the dict works.

Nothing here constructs state in a test body — a corpus is built by one call so
a broken builder is an ERROR at setup rather than a quiet pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain.threshold_enums import ProvenanceKind
from loregarden.services.thresholds.documents import (
    ConsumerKind,
    DocConsumer,
    ResolutionMode,
    SourceDoc,
)
from loregarden.services.thresholds.registry import ThresholdSpec


@dataclass(frozen=True)
class Corpus:
    """A throwaway corpus: a tree, the table that describes it, and its rows."""

    repo_root: Path
    docs: tuple[SourceDoc, ...]
    thresholds: tuple[ThresholdSpec, ...]


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def doc(
    rel: str,
    *,
    mode: ResolutionMode = ResolutionMode.GENERATED_BLOCK,
    consumers: tuple[DocConsumer, ...] = (),
    visibility_markers: tuple[str, ...] = (),
    exclusion_reason: str = "",
) -> SourceDoc:
    """One `SOURCE_DOCS` row. Defaults to a document a code root reads in-tree."""
    return SourceDoc(
        path=rel,
        mode=mode,
        consumers=consumers or (DocConsumer(kind=ConsumerKind.READ_IN_TREE, locator="AGENTS.md"),),
        visibility_markers=visibility_markers,
        exclusion_reason=exclusion_reason,
    )


def spec(key: str, locator: str, **overrides: object) -> ThresholdSpec:
    """A registry row with every required clause filled, for varying one field."""
    fields: dict[str, object] = {
        "key": key,
        "locator": locator,
        "unit": "",
        "value_display": "",
        "provenance_kind": ProvenanceKind.REASONED,
        "reason": f"{key} is a fixture row.",
        "source_url": "",
        "where_the_constant_lives": locator.split(":", 1)[-1],
        "change_condition": f"Change {key} only in its fixture.",
        "rerun_after": "server/tests/test_threshold_scan.py::test_one_fixture_per_tier2_class",
        "cannot_see": f"Whether {key} is the right number.",
    }
    fields.update(overrides)
    return ThresholdSpec(**fields)


def python_const(root: Path, rel: str, symbol: str, rhs: str) -> str:
    """Write a module-level constant and return the locator that reads it."""
    write(root, rel, f'"""Fixture module."""\n\n{symbol} = {rhs}\n')
    return f"python:{rel}:{symbol}"


def unenforced_only_corpus(root: Path) -> Corpus:
    """One document whose single Tier-1 quote is UNENFORCED.

    The number is real and threshold-shaped, and no constant in the tree
    enforces it — the case AC4 adds `UNENFORCED` for.
    """
    rel = "docs/unenforced.md"
    write(root, rel, "The Bash tool's own ceiling is a `timeout: 600000` we do not set.\n")
    row = spec(
        "BASH_TOOL_TIMEOUT_MS",
        "none:the Bash tool's ceiling lives outside this repository",
        unit="ms",
        value_display="600000",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://docs.claude.com/en/docs/claude-code/settings",
        where_the_constant_lives="the Bash tool, outside this repository",
        reason="",
    )
    return Corpus(repo_root=root, docs=(doc(rel),), thresholds=(row,))
