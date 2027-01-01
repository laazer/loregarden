#!/usr/bin/env bash
# Pre-push: refuse a push whose suite cannot start, before it queues for capacity.
#
#   push-prerequisites.sh server-tests | client-tests
#
# Holds no lease and runs no test. Asks only for what this push's suite will
# use: the server suite needs client/node_modules when the tests it selects run
# the TypeScript gates, and not otherwise.
#
# Also refuses LOREGARDEN_FULL_TESTS on a push of server code. The full suite
# does not fit the wall limit a push runs under: of the 16 pushes that asked for
# it up to 2026-12-26 none passed, 5 of them after the whole 30 minutes
# (lg-machine-resource-3545).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=hook-noninteractive.sh
source "$SCRIPT_DIR/hook-noninteractive.sh"
# shellcheck source=test-prerequisites.sh
source "$SCRIPT_DIR/test-prerequisites.sh"
# shellcheck source=push-base.sh
source "$SCRIPT_DIR/push-base.sh"

ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# Reap this repository's abandoned temps, then refuse a volume that cannot hold
# one suite. Runs here so the refusal happens before the capacity lease.
refuse_short_scratch() {
  # shellcheck source=pytest-temp-reap.sh
  source "$SCRIPT_DIR/pytest-temp-reap.sh"
  reap_scratch_temps "${TMPDIR:-/tmp}"
  if ! bash "$SCRIPT_DIR/server_python.sh" "$SCRIPT_DIR/scratch_space.py" check \
    --repo "$ROOT" --path "${TMPDIR:-/tmp}"; then
    exit 69
  fi
}

# Whether the tests this push runs include one that needs client/node_modules.
# Those say so through server/tests/toolchain.py. Asks the selector server-tests.sh
# asks; whenever that run would be the full suite, the answer is yes.
server_tests_need_client() {
  local base targets
  base="$(select_base "$ROOT")"
  if [ -z "$base" ]; then
    return 0
  fi
  # Its reason for refusing to narrow is server-tests.sh's to print.
  if ! targets="$(bash "$SCRIPT_DIR/server_python.sh" "$SCRIPT_DIR/select_pytest_targets.py" \
    --repo "$ROOT" --base "$base" ${SELECT_REACH[@]+"${SELECT_REACH[@]}"} 2>/dev/null)"; then
    return 0
  fi
  [ -n "$targets" ] || return 0
  local files=()
  while IFS= read -r target; do
    files+=("$ROOT/$target")
  done <<< "$targets"
  # The same predicate the selector applies (select_pytest_targets.py,
  # needs_client_modules): a real dependency on server/tests/toolchain.py, in
  # any of the spellings an import has, anchored so that a module which only
  # writes one into a fixture string does not count. Reading those files for
  # the helper *names* is what drifted from the selector in the first place
  # (lg-carry-product-3301): both halves of this pair quote them.
  local imports_toolchain='^[[:space:]]*('
  imports_toolchain+='from[[:space:]]+tests\.toolchain[[:space:]]'
  imports_toolchain+='|import[[:space:]]+tests\.toolchain([[:space:]]|$)'
  imports_toolchain+='|from[[:space:]]+tests[[:space:]]+import[[:space:]]+'
  imports_toolchain+='([^#]*[^[:alnum:]_])?toolchain([^[:alnum:]_]|$)'
  imports_toolchain+=')'
  # A file grep cannot read (exit 2) must not read as "needs nothing".
  local status=0
  grep -lqE "$imports_toolchain" "${files[@]}" || status=$?
  [ "$status" -ne 1 ]
}

require_client_toolchain() {
  # shellcheck source=ensure-node.sh
  source "$SCRIPT_DIR/ensure-node.sh"
  require_client_modules
}

refuse_full_suite() {
  [ -n "${LOREGARDEN_FULL_TESTS:-}" ] || return 0
  cat >&2 <<'EOF'
pre-push: LOREGARDEN_FULL_TESTS is refused on a push: the full server suite does not fit the
pre-push time limit, so the push would fail after holding this machine for up to 30 minutes.
Push without it. CI and the merge queue run every test before anything lands.
To test more first, commit, then run the area's own test files:
  .lefthook/scripts/capacity-run.sh "<area> tests" --footprint heavy -- \
    sh -c 'cd server && .venv/bin/pytest -n "$LOREGARDEN_CAPACITY_WORKERS" tests/test_<area>*.py'
Files that pass on the committed tree are not run again by the push.
EOF
  exit 1
}

case "${1:-}" in
  server-tests)
    # Missing venv is still resolve_server_runner's exit 1. The scratch check
    # runs through server_python and would otherwise answer 69 first.
    resolve_server_runner
    refuse_short_scratch
    refuse_full_suite
    if [ -x "$ROOT/client/node_modules/.bin/jest" ]; then
      exit 0 # installed: no need to spend the selection finding out
    fi
    if server_tests_need_client; then
      require_client_toolchain
    fi
    ;;
  client-tests)
    refuse_short_scratch
    require_client_toolchain
    ;;
  *)
    echo "push-prerequisites: usage: push-prerequisites.sh server-tests | client-tests" >&2
    exit 2
    ;;
esac
