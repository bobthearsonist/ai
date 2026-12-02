---
name: ai-client-config
description: AI coding client configuration and discovery. Use when setting up or troubleshooting how OpenCode, Claude Code, GitHub Copilot (VS Code or CLI), or Cline load instructions, skills, agents, MCP servers, symlinks, or shared configuration, including connecting a client to the mcpx MCP gateway (URL, x-lunar headers, API key) and applying an MCP config change without a restart.
---

# AI Client Configuration

Where each AI coding client looks for instructions, skills, agents, and MCP server configs.

## Before Making Configuration Changes

**MANDATORY for Claude Code config changes**: Before editing settings files, permissions, or MCP configuration, fetch the current official docs to verify syntax and supported features:

1. **Settings & permissions**: `WebFetch https://code.claude.com/docs/en/permissions` and `WebFetch https://code.claude.com/docs/en/settings`
2. **MCP servers**: `WebFetch https://code.claude.com/docs/en/mcp`
3. **Known issues**: Search `gh issue list --repo anthropics/claude-code -S "<topic>"` for open bugs

This skill documents what we've learned through testing, but Claude Code evolves. The official docs are the source of truth — verify before acting.

## Client Paths

### OpenCode

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `AGENTS.md` | `~/.config/opencode/AGENTS.md` |
| Skills | `.opencode/skill/*/SKILL.md`, `.claude/skills/*/SKILL.md` | `~/.config/opencode/skill/*/SKILL.md`, `~/.claude/skills/*/SKILL.md` |
| Agents | `.opencode/agent/*.md` | `~/.config/opencode/agent/*.md` |
| **MCP** | `opencode.json` (`mcp`) | `~/.config/opencode/opencode.json` (`mcp`) |

### Claude Code

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `CLAUDE.md` | `~/.claude/CLAUDE.md` |
| Skills | `.claude/skills/*/SKILL.md` | `~/.claude/skills/*/SKILL.md` |
| Agents | `.claude/agents/*.md` | `~/.claude/agents/*.md` |
| **MCP** | — | `~/.claude.json` via `claude mcp add --scope user` |

### GitHub Copilot

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `AGENTS.md`, `.github/copilot-instructions.md` | `chat.instructionsFilesLocations` in VS Code settings |
| Skills | `.github/skills/*/SKILL.md`, `.claude/skills/*/SKILL.md` | `~/.copilot/skills/*/SKILL.md` (recommended), `~/.claude/skills/*/SKILL.md` (legacy), `chat.agentSkillsLocations` |
| Agents | `.github/agents/*.agent.md` | `chat.agentFilesLocations` in VS Code settings |
| **MCP** | `.vscode/mcp.json` | See MCP Configuration Files below |

**Required VS Code settings**: `chat.useAgentSkills: true`, `chat.useAgentsMdFile: true`

**Additional VS Code settings**:
- `chat.agentSkillsLocations`: Add custom paths to discover skills (e.g., `"~/ai/skills": true`)
- `chat.agentFilesLocations`: Add custom paths to discover agents (e.g., `"~/ai/agents": true`)
- `chat.instructionsFilesLocations`: Add instruction files loaded globally (e.g., `"/path/to/AGENTS.md": true`)

### Cline

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `.clinerules` | `~/Documents/Cline/Rules/` |
| Skills | — | — |
| Agents | — | — |
| **MCP** | — | See MCP Configuration Files below |

## MCP Configuration Files

Where each client stores its MCP server configuration. All paths shown as Windows (`%APPDATA%`) with macOS equivalents in parentheses.

### VS Code / GitHub Copilot

| Edition | Path |
|---------|------|
| Stable | `%APPDATA%\Code\User\mcp.json` (`~/Library/Application Support/Code/User/mcp.json`) |
| Insiders | `%APPDATA%\Code - Insiders\User\mcp.json` (`~/Library/Application Support/Code - Insiders/User/mcp.json`) |

Entries go under `servers`; an HTTP server is `"type": "http"` with `url` and `headers`. VS Code accepts trailing commas in this file, so a strict JSON parser may reject it.

### Copilot CLI

`~/.copilot/mcp-config.json` → `mcpServers`; an HTTP server is `"type": "http"` with `url` and `headers`.

### Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json` (`~/Library/Application Support/Claude/claude_desktop_config.json`)

### Claude Code

