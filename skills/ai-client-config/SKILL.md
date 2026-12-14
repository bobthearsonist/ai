---
name: ai-client-config
description: Use when setting up or troubleshooting an AI coding agent's configuration (e.g. Claude Code, Copilot, OpenCode, Cline): where it loads instructions, skills, agents and MCP servers, shared or symlinked config, connecting it to the mcpx MCP gateway, and getting a running session to pick up a config change without a restart.
---

# AI Client Configuration

Each client's own documentation owns where it loads instructions, skills, agents and MCP servers, and in what format. Clients change these between releases, so read the client's page before answering or editing, and inspect the live config with the client's own tooling (for Claude Code, `claude mcp list` and `claude mcp get <name>`) instead of assuming a path. For suspected client bugs, search the client's issue tracker (for Claude Code, `gh issue list --repo anthropics/claude-code -S "<topic>"`).

## Client documentation

| Client | Read |
| --- | --- |
| Claude Code | [Settings](https://code.claude.com/docs/en/settings), [Permissions](https://code.claude.com/docs/en/permissions), [MCP](https://code.claude.com/docs/en/mcp), [Skills](https://code.claude.com/docs/en/skills), [Subagents](https://code.claude.com/docs/en/sub-agents), [Memory](https://code.claude.com/docs/en/memory) |
| Claude Desktop | [Connect to local MCP servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers) |
| GitHub Copilot in VS Code | [MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration), [Custom instructions](https://code.visualstudio.com/docs/agent-customization/custom-instructions), [Agent skills](https://code.visualstudio.com/docs/agent-customization/agent-skills), [Custom agents](https://code.visualstudio.com/docs/agent-customization/custom-agents) |
| GitHub Copilot CLI | [MCP servers](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers), [Custom instructions](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions), [Skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) |
| OpenCode | [Config](https://opencode.ai/docs/config/), [MCP servers](https://opencode.ai/docs/mcp-servers), [Agents](https://opencode.ai/docs/agents), [Instructions](https://opencode.ai/docs/instructions), [Skills](https://opencode.ai/docs/skills) |
| Cline | [MCP](https://docs.cline.bot/mcp/mcp-overview), [Rules](https://docs.cline.bot/customization/cline-rules) |
| Kilo Code | [MCP](https://kilo.ai/docs/automate/mcp/using-in-kilo-code), [Custom rules](https://kilo.ai/docs/customize/custom-rules) |

## Our shared setup

Instructions, skills and agents are shared across clients from the `ai` repository. Its docs own how:

- `docs/client-support.md`: what each client loads from the repository, and the client settings that wire it up
- `docs/collections.md`: `local.yaml` collections, `links:` targets, and linking application-written config by directory
- `docs/shell-integration.md`: the `init.*` shell functions
- `docs/context-lens-setup.md`, and `platform/context-lens/README.md` in `ai-infrastructure`: inspecting a client's LLM traffic
- `permissions/README.md`: the permissions source of record and each client's format; change permissions with the `permissions-yaml` skill

## Connecting clients to the mcpx gateway

Clients reach the shared MCP servers through the mcpx gateway in the `ai-infrastructure` repo. Read its docs instead of working from memory:

- `clients/readme.md`: each client's entry and consumer tag, reconnecting after a change, troubleshooting, and every copy of the key
- `mcps/mcpx/readme.md`: running and updating the gateway

The key is `AUTH_KEY` in `mcps/mcpx/secrets/mcpx-auth.env` (gitignored). Copy it into a client config inside a script, and check a copy by comparing it with the file. Never print it and never pass it as a command-line argument.
