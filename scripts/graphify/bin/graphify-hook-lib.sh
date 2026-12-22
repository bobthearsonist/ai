#!/bin/sh
# graphify-hook-lib.sh
# Shared library sourced by the graphify freshness hooks:
#   - graphify-workspace-hook.sh   (post-commit, post-checkout)
#   - graphify-post-merge-hook.sh  (post-merge)
#   - graphify-post-rewrite-hook.sh(post-rewrite)
#
# Source: scripts/graphify/bin in the ai repository; install.sh copies it to
# ~/.local/bin next to those hooks, graphify-worktree-list.py and
# graphify-workspace-rebuild.py. The shared dispatcher in ~/.local/bin/githooks
# runs the hooks in place for every repo whose core.hooksPath names it, so
# there is one copy.
#
# Provides:
#   graphify_resolve_scan_root     -> echoes scan_root as /c/... git-bash path
#   graphify_workspace_target      -> classifies the current checkout
#   graphify_index_changes <label> <changed-newline-list>
#                                  -> feeds a hook's changed files to the graph
#   graphify_detect_python         -> echoes a python that can `import graphify`
#   graphify_launch_rebuild <changed-newline-list> <workspace>
#                                  -> detached, locked rebuild
#
# All functions are POSIX sh. No bashisms.

export PYTHONHASHSEED=0

# --- paths ------------------------------------------------------------------
# Convert a Windows-style path (C:\foo\bar or C:/foo) to Git Bash (/c/foo/bar).
graphify_bash_path() {
    case "$1" in
        [A-Za-z]:\\*|[A-Za-z]:/*)
            echo "$1" | sed 's|\\|/|g; s|^\([A-Za-z]\):|/\L\1|'
            ;;
        *) echo "$1" ;;
    esac
}

# Convert a Git Bash path to the C:/foo/bar form a native Windows program
# accepts; unchanged where there is no cygpath. MSYS converts /c/... arguments
# and environment values for native programs on its own, but not when the
# invoking environment sets MSYS_NO_PATHCONV or MSYS2_ARG_CONV_EXCL, so any
# path handed to the Windows Python goes through this first.
graphify_native_path() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -m "$1"
    else
        printf '%s\n' "$1"
    fi
}

# graphify_same_dir <a> <b> -- true when both name the same directory, after
# resolving links and ignoring case (Windows paths are case-insensitive).
# pwd -P keeps an MSYS mount spelling: a folder under the Temp directory reads
# /tmp/x when entered as C:/.../Temp/x but /c/.../Temp/x when entered that way,
# so both sides are compared in their native C:/ form.
graphify_same_dir() {
    _gsd_a=$(cd "$1" 2>/dev/null && pwd -P) || return 1
    _gsd_b=$(cd "$2" 2>/dev/null && pwd -P) || return 1
    _gsd_a=$(graphify_native_path "$_gsd_a")
    _gsd_b=$(graphify_native_path "$_gsd_b")
    [ "$_gsd_a" = "$_gsd_b" ] && return 0
    [ "$(printf '%s' "$_gsd_a" | tr '[:upper:]' '[:lower:]')" = \
      "$(printf '%s' "$_gsd_b" | tr '[:upper:]' '[:lower:]')" ]
}

# --- scan_root resolution ---------------------------------------------------
graphify_resolve_scan_root() {
    _sr="${GRAPHIFY_SCAN_ROOT_OVERRIDE:-}"
    if [ -z "$_sr" ] && command -v yq >/dev/null 2>&1 && [ -f "$HOME/ai/local.yaml" ]; then
        _sr=$(yq '.graphify.scan_root' "$HOME/ai/local.yaml" 2>/dev/null)
        [ "$_sr" = "null" ] && _sr=""
    fi
    [ -n "$_sr" ] || return 1
    graphify_bash_path "$_sr"
}

# graphify_local_setting <key>
#   Echoes .graphify.<key> from ~/ai/local.yaml; fails when yq, the file or
#   the key is missing.
graphify_local_setting() {
    command -v yq >/dev/null 2>&1 && [ -f "$HOME/ai/local.yaml" ] || return 1
    _gls=$(yq ".graphify.$1" "$HOME/ai/local.yaml" 2>/dev/null | tr -d '\r') || return 1
    [ -n "$_gls" ] && [ "$_gls" != "null" ] || return 1
    echo "$_gls"
}

# --- which workspace directory does this checkout feed? ---------------------
# graphify_reincluded <ignore-file> <name>
#   True when the ignore file holds the top-level re-include "!<name>/"
#   (case-insensitive); echoes the name as the file spells it.
graphify_reincluded() {
    _gri=$(tr -d '\r' < "$1" 2>/dev/null | grep -i -x -F -m1 -- "!$2/") || return 1
    _gri=${_gri#!}
    echo "${_gri%/}"
}

# graphify_workspace_target <scan_root>
#   Classifies the checkout git is running in. Echoes one of:
#     index <name>    the checkout is <scan_root>/<name> and .graphifyignore
#                     re-includes <name>/, either as a canonical repo or as a
#                     worktree in the managed block. Its files are indexed as
#                     <name>/<path>.
#     refresh <name>  a linked worktree on a branch, directly under the scan
#                     root, whose canonical repo is re-included but which is
#                     not in the managed block. Its files are not indexed, but
#                     this activity may make it the repo's most recent
#                     worktree, so the managed list should be regenerated.
#   and nothing for any other checkout: repos outside the workspace,
#   worktrees nested in a repo or a container folder, detached worktrees.
#
#   Paths stay keyed by the directory the change happened in. Mapping a
#   worktree to its canonical repo's name would re-index the canonical's own,
#   unchanged copy of each file and never the worktree's.
graphify_workspace_target() {
    _gwt_root="$1"
    _gwt_ignore="$_gwt_root/.graphifyignore"
    [ -f "$_gwt_ignore" ] || return 0
    _gwt_rp=$(git rev-parse --path-format=absolute --show-toplevel --git-dir --git-common-dir 2>/dev/null) || return 0
    { read -r _gwt_top; read -r _gwt_gd; read -r _gwt_cd; } <<EOF
$_gwt_rp
EOF
    [ -n "$_gwt_top" ] && [ -n "$_gwt_cd" ] || return 0
    graphify_same_dir "$(dirname "$_gwt_top")" "$_gwt_root" || return 0
    _gwt_name=$(basename "$_gwt_top")
    if _gwt_entry=$(graphify_reincluded "$_gwt_ignore" "$_gwt_name"); then
        echo "index $_gwt_entry"
        return 0
    fi
    # The rest is a cheap pre-filter; graphify-worktree-list.py applies the
    # full selection rule when the refresh runs.
    [ "$_gwt_gd" != "$_gwt_cd" ] || return 0              # not a linked worktree
    git symbolic-ref -q HEAD >/dev/null 2>&1 || return 0   # detached HEAD
    case "$_gwt_cd" in */.git) _gwt_canon=${_gwt_cd%/.git} ;; *) return 0 ;; esac
    graphify_same_dir "$(dirname "$_gwt_canon")" "$_gwt_root" || return 0
    graphify_reincluded "$_gwt_ignore" "$(basename "$_gwt_canon")" >/dev/null || return 0
    echo "refresh $_gwt_name"
}

