"""Why an MCP health check ended the way it did.

Its own module, following `symbol_map_enums`: the health vocabulary is read by
the service, the table, the view and the client, and none of them needs the
rest of `enums.py` to say what a check found.

`HealthResult.ok` used to be one bool covering a timeout, a missing command, a
missing credential, an HTTP error, a non-JSON-RPC body and a refused
`initialize` — split only by prose in `.error`, and persisted that way. So
"this server is broken" and "we could not reach it from here" arrived as the
same fact, with different remedies, to an operator who had to read a sentence
to tell them apart.

The answer already existed one module over. `enums.GateOutcome` splits
`TIMEOUT` and `UNAVAILABLE` from `FAILED` behind `reached_no_verdict`, for the
same reason: "could not run" is a fact about the machine and goes to a person,
not to an agent asked to fix a failure that never happened. The property below
mirrors it deliberately, so the two cannot drift in meaning.
"""

from __future__ import annotations

from enum import StrEnum


class McpHealthOutcome(StrEnum):
    """What a check observed, as a closed value rather than as a sentence.

    Every arm is a cause somebody can act on, and the split that matters is
    `reached_no_verdict`: whether the remedy is the server's registration or
    the environment Loregarden runs in.
    """

    #: A real MCP `initialize` handshake came back. The only healthy arm.
    ANSWERED = "answered"

    # --- the server answered, and the answer was wrong (a verdict) ----------
    #: HTTP status >= 400.
    HTTP_ERROR = "http_error"
    #: A body with no JSON-RPC object in it at all.
    NOT_JSON_RPC = "not_json_rpc"
    #: Parsed, in protocol, and not an initialize result — a JSON-RPC error,
    #: or a 200 from something that is not an MCP server.
    REFUSED_INITIALIZE = "refused_initialize"

    # --- nothing was observed about the server (no verdict) -----------------
    #: Nothing answered inside the check's own timeout.
    TIMED_OUT = "timed_out"
    #: The registration is missing the field its transport needs, so nothing
    #: was ever dialled.
    NOT_CONFIGURED = "not_configured"
    #: The stdio command is not on PATH where Loregarden runs.
    COMMAND_NOT_FOUND = "command_not_found"
    #: `auth_env_var` names a variable that is not set here.
    CREDENTIAL_MISSING = "credential_missing"
    #: The connection or the subprocess failed, or the check itself raised.
    TRANSPORT_ERROR = "transport_error"
    #: Nobody recorded an outcome: a server never checked, or a row written
    #: before this column existed. Never a guessed cause — inventing one from
    #: the stored `last_health_error` prose would be a synthesised value
    #: indistinguishable from a measured one.
    NOT_RECORDED = "not_recorded"

    @property
    def reached_no_verdict(self) -> bool:
        """The check could not say whether the server is healthy.

        Mirrors `enums.GateOutcome.reached_no_verdict`, and means the same
        thing: nothing was observed about the subject, so the remedy is the
        environment rather than the subject. `NOT_RECORDED` is on this side
        because a row nothing wrote an outcome to cannot claim either way.
        """
        return self in (
            McpHealthOutcome.TIMED_OUT,
            McpHealthOutcome.NOT_CONFIGURED,
            McpHealthOutcome.COMMAND_NOT_FOUND,
            McpHealthOutcome.CREDENTIAL_MISSING,
            McpHealthOutcome.TRANSPORT_ERROR,
            McpHealthOutcome.NOT_RECORDED,
        )
