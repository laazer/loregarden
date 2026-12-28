"""Whether a registered MCP server actually answers, and whose fault it is.

lg-code-knowledge-1335, AC7: `HealthResult.ok` used to be one bool covering a
timeout, a missing command, a missing credential, an HTTP error, a non-JSON-RPC
body and a refused `initialize` — split only by prose in `.error` and persisted
to `McpServer.last_health_ok`. Definitive and transient were not split at the
reporting layer, so the operator could not tell "fix your environment" from
"this server is broken" without reading a sentence.

The answer already existed one module over: `GateOutcome.reached_no_verdict`.
`McpHealthOutcome` mirrors it, and `ok` is DERIVED from the outcome rather than
set beside it — which is why the constructions below pass an outcome and never
an `ok`.
"""

import ast
import json
import logging
from unittest.mock import patch

import httpx
import pytest
from loregarden.db.migration_utils import table_columns
from loregarden.db.migrations import FROZEN_MIGRATIONS, MIGRATIONS
from loregarden.db.migrations_mcp import m_mcp_server_health_outcome
from loregarden.models.domain import McpServer
from loregarden.models.domain.enums import GateOutcome
from loregarden.models.domain.mcp_health_enums import McpHealthOutcome
from loregarden.services import mcp_health
from loregarden.services.mcp_health import (
    HealthResult,
    check_server,
    record_health,
)
from sqlalchemy import create_engine, text
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT


def _http_server(**overrides) -> McpServer:
    return McpServer(name="github", transport="http", url="https://mcp.example/sse", **overrides)


def _initialize_response(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status_code=status, text=body)


def _ok_body() -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "serverInfo": {"name": "github-mcp"},
            },
        }
    )


def test_a_real_handshake_is_healthy():
    with patch("httpx.post", return_value=_initialize_response(_ok_body())):
        result = check_server(_http_server())

    assert result.ok
    assert result.error == ""
    assert result.server_name == "github-mcp"


def test_a_200_from_something_that_is_not_mcp_is_not_healthy():
    """The reason this checks a handshake rather than reachability.

    A login page, a proxy error page, or any endpoint that answers 200 would
    pass a ping and fail the moment an agent tried to use it.
    """
    with patch("httpx.post", return_value=_initialize_response('{"hello": "world"}')):
        result = check_server(_http_server())

    assert not result.ok
    assert "initialize" in result.error


def test_a_json_rpc_error_is_not_healthy():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": "unsupported version"}})
    with patch("httpx.post", return_value=_initialize_response(body)):
        result = check_server(_http_server())

    assert not result.ok
    # The server's own words, which is what the operator has to act on.
    assert result.error == "unsupported version"


def test_an_sse_framed_answer_is_read():
    """Streamable-HTTP servers reply in `data:` frames, not bare JSON."""
    body = f"event: message\ndata: {_ok_body()}\n\n"
    with patch("httpx.post", return_value=_initialize_response(body)):
        result = check_server(_http_server())

    assert result.ok


def test_an_http_error_status_reports_the_status():
    with patch("httpx.post", return_value=_initialize_response("nope", status=502)):
        result = check_server(_http_server())

    assert not result.ok
    assert result.error == "HTTP 502"


def test_a_timeout_says_so_rather_than_hanging():
    with patch("httpx.post", side_effect=httpx.TimeoutException("slow")):
        result = check_server(_http_server())

    assert not result.ok
    assert "within" in result.error


def test_a_missing_credential_is_reported_before_dialling():
    """Naming the unset variable is the whole point — "connection refused"
    would send the operator looking at the wrong thing."""
    server = _http_server(auth_env_var="GITHUB_MCP_TOKEN")
    with patch.dict("os.environ", {}, clear=True), patch("httpx.post") as posted:
        result = check_server(server)

    assert not result.ok
    assert "GITHUB_MCP_TOKEN" in result.error
    posted.assert_not_called()


def _checked_without_raising(server, caplog, **post):
    """The check's own answer; a raise inside it would log a warning instead."""
    with (
        caplog.at_level(logging.WARNING, logger=mcp_health.__name__),
        patch("httpx.post", **post) as posted,
    ):
        result = check_server(server)
    assert [r for r in caplog.records if r.name == mcp_health.__name__] == []
    return result, posted