# graphify_index_changes <label> <changed-newline-list> [new]
#   Feeds the changed files of the checkout git is running in to the workspace
#   graph. <changed> holds repo-relative paths; <label> names the event in the
#   terminal message. An empty change set still refreshes the managed
#   worktree list for an unlisted worktree (a newly added one, for example).
#   "new" says the checkout was just created (post-checkout from an all-zero
#   HEAD): if its directory is already indexed, it asks for an incremental
#   pass, because the graph may hold a previous checkout of that directory.
graphify_index_changes() {
    _gic_label="$1"
    _gic_changed="$2"
    _gic_root=$(graphify_resolve_scan_root) || return 0
    # No graphify-out: this scan root is not set up for graphify.
    [ -d "$_gic_root/graphify-out" ] || return 0
    # No graph yet: the first build is a manual one, so nothing is launched.
    # Test the graph, not the directory: graphify-out may be a junction that
    # always exists, and a path rebuild with no graph writes a graph of just
    # those files while graphify records the whole scan in its manifest, so
    # the first `graphify update` would find nothing to do and the graph would
    # stay partial. A commit's paths are still queued, below.
    _gic_graph=0
    [ -f "$_gic_root/graphify-out/graph.json" ] && _gic_graph=1
    _gic_target=$(graphify_workspace_target "$_gic_root")
    case "$_gic_target" in
        "index "*) _gic_name=${_gic_target#index } ;;
        "refresh "*)
            [ "$_gic_graph" = 0 ] || graphify_launch_rebuild "" "$_gic_root"
            return 0
            ;;
        *) return 0 ;;
    esac
    if [ "${3:-}" = "new" ]; then
        [ "$_gic_graph" = 1 ] || return 0
        # A listed worktree removed and added again at the same path, on
        # another branch, leaves the list unchanged, so nothing else would
        # evict the old branch's nodes. There is no diff to name the files,
        # and the incremental pass compares the whole tree with graphify's
        # manifest. The marker survives a busy lock until a pass clears it.
        graphify_request_incremental "$_gic_root" "$_gic_name checked out anew"
        graphify_launch_rebuild "" "$_gic_root"
        return 0
    fi
    # Make the paths workspace-relative, and drop graphify-out/: it holds this
    # tool's own output, and indexing it would feed the graph back into itself.
    _gic_paths=$(printf '%s\n' "$_gic_changed" |
        awk -v p="$_gic_name/" 'NF && $0 !~ /^graphify-out\// { print p $0 }')
    [ -n "$_gic_paths" ] || return 0
    if [ "$_gic_graph" = 0 ]; then
        # A first build may be running: `graphify update` drains this queue
        # when it finishes, so a commit made meanwhile is not lost. With no
        # build running, the first one covers these paths anyway.
        _gic_queued=$(graphify_queue_pending "$_gic_root" "$_gic_paths") || :
        return 0
    fi
    # Only announce on a terminal. Git hooks inherit the caller's stdout, so when
    # an agent runs git this line lands inside an unrelated tool result - one
    # session collected 104 copies, up to 11 in a single result. The rebuild is
    # still logged.
    if [ -t 1 ]; then
        echo "[graphify-workspace] $_gic_name ($_gic_label): launching background rebuild (log: ${HOME}/.cache/graphify-workspace-rebuild.log)"
    fi
    graphify_launch_rebuild "$_gic_paths" "$_gic_root"
}

# graphify_request_incremental <scan_root> <reason>
#   Writes graphify-out/.worktree_list_changed, which makes the next rebuild an
#   incremental pass (see graphify-workspace-rebuild.py). Same format as the
#   list regenerator writes: a nonce, then the reason. Written to a temp name
#   and renamed, so a rebuild never reads half a marker.
graphify_request_incremental() {
    _gri_m="$1/graphify-out/.worktree_list_changed"
    printf '%s-%s %s\n' "$(date +%s)" "$$" "$2" > "$_gri_m.$$.tmp" 2>/dev/null &&
        mv -f "$_gri_m.$$.tmp" "$_gri_m" 2>/dev/null
}

# graphify_pause_rebuilds <pause file> <reason>
graphify_pause_rebuilds() {
    [ -n "$1" ] || return 0
    mkdir -p "$(dirname "$1")" 2>/dev/null
    echo "$2; fix the cause, then delete this file to resume rebuilds" > "$1" 2>/dev/null
    echo "[graphify-workspace] $2; paused rebuilds ($1)"
}

# graphify_after_rebuild <status> <workspace> <changed> <pause file> <log> <log lines before>
#   Keeps the work of a rebuild that did not finish properly, and pauses when a
#   retry would only fail the same way. The rebuild script keeps its own change
#   set when it fails in an orderly way, but a time limit, a kill or a native
#   crash ends it before it can; queueing twice is harmless.
graphify_after_rebuild() {
    if [ "$1" -eq 0 ]; then
        # graphify reports success after skipping files it had no memory for.
        if tail -n "+$(($6 + 1))" "$5" 2>/dev/null | grep -q 'warning: skipped .*(MemoryError'; then
            graphify_request_incremental "$2" "retry files skipped at the memory cap"
            graphify_pause_rebuilds "$4" "rebuild skipped files at the memory cap (GRAPHIFY_JOB_MEMORY_MB)"
        fi
        return 0
    fi
    [ -z "$3" ] || graphify_queue_pending "$2" "$3" > /dev/null
    # 2 is a usage error: nothing ran, so there is nothing to redo.
    [ "$1" -eq 2 ] || graphify_request_incremental "$2" "retry after a rebuild that ended with status $1"
    case "$1" in
        1|2|124|130|143) ;;
        75) graphify_pause_rebuilds "$4" "rebuild failed at the memory cap (GRAPHIFY_JOB_MEMORY_MB)" ;;
        *) graphify_pause_rebuilds "$4" "rebuild crashed with status $1, possibly at the memory cap" ;;
    esac
    return "$1"
}

# --- python detection -------------------------------------------------------
graphify_python_imports() {
    [ -n "$1" ] &&
        command -v "$1" >/dev/null 2>&1 &&
        "$1" -c "import graphify" >/dev/null 2>&1
}

