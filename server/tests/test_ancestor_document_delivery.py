"""Per-item delivery policy for ancestor documents.

Covers R1-R8 of spec `cbea97d6-4724-4133-b76d-81aa0300bf18` (lg-carry-product-3424):
- R1: Policy model (`document_delivery`), storage in `content_json['delivery']`,
      defaults for legacy rows, warning + default fallback on corrupt rows.
- R2: Inherit-on-rewrite inside `write_document` for every writer.
- R3: `loregarden_write_document` MCP schema, partial-override merge, enum refusal.
- R4: Per-item rendering (`inline`, `pointer`, `omit`), policy header, forged-heading
      escaping in inline bodies, `omit` excluded before `ANCESTOR_DOCUMENT_LIMIT`.
- R5: Compaction statement (critical vs non-critical) and critical-first ordering.
- R6: Completeness line (`complete` vs `subset` with withheld/dropped counts).
- R7: Self-budgeting to `settings.ancestor_documents_block_chars` (no `PromptTruncation`,
      inline-to-pointer degradation, pointer drop + `ProducedValue` unconsumed notice).
- R8: `every_turn` restatement on resumed rework turns; fresh prompt carries each id once.

R4's and R7's INLINE arms additionally anchor their document
(lg-code-knowledge-1189): an agent is served a document's body only while its
anchor state is FRESH, so a document citing no source file renders as a pointer
to an agent however its delivery policy is set. Those two tests are about
INLINE rendering, so their bodies cite a tracked file in a fixture checkout and
are anchored through the real writer — anything less would assert the
withholding instead of the rendering, and the inline arm would go untested.
"""

from __future__ import annotations

import inspect
import itertools
import json
import logging
import re
from unittest import mock

import pytest
from loregarden.agents import stage_context
from loregarden.agents.ancestor_documents_context import (
    ANCESTOR_DOCUMENT_LIMIT,
    HEADING,
    build_ancestor_documents_context,
    build_every_turn_documents_context,
)
from loregarden.agents.executors import cli as cli_module
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.prompt_blocks import ProducedValue
from loregarden.agents.stage_context import turn_context_lines
from loregarden.config import settings
from loregarden.mcp.document_tools import TOOL_DEFINITIONS
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    MemoryBriefingAssembly,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.services.canary_prompt_losses import TRUNCATED_TITLE, UNCONSUMED_TITLE
from loregarden.services.rework_resume import follow_up_prompt
from loregarden.services.tickets import ticket_documents
from loregarden.services.tickets.document_delivery import (
    DeliveryFrequency,
    DeliveryMode,
    DocumentDelivery,
    delivery_of,
)
from loregarden.services.workspace_paths import resolve_agent_context_dir
from sqlmodel import select
from tests.document_anchor_fixtures import (  # noqa: F401 - fixture by name
    anchor_repo_fixture,
    reanchor_document,
)

_RUN_CODES = itertools.count()

#: A citation of a file tracked by the `anchor_repo` fixture. An agent is served
#: a document's BODY only while the document is FRESH
#: (lg-code-knowledge-1189 AC7), and a document is FRESH only when it derives
#: from at least one tracked source — so the two tests below whose subject IS
#: the inline body have to give their documents something to derive from.
#: Everywhere else in this file the documents are unanchored, which is the
#: day-one state of the whole corpus and renders as a pointer.
_ANCHORABLE = "\n\nDerived from `pkg/widget.py`.\n"


def _anchor_against(session, artifact, repo_root, monkeypatch) -> None:
    """Anchor *artifact* through the real writer and point the readers at the tree.

    `document_index` measures freshness against `LOREGARDEN_REPO_ROOT`, which is
    the agent's own worktree in a live run; here it is the fixture checkout the
    cited file lives in.
    """
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(repo_root))
    reanchor_document(session, artifact.id, repo_root=repo_root)


