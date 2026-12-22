#!/bin/sh
# End-to-end tests for the graphify git hooks, run against scratch repos.
#
# The scripts are installed with install.sh into the scratch folder, and real
# git operations fire the dispatcher from there. Nothing touches the installed
# hooks, the real
# workspace or its graph: git reads an isolated global config whose hooksPath
# is the copy, HOME points into the scratch folder (so the rebuild log does
# too), and graphify itself is replaced by a stub that records each call.
#
#   Part 0 checks what install.sh puts in place.
#   Part 1 stubs graphify_launch_rebuild and checks which paths each event
#          hands it: a worktree's commit must be indexed under the worktree's
#          own directory, and only when the managed block lists it.
#   Part 2 runs the real launch path (detached shell, list regenerator, rebuild
#          lock, rebuild driver) and checks which rebuild mode each call gets.
#
# Usage: sh test-hooks.sh [bin-dir]
#   With bin-dir (an already installed or older bin folder, githooks included)
#   part 0 is skipped and parts 1 and 2 run against that folder.
# Needs git and a Python 3 (GRAPHIFY_TEST_PYTHON, else python, py -3, python3).

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SRC_BIN=""
if [ -n "${1:-}" ]; then SRC_BIN=$(cd "$1" && pwd) || exit 2; fi

T=$(mktemp -d "${TMPDIR:-/tmp}/graphify-hooks-test.XXXXXX") || exit 2
trap 'rm -rf "$T"' EXIT
# git for Windows reads config paths natively; give it drive-letter paths.
if command -v cygpath >/dev/null 2>&1; then T=$(cygpath -m "$T"); fi

PASS=0
FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok   $1"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL $1"; }

REC=$T/record
: > "$REC"
mkdir -p "$T/home" "$T/nohooks"
export HOME="$T/home"
export GIT_CONFIG_GLOBAL="$T/gitconfig" GIT_CONFIG_NOSYSTEM=1
export GRAPHIFY_TEST_RECORD="$REC"
unset GRAPHIFY_HOOK_BIN GRAPHIFY_SKIP_HOOK GRAPHIFY_REBUILD_MODE \
    GRAPHIFY_WORKTREE_MAX_AGE_DAYS || true

g() { git "$@" >> "$T/git.log" 2>&1 || { echo "git $* failed; see below"; cat "$T/git.log"; exit 2; }; }
# commit_file <repo> <path> [content]
commit_file() {
    mkdir -p "$(dirname "$1/$2")"
    echo "${3:-x}" > "$1/$2"
    g -C "$1" add -- "$2"
    g -C "$1" commit -q -m "add $2"
}
write_config() {
    cat > "$GIT_CONFIG_GLOBAL" <<EOF
[core]
	hooksPath = $1
[user]
	name = test
	email = test@example.invalid
[init]
	defaultBranch = main
[advice]
	detachedHead = false
EOF
}
take_record() { cat "$REC"; : > "$REC"; }
# expect <description> <expected record>
expect() {
    _got=$(take_record)
    if [ "$_got" = "$2" ]; then
        ok "$1"
    else
        bad "$1"
        printf '       expected: %s\n       got:      %s\n' "$(echo "$2" | tr '\n' '|')" "$(echo "$_got" | tr '\n' '|')"
    fi
}

# ---------------------------------------------------------------------------
if [ -z "$SRC_BIN" ]; then
    echo "Part 0: install.sh"
    SRC_BIN=$T/installed
    if sh "$HERE/../install.sh" --bin "$SRC_BIN" --no-ignore > "$T/install.log" 2>&1; then
        ok "install.sh runs"
    else
        bad "install.sh runs"
        cat "$T/install.log"
    fi
    _missing=""
    for _f in graphify-hook-lib.sh graphify-workspace-hook.sh graphify-post-merge-hook.sh               graphify-post-rewrite-hook.sh graphify-worktree-list.py graphify-workspace-rebuild.py graphify-job.py; do
        cmp -s "$HERE/../bin/$_f" "$SRC_BIN/$_f" || _missing="$_missing $_f"
    done
    for _e in graphify-hook-dispatch.source post-checkout post-commit post-merge post-rewrite pre-commit; do
        cmp -s "$HERE/../bin/githooks/graphify-hook-dispatch.source" "$SRC_BIN/githooks/$_e" || _missing="$_missing githooks/$_e"
    done
    if [ -z "$_missing" ]; then ok "every script and dispatcher copy is in place"
    else bad "missing or different after install:$_missing"; fi
    if sh "$HERE/../install.sh" --bin "$SRC_BIN" --no-ignore | grep -q "^0 file(s) changed"; then
        ok "a second install changes nothing"
    else
        bad "a second install changes nothing"
    fi

    # The dispatcher resolves the bin directory from its own location. This
    # must work even when the caller did not export GRAPHIFY_HOOK_BIN.
    CUSTOM_BIN=$T/custom-bin
    if sh "$HERE/../install.sh" --bin "$CUSTOM_BIN" --no-ignore > "$T/custom-install.log" 2>&1; then
        cat > "$CUSTOM_BIN/graphify-workspace-hook.sh" <<'EOF'
