"""Dependency refs, provenance and the batch parent, on small fixtures.

The 56-file corpus answers acceptance criterion 1 whole in
`test_tinkercg_backlog_import.py`. This module holds the cases that corpus
cannot reach: refs spelled in a different case from their target, a file
browsed from outside the root it was selected under, a batch parent meeting an
item that already has one, and the partial-import path. Small fixtures, one
behaviour each.
"""

from __future__ import annotations

import textwrap

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.models.domain import Ticket, TicketDependency
from sqlmodel import Session, select


def _capability_external_id(client: TestClient) -> str:
    for ticket in client.get("/api/tickets?workspace=loregarden").json():
        if ticket["work_item_type"] == "capability":
            return str(ticket["external_id"])
    raise AssertionError("capability not found")


@pytest.fixture(name="parent_ext")
def parent_ext_fixture(client: TestClient) -> str:
    return _capability_external_id(client)


def _md(title: str, deps: list[str]) -> str:
    lines = "\n".join(f"- {dep}" for dep in deps) or "None"
    return textwrap.dedent(
        f"""\
        # {title}

        ## Context

        Body for {title}.

        ## Acceptance Criteria

        - It works.

        ## Dependencies

        {{deps}}
        """
    ).replace("{deps}", lines)


def _write(root, name: str, title: str, deps: list[str]) -> str:
    path = root / name
    path.write_text(_md(title, deps), encoding="utf-8")
    return str(path)


def _import(client: TestClient, paths: list[str], *, browse_root: str, parent: str | None):
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": paths,
            "browse_root": browse_root,
        },
    )
    assert preview.status_code == 200, preview.text
    body = {"workspace_slug": "loregarden", "tickets": preview.json()["tickets"]}
    if parent is not None:
        body["parent_external_id"] = parent
    result = client.post("/api/tickets/import", json=body)
    return preview.json(), result


def _tc_edges(session: Session) -> set[tuple[str, str]]:
    legacy = {
        t.id: (t.legacy_external_id or "").lower() for t in session.exec(select(Ticket)).all()
    }
    return {
        (legacy.get(e.ticket_id, ""), legacy.get(e.depends_on_ticket_id, ""))
        for e in session.exec(select(TicketDependency)).all()
        if legacy.get(e.ticket_id, "").startswith("tc-")
    }


# ---------------------------------------------------------------------------
# R6 — matching is case-insensitive
# ---------------------------------------------------------------------------


def test_a_ref_spelled_in_another_case_still_becomes_an_edge(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R6/X2. The single defect that turns 40 edges into 0 while reporting
    success.

    `create_ticket` lower-cases a supplied id into `legacy_external_id`
    (ticket_service.py:240), so `external_to_id` is keyed in lower case while
    the ref arrives as the file wrote it. A ref deliberately spelled in a THIRD
    case (`tc-7.1`) proves the match folds both sides, not just the index.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.1-base.md", "Base", []),
        _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["tc-7.1 (lower-cased ref)"]),
    ]
    preview, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)

    assert result.status_code == 201, result.text
    assert preview["edge_count"] == 1
    assert preview["outside_workspace_count"] == 0
    assert result.json()["edges_created"] == 1
    with Session(isolated_db) as session:
        assert _tc_edges(session) == {("tc-7.2", "tc-7.1")}


def test_a_case_folded_ref_is_not_classified_as_outside_the_workspace(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R6 + R10. The preview's classifier folds case too.

    A resolver that folded only at write time would report
    `Outside this workspace` on a ref that then becomes an edge — the Summary
    disagreeing with what the import does.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.1-base.md", "Base", []),
        _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["TC-7.1 (base)"]),
    ]
    preview, _ = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    resolutions = {
        dep["ref"]: dep["resolution"] for item in preview["tickets"] for dep in item["depends_on"]
    }
    assert resolutions == {"TC-7.1": "in_batch"}