graphify_detect_python() {
    if [ -n "${GRAPHIFY_PYTHON:-}" ]; then
        if graphify_python_imports "$GRAPHIFY_PYTHON"; then
            echo "$GRAPHIFY_PYTHON"
            return 0
        fi
        return 1
    fi

    _gdp_bin=$(command -v graphify 2>/dev/null) || _gdp_bin=""
    if [ -n "$_gdp_bin" ]; then
        _gdp_shebang=""
        [ "$(head -c 2 "$_gdp_bin" 2>/dev/null)" = "#!" ] &&
            _gdp_shebang=$(sed -n '1{s/^#!//;s/[[:space:]].*$//;p;q;}' "$_gdp_bin" 2>/dev/null)
        case "$_gdp_shebang" in
            ""|*/env) ;;
            *)
                if graphify_python_imports "$_gdp_shebang"; then
                    echo "$_gdp_shebang"
                    return 0
                fi
                ;;
        esac
        _gdp_dir=$(dirname "$_gdp_bin")
        for _gdp_candidate in "$_gdp_dir/python.exe" "$_gdp_dir/python"; do
            if graphify_python_imports "$_gdp_candidate"; then
                echo "$_gdp_candidate"
                return 0
            fi
        done
    fi

    if command -v uv >/dev/null 2>&1; then
        _gdp_uv_dir=$(uv tool dir 2>/dev/null) || _gdp_uv_dir=""
        for _gdp_candidate in \
            "$_gdp_uv_dir/graphifyy/Scripts/python.exe" \
            "$_gdp_uv_dir/graphifyy/bin/python"; do
            if graphify_python_imports "$_gdp_candidate"; then
                echo "$_gdp_candidate"
                return 0
            fi
        done
    fi

    if command -v pipx >/dev/null 2>&1; then
        _gdp_pipx_dir=$(pipx environment --value PIPX_LOCAL_VENVS 2>/dev/null) || _gdp_pipx_dir=""
        for _gdp_env in graphifyy graphify; do
            for _gdp_candidate in \
                "$_gdp_pipx_dir/$_gdp_env/Scripts/python.exe" \
                "$_gdp_pipx_dir/$_gdp_env/bin/python"; do
                if graphify_python_imports "$_gdp_candidate"; then
                    echo "$_gdp_candidate"
                    return 0
                fi
            done
        done
    fi

    if command -v python3 >/dev/null 2>&1 && python3 -c "import graphify" >/dev/null 2>&1; then
        echo "python3"; return 0
    fi
    if command -v python >/dev/null 2>&1 && python -c "import graphify" >/dev/null 2>&1; then
        echo "python"; return 0
    fi
    return 1
}

# --- rebuild serialization ---------------------------------------------------
# DO NOT DELETE THIS LOCK. It was deleted once, on 2026-07-02, on the premise
# that graphify serializes the workspace-graph write itself. The graphify of
# that time took no lock on Windows: its _rebuild_lock used fcntl only and
# fell back to a no-op without it. Concurrent hook rebuilds then shared one
# fixed temp file (graphify-out/.graph.tmp.json) and promoted torn bytes to
# graph.json; the next rebuild read the torn graph as empty, which also
# switched off its shrink guard, and the workspace graph went from 154,463
# nodes to 753 on 2026-08-05.
#
# graphify has since gained a Windows lock (msvcrt.locking; 0.9.104 has it).
# This mutex stays anyway: graphify's lock still falls back to a no-op where
# neither fcntl nor msvcrt.locking works (a WSL share, for one), and an
# upgrade could change it again, so hook rebuilds do not depend on it. A
# `graphify update` run by hand does not take this mutex, though, and only
# graphify's lock keeps it from racing a hook rebuild; check that the lock is
# still there after every graphify upgrade ("After a graphify upgrade" in
# scripts/graphify/README.md).
#
# flock(1) does not exist in Git Bash, so the mutex is an atomic mkdir.

# graphify_with_lock <workspace> <command> [args...]
#   Runs <command> (shell function or program) holding the workspace rebuild
#   mutex; returns <command>'s exit status. Invoked by graphify_launch_rebuild
#   as: graphify_with_lock "$GRAPHIFY_WORKSPACE_PATH" _run_python
#
#   If the mutex cannot be acquired within GRAPHIFY_LOCK_WAIT seconds, the
#   change set in $GRAPHIFY_CHANGED is APPENDED to graphify-out/.pending_changes
#   and <command> is skipped. It is never silently dropped: graphify drains and
#   merges that file on the next rebuild (watch.py _drain_pending /
#   _merge_changed_paths, one path per line).
#
#   Env: GRAPHIFY_LOCK_TTL  (default 3600) seconds of SILENCE — not of runtime —
#                           before a live holder is judged wedged. The holder
#                           refreshes its timestamp on a heartbeat while it
#                           works, so an hours-long but healthy rebuild never
#                           ages out. Runtime cannot be used as the measure:
#                           a full rebuild legitimately takes hours, and the
#                           Python-side cap meant to bound it needs
#                           signal.SIGALRM, which does not exist on Windows.
#        GRAPHIFY_LOCK_WAIT (default 120) seconds to wait before queueing.
#        GRAPHIFY_LOCK_HEARTBEAT (default 30) seconds between refreshes; 0
#                           disables the heartbeat and restores a pure
#                           runtime-based TTL.

# Stamp the lock's timestamp ATOMICALLY. `date +%s > ts` truncates the file
# before date produces any output, so a contender polling inside that window
# reads an EMPTY ts. That is not a theoretical race: it was measured at 4 reads
# in 84 while the lock was healthily held, and a contender polls ~120 times per
# hook firing.
#
# It matters because an empty read falls through to the directory-mtime
# fallback below, and mkdir stamps that mtime once at CREATION and never again.
# So a perfectly healthy holder two hours into a rebuild is measured as two
# hours old, trips the TTL, and gets evicted — silently reverting to exactly the
# runtime-TTL eviction the heartbeat was added to replace. Write to a temp name
# and rename: rename(2) is atomic, so a reader sees either the old timestamp or
# the new one, never a half-written file.
_gwl_stamp_ts() {
    [ -d "$_gwl_lock" ] || return 1
    date +%s > "$_gwl_lock/.ts.new" 2>/dev/null || return 1
    mv -f "$_gwl_lock/.ts.new" "$_gwl_lock/ts" 2>/dev/null || return 1
    return 0
}

