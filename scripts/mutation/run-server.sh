#!/usr/bin/env bash
# The Python side of the mutation pilot (lg-build-verification-2639).
#
# Order is part of the spec: generate -> run -> collect -> reduce. A score
# reported before its control passed is a wrong-but-well-formed number, which
# is the failure mode this pilot exists to avoid, so the reducer — not this
# script — decides whether a score is reported at all, and exits non-zero when
# it withholds one.
#
# Run it through the capacity ledger, never bare:
#
#     task mutation:server
#
# mutmut reads [tool.mutmut] from the CWD and mutates a COPY at server/mutants/
# (runners/harness.py, change_cwd("mutants")), so this must run from server/ and
# never touches the working tree. `--control <file>` names the predictions,
# which AC-4 requires to have been written BEFORE the run.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SERVER="$REPO_ROOT/server"
OUT_DIR="${MUTATION_OUT_DIR:-$REPO_ROOT/mutation-out}"
CONTROL=""
while [ $# -gt 0 ]; do
  case "$1" in
    --control) CONTROL="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

# The worker budget this run was granted. Under capacity-run.sh this is the
# ledger's answer ($LOREGARDEN_CAPACITY_WORKERS); standalone it is half the
# cores. Running more than the grant paid for puts back the contention the
# queue exists to remove.
# shellcheck source=/dev/null
. "$REPO_ROOT/.lefthook/scripts/test-workers.sh"

KILL_MATRIX_DIR="$OUT_DIR/kill-matrix"
rm -rf "$KILL_MATRIX_DIR"
mkdir -p "$KILL_MATRIX_DIR" "$OUT_DIR"

# The plugin keys its rows by $MUTANT_UNDER_TEST, which mutmut sets per mutant
# (mutation/trampoline.py), and writes one file per mutant because each mutant
# is its own pytest process and a shared file would race.
export MUTMUT_KILL_MATRIX_DIR="$KILL_MATRIX_DIR"

PILOT_SOURCE="$(cd "$SERVER" && uv run python -c '
import tomllib, pathlib
print(tomllib.loads(pathlib.Path("pyproject.toml").read_text())["tool"]["mutmut"]["source_paths"][0])
')"
echo "pilot module: $PILOT_SOURCE"
echo "workers: $TEST_WORKERS"

# STAGE THE PLUGIN WHERE mutmut CAN ACTUALLY COPY IT.
#
# `also_copy` entries resolve against mutmut's CWD (server/), it copies with
# shutil.copy2 and never mkdirs the destination parent, and only mutants/
# itself goes on sys.path. So the plugin has to be a top-level file in server/
# at run time; a nested path is either silently skipped (it does not exist
# from here) or a FileNotFoundError. See the comment on `also_copy` in
# server/pyproject.toml for the three mutmut 3.8.1 lines that force this.
#
# It is staged, not committed, so the repository keeps one copy of the plugin,
# under scripts/mutation/ where the rest of the pilot lives.
STAGED_PLUGIN="$SERVER/mutmut_killers.py"
cleanup() { rm -f "$STAGED_PLUGIN"; }
trap cleanup EXIT
cp "$REPO_ROOT/scripts/mutation/mutmut_killers.py" "$STAGED_PLUGIN"

started=$(date +%s)
cd "$SERVER"
# `|| true`: mutmut exits non-zero whenever any mutant survived, which is the
# normal outcome of a pilot and not a failure of the run. The run's real
# failure modes are caught below — a missing .meta and an empty kill matrix
# both stop the collector — and the score is gated by the control after that.
"${TEST_NICE[@]}" uv run mutmut run || true
finished=$(date +%s)
wall_clock=$((finished - started))
echo "mutmut wall clock: ${wall_clock}s"

# The one failure mode this key has is the tool quietly doing nothing, so say
# so here rather than letting it surface as an empty review list six hundred
# seconds downstream. copy_also_copy_files skips a missing path with a bare
# `continue`, which is a silent failure by any reading of this repo's rules.
[ -f "$SERVER/mutants/mutmut_killers.py" ] || {
  echo "mutmut did not copy the kill-matrix plugin into its sandbox:" >&2
  echo "  expected $SERVER/mutants/mutmut_killers.py" >&2
  echo "  check [tool.mutmut] also_copy names a TOP-LEVEL file that exists in $SERVER" >&2
  exit 1
}

uv run python "$REPO_ROOT/scripts/mutation/collect_server_run.py" \
  --server-root "$SERVER" \
  --source "$PILOT_SOURCE" \
  --kill-matrix-dir "$KILL_MATRIX_DIR" \
  --wall-clock-seconds "$wall_clock" \
  --out "$OUT_DIR/server-run.json"

reduce_args=(--side server --report "$OUT_DIR/server-run.json")
[ -n "$CONTROL" ] && reduce_args+=(--control "$CONTROL")
# Exits 1 when the control did not pass. That is the point: no score is
# reported for a side whose control failed, and a zero exit beside a null
# score would read to a caller as a clean run.
uv run python "$REPO_ROOT/scripts/mutation/kill_matrix.py" "${reduce_args[@]}" \
  | tee "$OUT_DIR/server-reduced.json"
