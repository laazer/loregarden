#!/usr/bin/env bash
# Every workspace-agnostic loregarden gate, behind one command.
#
# This is the only list of them. Other workspaces' pre-commit (the managed block
# scripts/install-workspace-hooks.sh writes) and every orchestration profile call
# this script rather than naming each gate, so adding, removing or re-flagging a
# gate is an edit here — no reinstall in any workspace, no profile to update.
#
# Usage:
#   workspace-gates.sh <file>...                          # pre-commit: lefthook's {staged_files}, cwd = repo
#   workspace-gates.sh --repo <root> --scope worktree     # orchestration transition gate
#   workspace-gates.sh --list                             # print the gates, one per line
#
# --repo/--scope/--base pass through to every gate unchanged. Given files, each
# gate sees only its own language's and is skipped when there are none — what
# lefthook's per-command globs used to do.
#
# Every gate runs even after one fails, so one commit reports everything, and
# every gate it dispatches gets exactly one
#   [loregarden gates] <checker> — <verdict> (examined N file(s))
# line, whatever it found. The count is read out of the gate's own
# `examined N file(s)` line and that line is CONSUMED rather than re-printed, so
# the operator's output grows by one line per gate and a gate run by hand still
# prints its own count in its own wording.
#
# A gate whose output carries no count at all printed no verdict: before, that
# gate produced no line and the run exited 0, which is how five TypeScript gates
# examined nothing at every stage boundary for as long as their shared helper
# read `worktree` as `HEAD` (lg-carry-product-3279). "No findings" and "no
# input" must be different outputs, so now it is `no verdict` and 69.
# `examined 0` is NOT that case: a `.ts` gate honestly examines zero files on a
# Python-only diff, and failing that would block every server-only branch.
#
# Exit:
#   1   any gate failed
#   69  none failed, but at least one could not run (EX_UNAVAILABLE — the
#       orchestration runner routes that to a human, not to the stage's agent)
#       or printed no examined-file count at all
#   0   all passed
# A real failure outranks an unavailable gate: its findings are fixable now, and
# the unavailable one still reports itself on the next run.
set -uo pipefail

SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EX_UNAVAILABLE=69

#: "<language> <checker>". The language is what a checker GRADES, never the one
#: it is written in — the markdown gate is Python, and so is the `ts`-tagged
#: duplicate-block gate, which imports loregarden's block-catalog generator. The
#: interpreter is keyed on the checker's EXTENSION below, which is what makes
#: that true; keyed on the tag, a `ts`-tagged `.py` is handed to node and dies
#: with `ReferenceError: print is not defined` on every commit touching a `.tsx`.
GATES=(
  "py py_organization_check.py"
  "py py_silent_except_check.py"
  "py py_ceiling_marker_check.py"
  "py py_clone_check.py"
  "md md_report_check.py"
  "ts ts_organization_check.cjs"
  "ts ts_no_silent_failures_check.cjs"
  "ts ts_ux_states_check.cjs"
  "ts ts_duplicate_block_check.py"
)

usage() {
  echo "usage: $0 (<file>... | --repo <root> --scope <scope> [--base <ref>] | --list)" >&2
  exit 2
}

flags=()
files=()
while [ $# -gt 0 ]; do
  case "$1" in
    --list)
      for gate in "${GATES[@]}"; do echo "${gate#* }"; done
      exit 0
      ;;
    --repo | --scope | --base)
      [ $# -ge 2 ] || usage
      flags+=("$1" "$2")
      shift
      ;;
    -*) usage ;;
    *) files+=("$1") ;;
  esac
  shift
