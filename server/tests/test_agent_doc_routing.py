"""A new source file reaches its consumers through a routing table (AC11).

'Routed' is **reachability from a code root**, not a mention. That distinction
is the whole criterion: `pipeline_stages_v1.md` names `checkpoint_protocol_v1.md`
and two decoys citing each other would otherwise route each other. The shape is
the one the `ts-unreachable` gate already uses for this question.

Both directions are asserted, because either alone passes the case that matters:
a declared source nothing reaches, and a document a consumer names that the
table does not.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.thresholds.documents import (
    SOURCE_DOCS,
    ConsumerKind,
    DocConsumer,
    common_assets_without_a_reader,
    documents_consumers_name,
    routed_paths,
)
from tests.repo_paths import REPO_ROOT
from tests.threshold_fixtures import doc

REPO = Path(REPO_ROOT)

#: The kinds that can start a path. `DOC_REFERENCE` cannot, and `READ_BY_PEOPLE`
#: routes nothing at all.
CODE_ROOT_KINDS = frozenset(
    {
        ConsumerKind.PROMPT_EMBED,
        ConsumerKind.ROLE_FILE,
        ConsumerKind.SKILL_SEED,
        ConsumerKind.READ_IN_TREE,
    }
)


def _ref(path: str) -> DocConsumer:
    return DocConsumer(kind=ConsumerKind.DOC_REFERENCE, locator=path)


def _embed(locator: str = "server/loregarden/agents/mcp_context.py") -> DocConsumer:
    return DocConsumer(kind=ConsumerKind.PROMPT_EMBED, locator=locator)


# --------------------------------------------------------------------------
# AC11 — the live table, both directions
# --------------------------------------------------------------------------


def test_every_source_is_reachable_from_a_code_root():
    routed = routed_paths(SOURCE_DOCS)
    excluded = {
        row.path
        for row in SOURCE_DOCS
        if all(c.kind is ConsumerKind.READ_BY_PEOPLE for c in row.consumers)
    }
    unrouted = [row.path for row in SOURCE_DOCS if row.path not in routed | excluded]
    assert unrouted == [], unrouted


def test_a_doc_a_consumer_names_but_the_table_does_not_fails():
    """The reverse direction: a new doc wired into `mcp_context.py` but never
    declared must fail, or the table silently stops describing the corpus."""
    named = documents_consumers_name(REPO)
    declared = {row.path for row in SOURCE_DOCS}
    assert named <= declared, sorted(named - declared)


def test_the_table_names_the_visibility_markers_a_source_uses():
    """AC11: the EXISTING markers at `agents/mcp_context.py:70-85`; no second
    convention is built."""
    for row in SOURCE_DOCS:
        text = (REPO / row.path).read_text(encoding="utf-8", errors="replace")
        used = {
            marker
            for marker in ("loregarden:transport", "loregarden:audience")
            if f"<!-- {marker}=" in text
        }
        assert used == set(row.visibility_markers), (row.path, used, row.visibility_markers)


def test_read_by_people_routes_nothing_and_states_its_exclusion():
    """AC11: `READ_BY_PEOPLE` routes nothing and is excluded, WITH THE EXCLUSION
    STATED IN THE TABLE rather than implied."""
    people_only = [
        row
        for row in SOURCE_DOCS
        if all(c.kind is ConsumerKind.READ_BY_PEOPLE for c in row.consumers)
    ]
    for row in people_only:
        assert row.exclusion_reason.strip(), row.path
        assert row.path not in routed_paths(SOURCE_DOCS), row.path


def test_ticket_template_is_reachable_from_a_role_file():
    """Spec decision: `ticket_template_v1.md` is ROUTED, not retired, because its
    rule is live where `pipeline_stages_v1.md`'s is dead."""
    row = next(
        (r for r in SOURCE_DOCS if r.path.endswith("ticket_template_v1.md")),
        None,
    )
    assert row is not None, "ticket_template_v1.md is not in the table"
    assert any(c.kind is ConsumerKind.ROLE_FILE for c in row.consumers), row.consumers
    assert row.path in routed_paths(SOURCE_DOCS)
    for consumer in row.consumers:
        if consumer.kind is ConsumerKind.ROLE_FILE:
            role = REPO / consumer.locator
            assert role.exists(), consumer.locator
            assert "ticket_template_v1" in role.read_text(encoding="utf-8"), consumer.locator


