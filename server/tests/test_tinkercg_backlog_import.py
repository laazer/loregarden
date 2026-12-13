"""Importing the vendored TinkerCG backlog — acceptance criterion 1, whole.

PROVENANCE OF THE CORPUS (R11). The 56 `TC-*.md` blobs under
`tests/fixtures/tinkercg_backlog/` are byte-identical copies of loremaker
`ca93c2126e17ce4c9da08e7066fcf1cab555b708^:agent_context/projects/tinkercg/00_backlog/`,
recovered with::

    git show ca93c212^:agent_context/projects/tinkercg/00_backlog/<name>.md

from a `~/workspace/loremaker` checkout. loremaker commit `ca93c212`
("chore(agent_context): remove the TinkerCG backlog, now tracked in
loregarden") deleted them, so they exist nowhere in that repository's working
tree. They are never hand-written, paraphrased, reformatted or regenerated: a
corpus edited to fit the parser proves nothing about the backlog this ticket
exists to import. Re-verify with the command above before changing any of them.

MEASURED ON THESE BYTES, and re-measured at test-design time: 56 files, one
ticket each; 0 carrying `# TICKET:`, `Title:`, `Priority:`, `Parent ticket:` or
`## Description`; 82 dependency lines, of which 40 name another file in the set
(21 distinct targets) and 42 name one of 19 markers outside the workspace;
7 files declaring a bare `None`; at most 4 lines on one file (`TC-5.7`); no
dangling in-batch ref and no cycle.

NEVER THE LIVE `tinkercg` WORKSPACE (X1). It holds `tin-slice-card-*` from a
deliberate re-plan, not TC-* transcriptions, so an import there would add 56
duplicates over a different structure. Every test here runs against the pytest
test workspace the `client` fixture seeds, in an isolated database.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.models.domain import Ticket, TicketDependency, Workspace
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from tests.db_templates import copy_database

CORPUS = Path(__file__).parent / "fixtures" / "tinkercg_backlog"

#: Every in-batch edge, as the pair of TC ids it must connect once resolved.
#: `(dependent, prerequisite)` — a file's `## Dependencies` names what it waits
#: for. Lower-cased because `create_ticket` lower-cases a supplied id into
#: `legacy_external_id` (ticket_service.py:240).
#:
#: Written as a literal rather than re-derived from the fixtures by this module:
#: an expectation computed by the same reader as the answer moves with the
#: reader's bugs, and a parser that dropped half the lines would agree with
#: itself. Regenerate only by re-reading the blobs by hand.
EXPECTED_EDGES: set[tuple[str, str]] = {
    ("tc-1.4", "tc-1.2"),
    ("tc-1.5", "tc-1.1"),
    ("tc-1.6", "tc-1.3"),
    ("tc-1.7", "tc-1.5"),
    ("tc-2.2", "tc-1.1"),
    ("tc-2.2", "tc-2.1"),
    ("tc-2.3", "tc-2.1"),
    ("tc-2.3", "tc-2.2"),
    ("tc-2.4", "tc-1.5"),
    ("tc-2.5", "tc-2.3"),
    ("tc-2.6", "tc-1.5"),
    ("tc-3.2", "tc-1.1"),
    ("tc-3.2", "tc-3.1"),
    ("tc-3.3", "tc-3.1"),
    ("tc-3.4", "tc-1.5"),
    ("tc-3.4", "tc-3.2"),
    ("tc-3.5", "tc-3.4"),
    ("tc-3.6", "tc-3.4"),
    ("tc-3.7", "tc-3.3"),
    ("tc-4.2", "tc-3.2"),
    ("tc-4.2", "tc-4.1"),
    ("tc-4.3", "tc-4.2"),
    ("tc-4.4", "tc-4.2"),
    ("tc-4.5", "tc-4.1"),
    ("tc-5.1", "tc-3.1"),
    ("tc-5.2", "tc-5.1"),
    ("tc-5.3", "tc-5.1"),
    ("tc-5.4", "tc-1.6"),
    ("tc-5.5", "tc-5.3"),
    ("tc-5.6", "tc-5.5"),
    ("tc-5.7", "tc-3.7"),
    ("tc-5.7", "tc-5.3"),
    ("tc-5.7", "tc-5.4"),
    ("tc-6.1", "tc-1.1"),
    ("tc-6.2", "tc-6.1"),
    ("tc-6.3", "tc-1.1"),
    ("tc-6.4", "tc-6.3"),
    ("tc-6.5", "tc-3.4"),
    ("tc-6.5", "tc-6.1"),
    ("tc-8.4", "tc-2.1"),
}

#: Every line naming something outside the workspace, as R9 spells it:
#: `"<source_relative_path> → <ref>"`. Pinned per line, not merely counted: a
#: resolver that attributed every ref to the first file would still report 42.
EXPECTED_UNRESOLVED: set[str] = {
    "TC-0.3-define-creator-permission-schema.md → adam Sprint 1",
    "TC-1.1-card-model.md → adam Sprint 1",
    "TC-1.3-card-block-types-xeditor.md → xeditor Sprint 1",
    "TC-1.4-card-template-system.md → xeditor Sprint 2",
    "TC-1.5-card-crud-api.md → adam Sprint 1",
    "TC-1.6-card-preview-renderer.md → xeditor Sprint 2",
    "TC-1.7-card-builder-page-ui.md → venus Sprint 1",
    "TC-1.7-card-builder-page-ui.md → xeditor Sprint 2",
    "TC-2.1-collection-model.md → adam Sprint 1",
    "TC-2.4-card-library-page-ui.md → venus Sprint 2",
    "TC-2.5-collection-detail-page-ui.md → venus Sprint 2",
    "TC-3.4-batch-submission-api.md → abacus Sprint 4",
    "TC-3.5-batch-dashboard-page-ui.md → venus Sprint 3",
    "TC-3.6-batch-detail-page-ui.md → venus Sprint 3",
    "TC-3.6-batch-detail-page-ui.md → abacus Sprint 5",
    "TC-3.7-batch-auto-lock.md → terminus Sprint 4",
    "TC-4.1-pricing-model-definition.md → abacus Sprint 4",
    "TC-4.4-pricing-preview-widget-ui.md → venus Sprint 3",
    "TC-4.5-cost-breakdown-api.md → abacus Sprint 5",
    "TC-5.3-manufacturer-integration.md → terminus Sprint 6",
    "TC-5.3-manufacturer-integration.md → gaia Sprint 6",
    "TC-5.4-print-file-export-pipeline.md → lexia Sprint 6",
    "TC-5.6-order-tracking-page-ui.md → venus Sprint 3",
    "TC-5.7-batch-to-print-workflow.md → terminus Sprint 7",
    "TC-6.1-content-ownership-attestation-model.md → adam Sprint 3",
    "TC-6.3-content-flag-model.md → adam Sprint 9",
    "TC-6.4-moderation-queue-api.md → adam Sprint 9",
    "TC-7.1-react-app-shell.md → venus Sprint 1",
    "TC-7.2-django-url-routing.md → adam Sprint 1",
    "TC-7.3-theme-configuration.md → venus Sprint 1",
    "TC-7.4-rate-limiting-middleware.md → Redis",
    "TC-7.8-storage-provider-abstraction.md → Loremaker common",
    "TC-7.9-landing-home-page.md → venus Sprint 2",
    "TC-8.1-landing-page-design.md → muse Sprint 10",
    "TC-8.2-how-it-works-page.md → muse Sprint 10",
    "TC-8.3-pricing-page.md → muse Sprint 10",
    "TC-8.3-pricing-page.md → abacus Sprint 5",
    "TC-8.4-example-gallery-page.md → muse Sprint 10",
    "TC-8.5-responsive-layout-validation.md → muse Sprint 10",
    "TC-8.6-seo-metadata.md → muse Sprint 10",
    "TC-8.7-public-page-app-handoff.md → hermes Sprint 1",
    "TC-8.7-public-page-app-handoff.md → muse Sprint 10",
}


# ---------------------------------------------------------------------------
# The corpus itself — the fixture is a claim about bytes, so check the bytes
# ---------------------------------------------------------------------------


def test_the_vendored_corpus_is_the_shape_the_criterion_names():
    """R11/X1. The fixture is 56 `TC-*.md` files and nothing else.

    A conformance suite whose corpus quietly lost a file, gained a scratch
    `.md`, or was re-saved with `## Description` headings would pass every
    assertion below while proving nothing. Checked here so that failure reads
    as "the corpus moved", not as "the importer is wrong".
    """
    names = sorted(p.name for p in CORPUS.iterdir())
    assert len(names) == 56, names
    assert all(re.fullmatch(r"TC-\d+\.\d+-[a-z0-9-]+\.md", name) for name in names), names

    bodies = [(CORPUS / name).read_text(encoding="utf-8") for name in names]
    assert not [b for b in bodies if re.search(r"^#\s*TICKET:", b, re.MULTILINE)]
    assert not [b for b in bodies if re.search(r"^Title:", b, re.MULTILINE)]
    assert not [b for b in bodies if re.search(r"^Priority:", b, re.MULTILINE)]
    assert not [b for b in bodies if re.search(r"^Parent ticket:", b, re.MULTILINE)]
    assert not [b for b in bodies if re.search(r"^##\s*Description\s*$", b, re.MULTILINE)]
    assert len([b for b in bodies if re.search(r"^##\s*Dependencies\s*$", b, re.MULTILINE)]) == 56


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(name="corpus_paths")
def corpus_paths_fixture(monkeypatch) -> list[str]:
    """The 56 absolute paths, with the browse scope opened onto the fixture."""
    monkeypatch.setattr(settings, "browse_root", str(CORPUS.parent))
    return sorted(str(p) for p in CORPUS.glob("TC-*.md"))


@pytest.fixture(name="batch_parent")
def batch_parent_fixture(client: TestClient) -> str:
    """A capability in the test workspace: `VALID_HIERARCHY` puts tasks only
    under a capability or a bug, and all 56 items parse as parentless tasks."""
    for ticket in client.get("/api/tickets?workspace=loregarden").json():
        if ticket["work_item_type"] == "capability":
            return str(ticket["external_id"])
    raise AssertionError("the seeded test workspace has no capability to parent under")


@dataclass(frozen=True)
class _ImportedCorpus:
    """The corpus imported once: the database it left, and the two payloads."""

    database: Path
    payloads: dict


def _import_corpus(client: TestClient, corpus_paths: list[str], batch_parent: str) -> dict:
    """Preview the 56 files, then import them, and hand back both payloads."""
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": corpus_paths,
            "browse_root": str(CORPUS),
        },
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()

    result = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": preview_body["tickets"],
            "parent_external_id": batch_parent,
        },
    )
    return {"preview": preview_body, "status": result.status_code, "result": result.json()}


def _restore(template: _ImportedCorpus, engine: Engine) -> None:
    """Copy the template over this test's database, keeping its own workspace repo.

    The template was written by the first test that paid for the import, whose
    `client` had pointed the seeded workspace at a repository under *its* tmp
    path — a directory this test does not have. So the repo path this test was
    given is read before the copy and written back after, the way
    `tests/prod_shape_templates.py` does it.
    """
    database = Path(engine.url.database)
    with Session(engine) as session:
        repo_path = _seeded_workspace(session).repo_path
    engine.dispose()
    copy_database(template.database, database)
    # Outside any transaction, where SQLite honours it (as `isolated_db` sets it).
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    with Session(engine) as session:
        workspace = _seeded_workspace(session)
        workspace.repo_path = repo_path
        session.add(workspace)
        session.commit()


def _seeded_workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture(name="imported_corpus", scope="module")
def imported_corpus_fixture(tmp_path_factory) -> list:
    """One slot for the module's single import, filled by whichever test pays first.

    Module scope, not session: the template holds a database the seeded
    workspace's own rows are part of, and it is read inside this file's own run.
    """
    return []


@pytest.fixture(name="imported_here")
def imported_here_fixture(
    client: TestClient,
    corpus_paths: list[str],
    batch_parent: str,
    isolated_db: Engine,
    imported_corpus: list,
    tmp_path_factory,
) -> dict:
    """The 56 files imported into *this test's* database, and both payloads.

    For a test that reads the rows the import wrote. Importing cost ~1.7s of
    function-scoped setup and eight tests asked for it: CI failed the module on
    the per-module setup budget (33.48s against 30.00s, run 49110564075) while
    every test passed. So the first test to ask pays once, snapshots the
    database the import left, and every later test copies that snapshot (~1ms)
    instead of importing again. The rows are the same rows: the seeded database
    is a copy of one template, and the import is deterministic over a corpus
    checked byte-for-byte above.

    Built as a fixture so a setup failure is a setup failure: an assertion in a
    test body here would read as a defect in whatever the test was about.
    """
    if imported_corpus:
        _restore(imported_corpus[0], isolated_db)
        return deepcopy(imported_corpus[0].payloads)

    payloads = _import_corpus(client, corpus_paths, batch_parent)
    database = tmp_path_factory.mktemp("tinkercg-imported") / "imported.db"
    copy_database(Path(isolated_db.url.database), database)
    imported_corpus.append(_ImportedCorpus(database=database, payloads=payloads))
    return deepcopy(payloads)


@pytest.fixture(name="imported")
def imported_fixture(imported_here: dict) -> dict:
    """The payloads of one import of the corpus.

    For a test that reads only the preview and result payloads, never the rows.
    It costs the same as `imported_here` now that the import is paid once per
    module, and asking for it says which of the two a test depends on.
    """
    return imported_here


def _edges_by_tc_id(session: Session) -> set[tuple[str, str]]:
    """Every stored edge, resolved back through the database to TC ids.

    Resolving through `legacy_external_id` is the point: a count of rows passes
    while every edge points at the wrong ticket (X2).
    """
    legacy = {
        ticket.id: (ticket.legacy_external_id or "").lower()
        for ticket in session.exec(select(Ticket)).all()
    }
    pairs = set()
    for edge in session.exec(select(TicketDependency)).all():
        source = legacy.get(edge.ticket_id, "")
        target = legacy.get(edge.depends_on_ticket_id, "")
        if source.startswith("tc-") or target.startswith("tc-"):
            pairs.add((source, target))
    return pairs


# ---------------------------------------------------------------------------
# Criterion 1, clause by clause
# ---------------------------------------------------------------------------


def test_importing_the_corpus_succeeds_rather_than_failing_the_whole_batch(imported: dict):
    """R8/X4. 42 foreign markers must not become `errors`.

    `api/tickets.py` turns any error into HTTP 400 for the entire batch, so an
    importer that treats an unresolvable ref as an error makes the criterion
    unsatisfiable while looking strict and correct.
    """
    assert imported["status"] == 201, imported["result"]
    assert imported["result"]["errors"] == []


def test_the_corpus_creates_fifty_six_tickets(imported: dict):
    """Criterion 1. 56 files, one ticket each."""
    assert imported["result"]["created_count"] == 56
    assert len(imported["result"]["ticket_ids"]) == 56


def test_the_forty_in_batch_edges_connect_exactly_the_expected_endpoint_pairs(
    imported_here: dict, isolated_db
):
    """Criterion 1 + R6/X2. Compared as a SET OF RESOLVED PAIRS, not a count.

    A case-sensitive resolver turns all 40 into 0 while the import still
    reports success; an off-by-one in the convergence loop drops the deepest
    chain (`TC-5.7 → TC-5.4 → TC-1.6 → TC-1.3`) and still writes 37. Only the
    pair set catches either.
    """
    with Session(isolated_db) as session:
        assert _edges_by_tc_id(session) == EXPECTED_EDGES


def test_the_result_counts_the_forty_edges_it_actually_wrote(imported_here: dict, isolated_db):
    """R9 + X3. `edges_created` must agree with the database.

    Reported and stored are two answers to one question; a service that counts
    its intentions rather than its writes disagrees with the rows the moment
    `add_dependency` raises after the commit.
    """
    assert imported_here["result"]["edges_created"] == 40
    with Session(isolated_db) as session:
        assert len(_edges_by_tc_id(session)) == 40


def test_no_edge_points_outside_the_imported_batch(imported_here: dict, isolated_db):
    """R8. A foreign marker produces NO edge — not an edge to a stub ticket.

    Kills an implementation that "resolves" `adam Sprint 1` by creating a
    placeholder: `created_count` would then be 56 + 19 and the backlog would
    carry invented work items.
    """
    with Session(isolated_db) as session:
        tickets = session.exec(select(Ticket)).all()
        assert len([t for t in tickets if (t.legacy_external_id or "").startswith("tc-")]) == 56
        for source, target in _edges_by_tc_id(session):
            assert source.startswith("tc-") and target.startswith("tc-"), (source, target)


def test_every_line_naming_something_outside_the_workspace_is_listed_not_dropped(imported: dict):
    """Criterion 1 + R8/R9. All 42, each attributed to its own source file."""
    assert set(imported["result"]["unresolved_refs"]) == EXPECTED_UNRESOLVED
    assert len(imported["result"]["unresolved_refs"]) == 42


def test_every_dependency_line_survives_verbatim_in_the_stored_description(
    imported_here: dict, isolated_db
):
    """Criterion 1 + R2. The bullets are kept as written, in the description.

    Asserted on the stored row rather than the preview: `preview_markdown` is
    parse-time-only, so a parser that preserved the body only there would pass
    a preview-level check and still store 56 empty descriptions.
    """
    with Session(isolated_db) as session:
        stored = {
            (t.legacy_external_id or "").lower(): t.description
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").startswith("tc-")
        }
    assert len(stored) == 56

    for path in sorted(CORPUS.glob("TC-*.md")):
        tc_id = re.match(r"^([A-Za-z]+-\d+(?:\.\d+)*)", path.stem).group(1).lower()
        body = path.read_text(encoding="utf-8")
        section = body.split("## Dependencies", 1)[1].split("\n## ", 1)[0]
        bullets = [line.strip() for line in section.splitlines() if line.strip().startswith("- ")]
        for bullet in bullets:
            assert bullet in stored[tc_id], (tc_id, bullet)


def test_each_ticket_records_the_file_it_was_imported_from(imported_here: dict, isolated_db):
    """Criterion 1 + R5. `source_ref` is that ticket's OWN absolute source path.

    Checked per ticket, not "every row is non-empty": an `on_insert` closure
    that captured the loop variable late writes the last file's path onto all
    56, which a non-emptiness check passes.
    """
    with Session(isolated_db) as session:
        rows = [
            t
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").startswith("tc-")
        ]
        by_id = {(t.legacy_external_id or "").lower(): t.source_ref for t in rows}

    for path in sorted(CORPUS.glob("TC-*.md")):
        tc_id = re.match(r"^([A-Za-z]+-\d+(?:\.\d+)*)", path.stem).group(1).lower()
        assert by_id[tc_id] == str(path)
    assert len(set(by_id.values())) == 56


def test_source_ref_stays_empty_on_tickets_no_import_created(imported_here: dict, isolated_db):
    """R5. The column means "imported_here from this file", so a seeded ticket's is
    `""` — not the importing run's path leaking onto unrelated rows."""
    with Session(isolated_db) as session:
        others = [
            t
            for t in session.exec(select(Ticket)).all()
            if not (t.legacy_external_id or "").startswith("tc-")
        ]
    assert others, "the seeded workspace should still hold its own tickets"
    assert {t.source_ref for t in others} == {""}


