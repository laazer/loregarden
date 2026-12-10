#!/usr/bin/env bash
# The `loregarden` CLI, run from this checkout without installing it globally.
#   ./scripts/loregarden-cli.sh mcp list
#   ./scripts/loregarden-cli.sh mcp call loregarden_get_ticket ticket_id=42
#   ./scripts/loregarden-cli.sh db init --empty
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# The code always comes from THIS checkout — the script's own path. The database
# comes from the primary worktree, because there is only one of it and a linked
# worktree's `data/loregarden.db` is an empty file nobody meant to read.
#
# Keeping those two apart is the point. When one variable chose both, the only way
# to reach the live database was to `cd` into the main checkout, which silently ran
# whatever branch that checkout happened to be on — and a build that predates a
# migration writes rows the current code cannot spell.
# shellcheck source=lib/primary-checkout.sh
source "$ROOT/scripts/lib/primary-checkout.sh"

# The caller's own root, before it is defaulted below ("" when it had none). A
# command the CLI runs on the caller's behalf (`capacity run -- …`) gets that back
# instead of the primary checkout: a worktree's tests would otherwise read the
# primary's agent_context/ and pass or fail on code they never saw.
export LOREGARDEN_CALLER_REPO_ROOT="${LOREGARDEN_REPO_ROOT:-}"

if [ -z "${LOREGARDEN_REPO_ROOT:-}" ]; then
  if primary="$(resolve_primary_checkout)"; then
    LOREGARDEN_REPO_ROOT="$primary"
  else
    LOREGARDEN_REPO_ROOT="$ROOT"
  fi
fi
export LOREGARDEN_REPO_ROOT

# The same local overrides the dev server loads, from the checkout whose database
# this CLI opens. A run this CLI starts is spawned here, not by the server, so
# without them it ran in a different permission mode than the server's runs.
# shellcheck source=lib/local-env.sh
source "$ROOT/scripts/lib/local-env.sh"
load_local_env "$LOREGARDEN_REPO_ROOT"

# `uv run` needs the server directory, but a command the CLI runs on the
# caller's behalf (`capacity run -- bash .lefthook/scripts/…`) names paths
# relative to where the caller stood. Record it before leaving.
export LOREGARDEN_CALLER_CWD="$PWD"
cd "$ROOT/server"
exec uv run loregarden "$@"