def test_a_prerequisite_that_cannot_be_created_leaves_no_committed_dependent(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R6/X3. Pre-validation, checked where it actually bites.

    `TC-7.1` is given 13 acceptance criteria, over `MAX_ACCEPTANCE_CRITERIA`,
    so its own creation is refused. `TC-7.2` waits on it. The dependent must
    not be committed with its edge silently missing — which is exactly what
    happens when `add_dependency` is left to raise after the commit.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    criteria = "\n".join(f"- Criterion {n}" for n in range(1, 14))
    (tmp_path / "TC-7.1-base.md").write_text(
        f"# Base\n\n## Acceptance Criteria\n\n{criteria}\n\n## Dependencies\n\nNone\n",
        encoding="utf-8",
    )
    paths = [
        str(tmp_path / "TC-7.1-base.md"),
        _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["TC-7.1 (base)"]),
    ]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)

    with Session(isolated_db) as session:
        landed = {
            (t.legacy_external_id or "").lower()
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").startswith("tc-7.")
        }
        edges = _tc_edges(session)
    assert "tc-7.2" not in landed, "the dependent was committed without its prerequisite"
    assert edges == set()
    assert result.status_code == 400, result.text


# ---------------------------------------------------------------------------
# R7 — the batch parent is a default, never an override
# ---------------------------------------------------------------------------