- **MCP servers**: add via `claude mcp add --scope user <name> ...` — stored in `~/.claude.json` under `mcpServers`. Use `--transport http` with `--header` for HTTP gateways; default is stdio. Inspect with `claude mcp list` / `claude mcp get <name>`.
- **User settings**: `~/.claude/settings.json` — the ONLY user-level settings file. Symlink chain: `~/.claude/settings.json` → `~/ai/claude/settings.json` → (via dir symlink) `~/ai-private/claude/settings.json`. Contains: hooks, `permissions.allow`/`ask`/`defaultMode`, `enabledPlugins`, `extraKnownMarketplaces`, `enabledMcpjsonServers`, UX preferences.
  - **CRITICAL — symlink the directory, not the file.** `claude/` is a directory symlink (`ai/claude` → `ai-private/claude`), NOT a file symlink to `settings.json`. File symlinks of actively-written config files get clobbered on every save by atomic-write-rename (Claude Code writes settings via tmp-file + rename for crash safety; rename replaces the symlink with a regular file). Directory symlinks are immune — the rename happens inside the symlinked directory, never on the directory entry itself.
  - **WARNING**: `~/.claude/settings.local.json` is NOT a user-level config. It's a project-level `.claude/settings.local.json` that applies only when CWD is `~`. Do not use it for user-wide settings — especially `permissions.allow` which won't apply to other projects.
  - **Deprecated key**: `toolApprovalSettings` is silently ignored by current Claude Code. All permissions go through `permissions.allow`/`ask`/`defaultMode` exclusively.