# --- lock ownership -----------------------------------------------------------
# The lock directory is reached by NAME, and a rename acts on whatever holds the
# name at that moment. A contender acting on a stale verdict it reached a moment
# ago can therefore rename away a lock that another contender has just taken
# over: the new owner's ts and pid writes then fail with "No such file or
# directory", and it goes on to rebuild with no lock at all. Three rules close
# that window:
#   - Only a pid claim that reads back as ours makes us the owner. The pid file
#     is created exclusively, so of all processes writing into one directory
#     exactly one succeeds; mkdir alone proves nothing once renames are about.
#   - A takeover re-reads the pid right before its rename and checks what the
#     rename caught right after it; a live lock caught by mistake is put back.
#   - Release renames first and then checks what it renamed, instead of
#     checking and then deleting whatever holds the name by the time rm runs.
# The helpers act on the lock of the current graphify_with_lock call
# ($_gwl_lock, $_gwl_self).

# _gwl_read_pid <dir>: sets _gwl_rp to the pid recorded in <dir>, or "".
# The shell's own read rather than cat: no fork, so the gap between reading a
# pid and acting on it stays as short as the shell can make it.
_gwl_read_pid() {
    _gwl_rp=""
    { IFS= read -r _gwl_rp < "$1/pid"; } 2>/dev/null || :
    case "$_gwl_rp" in *[!0-9]*) _gwl_rp="" ;; esac
}

# Writes our pid into the lock directory unless one is there already.
# noclobber makes the shell create the file exclusively (O_EXCL).
_gwl_claim_pid() {
    ( set -C; echo "$_gwl_self" > "$_gwl_lock/pid" ) 2>/dev/null
}

# Sets _gwl_grave to a name no earlier rename in this process has used.
_gwl_new_grave() {
    _gwl_seq=$(( ${_gwl_seq:-0} + 1 ))
    _gwl_grave="$_gwl_lock.stale.$_gwl_self.$_gwl_seq"
}

# Never remove a path that does not still look like our own lock dir.
_gwl_rmlock() {
    case "$1" in
        */.rebuild.lock.d|*/.rebuild.lock.d.stale.*) rm -rf -- "$1" 2>/dev/null || true ;;
    esac
}

# _gwl_restore <grave> <pid>: puts back a live owner's lock that a rename caught
# by mistake. Not when the name has been taken again meanwhile: mv onto an
# existing directory would move the grave inside it. The name can still be
# taken between that test and the mv, so the put-back counts only if the lock
# name then reads as the owner's pid.
_gwl_restore() {
    if [ ! -e "$_gwl_lock" ]; then
        _gwl_test_point restore
        if mv "$1" "$_gwl_lock" 2>/dev/null; then
            _gwl_read_pid "$_gwl_lock"
            if [ "$_gwl_rp" = "$2" ]; then
                echo "[graphify-workspace] rebuild lock changed hands during a rename; gave pid=$2 its lock back"
                return 0
            fi
            # Moved inside a directory a contender has just made: take it out
            # again, or the contender's lock carries a dead copy of this one.
            _gwl_rmlock "$_gwl_lock/${1##*/}"
        fi
    fi
    echo "[graphify-workspace] WARNING: renamed the live rebuild lock of pid=$2 and could not put it back; that rebuild no longer holds the mutex"
    _gwl_rmlock "$1"
}

# _gwl_drop_unclaimed: our mkdir succeeded but our pid claim did not stick. A
# directory under the lock name that still has no pid is most likely ours, its
# pid write having failed, and left there it would block every rebuild for
# GRAPHIFY_LOCK_TTL. Remove it the way release does: rename it, check what the
# rename caught, then delete it or put it back.
_gwl_drop_unclaimed() {
    _gwl_read_pid "$_gwl_lock"
    [ -z "$_gwl_rp" ] && [ -d "$_gwl_lock" ] || return 0
    _gwl_new_grave
    mv "$_gwl_lock" "$_gwl_grave" 2>/dev/null || return 0
    _gwl_read_pid "$_gwl_grave"
    if [ -z "$_gwl_rp" ] || [ "$_gwl_rp" = "$_gwl_self" ]; then
        _gwl_rmlock "$_gwl_grave"
    else
        _gwl_restore "$_gwl_grave" "$_gwl_rp"
    fi
}

# Where a test makes a second contender act at the worst possible moment:
# "stale" (a lock was just judged stale), "takeover" (its pid was re-read and
# the rename is next), "restore" (the lock name was free and a put-back rename
# is next), "acquired" (our mkdir succeeded; ts and pid are next) and
# "release" (we own the lock and are about to rename it away). A no-op in
# normal use; tests/test-hooks.sh redefines it.
_gwl_test_point() { :; }