def test_the_result_names_all_fifty_six_source_files_as_complete(imported: dict):
    """Criterion 1 + R9. One entry per file, filename ascending, all complete."""
    files = imported["result"]["source_files"]
    assert len(files) == 56
    assert [f["source_relative_path"] for f in files] == sorted(
        p.name for p in CORPUS.glob("TC-*.md")
    )
    assert all(entry["complete"] for entry in files), [
        (e["source_relative_path"], e["incomplete_reason"]) for e in files if not e["complete"]
    ]
    assert {entry["incomplete_reason"] for entry in files} == {""}


def test_an_outside_workspace_ref_does_not_make_its_file_incomplete(imported: dict):
    """R9. `complete` is about what landed here, not about leftovers.

    `TC-1.1` has exactly one dependency line and it names `adam Sprint 1`. It
    is complete, and still reports its unresolved ref.
    """
    entry = next(
        f
        for f in imported["result"]["source_files"]
        if f["source_relative_path"].startswith("TC-1.1")
    )
    assert entry["complete"] is True
    assert entry["edges_created"] == 0
    assert entry["unresolved_refs"] == ["TC-1.1-card-model.md → adam Sprint 1"]


def test_each_source_file_entry_accounts_for_its_own_lines(imported: dict):
    """R9. Per-file figures sum to the batch's, and the busiest file is right.

    `TC-5.7` carries 4 lines: three in-batch and one foreign. A per-file
    counter that reported the batch total on every row would pass a check on
    the sums alone.
    """
    files = imported["result"]["source_files"]
    assert sum(f["edges_created"] for f in files) == 40
    assert sum(len(f["unresolved_refs"]) for f in files) == 42

    busiest = next(f for f in files if f["source_relative_path"].startswith("TC-5.7"))
    assert busiest["edges_created"] == 3
    assert busiest["unresolved_refs"] == ["TC-5.7-batch-to-print-workflow.md → terminus Sprint 7"]

    quiet = next(f for f in files if f["source_relative_path"].startswith("TC-1.2"))
    assert (quiet["edges_created"], quiet["unresolved_refs"]) == (0, [])


