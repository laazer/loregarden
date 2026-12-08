#!/usr/bin/env bash
# Transition gate (and its fixer): oxlint over a checkout's client.
#
# Usage: client-oxlint.sh --repo <root> [--fix]
#
# Replaces `cd client && npx --no-install oxlint .`, which exits 1 when the
# checkout has no client/node_modules, so a missing linter read as lint errors
# and went to the stage's agent as work (client-toolchain.sh).
#
# Exit: 0 clean; oxlint's status (non-zero, its own diagnostics) on a lint
# error; 69 (EX_UNAVAILABLE) when there is no client toolchain or no Node 20.
# With --fix, oxlint's status after fixing what it can; the fixer's caller
# ignores it and re-runs the gate.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=hook-noninteractive.sh
source "$SCRIPT_DIR/hook-noninteractive.sh"
# shellcheck source=client-toolchain.sh
source "$SCRIPT_DIR/client-toolchain.sh"

usage() { echo "usage: $0 --repo <root> [--fix]" >&2; exit 2; }

repo=""
fix=()
while [ $# -gt 0 ]; do
  case "$1" in
    --repo)
      [ $# -ge 2 ] || usage
      repo="$2"
      shift 2
      ;;
    --fix) fix=(--fix); shift ;;
    # The profile passes the same flags to every gate; oxlint lints the whole
    # client, which has no narrower scope to honour.
    --scope | --base) shift 2 ;;
    *) usage ;;
  esac
done
[ -n "$repo" ] || usage
repo="$(cd "$repo" && pwd)"

client="$repo/client"
if [ ! -f "$client/package.json" ]; then
  echo "gate: oxlint — $client has no package.json; nothing to lint"
  exit 0
fi

require_client_tool "$client" oxlint

cd "$client"
echo "gate: oxlint ${fix[*]:+${fix[*]} }."
# oxlint picks its output format from the environment: `::error` lines under
# GitHub Actions, `agent` when it sees an agent's variables, a code frame
# otherwise. Pinned, the gate reads the same wherever the server runs, and
# names file:line:col, the rule and its fix for the agent that gets the work.
"$CLIENT_TOOL" --format agent ${fix[@]+"${fix[@]}"} .