def test_a_server_with_no_url_is_not_dialled(caplog):
    result, posted = _checked_without_raising(
        McpServer(name="github", transport="http", url=""), caplog
    )

    assert not result.ok and result.error
    posted.assert_not_called()


def test_a_set_credential_is_sent_as_a_bearer_token(caplog):
    server = _http_server(auth_env_var="GITHUB_MCP_TOKEN")
    with patch.dict("os.environ", {"GITHUB_MCP_TOKEN": "t0k"}):
        result, posted = _checked_without_raising(
            server, caplog, return_value=_initialize_response(_ok_body())
        )

    assert result.ok
    assert posted.call_args.kwargs["headers"]["Authorization"] == "Bearer t0k"


def test_a_connection_error_reports_the_transports_words(caplog):
    result, _ = _checked_without_raising(
        _http_server(), caplog, side_effect=httpx.ConnectError("connection refused")
    )

    assert not result.ok
    assert result.error == "connection refused"


def test_a_reply_that_is_not_json_rpc_is_unhealthy_not_a_crashed_check(caplog):
    result, _ = _checked_without_raising(
        _http_server(), caplog, return_value=_initialize_response("<html>login</html>")
    )

    assert not result.ok and result.error


def test_a_check_that_raises_is_a_failed_check_not_a_crash():
    with patch("httpx.post", side_effect=RuntimeError("boom")):
        result = check_server(_http_server())

    assert not result.ok
    assert "boom" in result.error


def test_a_missing_stdio_command_names_the_command():
    server = McpServer(name="local", transport="stdio", command="definitely-not-installed-xyz")
    result = check_server(server)

    assert not result.ok
    assert "definitely-not-installed-xyz" in result.error


def test_recording_a_check_does_not_look_like_an_edit(db_session: Session):
    """A check observes the server; it does not change how it is configured.

    Bumping updated_at would make every check indistinguishable from an
    operator editing the registration.
    """
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)
    before = server.updated_at

    record_health(
        db_session,
        server,
        HealthResult(outcome=McpHealthOutcome.ANSWERED, latency_ms=42, error=""),
    )

    assert server.updated_at == before
    assert server.last_health_ok is True
    assert server.last_health_latency_ms == 42
    assert server.last_checked_at != ""


def test_a_failure_keeps_the_reason(db_session: Session):
    server = McpServer(name="broken", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()

    record_health(
        db_session,
        server,
        HealthResult(outcome=McpHealthOutcome.HTTP_ERROR, latency_ms=8000, error="HTTP 502"),
    )

    assert server.last_health_ok is False
    assert server.last_health_error == "HTTP 502"


def test_the_endpoint_checks_and_returns_the_updated_server(client, db_session: Session):
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    with patch("httpx.post", return_value=_initialize_response(_ok_body())):
        response = client.post(f"/api/mcp-servers/{server.id}/health-check")

    assert response.status_code == 200
    body = response.json()
    assert body["last_health_ok"] is True
    assert body["last_checked_at"] != ""


def test_checking_an_unknown_server_is_404(client):
    assert client.post("/api/mcp-servers/nope/health-check").status_code == 404


def _tools_body(*names: str) -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"tools": [{"name": name} for name in names]},
        }
    )


def test_a_healthy_http_server_is_asked_what_tools_it_exposes():
    """The gateway shows a tool count, so the check has to collect one."""
    with patch(
        "httpx.post",
        side_effect=[
            _initialize_response(_ok_body()),
            _initialize_response(""),  # notifications/initialized
            _initialize_response(_tools_body("create_issue", "list_repos")),
        ],
    ):
        result = check_server(_http_server())

    assert result.ok
    assert result.tools == ["create_issue", "list_repos"]


def test_a_server_that_refuses_to_list_is_still_healthy():
    """Answering `initialize` was the question. A refused listing leaves the
    catalogue unknown rather than turning into a health failure."""
    with patch(
        "httpx.post",
        side_effect=[
            _initialize_response(_ok_body()),
            _initialize_response(""),
            _initialize_response("nope", status=500),
        ],
    ):
        result = check_server(_http_server())

    assert result.ok
    assert result.tools is None


