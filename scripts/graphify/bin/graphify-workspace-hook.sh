#!/bin/sh
# graphify-workspace-hook-start
# Auto-rebuilds the WORKSPACE knowledge graph after each commit/checkout.
# Replaces the default graphify hook (which rebuilds a per-repo graph)
# with workspace-targeted rebuild — preserves cross-repo edges.
#
# Workspace location: read from ~/ai/local.yaml graphify.scan_root
#   (typically a symlink/junction directory; falls back to /c/Repositories)
# Source: scripts/graphify/bin; installed to ~/.local/bin,
# where the shared dispatcher in ~/.local/bin/githooks runs it for
# post-commit and post-checkout in every repo whose core.hooksPath names it.
#
# Shared logic (which checkout feeds which workspace path, lock, python
# detect, rebuild launch) lives in graphify-hook-lib.sh next to this file.

export PYTHONHASHSEED=0

# --- which hook are we? ------------------------------------------------------
# This one file is installed as BOTH post-commit and post-checkout, and the two
# roles need different changed-file ranges. Git calls post-checkout with three
# arguments (prev-HEAD, new-HEAD, and a flag that is 1 for a branch switch and 0
# for a file checkout) and post-commit with none, so the arguments identify the
# role without depending on the installed filename. Captured up front, before
# anything is sourced, so the positional parameters cannot be disturbed.
if [ "$#" -ge 3 ]; then
    HOOK_ROLE=post-checkout
    CHECKOUT_PREV_HEAD=$1
    CHECKOUT_NEW_HEAD=$2
    CHECKOUT_BRANCH_SWITCH=$3
else
    HOOK_ROLE=post-commit
fi

# --- locate + source the shared lib ----------------------------------------
_HOOK_DIR=$(dirname "$0")
if [ -f "$_HOOK_DIR/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$_HOOK_DIR/graphify-hook-lib.sh"
elif [ -f "$HOME/.local/bin/graphify-hook-lib.sh" ]; then
    GRAPHIFY_HOOK_LIB="$HOME/.local/bin/graphify-hook-lib.sh"
else
    echo "[graphify-workspace] missing graphify-hook-lib.sh; skipping" >&2
    exit 0
fi
export GRAPHIFY_HOOK_LIB
. "$GRAPHIFY_HOOK_LIB"

# Skip during rebase/merge/cherry-pick — git is mid-operation, hooks shouldn't block
GIT_DIR=$(git rev-parse --git-dir 2>/dev/null)
[ -d "$GIT_DIR/rebase-merge" ] && exit 0
[ -d "$GIT_DIR/rebase-apply" ] && exit 0
[ -f "$GIT_DIR/MERGE_HEAD" ] && exit 0
[ -f "$GIT_DIR/CHERRY_PICK_HEAD" ] && exit 0

[ "${GRAPHIFY_SKIP_HOOK:-0}" = "1" ] && exit 0

if [ "$HOOK_ROLE" = "post-checkout" ]; then
    # A file checkout (`git checkout -- some/file`) rewrites the working tree
    # without moving HEAD. Nothing entered history, so rebuilding the whole
    # workspace graph here is pure waste.
    if [ "$CHECKOUT_BRANCH_SWITCH" != "1" ]; then
        exit 0
    fi
    case "$CHECKOUT_PREV_HEAD" in
        *[!0]*)
            # Diff the two HEADs: that is exactly the set of files the checkout
            # wrote to or removed from the working tree. HEAD~1..HEAD would
            # instead describe the newest commit on the branch just entered,
            # which has nothing to do with what moved on disk — the files that
            # actually changed would never be reindexed and the graph would
            # silently drift away from the tree.
            CHANGED=$(git diff --name-only "$CHECKOUT_PREV_HEAD" "$CHECKOUT_NEW_HEAD" 2>/dev/null)
            ;;
        *)
            # An all-zero prev-HEAD means the checkout was just created: `git
            # worktree add` or a fresh clone. There is no diff to index. A new
            # worktree becomes its repo's most recently active one, so an
            # unlisted one asks for the managed list to be regenerated; one
            # created at a path the list already names asks for an
            # incremental pass (graphify_index_changes handles both).
            CHANGED=""
            NEW_CHECKOUT=new
            ;;
    esac
else
    CHANGED=$(git diff --name-only HEAD~1 HEAD 2>/dev/null || git diff --name-only HEAD 2>/dev/null)
fi

# An empty change set goes on too: `git checkout -b`, `git switch -c` in a
# detached worktree or an empty commit is activity that can make an unlisted
# worktree its repo's most recent one. graphify_index_changes then refreshes
# the managed list, and launches nothing for a checkout already listed.
graphify_index_changes "$HOOK_ROLE" "$CHANGED" "${NEW_CHECKOUT:-}"
# graphify-workspace-hook-end
