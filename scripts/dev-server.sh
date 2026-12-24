#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/server"
export LOREGARDEN_REPO_ROOT="$ROOT"

# Optional local overrides (gitignored). Example: LOREGARDEN_ALLOW_PERMISSION_BYPASS=1
# shellcheck source=lib/local-env.sh
source "$ROOT/scripts/lib/local-env.sh"
load_local_env "$ROOT"

# CLI adapters — Loregarden routes permission prompts to the approval inbox by default.
#   LOREGARDEN_CLI_ADAPTER=local|claude|cursor|lmstudio
#   LOREGARDEN_ALLOW_PERMISSION_BYPASS=1   — dev-only escape hatch (NOT for normal use)
#   LOREGARDEN_CURSOR_OUTPUT_FORMAT=stream-json|text  — stage runs; stream-json is live
#   LOREGARDEN_CLAUDE_BIN=claude
#   LOREGARDEN_CURSOR_BIN=cursor-agent
#   LOREGARDEN_LMSTUDIO_BASE_URL=http://127.0.0.1:1234/v1
#   LOREGARDEN_LMSTUDIO_MODEL=   — optional; uses first loaded model when empty
#   LOREGARDEN_LMSTUDIO_STREAM=1 — stream tokens to run logs
#   LOREGARDEN_MCP_URL=http://127.0.0.1:8000/mcp
#
# Claude usage modal (and Baxter, which shells out to `claude` directly) show
# "not logged in" even when `claude` is logged in interactively? macOS Keychain
# requires GUI interaction to release a credential's value to a background
# process, so this server — and even a backgrounded `claude` subprocess itself —
# gets silently denied, no prompt. See https://code.claude.com/docs/en/authentication.
# One-time fix: `task claude:setup-token` (saves the printed token to
# data/.claude-oauth-token, chmod 600 — don't pipe `claude setup-token` straight
# to a file yourself, its interactive UI gets captured too, not just the token).
# Exporting it below as a real env var means both this server's own usage-API
# calls AND every `claude` subprocess it spawns (Baxter, CLI adapters) pick it
# up automatically — it's item #5 in Claude Code's own auth precedence order.
# Note: this token is scoped to inference only, so it fixes Baxter but the
# Usage modal's live rate-limit numbers may still show HTTP 403 — see
# usage_service.py's _format_usage_http_error for why.
#
# The setup token cannot read usage, so the Usage modal needs the interactive
# login too — scripts/check-claude-login.sh asks for it. `task dev` runs that
# check before starting the server and client side by side (where Vite would
# bury the prompt and take the keystrokes), and sets
# LOREGARDEN_SKIP_CLAUDE_LOGIN_CHECK=1 so it is not asked twice.
"$ROOT/scripts/check-claude-login.sh"

CLAUDE_OAUTH_TOKEN_FILE="$ROOT/data/.claude-oauth-token"
if [[ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" && -s "$CLAUDE_OAUTH_TOKEN_FILE" ]]; then
  export CLAUDE_CODE_OAUTH_TOKEN="$(<"$CLAUDE_OAUTH_TOKEN_FILE")"
fi

# Cursor headless auth (Baxter / stage runs spawn `cursor-agent -p`):
# Browser `agent login` is not enough for non-interactive print mode. Create a
# User API key at https://cursor.com/dashboard/integrations, then either
# `task cursor:setup-key` or export CURSOR_API_KEY before starting the server.
CURSOR_API_KEY_FILE="$ROOT/data/.cursor-api-key"
if [[ -z "${CURSOR_API_KEY:-}" && -s "$CURSOR_API_KEY_FILE" ]]; then
  export CURSOR_API_KEY="$(<"$CURSOR_API_KEY_FILE")"
fi
#
# iCloud + Obsidian memory (optional):
#   LOREGARDEN_DATABASE_URL=sqlite:///$HOME/Library/Mobile Documents/com~apple~CloudDocs/Loregarden/loregarden.db
#   LOREGARDEN_OBSIDIAN_VAULT_DIR=$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/MyVault
#   LOREGARDEN_MEMORY_SQLITE_URL=sqlite:///$HOME/Library/Mobile Documents/com~apple~CloudDocs/Loregarden/memory.db
#   LOREGARDEN_ICLOUD_ROOT=   — override auto-detected iCloud Drive root

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi

# Before anything serves from it: a translated Python costs twice the cpu.
# shellcheck source=lib/native-venv.sh
source "$ROOT/scripts/lib/native-venv.sh"
ensure_native_venv "$ROOT/server"

if [[ ! -d .venv ]]; then
  uv venv
fi

uv sync

# Not touched here: the supervisor creates it once it holds the port. A touch
# from a start that then loses the port reloads the server already running.
RELOAD_TRIGGER="$ROOT/server/.self-improve-restart"

# Loopback unless asked otherwise. LOREGARDEN_DEV_HOST=0.0.0.0 serves the whole
# local network — do that only on a network you trust, because the API writes
# files and spawns agent processes, and LOREGARDEN_API_TOKEN is off by default.
#
# Exported, not just passed to uvicorn: the app reads them to advertise itself
# as loregarden's main server in the local instance registry, which is how a
# branch client launched from the Local instances panel finds it.
export LOREGARDEN_DEV_HOST="${LOREGARDEN_DEV_HOST:-127.0.0.1}"
export LOREGARDEN_DEV_PORT="${LOREGARDEN_DEV_PORT:-8000}"
# Follow main: what the merge queue lands, this server pulls and reloads onto,
# when its checkout is on main and no agent work is in flight. Only the
# loregarden workspace whose root is this checkout; see services/follow_main.py.
# Set LOREGARDEN_FOLLOW_MAIN=0 to pin the server to what you checked out.
export LOREGARDEN_FOLLOW_MAIN="${LOREGARDEN_FOLLOW_MAIN:-1}"
# The supervisor, not `uvicorn --reload`: a touch of the sentinel reloads only
# into a build that imports, and a refused or failed reload is recorded rather
# than leaving a dead port. Output goes to this terminal and to
# data/dev-server/server.log; outcomes to data/dev-server/status.json, which
# scripts/reload-backend.sh waits on. See server/loregarden/dev_supervisor.py.
exec uv run python -m loregarden.dev_supervisor \
  --host "$LOREGARDEN_DEV_HOST" --port "$LOREGARDEN_DEV_PORT" \
  --sentinel "$RELOAD_TRIGGER" --state-dir "$ROOT/data/dev-server"