#!/bin/sh
echo CUSTOM_BIN >> "$GRAPHIFY_TEST_RECORD"
EOF
        write_config "$CUSTOM_BIN/githooks"
        g init -q "$T/custom-repo"
        : > "$REC"
        commit_file "$T/custom-repo" README.md
        expect "a custom --bin dispatcher finds hooks without GRAPHIFY_HOOK_BIN" "CUSTOM_BIN"
    else
        bad "a custom --bin dispatcher finds hooks without GRAPHIFY_HOOK_BIN"
        cat "$T/custom-install.log"
    fi

    # Existing allowlists are preserved by default, including hand edits.
    mkdir -p "$T/ws0"
    cp "$HERE/../workspace.graphifyignore.example" "$T/ws0/.graphifyignore"
    echo '!hand-added/' >> "$T/ws0/.graphifyignore"
    cp "$T/ws0/.graphifyignore" "$T/ws0/before"
    sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws0" --dry-run > "$T/install0.log" 2>&1
    if grep -q "existing .* was left untouched" "$T/install0.log" &&
       cmp -s "$T/ws0/before" "$T/ws0/.graphifyignore"; then
        ok "install preserves an existing allowlist by default"
    else
        bad "install preserves an existing allowlist by default"
    fi
    if sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws0" > "$T/install0.log" 2>&1 &&
       grep -q "existing .* was left untouched" "$T/install0.log" &&
       cmp -s "$T/ws0/before" "$T/ws0/.graphifyignore"; then
        ok "a real default install preserves an existing allowlist byte for byte"
    else
        bad "a real default install preserves an existing allowlist byte for byte"
    fi
    if ! find "$T/ws0" -maxdepth 1 -name '.graphifyignore.install.*' -print -quit | grep -q .; then
        ok "a preserving install leaves no temp file behind"
    else
        bad "a preserving install leaves no temp file behind"
    fi

    # A supplied template is the explicit opt-in to replace an existing file.
    sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws0" \
        --template "$HERE/../workspace.graphifyignore.example" --dry-run > "$T/install0.log" 2>&1
    if grep -qx -- '-!hand-added/' "$T/install0.log"; then
        ok "an explicit template dry run shows replacement of hand edits"
    else
        bad "an explicit template dry run shows replacement of hand edits"
    fi
    if ! find "$T/ws0" -maxdepth 1 -name '.graphifyignore.install.*' -print -quit | grep -q .; then
        ok "an explicit-template dry run leaves no temp file behind"
    else
        bad "an explicit-template dry run leaves no temp file behind"
    fi

    # An unanchored */ denies every folder at every depth, so an install over
    # a live file that still has it must show, and make, the change to /*/ when
    # replacement is explicitly requested.
    sed 's#^/\*/$#*/#' "$HERE/../workspace.graphifyignore.example" > "$T/ws0/.graphifyignore"
    sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws0" \
        --template "$HERE/../workspace.graphifyignore.example" --dry-run > "$T/install0.log" 2>&1
    if grep -qx -- '-\*/' "$T/install0.log" && grep -qx -- '+/\*/' "$T/install0.log"; then
        ok "an install dry run shows the deny rule becoming /*/"
    else
        bad "an install dry run shows the deny rule becoming /*/"
    fi
    sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws0" \
        --template "$HERE/../workspace.graphifyignore.example" > "$T/install0.log" 2>&1
    if grep -qx '/\*/' "$T/ws0/.graphifyignore" && ! grep -qx '\*/' "$T/ws0/.graphifyignore"; then
        ok "an explicit-template install writes the anchored deny rule"
    else
        bad "an explicit-template install writes the anchored deny rule"
    fi

    mkdir -p "$T/dry-run-parent"
    NOT_CREATED=$T/dry-run-parent/ws-not-created
    if sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$NOT_CREATED" \
        --dry-run > "$T/install-dry-missing.log" 2>&1 &&
       [ ! -e "$NOT_CREATED" ] &&
       grep -q "dry run:" "$T/install-dry-missing.log"; then
        ok "a dry run handles a scan root that does not exist"
    else
        bad "a dry run handles a scan root that does not exist"
        cat "$T/install-dry-missing.log"
    fi

    mkdir -p "$T/ws-missing"
    sh "$HERE/../install.sh" --bin "$SRC_BIN" --scan-root "$T/ws-missing" > "$T/install-missing.log" 2>&1
    if grep -qx '!app-a/' "$T/ws-missing/.graphifyignore" &&
       grep -q "BEGIN managed worktrees" "$T/ws-missing/.graphifyignore" &&
       grep -q "review and replace the placeholder repo names" "$T/install-missing.log"; then
        ok "install initializes a missing allowlist from the example"
    else
        bad "install initializes a missing allowlist from the example"
    fi
fi

# pwd -P reports a folder under an MSYS mount (Temp is /tmp) by whichever
# spelling it was entered with, so the scan-root check must compare native
# paths or every hook under such a root silently does nothing.
if command -v cygpath >/dev/null 2>&1; then
    if ( . "$SRC_BIN/graphify-hook-lib.sh"
         _n=$(cygpath -m /tmp)
         graphify_same_dir "$_n" "$(graphify_bash_path "$_n")" ); then
        ok "a folder under an MSYS mount matches its /c/ spelling"
    else
        bad "a folder under an MSYS mount matches its /c/ spelling"
    fi
fi

# Python discovery must honor an explicit override and otherwise use the
# interpreter installed beside the graphify launcher.
FAKE_PY=$T/fake-python
cat > "$FAKE_PY" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$FAKE_PY"
if ( . "$SRC_BIN/graphify-hook-lib.sh"
     GRAPHIFY_PYTHON="$FAKE_PY"
     [ "$(graphify_detect_python)" = "$FAKE_PY" ] ); then
    ok "GRAPHIFY_PYTHON overrides Python discovery"
else
    bad "GRAPHIFY_PYTHON overrides Python discovery"
fi
mkdir -p "$T/fake-graphify-bin"
cp "$FAKE_PY" "$T/fake-graphify-bin/python.exe"
cat > "$T/fake-graphify-bin/graphify" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$T/fake-graphify-bin/graphify"
FAKE_GRAPHIFY_PATH=$T/fake-graphify-bin
if command -v cygpath >/dev/null 2>&1; then
    FAKE_GRAPHIFY_PATH=$(cygpath -u "$FAKE_GRAPHIFY_PATH")
fi
if ( . "$SRC_BIN/graphify-hook-lib.sh"
     unset GRAPHIFY_PYTHON
     PATH="$FAKE_GRAPHIFY_PATH:$PATH"
     [ "$(graphify_detect_python)" = "$FAKE_GRAPHIFY_PATH/python.exe" ] ); then
    ok "Python discovery checks beside the graphify CLI"