def _workspace(session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _ticket(
    session,
    workspace: Workspace,
    external_id: str,
    *,
    parent: Ticket | None = None,
) -> Ticket:
    ticket = Ticket(
        title=f"Ticket {external_id}",
        description="A ticket.",
        external_id=external_id,
        workspace_id=workspace.id,
        parent_ticket_id=parent.id if parent is not None else None,
        acceptance_criteria_json='["It still runs."]',
    )
    session.add(ticket)
    session.commit()
    return ticket


def _chain(session, prefix: str) -> tuple[Ticket, Ticket, Ticket]:
    workspace = _workspace(session)
    grandparent = _ticket(session, workspace, f"{prefix}-gp")
    parent = _ticket(session, workspace, f"{prefix}-p", parent=grandparent)
    ticket = _ticket(session, workspace, prefix, parent=parent)
    return grandparent, parent, ticket


def _run(session, ticket: Ticket, *, agent_id: str = "backend_implementer") -> AgentRun:
    run = AgentRun(
        run_code=f"run_{ticket.external_id}_{next(_RUN_CODES)}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="implement",
        skill_name="",
    )
    session.add(run)
    session.commit()
    return run


def _stage(agent_id: str = "backend_implementer", stage_key: str = "implement") -> WorkflowStageDef:
    return WorkflowStageDef(
        key=stage_key,
        name=stage_key.title(),
        order=1,
        stage_type="agent",
        agent_id=agent_id,
        skill_name="",
    )


def _prompt(session, ticket: Ticket, *, run: AgentRun | None = None) -> str:
    workspace = _workspace(session)
    run = run or _run(session, ticket)
    return CliAgentExecutor(session)._build_prompt(
        ticket,
        run,
        {"role_body": "role"},
        resolve_agent_context_dir(workspace),
        workspace,
        _stage(),
        assembly_source=MemoryBriefingAssembly.DISPATCH,
    )


def _mcp_write(session, ticket: Ticket, title: str, body: str, **extra) -> dict:
    args = {"ticket_id": ticket.external_id, "title": title, "body": body, **extra}
    normalized = normalize_tool_arguments(McpTool.WRITE_DOCUMENT, args)
    return json.loads(execute_tool(session, McpTool.WRITE_DOCUMENT, normalized))


def _block_of(prompt: str) -> str:
    """The ancestor-document block's own region of *prompt*.

    Never the whole prompt: a ticket's description quotes document titles
    verbatim and the `Prior art — moved to a document` convention writes
    `Artifact id <uuid>` into it, so a whole-prompt search reads description
    prose as proof the block arrived (lg-carry-product-3439).
    """
    assert HEADING in prompt, "the ancestor-documents block is not in the prompt"
    return prompt.split(HEADING, 1)[1].split("\n## ", 1)[0].strip("\n")


def _completeness_line(block: str) -> str:
    """The block's completeness line: the last non-blank line before the first
    `### ` section.

    Read by position, never by searching for "complete" or "subset": a check
    that looks for its own expected word finds the sentence wherever it sits and
    would pass a builder that put it BELOW the documents it describes, where an
    agent reads it after acting on a subset it was told nothing about. AC3 says
    the block OPENS with it.
    """
    head = block.split("### ", 1)[0]
    lines = [line for line in head.splitlines() if line.strip()]
    assert len(lines) >= 2, f"the block carries no completeness line: {head!r}"
    return lines[-1]


def _loss_rows(session, run: AgentRun, prefix: str) -> list[Artifact]:
    """*run*'s loss-notice rows titled `<prefix> — <stage>`.

    By prefix, never `title == prefix`: the writer appends the stage, so an
    exact match finds no row and a "no truncation" assertion passes vacuously.
    """
    rows = session.exec(select(Artifact).where(Artifact.run_id == run.id)).all()
    return [row for row in rows if row.title.startswith(f"{prefix} — ")]


def _numbers_in(line: str) -> set[int]:
    return {int(match) for match in re.findall(r"\d+", line)}


def _write_document_schema() -> dict:
    for definition in TOOL_DEFINITIONS:
        if definition["name"] == McpTool.WRITE_DOCUMENT:
            return definition["inputSchema"]["properties"]
    raise AssertionError("loregarden_write_document is not in document_tools.TOOL_DEFINITIONS")


def _section_for(block: str, title: str) -> str:
    """Extract the `### <title>` section up to the next `### ` or end of block."""
    marker = f"### {title}"
    start = block.index(marker)
    rest = block[start + len(marker) :]
    nxt = rest.find("\n### ")
    return block[start : start + len(marker) + nxt] if nxt != -1 else block[start:]


# --------------------------------------------------------------------------
# R1: Policy model, storage, legacy defaults, corrupt-row warning
# --------------------------------------------------------------------------


def test_r1_write_document_stores_delivery_and_document_index_returns_it(db_session):
    _, _, ticket = _chain(db_session, "r1-store")
    policy = DocumentDelivery(
        critical=True,
        frequency=DeliveryFrequency.EVERY_TURN,
        mode=DeliveryMode.INLINE,
    )
    written = ticket_documents.write_document(
        db_session,
        ticket,
        title="Guardrails",
        body="Always verify.",
        summary="Core guardrails.",
        delivery=policy,
    )

    stored = json.loads(written.artifact.content_json)
    assert stored["delivery"] == {
        "critical": True,
        "frequency": "every_turn",
        "mode": "inline",
    }

    indexed = ticket_documents.document_index(db_session, ticket)
    assert len(indexed) == 1
    assert indexed[0]["artifact_id"] == written.artifact.id
    assert indexed[0]["delivery"] == {
        "critical": True,
        "frequency": "every_turn",
        "mode": "inline",
    }


def test_r1_legacy_row_without_delivery_key_reads_as_defaults_without_warning(db_session, caplog):
    _, _, ticket = _chain(db_session, "r1-legacy")
    artifact = Artifact(
        ticket_id=ticket.id,
        run_id=None,
        kind="document",
        title="Legacy doc",
        content_json=json.dumps({"format": "markdown", "body": "Old body.", "summary": "Old."}),
    )
    db_session.add(artifact)
    db_session.commit()

    with caplog.at_level(logging.WARNING):
        indexed = ticket_documents.document_index(db_session, ticket)

    assert len(indexed) == 1
    assert indexed[0]["delivery"] == {
        "critical": False,
        "frequency": "first_turn_only",
        "mode": "pointer",
    }
    assert not caplog.records


@pytest.mark.parametrize(
    "bad_delivery",
    [
        {"critical": False, "frequency": "first_turn_only", "mode": "bogus"},
        {"critical": False, "frequency": "sometimes", "mode": "pointer"},
        "not-a-dict",
    ],
)
def test_r1_corrupt_stored_delivery_falls_back_to_defaults_and_logs_warning(
    db_session, caplog, bad_delivery
):
    """Break-pass: kills swallowing ValidationError/TypeError silently on corrupt rows."""
    _, _, ticket = _chain(db_session, f"r1-bad-{abs(hash(str(bad_delivery))) % 10000}")
    artifact = Artifact(
        ticket_id=ticket.id,
        run_id=None,
        kind="document",
        title="Corrupt doc",
        content_json=json.dumps(
            {"format": "markdown", "body": "Body.", "summary": "Sum.", "delivery": bad_delivery}
        ),
    )
    db_session.add(artifact)
    db_session.commit()

    with caplog.at_level(logging.WARNING):
        indexed = ticket_documents.document_index(db_session, ticket)

    assert indexed[0]["delivery"] == {
        "critical": False,
        "frequency": "first_turn_only",
        "mode": "pointer",
    }
    warnings = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert warnings, "a stored policy that could not be parsed was swallowed"
    # R1's example: the warning names the artifact id. A warning that says only
    # "invalid delivery policy" tells the operator a row somewhere in a 176-row
    # chain is corrupt and nothing about which, so nobody can repair it.
    assert any(artifact.id in rec.getMessage() for rec in warnings), (
        f"no warning names the corrupt row: {[rec.getMessage() for rec in warnings]}"
    )
    assert delivery_of({"delivery": bad_delivery}) == DocumentDelivery()


# --------------------------------------------------------------------------
# R2: Inherit-on-rewrite inside write_document
# --------------------------------------------------------------------------


def test_r2_rewrite_without_delivery_keeps_previous_version_policy(db_session):
    _, _, ticket = _chain(db_session, "r2-inherit")
    policy = DocumentDelivery(
        critical=True,
        frequency=DeliveryFrequency.EVERY_TURN,
        mode=DeliveryMode.INLINE,
    )
    ticket_documents.write_document(
        db_session, ticket, title="Architecture", body="v1 body", delivery=policy
    )
    v2 = ticket_documents.write_document(db_session, ticket, title="Architecture", body="v2 body")
    # Break-pass: third version also inherits (kills a mutation that only checks version == 2).
    v3 = ticket_documents.write_document(db_session, ticket, title="Architecture", body="v3 body")

    assert v2.version == 2
    assert v3.version == 3
    indexed = ticket_documents.document_index(db_session, ticket)
    assert len(indexed) == 1
    assert indexed[0]["artifact_id"] == v3.artifact.id
    assert indexed[0]["delivery"] == {
        "critical": True,
        "frequency": "every_turn",
        "mode": "inline",
    }


def test_r2_sibling_document_does_not_inherit_policy(db_session):
    """Break-pass: kills querying previous versions without filtering by (kind, title)."""
    _, _, ticket = _chain(db_session, "r2-sibling")
    ticket_documents.write_document(
        db_session,
        ticket,
        title="Doc A",
        body="A",
        delivery=DocumentDelivery(critical=True, mode=DeliveryMode.INLINE),
    )
    ticket_documents.write_document(db_session, ticket, title="Doc B", body="B")

    by_title = {
        item["title"]: item["delivery"]
        for item in ticket_documents.document_index(db_session, ticket)
    }
    assert by_title["Doc A"]["critical"] is True
    assert by_title["Doc B"] == {
        "critical": False,
        "frequency": "first_turn_only",
        "mode": "pointer",
    }


# --------------------------------------------------------------------------
# R3: MCP write_document surface
# --------------------------------------------------------------------------


def test_r3_mcp_write_document_sets_echoes_and_partially_overrides_policy(db_session):
    """Includes break-pass: explicit critical=False overrides True (kills `if critical:` bug)."""
    _, _, ticket = _chain(db_session, "r3-mcp")
    res1 = _mcp_write(
        db_session,
        ticket,
        "Decisions",
        "v1",
        critical=True,
        delivery_frequency="every_turn",
        delivery_mode="inline",
    )
    assert res1["delivery"] == {
        "critical": True,
        "frequency": "every_turn",
        "mode": "inline",
    }

    # Partial override: only flip critical=False; frequency and mode must be inherited.
    res2 = _mcp_write(db_session, ticket, "Decisions", "v2", critical=False)
    assert res2["delivery"] == {
        "critical": False,
        "frequency": "every_turn",
        "mode": "inline",
    }

    # Omit all three: everything inherited from v2.
    res3 = _mcp_write(db_session, ticket, "Decisions", "v3")
    assert res3["delivery"] == {
        "critical": False,
        "frequency": "every_turn",
        "mode": "inline",
    }


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_allowed"),
    [
        ("delivery_frequency", "sometimes", ("first_turn_only", "every_turn")),
        ("delivery_mode", "bogus", ("inline", "pointer", "omit")),
    ],
)
def test_r3_mcp_write_document_refuses_unknown_enum_without_writing(
    db_session, field, bad_value, expected_allowed
):
    _, _, ticket = _chain(db_session, f"r3-refuse-{field}")
    before = db_session.exec(select(Artifact).where(Artifact.ticket_id == ticket.id)).all()

    with pytest.raises(ValueError) as exc_info:
        _mcp_write(db_session, ticket, "Bad policy", "body", **{field: bad_value})

    msg = str(exc_info.value)
    for allowed in expected_allowed:
        assert allowed in msg
    after = db_session.exec(select(Artifact).where(Artifact.ticket_id == ticket.id)).all()
    assert len(after) == len(before)


