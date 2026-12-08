#!/usr/bin/env bash
# Source from a transition-gate script that runs a client tool (tsc, oxlint).
#
#   source "$SCRIPT_DIR/client-toolchain.sh"
#   require_client_tool "$client" tsc    # sets CLIENT_TOOL, puts Node 20 on PATH
#
# A missing toolchain is a fact about the machine, not about the work, so it
# exits 69 (EX_UNAVAILABLE): the orchestration runner parks the gate for a
# person or a retry instead of sending the stage's agent to "fix" it. Running
# the tool through `npx --no-install` gets this wrong: with no node_modules npx
# prints "npx canceled due to missing packages" and exits 1, which the runner
# reads as the tool's own failure.

EX_UNAVAILABLE=69

require_client_tool() {
  local client="$1" tool="$2" node_bin
  CLIENT_TOOL="$client/node_modules/.bin/$tool"
  if [ ! -x "$CLIENT_TOOL" ]; then
    echo "gate: $tool could not run: no $CLIENT_TOOL (client/node_modules not installed or not linked)." >&2
    echo "Install it in the parent checkout: cd client && npm ci" >&2
    exit "$EX_UNAVAILABLE"
  fi
  # ensure-node.sh exits 1 when it cannot find Node 20; that is an environment
  # problem, not the tool's verdict, so it is asked in a subshell and answered with 69.
  if ! node_bin="$(bash -c 'source "$1/ensure-node.sh" >/dev/null 2>&1 && command -v node' _ "$SCRIPT_DIR")"; then
    echo "gate: $tool could not run: no Node >= 20 on PATH (found $(node --version 2>/dev/null || echo none))." >&2
    exit "$EX_UNAVAILABLE"
  fi
  PATH="$(dirname "$node_bin"):$PATH"
}