else
    bad "Python discovery checks beside the graphify CLI"
fi

echo "Part 1: which paths each event indexes"

BIN=$T/bin1
mkdir -p "$BIN"
cp -R "$SRC_BIN/." "$BIN/"
cat >> "$BIN/graphify-hook-lib.sh" <<'EOF'

# --- test stub: record the launch instead of rebuilding ---
graphify_launch_rebuild() {
    echo "LAUNCH" >> "$GRAPHIFY_TEST_RECORD"
    printf '%s\n' "$1" | sed '/^$/d; s/^/ /' >> "$GRAPHIFY_TEST_RECORD"
}
EOF
write_config "$BIN/githooks"
export GRAPHIFY_HOOK_BIN="$BIN"

# A repository hook that predates core.hooksPath remains active.
LEGACY_REPO=$T/legacy-repo
g init -q "$LEGACY_REPO"
cat > "$LEGACY_REPO/.git/hooks/pre-commit" <<'EOF'
#!/bin/sh
echo LEGACY_PRE_COMMIT >> "$GRAPHIFY_TEST_RECORD"
EOF
chmod +x "$LEGACY_REPO/.git/hooks/pre-commit"
: > "$REC"
commit_file "$LEGACY_REPO" README.md
expect "the dispatcher runs an existing .git/hooks/pre-commit" "LEGACY_PRE_COMMIT"

# ...but not an old copied graphify workspace hook, which would launch a
# second, uncapped rebuild with the library beside it.
cat > "$LEGACY_REPO/.git/hooks/pre-commit" <<'EOF'
#!/bin/sh
# graphify-workspace-hook-start
echo OLD_GRAPHIFY_HOOK >> "$GRAPHIFY_TEST_RECORD"
# graphify-workspace-hook-end
EOF
: > "$REC"
echo more >> "$LEGACY_REPO/README.md"
g -C "$LEGACY_REPO" commit -q -am "touch"
expect "the dispatcher skips an old copied graphify workspace hook" ""

# A hook that also runs the user's own commands keeps running.
cat > "$LEGACY_REPO/.git/hooks/pre-commit" <<'EOF'
#!/bin/sh
echo USER_PRE_COMMIT >> "$GRAPHIFY_TEST_RECORD"
# graphify-workspace-hook-start
echo OLD_GRAPHIFY_HOOK >> "$GRAPHIFY_TEST_RECORD"
# graphify-workspace-hook-end
EOF
: > "$REC"
echo again >> "$LEGACY_REPO/README.md"
g -C "$LEGACY_REPO" commit -q -am "touch again"
expect "the dispatcher still runs a hook that mixes in the user's own commands" "USER_PRE_COMMIT
OLD_GRAPHIFY_HOOK"