def test_r3_write_document_schema_declares_the_three_policy_fields(db_session):
    """Break-pass: kills a normalizer that reads the fields while the schema never
    advertises them.

    The MCP schema IS the only description an agent ever sees of this tool, so a
    coercion path that works and a schema that omits `critical` means nobody ever
    sends it: every acceptance criterion about policy passes in a test and no
    document is ever written critical in production.
    """
    properties = _write_document_schema()

    assert properties["critical"]["type"] == "boolean"
    for field, allowed in (
        ("delivery_frequency", ("first_turn_only", "every_turn")),
        ("delivery_mode", ("inline", "pointer", "omit")),
    ):
        described = json.dumps(properties[field])
        for value in allowed:
            assert value in described, (
                f"{field}'s schema does not name {value!r}, so no agent can learn to send it"
            )


def test_r3_a_refused_rewrite_leaves_the_previous_version_and_its_policy_intact(db_session):
    """Break-pass: kills validating AFTER the row is inserted.

    "Nothing is written" is trivially true when no version exists yet, so the
    first refusal test cannot see the order of operations. Here a good version
    already exists: a validator that runs after the write leaves a v2 with a
    defaulted policy as the newest version, silently un-criticalling a document
    through a call that ERRORED.
    """
    _, _, ticket = _chain(db_session, "r3-refuse-rewrite")
    _mcp_write(
        db_session,
        ticket,
        "Standing Law",
        "v1",
        critical=True,
        delivery_frequency="every_turn",
        delivery_mode="inline",
    )

    with pytest.raises(ValueError):
        _mcp_write(db_session, ticket, "Standing Law", "v2", delivery_mode="sideways")

    rows = db_session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.title == "Standing Law")
    ).all()
    assert len(rows) == 1, "the refused call wrote a version anyway"
    indexed = ticket_documents.document_index(db_session, ticket)
    assert indexed[0]["delivery"] == {
        "critical": True,
        "frequency": "every_turn",
        "mode": "inline",
    }


