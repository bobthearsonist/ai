#!/bin/sh
# Finds node for permission-guard.mjs. Apps started from the Dock have a bare PATH, and Copilot denies
# every tool call when a hook exits non-zero, so a missing node warns and lets the client decide.
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
if ! command -v node >/dev/null 2>&1; then
  echo "permission-guard: node not found, rules not applied" >&2
  exit 0
fi
exec node "$(dirname "$0")/permission-guard.mjs"
