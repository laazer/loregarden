"""Logging Claude Code in from the settings dialog, against a fake `claude` CLI."""

import os
import stat
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.services import claude_login

# The fake reads its login state from $FAKE_STATE. `auth login` prints the same
# lines the real CLI does, then waits for a code on stdin; "good-code" logs in.
FAKE_CLAUDE = r"""#!/bin/sh
state="$FAKE_STATE"
if [ "$1 $2" = "auth status" ]; then
  if [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ]; then echo '{"loggedIn": true, "authMethod": "token-leaked"}'; exit 0; fi
  if [ "$FAKE_STATUS" = "garbage" ]; then echo 'not json'; exit 1; fi
  if [ -f "$state" ]; then echo '{"loggedIn": true, "authMethod": "claude.ai"}';
  else echo '{"loggedIn": false, "authMethod": "none"}'; fi
  exit 0
fi
if [ "$1 $2" = "auth login" ]; then
  echo "Opening browser to sign in…"
  echo "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true&state=abc"
  printf 'Paste code here if prompted > '
  read code
  if [ "$FAKE_LOGIN" = "no-store" ]; then exit 0; fi
  if [ "$code" = "good-code" ]; then touch "$state"; exit 0; fi
  echo "Invalid code"; exit 1
fi
exit 2
"""


# autouse: the `client` fixture serves the full app, whose routes reach the fake.
@pytest.fixture(name="fake_claude", autouse=True)
def fake_claude_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "claude"
    binary.write_text(FAKE_CLAUDE)
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    state = tmp_path / "logged-in"
    monkeypatch.setenv("LOREGARDEN_CLAUDE_BIN", str(binary))
    monkeypatch.setenv("FAKE_STATE", str(state))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-setup-token")
    monkeypatch.setattr(claude_login, "_session", claude_login._LoginSession())
    yield state
    process = claude_login._session.process
    if process is not None and process.poll() is None:
        process.kill()


def _wait_for(client: TestClient, predicate, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    body: dict = {}
    while time.monotonic() < deadline:
        body = client.get("/api/claude-login").json()
        if predicate(body):
            return body
        time.sleep(0.05)
    raise AssertionError(f"condition never held; last body: {body}")


def test_status_ignores_the_setup_token_and_reports_logged_out(client: TestClient) -> None:
    body = client.get("/api/claude-login").json()
    assert body["status"] == {"logged_in": False, "auth_method": "none", "error": None}
    assert body["session"]["phase"] == "idle"
    assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"]  # the server's own env is untouched


def test_unreadable_status_is_an_error_not_logged_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_STATUS", "garbage")
    status = client.get("/api/claude-login").json()["status"]
    assert status["logged_in"] is None
    assert "not json" in status["error"]


def test_missing_cli_is_reported(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOREGARDEN_CLAUDE_BIN", "/nonexistent/claude")
    status = client.get("/api/claude-login").json()["status"]
    assert status["logged_in"] is None
    assert "not installed" in status["error"]


def test_login_with_pasted_code_succeeds(client: TestClient, fake_claude: Path) -> None:
    started = client.post("/api/claude-login/start").json()
    assert started["session"]["phase"] == "waiting"
    assert started["status"] is None
    waiting = _wait_for(client, lambda b: b["session"]["manual_url"])
    assert waiting["session"]["manual_url"].startswith("https://claude.com/cai/oauth/authorize")
    # A second start reuses the login already waiting.
    again = client.post("/api/claude-login/start").json()
    assert again["session"]["started_at"] == started["session"]["started_at"]

    posted = client.post("/api/claude-login/code", json={"code": " good-code "})
    assert posted.status_code == 200
    assert posted.json()["session"]["code_submitted"] is True

    done = _wait_for(client, lambda b: b["session"]["phase"] != "waiting")
    assert done["session"]["phase"] == "succeeded", done
    assert done["status"]["logged_in"] is True
    assert fake_claude.exists()


def test_rejected_code_fails_with_the_cli_output(client: TestClient) -> None:
    client.post("/api/claude-login/start")
    _wait_for(client, lambda b: b["session"]["manual_url"])
    client.post("/api/claude-login/code", json={"code": "bad-code"})
    done = _wait_for(client, lambda b: b["session"]["phase"] != "waiting")
    assert done["session"]["phase"] == "failed"
    assert "Invalid code" in done["session"]["error"]
    assert done["status"]["logged_in"] is False


def test_exit_zero_without_a_stored_login_is_a_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LOGIN", "no-store")
    client.post("/api/claude-login/start")
    _wait_for(client, lambda b: b["session"]["manual_url"])
    client.post("/api/claude-login/code", json={"code": "good-code"})
    done = _wait_for(client, lambda b: b["session"]["phase"] != "waiting")
    assert done["session"]["phase"] == "failed"
    assert "still reports logged out" in done["session"]["error"]


def test_cancel_stops_the_login(client: TestClient) -> None:
    client.post("/api/claude-login/start")
    process = claude_login._session.process
    cancelled = client.post("/api/claude-login/cancel").json()
    assert cancelled["session"]["phase"] == "cancelled"
    assert process is not None and process.wait(timeout=5) is not None
    assert client.post("/api/claude-login/cancel").status_code == 409


def test_code_without_a_login_is_refused(client: TestClient) -> None:
    assert client.post("/api/claude-login/code", json={"code": "good-code"}).status_code == 409


def test_malformed_code_is_refused(client: TestClient) -> None:
    client.post("/api/claude-login/start")
    assert client.post("/api/claude-login/code", json={"code": "  "}).status_code == 400
    assert client.post("/api/claude-login/code", json={"code": "two words"}).status_code == 400
