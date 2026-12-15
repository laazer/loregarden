#!/usr/bin/env bash
# Reap abandoned pytest run-temp roots now, by hand.
#
# The same reaper every hook run calls before it claims a root
# (pytest-temp-reap.sh). This is the command the ENOSPC diagnosis names, so a
# person who hits a full scratch volume has one thing to run.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/pytest-temp-reap.sh"
reap_pytest_temp_roots "${1:-${TMPDIR:-/tmp}}"
