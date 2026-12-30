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

On a new machine, clone this repo, link it at `~/ai` (the hook command uses that path) and run
`scripts/permissions.sh`. It needs Node 22.22 or later.

## Claude Code settings: shared and per machine

`~/.claude/settings.json` must be a real file on each machine, not a link into a repository. Claude Code saves
plugin, marketplace, model and theme choices there, so a linked file hands one machine's choices to all of them.
Claude Code has no second user-level file for local overrides.

If the link leaves your home folder, for example to `C:\Repositories`, rulesync refuses to write through it. Claude
Code then gets no rules, yet the run exits 0 and `--check` reports everything up to date.

| Setting | Set in | Reaches |
| --- | --- | --- |
| Permission rules | `.rulesync/permissions.jsonc` | Every machine, on the next `scripts/permissions.sh` |
| Shared preferences | The `claudecode` block of the same file | Every machine, on the next `scripts/permissions.sh` |
| Plugins and marketplaces | `plugins:` in `local.yaml`, applied by `scripts/plugins.sh`, or `/plugin` | This machine |
| Everything else, such as model, theme, status line and hooks | Claude Code, or the file itself | This machine |

Shared preferences are merged in, so the machine's other settings stay. Removing one from the `claudecode` block
does not remove it from machines that already have it. rulesync refuses settings that run a command, such as
`statusLine`. This repo is public, so keep private values in the machine's own file.

To turn a linked file into a local one, keeping its current content:

```bash
cp -L ~/.claude/settings.json ~/.claude/settings.json.local
mv -f ~/.claude/settings.json.local ~/.claude/settings.json
```

Then remove the link from `links:` in `local.yaml`. Convert every machine before deleting the file they share: a
machine that is still linked loses its settings when it pulls the deletion. `scripts/doctor.sh` warns while the file
is a link.

## Limits

- The guard matches command text. It stops mistakes, not a script that builds a command or path at run time.
- It lets the client decide when Node or the guard file is missing, and blocks when the rules file cannot be parsed.
- A Claude Code MCP rule is a whole server (`mcp__mcpx`) or one exact tool
  (`mcp__mcpx__memory__delete_entities`). A partial wildcard matches nothing.

## Update rulesync

The version is pinned in `scripts/permissions.sh` because majors with breaking changes are frequent. After a bump,
read the `--dry-run` output, and check that a denied command such as `cat server.pem` on a dummy file is still blocked
in each hook client. A hook can load and still block nothing if a client changes its reply format.
