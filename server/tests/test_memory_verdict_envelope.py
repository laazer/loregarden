"""AC6 — every search returns a VerdictDiagnostic on the MCP envelope.

Verdict rides beside basis; partial shape unchanged. No leak into
recall_related. Tool description states the verdict exists and Ordering is not
a confidence.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from loregarden.mcp import tools as mcp_tools
from loregarden.services.memory_service import AgentMemoryService
from tests.mcp_helpers import call_mcp

TERM = "retrievalterm"


def _service(tmp_path, *, slug: str = "loregarden"):
    vault = tmp_path / "vault"
    vault.mkdir()
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    service = AgentMemoryService(obsidian=None, graph_sqlite_base=base)
    graph = service.require_graph(slug)
    graph.upsert_node(
        title=f"{TERM} basis for memory",
        body="how retrieval works",
        workspace_slug=slug,
        node_type="memory",
    )
    return service


def _envelope(client, service, *, query: str = TERM) -> dict:
    with patch.object(AgentMemoryService, "from_settings", return_value=service):
        response = call_mcp(
            client,
            "loregarden_search_memory",
            {"query": query, "workspace_slug": "loregarden", "limit": 5},
        )
    assert "isError" not in response["result"], response
    return json.loads(response["result"]["content"][0]["text"])


def test_every_search_envelope_carries_a_verdict_diagnostic(client, tmp_path):
    """AC6 — diagnostic on every search reply beside basis; partial unchanged."""
    service = _service(tmp_path)
    answer = _envelope(client, service)
    assert "basis" in answer
    assert "partial" in answer
    assert "verdict" in answer or "verdict_diagnostic" in answer
    diagnostic = answer.get("verdict") or answer.get("verdict_diagnostic")
    for field in (
        "normalised_query",
        "kept_terms",
        "dropped_terms",
        "margin",
        "coverage",
        "abstained",
        "calibration_version",
        "reasons",
    ):
        assert field in diagnostic, field
    # partial stays a mapping of key→value, never a list of key names.
    assert isinstance(answer["partial"], dict)


def test_search_tool_description_states_verdict_and_ordering_is_not_confidence():
    """AC6 — tool description mentions verdict; Ordering is not a confidence."""
    defs = {d["name"]: d for d in mcp_tools.TOOL_DEFINITIONS}
    desc = defs["loregarden_search_memory"]["description"].lower()
    assert "verdict" in desc
    assert "ordering" in desc or "overlap" in desc
    assert "not a confidence" in desc or "not confidence" in desc or "refuses" in desc


def test_recall_related_never_gains_a_verdict_diagnostic(tmp_path):
    """AC6 — recall_related may carry typed Ordering but never VerdictDiagnostic.

    Weakness killed: leaking the MCP diagnostic into briefing recall rows.
    """
    service = _service(tmp_path)
    rows = service.recall_related(TERM, workspace_slugs=["loregarden"])
    assert isinstance(rows, list)
    assert rows, "fixture must produce at least one recall hit"
    for row in rows:
        assert "verdict" not in row
        assert "verdict_diagnostic" not in row
        assert "calibration_version" not in row
        # AC1 on the briefing path: overlap is Ordering, not a bare int.
        ordering = row.get("overlap") or row.get("ordering")
        assert ordering is not None
        assert not isinstance(ordering, int)
        assert getattr(ordering, "value", None) is not None


def test_search_envelope_unit_attaches_diagnostic_beside_basis():
    """AC6 — `_search_envelope` attaches diagnostic without changing partial shape.

    Weakness killed: spreading a pre-injected diagnostic through `{**result}` and
    calling that done — the producer today ships no diagnostic, so the envelope
    (or the search path feeding it) must add one. A test that injects the field
    first passes against today's code and proves nothing.
    """
    from loregarden.mcp import memory_tools
    from loregarden.models.domain.enums import MemoryStoreState, RetrievalEmptiness
    from loregarden.services.retrieval_basis import RetrievalBasis

    basis = RetrievalBasis(
        corpus_total=1,
        scanned=1,
        not_examined=0,
        legs={"graph": MemoryStoreState.READ},
        emptiness=RetrievalEmptiness.MATCHED,
    )
    result = {
        "query": TERM,
        "workspace_slug": "loregarden",
        "obsidian": [],
        "graph": [{"id": "1", "title": TERM}],
        "basis": basis,
        # Deliberately absent — the contract is that the envelope path supplies it.
    }
    envelope = memory_tools._search_envelope(result)
    assert "basis" in envelope and isinstance(envelope["basis"], dict)
    assert "partial" in envelope and isinstance(envelope["partial"], dict)
    assert "verdict" in envelope or "verdict_diagnostic" in envelope
    diagnostic = envelope.get("verdict") or envelope.get("verdict_diagnostic")
    assert "calibration_version" in diagnostic
    assert "reasons" in diagnostic


def test_partial_shape_unchanged_when_verdict_is_present(client, tmp_path):
    """AC6 — partial stays a key→value mapping after verdict lands.

    Weakness killed: rewriting partial into a list of degraded-leg names when
    the diagnostic is added. Also requires the verdict field — without it this
    test passes against today's envelope and proves nothing about the change.
    """
    service = _service(tmp_path)
    answer = _envelope(client, service)
    assert "verdict" in answer or "verdict_diagnostic" in answer
    assert isinstance(answer["partial"], dict)
    for key, value in answer["partial"].items():
        assert isinstance(key, str)
        assert value is not None
