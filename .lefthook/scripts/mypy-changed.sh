#!/usr/bin/env bash
# mypy on changed server Python files, and on the stdlib-only scripts outside
# server/ (PY_SCRIPT_DIRS in py-staged-paths.sh). Skips tests and migration
# modules (isolation / generated noise).
#
# Usage:
#   mypy-changed.sh <file>...                                  # pre-commit: lefthook's {staged_files}
#   mypy-changed.sh --repo <root> --scope worktree [--base R]  # orchestration transition gate
#
# The transition gate fires while an agent's edits are uncommitted, or after the
# stage committed them, so neither lefthook's staged list nor `git diff` names
# them. `--scope` asks gate_scope_json.py, the scope resolver every other
# transition gate uses: the change since the merge base, untracked files
# included. mypy then runs against *that* checkout's server/ (its pyproject and
# its environment), not the one this script lives in, so a ticket worktree is
# type-checked against its own code.
#
# Exit: mypy's own status; 0 when no file is in scope (nothing to type-check is
# a pass, and the line printed says so); 69 (EX_UNAVAILABLE) when there is no
# environment with mypy to run it in, so the orchestration runner sends it to a
# person rather than to the stage's agent; the resolver's status when the scope
# cannot be determined.
#
# mypy reads the scripts at server/pyproject.toml's python_version (3.11); it
# refuses to target 3.9, so 3.9 compatibility is ruff's job (py-review), not
# this gate's.
set -euo pipefail

# shellcheck source=hook-noninteractive.sh
source "$(cd "$(dirname "$0")" && pwd)/hook-noninteractive.sh"

EX_UNAVAILABLE=69
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=py-staged-paths.sh
source "$SCRIPT_DIR/py-staged-paths.sh"

repo_arg=""
scope=""
base=""
candidates=()
while [ $# -gt 0 ]; do
  case "$1" in
    --repo | --scope | --base)
      if [ $# -lt 2 ]; then
        echo "usage: $0 (<file>... | --repo <root> --scope <scope> [--base <ref>])" >&2
        exit 2
      fi
      case "$1" in
        --repo) repo_arg="$2" ;;
        --scope) scope="$2" ;;
        --base) base="$2" ;;
      esac
      shift 2
      ;;
    *)
      candidates+=("$1")
      shift
      ;;
  esac
done

label="pre-commit"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
if [ -n "$scope" ]; then
  label="gate"
  resolver=(bash "$SCRIPT_DIR/server_python.sh" "$SCRIPT_DIR/gate_scope_json.py"
    --emit-scope-json --scope "$scope" --label mypy --suffix .py)
  [ -z "$repo_arg" ] || resolver+=(--repo "$repo_arg")
  [ -z "$base" ] || resolver+=(--base "$base")
  rc=0
  scope_json="$("${resolver[@]}")" || rc=$?
  # One reader for the resolver's JSON: line 1 the repo root, line 2 onward the
  # notices (prefixed "#"), then one repo-relative path per line. Paths git
  # spells with a newline are not Python modules mypy could be handed anyway.
  parsed="$(printf '%s' "$scope_json" | bash "$SCRIPT_DIR/server_python.sh" -c '
import json, sys
from pathlib import Path
data = json.load(sys.stdin)
root = data.get("repo_root") or ""
print(root)
for notice in data.get("notices", []):
    print("#" + notice)
if "error" in data:
    print("#mypy: cannot determine what to examine: " + data["error"])
for name in data.get("files", []):
    path = Path(name)
    print(path.relative_to(root).as_posix() if root and path.is_relative_to(root) else name)
')" || {
    # Not JSON: the resolver crashed before it could answer. Show what it said.
    echo "$label: mypy — the scope resolver gave no answer (exit $rc):" >&2
    printf '%s\n' "$scope_json" >&2
    exit $(( rc == 0 ? 1 : rc ))
  }
  {
    IFS= read -r ROOT
    while IFS= read -r line; do
      case "$line" in
        "#"*) echo "${line#\#}" ;;
        *) [ -z "$line" ] || candidates+=("$line") ;;
      esac
    done
  } <<<"$parsed"
  if [ "$rc" -ne 0 ]; then
    exit "$rc"
  fi
  if [ -z "$ROOT" ]; then
    echo "$label: mypy — ${repo_arg:-.} is not inside a git repository; nothing to scope against" >&2
    exit 2
  fi
elif [ "${#candidates[@]}" -eq 0 ]; then
  exit 0
fi

SERVER_ROOT="$ROOT/server"
VENV_PY="$SERVER_ROOT/.venv/bin/python"

files=()
for f in ${candidates[@]+"${candidates[@]}"}; do
  if py_is_script_path "$f"; then
    files+=("../$f")
    continue
  fi
  [[ "$f" == server/* ]] || continue
  [[ "$f" == *.py ]] || continue
  case "$f" in
    server/tests/*|*/migrations.py|*/migrations_*.py)
      continue
      ;;
  esac
  files+=("${f#server/}")
done

if [ "${#files[@]}" -eq 0 ]; then
  [ "$label" = "pre-commit" ] || echo "$label: mypy — no server or script Python in scope; nothing to type-check"
  exit 0
fi

# A ticket worktree has no server/.venv of its own; `uv run` builds one from the
# worktree's lockfile, as the ruff gates beside this one already do.
if [ -x "$VENV_PY" ] && "$VENV_PY" -c 'import mypy' 2>/dev/null; then
  mypy=("$VENV_PY" -m mypy)
elif command -v uv >/dev/null 2>&1; then
  mypy=(uv run --project "$SERVER_ROOT" python -m mypy)
else
  echo "$label: mypy could not run: no server/.venv with mypy at $SERVER_ROOT and uv is not on PATH." >&2
  echo "Create the env: cd $SERVER_ROOT && uv sync" >&2
  exit "$EX_UNAVAILABLE"
fi

echo "$label: mypy on ${#files[@]} changed file(s) ..."
cd "$SERVER_ROOT"
exec "${mypy[@]}" --config-file pyproject.toml "${files[@]}"
