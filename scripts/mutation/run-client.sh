#!/usr/bin/env bash
# The TypeScript side of the mutation pilot (lg-build-verification-2639).
#
# Run it through the capacity ledger, never bare:
#
#     task mutation:client
#
# As on the server side, the reducer decides whether a score is reported and
# exits non-zero when it withholds one.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CLIENT="$REPO_ROOT/client"
OUT_DIR="${MUTATION_OUT_DIR:-$REPO_ROOT/mutation-out}"
CONTROL=""
while [ $# -gt 0 ]; do
  case "$1" in
    --control) CONTROL="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

# shellcheck source=/dev/null
. "$REPO_ROOT/.lefthook/scripts/test-workers.sh"

mkdir -p "$OUT_DIR"

# THE GRANT IS SPENT ONCE, NOT N TIMES OVER.
#
# client/jest.config.cjs:24-27 already reads $LOREGARDEN_CAPACITY_WORKERS and
# sets jest's maxWorkers from it. Stryker runs N workers, and each one spawns
# its own jest. Left alone that is N x N processes against a grant of N, which
# does not fail honestly — it presents as flake under load, which is the most
# expensive way for a capacity bug to show up.
#
# So: Stryker's concurrency takes the grant, and jest is forced to ONE worker
# inside each Stryker worker by unsetting the variable jest.config.cjs reads
# and passing --maxWorkers=1 explicitly (an explicit flag wins there).
STRYKER_CONCURRENCY="$TEST_WORKERS"
unset LOREGARDEN_CAPACITY_WORKERS
echo "stryker concurrency: $STRYKER_CONCURRENCY (jest: 1 worker inside each)"

cd "$CLIENT"
started=$(date +%s)
"${TEST_NICE[@]}" npx stryker run \
  --concurrency "$STRYKER_CONCURRENCY" \
  --jest.config '{"maxWorkers":1}' \
  || true  # Stryker exits non-zero on a surviving mutant; that is the pilot's normal outcome.
finished=$(date +%s)
echo "stryker wall clock: $((finished - started))s"

REPORT="$OUT_DIR/client-run.json"
[ -f "$REPORT" ] || { echo "stryker wrote no json report at $REPORT" >&2; exit 1; }

reduce_args=(--side client --report "$REPORT")
[ -n "$CONTROL" ] && reduce_args+=(--control "$CONTROL")
python3 "$REPO_ROOT/scripts/mutation/kill_matrix.py" "${reduce_args[@]}" \
  | tee "$OUT_DIR/client-reduced.json"