done
[ ${#flags[@]} -gt 0 ] || [ ${#files[@]} -gt 0 ] || usage

# Git hooks and the orchestration runner inherit whatever PATH they were started
# with, and on an nvm machine that can be a default Node too old for the client
# toolchain. ensure-node.sh switches to Node 20 when it can; when it cannot, the
# gate runs on PATH's node and reports itself unavailable (69), naming the
# version, rather than this script failing every TS gate as a violation.
ts_node=""
resolve_ts_node() {
  [ -z "$ts_node" ] || return 0
  # A subshell: ensure-node.sh sets -e and exits non-zero when it cannot help.
  ts_node="$(bash -c 'source "$1/ensure-node.sh" >/dev/null 2>&1 && command -v node' _ "$SCRIPTS")" ||
    ts_node="node"
}

failed=0
unavailable=0
for gate in "${GATES[@]}"; do
  lang="${gate%% *}"
  checker="${gate#* }"

  selected=()
  for file in ${files[@]+"${files[@]}"}; do
    case "$lang:$file" in
      py:*.py | md:*.md | ts:*.ts | ts:*.tsx) selected+=("$file") ;;
    esac
  done
  # Handed files, none of them this gate's: nothing for it to examine.
  if [ ${#files[@]} -gt 0 ] && [ ${#selected[@]} -eq 0 ]; then
    continue
  fi

  # Keyed on the EXTENSION, not on "$lang": the tag says what the checker grades,
  # and a Python checker grading TypeScript still needs loregarden's interpreter.
  gate_path="$PATH"
  case "$checker" in
    *.py)
      # Node 20 first on PATH for a Python checker too: py_clone_check runs
      # loregarden's jscpd, whose `#!/usr/bin/env node` would otherwise take
      # whatever node the hook inherited. Without one, that gate reports 69.
      resolve_ts_node
      if ts_node_bin="$(command -v "$ts_node" 2>/dev/null)"; then
        gate_path="${ts_node_bin%/*}:$PATH"
      fi
      cmd=(bash "$SCRIPTS/server_python.sh" "$SCRIPTS/$checker")
      ;;
    *.cjs)
      resolve_ts_node
      if ! command -v "$ts_node" >/dev/null 2>&1; then
        echo "[loregarden gates] $checker — could not run (no node on PATH; install Node 20)"
        unavailable=1
        continue
      fi
      cmd=("$ts_node" "$SCRIPTS/$checker")
      ;;
    *)
      # An extension with no interpreter is a registration nobody can run, and
      # exiting 0 over it is the vacuous pass this script exists against.
      echo "[loregarden gates] $checker — could not run (no interpreter for its extension)"
      unavailable=1
      continue
      ;;
  esac

  # Merged into stdout: the orchestration runner reports stderr *instead of*
  # stdout when both are present, which would hide one gate's findings behind
  # another gate's warning.
  output="$(PATH="$gate_path" "${cmd[@]}" ${flags[@]+"${flags[@]}"} ${selected[@]+"${selected[@]}"} 2>&1)"
  rc=$?

  # The gate's own scope line, lifted onto the verdict. `examined` is the one
  # word every gate here prints it with; the prose around it is the gate's.
  examined="$(printf '%s\n' "$output" | sed -n 's/.*examined[[:space:]]\{1,\}\([0-9]\{1,\}\)[[:space:]]\{1,\}file.*/\1/p' | head -n 1)"
  # Consumed, not re-printed: two counts per gate is the multi-line block one
  # line per gate was chosen over. Only the first such line goes.
  if [ -n "$examined" ]; then
    output="$(printf '%s\n' "$output" | awk '
      !done && /examined[[:space:]]+[0-9]+[[:space:]]+file/ { done = 1; next }
      { print }
    ')"
    count=" (examined $examined file(s))"
  else
    count=""
  fi

  if [ "$rc" -eq 0 ]; then
    if [ -n "$examined" ]; then
      verdict="passed$count"
    else
      # Exited 0 having said nothing about what it read. That is
      # indistinguishable from a gate that never ran, so it is not a pass.
      verdict="no verdict (printed no examined-file count)"
      unavailable=1
    fi
  elif [ "$rc" -eq "$EX_UNAVAILABLE" ]; then
    verdict="could not run (exit $rc)$count"
    unavailable=1
  else
    # A gate that exits non-zero before it can count anything — a crash, an
    # unresolvable scope — is still a failure, not a `no verdict`: 69 would route
    # it to a human instead of to the agent whose code failed.
    verdict="failed (exit $rc)$count"
    failed=1
  fi
  echo "[loregarden gates] $checker — $verdict"
  [ -z "$output" ] || printf '%s\n' "$output"
done

if [ "$failed" -eq 1 ]; then exit 1; fi
if [ "$unavailable" -eq 1 ]; then exit "$EX_UNAVAILABLE"; fi
exit 0
