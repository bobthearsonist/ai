#!/usr/bin/env bash
# Sync external skills and agents from manifest and local collections
set -e

# Enable native symlinks on Windows (Git Bash/MSYS2). Ignored on macOS/Linux.
export MSYS=winsymlinks:nativestrict

# Git hooks export GIT_DIR and friends. Left set, every `git -C <cache>` below
# would act on the repository that ran the hook instead of the cache.
unset $(git rev-parse --local-env-vars)

cd "$(dirname "$0")/.."
CACHE=".external-cache"
MANIFEST="external-skills.yaml"
LOCAL_CONFIG="local.yaml"
mkdir -p "$CACHE"

expand_home() {
    local path="$1"
    printf '%s\n' "${path/#\~/$HOME}"
}

sync_git() {
    local source="$1" branch="$2" path="$3" target="$4"

    local key
    if command -v md5 &>/dev/null; then
        key=$(echo "$source" | md5 -q)
    else
        key=$(echo "$source" | md5sum | cut -d' ' -f1)
    fi

    # Callers run this under `if`, which suspends `set -e`, so each step must
    # return explicitly: a failed fetch must never reach the rm -rf below and
    # delete the last good copy.
    if [ ! -d "$CACHE/$key" ]; then
        git clone --depth=1 --filter=blob:none --sparse --no-checkout "$source" "$CACHE/$key" || return 1
    fi

    git -C "$CACHE/$key" fetch --depth=1 origin "$branch" || return 1
    git -C "$CACHE/$key" sparse-checkout set "$path" || return 1
    git -C "$CACHE/$key" checkout --detach FETCH_HEAD || return 1
    [ -d "$CACHE/$key/$path" ] || return 1

    rm -rf "$target"
    mkdir -p "$(dirname "$target")"
    cp -r "$CACHE/$key/$path" "$target"

    echo "  → $target (copied)"
}

sync_symlink() {
    local source="$1" target="$2"

    rm -rf "$target"
    mkdir -p "$(dirname "$target")"
    ln -s "$source" "$target"

    echo "  → $target (symlink)"
}

# Like sync_symlink but for paths OUTSIDE the AI repo (e.g. ~/.claude/foo).
# Refuses to clobber real files/dirs as a safety guard — only replaces existing
# symlinks. Move/delete the existing file to enable sync.
sync_external_symlink() {
    local source="$1" target="$2"

    if [[ -e "$target" && ! -L "$target" ]]; then
        echo "  ⚠️  $target exists and is not a symlink — skipping"
        return
    fi

    mkdir -p "$(dirname "$target")"
    ln -sfn "$source" "$target"

    echo "  → $target (external symlink)"
}

# Moves a collection checkout to <remote>/<branch> before its items are linked,
# so a dedicated publication worktree serves published content. Never moves a
# checkout that is on a branch or has local changes, and keeps the current
# commit on any failure rather than aborting the sync.
refresh_collection_ref() {
    local path="$1" ref="$2" remote="${2%%/*}"

    if [[ -n "$(git -C "$path" symbolic-ref -q HEAD)" ]]; then
        echo "  ⚠️  $path is on a branch, not detached — skipping ref $ref"
        return
    fi
    if [[ -n "$(git -C "$path" status --porcelain)" ]]; then
        echo "  ⚠️  $path has local changes — skipping ref $ref"
        return
    fi
    if ! git -C "$path" fetch --quiet "$remote" || ! git -C "$path" checkout --quiet --detach "$ref"; then
        echo "  ⚠️  could not move $path to $ref — keeping $(git -C "$path" rev-parse --short HEAD)"
        return
    fi

    echo "  → $path at $ref ($(git -C "$path" rev-parse --short HEAD))"
}

# skills/ and agents/ entries (e.g. "skills/obsidian-cli") that a plugin listed
# under `plugins:` in local.yaml also delivers. Clients that load plugins would
# otherwise see them twice.
plugin_delivered=()
# Skill names local.yaml lists under plugins.<name>.delivers, checked once the
# sync has created everything it will create.
local_delivers=()

plugin_configured() {
    [[ -n "$1" && -f "$LOCAL_CONFIG" ]] || return 1
    [[ "$(P="$1" yq e '.plugins // {} | has(strenv(P))' "$LOCAL_CONFIG")" == "true" ]]
}

is_plugin_delivered() {
    local entry="$1" item
    for item in "${plugin_delivered[@]}"; do
        [[ "$item" == "$entry" ]] && return 0
    done
    return 1
}