# _gwl_contend: one look at a lock directory that already exists. Returns 0
# after taking a stale lock over (try mkdir again at once), 2 when the lock is
# ours (a rename caught it while we were taking it and put it back), and 1 when
# it is held and has to be waited for.
_gwl_contend() {
    _gwl_read_pid "$_gwl_lock"
    _gwl_pid=$_gwl_rp
    if [ -n "$_gwl_pid" ] && [ "$_gwl_pid" = "$_gwl_self" ]; then
        # The pid decides ownership; a ts that fails to write reads as fresh
        # while we are alive.
        _gwl_stamp_ts || :
        return 2
    fi
    # _gwl_pid is already sanitized, which the timestamp logic below relies on
    # to decide whether an unreadable ts means "live holder" or "mid-acquire".
    _gwl_ts=$(cat "$_gwl_lock/ts" 2>/dev/null)
    case "$_gwl_ts" in
        ''|*[!0-9]*)
            # No readable timestamp. There are two very different reasons
            # for that, and they need opposite answers.
            #
            # If the recorded PID is ALIVE, this is a transient read failure
            # against a working holder, and the ONLY safe answer is "fresh".
            # Falling through to the directory mtime here is what made a
            # healthy multi-hour rebuild look older than the TTL: mkdir
            # stamps that mtime once at creation and nothing ever advances
            # it, so it measures time since ACQUISITION, not time since the
            # last sign of life. Evicting on it hands a second process the
            # lock while the first is still writing .graph.tmp.json — the
            # concurrent-writer corruption this mutex exists to prevent.
            #
            # If there is no live PID, the original reasoning stands: the
            # holder is mid-acquire (dir made, ts not yet written), so the
            # lock is NEW. Treating an absent ts as epoch 0 would make age
            # ~= 56 years and trip the TTL instantly. The directory mtime is
            # a true age bound available from instant zero.
            if [ -n "$_gwl_pid" ] && kill -0 "$_gwl_pid" 2>/dev/null; then
                _gwl_ts=$(date +%s)
            else
                _gwl_ts=$(stat -c %Y "$_gwl_lock" 2>/dev/null)
                case "$_gwl_ts" in
                    ''|*[!0-9]*) _gwl_ts=$(date +%s) ;;
                esac
            fi
            ;;
    esac
    _gwl_age=$(( $(date +%s) - _gwl_ts ))

    # Staleness needs BOTH tests. kill -0 catches the common case (holder
    # crashed / was killed) in seconds. The TTL is the backstop for a PID
    # that a native Windows process has since recycled, and for a holder
    # that is alive but wedged forever.
    _gwl_stale=0
    if [ -z "$_gwl_pid" ]; then
        # Mid-acquire (dir made, pid not yet written) or a corpse. Only
        # judge it dead once the TTL has clearly elapsed.
        [ "$_gwl_age" -gt "$_gwl_ttl" ] && _gwl_stale=1
    elif ! kill -0 "$_gwl_pid" 2>/dev/null; then
        _gwl_stale=1
    elif [ "$_gwl_age" -gt "$_gwl_ttl" ]; then
        _gwl_stale=1
    fi
    [ "$_gwl_stale" = "1" ] || return 1
    _gwl_test_point stale

    # Rename-then-delete. rename(2) is atomic, so of N contenders that
    # all judged the lock stale at the same instant, exactly ONE
    # succeeds at mv and therefore exactly one proceeds to re-acquire;
    # the losers' mv fails because the source is already gone. A plain
    # `rm -rf && mkdir` would let all N think they won.
    # The grave name must be unique per takeover, not just per process.
    # POSIX `mv dir existing_dir` moves the source INSIDE the target, so
    # a second takeover in one run against a constant name would nest
    # (.stale.<pid>/.rebuild.lock.d) and still report success -- leaving
    # this contender believing it won a race it may have shared.
    #
    # The verdict is already history by the time it is acted on: a
    # contender that reached the same verdict first may have taken the
    # lock over and made a fresh one under the same name. So the pid is
    # read again right before the rename, and the rename's catch is
    # checked right after it. A catch with no pid belonged to a contender
    # still taking it; that contender's claim now fails, it waits, and the
    # catch is deleted like the stale lock.
    _gwl_new_grave
    _gwl_read_pid "$_gwl_lock"
    [ "$_gwl_rp" = "$_gwl_pid" ] || return 1
    _gwl_test_point takeover
    # A failed rename must not loop straight back here. It fails most often
    # precisely when the holder is alive: its heartbeat holds a handle on ts
    # inside the directory being renamed, and Windows refuses the rename
    # (measured: 5 of 12 attempts under a rapid rewriter). Retrying with no
    # sleep and no deadline check makes GRAPHIFY_LOCK_WAIT unenforceable and
    # forks several processes per iteration; that was reproduced to MSYS
    # fork-table exhaustion ("Resource temporarily unavailable"), which is
    # process-wide, breaks unrelated git and bash on the machine, and cannot
    # be killed by SIGTERM because the shell is wedged in fork-retry. So the
    # caller sleeps and checks its deadline: a lock we cannot take is just a
    # lock we are waiting on.
    mv "$_gwl_lock" "$_gwl_grave" 2>/dev/null || return 1
    _gwl_read_pid "$_gwl_grave"
    if [ "$_gwl_rp" = "$_gwl_pid" ] || [ -z "$_gwl_rp" ]; then
        echo "[graphify-workspace] stale rebuild lock (pid=${_gwl_pid:-none}, age=${_gwl_age}s); taking over"
        _gwl_rmlock "$_gwl_grave"
        return 0
    fi
    _gwl_restore "$_gwl_grave" "$_gwl_rp"
    return 1
}