def test_each_source_file_entry_names_the_ticket_that_now_represents_it(imported: dict):
    """R9. `ticket_ids` / `external_ids` answer "what is this file now?"."""
    files = imported["result"]["source_files"]
    assert all(len(f["ticket_ids"]) == 1 for f in files)
    assert sorted(tid for f in files for tid in f["ticket_ids"]) == sorted(
        imported["result"]["ticket_ids"]
    )
    entry = next(f for f in files if f["source_relative_path"].startswith("TC-1.1"))
    assert entry["source_path"] == str(CORPUS / "TC-1.1-card-model.md")
    assert entry["external_ids"], entry


# ---------------------------------------------------------------------------
# The preview answers the same question before Import is pressed (R10)
# ---------------------------------------------------------------------------


def test_the_preview_counts_the_batch_before_anything_is_created(imported: dict):
    """Criterion 1 + R10 + UI-PURPOSE. The Summary's three figures come from
    the server, computed by the same resolver the import uses."""
    preview = imported["preview"]
    assert preview["total"] == 56
    assert preview["dependency_line_count"] == 82
    assert preview["edge_count"] == 40
    assert preview["outside_workspace_count"] == 42


def test_the_preview_classifies_every_ref_as_one_of_the_three_outcomes(imported: dict):
    """R10/D1. Classification is the server's, once, per ref."""
    refs = [dep for item in imported["preview"]["tickets"] for dep in item["depends_on"]]
    assert len(refs) == 82
    assert {dep["resolution"] for dep in refs} == {"in_batch", "outside_workspace"}
    assert len([d for d in refs if d["resolution"] == "in_batch"]) == 40
    assert len([d for d in refs if d["resolution"] == "outside_workspace"]) == 42


