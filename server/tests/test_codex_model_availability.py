"""A Codex model pin is saved only if the signed-in account can run it."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import loregarden
import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.models.domain.enums import DiscoveryStatus
from loregarden.services import codex_model_availability, codex_pin_invariant
from loregarden.services.codex_discovery import CodexModel
from loregarden.services.codex_model_availability import (
    CodexModelUnavailable,
    require_available_codex_model,
)
from loregarden.services.codex_pin_invariant import NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL
from loregarden.services.discovery_cache import ProbeAnswer
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select

#: What `codex debug models` listed for this machine's ChatGPT account, 2026-12-02.
CATALOG = [
    CodexModel(slug="gpt-5.6-terra", display_name="GPT-5.6-Terra", priority=3, listed=False),
    CodexModel(slug="gpt-5.6-luna", display_name="GPT-5.6-Luna", priority=4),
]


def _answer(found=(), status=DiscoveryStatus.FRESH, detail="") -> ProbeAnswer[CodexModel]:
    return ProbeAnswer(found=list(found), status=status, detail=detail, target="/bin/codex")


@pytest.fixture(name="catalog")
def catalog_fixture() -> Iterator[mock.MagicMock]:
    with mock.patch.object(
        codex_model_availability, "list_codex_models", return_value=_answer(CATALOG)
    ) as listed:
        yield listed


def test_the_profile_default_needs_no_catalogue():
    with mock.patch.object(codex_model_availability, "list_codex_models") as listed:
        assert require_available_codex_model("  ") == ""
    listed.assert_not_called()


@pytest.mark.usefixtures("catalog")
@pytest.mark.parametrize("pin", ["gpt-5.6-luna", " gpt-5.6-terra "])
def test_a_listed_or_hidden_model_the_account_runs_is_saved(pin):
    assert require_available_codex_model(pin) == pin.strip()


@pytest.mark.usefixtures("catalog")
def test_a_model_the_account_no_longer_runs_is_refused_with_what_it_can():
    with pytest.raises(CodexModelUnavailable) as refused:
        require_available_codex_model("gpt-5.5")

    assert str(refused.value) == (
        "Codex model 'gpt-5.5' is not available to the signed-in Codex account. "
        "Pick one Codex lists: gpt-5.6-luna."
    )


def test_a_pin_that_cannot_be_checked_is_refused_with_the_reason():
    unreadable = _answer(status=DiscoveryStatus.UNAVAILABLE, detail="Codex CLI not found.")
    with (
        mock.patch.object(codex_model_availability, "list_codex_models", return_value=unreadable),
        pytest.raises(CodexModelUnavailable, match="could not be checked. Codex CLI not found."),
    ):
        require_available_codex_model("gpt-5.6-luna")


def test_a_save_waits_for_a_probe_in_flight_and_checks_what_it_found():
    answers = [_answer(status=DiscoveryStatus.PROBING), _answer(CATALOG)]
    with (
        mock.patch.object(codex_model_availability, "list_codex_models", side_effect=answers),
        mock.patch.object(codex_model_availability, "join_probes") as joined,
    ):
        assert require_available_codex_model("gpt-5.6-luna") == "gpt-5.6-luna"
    joined.assert_called_once()


def test_a_probe_still_running_after_the_wait_refuses_rather_than_guesses():
    probing = _answer(status=DiscoveryStatus.PROBING)
    with (
        mock.patch.object(codex_model_availability, "list_codex_models", return_value=probing),
        mock.patch.object(codex_model_availability, "join_probes"),
        pytest.raises(CodexModelUnavailable, match="still listing"),
    ):
        require_available_codex_model("gpt-5.6-luna")


# -- every write of a codex_model ---------------------------------------------


def _workspace(_client: TestClient, _session: Session) -> str:
    return "/api/workspaces/loregarden/runtime"


def _ticket(_client: TestClient, session: Session) -> str:
    ticket = TicketService(session).create_ticket(
        workspace_slug="loregarden", title="Pin", work_item_type=WorkItemType.MILESTONE
    )
    return f"/api/tickets/{ticket.id}/runtime"


def _triage(client: TestClient, session: Session) -> str:
    return _ticket(client, session).replace("/runtime", "/triage/runtime")


def _studio(client: TestClient, _session: Session) -> str:
    made = client.post(
        "/api/ticket-studio/sessions",
        json={"workspace_slug": "loregarden", "title": "Pin", "brief": "Pin a model"},
    )
    assert made.status_code == 200, made.text
    return f"/api/ticket-studio/sessions/{made.json()['id']}/runtime"


def _chat(client: TestClient, _session: Session) -> str:
    made = client.post("/api/workspaces/loregarden/baxter-chat/sessions", json={})
    assert made.status_code == 201, made.text
    return f"/api/workspaces/loregarden/baxter-chat/sessions/{made.json()['id']}/runtime"


def _planner(_client: TestClient, session: Session) -> str:
    initiative = TicketService(session).create_ticket(
        title="Pin", work_item_type=WorkItemType.INITIATIVE
    )
    return f"/api/initiatives/{initiative.id}/planner/runtime"


WRITERS: dict[str, Callable[[TestClient, Session], str]] = {
    "workspace": _workspace,
    "ticket": _ticket,
    "triage": _triage,
    "ticket studio": _studio,
    "baxter chat": _chat,
    "initiative planner": _planner,
}


@pytest.mark.usefixtures("catalog")
@pytest.mark.parametrize("writer", list(WRITERS), ids=list(WRITERS))
def test_no_runtime_write_saves_a_codex_model_the_account_cannot_run(
    client: TestClient, db_session: Session, writer: str
):
    """blob-sprite-studio-191: blobert's workspace pinned gpt-5.5, which Codex no
    longer serves to ChatGPT accounts, and every Codex stage failed on it."""
    url = WRITERS[writer](client, db_session)

    refused = client.patch(url, json={"cli_adapter": "codex", "codex_model": "gpt-5.5"})
    assert refused.status_code == 400, refused.text
    assert "not available to the signed-in Codex account" in refused.json()["detail"]

    saved = client.patch(url, json={"cli_adapter": "codex", "codex_model": "gpt-5.6-terra"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["codex_model"] == "gpt-5.6-terra"


def test_runtime_options_offer_listed_models_and_name_hidden_ones(client: TestClient):
    with mock.patch(
        "loregarden.services.codex_discovery.list_codex_models", return_value=_answer(CATALOG)
    ):
        body = client.get("/api/workspaces/runtime-options").json()

    assert [opt["id"] for opt in body["codex_models"]] == ["", "gpt-5.6-luna"]
    assert body["codex_unlisted_models"] == [{"id": "gpt-5.6-terra", "label": "GPT-5.6-Terra"}]


def test_no_writer_copies_a_request_body_codex_model_unchecked():
    """Every runtime writer was written by copying the last one's payload, which
    spelled the pin `body.codex_model.strip()`. A new writer copied that way would
    save any pin, so the spelling itself is refused anywhere in the server."""
    package = Path(loregarden.__file__).parent
    unchecked = [
        f"{path.relative_to(package)}:{number}"
        for path in package.rglob("*.py")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "codex_model.strip()" in line
    ]
    assert unchecked == []


# -- pins that went bad after they were saved ---------------------------------


def _pin_workspace(session: Session, pin: str) -> None:
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    workspace.codex_model = pin
    session.add(workspace)
    session.commit()


def _pin_ticket(session: Session, pin: str, state: TicketState) -> Ticket:
    ticket = TicketService(session).create_ticket(
        workspace_slug="loregarden", title="Pinned", work_item_type=WorkItemType.MILESTONE
    )
    ticket.orchestration_runtime_json = json.dumps({"cli_adapter": "codex", "codex_model": pin})
    ticket.state = state
    session.add(ticket)
    session.commit()
    return ticket


def _detect(session: Session) -> list[str]:
    return [v.detail for v in NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL.detect(session)]


def test_a_pin_codex_stopped_serving_is_reported_where_it_is_saved(db_session: Session):
    """blobert's workspace pin was valid when saved; Codex retired it later."""
    _pin_workspace(db_session, "gpt-5.5")
    ticket = _pin_ticket(db_session, "gpt-5.5", TicketState.BACKLOG)
    _pin_ticket(db_session, "gpt-5.5", TicketState.DONE)
    _pin_ticket(db_session, "gpt-5.6-terra", TicketState.BACKLOG)

    with mock.patch.object(codex_pin_invariant, "list_codex_models", return_value=_answer(CATALOG)):
        found = _detect(db_session)

    assert found == [
        "workspace 'loregarden' pins Codex model 'gpt-5.5', which the signed-in account cannot run",
        f"ticket {ticket.external_id} (orchestration runtime) pins Codex model "
        "'gpt-5.5', which the signed-in account cannot run",
    ]