graphify_with_lock() {
    _gwl_ws="$1"; shift
    [ -n "$_gwl_ws" ] || _gwl_ws="."
    _gwl_out="$_gwl_ws/graphify-out"
    _gwl_lock="$_gwl_out/.rebuild.lock.d"
    _gwl_ttl="${GRAPHIFY_LOCK_TTL:-3600}"
    _gwl_wait="${GRAPHIFY_LOCK_WAIT:-120}"
    _gwl_held=0
    _gwl_hb_pid=""
    # Captured once: $$ inside a subshell reports the parent's pid, so the
    # heartbeat below cannot use $$ to mean "the shell that owns this lock".
    _gwl_self=$$

    mkdir -p "$_gwl_out" 2>/dev/null || true

    _gwl_release() {
        # Stop the heartbeat before anything else, so it cannot refresh a lock
        # we are handing back or re-create ts under a directory we just removed.
        if [ -n "$_gwl_hb_pid" ]; then
            kill "$_gwl_hb_pid" 2>/dev/null || true
            _gwl_hb_pid=""
        fi
        [ "$_gwl_held" = "1" ] || return 0
        _gwl_held=0
        # Only release if we are STILL the owner — a takeover may have handed
        # the lock to someone else while we ran, and removing it then would
        # yank the mutex out from under them. The rename and the check after
        # it close the gap between this check and the removal.
        _gwl_read_pid "$_gwl_lock"
        [ "$_gwl_rp" = "$_gwl_self" ] || return 0
        _gwl_test_point release
        _gwl_new_grave
        # Windows refuses to rename a directory while another process has a
        # file in it open (a scanner, for one), so try again briefly. If that
        # fails too, leave the lock as it is: it names our pid, so contenders
        # take it over as soon as this process has exited. Deleting it by name
        # instead could leave a directory with no pid, which reads as fresh
        # until GRAPHIFY_LOCK_TTL.
        _gwl_try=1
        until mv "$_gwl_lock" "$_gwl_grave" 2>/dev/null; do
            _gwl_read_pid "$_gwl_lock"
            [ "$_gwl_rp" = "$_gwl_self" ] || return 0
            if [ "$_gwl_try" -ge 3 ]; then
                echo "[graphify-workspace] could not release the rebuild lock; it is taken over once this process has exited"
                return 0
            fi
            _gwl_try=$((_gwl_try + 1))
            sleep 1
        done
        _gwl_read_pid "$_gwl_grave"
        if [ "$_gwl_rp" = "$_gwl_self" ] || [ -z "$_gwl_rp" ]; then
            _gwl_rmlock "$_gwl_grave"
        else
            _gwl_restore "$_gwl_grave" "$_gwl_rp"
        fi
    }

    trap '_gwl_release' EXIT INT TERM HUP

    _gwl_deadline=$(( $(date +%s) + _gwl_wait ))
    while :; do
        # mkdir is the atomic test-and-set: it fails if the dir exists.
        if mkdir "$_gwl_lock" 2>/dev/null; then
            _gwl_test_point acquired
            # ts is written BEFORE pid, deliberately. Acquisition is three
            # non-atomic steps, so a contender can poll between any two of them.
            # With this order the only visible half-state is "valid ts, no pid",
            # which the staleness test reads as freshly-taken. Writing pid
            # first would instead expose "pid, no ts", which reads as a lock of
            # unknown — and therefore assumed enormous — age.
            #
            # A failed ts write is not fatal: a lock whose pid is alive reads as
            # fresh without one, and the heartbeat writes it again. Windows
            # refuses the rename into ts now and then, while a scanner holds
            # the file.
            _gwl_stamp_ts || :
            # The directory alone does not make us the owner (see "lock
            # ownership" above). If the pid does not read back as ours, a
            # contender renamed the directory away or claimed it first, or our
            # write failed; we clear a directory left with no pid, and wait
            # like any other contender.
            if _gwl_claim_pid; then
                _gwl_read_pid "$_gwl_lock"
                if [ "$_gwl_rp" = "$_gwl_self" ]; then
                    _gwl_held=1
                    break
                fi
            fi
            _gwl_drop_unclaimed
            echo "[graphify-workspace] lost the rebuild lock while taking it; waiting"
        else
            _gwl_contend
            case $? in
                0) continue ;;
                2) _gwl_held=1; break ;;
            esac
        fi

        [ "$(date +%s)" -ge "$_gwl_deadline" ] && break
        sleep 1
    done

    if [ "$_gwl_held" != "1" ]; then
        # Busy and not stale. Queue rather than drop.
        _gwl_n=0
        if [ -n "${GRAPHIFY_CHANGED:-}" ]; then
            # Filter once and reuse. This runs on the contended path, where a
            # rebuild is already saturating the machine, so spawning the same
            # pipeline twice costs four processes where two do.
            _gwl_filtered=$(printf '%s\n' "$GRAPHIFY_CHANGED" | sed '/^[[:space:]]*$/d')
            if [ -n "$_gwl_filtered" ]; then
                printf '%s\n' "$_gwl_filtered" >> "$_gwl_out/.pending_changes" 2>/dev/null || true
                _gwl_n=$(printf '%s\n' "$_gwl_filtered" | wc -l | tr -d ' ')
            fi
        fi
        # A changed worktree list needs an incremental pass (see
        # graphify-workspace-rebuild.py). graphify's own .pending_incremental
        # marker gets one from the current holder's late-drain loop; queued
        # paths alone would only re-extract those files.
        if [ -f "$_gwl_out/.worktree_list_changed" ]; then
            : > "$_gwl_out/.pending_incremental" 2>/dev/null || true
        fi
        echo "[graphify-workspace] rebuild lock busy after ${_gwl_wait}s; queued ${_gwl_n} change(s) to .pending_changes"
        trap - EXIT INT TERM HUP
        return 0
    fi

    # Heartbeat: keep proving we are alive for as long as we hold the mutex.
    # Without it the TTL is compared against total runtime, which cannot
    # distinguish a slow rebuild from a dead one — and full rebuilds run for
    # hours, so the next commit's hook evicts a perfectly healthy holder and
    # both processes then write the same graph temp file.
    _gwl_hb_int="${GRAPHIFY_LOCK_HEARTBEAT:-30}"
    case "$_gwl_hb_int" in ''|*[!0-9]*) _gwl_hb_int=30 ;; esac
    if [ "$_gwl_hb_int" -gt 0 ]; then
        (
            # Exit as soon as the owner dies or the lock changes hands, so a
            # heartbeat can never hold the mutex open for a process that is
            # gone, nor keep refreshing a lock somebody else now owns.
            while kill -0 "$_gwl_self" 2>/dev/null &&
                  [ "$(cat "$_gwl_lock/pid" 2>/dev/null)" = "$_gwl_self" ]; do
                sleep "$_gwl_hb_int"
                _gwl_stamp_ts 2>/dev/null || exit 0
            done
        ) &
        _gwl_hb_pid=$!
    fi

    "$@"
    _gwl_rc=$?
    _gwl_release
    trap - EXIT INT TERM HUP
    return $_gwl_rc
}

# --- absolute path to this library ------------------------------------------
# The detached rebuild is a fresh `sh -c`, and POSIX sh cannot export shell
# functions, so that shell must re-source this file to obtain
# graphify_with_lock. The mutex therefore lives or dies by this path, and two
# things make an unpinned path unreliable:
#   - git invokes hooks with a RELATIVE $0 (".git/hooks/post-commit" in a normal
#     repo; absolute only from a worktree), so any path derived from it stops
#     resolving after the first cd.
#   - inside a SOURCED file $0 is the SOURCING script, not this one, so $0 is
#     not a usable self-reference here at all — it names the wrong file.
# Resolve to an absolute path while the caller's original cwd is still current,
# and echo nothing on failure so callers can refuse to continue.
graphify_resolve_lib() {
    for _grl_cand in "${GRAPHIFY_HOOK_LIB:-}" "$HOME/.local/bin/graphify-hook-lib.sh"; do
        [ -n "$_grl_cand" ] || continue
        [ -r "$_grl_cand" ] || continue
        _grl_dir=$(cd "$(dirname "$_grl_cand")" 2>/dev/null && pwd) || continue
        [ -n "$_grl_dir" ] || continue
        _grl_abs="$_grl_dir/$(basename "$_grl_cand")"
        [ -r "$_grl_abs" ] || continue
        echo "$_grl_abs"
        return 0
    done
    return 1
}

# --- queue a change set for the next locked rebuild -------------------------
# Appends one path per line to graphify-out/.pending_changes, which graphify
# drains and merges on its next rebuild (watch.py _drain_pending /
# _merge_changed_paths). Refusing to rebuild now must not mean losing the change
# set: a deferred rebuild is recoverable, a dropped one leaves the graph
# silently stale for those files.
# Echoes the number of lines actually written; non-zero status if none were.
graphify_queue_pending() {
    _gqp_ws="$1"; _gqp_changed="$2"
    [ -n "$_gqp_ws" ] && [ -n "$_gqp_changed" ] || return 1
    _gqp_body=$(printf '%s\n' "$_gqp_changed" | sed '/^[[:space:]]*$/d')
    [ -n "$_gqp_body" ] || return 1
    _gqp_out="$_gqp_ws/graphify-out"
    mkdir -p "$_gqp_out" 2>/dev/null || return 1
    printf '%s\n' "$_gqp_body" >> "$_gqp_out/.pending_changes" 2>/dev/null || return 1
    printf '%s\n' "$_gqp_body" | wc -l | tr -d ' '
}

