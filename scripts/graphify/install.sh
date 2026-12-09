#!/bin/sh
# Install the graphify workspace hooks from this directory.
#
# Usage: sh install.sh [--dry-run] [--bin DIR] [--scan-root DIR]
#                      [--template PATH] [--no-ignore]
#
#   --bin DIR        install the scripts here (default ~/.local/bin); the
#                    dispatcher goes to DIR/githooks, which a repo's
#                    core.hooksPath (local or global) must name to run them
#   --scan-root DIR  workspace whose .graphifyignore is initialized
#   --template PATH  initialize or explicitly replace the workspace allowlist
#                    with this template (default: workspace.graphifyignore.example)
#   --no-ignore      skip all .graphifyignore handling
#   --dry-run        show what would change and change nothing
#
# 1. Copies bin/* to DIR, and bin/githooks/graphify-hook-dispatch.source to
#    DIR/githooks under the name of every Git event it serves.
# 2. Leaves an existing <scan_root>/.graphifyignore untouched by default. If
#    it is missing, or --template is passed explicitly, the installer renders
#    the selected template and regenerates the managed worktree block.
#
# Every file it replaces is first copied to
# ~/.cache/graphify-install-backup/<time>/. Files are copied, not linked:
# Windows symlinks need admin rights or Developer Mode.

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
EVENTS="post-checkout post-commit post-merge post-rewrite pre-commit"

DEST="$HOME/.local/bin"
SCAN_ROOT=""
TEMPLATE="$HERE/workspace.graphifyignore.example"
TEMPLATE_EXPLICIT=0
DRY=0
IGNORE=1
while [ $# -gt 0 ]; do
    case "$1" in
        --bin) DEST=$2; shift 2 ;;
        --scan-root) SCAN_ROOT=$2; shift 2 ;;
        --template) TEMPLATE=$2; TEMPLATE_EXPLICIT=1; shift 2 ;;
        --no-ignore) IGNORE=0; shift ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "install.sh: unknown option $1" >&2; exit 2 ;;
    esac
done

BACKUP="$HOME/.cache/graphify-install-backup/$(date +%Y%m%d-%H%M%S)"
CHANGED=0

# Paths handed to a native (Windows) Python must not be MSYS-only paths.
native() {
    if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi
}

# install_file <src> <dest-relative-to-DEST>
install_file() {
    _dst="$DEST/$2"
    if [ -f "$_dst" ] && cmp -s "$1" "$_dst"; then
        return 0
    fi
    CHANGED=$((CHANGED + 1))
    if [ -f "$_dst" ]; then echo "  update  $_dst"; else echo "  add     $_dst"; fi
    [ "$DRY" = 1 ] && return 0
    if [ -f "$_dst" ]; then
        mkdir -p "$(dirname "$BACKUP/bin/$2")"
        cp -p "$_dst" "$BACKUP/bin/$2"
    fi
    mkdir -p "$(dirname "$_dst")"
    # Copy beside the target, then rename over it, so a hook that fires
    # during the install never reads a half-written script.
    cp "$1" "$_dst.install.$$"
    chmod +x "$_dst.install.$$"
    mv -f "$_dst.install.$$" "$_dst"
}