def test_every_consumer_locator_exists_in_the_tree():
    """Weakness: a consumer naming a file that is not there routes a document
    from nowhere, and the reachability check happily believes it."""
    missing = [
        (row.path, c.locator)
        for row in SOURCE_DOCS
        for c in row.consumers
        if not (REPO / c.locator).exists()
    ]
    assert missing == [], missing


def test_every_embedding_or_role_consumer_actually_names_its_document():
    """The strongest form of the forward direction: a `PROMPT_EMBED` row claims
    a module embeds the document, so that module must name it.

    Weakness: a table is a claim about wiring, and a row naming a plausible
    module nobody wired routes a document from nowhere while the reachability
    check happily believes it.

    `SKILL_SEED` is excluded: the seeder reads a directory tree rather than
    naming each `SKILL.md`, so the name it carries is the slug, which
    `test_every_consumer_locator_exists_in_the_tree` already pins.
    """
    checked = {ConsumerKind.PROMPT_EMBED, ConsumerKind.ROLE_FILE, ConsumerKind.READ_IN_TREE}
    unproven = []
    for row in SOURCE_DOCS:
        names = {Path(row.path).stem, Path(row.path).parent.name, row.path}
        for consumer in row.consumers:
            if consumer.kind not in checked:
                continue
            text = (REPO / consumer.locator).read_text(encoding="utf-8", errors="replace")
            if not any(name and name in text for name in names):
                unproven.append((row.path, consumer.locator))
    assert unproven == [], unproven


# --------------------------------------------------------------------------
# AC11 — what 'routed' means, on fixtures
# --------------------------------------------------------------------------


def test_doc_reference_cycles_do_not_route():
    """AC11's named case: two fixture docs naming only each other both fail."""
    a = doc("a.md", consumers=(_ref("b.md"),))
    b = doc("b.md", consumers=(_ref("a.md"),))
    assert routed_paths((a, b)) == frozenset()


def test_a_chain_through_a_doc_reference_from_a_code_root_does_route():
    """The mutation that matters. AC11 says REACHABILITY, not 'has one
    non-DOC_REFERENCE consumer'. An implementation that only checks each row's
    own consumer kinds passes every other test here and wrongly calls a document
    the prompt-embedded module reaches *through* another document unrouted.
    """
    a = doc("a.md", consumers=(_embed(),))
    b = doc("b.md", consumers=(_ref("a.md"),))
    assert routed_paths((a, b)) == frozenset({"a.md", "b.md"})


def test_a_doc_reference_only_from_an_unrouted_source_does_not_route():
    """The `readme.md` case: a mention by a file nothing reaches routes nothing."""
    readme = doc(
        "readme.md", consumers=(DocConsumer(kind=ConsumerKind.READ_BY_PEOPLE, locator="readme.md"),)
    )
    orphan = doc("orphan.md", consumers=(_ref("readme.md"),))
    assert routed_paths((readme, orphan)) == frozenset()


def test_a_self_referencing_document_does_not_route_itself():
    """Weakness: a reachability walk with no visited set either loops forever or
    treats a self-citation as a root."""
    alone = doc("alone.md", consumers=(_ref("alone.md"),))
    assert routed_paths((alone,)) == frozenset()


def test_a_reference_to_a_document_outside_the_table_routes_nothing():
    orphan = doc("orphan.md", consumers=(_ref("not/in/table.md"),))
    assert routed_paths((orphan,)) == frozenset()


@pytest.mark.parametrize("kind", sorted(CODE_ROOT_KINDS, key=lambda k: k.value))
def test_each_code_root_kind_routes_on_its_own(kind: ConsumerKind):
    """The other side of `test_doc_reference_cycles_do_not_route`: a walk that
    only recognises one root kind silently de-routes three."""
    row = doc("a.md", consumers=(DocConsumer(kind=kind, locator="AGENTS.md"),))
    assert routed_paths((row,)) == frozenset({"a.md"}), kind


def test_routing_is_deterministic():
    a = doc("a.md", consumers=(_embed(),))
    b = doc("b.md", consumers=(_ref("a.md"),))
    assert routed_paths((a, b)) == routed_paths((b, a))


