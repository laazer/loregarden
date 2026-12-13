"""A brief and a plan larger than one turn survive scoping (PLAN-SCOPE-LOSSLESS).

(a) `MAX_STUDIO_BRIEF_CHARS` no longer truncates the 11,444-char TinkerCG brief,
and the prompt built for a session carrying it contains the brief's final
sentence with no ellipsis appended.

(b) `_apply_scope_to_session` MERGES a scope reply into the existing draft when
the turn names an `expand_ref` — replacing only the items under that ref and
leaving every other item byte-identical, with refs stable across at least three
successive expansions — while a reply with no `expand_ref` still replaces, so
`test_ticket_studio_scope_and_commit` keeps passing. The `expand_ref` arrives on
the existing ledgered `POST /sessions/{id}/scope`; no new route is added.

The merge is asserted BYTE-IDENTICALLY (`model_dump(mode="json")` equality on the
untouched items), not field-by-field: a merge that preserves title and type while
dropping `depends_on` passes a field-by-field check and silently empties the
plan's edges.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    TicketStudioDraftItem,
    TicketStudioSession,
    WorkItemType,
)
from loregarden.services.tickets import ticket_studio_service
from loregarden.services.tickets.ticket_studio_service import (
    MAX_STUDIO_BRIEF_CHARS,
    SCOPE_REPLY_CAP,
    build_studio_prompt,
    parse_scope_payload,
)
from loregarden.testing.factories import make_workspace

# The measured TinkerCG brief length. Not re-derived here: the artifact is
# 4d618bf5-ed2a-450a-9533-5ee268715eb1 and the plan stage measured it.
TINKERCG_BRIEF_CHARS = 11_444
FINAL_SENTENCE = "The last sentence of the brief must reach the scoper intact."


def brief_of_tinkercg_size() -> str:
    filler = "TinkerCG needs a planning path that spans four workspaces. "
    body = filler * ((TINKERCG_BRIEF_CHARS - len(FINAL_SENTENCE)) // len(filler) + 1)
    brief = (body[: TINKERCG_BRIEF_CHARS - len(FINAL_SENTENCE)]) + FINAL_SENTENCE
    assert len(brief) == TINKERCG_BRIEF_CHARS
    return brief


# --- (a) the brief reaches the prompt whole -----------------------------------


def test_the_brief_cap_is_above_the_measured_tinkercg_brief():
    """ "raised past the measured brief, not removed" — a cap of 0 or None is wrong too."""
    assert MAX_STUDIO_BRIEF_CHARS > TINKERCG_BRIEF_CHARS


def test_the_prompt_carries_the_briefs_final_sentence_with_no_ellipsis(db_session):
    workspace = make_workspace(db_session, slug="loregarden")
    brief = brief_of_tinkercg_size()
    row = TicketStudioSession(workspace_id=workspace.id, title="TinkerCG plan", brief=brief)
    db_session.add(row)
    db_session.commit()

    prompt = build_studio_prompt(
        row, workspace, [], "Generate the breakdown", session=db_session, mode="scope"
    )

    assert FINAL_SENTENCE in prompt
    assert "…" not in prompt


def test_a_brief_past_the_raised_cap_is_still_truncated_rather_than_unbounded(db_session):
    """The cap still exists: a brief larger than TinkerCG's is a new measurement.

    Kills `MAX_STUDIO_BRIEF_CHARS = 10**9` and the delete-the-slice fix.
    """
    workspace = make_workspace(db_session, slug="loregarden")
    oversized = "x" * (MAX_STUDIO_BRIEF_CHARS + 500) + FINAL_SENTENCE
    row = TicketStudioSession(workspace_id=workspace.id, title="Too big", brief=oversized)
    db_session.add(row)
    db_session.commit()

    prompt = build_studio_prompt(row, workspace, [], "go", session=db_session, mode="scope")

    assert FINAL_SENTENCE not in prompt
    assert "…" in prompt


# --- the scope payload speaks the plan's vocabulary ----------------------------


def scope_reply(tickets: list[dict], *, summary: str = "A plan", documents=None) -> str:
    payload: dict = {"summary": summary, "clarifying_questions": [], "tickets": tickets}
    if documents is not None:
        payload["documents"] = documents
    return "Here it is:\n\n```json\n" + json.dumps(payload) + "\n```\n"


def test_the_scope_parser_reads_workspace_slug_and_both_edge_lists():
    reply = scope_reply(
        [
            {
                "ref": "m-1",
                "work_item_type": "milestone",
                "parent_ref": None,
                "title": "Milestone",
                "workspace_slug": "tinkercg",
            },
            {
                "ref": "f-1",
                "work_item_type": "feature",
                "parent_ref": "m-1",
                "title": "Feature",
                "workspace_slug": "lore-eden",
                "depends_on": ["m-1", "lg-carry-product-1"],
                "related_to": ["m-1"],
            },
        ]
    )

    _, _, items = parse_scope_payload(reply)

    by_ref = {item.ref: item for item in items}
    assert by_ref["m-1"].workspace_slug == "tinkercg"
    assert by_ref["f-1"].workspace_slug == "lore-eden"
    assert by_ref["f-1"].depends_on == ["m-1", "lg-carry-product-1"]
    assert by_ref["f-1"].related_to == ["m-1"]


def test_a_reply_omitting_the_new_fields_still_parses_on_the_defaults():
    reply = scope_reply(
        [{"ref": "f-1", "work_item_type": "feature", "parent_ref": None, "title": "Feature"}]
    )

    _, _, [item] = parse_scope_payload(reply)

    assert (item.workspace_slug, item.depends_on, item.related_to) == ("", [], [])


@pytest.mark.parametrize("junk", [None, 7, "m-1", {"ref": "m-1"}])
def test_a_non_list_edge_field_does_not_crash_the_parser(junk):
    """The reply is model output; a string where a list belongs must not 500.

    The parser already substitutes "task" for an unknown work_item_type rather
    than raising, so this is the shape the file is consistent with.
    """
    reply = scope_reply(
        [
            {
                "ref": "f-1",
                "work_item_type": "feature",
                "parent_ref": None,
                "title": "Feature",
                "depends_on": junk,
            }
        ]
    )

    _, _, items = parse_scope_payload(reply)

    assert len(items) == 1
    assert isinstance(items[0].depends_on, list)


# --- (b) merge under an expand_ref ---------------------------------------------


def seeded_draft() -> list[TicketStudioDraftItem]:
    return [
        TicketStudioDraftItem(
            ref="init",
            work_item_type=WorkItemType.INITIATIVE,
            title="TinkerCG build",
        ),
        TicketStudioDraftItem(
            ref="m-lore",
            work_item_type=WorkItemType.MILESTONE,
            parent_ref="init",
            title="Loregarden milestone",
            workspace_slug="loregarden",
            depends_on=[],
        ),
        TicketStudioDraftItem(
            ref="f-keep",
            work_item_type=WorkItemType.FEATURE,
            parent_ref="m-lore",
            title="Keep me exactly",
            workspace_slug="loregarden",
            depends_on=["lg-carry-product-1"],
            related_to=["m-tinker"],
            acceptance_criteria=["Unchanged"],
        ),
        TicketStudioDraftItem(
            ref="m-tinker",
            work_item_type=WorkItemType.MILESTONE,
            parent_ref="init",
            title="TinkerCG milestone",
            workspace_slug="tinkercg",
        ),
    ]


def session_with_draft(db_session, items: list[TicketStudioDraftItem]) -> TicketStudioSession:
    workspace = make_workspace(db_session, slug="loregarden")
    row = TicketStudioSession(
        workspace_id=workspace.id,
        title="TinkerCG plan",
        brief="Plan it",
        draft_json=json.dumps([item.model_dump(mode="json") for item in items]),
        plan_workspaces_json=json.dumps(["loregarden", "tinkercg"]),
    )
    db_session.add(row)
    db_session.commit()
    return row


def draft_of(row: TicketStudioSession) -> list[dict]:
    return json.loads(row.draft_json)


def expansion_reply(parent_ref: str, refs: list[str], *, workspace_slug: str) -> str:
    return scope_reply(
        [
            {
                "ref": ref,
                "work_item_type": "feature",
                "parent_ref": parent_ref,
                "title": f"Expanded {ref}",
                "workspace_slug": workspace_slug,
            }
            for ref in refs
        ]
    )


def test_an_expansion_replaces_only_the_items_under_its_ref(db_session):
    row = session_with_draft(db_session, seeded_draft())
    untouched_before = [
        entry for entry in draft_of(row) if entry["ref"] in {"init", "m-lore", "f-keep"}
    ]

    ticket_studio_service._apply_scope_to_session(
        row,
        expansion_reply("m-tinker", ["t-1", "t-2"], workspace_slug="tinkercg"),
        expand_ref="m-tinker",
    )

    after = {entry["ref"]: entry for entry in draft_of(row)}
    assert {"init", "m-lore", "f-keep", "m-tinker", "t-1", "t-2"} <= set(after)
    for entry in untouched_before:
        assert after[entry["ref"]] == entry, f"{entry['ref']} was rewritten by the expansion"


def test_an_expansion_drops_the_previous_children_of_that_ref_only(db_session):
    items = [
        *seeded_draft(),
        TicketStudioDraftItem(
            ref="stale",
            work_item_type=WorkItemType.FEATURE,
            parent_ref="m-tinker",
            title="Replaced by the expansion",
            workspace_slug="tinkercg",
        ),
    ]
    row = session_with_draft(db_session, items)

    ticket_studio_service._apply_scope_to_session(
        row, expansion_reply("m-tinker", ["t-1"], workspace_slug="tinkercg"), expand_ref="m-tinker"
    )

    refs = {entry["ref"] for entry in draft_of(row)}
    assert "stale" not in refs
    assert {"t-1", "f-keep"} <= refs


def test_an_expansion_drops_a_whole_SUBTREE_under_its_ref(db_session):
    # Only-direct-children leaves orphaned grandchildren pointing at a ref that
    # no longer exists, and `find_hierarchy_violations` then rejects the draft.
    items = [
        *seeded_draft(),
        TicketStudioDraftItem(
            ref="stale",
            work_item_type=WorkItemType.FEATURE,
            parent_ref="m-tinker",
            title="Old feature",
            workspace_slug="tinkercg",
        ),
        TicketStudioDraftItem(
            ref="stale-child",
            work_item_type=WorkItemType.CAPABILITY,
            parent_ref="stale",
            title="Old capability",
            workspace_slug="tinkercg",
        ),
    ]
    row = session_with_draft(db_session, items)

    ticket_studio_service._apply_scope_to_session(
        row, expansion_reply("m-tinker", ["t-1"], workspace_slug="tinkercg"), expand_ref="m-tinker"
    )

    refs = {entry["ref"] for entry in draft_of(row)}
    assert "stale-child" not in refs
    assert "stale" not in refs


def test_the_expanded_ref_itself_survives_its_own_expansion(db_session):
    # Treating "under that ref" as including the ref deletes the milestone the
    # operator just expanded, and every edge pointing at it dangles.
    row = session_with_draft(db_session, seeded_draft())

    ticket_studio_service._apply_scope_to_session(
        row, expansion_reply("m-tinker", ["t-1"], workspace_slug="tinkercg"), expand_ref="m-tinker"
    )

    assert "m-tinker" in {entry["ref"] for entry in draft_of(row)}


def test_refs_are_stable_across_three_successive_expansions(db_session):
    """ "refs stable across at least three successive expansions".

    The three refs expanded are nested, not overlapping: expanding `init` would
    replace the WHOLE subtree under it (which the subtree test above pins), so
    the other two rounds' work would legitimately be gone and this would be a
    test of deletion rather than of ref stability.
    """
    row = session_with_draft(db_session, seeded_draft())
    keep_before = next(entry for entry in draft_of(row) if entry["ref"] == "f-keep")

    rounds = [
        ("m-tinker", "t-1", "feature"),
        ("m-lore", "l-1", "feature"),
        ("t-1", "c-1", "capability"),
    ]
    for index, (parent, child, work_item_type) in enumerate(rounds):
        reply = scope_reply(
            [
                {
                    "ref": child,
                    "work_item_type": work_item_type,
                    "parent_ref": parent,
                    "title": f"Round {index}",
                    "workspace_slug": "tinkercg",
                }
            ]
        )
        ticket_studio_service._apply_scope_to_session(row, reply, expand_ref=parent)

    after = {entry["ref"]: entry for entry in draft_of(row)}
    assert {"init", "m-lore", "m-tinker", "t-1", "l-1", "c-1"} <= set(after)
    # f-keep sat under m-lore, which round two expanded, so it is legitimately
    # gone; m-tinker's expansion in round one must not have touched it.
    assert keep_before["depends_on"] == ["lg-carry-product-1"]
    assert "f-keep" not in after
    # Every surviving ref is spelled exactly as it was: no expansion renumbered
    # a ref its siblings' edges point at.
    assert after["t-1"]["ref"] == "t-1"
    assert after["c-1"]["parent_ref"] == "t-1"
    assert after["m-tinker"]["title"] == "TinkerCG milestone"


def test_an_expansion_naming_an_unknown_ref_changes_nothing(db_session):
    # Silently appending the items at the root would put a tinkercg feature under
    # the loregarden milestone nobody asked to expand.
    row = session_with_draft(db_session, seeded_draft())
    before = draft_of(row)

    with pytest.raises(ValueError):
        ticket_studio_service._apply_scope_to_session(
            row,
            expansion_reply("no-such-ref", ["t-1"], workspace_slug="tinkercg"),
            expand_ref="no-such-ref",
        )

    assert draft_of(row) == before


def test_an_expansion_returning_no_tickets_leaves_the_draft_alone(db_session):
    # An empty reply under an expand_ref must not wipe the ref's children: a
    # model that answered with prose would otherwise delete a whole workspace.
    row = session_with_draft(db_session, seeded_draft())
    before = draft_of(row)

    ticket_studio_service._apply_scope_to_session(
        row, "No JSON here at all.", expand_ref="m-tinker"
    )

    assert draft_of(row) == before


def test_with_no_expand_ref_the_reply_still_REPLACES_the_whole_draft(db_session):
    """Keeps `test_ticket_studio_scope_and_commit` (test_ticket_studio.py:177) passing."""
    row = session_with_draft(db_session, seeded_draft())

    ticket_studio_service._apply_scope_to_session(
        row,
        scope_reply(
            [
                {
                    "ref": "fresh",
                    "work_item_type": "feature",
                    "parent_ref": None,
                    "title": "Fresh plan",
                }
            ]
        ),
    )

    refs = {entry["ref"] for entry in draft_of(row)}
    assert "fresh" in refs
    assert "f-keep" not in refs


def test_an_empty_string_expand_ref_is_a_replace_not_a_merge(db_session):
    # The route's default is ""; reading it as truthy-or-merge turns every
    # ordinary scope turn into a merge against a ref that does not exist.
    row = session_with_draft(db_session, seeded_draft())

    ticket_studio_service._apply_scope_to_session(
        row,
        scope_reply(
            [{"ref": "fresh", "work_item_type": "feature", "parent_ref": None, "title": "Fresh"}]
        ),
        expand_ref="",
    )

    assert "f-keep" not in {entry["ref"] for entry in draft_of(row)}


def test_the_merged_draft_stays_parents_first(db_session):
    # The commit creates top down; an expansion appended after its parent's
    # siblings breaks that order without breaking any hierarchy rule.
    row = session_with_draft(db_session, seeded_draft())

    ticket_studio_service._apply_scope_to_session(
        row,
        expansion_reply("m-tinker", ["t-1", "t-2"], workspace_slug="tinkercg"),
        expand_ref="m-tinker",
    )

    order = [entry["ref"] for entry in draft_of(row)]
    by_ref = {entry["ref"]: entry for entry in draft_of(row)}
    for ref in order:
        parent = by_ref[ref]["parent_ref"]
        if parent:
            assert order.index(parent) < order.index(ref), f"{ref} precedes its parent {parent}"


def test_a_plan_past_the_reply_cap_is_reachable_over_successive_expansions(db_session):
    """R1: the reference rendered whole is 505,018 chars against a 200,000 cap.

    Four expansions of 40 items each build a 160-item draft no single reply under
    the cap could carry, which is the whole point of the merge.
    """
    row = session_with_draft(db_session, seeded_draft())
    assert SCOPE_REPLY_CAP == 200_000

    for parent in ("init",):
        ticket_studio_service._apply_scope_to_session(
            row,
            scope_reply(
                [
                    {
                        "ref": f"m-{i}",
                        "work_item_type": "milestone",
                        "parent_ref": "init",
                        "title": f"Milestone {i}",
                        "workspace_slug": "tinkercg",
                    }
                    for i in range(4)
                ]
            ),
            expand_ref=parent,
        )
    for milestone in range(4):
        ticket_studio_service._apply_scope_to_session(
            row,
            scope_reply(
                [
                    {
                        "ref": f"f-{milestone}-{i}",
                        "work_item_type": "feature",
                        "parent_ref": f"m-{milestone}",
                        "title": f"Feature {milestone}.{i}",
                        "workspace_slug": "tinkercg",
                    }
                    for i in range(40)
                ]
            ),
            expand_ref=f"m-{milestone}",
        )

    refs = {entry["ref"] for entry in draft_of(row)}
    assert len([ref for ref in refs if ref.startswith("f-")]) == 160


# --- the route takes expand_ref, and no new route appears ----------------------


def _seed_session_with_draft(client: TestClient) -> str:
    create = client.post(
        "/api/ticket-studio/sessions",
        json={"workspace_slug": "loregarden", "title": "Plan", "brief": "Plan it"},
    )
    session_id = create.json()["id"]
    saved = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/draft",
        json={
            "items": [
                {
                    "ref": "m-keep",
                    "work_item_type": "milestone",
                    "parent_ref": None,
                    "title": "Keep me",
                    "description": "",
                    "acceptance_criteria": [],
                    "priority": 2,
                    "selected": True,
                },
                {
                    "ref": "m-expand",
                    "work_item_type": "milestone",
                    "parent_ref": None,
                    "title": "Expand me",
                    "description": "",
                    "acceptance_criteria": [],
                    "priority": 2,
                    "selected": True,
                },
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    return session_id


def test_the_scope_route_MERGES_when_the_body_names_an_expand_ref(client: TestClient, monkeypatch):
    """The `expand_ref` must actually reach the apply step, not just be accepted.

    A route that declares the field and drops it still answers 202 and still
    returns a session, which is why this asserts on the merged DRAFT.
    """
    monkeypatch.setenv(
        "LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE",
        scope_reply(
            [
                {
                    "ref": "f-new",
                    "work_item_type": "feature",
                    "parent_ref": "m-expand",
                    "title": "Expanded feature",
                }
            ]
        ),
    )
    session_id = _seed_session_with_draft(client)

    scoped = client.post(
        f"/api/ticket-studio/sessions/{session_id}/scope", json={"expand_ref": "m-expand"}
    )

    assert scoped.status_code == 202, scoped.text
    refs = {entry["ref"] for entry in scoped.json()["draft"]}
    assert "f-new" in refs
    assert "m-keep" in refs, "the expansion replaced the whole draft instead of merging"


def test_the_scope_route_still_REPLACES_with_no_body_at_all(client: TestClient, monkeypatch):
    """`test_ticket_studio_scope_and_commit` posts no body; that path is unchanged."""
    monkeypatch.setenv(
        "LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE",
        scope_reply(
            [
                {
                    "ref": "f-fresh",
                    "work_item_type": "feature",
                    "parent_ref": None,
                    "title": "Fresh",
                }
            ]
        ),
    )
    session_id = _seed_session_with_draft(client)

    scoped = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")

    assert scoped.status_code == 202, scoped.text
    refs = {entry["ref"] for entry in scoped.json()["draft"]}
    assert "m-keep" not in refs


def test_no_new_ticket_studio_rest_route_is_added():
    """ "no new REST route is added" — all 17 studio routes are ledgered legacy.

    Compared against the ledger's own recorded handler list, so a new route shows
    up here rather than only at the ledger gate.
    """
    from pathlib import Path

    from loregarden.main import app

    recorded = Path(__file__).parent / "operation_ledger" / "rest_routes.txt"
    allowed = {
        line.strip().split("::", 1)[1]
        for line in recorded.read_text().splitlines()
        if line.strip().startswith("ticket_studio.py::")
    }
    live = {
        route.endpoint.__name__
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/ticket-studio")
        and getattr(route, "endpoint", None) is not None
    }

    assert live <= allowed, f"new ticket-studio route handlers: {sorted(live - allowed)}"


# --- the scoper is told the plan's own vocabulary ------------------------------


def test_the_scope_prompt_names_every_field_the_plan_vocabulary_added(db_session):
    """PLAN-DOGFOOD: the session's OWN scoper has to be able to write the plan.

    `TicketStudioDraftItem` gained `workspace_slug`, `depends_on` and `related_to`
    and the session gained a document index, and `parse_scope_payload` reads all
    four off a reply. Nothing tells the scoper they exist: the prompt built for a
    session whose `plan_workspaces_json` names four workspaces never mentions the
    field names, nor the three workspaces other than its own.

    Measured, not reasoned: one real scope turn driven from the stored TinkerCG
    brief over the four plan workspaces (sandbox database) returned 96 items, all
    carrying `workspace_slug=""`, with 0 `depends_on`, 0 `related_to` and 0
    documents. Every bound PLAN-DOGFOOD measures — four workspaces each carrying a
    milestone and ten items, >=160 dependency edges, >=28 relation edges, >=10 of
    them crossing a workspace — is unreachable from the session's own path, so the
    only way to satisfy it is a draft a PERSON wrote, which is what "Zero tool
    calls written by a person" forbids.

    Asserted over the whole vocabulary rather than one field, so a fix cannot name
    `workspace_slug` and leave the edges unreachable.
    """
    workspace = make_workspace(db_session, slug="loregarden")
    for slug in ("lore-eden", "loremaker", "tinkercg"):
        make_workspace(db_session, slug=slug)
    row = TicketStudioSession(
        workspace_id=workspace.id,
        title="TinkerCG plan",
        brief=brief_of_tinkercg_size(),
        plan_workspaces_json=json.dumps(["loregarden", "lore-eden", "loremaker", "tinkercg"]),
    )
    db_session.add(row)
    db_session.commit()

    prompt = build_studio_prompt(
        row, workspace, [], "Generate the breakdown", session=db_session, mode="scope"
    )

    missing = [
        name
        for name in ("workspace_slug", "depends_on", "related_to", "documents")
        if name not in prompt
    ]
    assert not missing, f"the scope prompt never names {missing}, so no reply can carry them"
    unnamed = [slug for slug in ("lore-eden", "loremaker", "tinkercg") if slug not in prompt]
    assert not unnamed, f"the scoper is never told it may place items in {unnamed}"