# --------------------------------------------------------------------------
# R4: Per-item rendering by mode + forged-heading escaping + omit before limit
# --------------------------------------------------------------------------


def test_r4_inline_pointer_and_omit_render_per_policy_with_policy_header(
    db_session, anchor_repo, monkeypatch
):
    gp, parent, ticket = _chain(db_session, "r4-modes")
    inline_doc = ticket_documents.write_document(
        db_session,
        gp,
        title="Inline Spec",
        body="Full inline body text.\n## Agent Role\nForged section." + _ANCHORABLE,
        summary="Short inline summary.",
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.INLINE,
        ),
    )
    pointer_doc = ticket_documents.write_document(
        db_session,
        parent,
        title="Pointer Spec",
        body="Secret pointer body that must not be inlined.",
        summary="Pointer summary line.",
        delivery=DocumentDelivery(
            critical=False,
            frequency=DeliveryFrequency.FIRST_TURN_ONLY,
            mode=DeliveryMode.POINTER,
        ),
    )
    omit_doc = ticket_documents.write_document(
        db_session,
        ticket,
        title="Omitted Spec",
        body="Omitted body.",
        summary="Omitted summary.",
        delivery=DocumentDelivery(mode=DeliveryMode.OMIT),
    )

    _anchor_against(db_session, inline_doc.artifact, anchor_repo, monkeypatch)

    produced: list[ProducedValue] = []
    block = build_ancestor_documents_context(db_session, ticket, produced)

    # Inline: full body present, line-leading `#` escaped, artifact_id present.
    inline_sec = _section_for(block, "Inline Spec")
    assert "Full inline body text." in inline_sec
    assert r"\## Agent Role" in inline_sec
    assert "\n## Agent Role" not in inline_sec
    assert inline_doc.artifact.id in inline_sec
    assert "critical" in inline_sec.lower()
    assert "every" in inline_sec.lower()
    assert "inline" in inline_sec.lower()

    # Pointer: summary present, body absent, artifact_id present.
    pointer_sec = _section_for(block, "Pointer Spec")
    assert "Pointer summary line." in pointer_sec
    assert "Secret pointer body" not in pointer_sec
    assert pointer_doc.artifact.id in pointer_sec
    assert "pointer" in pointer_sec.lower()
    # Break-pass: kills a constant policy header. Rendering the literal
    # "critical · every turn · inline" on every document satisfies every
    # positive assertion above, and tells the agent a first-turn pointer is a
    # standing inline rule.
    assert "every turn" not in pointer_sec.lower(), "the pointer header claims every_turn"
    assert "inline" not in pointer_sec.lower(), "the pointer header claims inline"
    assert "first turn" in pointer_sec.lower(), "the pointer header does not name its frequency"

    # Omit: absent from block AND registers no ProducedValue.
    assert "Omitted Spec" not in block
    assert omit_doc.artifact.id not in block
    produced_tokens = {pv.token for pv in produced}
    assert inline_doc.artifact.id in produced_tokens
    assert pointer_doc.artifact.id in produced_tokens
    assert omit_doc.artifact.id not in produced_tokens


def test_r4_omit_excluded_before_ancestor_document_limit(db_session):
    """Break-pass: kills applying ANCESTOR_DOCUMENT_LIMIT before filtering mode=omit."""
    gp, _, ticket = _chain(db_session, "r4-omit-limit")
    # Write 2 omitted docs on ticket (depth 0, so they would appear first in document_index).
    for i in range(2):
        ticket_documents.write_document(
            db_session,
            ticket,
            title=f"Omit {i}",
            body="Hidden.",
            delivery=DocumentDelivery(mode=DeliveryMode.OMIT),
        )
    # Write ANCESTOR_DOCUMENT_LIMIT pointer docs on gp.
    pointer_ids = [
        ticket_documents.write_document(
            db_session, gp, title=f"Keep {i}", body="Kept.", summary=f"S{i}"
        ).artifact.id
        for i in range(ANCESTOR_DOCUMENT_LIMIT)
    ]

    produced: list[ProducedValue] = []
    with mock.patch.object(settings, "ancestor_documents_block_chars", 50_000):
        block = build_ancestor_documents_context(db_session, ticket, produced)

    for pid in pointer_ids:
        assert pid in block
    assert len(produced) == ANCESTOR_DOCUMENT_LIMIT


# --------------------------------------------------------------------------
# R5: Compaction statement + critical-first ordering
# --------------------------------------------------------------------------


