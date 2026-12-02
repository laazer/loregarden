"""Every picture agents attached to a ticket, for chat's Artifacts tab.

blob-sprite-studio-190: six evidence artifacts carried screenshots, and the
chat's Artifacts tab listed none of them, so finding "the v0015 drafts" meant
opening the review page or scrolling chat for a card Baxter happened to post.
"""

import json
from datetime import timedelta

from fastapi.testclient import TestClient
from loregarden.models.domain import Artifact, ArtifactKind
from loregarden.models.domain.enums import utcnow
from loregarden.services.review_kit import ticket_visuals
from sqlmodel import Session
from tests.factories import make_workspace_ticket

OLD_SHOT = "0" * 32 + ".png"
NEW_SHOT = "f" * 32 + ".webp"


def _evidence(session: Session, ticket_id: str, title: str, content: dict, *, age: int) -> str:
    return _evidence_json(session, ticket_id, title, json.dumps(content), age=age)


def _evidence_json(session: Session, ticket_id: str, title: str, content: str, *, age: int) -> str:
    artifact = Artifact(
        ticket_id=ticket_id,
        kind=ArtifactKind.EVIDENCE,
        title=title,
        content_json=content,
        created_at=utcnow() - timedelta(minutes=age),
    )
    session.add(artifact)
    session.commit()
    return artifact.id


def _kit(*shots: str, replaces_earlier: bool = False) -> dict:
    return {
        "review": {
            "nothing_to_judge": "Pictures only; the person judges them on the review page.",
            "screenshots": [{"capture_id": shot, "caption": f"shot {shot[:4]}"} for shot in shots],
            "replaces_earlier": replaces_earlier,
        }
    }


def test_every_kit_with_pictures_is_listed_newest_first_and_none_is_merged_away(db_session):
    ticket = make_workspace_ticket(db_session, "lg-visuals-listed")
    old = _evidence(db_session, ticket.id, "Drafts v0011", _kit(OLD_SHOT), age=30)
    new = _evidence(
        db_session, ticket.id, "Drafts v0015", _kit(NEW_SHOT, replaces_earlier=True), age=1
    )
    _evidence(db_session, ticket.id, "Gate passed", {"summary": "no kit here"}, age=5)
    _evidence(
        db_session, ticket.id, "Steps only", {"review": {"nothing_to_judge": "x" * 40}}, age=6
    )
    db_session.add(
        Artifact(
            ticket_id=ticket.id, kind=ArtifactKind.CONTEXT, content_json=json.dumps(_kit(OLD_SHOT))
        )
    )
    db_session.commit()

    visuals = ticket_visuals(db_session, ticket.id)

    assert [item.artifact_id for item in visuals.items] == [new, old]
    assert [item.title for item in visuals.items] == ["Drafts v0015", "Drafts v0011"]
    assert [shot.capture_id for shot in visuals.items[1].screenshots] == [OLD_SHOT]
    assert visuals.unreadable == []


def test_a_kit_that_no_longer_parses_is_named_not_dropped(db_session):
    ticket = make_workspace_ticket(db_session, "lg-visuals-unreadable")
    broken = _evidence_json(
        db_session, ticket.id, "Broken", '{"review": {"screenshots": 7}}', age=1
    )

    visuals = ticket_visuals(db_session, ticket.id)

    assert visuals.items == []
    assert visuals.unreadable == [broken]


def test_the_route_answers_by_external_id_and_refuses_an_unknown_ticket(
    client: TestClient, db_session: Session
):
    ticket = make_workspace_ticket(db_session, "lg-visuals-route")
    _evidence(db_session, ticket.id, "Drafts", _kit(NEW_SHOT), age=1)

    resp = client.get(f"/api/tickets/{ticket.external_id}/visuals")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ticket_id"] == ticket.id
    assert body["unreadable"] == []
    assert body["items"][0]["title"] == "Drafts"
    assert body["items"][0]["screenshots"][0]["capture_id"] == NEW_SHOT
    assert client.get("/api/tickets/no-such-ticket/visuals").status_code == 404