WS=$T/ws1
export GRAPHIFY_SCAN_ROOT_OVERRIDE="$WS"
mkdir -p "$WS/graphify-out"
echo '{}' > "$WS/graphify-out/graph.json"
cat > "$WS/.graphifyignore" <<'EOF'
/*/
!alpha/
!other-allowlisted/
# --- BEGIN managed worktrees (regenerated; do not hand-edit) ---
!alpha-listed/
# --- END managed worktrees ---
EOF
g init -q "$WS/alpha"
commit_file "$WS/alpha" README.md
g -C "$WS/alpha" worktree add -q -b listed "$WS/alpha-listed"
g -C "$WS/alpha" worktree add -q -b unlisted "$WS/alpha-unlisted"
g -C "$WS/alpha" worktree add -q --detach "$WS/alpha-detached"
mkdir -p "$WS/alpha/.claude/worktrees"
g -C "$WS/alpha" worktree add -q -b nested "$WS/alpha/.claude/worktrees/n"
g init -q "$WS/other"
commit_file "$WS/other" README.md
mkdir -p "$T/elsewhere"
g init -q "$T/elsewhere/alpha"
commit_file "$T/elsewhere/alpha" README.md
: > "$REC"

commit_file "$WS/alpha" src/A.cs
expect "commit in the canonical repo indexes alpha/<path>" "LAUNCH
 alpha/src/A.cs"

commit_file "$WS/alpha-listed" src/B.cs
expect "commit in a listed worktree indexes the worktree's own path" "LAUNCH
 alpha-listed/src/B.cs"

commit_file "$WS/alpha-unlisted" src/C.cs
expect "commit in an unlisted worktree only refreshes the list" "LAUNCH"

commit_file "$WS/alpha-detached" src/D.cs
expect "commit in a detached worktree does nothing" ""

commit_file "$WS/alpha/.claude/worktrees/n" src/E.cs
expect "commit in a worktree nested in the repo does nothing" ""

commit_file "$WS/other" src/F.cs
expect "commit in a repo the allowlist does not include does nothing" ""

commit_file "$T/elsewhere/alpha" src/G.cs
expect "commit in a same-named repo outside the scan root does nothing" ""

g -C "$WS/alpha" worktree add -q -b fresh "$WS/alpha-fresh"
expect "git worktree add refreshes the list" "LAUNCH"

g -C "$WS/alpha" worktree add -q --detach "$WS/alpha-fresh-detached"
expect "git worktree add --detach does nothing" ""

g -C "$WS/alpha-listed" checkout -q -b side
commit_file "$WS/alpha-listed" src/H.cs
: > "$REC"
g -C "$WS/alpha-listed" checkout -q listed
expect "branch switch in a listed worktree indexes the files it moved" "LAUNCH
 alpha-listed/src/H.cs"

g -C "$WS/alpha-listed" merge -q --ff-only side
expect "merge in a listed worktree indexes the merged files" "LAUNCH
 alpha-listed/src/H.cs"

# Activity that changes no files can still make an unlisted worktree its
# repo's most recent one, or put a detached one on a branch.
g -C "$WS/alpha-unlisted" checkout -q -b unlisted-2
expect "a new branch in an unlisted worktree refreshes the list" "LAUNCH"

g -C "$WS/alpha-unlisted" commit -q --allow-empty -m empty
expect "an empty commit in an unlisted worktree refreshes the list" "LAUNCH"

g -C "$WS/alpha-detached" switch -q -c was-detached
expect "a detached worktree put on a branch refreshes the list" "LAUNCH"

g -C "$WS/alpha-listed" checkout -q -b listed-2
expect "a new branch in a listed worktree launches nothing" ""

echo y >> "$WS/alpha/src/A.cs"
g -C "$WS/alpha" commit -q -a --amend --no-edit
expect "amend in the canonical repo indexes it from post-commit and post-rewrite" "LAUNCH
 alpha/src/A.cs
LAUNCH
 alpha/src/A.cs"

commit_file "$WS/alpha" graphify-out/graph.json '{}'
expect "changes under graphify-out/ are never indexed" ""

export GRAPHIFY_SKIP_HOOK=1
commit_file "$WS/alpha" src/I.cs
unset GRAPHIFY_SKIP_HOOK
expect "GRAPHIFY_SKIP_HOOK=1 skips the hook" ""

mv "$WS/graphify-out" "$WS/graphify-out.off"
commit_file "$WS/alpha" src/J.cs
_made=$([ -e "$WS/graphify-out" ] && echo yes)
mv "$WS/graphify-out.off" "$WS/graphify-out"
expect "no graphify-out under the scan root means no graph to update" ""
if [ -z "$_made" ]; then ok "a scan root with no graphify-out gets none"
else bad "a scan root with no graphify-out gets none"; fi

# graphify-out can be a junction that always exists; only the graph counts.
# A first build may be running, so the commit's paths are queued for it.
rm -f "$WS/graphify-out/.pending_changes"
mv "$WS/graphify-out/graph.json" "$WS/graphify-out/graph.json.off"
commit_file "$WS/alpha" src/J2.cs
mv "$WS/graphify-out/graph.json.off" "$WS/graphify-out/graph.json"
expect "a graphify-out with no graph.json means no graph to update" ""
if [ "$(cat "$WS/graphify-out/.pending_changes" 2>/dev/null)" = "alpha/src/J2.cs" ]; then
    ok "with no graph.json the commit's paths are queued for the first build"
else
    bad "with no graph.json the commit's paths are queued for the first build"
fi
rm -f "$WS/graphify-out/.pending_changes"

# A rebase replays several commits: post-commit stays quiet while it runs, and
# post-rewrite names every file the replayed commits touched, in one launch.
g -C "$WS/alpha" checkout -q -b topic
commit_file "$WS/alpha" src/R1.cs
commit_file "$WS/alpha" src/R2.cs
commit_file "$WS/alpha" src/R3.cs
g -C "$WS/alpha" checkout -q main
commit_file "$WS/alpha" src/M.cs
g -C "$WS/alpha" checkout -q topic
: > "$REC"
g -C "$WS/alpha" rebase -q main
expect "a rebase indexes upstream base and replayed files once" "LAUNCH
 alpha/src/M.cs
 alpha/src/R1.cs
 alpha/src/R2.cs
 alpha/src/R3.cs"

# A listed worktree removed and added again on another branch keeps its entry,
# so the list does not change; the graph still holds the old branch's files.
MARKER=$WS/graphify-out/.worktree_list_changed
g -C "$WS/alpha" worktree remove --force "$WS/alpha-listed"
rm -f "$MARKER"
: > "$REC"
g -C "$WS/alpha" worktree add -q -b relisted "$WS/alpha-listed"
expect "re-creating a listed worktree launches a rebuild" "LAUNCH"
if grep -q ' alpha-listed checked out anew$' "$MARKER" 2>/dev/null; then
    ok "re-creating a listed worktree asks for an incremental pass"
else
    bad "re-creating a listed worktree asks for an incremental pass"
fi
rm -f "$MARKER"
g -C "$WS/alpha" worktree add -q -b fresh2 "$WS/alpha-fresh2"
if [ ! -f "$MARKER" ]; then ok "adding an unlisted worktree leaves the incremental request to the list refresh"
else bad "adding an unlisted worktree leaves the incremental request to the list refresh"; fi
: > "$REC"

# ---------------------------------------------------------------------------
echo "Part 2: the launch path, list refresh and rebuild mode"

REAL_PY=${GRAPHIFY_TEST_PYTHON:-}
if [ -z "$REAL_PY" ]; then
    for _c in python "py -3" python3; do
        if $_c -c "import sys" >/dev/null 2>&1; then REAL_PY=$_c; break; fi
    done
fi
if [ -z "$REAL_PY" ]; then
    bad "no working Python for part 2 (set GRAPHIFY_TEST_PYTHON)"
else
    BIN=$T/bin2
    mkdir -p "$BIN" "$T/fakepy/graphify"
    cp -R "$SRC_BIN/." "$BIN/"
    : > "$T/fakepy/graphify/__init__.py"
    cat > "$T/fakepy/graphify/watch.py" <<'EOF'
import os

def _apply_resource_limits():
    pass

def _rebuild_code(watch_path, *, changed_paths=None, incremental=False,
                  follow_symlinks=False, force=False, no_cluster=False,
                  acquire_lock=True, block_on_lock=False):
    if changed_paths is None:
        mode = "incremental" if incremental else "full"
    else:
        mode = "paths " + ",".join(sorted(str(p).replace("\\", "/") for p in changed_paths))
    with open(os.environ["GRAPHIFY_TEST_RECORD"], "a") as fh:
        fh.write(f"REBUILD {mode}\n")
    fail = os.environ.get("GRAPHIFY_TEST_FAIL", "")
    if fail == "raise":
        raise RuntimeError("stub rebuild failed")
    if fail == "memory":
        bytearray(512 * 1024 * 1024)
    return fail != "false"
EOF
    # A python that imports the stub graphify and notes when the list
    # regenerator has finished, so the test knows a launch has settled.
    cat > "$T/fakepython" <<EOF
#!/bin/sh
PYTHONPATH="$T/fakepy" $REAL_PY "\$@"
rc=\$?
case "\$*" in *graphify-worktree-list.py*)
    echo "REGEN rc=\$rc" >> "\$GRAPHIFY_TEST_RECORD"
    # Lets a test start a pause after the launch check, before the lock.
    [ -z "\${GRAPHIFY_TEST_PAUSE_AT_REGEN:-}" ] || : > "\$GRAPHIFY_TEST_PAUSE_AT_REGEN" ;;
esac
exit \$rc
EOF
    chmod +x "$T/fakepython"
    cat >> "$BIN/graphify-hook-lib.sh" <<EOF

# --- test stub: use the recording python ---
graphify_detect_python() { echo "$T/fakepython"; }
EOF
    # Hooks stay off in part 2; the launches below are made directly.
    write_config "$T/nohooks"
    export GRAPHIFY_HOOK_LIB="$BIN/graphify-hook-lib.sh"

    # launch_and_wait <expected record> <changed>: launch, then wait for the
    # detached rebuild to write the expected record (or time out).
    launch_and_wait() {
        (. "$GRAPHIFY_HOOK_LIB" && graphify_launch_rebuild "$2" "$(graphify_resolve_scan_root)")
        _i=0
        while [ "$_i" -lt 120 ]; do
            [ "$(cat "$REC")" = "$1" ] && [ ! -d "$WS/graphify-out/.rebuild.lock.d" ] && break
            sleep 0.5
            _i=$((_i + 1))
        done
        sleep 3
    }

    # part2 <workspace> <suffix for the check names>
    part2() {
        WS=$1
        export GRAPHIFY_SCAN_ROOT_OVERRIDE="$WS"
        mkdir -p "$WS/graphify-out"
        echo '{}' > "$WS/graphify-out/graph.json"
        cat > "$WS/.graphifyignore" <<'EOF'
/*/
!beta/
# --- BEGIN managed worktrees (regenerated; do not hand-edit) ---
# --- END managed worktrees ---
EOF
        g init -q "$WS/beta"
        commit_file "$WS/beta" README.md
        g -C "$WS/beta" worktree add -q -b work "$WS/beta-work"
        MARKER=$WS/graphify-out/.worktree_list_changed
        : > "$REC"

        launch_and_wait "REGEN rc=0