# --- launch a detached, LOCKED workspace rebuild ----------------------------
# Args: $1 = newline-separated workspace-relative changed paths; may be empty
#            when the caller only wants the managed worktree list refreshed
#       $2 = workspace root (git-bash path)
# Returns immediately. In the background it first regenerates the managed
# worktree list, then rebuilds under the lock if there are changed paths or
# the list changed. graphify-workspace-rebuild.py decides the rebuild mode.
#
# Refuses to launch at all if the mutex cannot be guaranteed. An unlocked
# rebuild is worse than no rebuild: two concurrent writers share one temp path
# and promote torn bytes, which is what reduced the workspace graph from
# 154,463 nodes to 753.
#
# Env: GRAPHIFY_REBUILD_MODE  auto (default) | incremental | full, passed to
#                             graphify-workspace-rebuild.py; set it to run a
#                             manual rebuild through this same locked path.
#      GRAPHIFY_CHANGED_MAX_BYTES (default 262144) a larger change set is
#                             queued and turned into an incremental pass.
#      GRAPHIFY_PAUSE_FILE    (default ~/.cache/graphify-paused) while it
#                             exists, launches only queue their change set.
#      GRAPHIFY_MAX_WORKERS   (default 2) parallel extraction processes.
#      GRAPHIFY_JOB_MEMORY_MB, GRAPHIFY_JOB_CPU_PERCENT  caps for the rebuild,
#                             applied by graphify-job.py (see that file).
#      When unset, these three fall back to graphify.max_workers,
#      graphify.job_memory_mb and graphify.job_cpu_percent in ~/ai/local.yaml:
#      hooks inherit their environment from whatever runs git, so a value
#      meant for every hook belongs in the file.
graphify_launch_rebuild() {
    _changed="$1"
    _ws="$2"

    _log="${HOME}/.cache/graphify-workspace-rebuild.log"
    # Every other filesystem call in this function is silenced; without this one
    # a failure here prints raw mkdir noise into the user's git output.
    mkdir -p "$(dirname "$_log")" 2>/dev/null || true

    # Pausing must not lose work: the change set is queued, and the first
    # locked rebuild after the file is removed drains it.
    _pause="${GRAPHIFY_PAUSE_FILE:-${HOME}/.cache/graphify-paused}"
    if [ -e "$_pause" ]; then
        if [ -n "$_changed" ]; then
            _glr_n=$(graphify_queue_pending "$_ws" "$_changed") || _glr_n=0
            echo "[graphify-workspace] paused by $_pause; queued $_glr_n changed paths" >> "$_log" 2>/dev/null || true
        fi
        # Someone asked for this rebuild by hand; do not let it look done.
        if [ "${GRAPHIFY_REBUILD_MODE:-auto}" != "auto" ]; then
            echo "[graphify-workspace] rebuilds are paused; delete $_pause, then run this again" >&2
            return 1
        fi
        return 0
    fi

    # The change set reaches the detached shell and Python through the
    # environment, and a process whose environment is too large does not
    # start: about 1.5 MB of paths (some 25,000) failed here, with nothing run
    # and nothing queued. A change set that large is better served by an
    # incremental pass, which derives it from graphify's manifest; the paths
    # are also queued for an engine without one.
    if [ "${#_changed}" -gt "${GRAPHIFY_CHANGED_MAX_BYTES:-262144}" ]; then
        _glr_n=$(graphify_queue_pending "$_ws" "$_changed") || _glr_n=0
        graphify_request_incremental "$_ws" "$_glr_n changed paths, too many to pass to a rebuild"
        echo "[graphify-workspace] $_glr_n changed paths are too many to pass on; queued them and asked for an incremental pass" >> "$_log" 2>/dev/null || true
        _changed=""
    fi

    # A deferred rebuild is recoverable; a dropped one is not. This used to be
    # `|| return 0`, which reported success, logged nothing, and discarded the
    # change set — the graph then went stale with no error anywhere. Queue the
    # change set and say so instead.
    #
    # Not hypothetical: detection leans on a hardcoded uv tool path, and its
    # fallbacks do not work here (python3 is a Windows Store stub; bare python
    # cannot import graphify). A tool upgrade that renames that directory would
    # otherwise turn every hook in every repo into a silent no-op.
    _py=$(graphify_detect_python) || _py=""
    if [ -z "$_py" ]; then
        _graphify_abort_launch "$_ws" "$_changed" \
            "no python that can 'import graphify'; refusing to rebuild"
        return 1
    fi

    _lib=$(graphify_resolve_lib) || _lib=""
    if [ -z "$_lib" ]; then
        _graphify_abort_launch "$_ws" "$_changed" \
            "no readable graphify-hook-lib.sh (GRAPHIFY_HOOK_LIB='${GRAPHIFY_HOOK_LIB:-unset}', cwd='$(pwd)'); refusing to rebuild without the mutex"
        return 1
    fi

    # Both helpers are installed next to the lib.
    _bin=$(dirname "$_lib")
    if [ ! -r "$_bin/graphify-workspace-rebuild.py" ]; then
        _graphify_abort_launch "$_ws" "$_changed" \
            "no readable $_bin/graphify-workspace-rebuild.py; refusing to rebuild"
        return 1
    fi
    # The worktree list is optional: without the regenerator the rebuild still
    # runs, with the list as it stands.
    _regen="$_bin/graphify-worktree-list.py"
    [ -r "$_regen" ] || _regen=""
    # The rebuild runs inside graphify-job.py when it is installed: a Windows
    # Job Object that caps memory and CPU and lowers priority. graphify's own
    # GRAPHIFY_REBUILD_MEMORY_LIMIT_MB relies on rlimits, which Windows lacks.
    _jobpy="$_bin/graphify-job.py"
    if [ -r "$_jobpy" ]; then _jobpy=$(graphify_native_path "$_jobpy"); else _jobpy=""; fi
    _jmem="${GRAPHIFY_JOB_MEMORY_MB:-$(graphify_local_setting job_memory_mb)}"
    _jcpu="${GRAPHIFY_JOB_CPU_PERCENT:-$(graphify_local_setting job_cpu_percent)}"
    _jwrk="${GRAPHIFY_MAX_WORKERS:-$(graphify_local_setting max_workers)}"

    # The workspace and both scripts reach the Windows Python as arguments or
    # environment values, so they are passed in native form. The shell side
    # below accepts that form too. The library is only sourced by sh, and
    # the interpreter is run by sh, so both keep their own form.
    _ws_native=$(graphify_native_path "$_ws")
    [ -z "$_regen" ] || _regen=$(graphify_native_path "$_regen")

    # Export for the backgrounded subshell.
    GRAPHIFY_CHANGED="$_changed" \
    GRAPHIFY_WORKSPACE_PATH="$_ws_native" \
    GRAPHIFY_PY="$_py" \
    GRAPHIFY_LIB="$_lib" \
    GRAPHIFY_REGEN="$_regen" \
    GRAPHIFY_REBUILD_PY="$(graphify_native_path "$_bin/graphify-workspace-rebuild.py")" \
    GRAPHIFY_JOB_PY="$_jobpy" \
    GRAPHIFY_PAUSE_PATH="$_pause" \
    GRAPHIFY_REBUILD_LOG="$_log" \
    GRAPHIFY_JOB_MEMORY_MB="$_jmem" \
    GRAPHIFY_JOB_CPU_PERCENT="$_jcpu" \
    GRAPHIFY_MAX_WORKERS="${_jwrk:-2}" \
    nohup sh -c '
        # Regenerate the managed worktree list before every rebuild. git has
        # no hook for `git worktree remove`, so this is also where deleted
        # worktrees drop out. The write is atomic and gives the same bytes for
        # the same repos, so it runs outside the mutex; a change leaves the
        # graphify-out/.worktree_list_changed marker for the rebuild below.
        if [ -n "$GRAPHIFY_REGEN" ]; then
            "$GRAPHIFY_PY" -I -X utf8 "$GRAPHIFY_REGEN" --write --quiet \
                --scan-root "$GRAPHIFY_WORKSPACE_PATH" ||
                echo "[graphify-workspace] worktree list refresh failed; rebuilding with the list as it stands"
        fi
        if [ -z "$GRAPHIFY_CHANGED" ] &&
           [ "${GRAPHIFY_REBUILD_MODE:-auto}" = "auto" ] &&
           [ ! -f "$GRAPHIFY_WORKSPACE_PATH/graphify-out/.worktree_list_changed" ]; then
            exit 0
        fi
        # Re-source the lib inside the detached shell to get graphify_with_lock.
        if [ -r "$GRAPHIFY_LIB" ]; then . "$GRAPHIFY_LIB"; fi
        # No -I here, unlike the stdlib-only list regenerator above: graphify
        # must import exactly as it did when graphify_detect_python chose
        # this interpreter, PYTHONPATH and user site included.
        # With the job wrapper the rebuild runs inside the wrapper process,
        # so it also gets no -I.
        _run_python() {
            # A pause can start while this launch waits for the lock, for
            # example when the holder fails at the memory cap. Queue the
            # change set instead of growing to the cap again.
            if [ -n "$GRAPHIFY_PAUSE_PATH" ] && [ -e "$GRAPHIFY_PAUSE_PATH" ]; then
                if [ -n "$GRAPHIFY_CHANGED" ]; then
                    graphify_queue_pending "$GRAPHIFY_WORKSPACE_PATH" "$GRAPHIFY_CHANGED" > /dev/null
                fi
                if [ "${GRAPHIFY_REBUILD_MODE:-auto}" != "auto" ]; then
                    echo "[graphify-workspace] paused while waiting for the lock; the $GRAPHIFY_REBUILD_MODE rebuild did NOT run"
                    return 1
                fi
                echo "[graphify-workspace] paused while waiting for the lock; kept the changes for later"
                return 0
            fi
            if [ -z "$GRAPHIFY_JOB_PY" ]; then
                "$GRAPHIFY_PY" -X utf8 "$GRAPHIFY_REBUILD_PY"
                return
            fi
            _rp_lines=$(wc -l < "$GRAPHIFY_REBUILD_LOG" 2>/dev/null || echo 0)
            "$GRAPHIFY_PY" -X utf8 "$GRAPHIFY_JOB_PY" --in-process -- "$GRAPHIFY_REBUILD_PY"
            graphify_after_rebuild "$?" "$GRAPHIFY_WORKSPACE_PATH" "$GRAPHIFY_CHANGED" \
                "$GRAPHIFY_PAUSE_PATH" "$GRAPHIFY_REBUILD_LOG" "$_rp_lines"
        }
        # The path was verified readable before launch, so reaching here means
        # it became unreadable in between, or sourcing failed part-way. Either
        # way the mutex is unavailable, and running anyway is the concurrent
        # write this whole file exists to prevent. Fail loudly and stop.
        if ! command -v graphify_with_lock >/dev/null 2>&1; then
            # graphify_queue_pending came from the lib that just failed to
            # source, so the append is inlined here rather than called.
            # This shell is already 2>&1 into the rebuild log, so one write to
            # stderr is one line in the log.
            echo "[graphify-workspace] ABORT: graphify_with_lock undefined after sourcing" \
                 "[$GRAPHIFY_LIB]; refusing to rebuild without the mutex" >&2
            if [ -z "$GRAPHIFY_CHANGED" ]; then
                :
            elif mkdir -p "$GRAPHIFY_WORKSPACE_PATH/graphify-out" 2>/dev/null &&
               printf "%s\n" "$GRAPHIFY_CHANGED" | sed "/^[[:space:]]*\$/d" \
                   >> "$GRAPHIFY_WORKSPACE_PATH/graphify-out/.pending_changes" 2>/dev/null; then
                echo "[graphify-workspace] queued the change set to .pending_changes;" \
                     "the next locked rebuild drains it" >&2
            else
                echo "[graphify-workspace] COULD NOT QUEUE the change set — these files" \
                     "will stay stale in the graph until the next rebuild that touches them" >&2
            fi
            exit 1
        fi
        # With no paths to index, this launch is here only for a pending
        # incremental request (the marker checked above). A busy lock then
        # gets .pending_incremental for its holder to run when it finishes,
        # and the marker stays for the next launch, so look at the lock once
        # instead of polling it; a stale lock is still taken over at once.
        if [ -z "$GRAPHIFY_CHANGED" ] && [ "${GRAPHIFY_REBUILD_MODE:-auto}" = "auto" ]; then
            GRAPHIFY_LOCK_WAIT=0
        fi
        graphify_with_lock "$GRAPHIFY_WORKSPACE_PATH" _run_python
    ' >> "$_log" 2>&1 < /dev/null &
    disown 2>/dev/null || true
}

# _graphify_abort_launch <workspace> <changed> <reason>
#   Logs why a rebuild was refused and queues the change set, if there is one,
#   for the next locked rebuild to drain.
_graphify_abort_launch() {
    _gal_msg="[graphify-workspace] ABORT: $3"
    if [ -z "$2" ]; then
        :
    elif _gal_n=$(graphify_queue_pending "$1" "$2"); then
        _gal_msg="$_gal_msg; queued ${_gal_n} change(s) to .pending_changes"
    else
        _gal_msg="$_gal_msg; COULD NOT QUEUE the change set — these files will stay stale in the graph until the next rebuild that touches them"
    fi
    echo "$_gal_msg" >> "${HOME}/.cache/graphify-workspace-rebuild.log" 2>/dev/null || true
    echo "$_gal_msg" >&2
}