def test_the_batch_parent_is_applied_to_items_with_no_parent_of_their_own(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R7. Without it, `validate_parent_assignment` refuses every parentless
    task and the criterion could only be met by hand-decorating each item."""
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [_write(tmp_path, "TC-7.1-base.md", "Base", [])]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert result.status_code == 201, result.text

    with Session(isolated_db) as session:
        parent = next(t for t in session.exec(select(Ticket)).all() if t.external_id == parent_ext)
        child = next(
            t
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").lower() == "tc-7.1"
        )
        assert child.parent_ticket_id == parent.id


def test_the_batch_parent_never_overrides_an_item_that_names_its_own(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R7. A default, not an override.

    Kills the one-line version that assigns `parent_external_id` to every item:
    the per-card parent an operator chose in the confirm modal would be
    silently discarded for the whole batch.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    other = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "Another capability",
            "acceptance_criteria": ["It works."],
            "work_item_type": "capability",
            "parent_ticket_id": next(
                t["id"]
                for t in client.get("/api/tickets?workspace=loregarden").json()
                if t["work_item_type"] == "feature"
            ),
        },
    )
    assert other.status_code in (200, 201), other.text
    own_parent = other.json()["external_id"]

    paths = [_write(tmp_path, "TC-7.1-base.md", "Base", [])]
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": paths,
            "browse_root": str(tmp_path),
        },
    ).json()
    tickets = [{**preview["tickets"][0], "parent_external_id": own_parent}]
    result = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": tickets,
            "parent_external_id": parent_ext,
        },
    )
    assert result.status_code == 201, result.text

    with Session(isolated_db) as session:
        child = next(
            t
            for t in session.exec(select(Ticket)).all()
            if (t.legacy_external_id or "").lower() == "tc-7.1"
        )
        chosen = next(t for t in session.exec(select(Ticket)).all() if t.external_id == own_parent)
        assert child.parent_ticket_id == chosen.id


def test_a_parentless_batch_with_no_batch_parent_is_still_refused(
    client: TestClient, tmp_path, monkeypatch
):
    """R7. The default is absent, so today's refusal stands — the new field
    must not quietly make parentless tasks legal."""
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [_write(tmp_path, "TC-7.1-base.md", "Base", [])]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=None)
    assert result.status_code == 400
    assert "parent" in result.json()["detail"].lower()


# ---------------------------------------------------------------------------
# R4 — the source path reaches the parser, and reads one way
# ---------------------------------------------------------------------------


def test_the_display_path_is_relative_to_the_browsed_root_through_subdirectories(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R4 + UI-PROVENANCE. A nested file shows its path, not its basename.

    56 files in one directory all give the same basename, which is the failure
    UI-PROVENANCE names; a nested file is where the two rules visibly differ.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    nested = tmp_path / "backlog" / "sprint-1"
    nested.mkdir(parents=True)
    paths = [_write(nested, "TC-7.1-base.md", "Base", [])]
    preview, _ = _import(client, paths, browse_root=str(tmp_path / "backlog"), parent=parent_ext)
    item = preview["tickets"][0]
    assert item["source_relative_path"] == "sprint-1/TC-7.1-base.md"
    assert item["source_path"] == paths[0]


def test_a_file_outside_the_browsed_root_falls_back_to_its_absolute_path(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R4/X6. The fallback is the ABSOLUTE path — never a basename.

    Two rules, not three: a basename fallback is the drift this requirement
    exists to forbid, and it reads as a real relative path to anyone looking.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "browsed").mkdir()
    paths = [_write(tmp_path / "elsewhere", "TC-7.1-base.md", "Base", [])]
    preview, _ = _import(client, paths, browse_root=str(tmp_path / "browsed"), parent=parent_ext)
    item = preview["tickets"][0]
    assert item["source_relative_path"] == paths[0]
    assert item["source_path"] == paths[0]


def test_an_absent_browse_root_still_yields_an_absolute_display_path(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R4. `browse_root` defaults to `""`, so every existing caller keeps
    working — and gets the absolute path rather than a crash or a basename."""
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    path = _write(tmp_path, "TC-7.1-base.md", "Base", [])
    res = client.post(
        "/api/tickets/import/preview-paths",
        json={"workspace_slug": "loregarden", "file_paths": [path]},
    )
    assert res.status_code == 200, res.text
    item = res.json()["tickets"][0]
    assert item["source_path"] == path
    assert item["source_relative_path"] == path


def test_a_browse_root_outside_the_browse_scope_is_refused(
    client: TestClient, tmp_path, monkeypatch
):
    """R4. `browse_root` is scope-checked like the files it is compared against.

    An unchecked root is a path an API caller supplies and the server echoes
    into a stored ticket's provenance; the files already get this check.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path / "allowed"))
    (tmp_path / "allowed").mkdir()
    path = _write(tmp_path / "allowed", "TC-7.1-base.md", "Base", [])
    res = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": [path],
            "browse_root": str(tmp_path),
        },
    )
    assert res.status_code == 400, res.text


# ---------------------------------------------------------------------------
# R8 — a line naming nothing here is kept and counted, never an error
# ---------------------------------------------------------------------------


def test_an_item_whose_only_ref_is_foreign_imports_cleanly(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R8/X4. The narrowest version of the batch-wide trap."""
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [_write(tmp_path, "TC-7.1-base.md", "Base", ["adam Sprint 1 (user model)"])]
    preview, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)

    assert preview["errors"] == []
    assert preview["outside_workspace_count"] == 1
    assert result.status_code == 201, result.text
    body = result.json()
    assert body["errors"] == []
    assert body["edges_created"] == 0
    assert body["unresolved_refs"] == ["TC-7.1-base.md → adam Sprint 1"]
    assert body["source_files"][0]["complete"] is True


