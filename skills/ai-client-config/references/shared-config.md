# Configuration shared across clients

## Unified Symlink Strategy

Share skills across all clients from a single canonical location:

| Source | Target | Clients |
|--------|--------|---------|
| `~/ai/skills/` | `~/.copilot/skills/` | GitHub Copilot |
| `~/ai/skills/` | `~/.claude/skills/` | Claude Code, OpenCode |
| `~/ai/AGENTS.md` | `~/.claude/CLAUDE.md` | Claude Code |
| `~/ai/agents/` | `~/.claude/agents/` | Claude Code |
| `~/ai/agents/opencode/` | `~/.config/opencode/agent/` | OpenCode |

## Settings that reference external scripts

Some settings name an executable by path rather than embedding a payload — Claude Code's `statusLine.command` and `hooks[].command` are the common cases, and any custom integration follows the same shape. The setting itself rides along with `settings.json`, but the script does **not**: it must also exist at that exact path on every machine, or the feature silently does nothing.

**Symptom**: a feature configured in `settings.json` (status line shows nothing, a hook never fires) on a fresh or peer machine, even though `settings.json` is correctly symlinked. The script the command points to isn't there.

**Anti-pattern**: pointing the setting at a path inside your private config repo (e.g. `~/Repositories/my-private-config/claude/foo.sh`). The path is now coupled to your repo location and breaks on any machine where the repo is cloned elsewhere — or where it's not cloned at all.

**Solution**: keep the script in your own collection's repo, but declare a stable target path via `local.yaml`'s `links:` block. `scripts/sync.sh` materializes the symlink on each machine; settings point at the stable target.

```yaml
# local.yaml
collections:
  <your-collection>:
    path: /absolute/path/to/your/private-config-repo
    links:
      - source: relative/path/in/repo/some-script.sh
        target: ~/.claude/some-script.sh
```

```jsonc
// settings.json — references the stable target, not the repo path
{
  "statusLine": { "type": "command", "command": "~/.claude/some-script.sh" }
}
```

**Rules for `links:`**:
- **Read-only files only.** Use this for scripts, templates, anything the app doesn't rewrite. For files the app writes back to (like `settings.json` itself), symlink the parent directory instead — see the next section.
- **Target must not already exist as a regular file.** `sync_external_symlink` refuses to clobber non-symlinks for safety. If a prior manual setup left a real file there, move or delete it before running sync.
- **`~` in `target` expands to `$HOME`** so the same `local.yaml` entry works on every machine without per-host editing.
- **One source of truth per file.** Don't also commit the same script to a path that gets directly synced by another mechanism — pick one.

This pattern works for any collection-owner with their own private-config-style repo: each collection declares its own `path` and its own `links`, so peers don't need to know about each other's scripts. See the `ai-repo-management` skill for the full `local.yaml` schema.

## Symlinking actively-written config files

Use **directory symlinks** for any path that the application writes to (settings.json, preferences, caches with autosave). A file symlink of a written-to file gets replaced with a regular file on the next write because most editors and config-writers use atomic-write-rename (write to `.tmp`, then `rename(tmp, target)`) for crash safety. The rename replaces the directory entry — including the symlink. This is OS-agnostic (happens on Linux too — vim breaks symlinks unless you set `:set backupcopy=yes`).

**Symptom**: a file symlink keeps reverting to a regular file. **Fix**: symlink the parent directory instead. Verify with:

```bash
# After the app writes to the file, the symlink should still be a symlink:
ls -la <path>     # expect: lrwxrwxrwx (not -rw-r--r--)
```

If the symlink keeps regenerating but writes still corrupt it, you have a contamination loop: something is restoring the symlink (a sync script, a post-checkout git hook) AND something is overwriting it. Either stop one of the writers or switch to a directory symlink.

## Permissions

`~/ai/permissions/permissions.yaml` — centralized auto-approve list for MCP tools, synced to all clients.