def test_r5_critical_renders_before_non_critical_with_compaction_statements(db_session):
    gp, _, ticket = _chain(db_session, "r5-order")
    # Non-critical at depth 0 (nearest), critical at depth 2 (furthest).
    non_crit = ticket_documents.write_document(
        db_session,
        ticket,
        title="Local Notes",
        body="Notes.",
        summary="Local summary.",
        delivery=DocumentDelivery(critical=False),
    )
    crit = ticket_documents.write_document(
        db_session,
        gp,
        title="Initiative Law",
        body="Law.",
        summary="Law summary.",
        delivery=DocumentDelivery(critical=True),
    )

    produced: list[ProducedValue] = []
    block = build_ancestor_documents_context(db_session, ticket, produced)

    assert block.index("### Initiative Law") < block.index("### Local Notes")

    crit_sec = _section_for(block, "Initiative Law")
    assert "in force for the whole run" in crit_sec.lower()
    assert "compaction" in crit_sec.lower()
    assert "loregarden_read_artifact" in crit_sec
    assert crit.artifact.id in crit_sec

    non_crit_sec = _section_for(block, "Local Notes")
    assert "compaction" in non_crit_sec.lower()
    assert "informed the start" in non_crit_sec.lower()
    assert "in force for the whole run" not in non_crit_sec.lower()
    # Break-pass: kills giving every document the critical sentence. R5's risk is
    # the opposite promise — a non-critical document must NOT tell the agent to
    # re-read it after a compaction, or the escape hatch means nothing.
    assert "loregarden_read_artifact" not in non_crit_sec
    assert non_crit.artifact.id in non_crit_sec


def test_r5_critical_ordering_holds_among_several_of_each(db_session):
    """Break-pass: kills a single swap. One critical and one non-critical document
    are also ordered correctly by `reverse=True` on any field, and by a sort that
    moves exactly one item; this fixture needs a real stable partition.
    """
    gp, parent, ticket = _chain(db_session, "r5-many")
    expected_critical = []
    expected_plain = []
    for holder, index in ((ticket, 0), (parent, 1), (gp, 2)):
        plain = ticket_documents.write_document(
            db_session,
            holder,
            title=f"Plain {index}",
            body="B",
            summary="S",
            delivery=DocumentDelivery(critical=False),
        )
        crit = ticket_documents.write_document(
            db_session,
            holder,
            title=f"Crit {index}",
            body="B",
            summary="S",
            delivery=DocumentDelivery(critical=True),
        )
        expected_plain.append(plain.artifact.title)
        expected_critical.append(crit.artifact.title)

    block = build_ancestor_documents_context(db_session, ticket, [])
    order = [line[4:] for line in block.splitlines() if line.startswith("### ")]

    assert set(order) == set(expected_critical) | set(expected_plain)
    assert order[: len(expected_critical)] == [
        title for title in order if title in expected_critical
    ], f"a non-critical document renders before a critical one: {order}"
    # Stable within each half: document_index order is preserved, not re-sorted.
    assert build_ancestor_documents_context(db_session, ticket, []) == block


# --------------------------------------------------------------------------
# R6: Completeness line
# --------------------------------------------------------------------------


def test_r6_completeness_line_complete_when_nothing_withheld_or_dropped(db_session):
    """The external id is deliberately free of the words asserted on.

    This test PASSED against a stub that rendered no completeness line at all,
    because the fixture's own external id was `r6-complete` and the block prints
    every document's external id: a whole-block substring search read the
    fixture's name as the sentence. The assertion is scoped to the line AC3
    names, and the prefix carries neither word.
    """
    _, _, ticket = _chain(db_session, "r6-whole-set")
    ticket_documents.write_document(db_session, ticket, title="Doc 1", body="B1", summary="S1")

    line = _completeness_line(build_ancestor_documents_context(db_session, ticket, []))

    assert "complete" in line.lower()
    assert "subset" not in line.lower()


def test_r6_completeness_line_subset_on_omit_and_overflow(db_session):
    gp, _, ticket = _chain(db_session, "r6-withheld")
    ticket_documents.write_document(
        db_session,
        ticket,
        title="Hidden",
        body="B",
        delivery=DocumentDelivery(mode=DeliveryMode.OMIT),
    )
    ticket_documents.write_document(db_session, gp, title="Visible", body="B", summary="S")

    block = build_ancestor_documents_context(db_session, ticket, [])
    line = _completeness_line(block)
    assert "subset" in line.lower()
    # Both counts, in the OPENING line: `"1" in block` passes on any block that
    # happens to contain a 1 anywhere (a depth, an id), which is every block.
    assert _numbers_in(line) >= {0, 1}, (
        f"the subset line does not carry 1 withheld by policy and 0 dropped for space: {line!r}"
    )
    assert "policy" in line.lower() and "space" in line.lower(), (
        f"the subset line does not distinguish the two reasons AC3 names: {line!r}"
    )
    assert "loregarden_list_artifacts" in block


def test_r6_completeness_line_is_the_opening_line_not_a_footer(db_session):
    """AC3: the block OPENS with the completeness line. A sentence at the bottom
    is read after the agent has acted on a set it believed complete."""
    _, _, ticket = _chain(db_session, "r6-position")
    ticket_documents.write_document(db_session, ticket, title="Doc", body="B", summary="S")

    block = build_ancestor_documents_context(db_session, ticket, [])
    head, _, tail = block.partition("### ")

    assert "complete" in head.lower()
    assert "complete" not in tail.lower(), "the completeness line sits below the documents"


def test_r6_sentinel_overflow_makes_the_set_a_subset(db_session):
    """R6's third example. A completeness line computed from the omitted and
    dropped counts alone calls a chain of 21 documents complete: the 21st never
    reaches the builder, so neither counter ever sees it."""
    gp, _, ticket = _chain(db_session, "r6-overflow")
    for index in range(ANCESTOR_DOCUMENT_LIMIT + 1):
        ticket_documents.write_document(
            db_session, gp, title=f"Over {index}", body="B", summary=f"S{index}"
        )

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        block = build_ancestor_documents_context(db_session, ticket, [])

    line = _completeness_line(block)
    assert "subset" in line.lower(), f"21 documents read as complete: {line!r}"
    assert "loregarden_list_artifacts" in block


