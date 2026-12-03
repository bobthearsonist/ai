# Claude Code and Claude Desktop

## Paths

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `CLAUDE.md` | `~/.claude/CLAUDE.md` |
| Skills | `.claude/skills/*/SKILL.md` | `~/.claude/skills/*/SKILL.md` |
| Agents | `.claude/agents/*.md` | `~/.claude/agents/*.md` |
| **MCP** | — | `~/.claude.json` via `claude mcp add --scope user` |

## MCP servers and settings

- **MCP servers**: add via `claude mcp add --scope user <name> ...` — stored in `~/.claude.json` under `mcpServers`. Use `--transport http` with `--header` for HTTP gateways; default is stdio. Never pass a secret with `--header`: it lands in the process list and shell history, so put it in the JSON entry instead. Inspect with `claude mcp list` / `claude mcp get <name>`.
- **User settings**: `~/.claude/settings.json` — the ONLY user-level settings file. Symlink chain: `~/.claude/settings.json` → `~/ai/claude/settings.json` → (via dir symlink) `~/ai-private/claude/settings.json`. Contains: hooks, `permissions.allow`/`ask`/`defaultMode`, `enabledPlugins`, `extraKnownMarketplaces`, `enabledMcpjsonServers`, UX preferences.
  - **CRITICAL — symlink the directory, not the file.** `claude/` is a directory symlink (`ai/claude` → `ai-private/claude`), NOT a file symlink to `settings.json`. File symlinks of actively-written config files get clobbered on every save by atomic-write-rename (Claude Code writes settings via tmp-file + rename for crash safety; rename replaces the symlink with a regular file). Directory symlinks are immune — the rename happens inside the symlinked directory, never on the directory entry itself.
  - **WARNING**: `~/.claude/settings.local.json` is NOT a user-level config. It's a project-level `.claude/settings.local.json` that applies only when CWD is `~`. Do not use it for user-wide settings — especially `permissions.allow` which won't apply to other projects.
  - **Deprecated key**: `toolApprovalSettings` is silently ignored by current Claude Code. All permissions go through `permissions.allow`/`ask`/`defaultMode` exclusively.
- **Settings precedence** (highest to lowest): managed > CLI args > project `.claude/settings.local.json` > project `.claude/settings.json` > user `~/.claude/settings.json`
- **MCP auto-approve**: Use bare server name `mcp__servername` in `permissions.allow` (e.g., `mcp__mcpx` for a gateway). Wildcards (`mcp__mcpx__*`) are NOT reliably supported per anthropics/claude-code#3107.
- **Claude Code in VS Code** — all launch modes (extension, CLI, third-party agent in Copilot) use Claude Code's native MCP configuration (`~/.claude.json` mcpServers + `~/.claude/settings.json`). The Claude Agent harness brings its own config regardless of host.
  - **Third-party agent mode** (Claude running inside GitHub Copilot): still uses Claude Code's native config, NOT VS Code's `mcp.json`. Tool names and `toolApprovalSettings` are consistent across all Claude Code launch modes.
  - **VS Code native Copilot agent** (GitHub's own agent): uses Copilot's MCP files (`~/.copilot/mcp-config.json`, see [copilot.md](copilot.md)). These are separate from Claude Code's MCP servers.
  - **Implication**: When debugging MCP connectivity for Claude Code sessions (any mode), check `~/.claude.json` (`claude mcp list`) and `~/.claude/settings.json`. Copilot's MCP files only apply to Copilot.

## Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json` (`~/Library/Application Support/Claude/claude_desktop_config.json`)