REBUILD incremental" ""
        expect "a new worktree enters the list and gets an incremental rebuild$2" "REGEN rc=0
REBUILD incremental"
        if grep -qx '!beta-work/' "$WS/.graphifyignore"; then ok "the managed block lists beta-work$2"
        else bad "the managed block lists beta-work$2"; fi
        if [ ! -f "$MARKER" ]; then ok "the rebuild cleared the list-change marker$2"
        else bad "the rebuild cleared the list-change marker$2"; fi

        launch_and_wait "REGEN rc=0" ""
        expect "an unchanged list with nothing to index does not rebuild$2" "REGEN rc=0"

        launch_and_wait "REGEN rc=0
REBUILD paths beta-work/src/K.cs" "beta-work/src/K.cs"
        expect "changed paths with an unchanged list rebuild just those paths$2" "REGEN rc=0
REBUILD paths beta-work/src/K.cs"

        # The script guards too, for a launch that skipped the hooks' check.
        LOG=$HOME/.cache/graphify-workspace-rebuild.log
        _before=$(grep -c "no graph at" "$LOG")
        rm -f "$WS/graphify-out/.pending_changes"
        mv "$WS/graphify-out/graph.json" "$WS/graphify-out/graph.json.off"
        launch_and_wait "REGEN rc=0" "beta-work/src/K2.cs"
        _i=0
        while ! grep -q "K2.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null && [ "$_i" -lt 20 ]; do
            sleep 0.5; _i=$((_i + 1))
        done
        mv "$WS/graphify-out/graph.json.off" "$WS/graphify-out/graph.json"
        expect "with no graph.json the rebuild leaves the first build to a manual run$2" "REGEN rc=0"
        if [ "$(grep -c "no graph at" "$LOG")" -gt "$_before" ]; then ok "the log says the graph is missing$2"
        else bad "the log says the graph is missing$2"; fi
        if grep -q "K2.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null; then
            ok "the rebuild queues the paths for the first build$2"
        else
            bad "the rebuild queues the paths for the first build$2"
        fi
        rm -f "$WS/graphify-out/.pending_changes"

        # graphify drains the queue before it rebuilds, so a failed path
        # rebuild has used up its paths; the next launch must redo them.
        for _how in false raise; do
            export GRAPHIFY_TEST_FAIL=$_how
            launch_and_wait "REGEN rc=0
REBUILD paths beta-work/src/M.cs" "beta-work/src/M.cs"
            unset GRAPHIFY_TEST_FAIL
            expect "the path rebuild ran and failed ($_how)$2" "REGEN rc=0
REBUILD paths beta-work/src/M.cs"
            if [ -f "$MARKER" ] && grep -q "M.cs" "$WS/graphify-out/.pending_changes"; then
                ok "a failed path rebuild ($_how) keeps its paths and asks for an incremental pass$2"
            else
                bad "a failed path rebuild ($_how) keeps its paths and asks for an incremental pass$2"
            fi
            rm -f "$WS/graphify-out/.pending_changes"
            launch_and_wait "REGEN rc=0
REBUILD incremental" ""
            expect "the next launch, even with no paths, redoes it ($_how)$2" "REGEN rc=0
REBUILD incremental"
            if [ ! -f "$MARKER" ]; then ok "the retry cleared the marker ($_how)$2"
            else bad "the retry cleared the marker ($_how)$2"; fi
        done

        # A change set too large for the environment of a new process is
        # queued, and the launch asks for an incremental pass instead.
        export GRAPHIFY_CHANGED_MAX_BYTES=30
        launch_and_wait "REGEN rc=0
