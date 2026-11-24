import type { McpServerView } from "../../api/client";
import {
  ANSWERED,
  NOT_RECORDED,
  answeredWrongly,
  outcomeCause,
  reachedNoVerdict,
} from "./mcpHealthOutcome";

function checkedAgo(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, (Date.now() - then) / 1000);
  if (seconds < 90) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  return hours < 24 ? `${hours}h ago` : `${Math.round(hours / 24)}d ago`;
}

/**
 * What the last health check found, or that there has not been one.
 *
 * It answers: did this server answer, and if it did not, was that the server's
 * fault or ours? The remedy for the second case is the "Check now" button in
 * the detail pane, after the environment is fixed — which is why "the server
 * answered wrongly" and "nothing answered" are separate arms rather than one
 * red badge whose prose the operator has to read to tell them apart.
 *
 * Five arms, none reading as healthy but the first:
 *
 * - **answered** — the only healthy one.
 * - **answered wrongly** — reachable, and the answer was not MCP. Fix the
 *   registration.
 * - **no verdict** — nothing was observed: a timeout, a missing command, a
 *   missing credential, a transport failure, a registration that was never
 *   dialled. Fix the environment.
 * - **never checked** — an open question, not a verdict.
 * - **outcome not recorded** — a row written before the outcome column
 *   existed. Unknown styling, never ok styling: `last_health_ok` survives on
 *   those rows and is true for the ones that passed, so trusting it would turn
 *   an unrecorded outcome into a claim.
 *
 * Every arm is chosen from `last_health_outcome` alone. The prose in
 * `last_health_error` is printed as the cause and never matched on: a server
 * can answer wrongly with "upstream timed out" in its own error body, and a
 * check can time out with no prose at all.
 *
 * It is a span inside an already-clickable row, so it adds no tab stop, and
 * its meaning is in its text rather than in a `title` no keyboard reaches.
 */
export function McpHealthBadge({ server }: { server: McpServerView }) {
  if (!server.last_checked_at) {
    return <span className="mcp-health mcp-health--unknown">never checked</span>;
  }

  const when = checkedAgo(server.last_checked_at);
  const outcome = server.last_health_outcome;
  const since = when ? <span className="mcp-health-when"> · {when}</span> : null;

  if (outcome === ANSWERED) {
    return (
      <span className="mcp-health mcp-health--ok">
        answered · {server.last_health_latency_ms}ms
        {since}
      </span>
    );
  }

  if (outcome === NOT_RECORDED) {
    // No cause is printed, because none was recorded and inventing one from
    // the stored prose is exactly what the backfill refuses to do.
    return (
      <span className="mcp-health mcp-health--unknown">
        outcome not recorded
        {since}
      </span>
    );
  }

  if (answeredWrongly(outcome)) {
    return (
      <span className="mcp-health mcp-health--bad" title={server.last_health_error}>
        answered wrongly — {outcomeCause(outcome, server.last_health_error)}
        {since}
      </span>
    );
  }

  if (reachedNoVerdict(outcome)) {
    return (
      <span className="mcp-health mcp-health--no-verdict" title={server.last_health_error}>
        no verdict — {outcomeCause(outcome, server.last_health_error)}
        {since}
      </span>
    );
  }

  // An outcome this client has not met: say so rather than reading it as
  // either answer. A newer server arm must not render as healthy here.
  return (
    <span className="mcp-health mcp-health--unknown">
      outcome not recognised — {outcome}
      {since}
    </span>
  );
}