has_plugin_delivered_inside() {
    local dir="$1" item
    for item in "${plugin_delivered[@]}"; do
        [[ "$item" == "$dir/"* ]] && return 0
    done
    return 1
}

# Links every entry of src into dst except plugin-delivered ones. A real
# directory holding plugin-delivered entries (nested names such as
# agents/opencode/x.md) is recreated in dst so only its other entries are linked.
link_view_entries() {
    local src="$1" dst="$2" entry name
    for entry in "$src"/*; do
        # Skip the empty-glob literal and dangling links; doctor.sh reports those.
        [[ -e "$entry" ]] || continue
        name=$(basename "$entry")
        if is_plugin_delivered "$entry"; then
            view_skipped=$((view_skipped + 1))
        elif [[ -d "$entry" && ! -L "$entry" ]] && has_plugin_delivered_inside "$entry"; then
            mkdir -p "$dst/$name"
            link_view_entries "$entry" "$dst/$name"
            # Drop the folder when every entry in it came from a plugin.
            rmdir "$dst/$name" 2>/dev/null || true
        else
            ln -s "$(readlink -f "$entry")" "$dst/$name"
            view_kept=$((view_kept + 1))
        fi
    done
}

# Rebuilds <source_dir>-without-plugins/ from scratch. Claude Code and Copilot
# CLI read these views; clients without plugin support read skills/ and agents/.
build_view() {
    local source_dir="$1" view_dir="$1-without-plugins" tmp="$1-without-plugins.tmp"
    view_kept=0
    view_skipped=0

    [[ -d "$source_dir" ]] || return 0
    rm -rf "$tmp"
    mkdir -p "$tmp"
    link_view_entries "$source_dir" "$tmp"
    rm -rf "$view_dir"
    mv "$tmp" "$view_dir"

    echo "  → $view_dir ($view_kept linked, $view_skipped left to plugins)"
}

# Reports git skills that failed to fetch and exits non-zero after everything
# else has synced, so one bad entry cannot hide the rest or pass silently.
failed_skills=()
finish() {
    echo "=== Views for clients that load plugins ==="
    local name
    for name in "${local_delivers[@]}"; do
        if [[ ! -e "skills/$name" && ! -L "skills/$name" ]]; then
            echo "  ⚠️  local.yaml delivers $name, but skills/$name does not exist — nothing to hide"
        fi
    done
    build_view skills
    build_view agents

    if (( ${#failed_skills[@]} )); then
        echo "Done with errors — could not sync: ${failed_skills[*]}"
        exit 1
    fi
    echo "Done!"
    exit 0
}

# === Sync external-skills.yaml (git-based skills) ===
echo "=== External skills ==="
count=$(yq e '.skills | length' "$MANIFEST")

for ((i=0; i<count; i++)); do
    type=$(yq e ".skills[$i].type // \"git\"" "$MANIFEST")
    [[ "$type" == "internal" ]] && continue

    name=$(yq e ".skills[$i].name" "$MANIFEST")
    echo "Syncing: $name ($type)"

    case "$type" in
        git)
            source=$(yq e ".skills[$i].source" "$MANIFEST")
            branch=$(yq e ".skills[$i].branch // \"main\"" "$MANIFEST")
            path=$(yq e ".skills[$i].path // \"\"" "$MANIFEST")
            target=$(yq e ".skills[$i].target" "$MANIFEST")
            if ! sync_git "$source" "$branch" "$path" "$target"; then
                echo "  ⚠️  could not sync $name — keeping its previous copy"
                failed_skills+=("$name")
            fi
            ;;
    esac

    plugin=$(yq e ".skills[$i].plugin // \"\"" "$MANIFEST")
    if plugin_configured "$plugin"; then
        plugin_delivered+=("skills/$(basename "$target")")
    fi
done

# Skills a plugin listed in local.yaml also ships on this machine, named under
# plugins.<name>.delivers as one name or a list. It hides any skills/ entry, such
# as this repo's internal skills, without naming a machine-specific plugin in
# shared files.
if [[ -f "$LOCAL_CONFIG" ]]; then
    while IFS= read -r delivered; do
        delivered="${delivered%/}"
        if [[ -z "$delivered" ]]; then
            continue
        elif [[ "$delivered" == */* || "$delivered" == "." || "$delivered" == ".." ]]; then
            echo "  ⚠️  local.yaml delivers '$delivered', which is not a skill name — skipping"
        else
            plugin_delivered+=("skills/$delivered")
            local_delivers+=("$delivered")
        fi
    done < <(yq e '.plugins // {} | .[] | .delivers // [] | (select(tag == "!!str"), (select(tag == "!!seq") | .[]))' "$LOCAL_CONFIG")
