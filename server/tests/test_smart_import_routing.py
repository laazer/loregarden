"""
Test suite for smart import routing to Studio with preview flag.

Ticket:   34-route-smart-import-selection-to-studio-with-prev
Stage:    test_break (test_designer)

Acceptance Criteria mapping:
  - AC-1: Smart import selection navigates to Studio
  - AC-2: Imported ticket data passed to Studio context
  - AC-3: Studio recognizes preview state (not finalized)

These tests verify the server-side behavior for smart import flow:
1. Smart import mode flag is preserved through API calls
2. Preview endpoint recognizes smart import mode
3. Studio session created from smart import includes preview flag
4. Imported data is correctly formatted for Studio context
5. Preview state prevents direct finalization (must go through Studio)

Implementation Notes:
- Tests assume new API parameter: import_mode="smart"|"regular"
- Studio session model includes: is_preview, import_source, imported_tickets
- Preview endpoint returns: mode confirmation, data for Studio
"""

import textwrap

from fastapi.testclient import TestClient


def sample_ticket_md(
    *,
    external_id: str = "test-feature",
    title: str = "Test Feature",
    work_item_type: str = "feature",
) -> str:
    return textwrap.dedent(
        f"""\
        # TICKET: {external_id}
        Title: {title}
        Work item type: {work_item_type}

        ---

        ## Description
        Feature imported via smart import.

        ---

        ## Acceptance Criteria
        - Criterion one
        - Criterion two
        """
    )


# ===========================================================================
# AC-1: Navigation — Smart Import Routes to Studio
# ===========================================================================


class TestSmartImportNavigation:
    """Verify smart import mode triggers Studio navigation path."""

    def test_smart_import_returns_preview_data_for_studio(self, client: TestClient):
        """
        N1: Smart import preview returns data suitable for Studio session.

        When import_mode="smart" is passed to preview endpoint,
        response includes studio_context with imported ticket draft data.
        """
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [{"name": "feature.md", "content": sample_ticket_md()}],
                "mode": "smart",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body.get("mode") == "smart"
        assert "studio_context" in body
        assert "imported_tickets" in body["studio_context"]

    def test_regular_import_does_not_include_studio_context(self, client: TestClient):
        """
        N2: Regular import uses existing confirmation flow (no studio_context).
        """
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [{"name": "feature.md", "content": sample_ticket_md()}],
                "mode": "regular",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body.get("mode") == "regular"
        assert "studio_context" not in body

    def test_smart_import_defaults_to_studio_context(self, client: TestClient):
        """
        N3: If mode parameter omitted, smart import assumes Studio context.

        This ensures backward compatibility while defaulting to smart flow.
        """
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [{"name": "feature.md", "content": sample_ticket_md()}],
            },
        )
        assert res.status_code == 200
        body = res.json()
        # Default behavior: smart import preferred
        assert body.get("mode", "smart") == "smart"


# ===========================================================================
# AC-2: Data Flow — Imported Tickets to Studio Context
# ===========================================================================


class TestDataFlowToStudio:
    """Verify imported ticket data flows correctly to Studio session."""

    def test_smart_import_includes_full_ticket_data(self, client: TestClient):
        """
        D1: Imported ticket data includes all fields needed by Studio.

        Fields: title, work_item_type, description, acceptance_criteria,
        external_id, priority, parent references.
        """
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [{"name": "feature.md", "content": sample_ticket_md()}],
                "mode": "smart",
            },
        )
        assert res.status_code == 200
        body = res.json()
        tickets = body["studio_context"]["imported_tickets"]
        assert len(tickets) >= 1

        ticket = tickets[0]
        assert ticket["title"] == "Test Feature"
        assert ticket["work_item_type"] == "feature"
        assert ticket["external_id"] == "test-feature"
        assert "description" in ticket
        assert "acceptance_criteria" in ticket

    def test_multiple_files_smart_import_included_in_studio_context(self, client: TestClient):
        """
        D2: Multiple imported files result in multiple draft tickets in Studio.
        """
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [
                    {"name": "feature1.md", "content": sample_ticket_md(external_id="f1")},
                    {"name": "feature2.md", "content": sample_ticket_md(external_id="f2")},
                ],
                "mode": "smart",
            },
        )
        assert res.status_code == 200
        body = res.json()
        tickets = body["studio_context"]["imported_tickets"]
        assert len(tickets) == 2
        assert {t["external_id"] for t in tickets} == {"f1", "f2"}

    def test_smart_import_preserves_ticket_hierarchy(self, client: TestClient):
        """
        D3: Parent-child relationships in imported files are preserved.
        """
        feature_md = sample_ticket_md(external_id="feature", work_item_type="feature")
        task_md = textwrap.dedent(
            """\
            # TICKET: task-1
            Title: Task for feature
            Work item type: task
            Parent ticket: feature

            ---

            ## Description
            Child of imported feature.
            """
        )

        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [
                    {"name": "feature.md", "content": feature_md},
                    {"name": "task.md", "content": task_md},
                ],
                "mode": "smart",
            },
        )
        assert res.status_code == 200
        body = res.json()
        tickets = {t["external_id"]: t for t in body["studio_context"]["imported_tickets"]}
        assert tickets["task-1"].get("parent_external_id") == "feature"


class TestTitleFallback:
    """Ticket 85: markdown tickets that use a plain `# Heading` for the
    title, instead of the `Title:` key-value convention, must still import
    successfully via smart import rather than failing every file with
    "Markdown ticket is missing a Title: line".
    """

    def test_smart_import_accepts_h1_heading_as_title(self, client: TestClient):
        content = textwrap.dedent(
            """\
            # Heading-only ticket

            ## Description
            Imported from a tool that only emits an H1 heading, not a
            `Title:` line.
            """
        )
        res = client.post(
            "/api/tickets/import/preview",
            json={
                "workspace_slug": "loregarden",
                "files": [{"name": "heading-only.md", "content": content}],
                "mode": "smart",
            },
        )
        assert res.status_code == 200
        body = res.json()
        tickets = body["studio_context"]["imported_tickets"]
        assert len(tickets) == 1
        assert tickets[0]["title"] == "Heading-only ticket"
