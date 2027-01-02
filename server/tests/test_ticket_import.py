import textwrap

from fastapi.testclient import TestClient
from loregarden.config import settings


def _capability_id(client: TestClient) -> str:
    for ticket in client.get("/api/tickets?workspace=loregarden").json():
        if ticket["work_item_type"] == "capability":
            return ticket["id"]
    raise AssertionError("capability not found")


def _sample_md(*, external_id: str = "99-import-md", title: str = "Imported from markdown") -> str:
    return textwrap.dedent(
        f"""\
        # TICKET: {external_id}
        Title: {title}
        Work item type: task
        Parent ticket: existing-cap

        ---

        ## Description
        Parsed from markdown import.

        ---

        ## Acceptance Criteria
        - First criterion
        - Second criterion
        """
    )


def test_preview_markdown_ticket(client: TestClient):
    res = client.post(
        "/api/tickets/import/preview",
        json={
            "workspace_slug": "loregarden",
            "files": [{"name": "ticket.md", "content": _sample_md()}],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["show_preview"] is True
    assert body["formats"] == ["md"]
    assert body["tickets"][0]["title"] == "Imported from markdown"
    assert body["tickets"][0]["acceptance_criteria"] == ["First criterion", "Second criterion"]


def test_preview_json_ticket_array(client: TestClient):
    res = client.post(
        "/api/tickets/import/preview",
        json={
            "workspace_slug": "loregarden",
            "files": [
                {
                    "name": "tickets.json",
                    "content": '[{"title":"JSON task","work_item_type":"task","parent_external_id":"ignored"}]',
                }
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["show_preview"] is True
    assert body["formats"] == ["json"]
    assert "preview_markdown" in body["tickets"][0]
    assert body["tickets"][0]["preview_markdown"].startswith("# TICKET:")


def test_preview_yaml_multiple_tickets_hides_preview(client: TestClient):
    res = client.post(
        "/api/tickets/import/preview",
        json={
            "workspace_slug": "loregarden",
            "files": [
                {
                    "name": "tickets.yaml",
                    "content": textwrap.dedent(
                        """\
                        tickets:
                          - title: YAML one
                            work_item_type: milestone
                          - title: YAML two
                            work_item_type: milestone
                        """
                    ),
                }
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert body["show_preview"] is False
    assert body["formats"] == ["yaml"]


def test_preview_multiple_md_files_shows_preview(client: TestClient):
    res = client.post(
        "/api/tickets/import/preview",
        json={
            "workspace_slug": "loregarden",
            "files": [
                {"name": "a.md", "content": _sample_md(external_id="a", title="Ticket A")},
                {"name": "b.md", "content": _sample_md(external_id="b", title="Ticket B")},
            ],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert body["show_preview"] is True


def test_import_json_ticket(client: TestClient):
    parent_id = _capability_id(client)
    parent = next(
        ticket
        for ticket in client.get("/api/tickets?workspace=loregarden").json()
        if ticket["id"] == parent_id
    )
    res = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": [
                {
                    "title": "Imported JSON task",
                    "work_item_type": "task",
                    "description": "From import endpoint",
                    "acceptance_criteria": ["Works end to end"],
                    "priority": 2,
                    "parent_external_id": parent["external_id"],
                    "source_format": "json",
                    "source_label": "import.json",
                }
            ],
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["created_count"] == 1
    assert len(body["ticket_ids"]) == 1

    detail = client.get(f"/api/tickets/{body['ticket_ids'][0]}").json()
    assert detail["title"] == "Imported JSON task"
    assert detail["parent_ticket_id"] == parent_id
    assert detail["acceptance_criteria"] == ["Works end to end"]


def test_import_batch_with_parent_external_id(client: TestClient):
    milestone_id = next(
        ticket["id"]
        for ticket in client.get("/api/tickets?workspace=loregarden").json()
        if ticket["work_item_type"] == "milestone"
    )
    res = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": [
                {
                    "title": "Imported feature",
                    "acceptance_criteria": ["It works."],
                    "work_item_type": "feature",
                    "external_id": "import-feature-01",
                    "parent_ticket_id": milestone_id,
                },
                {
                    "title": "Imported capability",
                    "acceptance_criteria": ["It works."],
                    "work_item_type": "capability",
                    "external_id": "import-cap-01",
                    "parent_external_id": "import-feature-01",
                },
            ],
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["created_count"] == 2


def test_import_requires_parent(client: TestClient):
    res = client.post(
        "/api/tickets/import",
        json={
            "workspace_slug": "loregarden",
            "tickets": [
                {
                    "title": "Orphan import",
                    "acceptance_criteria": ["It works."],
                    "work_item_type": "task",
                }
            ],
        },
    )
    assert res.status_code == 400
    assert "parent" in res.json()["detail"].lower()


def test_preview_ticket_import_paths(client: TestClient, tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(settings, "browse_root", str(tmp_path))

    parent_id = _capability_id(client)
    parent = next(
        ticket
        for ticket in client.get("/api/tickets?workspace=loregarden").json()
        if ticket["id"] == parent_id
    )

    ticket_path = tmp_path / "import-task.json"
    ticket_path.write_text(
        json.dumps(
            {
                "title": "Path import task",
                "acceptance_criteria": ["It works."],
                "work_item_type": "task",
                "parent_external_id": parent["external_id"],
            }
        ),
        encoding="utf-8",
    )
    res = client.post(
        "/api/tickets/import/preview-paths",
        json={
            "workspace_slug": "loregarden",
            "file_paths": [str(ticket_path)],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["tickets"][0]["title"] == "Path import task"


# ---------------------------------------------------------------------------
# lg-carry-product-3281 — the preview stops answering "does this item have a
# parent?"
#
# `importDraftIssues` on the client answers that question live, from the draft
# the operator is editing. The preview answered it once, at parse time, and the
# answer could not follow an edit — so it was only ever shown at the moment it
# had become false. These pin that the preview makes no such statement, that
# the parser's own non-fatal channel survives, and that the sentence is taught
# nowhere.
# ---------------------------------------------------------------------------


def _parentless_md(*, external_id: str, title: str, work_item_type: str = "task") -> str:
    """A file naming no parent — the shape every file in the real corpus has."""
    return textwrap.dedent(
        f"""\
        # TICKET: {external_id}
        Title: {title}
        Work item type: {work_item_type}

        ---

        ## Description
        Parsed from markdown import.
        """
    )


def _preview(client: TestClient, files: list[dict[str, str]]) -> dict:
    res = client.post(
        "/api/tickets/import/preview",
        json={"workspace_slug": "loregarden", "files": files},
    )
    assert res.status_code == 200
    return res.json()


def test_preview_makes_no_parent_statement_for_parentless_non_milestone_items(
    client: TestClient,
):
    """Criterion 2 — a parsed corpus of parentless tasks warns about nothing.

    The corpus's own shape, scaled down: every file is a task and no file names
    a parent. Before the fix this returned one warning per file.
    """
    body = _preview(
        client,
        [
            {
                "name": f"TC-0.{n}-enumerate-failure-modes.md",
                "content": _parentless_md(external_id=f"tc-0-{n}", title=f"Failure mode {n}"),
            }
            for n in range(1, 4)
        ],
    )

    assert body["warnings"] == []
    # The items are still enriched: deleting the statement must not cost the
    # preview its markdown or turn a clean parse into an error.
    assert body["errors"] == []
    assert body["total"] == 3
    assert all(ticket["preview_markdown"].strip() for ticket in body["tickets"])


def test_preview_makes_no_parent_statement_for_a_parentless_initiative(client: TestClient):
    """Criterion 2 — the emitter's *second*, independent error.

    The server asked `work_item_type != MILESTONE`; the client asks
    `!isRootType`, which is initiative OR milestone. So a parentless initiative
    drew a preview warning that the card and the blocker list both correctly
    refuse to make. A fix that only narrowed the sentence, or only filtered it
    client-side by label, would leave this one standing.
    """
    body = _preview(
        client,
        [
            {
                "name": "carry-the-product.md",
                "content": _parentless_md(
                    external_id="tc-init",
                    title="Carry the product",
                    work_item_type="initiative",
                ),
            }
        ],
    )

    assert body["warnings"] == []
    assert body["errors"] == []
    assert body["tickets"][0]["work_item_type"] == "initiative"


def test_preview_still_carries_a_parse_time_warning(client: TestClient, monkeypatch):
    """Criterion 3, server half — the channel survives; only the emitter goes.

    `"warnings": []` hardcoded in the response would satisfy both tests above
    while quietly taking the Notes field with it. `ParsedImportBatch.warnings`
    has zero producers at this HEAD, so the parser is stood in for at the one
    seam the service reads it through — the assertion is on what the response
    carries, not on the call.
    """
    from loregarden.services.tickets import ticket_import, ticket_import_service

    real = ticket_import_service.parse_import_files

    def parse_with_a_note(sources):
        parsed = real(sources)
        parsed.warnings.append("two files declare no title")
        return parsed

    monkeypatch.setattr(ticket_import_service, "parse_import_files", parse_with_a_note)
    assert isinstance(ticket_import.ParsedImportBatch().warnings, list)

    body = _preview(
        client,
        [
            {
                "name": "TC-0.1-enumerate-failure-modes.md",
                "content": _parentless_md(external_id="tc-0-1", title="Failure mode 1"),
            }
        ],
    )

    assert body["warnings"] == ["two files declare no title"]


def test_the_deleted_parent_sentence_is_taught_nowhere(client: TestClient):
    """Criterion 2, last clause — five teaching sites, counted from the field.

    A sentence nothing emits, still pinned by a green fixture and still
    asserted by two comments, is a false guarantee: the next author reads it as
    a live channel and re-adds the emitter. Comments and test fixtures count.
    """
    from pathlib import Path

    from tests.repo_paths import OWN_CHECKOUT_ROOT

    sentence = "import will fail unless parent is set"
    roots = (
        OWN_CHECKOUT_ROOT / "server" / "loregarden",
        OWN_CHECKOUT_ROOT / "client" / "src",
    )
    suffixes = {".py", ".ts", ".tsx"}

    offenders: list[str] = []
    for root in roots:
        assert root.is_dir(), f"{root} is not a directory — the scan would pass vacuously"
        for path in root.rglob("*"):
            if path.suffix not in suffixes or not path.is_file():
                continue
            if sentence in path.read_text(encoding="utf-8"):
                offenders.append(str(Path(path).relative_to(OWN_CHECKOUT_ROOT)))

    assert offenders == [], f"the deleted sentence is still taught in: {offenders}"