def test_a_foreign_ref_is_counted_once_per_line_not_once_per_marker(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R8 + R10. The corpus names `muse Sprint 10` on six files; the Summary
    says how many LINES, so de-duplicating by marker under-reports it."""
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.1-base.md", "Base", ["muse Sprint 10 (copy)"]),
        _write(tmp_path, "TC-7.2-two.md", "Two", ["muse Sprint 10 (copy)"]),
    ]
    preview, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert preview["dependency_line_count"] == 2
    assert preview["outside_workspace_count"] == 2
    assert sorted(result.json()["unresolved_refs"]) == [
        "TC-7.1-base.md → muse Sprint 10",
        "TC-7.2-two.md → muse Sprint 10",
    ]


def test_a_batch_with_no_dependency_lines_reports_zeroes_not_absent_fields(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R9/R10. The empty case: `0` and `[]`, present on every response.

    A field that appears only when non-empty makes the client guess, which is
    where `undefined` renders as `NaN items`.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [_write(tmp_path, "TC-7.1-base.md", "Base", [])]
    preview, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert preview["dependency_line_count"] == 0
    assert preview["edge_count"] == 0
    assert preview["outside_workspace_count"] == 0
    assert preview["tickets"][0]["depends_on"] == []
    body = result.json()
    assert body["edges_created"] == 0
    assert body["unresolved_refs"] == []
    assert len(body["source_files"]) == 1


# ---------------------------------------------------------------------------
# R9 — the partial path carries the same list
# ---------------------------------------------------------------------------


def test_a_partial_import_still_reports_what_each_source_file_became(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R9. The partial path carries `source_files`, with the failures named.

    The step that reports leftovers is the one an operator reaches when
    something went wrong; a result shape that exists only on the clean path
    leaves them with errors and no account of the files.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    criteria = "\n".join(f"- Criterion {n}" for n in range(1, 14))
    (tmp_path / "TC-7.1-base.md").write_text(
        f"# Base\n\n## Acceptance Criteria\n\n{criteria}\n\n## Dependencies\n\nNone\n",
        encoding="utf-8",
    )
    paths = [
        str(tmp_path / "TC-7.1-base.md"),
        _write(tmp_path, "TC-7.2-fine.md", "Fine", []),
    ]
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": paths,
            "browse_root": str(tmp_path),
        },
    ).json()

    # Imported ONCE, through the service, because the result body is what the
    # endpoint's 400 is built from and the HTTP detail is only a join of
    # `errors`. The first draft of this test posted to `/api/tickets/import`
    # first and then re-imported the same batch directly: a partial import
    # commits the items that succeeded (api/tickets.py's 400 is a report, not a
    # rollback), so the second run was refused by `_reject_taken_supplied_id`
    # for a duplicate `tc-7.2` and the payload under test was never produced.
    # That the endpoint reports 400 at all is pinned by
    # `test_a_prerequisite_that_cannot_be_created_leaves_no_committed_dependent`.
    from loregarden.models.domain import TicketImportItem
    from loregarden.services.tickets.ticket_import_service import TicketImportService

    with Session(isolated_db) as session:
        fresh = TicketImportService(session).import_tickets(
            workspace_slug="loregarden",
            tickets=[TicketImportItem(**item) for item in preview["tickets"]],
            parent_external_id=parent_ext,
        )
    assert fresh.errors, "the over-cap item should be refused"
    assert len(fresh.source_files) == 2
    bad = next(f for f in fresh.source_files if f.source_relative_path == "TC-7.1-base.md")
    good = next(f for f in fresh.source_files if f.source_relative_path == "TC-7.2-fine.md")
    assert bad.complete is False
    assert bad.incomplete_reason, "an incomplete file must say what is missing"
    assert bad.ticket_ids == []
    assert good.complete is True
    assert good.incomplete_reason == ""


def test_complete_is_about_edges_too_not_merely_the_absence_of_errors(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R9. `complete` means created AND every in-workspace ref became an edge.

    Kills `complete = not errors`, which reads true for a file whose ticket
    landed and whose edge silently did not. Asserted by agreement between the
    per-file figure and the batch total, which that defect breaks.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.1-base.md", "Base", []),
        _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["TC-7.1 (base)"]),
    ]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert result.status_code == 201, result.text
    body = result.json()
    dependent = next(
        f for f in body["source_files"] if f["source_relative_path"] == "TC-7.2-dependent.md"
    )
    assert dependent["edges_created"] == 1
    assert dependent["complete"] is True
    assert sum(f["edges_created"] for f in body["source_files"]) == body["edges_created"]


def test_source_files_are_ordered_by_source_filename_ascending(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R9 + UI-VOLUME. One order, stated, so the result and the preview agree.

    Fixture names are deliberately created out of order, so a service that
    returned creation order — which the convergence loop makes
    dependency-first, not alphabetical — fails here.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.3-last.md", "Last", ["TC-7.1 (base)"]),
        _write(tmp_path, "TC-7.1-base.md", "Base", []),
        _write(tmp_path, "TC-7.2-middle.md", "Middle", ["TC-7.1 (base)"]),
    ]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert result.status_code == 201, result.text
    assert [f["source_relative_path"] for f in result.json()["source_files"]] == [
        "TC-7.1-base.md",
        "TC-7.2-middle.md",
        "TC-7.3-last.md",
    ]


# ---------------------------------------------------------------------------
# R6 — one writer for edges, one index for refs
# ---------------------------------------------------------------------------


def test_each_edge_is_written_exactly_once(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """R6. Edges go through `create_ticket(depends_on=…)` and nowhere else.

    A second write path (a manual `add_dependency` sweep after the loop, or a
    retry of a deferred item that already landed) shows up as a duplicate row
    rather than as a wrong pair set, so the pair-set assertions cannot see it.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [
        _write(tmp_path, "TC-7.1-base.md", "Base", []),
        _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["TC-7.1 (base)", "TC-7.1 (again)"]),
    ]
    _, result = _import(client, paths, browse_root=str(tmp_path), parent=parent_ext)
    assert result.status_code == 201, result.text

    with Session(isolated_db) as session:
        rows = [
            e
            for e in session.exec(select(TicketDependency)).all()
            if (session.get(Ticket, e.ticket_id).legacy_external_id or "").startswith("tc-7.")
        ]
    assert len(rows) == 1, "one relation, one row, however many lines name it"


