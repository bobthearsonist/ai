#!/usr/bin/env bash
# Writes plugins/<name>/hooks/hooks.json from plugins/<name>/.rulesync/hooks.jsonc. Claude Code and
# Copilot CLI both load that file. Arguments pass through, so --check exits 1 when one is out of date.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# One pin for everything rulesync writes.
version=$(sed -n 's/^RULESYNC_VERSION=//p' scripts/permissions.sh)

for source in plugins/*/.rulesync/hooks.jsonc; do
  plugin=${source%/.rulesync/hooks.jsonc}
  npx --yes "rulesync@${version}" generate --targets claudecode-plugin --features hooks \
    --input-roots "$plugin/.rulesync" --output-roots "$plugin" "$@"
done