def test_pins_are_not_judged_against_a_catalogue_that_could_not_be_read(
    db_session: Session, caplog: pytest.LogCaptureFixture
):
    _pin_workspace(db_session, "gpt-5.5")
    unreadable = _answer(status=DiscoveryStatus.UNAVAILABLE, detail="Codex CLI not found.")

    with mock.patch.object(codex_pin_invariant, "list_codex_models", return_value=unreadable):
        assert _detect(db_session) == []

    assert "Cannot check 1 saved Codex model pin(s): Codex CLI not found." in caplog.text


def test_no_saved_pin_asks_codex_nothing(db_session: Session):
    with mock.patch.object(codex_pin_invariant, "list_codex_models") as listed:
        assert NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL.detect(db_session) == []
    listed.assert_not_called()


def test_a_probe_still_running_judges_no_pin_and_warns_of_nothing(
    db_session: Session, caplog: pytest.LogCaptureFixture
):
    """It settles before the next pass; a warning is for a catalogue that cannot be read."""
    _pin_workspace(db_session, "gpt-5.5")
    probing = _answer(status=DiscoveryStatus.PROBING)

    with mock.patch.object(codex_pin_invariant, "list_codex_models", return_value=probing):
        assert _detect(db_session) == []

    assert [r for r in caplog.records if r.name == codex_pin_invariant.__name__] == []
