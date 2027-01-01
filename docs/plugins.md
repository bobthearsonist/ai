# Plugins

Some source repos ship as Claude-format plugins: a `.claude-plugin/plugin.json`
with `skills/`, `agents/`, `commands/` and `hooks/` that install together.
Claude Code and GitHub Copilot CLI both load this format, hooks included. (Copilot CLI
skips the hooks of a plugin that has a `SKILL.md` at its root.)
Skills and agents can reach those clients only through a plugin or through
this repo's sync; hooks and commands only through a plugin.

This repo decides, per machine, **which copy** of each plugin those clients
load, and keeps the clients from loading a plugin's skills twice.

## Dev and published copies

| Mode | Loads | Edits reach a client | Use on |
|---|---|---|---|
| `dev` | your working copy, in place, from a local marketplace | next session, or `/reload-plugins` in Claude Code; no commit, version bump or publish | the machine where you develop the plugin |
| `published` | the copy in the plugin's own marketplace | after you publish and run the client's `plugin update` | every other machine |

Both modes use the same plugin name, so a skill keeps its name
(`usage-gate:usage-gate`) whichever copy is loaded. Both clients let a
plugin shadow a same-named one, so only one copy may be enabled at a time.

## Configure

In `local.yaml` (see `local.yaml.example`):

```yaml
dev_marketplace:
  name: local
  root: ~/Repositories        # must contain each dev plugin's folder

plugins:
  ai-private:
    mode: dev                 # dev | published
    path: ai-private          # working copy, relative to root
    marketplace: bobthearsonist
  obsidian:
    mode: published
    marketplace: obsidian-skills
    marketplace_source: obsidianmd/obsidian-skills   # added when not registered
```

`root` must be a real parent folder of the plugin folders. Both clients skip
symlinks that point outside a local marketplace, so a folder of links to your
repos does not work.

Then apply it:

```bash
./scripts/plugins.sh --dry-run   # show what would change
./scripts/plugins.sh
```

`plugins.sh`:

1. Writes `<root>/.claude-plugin/marketplace.json` listing every plugin that has
   a `path`. It refuses to overwrite a `marketplace.json` it did not write.
2. For Claude Code and Copilot CLI, registers any missing marketplace, installs
   or enables the chosen copy (Claude Code at user scope), and disables every
   other copy of the same plugin, in every Claude Code scope.
3. When Claude Code installs a copy for the first time, carries over the plugin
   options set on the other copy, because options are stored per plugin id
   (`name@marketplace`). Sensitive options are not copied.

It leaves two kinds of copy alone:

- **Synced from claude.ai** (`name@synced`). Claude Code's CLI cannot disable
  these, and does not load one while an installed plugin has the same name. Turn
  it off in claude.ai if you don't want it at all.
- **Installed directly in Copilot CLI** (`copilot plugin install owner/repo:path`).
  This counts as the published copy, for when Copilot rejects the marketplace.
  Copilot has deprecated direct installs, so once the marketplace works, run
  `copilot plugin uninstall <name>` and then `plugins.sh`. In `dev` mode, or when
  the marketplace copy is enabled too, `plugins.sh` reports the direct install as a
  conflict for you to uninstall.

Claude Code records these choices in `~/.claude/settings.json`, so they stay on this machine only when that
file is [local rather than a link](claude-code-settings.md).

It only acts on differences, so re-running it is safe. Run `./scripts/doctor.sh`
to check the result: it fails when a client enables two copies of one plugin.

## Keep skills from loading twice

A client that loads a plugin and also reads a skill folder containing the same
skills lists each one twice: Claude Code shows `ai-repo-management` and
`ai-repo-management:ai-repo-management`; Copilot CLI keeps the first it finds. To prevent
that, `sync.sh` builds two views next to `skills/` and `agents/`:

| Folder | Contains | Read by |
|---|---|---|
| `skills/`, `agents/` | everything | clients without plugin support (OpenCode, Goose) |
| `skills-without-plugins/`, `agents-without-plugins/` | everything except items a configured plugin delivers | Claude Code, Copilot CLI |

An item counts as plugin-delivered when it is tied to a plugin listed under
`plugins:` on this machine by:

- a `local.yaml` collection with `plugin: <name>`, for all its skills and agents
- a single object-form collection item with `plugin: <name>`, for just that item
- an `external-skills.yaml` entry with `plugin: <name>`
- `plugins.<name>.delivers` in `local.yaml`, one skill name or a list of them, for
  skills the plugin also ships on this machine, such as this repo's internal
  skills, without naming that plugin in shared files. Sync warns about a name that
  is not in `skills/`.

A machine that does not configure the plugin keeps those items in the views.

[Client setup](client-support.md) links each client to the right folder.

## Skill reminder hook

The `ai-repo-management` plugin is rooted at that skill's own folder, so one install delivers the
skill and its hook. In Claude Code, the hook stops a session's first edit in a synced skills
folder (`~/AI/skills`, `~/.claude/skills` or `~/.copilot/skills`) and asks for the skill, which
says where the source is. The next try passes. The hook needs Bash and `jq`, and does nothing
without `jq`.

To turn it on, add this under `plugins:` in `local.yaml`, then run `./scripts/plugins.sh` and
`./scripts/sync.sh`. `delivers` keeps the skill from being listed twice.

```yaml
ai-repo-management:
  mode: published
  marketplace: bobthearsonist
  marketplace_source: bobthearsonist/ai   # added when a client has not registered it
  delivers: ai-repo-management
```

## Resource-coordination guard hooks

