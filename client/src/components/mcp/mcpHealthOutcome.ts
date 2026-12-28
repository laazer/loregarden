/**
 * What a health check found, as the server now reports it.
 *
 * `McpServer.last_health_outcome` is a closed set of ten values
 * (`models/domain/mcp_health_enums.McpHealthOutcome`). It replaces reading a
 * single bool and a sentence: a timeout and a refused `initialize` used to
 * reach the operator as the same red badge with different prose, and the
 * remedies are opposite — fix the environment, or fix the registration.
 *
 * The split that matters is the one `enums.GateOutcome.reached_no_verdict`
 * already draws server-side: nothing was observed about the subject, so the
 * remedy is the environment rather than the subject.
 *
 * Both consumers (`McpHealthBadge` and `mcpRouting.switchboardServers`) read
 * the arms from here, so the two cannot drift. **Nothing here looks at
 * `last_health_error`**: a cause read out of prose is a guess, and that is the
 * defect this ticket removes rather than one to re-commit on the client.
 */

export const ANSWERED = 'answered';
/** Nobody recorded an outcome: never checked, or a row older than the column. */
export const NOT_RECORDED = 'not_recorded';

/** The server answered, and the answer was wrong — a verdict about the server. */
const ANSWERED_WRONGLY: ReadonlySet<string> = new Set([
  'http_error',
  'not_json_rpc',
  'refused_initialize',
]);

/** Nothing was observed about the server — a verdict about our environment. */
const REACHED_NO_VERDICT: ReadonlySet<string> = new Set([
  'timed_out',
  'not_configured',
  'command_not_found',
  'credential_missing',
  'transport_error',
]);

/** What each arm means when the check recorded no prose to go with it. */
const DEFAULT_CAUSE: Readonly<Record<string, string>> = {
  http_error: 'the server answered with an HTTP error',
  not_json_rpc: 'the answer was not JSON-RPC',
  refused_initialize: 'the server refused an MCP initialize',
  timed_out: 'nothing answered inside the check’s timeout',
  not_configured: 'the registration is missing the field its transport needs',
  command_not_found: 'the command is not on PATH where Loregarden runs',
  credential_missing: 'the credential it names is not set where Loregarden runs',
  transport_error: 'the connection failed before anything was observed',
};

export function answeredWrongly(outcome: string): boolean {
  return ANSWERED_WRONGLY.has(outcome);
}

export function reachedNoVerdict(outcome: string): boolean {
  return REACHED_NO_VERDICT.has(outcome);
}

/**
 * The cause to print beside the arm.
 *
 * The server's own sentence when it recorded one, because it names the port,
 * the variable or the status the operator has to go and look at; otherwise the
 * arm's own meaning, because an arm with no cause does not say which part of
 * the environment is at fault. The arm itself is never chosen from this.
 */
export function outcomeCause(outcome: string, recordedError: string): string {
  return recordedError || DEFAULT_CAUSE[outcome] || outcome;
}

/**
 * Whether this server is healthy, as a three-valued answer.
 *
 * `null` is "we do not know", and it covers both a server nobody has checked
 * and a row whose outcome nothing recorded. `last_health_ok` survives on those
 * rows and is true for the ones that happened to pass, so reading it would let
 * a check whose cause nothing recorded claim health.
 */
export function serverHealthy(server: {
  last_checked_at: string;
  last_health_outcome: string;
}): boolean | null {
  if (!server.last_checked_at) return null;
  if (server.last_health_outcome === NOT_RECORDED) return null;
  return server.last_health_outcome === ANSWERED;
}
