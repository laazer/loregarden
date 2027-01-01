#!/usr/bin/env bash
# Pre-push: the "Server (Python)" CI job (.github/workflows/ci.yml) — ruff lint,
# ruff format check, pytest — with pytest narrowed to the tests the pushed
# commits can actually break.
#
# The lint steps still run over everything; they cost seconds. pytest does not:
# the full suite is five minutes on an idle machine and worse under load, which
# is how a pre-push hook teaches people to reach for --no-verify.
# select_pytest_targets.py walks the import graph. A push never runs the full
# suite: it runs at most LOREGARDEN_PUSH_TEST_FILES (default 40) files nearest
# the change, or an even sample of the suite when it cannot map the change, and
# says what it left out (push-base.sh). A landing does the same with a larger
# budget, LOREGARDEN_LAND_TEST_FILES (default 300).
#
# This means a green push no longer *proves* green CI. CI still runs the whole
# suite on every PR, so a miss costs a slower signal, not an unguarded merge.
# LOREGARDEN_FULL_TESTS=1 forces the full run; LOREGARDEN_TESTS_BASE=<ref>
# overrides the base, to ask what a given range would run.
#
# Land verification runs this too (agent_context/orchestration/loregarden.yaml),
# in a detached tree at the candidate merge, with LOREGARDEN_TESTS_BASE set to
# the target's tip — so a landing runs at most 300 of the tests nearest its own
# diff (push-base.sh).
#
# --lint-only stops after the ruff steps: push-server-tests.sh asks for that when
# every test this would run has already passed on this tree.
set -euo pipefail

LINT_ONLY=""
[ "${1:-}" = "--lint-only" ] && LINT_ONLY=1

# shellcheck source=hook-noninteractive.sh
source "$(cd "$(dirname "$0")" && pwd)/hook-noninteractive.sh"
# shellcheck source=test-workers.sh
source "$(cd "$(dirname "$0")" && pwd)/test-workers.sh"
# shellcheck source=push-progress.sh
source "$(cd "$(dirname "$0")" && pwd)/push-progress.sh"
# shellcheck source=test-count-guard.sh
source "$(cd "$(dirname "$0")" && pwd)/test-count-guard.sh"
# shellcheck source=test-prerequisites.sh
source "$(cd "$(dirname "$0")" && pwd)/test-prerequisites.sh"
# shellcheck source=push-base.sh
source "$(cd "$(dirname "$0")" && pwd)/push-base.sh"
# shellcheck source=pytest-temp-reap.sh
source "$(cd "$(dirname "$0")" && pwd)/pytest-temp-reap.sh"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY_ROOT="$ROOT/server"

cd "$PY_ROOT"

resolve_server_runner