The `resource-coordination` plugin is rooted at the skill's own folder,
`skills/resource-coordination/` (`.claude-plugin/plugin.json`, `hooks/hooks.json`,
`hooks/run-guard.sh`). A plugin with `SKILL.md` at its root also loads that skill, so
one install delivers the skill, the hooks and the guard script together, at one
version.

- **Listed once.** A machine that also syncs the skill folder marks the skill as
  plugin-delivered with `plugins.resource-coordination.delivers: resource-coordination`
  in `local.yaml` (see [Keep skills from loading twice](#keep-skills-from-loading-twice)),
  or the skill is listed twice.
- **Versions.** The manifest has no `version`, so each commit is a new version and
  `plugin update` picks it up.
- **Launcher.** `run-guard.sh` runs under `sh`; on Windows that needs Git Bash, as
  Claude Code itself does. It runs the first `guard.py` it finds in the layouts
  below, with the first Python 3.9 or later on the machine, and exits 0 when it
  finds no guard or no Python, so a missing piece never blocks a tool call. It runs
  before every shell command and MCP call, so it prefers a Python outside `shims`
  folders: a pyenv shim alone takes longer to start than the guard takes to run.

  | Layout | `guard.py` relative to `run-guard.sh` |
  |---|---|
  | Guard and launcher copied into one folder | `./guard.py` |
  | This plugin, rooted at the skill folder | `../scripts/guard.py` |
  | A domain plugin that copies `hooks/` to its root and ships this skill under `skills/resource-coordination/` | `../skills/resource-coordination/scripts/guard.py` |

- **One enforcing copy.** When several installed plugins ship the guard, the
  [host file](../skills/resource-coordination/references/types.md#the-host-file)'s
  `guard` key names the plugin whose copy enforces; every other copy exits
  silently. Without the key, every copy enforces.
- **Copilot CLI** installs this plugin as a single skill (its `SKILL.md` is at the
  root) and does not run its hooks. Register them as a user-level Copilot hook
  instead, `~/.copilot/hooks/resource-coordination.json`, with the same
  `PreToolUse` and `SessionEnd` entries calling Copilot's installed copy:
  `sh "$HOME/.copilot/installed-plugins/<marketplace>/resource-coordination/hooks/run-guard.sh" pre-tool`.
  Use plain tool names in the shell entry's matcher (`Bash|PowerShell|Monitor`): Copilot
  compares those with its own and the Claude names, but treats any other matcher
  as a case-sensitive regex against its own lowercase names. MCP tools need a second
  `PreToolUse` entry with the same command: Copilot names them `<server>-<tool>`
  (`mcpx-hub-mcp__restart` behind a gateway called `mcpx`), not `mcp__...`, so its
  matcher is one regex per server, such as `mcpx-.*`. Check it with a call that a
  registered type guards: a deny shows that the hook runs. Copilot sends
  Claude-style payloads to these hooks, so the guard's log records the client as
  `other`.

The ledger is at `~/.resource-ledger`. Update every client on a host together:
copies of the plugin on different versions may not coordinate.

[guard-mode.md](../skills/resource-coordination/references/guard-mode.md) says
what the hook checks and how it reads a command;
[types.md](../skills/resource-coordination/references/types.md) says how the
resources it guards are registered.

## Publish

Publishing belongs to the plugin's own repo; for `ai-private` see its
`docs/PLUGIN.md`. A published copy updates only when its version changes, so
bump the version, push, and run `claude plugin update <name>@<marketplace>` or
`copilot plugin update <name>@<marketplace>` on the other machines. Plugins whose
manifest has no `version` count each commit as a new one.

## Automatic updates

A client can also update published plugins by itself. **A release that removes a skill or a hook can then reach a
machine before anyone has prepared it.**

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant A as Author
  participant M as Marketplace
  participant O as Other machines
  rect rgb(255, 240, 217)
    Note over A,O: Release first
    A->>M: publish without the skill
    M-->>O: updates by itself
    Note over O: The skill is gone
  end
  rect rgb(227, 244, 231)
    Note over A,O: Set up first
    A->>O: a plan with what to do
    O-->>A: every machine has the replacement
    A->>M: publish without the skill
    M-->>O: updates by itself
    Note over O: Only the unused copy goes
  end
```

*D1. Removing something from a plugin in the wrong order, in amber, and in the right one, in green.*

| Client | Updates by itself when | Change it in |
|---|---|---|
| Claude Code | the marketplace has auto-update on; off for `bobthearsonist` unless you turned it on | `/plugin`, **Marketplaces** |
| Copilot CLI | the marketplace has `"autoUpdate": true` under `extraKnownMarketplaces` | `~/.copilot/settings.json` |

Look for [plans](getting-started.md#update-a-machine) before you update a plugin by hand. Where auto-update is on, set the
machine up as soon as a plan asks for it. The [`machine-rollout`](https://github.com/bobthearsonist/ai-catalogue/blob/main/skills/machine-rollout/SKILL.md)
skill helps to write such a plan.

## Gotchas

- Claude Code records a cached copy when it installs a dev plugin, but loads the
  working folder. To see which folder a session loaded, run
  `claude -p --output-format stream-json --verbose` and read `plugins[].path` in
  its init event.
- Uninstalling a dev plugin from Copilot CLI only disables it and leaves
  `"<name>@<marketplace>": false` in `~/.copilot/settings.json`.
- In a hook entry, Copilot CLI on Windows runs a `powershell` key instead of
  `command` when both are present. Keep one `command` per hook; Copilot runs a
  `bash "${CLAUDE_PLUGIN_ROOT}/..."` command through Git Bash.
- Copilot CLI accepts agents as both `*.md` and `*.agent.md` and names them
  `<plugin>:<agent>`.
- VS Code can load a plugin folder through the experimental
  `chat.pluginLocations` setting; this repo does not manage that yet.
