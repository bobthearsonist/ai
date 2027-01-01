#!/bin/sh
# Finds node for session-names.mjs. Apps started from the Dock have a bare PATH.
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
command -v node >/dev/null 2>&1 || exit 0
exec node "$(dirname "$0")/session-names.mjs"