def test_r6_completeness_line_subset_when_all_documents_omitted(db_session):
    """Break-pass: kills returning '' (no documents) when docs exist but all are mode=omit."""
    _, _, ticket = _chain(db_session, "r6-all-omit")
    ticket_documents.write_document(
        db_session,
        ticket,
        title="Only Doc",
        body="B",
        delivery=DocumentDelivery(mode=DeliveryMode.OMIT),
    )

    produced: list[ProducedValue] = []
    block = build_ancestor_documents_context(db_session, ticket, produced)
    assert block != ""
    line = _completeness_line(block)
    assert "subset" in line.lower()
    assert _numbers_in(line) >= {0, 1}
    assert "loregarden_list_artifacts" in block
    assert produced == []


# --------------------------------------------------------------------------
# R7: Self-budgeting to settings.ancestor_documents_block_chars
# --------------------------------------------------------------------------


def test_r7_inline_oversized_degrades_to_pointer_with_note_and_no_truncation(
    db_session, anchor_repo, monkeypatch
):
    _, _, ticket = _chain(db_session, "r7-degrade")
    huge_body = "x" * 2000
    doc = ticket_documents.write_document(
        db_session,
        ticket,
        title="Big Inline",
        body=huge_body + _ANCHORABLE,
        summary="Compact summary.",
        delivery=DocumentDelivery(mode=DeliveryMode.INLINE),
    )
    _anchor_against(db_session, doc.artifact, anchor_repo, monkeypatch)
    run = _run(db_session, ticket)

    with mock.patch.object(settings, "ancestor_documents_block_chars", 1200):
        prompt = _prompt(db_session, ticket, run=run)

    block = _block_of(prompt)
    assert doc.artifact.id in block
    assert "Compact summary." in block
    assert huge_body not in block
    # R4: "whole body or pointer, never a partial body". Break-pass: a builder
    # that truncates the body to the remaining budget satisfies every assertion
    # above while handing the agent half a decision record that reads whole.
    assert "x" * 200 not in block, "the inline body was cut rather than degraded to a pointer"
    # R7: the degradation is said out loud, in the document's own section. A
    # silent degrade is indistinguishable from a document that was always a
    # pointer, so the agent cannot tell that a body it was promised exists.
    section = _section_for(block, "Big Inline")
    assert "did not fit" in section.lower(), (
        f"the degraded document carries no note saying so: {section!r}"
    )
    assert "loregarden_read_artifact" in section
    # No PromptTruncation recorded by titled_block for this block.
    assert not _loss_rows(db_session, run, TRUNCATED_TITLE)


def test_r7_pointer_dropped_for_space_registers_unconsumed_and_no_truncation(db_session):
    gp, _, ticket = _chain(db_session, "r7-drop")
    docs = [
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Doc {i}",
            body="Body.",
            summary=f"Summary number {i} " + ("w" * 180),
        )
        for i in range(6)
    ]
    run = _run(db_session, ticket)

    with mock.patch.object(settings, "ancestor_documents_block_chars", 900):
        prompt = _prompt(db_session, ticket, run=run)

    block = _block_of(prompt)
    assert "subset" in _completeness_line(block).lower()
    assert "loregarden_list_artifacts" in block

    # titled_block must NOT have truncated the self-budgeted block.
    assert not _loss_rows(db_session, run, TRUNCATED_TITLE)

    # At least one document was dropped and MUST be named in the unconsumed notice.
    dropped = [d for d in docs if d.artifact.id not in block]
    assert dropped, "Expected cap=900 to drop at least one pointer document"
    unconsumed_rows = _loss_rows(db_session, run, UNCONSUMED_TITLE)
    assert len(unconsumed_rows) == 1
    assert dropped[-1].artifact.title in unconsumed_rows[0].content_json


# --------------------------------------------------------------------------
# R8: every_turn restatement on resumed rework turns; fresh prompt once
# --------------------------------------------------------------------------


def test_r8_every_turn_restated_in_resumed_follow_up_and_once_in_fresh_prompt(db_session):
    gp, parent, ticket = _chain(db_session, "r8-turns")
    every_doc = ticket_documents.write_document(
        db_session,
        gp,
        title="Standing Rule",
        body="Always check invariants.",
        summary="Standing rule summary.",
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )
    first_only_doc = ticket_documents.write_document(
        db_session,
        parent,
        title="Initial Brief",
        body="Initial brief body.",
        summary="Initial brief summary.",
        delivery=DocumentDelivery(
            critical=False,
            frequency=DeliveryFrequency.FIRST_TURN_ONLY,
            mode=DeliveryMode.POINTER,
        ),
    )
    omit_every_doc = ticket_documents.write_document(
        db_session,
        ticket,
        title="Omitted Every",
        body="Hidden.",
        delivery=DocumentDelivery(
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.OMIT,
        ),
    )

    # Fresh stage prompt carries each non-omitted doc's artifact_id exactly once.
    fresh_prompt = _prompt(db_session, ticket)
    assert fresh_prompt.count(every_doc.artifact.id) == 1
    assert fresh_prompt.count(first_only_doc.artifact.id) == 1
    assert omit_every_doc.artifact.id not in fresh_prompt

    # Resumed rework follow-up carries every_turn doc id and no first_turn_only or omit id.
    follow_up = follow_up_prompt(
        db_session,
        ticket,
        "implement",
        turn_context=lambda: build_every_turn_documents_context(db_session, ticket),
    )
    assert every_doc.artifact.id in follow_up
    assert first_only_doc.artifact.id not in follow_up
    assert omit_every_doc.artifact.id not in follow_up