def test_the_preview_carries_each_items_source_path_both_ways(imported: dict):
    """R4 + UI-PROVENANCE. The display path is relative to `browse_root`, and
    the absolute path travels beside it — never a basename standing in for
    both."""
    item = next(t for t in imported["preview"]["tickets"] if t["external_id"].lower() == "tc-1.1")
    assert item["source_relative_path"] == "TC-1.1-card-model.md"
    assert item["source_path"] == str(CORPUS / "TC-1.1-card-model.md")


def test_the_preview_resolution_agrees_with_what_the_import_wrote(imported: dict):
    """D1. Two answers to one question must not disagree.

    The preview's `edge_count` and the result's `edges_created` are computed by
    different code paths over the same refs; a divergence is the silent failure
    this decision exists to prevent.
    """
    assert imported["preview"]["edge_count"] == imported["result"]["edges_created"]
    assert imported["preview"]["outside_workspace_count"] == len(
        imported["result"]["unresolved_refs"]
    )


def test_a_ref_already_in_the_workspace_reads_already_here_not_outside(
    client: TestClient, corpus_paths: list[str], batch_parent: str
):
    """R10. The third outcome, which only appears on a second import.

    Importing `TC-1.6` alone, after the corpus has landed, must read its
    `TC-1.3` ref as `Already here` — the distinction the client renders and
    must never compute for itself.
    """
    first = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": [str(CORPUS / "TC-1.3-card-block-types-xeditor.md")],
            "browse_root": str(CORPUS),
        },
    ).json()
    created = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": first["tickets"],
            "parent_external_id": batch_parent,
        },
    )
    assert created.status_code == 201, created.text

    second = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": [str(CORPUS / "TC-1.6-card-preview-renderer.md")],
            "browse_root": str(CORPUS),
        },
    ).json()
    refs = {d["ref"]: d["resolution"] for d in second["tickets"][0]["depends_on"]}
    assert refs["TC-1.3"] == "already_here"
    assert refs["xeditor Sprint 2"] == "outside_workspace"
    assert second["edge_count"] == 1
    assert second["outside_workspace_count"] == 1