def test_a_listing_that_never_answered_does_not_erase_the_known_tools(db_session: Session):
    """None and [] are different answers.

    A server that went briefly unreachable must not be recorded as one exposing
    no tools — the operator would read that as the server having changed.
    """
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()

    record_health(
        db_session,
        server,
        HealthResult(
            outcome=McpHealthOutcome.ANSWERED,
            latency_ms=10,
            error="",
            tools=["create_issue"],
        ),
    )
    listed_at = server.tools_listed_at
    record_health(
        db_session,
        server,
        HealthResult(outcome=McpHealthOutcome.HTTP_ERROR, latency_ms=0, error="HTTP 502"),
    )

    assert json.loads(server.tools_json) == ["create_issue"]
    assert server.tools_listed_at == listed_at


def test_a_server_that_lists_nothing_is_recorded_as_listing_nothing(db_session: Session):
    server = McpServer(name="empty", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()

    record_health(
        db_session,
        server,
        HealthResult(outcome=McpHealthOutcome.ANSWERED, latency_ms=10, error="", tools=[]),
    )

    assert json.loads(server.tools_json) == []
    # Listed and empty, which the UI must be able to tell from never listed.
    assert server.tools_listed_at != ""


def test_the_view_carries_the_tools_the_last_check_found(client, db_session: Session):
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()

    with patch(
        "httpx.post",
        side_effect=[
            _initialize_response(_ok_body()),
            _initialize_response(""),
            _initialize_response(_tools_body("create_issue")),
        ],
    ):
        response = client.post(f"/api/mcp-servers/{server.id}/health-check")

    assert response.json()["tools"] == ["create_issue"]
    assert client.get("/api/mcp-servers").json()[0]["tools"] == ["create_issue"]


# --------------------------------------------------------------------------
# lg-code-knowledge-1335, AC7 — the outcome vocabulary, and `ok` derived.
# --------------------------------------------------------------------------

#: The ten arms AC7 names "at minimum", and what each means for the operator.
#: `reached_no_verdict` is True where the remedy is to fix the environment and
#: False where the server itself answered wrongly — the split AC11's badge
#: chooses its five arms from.
_DEFINITIVE = (
    McpHealthOutcome.HTTP_ERROR,
    McpHealthOutcome.NOT_JSON_RPC,
    McpHealthOutcome.REFUSED_INITIALIZE,
)
_NO_VERDICT = (
    McpHealthOutcome.TIMED_OUT,
    McpHealthOutcome.NOT_CONFIGURED,
    McpHealthOutcome.COMMAND_NOT_FOUND,
    McpHealthOutcome.CREDENTIAL_MISSING,
    McpHealthOutcome.TRANSPORT_ERROR,
    McpHealthOutcome.NOT_RECORDED,
)


def test_the_vocabulary_covers_every_arm_the_criterion_names():
    """AC7. Ten members at minimum, each a closed value and not prose.

    Enumerated here rather than counted, so adding an eleventh arm is allowed
    and losing one of these is not.
    """
    required = {
        "ANSWERED",
        "TIMED_OUT",
        "NOT_CONFIGURED",
        "COMMAND_NOT_FOUND",
        "CREDENTIAL_MISSING",
        "TRANSPORT_ERROR",
        "HTTP_ERROR",
        "NOT_JSON_RPC",
        "REFUSED_INITIALIZE",
        "NOT_RECORDED",
    }

    assert required <= set(McpHealthOutcome.__members__)


@pytest.mark.parametrize("outcome", _NO_VERDICT)
def test_the_transient_arms_reached_no_verdict(outcome: McpHealthOutcome):
    """AC7. The remedy for each of these is the environment, not the server.

    `NOT_RECORDED` is in this set deliberately: a row written before the
    column existed says nothing about pass or fail, and claiming it answered
    — or that it answered wrongly — would be inventing the cause AC7's
    backfill rule exists to forbid.
    """
    assert outcome.reached_no_verdict is True


@pytest.mark.parametrize("outcome", (McpHealthOutcome.ANSWERED, *_DEFINITIVE))
def test_a_definitive_outcome_reached_a_verdict(outcome: McpHealthOutcome):
    """The other half of the split, which is the half that makes it a split.

    A property that returned True for everything would pass the test above
    for all six arms and carry no information.
    """
    assert outcome.reached_no_verdict is False


def test_the_property_mirrors_the_one_it_is_modelled_on():
    """AC7. "So the two cannot drift in meaning."

    The claim is that `McpHealthOutcome.reached_no_verdict` means the same
    thing as `GateOutcome.reached_no_verdict`. A test cannot check a meaning,
    but it can pin the referent: if `GateOutcome`'s set of no-verdict members
    changes, the mirror is a claim somebody has to re-examine, and this goes
    red rather than the two quietly diverging.
    """
    gate_no_verdict = {outcome.name for outcome in GateOutcome if outcome.reached_no_verdict}

    assert gate_no_verdict == {"UNAVAILABLE", "TIMEOUT"}
    # And the mirror is total: every member answers, so a new arm added
    # without deciding its side is a failure here rather than a silent False.
    for outcome in McpHealthOutcome:
        assert outcome.reached_no_verdict in (True, False)


def test_ok_is_derived_from_the_outcome_and_cannot_be_set_beside_it():
    """AC7. `HealthResult.ok` is derived, not a second field.

    Two fields are two places to be wrong, and the one that gets written is
    the one every reader already reads. A constructor that still accepted `ok`
    would let `ok=True` sit beside `TIMED_OUT` for ever.
    """
    answered = HealthResult(outcome=McpHealthOutcome.ANSWERED, latency_ms=12, error="")
    timed_out = HealthResult(
        outcome=McpHealthOutcome.TIMED_OUT, latency_ms=8000, error="No response within 8s"
    )

    assert answered.ok is True
    assert timed_out.ok is False
    with pytest.raises(TypeError):
        HealthResult(ok=True, outcome=McpHealthOutcome.TIMED_OUT, latency_ms=0, error="")


@pytest.mark.parametrize("outcome", (*_DEFINITIVE, *_NO_VERDICT))
def test_only_answered_is_ok(outcome: McpHealthOutcome):
    """Kills the mutant that derives `ok` from `reached_no_verdict`.

    `not reached_no_verdict` would make an HTTP 502 and a refused
    `initialize` report `ok` — a definitive failure read as healthy, which is
    worse than the single bool this change replaces.
    """
    assert HealthResult(outcome=outcome, latency_ms=0, error="x").ok is False


# --------------------------------------------------------------------------
# AC7 — every real check names its cause.
# --------------------------------------------------------------------------


def test_a_timeout_and_a_non_json_rpc_body_differ_by_outcome_not_by_prose():
    """AC7's first named verification.

    Both are `ok is False` and always were; the point of the change is that
    the operator (and the badge) can now tell "fix the environment" from
    "this server answered wrongly" without parsing `.error`.
    """
    with patch("httpx.post", side_effect=httpx.TimeoutException("slow")):
        timed_out = check_server(_http_server())
    with patch("httpx.post", return_value=_initialize_response("not json at all")):
        garbage = check_server(_http_server())

    assert timed_out.ok is False and garbage.ok is False
    assert timed_out.outcome is McpHealthOutcome.TIMED_OUT
    assert garbage.outcome is McpHealthOutcome.NOT_JSON_RPC
    assert timed_out.outcome is not garbage.outcome


def test_the_transient_arm_is_identifiable_without_reading_the_error():
    """AC7's second named verification.

    Asserted on the enum alone, with `.error` deliberately untouched: the
    whole defect was that the split lived in a sentence.
    """
    with patch("httpx.post", side_effect=httpx.TimeoutException("slow")):
        timed_out = check_server(_http_server())
    with patch("httpx.post", return_value=_initialize_response("nope", status=502)):
        refused = check_server(_http_server())

    assert timed_out.outcome.reached_no_verdict is True
    assert refused.outcome.reached_no_verdict is False


@pytest.mark.parametrize(
    ("transport", "overrides", "outcome"),
    [
        ("http", {"url": ""}, McpHealthOutcome.NOT_CONFIGURED),
        ("stdio", {"command": ""}, McpHealthOutcome.NOT_CONFIGURED),
    ],
)
def test_a_server_that_was_never_configured_says_so(
    transport: str, overrides: dict, outcome: McpHealthOutcome
):
    """Nothing was dialled, so nothing can be concluded about the server.

    Both transports, because each has its own early return and a fix applied
    to one of them leaves the other reporting a cause it did not observe.
    """
    server = McpServer(name="half-registered", transport=transport, **overrides)

    result = check_server(server)

    assert result.outcome is outcome
    assert result.ok is False


def test_a_missing_credential_is_its_own_outcome_on_both_transports():
    """The credential arm, which fires before any dial on either transport."""
    http = _http_server(auth_env_var="GITHUB_MCP_TOKEN")
    stdio = McpServer(
        name="local", transport="stdio", command="/bin/true", auth_env_var="GITHUB_MCP_TOKEN"
    )

    with patch.dict("os.environ", {}, clear=True), patch("httpx.post") as posted:
        http_result = check_server(http)
        stdio_result = check_server(stdio)

    assert http_result.outcome is McpHealthOutcome.CREDENTIAL_MISSING
    assert stdio_result.outcome is McpHealthOutcome.CREDENTIAL_MISSING
    posted.assert_not_called()


def test_a_missing_stdio_command_is_not_recorded_as_a_transport_error():
    """`FileNotFoundError` and `OSError` are different causes with one remedy.

    They reach the operator differently — "install this" versus "something
    went wrong launching it" — and the old code separated them only by the
    sentence each put in `.error`.
    """
    server = McpServer(name="local", transport="stdio", command="definitely-not-installed-xyz")

    result = check_server(server)

    assert result.outcome is McpHealthOutcome.COMMAND_NOT_FOUND
    assert result.outcome is not McpHealthOutcome.TRANSPORT_ERROR


def test_a_check_that_raises_is_a_transport_error_and_not_an_answer():
    """The catch-all at the bottom of `check_server` names an outcome too.

    AC7 says every `ok=False` construction in the module names the outcome
    that caused it. This one is the easiest to leave behind, because it is the
    only construction not in a branch about a specific failure — and leaving
    it unnamed would make a crash in our own code read as a server fault.
    """
    with patch("httpx.post", side_effect=RuntimeError("boom")):
        result = check_server(_http_server())

    assert result.outcome is McpHealthOutcome.TRANSPORT_ERROR
    assert result.outcome.reached_no_verdict is True
    assert "boom" in result.error


def test_a_json_rpc_error_body_is_a_refused_initialize():
    """A server that answered, in protocol, and said no.

    Definitive: the server is reachable and is not an MCP server we can use,
    so the remedy is the registration, not the environment. Grouped with
    `NOT_JSON_RPC` and `HTTP_ERROR` by `reached_no_verdict`, and kept distinct
    from them because the badge's copy names what was wrong with the answer.
    """
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": "unsupported version"}})
    with patch("httpx.post", return_value=_initialize_response(body)):
        result = check_server(_http_server())

    assert result.outcome is McpHealthOutcome.REFUSED_INITIALIZE
    assert result.outcome.reached_no_verdict is False
    assert result.error == "unsupported version"


def test_a_200_that_is_not_an_initialize_result_is_also_a_refused_initialize():
    """A login page answering 200 with valid JSON.

    Distinguished from `NOT_JSON_RPC`: the body parsed, it just was not an
    initialize result. Named because the two branches sit three lines apart in
    `_check_http` and the obvious implementation gives them one outcome.
    """
    with patch("httpx.post", return_value=_initialize_response('{"hello": "world"}')):
        result = check_server(_http_server())

    assert result.outcome is McpHealthOutcome.REFUSED_INITIALIZE


def test_a_healthy_check_records_the_answered_arm():
    """The control. A mutant that returned `TIMED_OUT` everywhere would pass
    every failure test above."""
    with patch("httpx.post", return_value=_initialize_response(_ok_body())):
        result = check_server(_http_server())

    assert result.outcome is McpHealthOutcome.ANSWERED
    assert result.ok is True


def test_every_failing_construction_in_the_module_names_an_outcome():
    """AC7. All seventeen of them, derived rather than listed.

    A scan rather than a count: the criterion says "every
    `HealthResult(ok=False, …)` construction in `services/mcp_health.py`
    (lines 111-330)", and a hand-written list of eighteen is stale the moment
    a nineteenth branch is added. Every `HealthResult(...)` call in the
    module must pass `outcome=`.
    """
    source = (OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "mcp_health.py").read_text(
        encoding="utf-8"
    )
    calls = [
        node
        for node in ast.walk(ast.parse(source, filename="mcp_health.py"))
        # py-org: allow-isinstance - ast node dispatch
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "HealthResult"
    ]

    # A tripwire against a scan that silently matches nothing, not a census.
    # Measured at the commit this ticket started from: 17 constructions, 15 of
    # them the `ok=False` arms the criterion counts (its "18 sites" was a
    # miscount) and 2 the successful ones. `>=`, so an eighteenth branch is
    # allowed and losing the scan is not.
    assert len(calls) >= 17, f"only {len(calls)} HealthResult constructions found; the scan broke"
    unnamed = [
        call.lineno for call in calls if not any(kw.arg == "outcome" for kw in call.keywords)
    ]
    assert not unnamed, (
        "These HealthResult constructions do not name the outcome that caused them, so their "
        f"cause survives only as prose in `.error`: lines {unnamed}"
    )


# --------------------------------------------------------------------------
# AC7 — the stored column, and a backfill that invents nothing.
# --------------------------------------------------------------------------


def test_the_outcome_is_persisted_beside_the_bool_it_derives(db_session: Session):
    """AC7. `McpServer` carries the new field, and `record_health` writes it."""
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()

    record_health(
        db_session,
        server,
        HealthResult(
            outcome=McpHealthOutcome.TIMED_OUT, latency_ms=8000, error="No response within 8s"
        ),
    )

    assert server.last_health_outcome is McpHealthOutcome.TIMED_OUT
    assert server.last_health_ok is False


def test_a_server_nobody_has_checked_reads_as_outcome_not_recorded(db_session: Session):
    """A fresh registration has no outcome, and that is its own arm.

    `last_checked_at` empty already means never checked; the outcome column
    must agree rather than defaulting to a cause. A default of `TIMED_OUT`
    would paint every new registration red before anything dialled it.
    """
    server = McpServer(name="fresh", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    assert server.last_health_outcome is McpHealthOutcome.NOT_RECORDED
    assert server.last_checked_at == ""


def test_the_view_and_the_endpoint_carry_the_outcome(client, db_session: Session):
    """AC7. `mcp_registry.to_view`, `McpServerView` and `api/mcp_servers.py`.

    An integration assertion on purpose: the badge chooses all five of its
    arms from this field, so a field that stops at the service layer leaves
    the client with nothing to read but `last_health_error` prose — which
    AC11 forbids outright.
    """
    server = McpServer(name="github", transport="http", url="https://mcp.example/sse")
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    with patch("httpx.post", side_effect=httpx.TimeoutException("slow")):
        checked = client.post(f"/api/mcp-servers/{server.id}/health-check")

    assert checked.status_code == 200
    assert checked.json()["last_health_outcome"] == McpHealthOutcome.TIMED_OUT.value
    listed = client.get("/api/mcp-servers").json()
    assert listed[0]["last_health_outcome"] == McpHealthOutcome.TIMED_OUT.value


#: The `mcp_servers` schema as it stood before this ticket: health columns
#: present, outcome column absent. Built by hand rather than by dropping a
#: column, because that is the state a live database is actually in.
_PRE_1335_MCP_SERVERS = """
CREATE TABLE mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    transport TEXT NOT NULL DEFAULT 'http',
    url TEXT NOT NULL DEFAULT '',
    command TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '[]',
    auth_env_var TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tool_policy TEXT NOT NULL DEFAULT 'prompt',
    last_checked_at TEXT NOT NULL DEFAULT '',
    last_health_ok INTEGER NOT NULL DEFAULT 0,
    last_health_latency_ms INTEGER NOT NULL DEFAULT 0,
    last_health_error TEXT NOT NULL DEFAULT '',
    rate_limit_per_min INTEGER NOT NULL DEFAULT 0,
    tools_json TEXT NOT NULL DEFAULT '[]',
    tools_listed_at TEXT NOT NULL DEFAULT ''
)
"""


@pytest.fixture(name="pre_1335_engine")
def pre_1335_engine_fixture(tmp_path):
    """A database holding `mcp_servers` without the outcome column, and rows.

    Built in a fixture: a broken setup inside a test body fails in the call
    phase and is indistinguishable from the migration under test failing. The
    three rows are the three prose shapes the backfill must NOT read — a
    timeout, an HTTP error, and a success.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'pre1335.db'}")
    with engine.begin() as conn:
        conn.execute(text(_PRE_1335_MCP_SERVERS))
        for row_id, ok, error in (
            ("s-timeout", 0, "No response within 8.0s"),
            ("s-http", 0, "HTTP 502"),
            ("s-ok", 1, ""),
        ):
            conn.execute(
                text(
                    "INSERT INTO mcp_servers (id, name, created_at, updated_at, "
                    "last_checked_at, last_health_ok, last_health_error) VALUES "
                    "(:id, :id, '2026-01-01T00:00:00', '2026-01-01T00:00:00', "
                    "'2026-01-01T00:00:00', :ok, :error)"
                ).bindparams(id=row_id, ok=ok, error=error)
            )
    return engine


def test_the_migration_adds_the_column_and_is_idempotent(pre_1335_engine):
    """AC7. Through `migrations_mcp.add_columns_if_missing`.

    Every existing `mcp_servers` column was added this way, and the body stays
    in that module so the registry's cluster is not split.
    """
    with pre_1335_engine.begin() as conn:
        assert "last_health_outcome" not in table_columns(conn, "mcp_servers")
        m_mcp_server_health_outcome(conn)
        m_mcp_server_health_outcome(conn)
        assert "last_health_outcome" in table_columns(conn, "mcp_servers")


def test_the_backfill_never_guesses_a_cause_from_the_stored_prose(pre_1335_engine):
    """AC7's third named verification, and this ticket's top-ranked risk.

    "No response within 8.0s" is sitting in `last_health_error` on one of
    these rows, and the tempting backfill reads it and writes `TIMED_OUT`.
    That would commit AC4's defect — a synthesised value indistinguishable
    from a measured one — inside the fix for AC7. Every pre-existing row
    reads as outcome-not-recorded, including the one that succeeded.
    """
    with pre_1335_engine.begin() as conn:
        m_mcp_server_health_outcome(conn)
        rows = dict(
            conn.execute(text("SELECT id, last_health_outcome FROM mcp_servers")).fetchall()
        )

    assert rows == {
        "s-timeout": McpHealthOutcome.NOT_RECORDED.value,
        "s-http": McpHealthOutcome.NOT_RECORDED.value,
        "s-ok": McpHealthOutcome.NOT_RECORDED.value,
    }


def test_a_row_written_before_the_column_existed_reads_back_as_not_recorded(pre_1335_engine):
    """The same assertion through the ORM, which is how the API reads it.

    A column added with a DEFAULT satisfies the SQL test above while the model
    field still coerces or rejects the value; this is the arm the view
    actually traverses.
    """
    with pre_1335_engine.begin() as conn:
        m_mcp_server_health_outcome(conn)

    with Session(pre_1335_engine) as session:
        server = session.get(McpServer, "s-timeout")

    assert server is not None
    assert server.last_health_outcome is McpHealthOutcome.NOT_RECORDED
    # The prose is still there — it is the one thing the operator can act on —
    # and it is still not the channel the arm is chosen from.
    assert server.last_health_error == "No response within 8.0s"


def test_the_migration_is_scheduled_exactly_once():
    """AC7's real requirement: a migration nothing schedules is a column that
    exists in one developer's database.

    AC7 also said "registered append-only in `db/migrations.py`'s numbered
    list — not `db/versions/`", reasoning from the sibling `mcp_servers`
    columns, which were added that way. That list is now CLOSED, and two of
    this repo's own guards refuse an append to it:
    `test_migration_ids.test_ledger_covers_every_frozen_migration` ("Both are
    closed: add a new migration as a module in db/versions/ instead") and
    `test_migration_registry.test_migrations_is_the_frozen_list_then_the_chain`,
    which pins the chain root to the frozen tail — so appending also orphans
    every `db/versions/` migration's `after` link. `db/versions/` is therefore
    the only legal path, and the criterion's clause is stale rather than a
    choice available to this ticket.

    What the criterion was protecting is kept: the BODY is still in
    `db/migrations_mcp.py` beside its sibling columns, still goes through
    `add_columns_if_missing`, and the schema still has one history — the
    version chain is `migrations.py`'s own tail, not a second mechanism. The
    registration names the imported function rather than a wrapper, so
    `MIGRATIONS` holds the same callable this module imports.
    """
    registered = [
        migration_id for migration_id, fn in MIGRATIONS if fn is m_mcp_server_health_outcome
    ]
    assert len(registered) == 1, "the outcome migration is scheduled exactly once"

    # Scheduled on the version chain, which `migrations.py` appends to its
    # frozen list — one ordered history, which is what "not a second path"
    # actually means.
    assert registered[0] not in {migration_id for migration_id, _ in FROZEN_MIGRATIONS}