REBUILD incremental" "beta-work/src/N1.cs
beta-work/src/N2.cs"
        unset GRAPHIFY_CHANGED_MAX_BYTES
        expect "a change set over the size limit becomes an incremental pass$2" "REGEN rc=0
REBUILD incremental"
        if [ "$(grep -c "N[12].cs" "$WS/graphify-out/.pending_changes" 2>/dev/null)" = 2 ]; then
            ok "the oversized change set is queued$2"
        else
            bad "the oversized change set is queued$2"
        fi
        rm -f "$WS/graphify-out/.pending_changes"

        g -C "$WS/beta" worktree remove --force "$WS/beta-work"
        launch_and_wait "REGEN rc=0
REBUILD incremental" "beta/src/L.cs"
        expect "a removed worktree leaves the list through an incremental rebuild$2" "REGEN rc=0
REBUILD incremental"
        if grep -q '^!beta-work/' "$WS/.graphifyignore"; then bad "the managed block dropped beta-work$2"
        else ok "the managed block dropped beta-work$2"; fi

        export GRAPHIFY_REBUILD_MODE=full
        launch_and_wait "REGEN rc=0
REBUILD full" ""
        unset GRAPHIFY_REBUILD_MODE
        expect "GRAPHIFY_REBUILD_MODE=full runs a full rebuild through the same path$2" "REGEN rc=0
REBUILD full"

        export GRAPHIFY_PAUSE_FILE="$T/paused"
        : > "$GRAPHIFY_PAUSE_FILE"
        rm -f "$WS/graphify-out/.pending_changes"
        (. "$GRAPHIFY_HOOK_LIB" && graphify_launch_rebuild "beta/src/P.cs" "$(graphify_resolve_scan_root)")
        sleep 2
        expect "a pause file stops the launch$2" ""
        if grep -q "P.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null; then
            ok "a paused launch queues its change set$2"
        else
            bad "a paused launch queues its change set$2"
        fi
        rm -f "$GRAPHIFY_PAUSE_FILE" "$WS/graphify-out/.pending_changes"

        # A pause that starts after the launch check (here, during the list
        # refresh) still stops the rebuild once the lock is held.
        export GRAPHIFY_TEST_PAUSE_AT_REGEN="$GRAPHIFY_PAUSE_FILE"
        launch_and_wait "REGEN rc=0" "beta/src/W.cs"
        unset GRAPHIFY_TEST_PAUSE_AT_REGEN
        expect "a pause that starts while a launch waits stops its rebuild$2" "REGEN rc=0"
        # The record matches as soon as the list refresh is done, which can be
        # before the detached shell takes the lock and queues the paths.
        _i=0
        while ! grep -q "W.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null && [ "$_i" -lt 60 ]; do
            sleep 0.5; _i=$((_i + 1))
        done
        if grep -q "W.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null; then
            ok "that launch queues its change set instead$2"
        else
            bad "that launch queues its change set instead$2"
        fi
        rm -f "$GRAPHIFY_PAUSE_FILE" "$WS/graphify-out/.pending_changes"

        : > "$GRAPHIFY_PAUSE_FILE"
        if (. "$GRAPHIFY_HOOK_LIB" && GRAPHIFY_REBUILD_MODE=full graphify_launch_rebuild "" "$(graphify_resolve_scan_root)") 2> "$T/paused.err"; then
            bad "a manual rebuild while paused fails$2"
        elif grep -q "rebuilds are paused" "$T/paused.err"; then
            ok "a manual rebuild while paused fails$2"
        else
            bad "a manual rebuild while paused fails$2"
        fi
        rm -f "$GRAPHIFY_PAUSE_FILE"

        # after <status> <log text>: run the end-of-rebuild step on its own.
        after() {
            rm -f "$GRAPHIFY_PAUSE_FILE" "$MARKER" "$WS/graphify-out/.pending_changes"
            printf 'warning: skipped old.cs (MemoryError: )\n%s\n' "$2" > "$T/after.log"
            (. "$GRAPHIFY_HOOK_LIB" && graphify_after_rebuild "$1" "$WS" "beta/src/Z.cs" "$GRAPHIFY_PAUSE_FILE" "$T/after.log" 1) > "$T/after.out" 2>&1
            _state=""
            grep -q "Z.cs" "$WS/graphify-out/.pending_changes" 2>/dev/null && _state="queued "
            [ ! -f "$MARKER" ] || _state="${_state}retry "
            [ ! -f "$GRAPHIFY_PAUSE_FILE" ] || _state="${_state}paused"
        }
        check_after() {
            after "$1" "$2"
            if [ "$_state" = "$3" ]; then ok "$4"; else bad "$4 (got: $_state)"; fi
        }
        check_after 0 "fine" "" "a clean rebuild leaves nothing behind$2"
        check_after 0 "  warning: skipped a.cs (MemoryError: )" "retry paused" "files skipped for memory pause and ask for a retry$2"
        check_after 124 "" "queued retry " "a timed-out rebuild keeps its changes without pausing$2"
        check_after 75 "" "queued retry paused" "a rebuild that hit the cap keeps its changes and pauses$2"
        check_after 139 "" "queued retry paused" "a crashed rebuild keeps its changes and pauses$2"
        rm -f "$GRAPHIFY_PAUSE_FILE" "$MARKER" "$WS/graphify-out/.pending_changes"

        # Only a Job Object can make the stub fail at the cap.
        case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*)
            export GRAPHIFY_JOB_MEMORY_MB=128 GRAPHIFY_TEST_FAIL=memory
            launch_and_wait "REGEN rc=0
REBUILD paths beta/src/Q.cs" "beta/src/Q.cs"
            unset GRAPHIFY_JOB_MEMORY_MB GRAPHIFY_TEST_FAIL
            take_record > /dev/null
            if [ -f "$GRAPHIFY_PAUSE_FILE" ]; then
                ok "a rebuild that fails at the memory cap pauses rebuilds$2"
            else
                bad "a rebuild that fails at the memory cap pauses rebuilds$2"
            fi
            rm -f "$GRAPHIFY_PAUSE_FILE" "$WS/graphify-out/.pending_changes" \
                "$WS/graphify-out/.pending_incremental" "$MARKER"

            if command -v yq >/dev/null 2>&1; then
                mkdir -p "$HOME/ai"
                printf 'graphify:\n  job_memory_mb: 4321\n' > "$HOME/ai/local.yaml"
                launch_and_wait "REGEN rc=0
