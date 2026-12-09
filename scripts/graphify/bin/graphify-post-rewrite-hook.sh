#!/bin/sh
# graphify-workspace-hook-start
# post-rewrite: reindex the WORKSPACE graph after commits are rewritten
# (git rebase, git commit --amend).
#
# Arg $1 = the command that triggered it: "rebase" or "amend".
# STDIN = one line per rewritten commit: "<old-sha> <new-sha>" (amend prints one
# line; rebase prints one per replayed commit). A rebase must include files
# introduced by the new upstream base, not just files in replayed commits.
#
# NOTE: The post-commit hook deliberately skips while a rebase is in progress
# (it detects rebase-merge/rebase-apply). post-rewrite runs AFTER the rebase
# finishes, so this is the correct single place to reindex a rebase.
#
# Source: scripts/graphify/bin; installed to ~/.local/bin.

export PYTHONHASHSEED=0

_HOOK_DIR=$(dirname "$0")
if [ -f "$_HOOK_DIR/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$_HOOK_DIR/graphify-hook-lib.sh"
elif [ -f "$HOME/.local/bin/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$HOME/.local/bin/graphify-hook-lib.sh"
else
    exit 0
fi
export GRAPHIFY_HOOK_LIB
. "$GRAPHIFY_HOOK_LIB"

[ "${GRAPHIFY_SKIP_HOOK:-0}" = "1" ] && exit 0

# Read old/new sha pairs from stdin and retain the tips needed to span both the
# replayed commits and any new base.
_FIRST_OLD=""
_LAST_OLD=""
_NEW_SHAS=""
while read -r _old _new _rest; do
    [ -n "$_FIRST_OLD" ] || _FIRST_OLD=$_old
    [ -n "$_old" ] && _LAST_OLD=$_old
    [ -n "$_new" ] && _NEW_SHAS="$_NEW_SHAS $_new"
done

if [ -z "$_NEW_SHAS" ]; then
    exit 0
fi

CHANGED=""
_DIFF_OK=0
if [ "$1" = "rebase" ] &&
   git rev-parse --verify -q "${_FIRST_OLD}^" >/dev/null 2>&1; then
    # The old first commit's parent is the pre-rebase base. Diffing that tree
    # with the new HEAD includes replayed work and upstream base changes.
    if CHANGED=$(git diff --name-only "${_FIRST_OLD}^" HEAD 2>/dev/null); then
        _DIFF_OK=1
    fi
elif [ "$1" = "rebase" ] && [ -n "$_LAST_OLD" ] &&
     git rev-parse --verify -q "$_LAST_OLD" >/dev/null 2>&1; then
    if CHANGED=$(git diff --name-only "$_LAST_OLD" HEAD 2>/dev/null); then
        _DIFF_OK=1
    fi
else
    # Amend (or an unusual caller without a usable rebase base): preserve the
    # one-git-call path across all rewritten commits.
    # shellcheck disable=SC2086 # one sha per line is the point
    if CHANGED=$(printf '%s\n' $_NEW_SHAS |
        git diff-tree --no-commit-id --name-only -r --root --diff-merges=first-parent --stdin 2>/dev/null) ||
       CHANGED=$(printf '%s\n' $_NEW_SHAS |
        git diff-tree --no-commit-id --name-only -r --root -m --stdin 2>/dev/null); then
        _DIFF_OK=1
    fi
fi

if [ "$_DIFF_OK" = 0 ] && [ "$1" = "rebase" ]; then
    # If old objects cannot be diffed, request a manifest-based incremental
    # pass and launch it directly; an empty path list does not normally launch.
    _SR=$(graphify_resolve_scan_root) || _SR=""
    _TARGET=""
    [ -z "$_SR" ] || _TARGET=$(graphify_workspace_target "$_SR")
    case "$_TARGET" in
        "index "*)
            if [ -f "$_SR/graphify-out/graph.json" ]; then
                graphify_request_incremental "$_SR" "post-rewrite/rebase old tip unavailable"
                graphify_launch_rebuild "" "$_SR"
            fi
            exit 0
            ;;
    esac
fi
# Dedupe + drop blanks
CHANGED=$(printf '%s\n' "$CHANGED" | grep -v '^[[:space:]]*$' | sort -u)

# An empty change set goes on too: a reword that changes no files is still
# activity that can make an unlisted worktree its repo's most recent one.
# graphify_index_changes then refreshes the managed list, and launches
# nothing for a checkout already listed.
graphify_index_changes "post-rewrite/$1" "$CHANGED"
# graphify-workspace-hook-end