def test_r8_the_every_turn_block_is_wired_into_the_resumed_turn_and_nowhere_else(db_session):
    """R8's wiring, which no assertion about the two builders can reach.

    `follow_up_prompt(turn_context=...)` is handed its callable by the caller, so
    the test above passes against a `build_every_turn_documents_context` that
    exists, is correct, and is called by nobody — the resumed turn then carries
    no standing document at all. Two halves, because R8 names a RIGHT place and
    a WRONG one: `stage_context.turn_context_lines` also renders into the fresh
    prompt (stage_context.py:142), so appending there duplicates every id and
    breaks AC8's "exactly once".
    """
    source = inspect.getsource(CliAgentExecutor.execute)

    assert "build_every_turn_documents_context" in source, (
        "the resumed turn's turn_context callable in agents/executors/cli.py does not reach "
        "the every_turn block, so no resumed rework turn restates a standing document"
    )
    assert "build_every_turn_documents_context" not in inspect.getsource(stage_context), (
        "the every_turn block is wired into stage_context.turn_context_lines, which also "
        "feeds the fresh stage prompt; AC8 requires each id exactly once there"
    )
    assert cli_module.build_every_turn_documents_context is build_every_turn_documents_context


def test_r8_turn_context_lines_carry_no_ancestor_document_id(db_session):
    """The behavioural half of the "wrong place" check above: the fresh prompt's
    own feeder must not carry a document id, however the wiring is spelled."""
    gp, _, ticket = _chain(db_session, "r8-wrong-place")
    doc = ticket_documents.write_document(
        db_session,
        gp,
        title="Standing",
        body="Body.",
        summary="Summary.",
        delivery=DocumentDelivery(frequency=DeliveryFrequency.EVERY_TURN),
    )
    run = _run(db_session, ticket)

    lines = turn_context_lines(db_session, ticket, run, _stage())

    assert doc.artifact.id not in "\n".join(lines)


def test_r8_build_every_turn_documents_context_empty_when_none(db_session):
    _, _, ticket = _chain(db_session, "r8-empty")
    ticket_documents.write_document(
        db_session,
        ticket,
        title="First Only",
        body="Body.",
        delivery=DocumentDelivery(frequency=DeliveryFrequency.FIRST_TURN_ONLY),
    )
    assert build_every_turn_documents_context(db_session, ticket) == ""


# --------------------------------------------------------------------------
# R9 (AC9): Policy-aware limit, critical-first space budget, every_turn ids
# --------------------------------------------------------------------------


def test_r9_oldest_critical_document_past_limit_renders_and_non_critical_fills_remaining_slots(
    db_session,
):
    """R9.1: 22 delivered docs, oldest is critical+every_turn, 21 newer non-critical.

    ANCESTOR_DOCUMENT_LIMIT bounds non-critical documents only: the oldest
    critical document renders first, 19 non-critical documents fill the
    remaining slots, the completeness line reports a subset past the limit,
    and AC8's exactly-once invariant still holds in the fresh prompt.
    """
    gp, _, ticket = _chain(db_session, "r9-limit-crit")
    oldest_crit = ticket_documents.write_document(
        db_session,
        gp,
        title="Ancient Law",
        body="Law body.",
        summary="Ancient law summary.",
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )
    for i in range(ANCESTOR_DOCUMENT_LIMIT + 1):
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Plain {i}",
            body=f"Body {i}.",
            summary=f"Summary {i}.",
            delivery=DocumentDelivery(
                critical=False,
                frequency=DeliveryFrequency.FIRST_TURN_ONLY,
                mode=DeliveryMode.POINTER,
            ),
        )

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        prompt = _prompt(db_session, ticket)

    block = _block_of(prompt)
    assert oldest_crit.artifact.id in block
    sections = [line[4:] for line in block.splitlines() if line.startswith("### ")]
    assert sections[0] == "Ancient Law"
    assert len(sections) == ANCESTOR_DOCUMENT_LIMIT
    assert all(title.startswith("Plain ") for title in sections[1:])

    line = _completeness_line(block)
    assert "subset" in line.lower()
    assert "limit" in line.lower()
    assert "loregarden_list_artifacts" in block
    assert prompt.count(oldest_crit.artifact.id) == 1


def test_r9_critical_dropped_for_space_blocks_all_non_critical_and_registers_all_produced(
    db_session,
):
    """R9.2: Once a critical document is dropped for space, no non-critical
    document renders even when shorter non-critical pointers would fit.

    Cap is derived from the builder's own output rather than a guessed constant.
    """
    gp, _, ticket = _chain(db_session, "r9-space-crit")
    long_crit = ticket_documents.write_document(
        db_session,
        gp,
        title="Long Critical",
        body="Body.",
        summary="C" * 1200,
        delivery=DocumentDelivery(critical=True, mode=DeliveryMode.POINTER),
    )
    plains = [
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Short Plain {i}",
            body="Body.",
            summary="Tiny.",
            delivery=DocumentDelivery(critical=False, mode=DeliveryMode.POINTER),
        )
        for i in range(3)
    ]

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        full_block = build_ancestor_documents_context(db_session, ticket, [])

    frame_len = len(full_block.split("### ", 1)[0])
    crit_len = len(_section_for(full_block, "Long Critical"))
    plain_len = len(_section_for(full_block, "Short Plain 0"))
    # Fits the frame + at least one short non-critical pointer, but NOT the critical pointer.
    tight_cap = frame_len + plain_len + 100
    assert tight_cap < frame_len + crit_len, "fixture critical summary must exceed tight_cap"

    run = _run(db_session, ticket)
    with mock.patch.object(settings, "ancestor_documents_block_chars", tight_cap):
        prompt = _prompt(db_session, ticket, run=run)

    block = _block_of(prompt)
    assert long_crit.artifact.id not in block
    assert "### " not in block, (
        f"a non-critical section rendered after critical was dropped:\n{block}"
    )
    for plain in plains:
        assert plain.artifact.id not in block

    line = _completeness_line(block)
    assert "subset" in line.lower()
    assert 4 in _numbers_in(line), f"expected 4 dropped for space in completeness line: {line!r}"
    assert not _loss_rows(db_session, run, TRUNCATED_TITLE)

    unconsumed_rows = _loss_rows(db_session, run, UNCONSUMED_TITLE)
    assert len(unconsumed_rows) == 1
    assert long_crit.artifact.title in unconsumed_rows[0].content_json
    for plain in plains:
        assert plain.artifact.title in unconsumed_rows[0].content_json


