#!/usr/bin/env bash
# Writes .rulesync/ to each client's user-level settings with a pinned rulesync.
#
#   scripts/permissions.sh --dry-run   show what would change
#   scripts/permissions.sh --check     exit 1 when a client has drifted
#   scripts/permissions.sh             write
set -euo pipefail

# rulesync ships breaking majors often. Bump on purpose, and read the --dry-run first.
RULESYNC_VERSION=53.1.0

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# Both flags are needed: with an input root set, rulesync ignores "global" from rulesync.jsonc and
# writes project files here instead.
exec npx --yes "rulesync@${RULESYNC_VERSION}" generate --global --input-roots .rulesync "$@"