# --------------------------------------------------------------------------
# AC11 — the retirement
# --------------------------------------------------------------------------


def test_the_pipeline_stages_decoy_is_retired():
    """Decided by the spec: the doc, the unread `pipeline:` key in all four
    orchestration YAMLs, and the dead `pipeline` field on
    `services/orchestration_profile.py` all go.

    The grep is the check assumption A6 asks to re-run, kept here so a reader
    added later turns the deletion into a visible failure rather than a silent
    behaviour change.
    """
    assert not (REPO / "agent_context/agents/common_assets/pipeline_stages_v1.md").exists()

    from loregarden.services.orchestration_profile import OrchestrationProfile

    assert "pipeline" not in _profile_field_names(OrchestrationProfile)

    proc = subprocess.run(
        [
            "grep",
            "-rn",
            "-e",
            "pipeline_stages_v1",
            "-e",
            r"\.pipeline\b",
            "server/loregarden",
            "agent_context",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    # `server/loregarden` rather than `server`: this module names the retired
    # document in its own docstring and in the pattern above, so a grep over the
    # test tree reports itself and the assertion could never pass. The claim is
    # about the product code and the context tree, which is what is scanned.
    hits = [line for line in proc.stdout.splitlines() if "/__pycache__/" not in line]
    assert hits == [], hits


def _profile_field_names(model: type) -> set[str]:
    nested = getattr(model, "model_fields", {})
    names = set(nested)
    for field in nested.values():
        annotation = field.annotation
        if hasattr(annotation, "model_fields"):
            names |= set(annotation.model_fields)
    return names


# --------------------------------------------------------------------------
# A common asset nobody reads is reported
# --------------------------------------------------------------------------


def test_every_common_asset_has_a_reader():
    """A new asset with no role file naming it and no module embedding it fails
    here, by name: wire it to a reader or delete it."""
    assert common_assets_without_a_reader(REPO) == []


@pytest.fixture
def asset_tree(tmp_path: Path) -> Path:
    """A tree with both embedding modules and one role, none naming an asset yet."""
    for rel in (
        "server/loregarden/agents/mcp_context.py",
        "server/loregarden/agents/registry.py",
        "agent_context/agents/2_spec/spec_v1.md",
        "agent_context/agents/readme.md",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("nothing here\n", encoding="utf-8")
    common = tmp_path / "agent_context/agents/common_assets"
    common.mkdir()
    (common / "rules_v1.md").write_text("rules\n", encoding="utf-8")
    return tmp_path


UNREAD = ["agent_context/agents/common_assets/rules_v1.md"]


def test_an_asset_only_the_human_index_names_is_reported(asset_tree: Path):
    (asset_tree / "agent_context/agents/readme.md").write_text("rules_v1.md\n", encoding="utf-8")
    assert common_assets_without_a_reader(asset_tree) == UNREAD


@pytest.mark.parametrize(
    "reader",
    ["agent_context/agents/2_spec/spec_v1.md", "server/loregarden/agents/mcp_context.py"],
)
def test_a_role_file_or_an_embedding_module_is_a_reader(asset_tree: Path, reader: str):
    (asset_tree / reader).write_text("read rules_v1.md\n", encoding="utf-8")
    assert common_assets_without_a_reader(asset_tree) == []


def test_two_unread_assets_naming_each_other_are_both_reported(asset_tree: Path):
    common = asset_tree / "agent_context/agents/common_assets"
    (common / "rules_v1.md").write_text("see more_v1.md\n", encoding="utf-8")
    (common / "more_v1.md").write_text("see rules_v1.md\n", encoding="utf-8")
    assert sorted(common_assets_without_a_reader(asset_tree)) == [
        "agent_context/agents/common_assets/more_v1.md",
        *UNREAD,
    ]


def test_an_asset_reached_through_a_read_one_has_a_reader(asset_tree: Path):
    common = asset_tree / "agent_context/agents/common_assets"
    (common / "rules_v1.md").write_text("see more_v1.md\n", encoding="utf-8")
    (common / "more_v1.md").write_text("more\n", encoding="utf-8")
    (asset_tree / "agent_context/agents/2_spec/spec_v1.md").write_text(
        "read rules_v1.md\n", encoding="utf-8"
    )
    assert common_assets_without_a_reader(asset_tree) == []