REBUILD paths beta/src/R.cs" "beta/src/R.cs"
                take_record > /dev/null
                if grep -q "caps: memory 4321 MB" "$HOME/.cache/graphify-workspace-rebuild.log"; then
                    ok "the memory cap falls back to graphify.job_memory_mb in local.yaml$2"
                else
                    bad "the memory cap falls back to graphify.job_memory_mb in local.yaml$2"
                fi
                rm -f "$HOME/ai/local.yaml"
            fi
            ;;
        esac
        unset GRAPHIFY_PAUSE_FILE
    }

    # The hard CPU cap plus below-normal priority can starve these timed waits
    # on a busy machine; test_graphify_job.py covers the caps themselves.
    export GRAPHIFY_JOB_CPU_PERCENT=0

    part2 "$T/ws2" ""
    if grep -q "graphify-workspace" "$HOME/.cache/graphify-workspace-rebuild.log" 2>/dev/null; then
        ok "rebuild output went to the scratch log"
    else
        bad "rebuild output went to the scratch log"
    fi
    if grep -q "\[graphify-job\]" "$HOME/.cache/graphify-workspace-rebuild.log" 2>/dev/null; then
        ok "rebuilds ran through graphify-job.py"
    else
        bad "rebuilds ran through graphify-job.py"
    fi

    # Some callers (agent shells among them) switch off MSYS's own conversion
    # of /c/... paths for native programs; the launch must not depend on it.
    export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'
    part2 "$T/ws2-noconv" " (MSYS path conversion off)"
    unset MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL
fi

# ---------------------------------------------------------------------------
echo "Part 3: the rebuild lock"

WS3=$T/ws3
L=$WS3/graphify-out/.rebuild.lock.d
REC3=$T/record3
mkdir -p "$WS3/graphify-out"
# A process that stays alive (another contender's lock) and one that is gone
# (the owner of a stale lock).
sleep 600 &
LIVE=$!
trap 'kill "$LIVE" 2>/dev/null; rm -rf "$T"' EXIT
sh -c 'exit 0' &
DEAD=$!
wait "$DEAD"

# One contender is one sh process, so it has its own $$. LOCK_TEST_STAGE names
# the _gwl_test_points at which a second contender acts, once each: it replaces
# the lock with a fresh one owned by LIVE, at "acquired" claims the directory
# the first contender has just made, and at "restore" makes the lock directory
# again without claiming it yet.
#
# LOCK_TEST_FAIL_STAMP=1 makes every ts write fail, LOCK_TEST_FAIL_CLAIM=1 the
# first pid claim, and LOCK_TEST_FAIL_MV=<n> the first <n> renames of the lock
# directory, as when a scanner holds a file.
cat > "$T/contender.sh" <<'EOF'
. "$LOCK_TEST_LIB"
_gwl_test_point() {
    case " ${LOCK_TEST_STAGE:-} " in *" $1 "*) ;; *) return 0 ;; esac
    mkdir "$LOCK_TEST_ONCE.$1" 2>/dev/null || return 0
    case $1 in
        acquired) echo "$LOCK_TEST_LIVE" > "$_gwl_lock/pid" ;;
        restore)
            mkdir "$_gwl_lock"
            date +%s > "$_gwl_lock/ts"
            ;;
        *)
            rm -rf "$_gwl_lock"
            mkdir "$_gwl_lock"
            date +%s > "$_gwl_lock/ts"
            echo "$LOCK_TEST_LIVE" > "$_gwl_lock/pid"
            ;;
    esac
}
if [ -n "${LOCK_TEST_FAIL_STAMP:-}" ]; then
    _gwl_stamp_ts() { return 1; }
fi
if [ -n "${LOCK_TEST_FAIL_MV:-}" ]; then
    _mv_fails=0
    mv() {
        if [ "$1" = "$_gwl_lock" ] && [ "$_mv_fails" -lt "$LOCK_TEST_FAIL_MV" ]; then
            _mv_fails=$((_mv_fails + 1))
            return 1
        fi
        command mv "$@"
    }
fi
if [ -n "${LOCK_TEST_FAIL_CLAIM:-}" ]; then
    _real_claim=0
    _gwl_claim_pid() {
        [ "$_real_claim" = 1 ] || { _real_claim=1; return 1; }
        ( set -C; echo "$_gwl_self" > "$_gwl_lock/pid" ) 2>/dev/null
    }
fi
critical() {
    ( set -C; : > "$LOCK_TEST_WS/active" ) 2>/dev/null || echo OVERLAP >> "$LOCK_TEST_REC"
    sleep "${LOCK_TEST_HOLD:-0}"
    rm -f "$LOCK_TEST_WS/active"
    echo RAN >> "$LOCK_TEST_REC"
}
graphify_with_lock "$LOCK_TEST_WS" critical
EOF
export LOCK_TEST_LIB="$SRC_BIN/graphify-hook-lib.sh" LOCK_TEST_WS="$WS3" LOCK_TEST_REC="$REC3"
export LOCK_TEST_LIVE="$LIVE" LOCK_TEST_ONCE="$T/once" GRAPHIFY_LOCK_HEARTBEAT=0