echo "graphify hooks -> $DEST"
# The library first and the dispatcher last: a hook that fires part-way
# through then runs old hooks against the new library, which at worst skips
# one rebuild, rather than new hooks against an old library.
install_file "$HERE/bin/graphify-hook-lib.sh" graphify-hook-lib.sh
for _f in "$HERE"/bin/*; do
    [ -f "$_f" ] || continue
    _n=$(basename "$_f")
    [ "$_n" = graphify-hook-lib.sh ] && continue
    install_file "$_f" "$_n"
done
install_file "$HERE/bin/githooks/graphify-hook-dispatch.source" githooks/graphify-hook-dispatch.source
for _e in $EVENTS; do
    install_file "$HERE/bin/githooks/graphify-hook-dispatch.source" "githooks/$_e"
done

echo "  repos run these hooks when their core.hooksPath (local or global) is $(native "$DEST/githooks")"
_hp=$(git config --global --get core.hooksPath 2>/dev/null || true)
if [ -n "$_hp" ] && [ "$(cd "$_hp" 2>/dev/null && pwd -P)" != "$(cd "$DEST/githooks" 2>/dev/null && pwd -P)" ]; then
    echo "  note: the global core.hooksPath is $_hp, so repos without their own setting run that instead"
fi

if [ "$IGNORE" = 0 ]; then
    echo "workspace allowlist -> skipped (--no-ignore)"
else
    # shellcheck source=bin/graphify-hook-lib.sh
    . "$HERE/bin/graphify-hook-lib.sh"
    if [ -z "$SCAN_ROOT" ]; then
        SCAN_ROOT=$(graphify_resolve_scan_root) || {
            echo "install.sh: scan_root is not configured; pass --scan-root or configure graphify.scan_root in ~/ai/local.yaml" >&2
            exit 1
        }
    fi
    LIVE="$SCAN_ROOT/.graphifyignore"
    echo "workspace allowlist -> $LIVE"

    if [ -f "$LIVE" ] && [ "$TEMPLATE_EXPLICIT" = 0 ]; then
        echo "  note: existing $LIVE was left untouched"
        echo "        pass --template PATH to initialize or replace it explicitly"
    else
        if [ ! -f "$TEMPLATE" ]; then
            echo "install.sh: template does not exist: $TEMPLATE" >&2
            exit 1
        fi

        # PY is one word, so a path with spaces stays whole; the launcher's
        # version flag, when py is the one found, goes in PY_ARG.
        PY=$(graphify_detect_python 2>/dev/null) || PY=""
        PY_ARG=""
        if [ -z "$PY" ]; then
            if python -c "import sys" >/dev/null 2>&1; then PY=python
            elif py -3 -c "import sys" >/dev/null 2>&1; then PY=py; PY_ARG=-3
            elif python3 -c "import sys" >/dev/null 2>&1; then PY=python3
            fi
        fi
        run_py() {
            if [ -n "$PY_ARG" ]; then "$PY" "$PY_ARG" "$@"; else "$PY" "$@"; fi
        }
        if [ -z "$PY" ]; then
            echo "install.sh: no Python found to render $LIVE" >&2
            exit 1
        fi

        REGEN=$(native "$HERE/bin/graphify-worktree-list.py")
        TEMPLATE_NATIVE=$(native "$TEMPLATE")
        ROOT_NATIVE=$(native "$SCAN_ROOT")
        if [ -f "$LIVE" ]; then
            _source=$LIVE
        else
            _source=$TEMPLATE
        fi

        if [ "$DRY" = 1 ]; then
            _out=$(mktemp "./.graphify-allowlist.XXXXXX") ||
                { echo "install.sh: could not create allowlist preview" >&2; exit 1; }
            _preview_dir=""
            _render_root="$SCAN_ROOT"
            if [ ! -d "$SCAN_ROOT" ]; then
                _preview_dir=$(mktemp -d "./.graphify-scan-root.XXXXXX") ||
                    { rm -f "$_out"; echo "install.sh: could not create allowlist preview root" >&2; exit 1; }
                _render_root=$_preview_dir
            fi
            trap 'rm -f "$_out"; [ -z "$_preview_dir" ] || rm -rf "$_preview_dir"' EXIT INT TERM HUP
            run_py -I -X utf8 "$REGEN" --write --quiet \
                --scan-root "$(native "$_render_root")" \
                --ignore-file "$(native "$_source")" \
                --template "$TEMPLATE_NATIVE" \
                --output "$(native "$_out")"
            if [ ! -f "$LIVE" ]; then
                CHANGED=$((CHANGED + 1))
                echo "  add     $LIVE:"
                cat "$_out"
            elif cmp -s "$LIVE" "$_out"; then
                echo "  unchanged"
            else
                CHANGED=$((CHANGED + 1))
                diff -u "$LIVE" "$_out" || true
            fi
            rm -f "$_out"
            [ -z "$_preview_dir" ] || rm -rf "$_preview_dir"
            trap - EXIT INT TERM HUP
        elif [ -f "$LIVE" ]; then
            mkdir -p "$BACKUP"
            cp -p "$LIVE" "$BACKUP/.graphifyignore"
            run_py -I -X utf8 "$REGEN" --write --quiet \
                --scan-root "$ROOT_NATIVE" \
                --ignore-file "$(native "$LIVE")" \
                --template "$TEMPLATE_NATIVE"
            if cmp -s "$BACKUP/.graphifyignore" "$LIVE"; then
                rm -f "$BACKUP/.graphifyignore"
                echo "  unchanged"
            else
                CHANGED=$((CHANGED + 1))
                diff -u "$BACKUP/.graphifyignore" "$LIVE" || true
            fi
        else
            mkdir -p "$SCAN_ROOT"
            _out="$SCAN_ROOT/.graphifyignore.install.$$"
            trap 'rm -f "$_out"' EXIT INT TERM HUP
            run_py -I -X utf8 "$REGEN" --write --quiet \
                --scan-root "$ROOT_NATIVE" \
                --ignore-file "$TEMPLATE_NATIVE" \
                --template "$TEMPLATE_NATIVE" \
                --output "$(native "$_out")"
            mv -f "$_out" "$LIVE"
            trap - EXIT INT TERM HUP
            CHANGED=$((CHANGED + 1))
            echo "  add     $LIVE (review and replace the placeholder repo names)"
        fi
    fi
fi

# This is advisory: installation remains usable with a stock engine, but the
# workspace worktree selection requires both fork features.
check_engine() {
    # shellcheck source=bin/graphify-hook-lib.sh
    . "$HERE/bin/graphify-hook-lib.sh"
    _py=$(graphify_detect_python 2>/dev/null) || _py=""
    if [ -z "$_py" ]; then
        echo "  note: no installed graphify Python was found; engine support was not checked"
        return 0
    fi
    if "$_py" -c \
        'import inspect, graphify.detect as d, graphify.watch as w; assert "incremental" in inspect.signature(w._rebuild_code).parameters; assert hasattr(d, "_explicitly_reincluded")' \
        >/dev/null 2>&1; then
        echo "  engine check: incremental and explicit worktree re-includes are supported"
    else
        echo "  warning: installed graphify lacks incremental or _explicitly_reincluded workspace support"
        echo "           use a wheel built from https://github.com/bobthearsonist/graphify/tree/feat/workspace-0.9.125"
    fi
}
check_engine

rmdir "$BACKUP" 2>/dev/null || true
if [ "$DRY" = 1 ]; then
    echo "dry run: $CHANGED file(s) would change"
elif [ "$CHANGED" -gt 0 ] && [ -d "$BACKUP" ]; then
    echo "$CHANGED file(s) changed; replaced files are in $(native "$BACKUP")"
else
    echo "$CHANGED file(s) changed"
fi
