---
name: ai-client-config
description: Use when setting up or troubleshooting an AI coding agent's configuration (e.g. Claude Code, Copilot, OpenCode, Cline): where it loads instructions, skills, agents and MCP servers, shared or symlinked config, connecting it to the mcpx MCP gateway, and getting a running session to pick up a config change without a restart.
---

# AI Client Configuration

Where each AI coding agent looks for instructions, skills, agents and MCP servers. Read the reference for the client you are changing; it holds that client's paths, MCP file and quirks.

| Client | Reference | User-level MCP servers |
| --- | --- | --- |
| Claude Code, Claude Desktop | [references/claude-code.md](references/claude-code.md) | `~/.claude.json` → `mcpServers` |
| GitHub Copilot (VS Code, Copilot CLI) | [references/copilot.md](references/copilot.md) | `~/.copilot/mcp-config.json` → `mcpServers` |
| OpenCode | [references/opencode.md](references/opencode.md) | `~/.config/opencode/opencode.json` → `mcp` |
| Cline, Kilo Code | [references/cline-kilo.md](references/cline-kilo.md) | each extension's `globalStorage` settings file |

Across clients: [references/shared-config.md](references/shared-config.md) covers the shared symlink layout, directory versus file symlinks, settings that point at scripts, and the permissions source of record. [references/context-lens.md](references/context-lens.md) covers the LLM context inspector.

## Before making configuration changes

**MANDATORY for Claude Code config changes**: Before editing settings files, permissions, or MCP configuration, fetch the current official docs to verify syntax and supported features:

1. **Settings & permissions**: `WebFetch https://code.claude.com/docs/en/permissions` and `WebFetch https://code.claude.com/docs/en/settings`
2. **MCP servers**: `WebFetch https://code.claude.com/docs/en/mcp`
3. **Known issues**: Search `gh issue list --repo anthropics/claude-code -S "<topic>"` for open bugs

The references record what we learned through testing, but clients change. Each client's official docs are the source of truth; check them before acting.

## Connecting clients to the mcpx gateway

Clients reach the shared MCP servers through the mcpx gateway in the `ai-infrastructure` repo. Its docs own the procedure, so read them instead of working from memory:

- `clients/readme.md`: each client's entry and consumer tag, troubleshooting, and every copy of the key
- `mcps/mcpx/readme.md`: running and updating the gateway

When you handle the key:

- It is `AUTH_KEY` in `mcps/mcpx/secrets/mcpx-auth.env` (gitignored). Copy it into a client config inside a script, and check a copy by comparing it with the file. Never print it and never pass it as a command-line argument.
- After changing a client entry, reconnect instead of restarting. `/mcp` in Claude Code re-reads the entry, headers included.