def test_an_already_here_ref_becomes_a_real_edge_on_the_second_import(
    client: TestClient, corpus_paths: list[str], batch_parent: str, isolated_db
):
    """R10 + R6. `Already here` is a promise, so check the edge lands.

    `edge_count` counts `in_batch` + `already_here`; a resolver that counted
    the second but never wrote it would report 1 and store 0.
    """
    for name in ("TC-1.3-card-block-types-xeditor.md", "TC-1.6-card-preview-renderer.md"):
        preview = client.post(
            "/api/tickets/import/preview-paths",
            json={
                "workspace_slug": "loregarden",
                "file_paths": [str(CORPUS / name)],
                "browse_root": str(CORPUS),
            },
        ).json()
        res = client.post(
            "/api/tickets/import",
            json={
                "workspace_slug": "loregarden",
                "tickets": preview["tickets"],
                "parent_external_id": batch_parent,
            },
        )
        assert res.status_code == 201, res.text

    with Session(isolated_db) as session:
        assert _edges_by_tc_id(session) == {("tc-1.6", "tc-1.3")}


# ---------------------------------------------------------------------------
# The cyclic fixture — zero tickets, not a committed ticket with no edge
# ---------------------------------------------------------------------------


@pytest.fixture(name="cyclic_files")
def cyclic_files_fixture(tmp_path, monkeypatch) -> list[str]:
    """Two files that each declare the other as a prerequisite.

    Built in a fixture, not in a test body, so a broken fixture is reported as
    an error rather than read as the behaviour under test.
    """
    root = tmp_path / "cyclic"
    root.mkdir()
    (root / "TC-9.1-first.md").write_text(
        "# First\n\n## Context\n\nOne.\n\n## Dependencies\n\n- TC-9.2 (second)\n",
        encoding="utf-8",
    )
    (root / "TC-9.2-second.md").write_text(
        "# Second\n\n## Context\n\nTwo.\n\n## Dependencies\n\n- TC-9.1 (first)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    return [str(root / "TC-9.1-first.md"), str(root / "TC-9.2-second.md")]


def test_a_cyclic_two_file_batch_creates_zero_tickets(
    client: TestClient, cyclic_files: list[str], batch_parent: str, isolated_db
):
    """Criterion 1 + R6/X3. Neither half of an impossible pair is committed.

    `add_dependency` runs AFTER the ticket's commit, so the naive order leaves
    a committed ticket with no edge, outside `created_ids` and outside
    `external_to_id` — a wrong `created_count` now and later items deferring
    forever on an id that will never be indexed. Prerequisites are therefore
    pre-validated before `create_ticket`.
    """
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": cyclic_files,
            "browse_root": str(cyclic_files[0]).rsplit("/", 1)[0],
        },
    )
    assert preview.status_code == 200, preview.text

    result = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": preview.json()["tickets"],
            "parent_external_id": batch_parent,
        },
    )

    with Session(isolated_db) as session:
        created = [
            t
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").lower() in {"tc-9.1", "tc-9.2"}
        ]
        assert created == [], [t.legacy_external_id for t in created]
        assert _edges_by_tc_id(session) == set()

    assert result.status_code == 400, result.text


