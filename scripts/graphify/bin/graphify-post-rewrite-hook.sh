#!/bin/sh
# graphify-workspace-hook-start
# post-rewrite: reindex the WORKSPACE graph after commits are rewritten
# (git rebase, git commit --amend).
#
# Arg $1 = the command that triggered it: "rebase" or "amend".
# STDIN = one line per rewritten commit: "<old-sha> <new-sha>" (amend prints one
# line; rebase prints one per replayed commit). We collect the NEW shas and diff
# the whole rewritten range so every touched file is reindexed.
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

# Read old/new sha pairs from stdin, collect the new shas.
_NEW_SHAS=""
while read -r _old _new _rest; do
    [ -n "$_new" ] && _NEW_SHAS="$_NEW_SHAS $_new"
done

if [ -z "$_NEW_SHAS" ]; then
    exit 0
fi

# Diff every rewritten commit against its first parent in ONE git call. This
# runs in the foreground, so a git process per commit would hold up a long
# rebase by a fork per commit. --root covers a rewritten root commit, and
# first-parent diffs keep a rewritten merge to what it brought in.
# --diff-merges needs git 2.31; older git falls back to -m, which diffs a
# merge against every parent: a superset, so nothing is missed.
# shellcheck disable=SC2086 # one sha per line is the point
CHANGED=$(printf '%s\n' $_NEW_SHAS |
    git diff-tree --no-commit-id --name-only -r --root --diff-merges=first-parent --stdin 2>/dev/null) ||
CHANGED=$(printf '%s\n' $_NEW_SHAS |
    git diff-tree --no-commit-id --name-only -r --root -m --stdin 2>/dev/null)
# Dedupe + drop blanks
CHANGED=$(printf '%s\n' "$CHANGED" | grep -v '^[[:space:]]*$' | sort -u)

# An empty change set goes on too: a reword that changes no files is still
# activity that can make an unlisted worktree its repo's most recent one.
# graphify_index_changes then refreshes the managed list, and launches
# nothing for a checkout already listed.
graphify_index_changes "post-rewrite/$1" "$CHANGED"
# graphify-workspace-hook-end
