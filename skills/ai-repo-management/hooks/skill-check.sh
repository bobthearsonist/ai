#!/usr/bin/env bash
# skill-check.sh — PreToolUse(Edit|Write) deterministic skill backstop.
#
# Denies ONCE per session when an edit targets a file that maps to a mandatory
# skill, instructing Claude to load that skill first. A per-session marker means
# the retry passes (no loop). Files with no mapping — including *.sh — always
# pass silently, so this can never false-deny the way the old prompt gate did.
#
# Path->skill mappings (only path-detectable ones live here; "service config"
# is not reliably detectable by path, so it stays a SessionStart reminder):
#   *.code-workspace                        -> workspace-management
#   .../ai/permissions/**/permissions.yaml  -> permissions-yaml
#   .../ai/skills/**, ~/.claude/skills/**,
#   ~/.copilot/skills/** (synced output)    -> ai-repo-management
#
# PreToolUse contract: print a JSON permissionDecision to stdout, exit 0.
# (Exit 0 + no output = allow.)

input=$(cat)
f=$(printf '%s' "$input" | jq -r '.tool_input.file_path // ""')
sid=$(printf '%s' "$input" | jq -r '.session_id // "nosession"')

# Windows tools pass backslash paths in any case; normalise them so the
# forward-slash patterns below match.
f=${f//\\//}
shopt -s nocasematch

skill=""
case "$f" in
  *.code-workspace)                     skill="workspace-management" ;;
  */ai/permissions/*permissions.yaml)   skill="permissions-yaml" ;;
  */ai/skills/*|*/.claude/skills/*|*/.copilot/skills/*) skill="ai-repo-management" ;;
esac

# No mapping -> allow silently.
[ -z "$skill" ] && exit 0

# Already nudged this session for this skill -> allow the retry.
marker="${TMPDIR:-/tmp}/claude-skillcheck-${sid}-${skill}"
[ -f "$marker" ] && exit 0
: > "$marker"

reason="This file maps to the ${skill} skill. Load it via the Skill tool, then re-issue the same edit. This gate fires once per session for this skill, so the retry will pass — it is an expected checkpoint, not a failure. Do not route around it."

jq -n --arg r "$reason" \
  '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:"deny",permissionDecisionReason:$r}}'
exit 0
