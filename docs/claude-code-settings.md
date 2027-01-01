# Claude Code settings

Each machine has its own `~/.claude/settings.json`. Rules and preferences that every machine shares are merged into it
from this repo, and plugins are chosen per machine.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  rules["Shared rules and preferences<br/>.rulesync/permissions.jsonc"]:::ours
  local["This machine's plugins<br/>local.yaml, not committed"]:::ours
  claude["Claude Code<br/>model, theme, plugin changes"]:::outside
  settings["~/.claude/settings.json<br/>a real file on each machine"]:::ours
  rules -->|"permissions.sh merges them in"| settings
  local -->|"plugins.sh turns plugins on"| settings
  claude -->|"saves choices made while using it"| settings
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. What writes to a machine's settings file. Blue is this setup, grey is Claude Code itself.*

| Setting | Set in | Reaches |
| --- | --- | --- |
| Permission rules | `.rulesync/permissions.jsonc` (see [Permissions](permissions.md)) | Every machine, on the next `scripts/permissions.sh` |
| Shared preferences | The `claudecode` block of the same file | Every machine, on the next `scripts/permissions.sh` |
| Plugins and marketplaces | `plugins:` in `local.yaml`, applied by `scripts/plugins.sh` (see [Plugins](plugins.md)), or `/plugin` | This machine |
| Everything else, such as model, theme, status line and hooks | Claude Code, or the file itself | This machine |

Never link the file into a repository. Claude Code saves plugin choices there, so a link gives one machine's plugins to
every machine that shares the file. Claude Code has no second user-level file for local overrides.

## Set up a machine

These steps suit a new machine and one whose settings are still a link. Run them in Bash (Git Bash on Windows), after
[Set up or update a machine](getting-started.md). `permissions.sh` needs Node 22.22 or later.

1. Update this repo, then see what the machine has:

   ```bash
   cd ~/AI && git pull --ff-only
   if [ -L ~/.claude/settings.json ]; then echo "linked: do step 2"
   elif [ -f ~/.claude/settings.json ]; then echo "already local: go to step 3"
   else echo "new machine: go to step 3"; fi
   ```

2. Replace the link with a copy of what it points to, which keeps every current setting:

   ```bash
   cp -L ~/.claude/settings.json ~/.claude/settings.json.local
   mv -f ~/.claude/settings.json.local ~/.claude/settings.json
   ```

   Then remove the entry with `target: ~/.claude/settings.json` from `links:` in `local.yaml`. Do this before step 4:
   when a link leaves the home folder, for example to `C:\Repositories`, rulesync won't write through it. Claude Code
   then gets no rules, yet the run exits 0 and `--check` reports everything up to date.

3. Choose what this machine gets. Nothing is on by default: list the plugins it should have under `plugins:` in
   `local.yaml`, and the skill repos it should sync under `collections:`. Then apply both:

   ```bash
   ./scripts/plugins.sh --dry-run
   ./scripts/plugins.sh
   ./scripts/sync.sh
   ```

   A converted machine starts with every plugin the shared file had. [Drop](#drop-a-plugin-from-a-machine) the ones it
   shouldn't have.

4. Merge in the shared rules and preferences:

   ```bash
   ./scripts/permissions.sh --dry-run
   ./scripts/permissions.sh
   ```

5. Add the status line, and connect the usage gate to it, with
   [Client setup](client-support.md#status-line-and-usage-gate). Add any hooks of your own to `~/.claude/settings.json`
   yourself. rulesync refuses settings that run a command, such as `statusLine`, so none of these arrive in step 4.
6. Check it. `./scripts/doctor.sh` should print `OK   Claude Code settings are local to this machine`, and
   `./scripts/permissions.sh --check` should end with `All files are up to date`.

Convert every machine before you delete a settings file they shared: a machine that is still linked loses its settings
when it pulls the deletion.

## Drop a plugin from a machine

Uninstalling is not enough when the plugin's repo is also a collection: `sync.sh` keeps linking its skills, and without
the plugin Claude Code loads them from there instead. `plugins.sh` ignores plugins you no longer list, and `sync.sh`
leaves old links behind, so do all of these:

1. In `local.yaml`, remove the plugin from `plugins:` and its repo from `collections:`.
2. Uninstall it from each client that has it:

   ```bash
   claude plugin uninstall <name>@<marketplace>
   copilot plugin uninstall <name>
   ```

3. Delete the links to its repo, then rebuild what the clients read:

   ```bash
   cd ~/AI
   find skills agents hooks -type l -lname '*/<repo-folder>/*' -print -delete
   ./scripts/sync.sh
   ```

4. If nothing else from a marketplace is used, remove it: `claude plugin marketplace remove <marketplace>`.

`claude plugin list` in a new session should no longer show it. Files the collection linked elsewhere through `links:`,
such as a status line script, stay until you remove them.

## Change a shared preference

Edit the `claudecode` block of `.rulesync/permissions.jsonc`, then run `scripts/permissions.sh` on each machine. The
machine's other settings stay. Removing a preference from the block does not remove it from machines that already have
it. This repo is public, so keep private values in the machine's own file.