fi

# === Sync collections from local.yaml ===
if [ ! -f "$LOCAL_CONFIG" ]; then
    echo "No local.yaml found, skipping collections."
    finish
fi

sync_collection_items() {
    local collection="$1" key="$2" subdir="$3" target_dir="$4"
    local path count entry kind source_dir link_name custom_target source_path target

    path=$(expand_home "$(yq e ".collections.$collection.path" "$LOCAL_CONFIG")")
    count=$(yq e ".collections.$collection.$key | length" "$LOCAL_CONFIG")
    [[ "$count" == "0" || "$count" == "null" ]] && return

    for ((i=0; i<count; i++)); do
        entry=$(yq e ".collections.$collection.${key}[$i]" "$LOCAL_CONFIG")
        kind=$(yq e ".collections.$collection.${key}[$i] | type" "$LOCAL_CONFIG")
        custom_target=""
        item_plugin=""

        if [[ "$kind" == "!!str" ]]; then
            source_dir="$entry"
            link_name="$entry"
        else
            source_dir=$(yq e ".collections.$collection.${key}[$i].source" "$LOCAL_CONFIG")
            link_name=$(yq e ".collections.$collection.${key}[$i].name // \"\"" "$LOCAL_CONFIG")
            custom_target=$(yq e ".collections.$collection.${key}[$i].target // \"\"" "$LOCAL_CONFIG")
            # A single item can name the plugin that also ships it, when the rest
            # of the collection does not come from that plugin.
            item_plugin=$(yq e ".collections.$collection.${key}[$i].plugin // \"\"" "$LOCAL_CONFIG")
            [[ -z "$link_name" ]] && link_name="$(basename "$source_dir")"
        fi

        # Absolute source paths (starting with / or ~) are taken verbatim,
        # bypassing the collection's repo path. This enables chained symlinks
        # whose target routes through another symlink — e.g. a settings.json
        # link that goes through `ai/claude/` so it benefits from the
        # directory-symlink protection against atomic-write-rename.
        if [[ "$source_dir" == /* || "$source_dir" == "~"* ]]; then
            source_path=$(expand_home "$source_dir")
        elif [[ -n "$subdir" ]]; then
            source_path="$path/$subdir/$source_dir"
        else
            source_path="$path/$source_dir"
        fi

        if [[ -n "$custom_target" ]]; then
            target="${custom_target/#\~/$HOME}"
            echo "Syncing: $link_name ($key external symlink)"
            sync_external_symlink "$source_path" "$target"
        else
            echo "Syncing: $link_name ($key symlink)"
            sync_symlink "$source_path" "$target_dir/$link_name"
            if [[ "$key" == "skills" || "$key" == "agents" ]]; then
                if [[ "$collection_plugin" == true ]] || plugin_configured "$item_plugin"; then
                    plugin_delivered+=("$target_dir/$link_name")
                fi
            fi
        fi
    done
}

collection_names=$(yq e '.collections | keys | .[]' "$LOCAL_CONFIG" 2>/dev/null || true)
if [[ -z "$collection_names" ]]; then
    echo "No collections found in local.yaml."
    finish
fi

for collection in $collection_names; do
    path=$(expand_home "$(yq e ".collections.$collection.path" "$LOCAL_CONFIG")")

    if [ ! -d "$path" ]; then
        echo "=== Collection: $collection (SKIPPED — $path not found) ==="
        continue
    fi

    echo "=== Collection: $collection ==="

    ref=$(yq e ".collections.$collection.ref // \"\"" "$LOCAL_CONFIG")
    [[ -n "$ref" ]] && refresh_collection_ref "$path" "$ref"

    collection_plugin=false
    if plugin_configured "$(yq e ".collections.$collection.plugin // \"\"" "$LOCAL_CONFIG")"; then
        collection_plugin=true
    fi

    skills_dir=$(yq e ".collections.$collection.skills_dir // \"skills\"" "$LOCAL_CONFIG")
    agents_dir=$(yq e ".collections.$collection.agents_dir // \"agents\"" "$LOCAL_CONFIG")

    sync_collection_items "$collection" "skills" "$skills_dir" "skills"
    sync_collection_items "$collection" "agents" "$agents_dir" "agents"
    hooks_dir=$(yq e ".collections.$collection.hooks_dir // \"hooks\"" "$LOCAL_CONFIG")
    sync_collection_items "$collection" "hooks" "$hooks_dir" "hooks"
    # Root-level directory/file symlinks (no subdir prefix)
    sync_collection_items "$collection" "links" "" "."
done

finish