def test_the_no_progress_message_names_the_unresolved_dependency(
    client: TestClient, cyclic_files: list[str], batch_parent: str
):
    """R6. "could not resolve parent work item" is the wrong sentence here.

    Both items have a parent; what they cannot resolve is each other. A loop
    that reuses the parent message reports a cause the operator cannot act on.
    """
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": cyclic_files,
            "browse_root": str(cyclic_files[0]).rsplit("/", 1)[0],
        },
    ).json()
    result = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": preview["tickets"],
            "parent_external_id": batch_parent,
        },
    )
    assert result.status_code == 400
    detail = result.json()["detail"].lower()
    assert "depend" in detail, detail
    assert "tc-9.1" in detail or "tc-9.2" in detail, detail


def test_the_convergence_loop_terminates_on_a_self_referential_file(
    client: TestClient, tmp_path, monkeypatch, batch_parent: str
):
    """R6. A one-item cycle is the tightest version of the same trap.

    Also the determinism check for the loop's bound: a resolver that deferred
    while ANY ref was unresolved — rather than only while a still-pending item
    could satisfy it — spins here instead of stopping.
    """
    root = tmp_path / "self"
    root.mkdir()
    (root / "TC-9.3-loop.md").write_text(
        "# Loop\n\n## Context\n\nMe.\n\n## Dependencies\n\n- TC-9.3 (itself)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": [str(root / "TC-9.3-loop.md")],
            "browse_root": str(root),
        },
    ).json()
    result = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": preview["tickets"],
            "parent_external_id": batch_parent,
        },
    )
    assert result.status_code == 400, result.text


def test_importing_the_corpus_twice_is_refused_rather_than_duplicated(
    imported_here: dict, client: TestClient, corpus_paths: list[str], batch_parent: str
):
    """X1, generalised. A second run of the same corpus must not silently
    create 56 more tickets over the first 56.

    The existing `_reject_taken_supplied_id` guard is what answers this; the
    test is here because the criterion's whole point is that a re-import of a
    ported backlog is the dangerous operation.
    """
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": corpus_paths,
            "browse_root": str(CORPUS),
        },
    ).json()
    again = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": preview["tickets"],
            "parent_external_id": batch_parent,
        },
    )
    assert again.status_code == 400, again.text
    assert again.json()["detail"]
