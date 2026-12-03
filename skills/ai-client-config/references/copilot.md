# GitHub Copilot (VS Code and Copilot CLI)

## Paths

| Type | Workspace | User |
|------|-----------|------|
| Instructions | `AGENTS.md`, `.github/copilot-instructions.md` | `chat.instructionsFilesLocations` in VS Code settings |
| Skills | `.github/skills/*/SKILL.md`, `.claude/skills/*/SKILL.md` | `~/.copilot/skills/*/SKILL.md` (recommended), `~/.claude/skills/*/SKILL.md` (legacy), `chat.agentSkillsLocations` |
| Agents | `.github/agents/*.agent.md` | `chat.agentFilesLocations` in VS Code settings |
| **MCP** | `.mcp.json` (repo root; needs `chat.mcp.workspaceRootConfig.enabled`) | `~/.copilot/mcp-config.json` (`$COPILOT_HOME` if set) |

**Required VS Code settings**: `chat.useAgentSkills: true`, `chat.useAgentsMdFile: true`

**Additional VS Code settings**:
- `chat.agentSkillsLocations`: Add custom paths to discover skills (e.g., `"~/ai/skills": true`)
- `chat.agentFilesLocations`: Add custom paths to discover agents (e.g., `"~/ai/agents": true`)
- `chat.instructionsFilesLocations`: Add instruction files loaded globally (e.g., `"/path/to/AGENTS.md": true`)

## MCP servers

VS Code's Copilot harness and Copilot CLI read the same native files, both with a top-level `mcpServers` object:

- User: `~/.copilot/mcp-config.json` (`$COPILOT_HOME/mcp-config.json` if set)
- Workspace: `.mcp.json` at the repo root, offered only with the experimental `chat.mcp.workspaceRootConfig.enabled`

An HTTP server is `"type": "http"` with `url` and optional `headers`; `sse` is the legacy alternative. Header values can use `${NAME}` or `${NAME:-default}` from the environment; `${input:...}` is not supported here.

The profile `mcp.json` (`%APPDATA%\Code\User\mcp.json`, `Code - Insiders\User\mcp.json`; `~/Library/Application Support/...` on macOS) and `.vscode/mcp.json` use `servers`. That is the editor-managed format of the Local harness, which VS Code deprecates and removes in February 2027. The Copilot harness does not read those files; it can only reuse an eligible entry through editor forwarding. VS Code accepts trailing commas in them, so a strict JSON parser may reject them.

Source: [VS Code MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration).
