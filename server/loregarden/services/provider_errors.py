"""A provider's own API or CLI erroring: one of the reasons a stage moves to the next provider.

The fallback chain's reasons, as an operator names them:

- **Out of tokens**: `ProviderUnavailableCause.USAGE_LIMIT` (`usage_limits`).
- **Still unavailable after retries**: `TRANSIENT_BUDGET_EXHAUSTED`, once the
  stage's transient-retry budget is spent.
- **Broken API or CLI**: `PROVIDER_ERROR`, read here. Retrying the same
  provider does not help, and another provider is ready now.
- **Blocked by its environment**: `HARNESS_BLOCKED`, a stage report of kind `harness`.
- **Model not on the plan**: `MODEL_UNAVAILABLE`, read here (`model_unavailable`).
  The account cannot use the model the run asked for; no retry changes that.

Only shapes measured in failed `agent_runs` are read here, never a guess at
wording a CLI might use. A quota refusal is the usage-limit reason, and the
machine's own network being down is `network_wait`'s to park, because every
provider would fail it the same way.

**Not the CLI's `terminal_reason: api_error`.** Every one of the 35 failed Claude
runs carrying it (to 2026-12-09) was the machine: 20 DNS failures, 10
connections lost mid-response, 2 sleeps, 5 quota refusals. Another provider would
have met the same machine, so those stay with the transient retry.
"""

from __future__ import annotations

import re

from loregarden.services.network_wait import is_network_unreachable
from loregarden.services.usage_limits import detect_usage_limit

#: (lowercased signature, what broke). Each one was measured in failed runs.
_CLI_SIGNATURES: tuple[tuple[str, str], ...] = (
    # Claude: 4 runs on 2026-10-11, the CLI's own runtime crashing on start.
    ("bun could not find a file", "its CLI crashed"),
    # Cursor: 28 runs from 2026-09-16 to 2026-11-27, refusing the checkout.
    ("workspace trust required", "its CLI refused to start in this checkout"),
    # Cursor: its transport reporting the API down (2026-09-23).
    ("retriableerror: [unavailable]", "its API was unavailable"),
    # A provider 5xx ("API Error: 529 Overloaded"), the shape `run_failure`
    # already reads as a harness failure. One failed run since 2026-07-01.
    ("api error: 5", "its API returned a server error"),
)


#: Lowercased signatures of a provider refusing the model itself. Measured: nine
#: Codex runs on 2026-12-03 ended `"code":"model_not_found"`,
#: `"subreason":"model_not_in_accessible_catalog"`, "The 'gpt-5.5' model is not
#: supported when using Codex with a ChatGPT account." The codes are the API's
#: own, so they hold when the prose is reworded.
_MODEL_SIGNATURES = (
    "model_not_found",
    "model_not_in_accessible_catalog",
    "model is not supported when using codex with a chatgpt account",
)

_MODEL_NAME = re.compile(r"the '(?P<model>[^']{1,80})' model is not supported", re.IGNORECASE)


def _cli_text(stdout: str, stderr: str) -> str:
    """stderr and the CLI's final line only: the rest of stdout is the agent's own
    writing, and an agent editing this module writes every signature in it."""
    last = next((line for line in reversed(stdout.splitlines()) if line.strip()), "")
    return f"{stderr}\n{last}"


def model_unavailable(stdout: str, stderr: str) -> str:
    """The provider's own words refusing the run's model, or "" when it did not."""
    text = _cli_text(stdout, stderr)
    lowered = text.lower()
    if not any(signature in lowered for signature in _MODEL_SIGNATURES):
        return ""
    named = _MODEL_NAME.search(text)
    model = f"'{named.group('model')}'" if named else "the requested model"
    return f"the account's plan does not include {model} (model_not_found)"


def provider_error(stdout: str, stderr: str) -> str:
    """What broke in the provider's API or CLI, or "" when nothing here says it did."""
    if detect_usage_limit(stdout, stderr) is not None or is_network_unreachable(stdout, stderr):
        return ""
    lowered = _cli_text(stdout, stderr).lower()
    return next((what for signature, what in _CLI_SIGNATURES if signature in lowered), "")


__all__ = ["model_unavailable", "provider_error"]