stale_lock() {
    rm -rf "$L"
    mkdir -p "$L"
    date +%s > "$L/ts"
    echo "$DEAD" > "$L/pid"
}
# contend <stage>: one contender, waiting at most 2 s
contend() {
    rm -rf "$T"/once.*
    : > "$REC3"
    LOCK_TEST_STAGE=$1 GRAPHIFY_LOCK_WAIT=2 sh "$T/contender.sh" > "$T/contender.log" 2>&1
}
# lock_state: what is left behind, as one line
lock_state() {
    _p=$(cat "$L/pid" 2>/dev/null)
    _g=$(ls -d "$L".stale.* 2>/dev/null | wc -l | tr -d ' ')
    if [ -d "$L" ]; then _d="lock pid=${_p:-none}"; else _d="no lock"; fi
    [ "$_p" = "$LIVE" ] && _d="lock pid=LIVE"
    echo "$(tr '\n' ' ' < "$REC3")| $_d | graves=$_g"
}
# check <description> <expected lock_state>
check() {
    _got=$(lock_state)
    if [ "$_got" = "$2" ]; then ok "$1"; else
        bad "$1"
        printf '       expected: %s\n       got:      %s\n' "$2" "$_got"
        sed 's/^/       log: /' "$T/contender.log"
    fi
}

stale_lock
contend ""
check "a stale lock is taken over and released" "RAN | no lock | graves=0"

stale_lock
contend stale
check "a lock another contender took over after the stale verdict is left alone" "| lock pid=LIVE | graves=0"

stale_lock
contend takeover
check "a live lock caught by the takeover rename is put back" "| lock pid=LIVE | graves=0"
grep -q "gave pid=$LIVE its lock back" "$T/contender.log" && ok "the put-back is logged" || bad "the put-back is logged"

# The name can be taken again between the put-back's test and its rename, and
# the rename then lands inside the newcomer's directory.
stale_lock
contend "takeover restore"
check "a put-back that lands inside a newcomer's lock leaves the newcomer alone" "| lock pid=none | graves=0"
grep -q "WARNING: renamed the live rebuild lock of pid=$LIVE" "$T/contender.log" &&
    ok "the failed put-back is logged as a warning" || bad "the failed put-back is logged as a warning"
if ls -A "$L" | grep -q stale; then bad "no copy of the old lock is left inside the new one"
else ok "no copy of the old lock is left inside the new one"; fi

rm -rf "$L"
contend acquired
check "a directory another contender claimed first is not ours" "| lock pid=LIVE | graves=0"

rm -rf "$L"
contend release
check "release leaves a lock that changed hands alone" "RAN | lock pid=LIVE | graves=0"

# The pid claim decides ownership; a ts that cannot be written must not leave
# a lock behind that blocks rebuilds until the TTL.
rm -rf "$L"
export LOCK_TEST_FAIL_STAMP=1; contend ""; unset LOCK_TEST_FAIL_STAMP
check "a failed ts write still takes and releases the lock" "RAN | no lock | graves=0"

rm -rf "$L"
export LOCK_TEST_FAIL_CLAIM=1; contend ""; unset LOCK_TEST_FAIL_CLAIM
check "a directory left with no pid by a failed claim is cleared and retaken" "RAN | no lock | graves=0"
grep -q "lost the rebuild lock while taking it" "$T/contender.log" &&
    ok "the failed claim is logged" || bad "the failed claim is logged"

rm -rf "$L"
export LOCK_TEST_FAIL_MV=2; contend ""; unset LOCK_TEST_FAIL_MV
check "a release rename refused twice is retried" "RAN | no lock | graves=0"

# A lock its owner could not release still names that owner's pid, so it is
# taken over as soon as the owner has exited.
rm -rf "$L"
export LOCK_TEST_FAIL_MV=9; contend ""; unset LOCK_TEST_FAIL_MV
grep -q "could not release the rebuild lock" "$T/contender.log" &&
    ok "a release that keeps failing is logged" || bad "a release that keeps failing is logged"
contend ""
check "the next contender takes over a lock its exited owner could not release" "RAN | no lock | graves=0"

# Several real contenders against one stale lock, each holding it for a
# second: the critical sections must never overlap, and none may be dropped.
stale_lock
rm -rf "$T"/once.*
: > "$REC3"
_pids=""
for _n in 1 2 3 4 5; do
    LOCK_TEST_HOLD=1 GRAPHIFY_LOCK_WAIT=60 sh "$T/contender.sh" > "$T/contender.$_n.log" 2>&1 &
    _pids="$_pids $!"
done
for _p in $_pids; do wait "$_p"; done
cat "$T"/contender.*.log > "$T/contender.log"
check "five contenders on a stale lock run one at a time" "RAN RAN RAN RAN RAN | no lock | graves=0"

# A launch with no paths, made only for a pending incremental request, must not
# poll a busy lock for minutes: it leaves .pending_incremental for the rebuild
# that holds the lock, and returns.
if [ -n "${REAL_PY:-}" ]; then
    WS=$T/ws2
    export GRAPHIFY_SCAN_ROOT_OVERRIDE="$WS"
    _out=$WS/graphify-out
    rm -rf "$_out/.rebuild.lock.d" "$_out/.pending_incremental"
    mkdir "$_out/.rebuild.lock.d"
    date +%s > "$_out/.rebuild.lock.d/ts"
    echo "$LIVE" > "$_out/.rebuild.lock.d/pid"
    echo "1-1 requested by the test" > "$_out/.worktree_list_changed"
    : > "$REC"
    (. "$GRAPHIFY_HOOK_LIB" && graphify_launch_rebuild "" "$(graphify_resolve_scan_root)")
    _i=0
    while [ ! -f "$_out/.pending_incremental" ] && [ "$_i" -lt 60 ]; do
        sleep 0.5
        _i=$((_i + 1))
    done
    if [ -f "$_out/.pending_incremental" ]; then
        ok "a list-only launch facing a busy lock queues the incremental pass at once"
    else
        bad "a list-only launch facing a busy lock queues the incremental pass at once"
    fi
    if [ -f "$_out/.worktree_list_changed" ]; then ok "the queued request keeps its marker"
    else bad "the queued request keeps its marker"; fi
    rm -rf "$_out/.rebuild.lock.d" "$_out/.pending_incremental" "$_out/.worktree_list_changed"
fi

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
