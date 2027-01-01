# Permissions

One rules file, [`.rulesync/permissions.jsonc`](../.rulesync/permissions.jsonc), covers every agent client on
the machine. [rulesync](https://github.com/dyoshikawa/rulesync) writes it into each client's user-level settings.

| Client | How the rules apply | Written to |
| --- | --- | --- |
| Claude Code | Native allow, ask and deny | `~/.claude/settings.json` |
| OpenCode | Native allow, ask and deny, plus the guard hook for denies | `~/.config/opencode/opencode.json`, `plugins/rulesync-hooks.js` |
| Copilot CLI | Guard hook: deny and ask | `~/.copilot/hooks/copilot-hooks.json` |
| Goose | Guard hook: deny only | `~/.agents/plugins/rulesync/hooks/hooks.json` |

Copilot CLI has no user-level command rules and Goose can only allow or block whole tools, so both run
[`permission-guard.mjs`](../.rulesync/hooks/permission-guard.mjs) before each tool call. It reads the same rules
file, so there is no second list to keep up. Not covered: VS Code Copilot (its
`chat.tools.terminal.autoApprove` user setting is maintained by hand), Cline, Kilo and Codex.

## Change a rule

1. Edit `.rulesync/permissions.jsonc`. Keep the order allow, ask, deny, because OpenCode applies the last match.
2. `scripts/permissions.sh --dry-run`, then `scripts/permissions.sh`.

The guard hook reads the file on every call, so Copilot CLI and Goose pick a change up without step 2.
`scripts/permissions.sh --check` exits 1 when a client's settings no longer match.

Change rules here rather than in a client: the next run replaces the permission lists rulesync manages. That
includes "always allow" answers saved to `~/.claude/settings.json`. Other settings in those files are kept.

The `claudecode` block also holds preferences every machine shares. See [Claude Code settings](claude-code-settings.md)
for those, and for setting up the file on a machine.

On a new machine, follow [Set up or update a machine](getting-started.md), which runs the script. The hook command
looks for this repo at `~/ai`, in lower case, which matters on Linux.

## Limits

- The guard matches command text. It stops mistakes, not a script that builds a command or path at run time.
- It lets the client decide when Node or the guard file is missing, and blocks when the rules file cannot be parsed.
- A Claude Code MCP rule is a whole server (`mcp__mcpx`) or one exact tool
  (`mcp__mcpx__memory__delete_entities`). A partial wildcard matches nothing.

## Update rulesync

The version is pinned in `scripts/permissions.sh` because majors with breaking changes are frequent. After a bump,
read the `--dry-run` output, and check that a denied command such as `cat server.pem` on a dummy file is still blocked
in each hook client. A hook can load and still block nothing if a client changes its reply format.