# A private temp root for this run, because pytest's own cleanup is not safe
# against a concurrent session. `_pytest.tmpdir` garbage-collects the older
# `pytest-of-<user>/pytest-N` directories it finds at session start — so two
# pytest runs sharing the default root will delete each other's trees, and the
# loser dies in `pytest_sessionfinish`:
#
#   shutil.py: if os.path.samestat(orig_st, os.fstat(dirfd)):
#   FileNotFoundError: [Errno 2] No such file or directory
#
# `rmtree(basetemp, ignore_errors=True)` does not cover that `fstat`, so the
# session exits non-zero *after* reporting every test passed — a green suite and
# a rejected push, which reads as a flaky test and is not one. This machine runs
# the control plane against its own tickets, so a second pytest is ordinary
# rather than exotic. Observed twice on one branch before it was diagnosed.
#
# Naming a basetemp fixes it twice over. The root is unique per invocation, so
# no other session can prune it — and `pytest_sessionfinish` skips that cleanup
# entirely when `--basetemp` was given (`_given_basetemp is None` guards it), so
# the crashing call is not reached at all.
#
# That also means pytest leaves the tree behind, and this trap is the only thing
# that removes it — not a belt-and-braces extra. It must never fail the push on
# its own: a temp dir that outlives a run costs disk, a cleanup that raises
# costs the push.
#
# A trap does not run when the shell is killed, so before claiming a new root we
# remove the ones whose owner is gone: on this machine TMPDIR is a small scratch
# volume, and one abandoned tree fails every later suite with ENOSPC.
reap_scratch_temps "${TMPDIR:-/tmp}"
RUN_TEMP="$(mktemp -d "${TMPDIR:-/tmp}/loregarden-pytest-XXXXXX")"
stamp_pytest_temp_root "$RUN_TEMP"
# pytest OWNS its basetemp: given one, `_pytest.tmpdir` rmtree's it at the first
# `tmp_path` use, which is after collection. So the count file lives beside that
# directory rather than inside it; in it, a serial run would have its recorded
# count deleted by the first test that asks for a temp dir, and the judge would
# report COULD NOT RUN for a suite that ran.
BASETEMP="$RUN_TEMP/pytest"
mkdir -p "$BASETEMP"
# Sidecar the pytest plugin writes when server/loregarden moved under the run.
# Read on EXIT before this temp root is removed.
export LOREGARDEN_PACKAGE_DRIFT_FILE="$RUN_TEMP/package-tree-drift.json"
# A push's time budget: what the whole run (lint, selection, pytest) should take
# under the file budget in push-base.sh. Reported at the end of every push run,
# never enforced: a slow push under load is the ledger's problem, not a defect.
PUSH_BUDGET_SECONDS="${LOREGARDEN_PUSH_BUDGET_SECONDS:-300}"
if ! [[ "$PUSH_BUDGET_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
  echo "server-tests: LOREGARDEN_PUSH_BUDGET_SECONDS must be a positive integer, got '$PUSH_BUDGET_SECONDS'" >&2
  exit 2
fi
# The time limit, push or landing. At this many seconds from the start of this
# script wall_limit.py stops pytest and names the slowest files so far, unless a
# test finished in the last TEST_STALL_SECONDS: then the run is slow, not hung,
# and goes on, saying so, until nothing finishes for that long.
# The push budget above only reports; this one fails.
TEST_WALL_LIMIT_SECONDS="${LOREGARDEN_TEST_WALL_LIMIT_SECONDS:-1800}"
if ! [[ "$TEST_WALL_LIMIT_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
  echo "server-tests: LOREGARDEN_TEST_WALL_LIMIT_SECONDS must be a positive integer, got '$TEST_WALL_LIMIT_SECONDS'" >&2
  exit 2
fi
# Above pytest's own 300s per-test timeout, so one slow test is never a stall.
TEST_STALL_SECONDS="${LOREGARDEN_TEST_STALL_SECONDS:-600}"
if ! [[ "$TEST_STALL_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
  echo "server-tests: LOREGARDEN_TEST_STALL_SECONDS must be a positive integer, got '$TEST_STALL_SECONDS'" >&2
  exit 2
fi
RUN_STARTED=$SECONDS
LEFTHOOK_SCRIPTS="$ROOT/.lefthook/scripts"
RAN_FILES=0
FULL_SUITE_REASON=""
# Every push run, however it ends: its time against the budget, and a line in
# push_run_log.py, which counts the full-suite runs. A landing is not a push.
# The count and per-file times are pytest's own, when it got that far; the
# workspace Metrics page reads them.
push_run_finish() {
  local rc="$1" elapsed=$((SECONDS - RUN_STARTED)) requested=()
  [ -z "${LOREGARDEN_TESTS_BASE:-}" ] || return 0
  echo "pre-push: server-tests took ${elapsed}s of a ${PUSH_BUDGET_SECONDS}s budget"
  if [ "$elapsed" -gt "$PUSH_BUDGET_SECONDS" ]; then
    echo "pre-push: over budget by $((elapsed - PUSH_BUDGET_SECONDS))s (push_run_log.py report shows the trend)"
  fi
  [ -z "${LOREGARDEN_FULL_TESTS:-}" ] || requested=(--requested)
  bash "$LEFTHOOK_SCRIPTS/server_python.sh" "$LEFTHOOK_SCRIPTS/push_run_log.py" record \
    --repo "$ROOT" --elapsed "$elapsed" --budget "$PUSH_BUDGET_SECONDS" --exit "$rc" \
    --files "$RAN_FILES" --full-suite-reason "$FULL_SUITE_REASON" ${requested[@]+"${requested[@]}"} \
    --durations "${LOREGARDEN_FILE_DURATIONS_FILE:-}" --test-count "${LOREGARDEN_TEST_COUNT_FILE:-}" ||
    echo "pre-push: WARNING: could not record this run in push_run_log.py; the push itself is unaffected" >&2
}
# This run's own basetemp: measured on the way out, then removed. The size is
# the only honest source for how much room one suite needs (the scratch-space checker),
# and the removal is the only thing that ever removes it, so a failure to remove
# is said out loud rather than swallowed — the next run inherits the space.
release_pytest_temp_root() {
  local size_kb
  size_kb="$(du -sk "$RUN_TEMP" 2>/dev/null | cut -f1)"
  if [ -n "$size_kb" ]; then
    bash "$LEFTHOOK_SCRIPTS/server_python.sh" "$LEFTHOOK_SCRIPTS/scratch"_space.py record \
      --repo "$ROOT" --volume "${TMPDIR:-/tmp}" --bytes "$((size_kb * 1024))" ||
      echo "server-tests: WARNING: could not record this run's scratch use; the run itself is unaffected" >&2
  fi
  if [ -d "$RUN_TEMP" ] && ! rm -rf "$RUN_TEMP" 2>/dev/null; then
    echo "server-tests: WARNING: could not remove this run's temp root $RUN_TEMP" \
      "($(du -sh "$RUN_TEMP" 2>/dev/null | cut -f1) on ${TMPDIR:-/tmp}); a later run reaps it by pid" >&2
  fi
}

# Keep this late backstop for direct invocations that bypass push-prerequisites.
# It still refuses before pytest starts and uses EX_UNAVAILABLE for no test run.
if ! bash "$LEFTHOOK_SCRIPTS/server_python.sh" "$LEFTHOOK_SCRIPTS/scratch_space.py" check \
  --repo "$ROOT" --path "${TMPDIR:-/tmp}"; then
  exit 69
fi

# A failure on a volume that has less room than a suite is known to need is
# ENOSPC, whatever test it surfaced in. Said here with the volume, its free bytes
# and the reaper, so the first failure above is read for what it is.
report_scratch_space_on_failure() {
  [ "$1" -eq 0 ] && return 0
  bash "$LEFTHOOK_SCRIPTS/server_python.sh" "$LEFTHOOK_SCRIPTS/scratch"_space.py check \
    --repo "$ROOT" --path "${TMPDIR:-/tmp}" >/dev/null || true
}

# PACKAGE-TREE-MOVED from the sidecar, not from pytest text. Missing or empty
# is a stable tree; unreadable is a WARNING, never swallowed.
report_package_tree_drift() {
  local sidecar="${LOREGARDEN_PACKAGE_DRIFT_FILE:-}"
  if [ -z "$sidecar" ] || [ ! -e "$sidecar" ]; then
    return 0
  fi
  if [ ! -r "$sidecar" ]; then
    echo "server-tests: WARNING: could not read the package-tree drift sidecar ${sidecar}; the pytest failure above is unread for drift" >&2
    return 0
  fi
  local report=""
  if command -v jq >/dev/null 2>&1; then
    if ! report="$(jq -r '
      (.changed // []) as $changed
      | (.added // []) as $added
      | (.removed // []) as $removed
      | ($changed + $added + $removed) as $paths
      | if ($paths | length) == 0 then empty
        else
          "PACKAGE-TREE-MOVED: \($paths | length) server/loregarden path(s) changed while pytest ran.",
          ($changed[] | "  changed: \(.)"),
          ($added[] | "  added: \(.)"),
          ($removed[] | "  removed: \(.)"),
          "This red is the tree moving rather than a code defect. Retry git push on a stable checkout."
        end
    ' "$sidecar")"; then
      echo "server-tests: WARNING: could not read the package-tree drift sidecar ${sidecar}; the pytest failure above is unread for drift" >&2
      return 0
    fi
  elif ! report="$(python3 -c '
import json, sys
path = sys.argv[1]
try:
    payload = json.load(open(path, encoding="utf-8"))
except (OSError, json.JSONDecodeError, TypeError, ValueError):
    sys.exit(2)
changed = list(payload.get("changed") or [])
added = list(payload.get("added") or [])
removed = list(payload.get("removed") or [])
paths = changed + added + removed
if not paths:
    sys.exit(0)
print(f"PACKAGE-TREE-MOVED: {len(paths)} server/loregarden path(s) changed while pytest ran.")
for path_name in changed:
    print(f"  changed: {path_name}")
for path_name in added:
    print(f"  added: {path_name}")
for path_name in removed:
    print(f"  removed: {path_name}")
print("This red is the tree moving rather than a code defect. Retry git push on a stable checkout.")
' "$sidecar")"; then
    echo "server-tests: WARNING: could not read the package-tree drift sidecar ${sidecar}; the pytest failure above is unread for drift" >&2
    return 0
  fi
  if [ -n "$report" ]; then
    printf '%s\n' "$report" >&2
  fi
}

trap 'rc=$?; progress_finish "$rc"; report_package_tree_drift; push_run_finish "$rc"; report_scratch_space_on_failure "$rc"; release_pytest_temp_root' EXIT
STEPS=5
[ -n "$LINT_ONLY" ] && STEPS=3
progress_begin "server-tests" "$STEPS"

# Fail fast. `-x` stops at the first failure instead of collecting every one,
# because the first failure is the only one worth reading: a cascade dominates
# the output and picks the wrong suspect. One recorded run here showed 54
# "unable to find an element" errors downstream of 4 real timeouts, and counting
# symptoms sent the diagnosis to the wrong file.
#
# It also bounds the cost of a bad push on a loaded box. The full-suite fallback
# is ~45 minutes idle and over 90 under load; stopping at the first red returns
# the answer in the time it takes to reach it.
#
# `-x` alone only helps once the run reaches the failure, so the order matters
# as much: `--ff` runs last push's failures first (the re-push after a fix
# answers in seconds, not another full run), and a full run starts with the
# tests the change reaches (pytest_run_first.py). One broken test once surfaced
# 23 minutes into a full run forced by a `lefthook.yml` edit, and its one-line
# fix paid 30 more.
#
# `--maxschedchunk=1` is what makes that order real under xdist. Load
# scheduling otherwise hands each worker a contiguous quarter of its share up
# front, so everything at the front of the collection queues behind worker 1
# alone (the #938 replay: 858 tests ahead of the broken one, all on one worker).
# One at a time, workers take tests in collection order. Measured on 2337 tests
# at -n 4: 412s vs 408s and 345s vs 362s, i.e. within run-to-run noise.
#
# A narrowed run needs no plugin: the selector prints the closest tests first
# and pytest collects files in the order it is handed them.
#
# CI still runs to completion without `-x`, so the total count is never lost —
# this only changes which report arrives first, and how long a broken push waits
# to be told.

progress_step "ruff check"
"${RUFF_CMD[@]}" check .

progress_step "ruff format --check"
"${RUFF_CMD[@]}" format --check .

progress_step "ruff on scripts outside server/"
bash "$ROOT/.lefthook/scripts/py-scripts-ruff.sh" check
bash "$ROOT/.lefthook/scripts/py-scripts-ruff.sh" format --check
if [ -n "$LINT_ONLY" ]; then
  exit 0
fi

BASE="$(select_base "$ROOT")"

progress_step "select tests"
TARGETS=""
SELECT_REASON=""
# The tests a full run starts with: what the diff's mappable part reaches (see
# run_first in select_pytest_targets.py). Written by the selector in every case
# it runs; empty when it did not.
RUN_FIRST_REPO="$RUN_TEMP/run-first-repo.txt"
: > "$RUN_FIRST_REPO"
if [ -z "$BASE" ]; then
  SELECT_REASON="no @{push} or origin/main to diff against"
else
  ERR_FILE="$(mktemp)"
  set +e
  # The server interpreter, not `python3`: a 3.9 on PATH cannot parse a module
  # using `match`, and an import graph missing its edges selects too little.
  TARGETS="$(bash "$ROOT/.lefthook/scripts/server_python.sh" "$ROOT/.lefthook/scripts/select_pytest_targets.py" --repo "$ROOT" --base "$BASE" ${SELECT_REACH[@]+"${SELECT_REACH[@]}"} --run-first-out "$RUN_FIRST_REPO" 2>"$ERR_FILE")"
  SELECT_STATUS=$?
  set -e
  if [ $SELECT_STATUS -ne 0 ]; then
    TARGETS=""
    SELECT_REASON="$(cat "$ERR_FILE")"
  elif [ -s "$ERR_FILE" ]; then
    # A push's budget: what it left out, and why it did not run everything.
    sed 's/^/pre-push: /' "$ERR_FILE"
  fi
  rm -f "$ERR_FILE"
fi
# Asked for in full: the selection still orders the run, it no longer narrows it.
if [ -n "${LOREGARDEN_FULL_TESTS:-}" ]; then
  TARGETS=""
  SELECT_REASON="LOREGARDEN_FULL_TESTS is set"
fi

# The plugin records what collection found, and counts tests into the progress
# file. The count is always recorded; the progress half does nothing when no
# capacity holder named a file.
export PYTHONPATH="$ROOT/.lefthook/scripts${PYTHONPATH:+:$PYTHONPATH}"

# Where this run's collection records how many tests it found. Private to this
# invocation (under $RUN_TEMP, removed by the trap above), never the progress
# file, and written only by the plugin. run_and_judge reads it after pytest
# exits: a run that collected nothing fails this push whatever pytest's own
# code was, and a run that recorded no count at all fails it differently.
export LOREGARDEN_TEST_COUNT_FILE="$RUN_TEMP/test-count.json"

# Per-file times so far (pytest_file_durations.py), which wall_limit.py names
# when it stops a run; and that limit, counted from the start of this script.
export LOREGARDEN_FILE_DURATIONS_FILE="$RUN_TEMP/file-durations.json"
WALL_LIMIT=(python3 "$LEFTHOOK_SCRIPTS/wall_limit.py" --seconds "$TEST_WALL_LIMIT_SECONDS" --stall "$TEST_STALL_SECONDS"
  --elapsed "$((SECONDS - RUN_STARTED))" --durations "$LOREGARDEN_FILE_DURATIONS_FILE" --)

# Before pytest writes a byte: a volume with less room than a suite has been
# measured to need will fail, and it will fail inside whichever test was writing.
# Say it here instead, with the volume, its free bytes and the reaper to run.
# Unmeasured means no requirement, so this passes until a run has measured one.
# Exits 69 (EX_UNAVAILABLE, gate_runner.GATE_EX_UNAVAILABLE), not 2: no test
# ran, so this is a fact about the machine, not a verdict on the code. A 2 was
# read as "the tests failed", and `landing_refused` stands a FAILED refusal
# until a tip moves — so one full scratch volume wedged every later landing of
# lg-carry-product-3506 at the same tips, with nothing a repair turn could fix.
if [ -z "$TARGETS" ]; then
  FULL_SUITE_REASON="${SELECT_REASON:-selection unavailable}"
  echo "pre-push: full pytest run — $FULL_SUITE_REASON"
  # pytest runs from server/; the selector names files from the repo root.
  RUN_FIRST="$RUN_TEMP/run-first.txt"
  sed 's#^server/##' "$RUN_FIRST_REPO" > "$RUN_FIRST"
  RUN_FIRST_COUNT="$(grep -c . "$RUN_FIRST" || true)"
  if [ "$RUN_FIRST_COUNT" -gt 0 ]; then
    echo "pre-push: running first the ${RUN_FIRST_COUNT} test file(s) the change reaches, then the rest"
  fi
  progress_step "pytest, full suite"
  run_and_judge pytest -- "${WALL_LIMIT[@]}" env LOREGARDEN_REPO_ROOT="$ROOT" "${TEST_NICE[@]}" "${RUN[@]}" \
    pytest -x --ff -q -n "$TEST_WORKERS" --basetemp="$BASETEMP" --dist loadgroup --maxschedchunk=1 -p pytest_push_progress -p pytest_file_durations \
    -p pytest_run_first --run-first="$RUN_FIRST"
else
  # Paths arrive repo-relative; pytest runs from server/.
  FILES=()
  while IFS= read -r target; do
    [ -n "$target" ] || continue
    rel="${target#server/}"
    if [ ! -f "$PY_ROOT/$rel" ]; then
      # A path pytest cannot collect is reported as a pass, not an error, so a
      # stale selection would look exactly like a green suite. This check is
      # earlier and narrower than the judge, and stays as it is.
      echo "pre-push: selector named a missing file: $target" >&2
      exit 1
    fi
    FILES+=("$rel")
  done <<< "$TARGETS"

  RAN_FILES=${#FILES[@]}
  echo "pre-push: ${#FILES[@]} test file(s) reach the pushed changes, closest first:"
  printf '  %s\n' "${FILES[@]}"
  echo "pre-push: (CI and the merge queue run the full suite)"
  # One or two files run in-process: starting workers cost more than the tests
  # (workers_for_files, test-workers.sh).
  TEST_WORKERS="$(workers_for_files "${#FILES[@]}")"
  progress_step "pytest on ${#FILES[@]} file(s)"
  run_and_judge pytest -- "${WALL_LIMIT[@]}" env LOREGARDEN_REPO_ROOT="$ROOT" "${TEST_NICE[@]}" "${RUN[@]}" \
    pytest -x --ff -q -n "$TEST_WORKERS" --basetemp="$BASETEMP" --dist loadgroup --maxschedchunk=1 -p pytest_push_progress -p pytest_file_durations "${FILES[@]}"
fi
