/**
 * Words for the provider fallback chain (server `services/provider_fallback.py`):
 * the short provider names a one-line badge has room for, and each
 * unavailability cause said the way the server's block text says it.
 */

import type { LedgerAttempt, ProviderUnavailableCause } from "../api/types";

/** The settings section, and the agent actions that write the same thing, share this cache. */
export function fallbackChainQueryKey(slug: string) {
  return ["fallback-chain", slug] as const;
}

const SHORT_PROVIDER_NAMES: Record<string, string> = {
  claude: "Claude",
  cursor: "Cursor",
  codex: "Codex",
  lmstudio: "LM Studio",
  opencode: "OpenCode",
};

/** "Codex" for `codex`; an adapter this build does not know reads as its id. */
export function providerName(adapter: string): string {
  return SHORT_PROVIDER_NAMES[adapter] ?? adapter;
}

/** Mid-sentence, matching the server's `CAUSE_WORDS`. */
export const CAUSE_PHRASE: Record<ProviderUnavailableCause, string> = {
  usage_limit: "out of quota",
  binary_missing: "CLI not installed",
  auth_failure: "not signed in",
  transient_budget_exhausted: "still failing after retries",
  harness_blocked: "blocked by its environment",
  provider_error: "API or CLI broken",
  model_unavailable: "model not on the plan",
};

/** At the start of a row in the Unavailable-now panel. */
export const CAUSE_LABEL: Record<ProviderUnavailableCause, string> = {
  usage_limit: "Out of quota",
  binary_missing: "CLI not installed",
  auth_failure: "Not signed in",
  transient_budget_exhausted: "Still failing after retries",
  harness_blocked: "Blocked by its environment",
  provider_error: "API or CLI broken",
  model_unavailable: "Model not on the plan",
};

export function isUnavailableCause(value: string): value is ProviderUnavailableCause {
  return value in CAUSE_PHRASE;
}

/**
 * "Codex → Claude · out of quota" for a run that moved providers, or null.
 *
 * Null whenever any part is missing: a badge reading "unknown → unknown" would
 * claim a switch it cannot describe, and a run that did not switch has none.
 */
export function switchBadgeText(attempt: LedgerAttempt): string | null {
  const from = attempt.switched_from ?? "";
  const to = attempt.ran_on ?? "";
  const cause = attempt.switch_cause ?? "";
  if (!from || !to || !isUnavailableCause(cause)) return null;
  return `${providerName(from)} → ${providerName(to)} · ${CAUSE_PHRASE[cause]}`;
}
