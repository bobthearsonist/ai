# GitHub Copilot CLI

Settings, status line, hooks and extensions of the **terminal Copilot CLI** (`copilot`). Link it to this repo first, with [Client setup](client-support.md#copilot-cli-and-vs-code), which covers VS Code too.

## Copilot CLI paths

| Type | User path | Notes |
| --- | --- | --- |
| Instructions | `~/.copilot/copilot-instructions.md` | Loaded in all CLI sessions. |
| Additional instructions | `~/.copilot/instructions/**/*.instructions.md` | Optional extra instruction files. |
| Skills | `~/.copilot/skills/*/SKILL.md` | User-level skill location. |
| Agents | `~/.copilot/agents/` | Optional user-level custom agent profiles. |
| Hooks | `~/.copilot/hooks/*.json` or `hooks` in `~/.copilot/settings.json` | Loaded when the CLI starts. |
| Extensions | `~/.copilot/extensions/<name>/extension.mjs` | User extensions; see [Extensions](#extensions). |
| Settings | `~/.copilot/settings.json` | User settings; do not symlink this file. |
| MCP | `~/.copilot/mcp-config.json` | Managed by `/mcp`; see [MCP](#mcp). |
| Saved permissions | `~/.copilot/permissions-config.json` | Runtime approvals; not the shared permissions source. |

Copilot CLI also reads project-local instructions from `AGENTS.md`, `.github/copilot-instructions.md`, and `.github/instructions/**/*.instructions.md` in the current directory or git root.

## Settings

Use `/settings` in Copilot CLI or edit `~/.copilot/settings.json`.

Common settings:

```json
{
  "model": "gpt-5.5",
  "effortLevel": "xhigh",
  "contextTier": "long_context",
  "renderMarkdown": true
}
```

Do **not** symlink `settings.json` as a file. Copilot writes settings with normal application semantics, and file symlinks for actively-written config are fragile. If shared settings are needed later, use an explicit sync script or a parent-directory strategy designed for writable config.

## Status line

`scripts/copilot-statusline-summary.js` in this repo is a status line for Copilot CLI. It needs Node. Add this to
`~/.copilot/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "~/AI/scripts/copilot-statusline-summary.js",
    "refreshInterval": 5
  },
  "footer": {
    "showCustom": true,
    "showAgent": true
  }
}
```

On Windows, the command is `"node \"%USERPROFILE%\\AI\\scripts\\copilot-statusline-summary.js\""`.
`refreshInterval` is in seconds, and keeps the MCP status current between events.

- **Account:** the gray part shows `<login> bill:@<organization>`. When several organizations give the account a seat,
  Copilot doesn't say which one is billed, so it shows `<login> orgs:<a>,<b>`. Name the billed one with
  `COPILOT_BILLING_ORG=<organization>` in the environment that starts Copilot CLI. The answer is cached for five
  minutes, and comes from GitHub CLI, which has to be signed in to the same account.
- **MCP:** it appears only when a server needs attention: red `mcp! <names>` for failed, yellow `mcp? <names>` for
  servers that need a sign-in, and dim `mcp… <names>` while they start. `COPILOT_STATUSLINE_MCP_OK=1` also shows a green
  `mcp:<connected>/<total>` when all is well. The full status needs the `mcp-status` [extension](#extensions); without
  it, the line knows only the warnings that Copilot logged.

## Hooks

Copilot CLI supports user-level hooks in:

```text
~/.copilot/hooks/*.json
```

or inline in:

```text
~/.copilot/settings.json
```

Hook files use:

```json
{
  "version": 1,
  "hooks": {
    "sessionStart": [],
    "preToolUse": [],
    "postToolUse": [],
    "notification": []
  }
}
```

Notes:

- Hook config changes are loaded when Copilot CLI starts.
- `preToolUse` can allow, deny, or modify tool arguments.
- `postToolUse`, `sessionStart`, and `notification` can inject additional context.
- PascalCase hook names such as `PreToolUse` use Claude-compatible payload fields and matcher semantics.
- Do not copy Claude Code hooks blindly; confirm payload fields and tool names in the Copilot hooks reference first.

## Extensions

Copilot CLI loads user extensions from `~/.copilot/extensions/<name>/extension.mjs`. This repo ships:

| Extension | Source | Purpose |
| --- | --- | --- |
| `mcp-status` | `copilot/extensions/mcp-status` | Writes live MCP server status to `~/.copilot/session-state/<session-id>/mcp-status.json` for the [status line](#status-line). |

Link the extension directory rather than copying it. `sync.sh` creates the link from the `toolkit` collection in `local.yaml` (see `local.yaml.example`):

```yaml
collections:
  toolkit:
    path: ~/AI
    links:
      - source: copilot/extensions/mcp-status
        target: ~/.copilot/extensions/mcp-status
```

`sync.sh` will not replace an existing real directory at the target; move it aside first. After linking, restart Copilot CLI or run `/extensions` to confirm `mcp-status` is loaded.

## Graphify

The shared `AGENTS.md` says how every client uses graphify.

`graphify copilot install` is **skill-only**. It copies:

```text
graphify/skill-copilot.md -> ~/.copilot/skills/graphify/SKILL.md
graphify references       -> ~/.copilot/skills/graphify/references/
.graphify_version         -> ~/.copilot/skills/graphify/.graphify_version
```

It does not install Copilot hooks, edit `AGENTS.md`, edit `~/.copilot/copilot-instructions.md`, edit VS Code settings, or install git hooks.

If Copilot starts ignoring the ancestor-walk rule in practice, prefer a lightweight `sessionStart` hook that finds the nearest ancestor graph and injects that path into context. Use git hooks, not Copilot hooks, for graph freshness/rebuild automation.

## MCP

Copilot CLI uses:

```text
~/.copilot/mcp-config.json
```

Manage it with `/mcp`. VS Code's Copilot harness reads the same file. The entry for the shared servers is in
[ai-infrastructure, client configuration](https://github.com/bobthearsonist/ai-infrastructure/blob/main/clients/readme.md).

Permission rules live in `~/AI/.rulesync/permissions.jsonc` and reach Copilot CLI through a hook; see [Permissions](permissions.md).

## Validation

From Copilot CLI:

```text
/env
/instructions
/skills
/mcp
```

From a shell:

```bash
copilot skill list
copilot plugin list
copilot help config
copilot help environment
```

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Instructions not followed | Run `/instructions` and verify `~/.copilot/copilot-instructions.md` or `~/AI/AGENTS.md` is loaded. Restart Copilot after changing symlinks. |
| Skills not visible | Run `/skills`; verify `~/.copilot/skills` points at `~/AI/skills-without-plugins` and `SKILL.md` files have valid frontmatter. |
| Hooks not firing | Run `/env` to inspect loaded hooks; validate JSON; restart Copilot after changes. |
| Graphify not prioritized | Confirm `AGENTS.md` graphify section is loaded and that an ancestor `graphify-out/graph.json` exists. |
| MCP missing | Run `/mcp`; inspect `~/.copilot/mcp-config.json`. |
