#!/usr/bin/env bash
# Pre-commit: fail when a staged Python file adds code that already exists in
# the source root (py_clone_check.py, jscpd at 6 lines). jscpd is a node
# program, so node 20 is put on PATH first, as for the client gates.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=ensure-node.sh
source "$SCRIPT_DIR/ensure-node.sh"
exec bash "$SCRIPT_DIR/server_python.sh" "$SCRIPT_DIR/py_clone_check.py" "$@"
