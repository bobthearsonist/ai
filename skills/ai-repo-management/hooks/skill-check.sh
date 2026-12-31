#!/usr/bin/env bash
# PreToolUse hook for Edit and Write. Denies a session's first edit in a synced skills folder and
# asks for the ai-repo-management skill, because the next sync can overwrite an edit made there.
# A marker file lets the retry through. Printing nothing allows the edit.

command -v jq >/dev/null || exit 0

# jq on Windows ends its lines with CRLF.
{ IFS= read -r file; IFS= read -r session; } < <(
  jq -r '(.tool_input.file_path // ""), (.session_id // "nosession")' | tr -d '\r'
)

# Windows tools pass backslash paths in any case.
file=${file//\\//}
shopt -s nocasematch
case "$file" in
  */ai/skills/*|*/.claude/skills/*|*/.copilot/skills/*) ;;
  *) exit 0 ;;
esac

marker="${TMPDIR:-/tmp}/claude-skillcheck-${session//[^A-Za-z0-9_-]/_}-ai-repo-management"
[ -f "$marker" ] && exit 0
: > "$marker"

printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"This file is in a synced skills folder. Load the ai-repo-management skill with the Skill tool, then make the same edit again if this is the right place for it. This check stops only the first such edit in a session, so the retry will pass. It is an expected checkpoint, not a failure. Do not route around it."}}'