def test_the_same_batch_imports_identically_whatever_order_the_files_arrive_in(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str, isolated_db
):
    """Determinism. The convergence loop must not depend on input order.

    The dependent is listed FIRST here, so it is deferred on round one; the
    edges and the result must match the order-friendly case exactly.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    base = _write(tmp_path, "TC-7.1-base.md", "Base", [])
    dependent = _write(tmp_path, "TC-7.2-dependent.md", "Dependent", ["TC-7.1 (base)"])
    _, result = _import(client, [dependent, base], browse_root=str(tmp_path), parent=parent_ext)
    assert result.status_code == 201, result.text
    assert result.json()["edges_created"] == 1
    with Session(isolated_db) as session:
        assert _tc_edges(session) == {("tc-7.2", "tc-7.1")}


def test_a_quick_created_container_is_not_reported_as_a_source_file(
    client: TestClient, tmp_path, monkeypatch, parent_ext: str
):
    """R9/UI-RESULT. `Source files now in loregarden` lists files, one per file.

    The confirm step's `+ Capability` / `+ Milestone` controls append an item
    carrying `source_format: "quick"` and `source_label: "(quick create)"` with
    no path at all — and on the real corpus that control is the only way to
    satisfy the parent rule, so every real import of it carries one. The report
    keys its ledger on `source_path or source_label`, so that container becomes
    a 57th "source file": the result step lists `(quick create)` under a heading
    that answers "which of my files can I delete?", and its subtitle counts 57
    source files for 56 files.
    """
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    paths = [_write(tmp_path, "TC-9.1-only-file.md", "Only file", [])]
    preview = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": paths,
            "browse_root": str(tmp_path),
        },
    )
    assert preview.status_code == 200, preview.text
    tickets = preview.json()["tickets"]
    tickets.append(
        {
            "title": "Quick capability",
            "work_item_type": "capability",
            "external_id": "c-quick-capability",
            "description": "",
            "acceptance_criteria": ["It works."],
            "priority": 3,
            "milestone": "",
            "parent_external_id": _feature_external_id(client),
            "source_format": "quick",
            "source_label": "(quick create)",
        }
    )
    result = client.post(
        "/api/tickets/import",
        json={"workspace_slug": "loregarden", "tickets": tickets, "parent_external_id": parent_ext},
    )
    assert result.status_code == 201, result.text
    source_files = result.json()["source_files"]
    assert [f["source_relative_path"] for f in source_files] == ["TC-9.1-only-file.md"]


def _feature_external_id(client: TestClient) -> str:
    for ticket in client.get("/api/tickets?workspace=loregarden").json():
        if ticket["work_item_type"] == "feature":
            return str(ticket["external_id"])
    raise AssertionError("feature not found")
