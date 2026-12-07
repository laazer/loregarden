#!/usr/bin/env bash
# Transition gate: type-check a checkout's client, what `tsc -b` checks, with no
# incremental state.
#
# Usage: client-typecheck.sh --repo <root>
#
# Not `tsc -b`. A ticket worktree's client/node_modules is a symlink to the
# parent checkout's (toolchain_links.link_ignored_toolchains), and both
# tsconfigs keep their build info in node_modules/.tmp, so every tree on the
# machine would share one incremental state: concurrent gates write it at once,
# and its up-to-date check (newest input older than the build info) can skip a
# tree whose files are older than another tree's last build, passing work it
# never read. `--incremental false` reads every file and writes nothing.
#
# CONFIGS is the list `client/tsconfig.json`'s references name;
# server/tests/test_client_typecheck_gate.py fails when the two drift.
#
# Exit: 0 clean; tsc's status (non-zero, its own `file(line,col): error TS…`
# lines) on a type error; 69 (EX_UNAVAILABLE) when there is no client toolchain
# or no Node 20 to run it, so the orchestration runner sends it to a person
# rather than to the stage's agent. `npx --no-install tsc` with no node_modules
# exits 1, which the runner would read as a type error.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=hook-noninteractive.sh
source "$SCRIPT_DIR/hook-noninteractive.sh"

EX_UNAVAILABLE=69
CONFIGS=(tsconfig.app.json tsconfig.node.json)

repo=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo)
      [ $# -ge 2 ] || { echo "usage: $0 --repo <root>" >&2; exit 2; }
      repo="$2"
      shift 2
      ;;
    # The profile passes the same flags to every gate; a whole-project type
    # check has no narrower scope to honour.
    --scope | --base) shift 2 ;;
    *) echo "usage: $0 --repo <root>" >&2; exit 2 ;;
  esac
done
[ -n "$repo" ] || { echo "usage: $0 --repo <root>" >&2; exit 2; }
# Absolute before the `cd` below, or a relative --repo names nothing afterwards.
repo="$(cd "$repo" && pwd)"

client="$repo/client"
if [ ! -f "$client/tsconfig.json" ]; then
  echo "gate: tsc — $client has no tsconfig.json; nothing to type-check"
  exit 0
fi

tsc="$client/node_modules/.bin/tsc"
if [ ! -x "$tsc" ]; then
  echo "gate: tsc could not run: no $tsc (client/node_modules not installed or not linked)." >&2
  echo "Install it in the parent checkout: cd client && npm ci" >&2
  exit "$EX_UNAVAILABLE"
fi

# ensure-node.sh exits 1 when it cannot find Node 20; that is an environment
# problem, not a type error, so it is asked in a subshell and answered with 69.
if ! node_bin="$(bash -c 'source "$1/ensure-node.sh" >/dev/null 2>&1 && command -v node' _ "$SCRIPT_DIR")"; then
  echo "gate: tsc could not run: no Node >= 20 on PATH (found $(node --version 2>/dev/null || echo none))." >&2
  exit "$EX_UNAVAILABLE"
fi
PATH="$(dirname "$node_bin"):$PATH"

cd "$client"
for config in "${CONFIGS[@]}"; do
  echo "gate: tsc -p $config --incremental false ..."
  "$tsc" -p "$config" --incremental false --pretty false
done
