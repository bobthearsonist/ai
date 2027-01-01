# Client setup

Link each AI client on a machine to this repo, so that they all load the same instructions, skills, agents and
permission rules. This is the only page with those commands.

[Set up or update a machine](getting-started.md) comes first: it puts this repo at `~/AI` and fills the folders that
the clients read.

| Client | Instructions | Skills | Agents | Plugins | Permissions |
| --- | --- | --- | --- | --- | --- |
| [Claude Code](#claude-code) | link | link, without plugin skills | link, without plugin agents | `plugins.sh` | `permissions.sh` |
| [Copilot CLI and VS Code](#copilot-cli-and-vs-code) | link | link, without plugin skills | single files | `plugins.sh` | `permissions.sh`, not for VS Code |
| [OpenCode](#opencode) | link | link, all | link, all | not supported | `permissions.sh` |
| [Goose](#goose) | link | link, all | not shared | not supported | `permissions.sh` |
| [Cline](#cline) | by hand | not supported | not supported | not supported | by hand |

Claude Code and Copilot CLI get some skills from plugins. They read the `*-without-plugins` folders, which leave those
out, so that no skill is listed twice. [Plugins](plugins.md#keep-skills-from-loading-twice) says how that works.

MCP servers are a separate setup, in
[ai-infrastructure, client configuration](https://github.com/bobthearsonist/ai-infrastructure/blob/main/clients/readme.md).

## The link command

Use Bash or Zsh; on Windows, Git Bash. Define this in the shell first, because every section below uses it. It replaces
a link, and leaves a real file or folder alone.

```bash
export MSYS=winsymlinks:nativestrict   # Windows: make real links, not copies
ai_link() {   # ai_link <path in this repo> <path the client reads>
  if [ -e "$2" ] && [ ! -L "$2" ]; then echo "SKIPPED $2 is not a link"; return 1; fi
  mkdir -p "$(dirname "$2")" && ln -sfn "$HOME/AI/$1" "$2" && echo "linked $2"
}
```

`SKIPPED` means that the client already has its own file or folder there. Move it aside, run the command again, and
delete the old one once the client shows the skills you expect. The [migration guide](migration-guide.md) says how to
bring skills from it along.

On Windows, links need Developer Mode or an elevated shell, as `sync.sh` does.

## Claude Code

```bash
ai_link clients/claude-code/CLAUDE.md ~/.claude/CLAUDE.md
ai_link skills-without-plugins ~/.claude/skills
ai_link agents-without-plugins ~/.claude/agents
```

`clients/claude-code/CLAUDE.md` imports `~/AI/AGENTS.md` and adds the rules that only apply to Claude Code.

`~/.claude/settings.json` is never a link. [Claude Code settings](claude-code-settings.md) says what goes in it, and how
to turn a linked one into a file of its own.

### Status line and usage gate

Both are optional and come from [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue). The
[status line](https://github.com/bobthearsonist/ai-catalogue/blob/main/statusline/README.md) shows context, cost and
usage limits. The [usage gate](https://github.com/bobthearsonist/ai-catalogue/blob/main/plugins/usage-gate/README.md)
stops sessions before a limit is used up. Only the status line is told how much you have used, so **the gate stops
nothing until it is connected to the status line**.

1. In `local.yaml`, add the script to the catalogue's collection and the gate to `plugins:`. Leave out what you don't
   want.

   ```yaml
   collections:
     ai_catalogue:
       path: ~/Repositories/ai-catalogue-published
       ref: origin/main
       links:
         - source: statusline/statusline.sh
           target: ~/.claude/statusline.sh

   plugins:
     usage-gate:
       mode: published
       marketplace: bobthearsonist
       marketplace_source: bobthearsonist/ai
   ```

2. Apply it with `./scripts/plugins.sh`, then `./scripts/sync.sh`. Sync keeps a `~/.claude/statusline.sh` that is a
   file of this machine's own.
3. Add the `statusLine` setting from the
   [status line's page](https://github.com/bobthearsonist/ai-catalogue/blob/main/statusline/README.md#set-it-up) to
   `~/.claude/settings.json`. Do this before step 4, or the gate has no status line to keep.
4. For the gate, start a new session, run `/usage-gate:usage-gate` and ask it to connect the status line.
5. After the first reply, check in a terminal that the gate works. This sets the limit to 0% for one message, which
   must be stopped with `USAGE GATE`:

   ```bash
   USAGE_GATE_5H=0 claude -p "hi"
   ```

## Copilot CLI and VS Code

```bash
ai_link AGENTS.md ~/.copilot/copilot-instructions.md
ai_link skills-without-plugins ~/.copilot/skills
```

Keep `~/.copilot/agents` a real folder. A repository that has agents for Copilot links them into it one by one, with
`links:` in `local.yaml`: see [Agents that differ per client](collections.md#agents-that-differ-per-client).

VS Code's Copilot harness reads the same folder, so it needs no setting of its own. Two differences:

- Permission rules don't reach VS Code. Its `chat.tools.terminal.autoApprove` setting is kept by hand.
- The deprecated Local harness reads the skills, but not the instructions or agents.

[GitHub Copilot CLI](copilot-cli.md) covers its settings, status line, hooks and extensions.

## OpenCode

```bash
ai_link AGENTS.md ~/.config/opencode/AGENTS.md
ai_link skills ~/.config/opencode/skills
ai_link agents ~/.config/opencode/agents
```

- **Instructions:** without a global `AGENTS.md`, OpenCode reads `~/.claude/CLAUDE.md` and with it the rules for Claude
  Code. Don't list `~/AI/AGENTS.md` under `instructions` in `opencode.json` as well.
- **Agents:** agents made for OpenCode go in `~/.config/opencode/agent`, which it reads too. See
  [Agents that differ per client](collections.md#agents-that-differ-per-client).
- **Skills:** OpenCode also reads `~/.claude/skills`. When both folders have a skill, its own folder wins, so each skill
  is there once.

## Goose

```bash
ai_link AGENTS.md ~/.config/goose/AGENTS.md
ai_link skills ~/.config/goose/skills
```

On Windows, the folder is `"$APPDATA/Block/goose/config"` instead of `~/.config/goose`.

- **Instructions:** if `config.yaml` sets `CONTEXT_FILE_NAMES`, that list has to include `AGENTS.md`.
- **Skills:** Goose also reads `~/.claude/skills`, which lacks the skills that plugins deliver, so it needs this link
  even where Claude Code is set up.
- **Permissions:** Goose can only be told to refuse a command, not to ask first. See [Permissions](permissions.md).

## Cline

Cline has no Agent Skills support. Use the project's `.clinerules`, or add a folder with the rules to the workspace.

## Check it

1. Run `~/AI/scripts/doctor.sh`. It fails on broken links and on plugins that are loaded twice, and warns about a
   client that isn't linked. Ignore that warning for a client this machine doesn't have.
2. Restart the client and see what it loads:

   | Client | Command |
   | --- | --- |
   | Claude Code | `/skills` and `/memory` in a session |
   | Copilot CLI | `copilot skill list`, and `/instructions` in a session |
   | OpenCode | `opencode debug agents`, and ask it which skills it has |
   | Goose | `goose skills list` |
