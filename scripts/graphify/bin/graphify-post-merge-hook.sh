#!/bin/sh
# graphify-workspace-hook-start
# post-merge: reindex the WORKSPACE graph after a pull/merge.
#
# Fires after `git merge` (including the merge step of `git pull`). The default
# post-commit hook does NOT fire on a fast-forward or merge-commit pull, so
# pulled changes went un-indexed until now — this closes that gap.
#
# Arg $1 = squash flag: 1 if this was `merge --squash`, else 0.
# Correct changed-set is ORIG_HEAD..HEAD (spans ALL commits brought in by a
# multi-commit pull); HEAD~1..HEAD would miss all but the last.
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

# Compute changed set across the whole pulled range.
# ORIG_HEAD is set by merge/pull to the pre-merge HEAD.
if git rev-parse --verify -q ORIG_HEAD >/dev/null 2>&1; then
    CHANGED=$(git diff --name-only ORIG_HEAD HEAD 2>/dev/null)
else
    # No ORIG_HEAD (unusual) — fall back to last commit.
    CHANGED=$(git diff --name-only HEAD~1 HEAD 2>/dev/null || git diff --name-only HEAD 2>/dev/null)
fi

# An empty change set goes on too: a merge that changes no files is still
# activity that can make an unlisted worktree its repo's most recent one.
# graphify_index_changes then refreshes the managed list, and launches
# nothing for a checkout already listed.
graphify_index_changes "post-merge" "$CHANGED"
# graphify-workspace-hook-end
