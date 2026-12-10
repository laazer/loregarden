# shellcheck shell=bash
# Sourced, not run. Defines load_local_env, which exports every variable in
# <root>/.env (gitignored: the operator's local overrides, such as
# LOREGARDEN_ALLOW_PERMISSION_BYPASS and LOREGARDEN_GH_USER), and does nothing when
# there is no such file.
#
# Every entry point that can start an agent run sources this, because the run
# takes its permission mode from the process that spawns it. The dev server did
# and the CLI did not, so a stage started with
# `loregarden-cli.sh mcp call loregarden_start_orchestration` ran in
# `--permission-mode default` while the server's own runs bypassed, and every
# unlisted Bash call waited on the inbox.
load_local_env() {
  local file="$1/.env"
  [[ -f "$file" ]] || return 0
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}