- **Settings precedence** (highest to lowest): managed > CLI args > project `.claude/settings.local.json` > project `.claude/settings.json` > user `~/.claude/settings.json`
- **MCP auto-approve**: Use bare server name `mcp__servername` in `permissions.allow` (e.g., `mcp__mcpx` for a gateway). Wildcards (`mcp__mcpx__*`) are NOT reliably supported per anthropics/claude-code#3107.
- **Claude Code in VS Code** — all launch modes (extension, CLI, third-party agent in Copilot) use Claude Code's native MCP configuration (`~/.claude.json` mcpServers + `~/.claude/settings.json`). The Claude Agent harness brings its own config regardless of host.
  - **Third-party agent mode** (Claude running inside GitHub Copilot): still uses Claude Code's native config, NOT VS Code's `mcp.json`. Tool names and `toolApprovalSettings` are consistent across all Claude Code launch modes.
  - **VS Code native Copilot agent** (GitHub's own agent): uses VS Code's MCP configuration (`~/Library/Application Support/Code/User/mcp.json` or `.vscode/mcp.json`). These are separate from Claude Code's MCP servers.
  - **Implication**: When debugging MCP connectivity for Claude Code sessions (any mode), check `~/.claude.json` (`claude mcp list`) and `~/.claude/settings.json`. VS Code's `mcp.json` only applies to Copilot's native agent.

### Settings that reference external scripts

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

### Symlinking actively-written config files

Use **directory symlinks** for any path that the application writes to (settings.json, preferences, caches with autosave). A file symlink of a written-to file gets replaced with a regular file on the next write because most editors and config-writers use atomic-write-rename (write to `.tmp`, then `rename(tmp, target)`) for crash safety. The rename replaces the directory entry — including the symlink. This is OS-agnostic (happens on Linux too — vim breaks symlinks unless you set `:set backupcopy=yes`).

**Symptom**: a file symlink keeps reverting to a regular file. **Fix**: symlink the parent directory instead. Verify with:

```bash
# After the app writes to the file, the symlink should still be a symlink:
ls -la <path>     # expect: lrwxrwxrwx (not -rw-r--r--)
```

If the symlink keeps regenerating but writes still corrupt it, you have a contamination loop: something is restoring the symlink (a sync script, a post-checkout git hook) AND something is overwriting it. Either stop one of the writers or switch to a directory symlink.

### OpenCode

- User-level: `~/.config/opencode/opencode.json` → `mcp` section (not `mcpServers`)
- Project-level: `opencode.json` in project root → `mcp` section
- Entries are `"type": "local"` (a `command`) or `"type": "remote"` (`url` and `headers`)

### Kilo Code

| Edition | Path |
|---------|------|
| VS Code Stable | `%APPDATA%\Code\User\globalStorage\kilocode.kilo-code\settings\mcp_settings.json` |
| VS Code Insiders | `%APPDATA%\Code - Insiders\User\globalStorage\kilocode.kilo-code\settings\mcp_settings.json` |

### Cline

| Edition | Path |
|---------|------|
| VS Code extension | `%APPDATA%\Code\User\globalStorage\saoudrizwan.claude-dev\settings\cline_mcp_settings.json` |
| Standalone | `~/.cline/data/settings/cline_mcp_settings.json` |

### Permissions

`~/ai/permissions/permissions.yaml` — centralized auto-approve list for MCP tools, synced to all clients.

## Connecting clients to the mcpx gateway

Clients reach the shared MCP servers through the mcpx gateway in the `ai-infrastructure` repo. Its docs are the source of truth; read them before changing a client entry or the gateway:

- `clients/readme.md`: each client's entry, its consumer tag, and rotating the key (every copy of it)
- `mcps/mcpx/readme.md`: running the gateway, the security model, operational notes

Every client entry needs:

- URL `http://127.0.0.1:9000/mcp`, never `localhost`. On Windows with WSL, `localhost` resolves to `::1`, where `wslrelay` resets the connection.
- Header `x-lunar-consumer-tag`, set to a consumer defined in `mcps/mcpx/app.yaml`. The consumer's allow list decides which tools the client sees.
- Header `x-lunar-api-key`, the `AUTH_KEY` from `mcps/mcpx/secrets/mcpx-auth.env` (gitignored). Read it inside a script and verify a copy by comparison. Never print it, and never pass it as a command-line argument.
- A native HTTP entry (`http` or OpenCode's `remote`), not an `npx mcp-remote` bridge, which would carry the key on its command line.

After changing an entry, reconnect instead of restarting. `/mcp` in Claude Code re-reads the entry, headers included.

| Symptom | Look at |
| --- | --- |
| Every `mcp__mcpx__*` tool missing, ECONNRESET | `docker ps` for `mcpx` and `mcpx-ssl-proxy`, then whether the URL says `localhost` |
| 401, or `Dynamic Client Registration rejected ... Cannot POST /register` | the `x-lunar-api-key` header is missing or wrong |
| One client sees fewer tools than another | that consumer's allow list in `app.yaml` |
| `mcpx-ssl-proxy` restarting, or mcpx logging `AUTH_KEY is required when auth is enabled` | containers older than `docker-compose.yml`: `docker compose up -d` in `mcps/mcpx` (not `restart`), with `secrets/mcpx-auth.env` present |

## Context Lens (LLM Context Inspector)

Reverse proxy that intercepts AI coding agent API traffic and visualizes context window composition. Runs as Docker containers from `ai-infrastructure/platform/context-lens/`.

### Ports

| Port | Service | Purpose |
|------|---------|---------|
| 4040 | Context Lens Proxy | LLM API interception (base URL override) |
| 4041 | Context Lens Web UI | Treemap visualization of context composition |
| 8080 | mitmproxy | HTTPS interception for clients that can't override base URL |

### How Clients Connect

| Client | Method | Configuration |
|--------|--------|---------------|
| Claude Code (terminal) | `context-lens claude` | Wraps CLI, sets `ANTHROPIC_BASE_URL` automatically |
| Claude Code (VS Code) | Base URL override | `"claudeCode.environmentVariables": {"ANTHROPIC_BASE_URL": "http://localhost:4040/claude"}` in VS Code settings |
| OpenCode | `context-lens oc` | Wraps CLI, routes through proxy |
| GitHub Copilot | mitmproxy (:8080) | HTTPS proxy interception via `mitm_addon.py` |

### Startup

```bash
# Docker (recommended — runs both containers)
docker compose -f ~/ai-infrastructure/platform/context-lens/docker-compose.yml up -d

# Background mode (native, no Docker)
context-lens background start --no-open

# Check status
context-lens background status
context-lens doctor
```

### Analysis

```bash
context-lens analyze ~/.context-lens/data/claude-<id>.lhar
context-lens analyze <file>.lhar --json
context-lens analyze <file>.lhar --composition=pre-compaction
```

### Known Issues

- `--no-open` required on Windows Git Bash (`start` command doesn't exist in MSYS2)
- If Context Lens is not running, Claude Code in VS Code fails to connect (remove `ANTHROPIC_BASE_URL` env var)
- Windows: `spawn` without `shell: true` causes ENOENT for npm-installed tools — local patch needed in `dist/cli.js`

## Shell Integration (init.bash / init.ps1)

The AI repo includes shell integration scripts at `~/AI/init.bash` and `~/AI/init.ps1` that provide:

1. **OpenCode Build Switcher** — `opencode --use list|<num>|<name>|reset` to switch between npm release and local dev worktree builds of OpenCode
2. **Context Lens Auto-Routing** — Automatically routes OpenCode through mitmproxy on `:8080` if running, with TLS workarounds for Bun on Windows

### Setup

Source the init file from your shell profile (one line each):

| Shell | Profile File | Line to Add |
|-------|-------------|-------------|
| Bash / Zsh | `~/.bashrc` or `~/.zshrc` | `[ -f "$HOME/AI/init.bash" ] && source "$HOME/AI/init.bash"` |
| PowerShell 7 | `$PROFILE` | `. (Join-Path $HOME AI/init.ps1)` |
| PowerShell 5.1 | `$PROFILE` | `. (Join-Path $HOME AI/init.ps1)` |

### Notes

- Init files are standalone — NOT connected to `setup.sh`, `sync.sh`, or the skills system
- Bash helpers use underscore prefix (e.g., `_opencode_use`), PowerShell uses `Invoke-` verb
- Config persisted in `~/.opencode-local`
- Follows the nvm/oh-my-zsh source-from-profile pattern

## Unified Symlink Strategy

Share skills across all clients from a single canonical location:

| Source | Target | Clients |
|--------|--------|---------|
| `~/ai/skills/` | `~/.copilot/skills/` | GitHub Copilot |
| `~/ai/skills/` | `~/.claude/skills/` | Claude Code, OpenCode |
| `~/ai/AGENTS.md` | `~/.claude/CLAUDE.md` | Claude Code |
| `~/ai/agents/` | `~/.claude/agents/` | Claude Code |
| `~/ai/agents/opencode/` | `~/.config/opencode/agent/` | OpenCode |