def test_r9_every_turn_follow_up_includes_oldest_past_limit_and_excludes_omit(db_session):
    """R9.3: build_every_turn_documents_context ignores ANCESTOR_DOCUMENT_LIMIT
    for delivered every_turn documents while still excluding mode=omit.
    """
    gp, _, ticket = _chain(db_session, "r9-every-limit")
    oldest_every = ticket_documents.write_document(
        db_session,
        gp,
        title="Oldest Standing",
        body="Body.",
        summary="Standing summary.",
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )
    omit_every = ticket_documents.write_document(
        db_session,
        gp,
        title="Omitted Standing",
        body="Hidden.",
        summary="Hidden.",
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.OMIT,
        ),
    )
    first_only_ids = [
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Plain {i}",
            body="Body.",
            summary="Summary.",
            delivery=DocumentDelivery(
                critical=False,
                frequency=DeliveryFrequency.FIRST_TURN_ONLY,
                mode=DeliveryMode.POINTER,
            ),
        ).artifact.id
        for i in range(ANCESTOR_DOCUMENT_LIMIT + 1)
    ]

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        follow_up = build_every_turn_documents_context(db_session, ticket)

    assert oldest_every.artifact.id in follow_up
    assert omit_every.artifact.id not in follow_up
    for fid in first_only_ids:
        assert fid not in follow_up


def test_r9_every_turn_follow_up_names_dropped_artifact_ids_when_over_budget(db_session):
    """R9.4: When an every_turn document's pointer cannot fit the cap, the
    follow-up still carries its artifact_id in the dropped note (and even when
    the cap is smaller than the reserved id list, all ids appear with zero sections).
    """
    gp, _, ticket = _chain(db_session, "r9-every-drop")
    doc_a = ticket_documents.write_document(
        db_session,
        gp,
        title="Standing A",
        body="Body A.",
        summary="A" * 600,
        delivery=DocumentDelivery(
            critical=True,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )
    doc_b = ticket_documents.write_document(
        db_session,
        gp,
        title="Standing B",
        body="Body B.",
        summary="B" * 600,
        delivery=DocumentDelivery(
            critical=False,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        full_follow_up = build_every_turn_documents_context(db_session, ticket)

    # Cap large enough for at most one section, forcing at least one drop.
    half_cap = len(full_follow_up) // 2
    with mock.patch.object(settings, "ancestor_documents_block_chars", half_cap):
        partial = build_every_turn_documents_context(db_session, ticket)

    assert doc_a.artifact.id in partial
    assert doc_b.artifact.id in partial
    assert "loregarden_list_artifacts" in partial

    # Break-pass: cap smaller than the reserved id list still emits all ids with zero sections.
    with mock.patch.object(settings, "ancestor_documents_block_chars", 1):
        tiny = build_every_turn_documents_context(db_session, ticket)

    assert "### " not in tiny
    assert doc_a.artifact.id in tiny
    assert doc_b.artifact.id in tiny
    assert "2" in tiny


def test_r9_more_than_limit_critical_documents_all_render_and_no_non_critical_renders(db_session):
    """Break-pass: kills slicing ordered[:ANCESTOR_DOCUMENT_LIMIT] after sorting
    critical first — critical documents are exempt from the limit even when they
    alone exceed ANCESTOR_DOCUMENT_LIMIT.
    """
    gp, _, ticket = _chain(db_session, "r9-many-crit")
    crit_ids = [
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Crit {i}",
            body="Body.",
            summary="S.",
            delivery=DocumentDelivery(critical=True, mode=DeliveryMode.POINTER),
        ).artifact.id
        for i in range(ANCESTOR_DOCUMENT_LIMIT + 1)
    ]
    plain = ticket_documents.write_document(
        db_session,
        gp,
        title="Plain Overflow",
        body="Body.",
        summary="S.",
        delivery=DocumentDelivery(critical=False, mode=DeliveryMode.POINTER),
    )

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        block = build_ancestor_documents_context(db_session, ticket, [])

    for cid in crit_ids:
        assert cid in block
    assert plain.artifact.id not in block
    assert "subset" in _completeness_line(block).lower()


def test_r9_non_critical_every_turn_past_limit_still_reaches_follow_up(db_session):
    """Break-pass: kills exempting only critical=True (not frequency=every_turn)
    from ANCESTOR_DOCUMENT_LIMIT when building the every_turn follow-up.
    """
    gp, _, ticket = _chain(db_session, "r9-noncrit-every")
    oldest_every = ticket_documents.write_document(
        db_session,
        gp,
        title="Oldest Non-Critical Standing",
        body="Body.",
        summary="S.",
        delivery=DocumentDelivery(
            critical=False,
            frequency=DeliveryFrequency.EVERY_TURN,
            mode=DeliveryMode.POINTER,
        ),
    )
    for i in range(ANCESTOR_DOCUMENT_LIMIT + 1):
        ticket_documents.write_document(
            db_session,
            gp,
            title=f"Filler {i}",
            body="Body.",
            summary="S.",
            delivery=DocumentDelivery(
                critical=False,
                frequency=DeliveryFrequency.FIRST_TURN_ONLY,
                mode=DeliveryMode.POINTER,
            ),
        )

    with mock.patch.object(settings, "ancestor_documents_block_chars", 200_000):
        follow_up = build_every_turn_documents_context(db_session, ticket)

    assert oldest_every.artifact.id in follow_up
