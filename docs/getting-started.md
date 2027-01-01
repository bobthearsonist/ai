# Set up or update a machine

`local.yaml` names what a machine uses. Three scripts bring it to the clients: `sync.sh` the skills and agents,
`plugins.sh` the plugins, and `permissions.sh` the permission rules.
[Skills and agents architecture](skills-agents-architecture.md#the-parts) shows how the parts fit together.

Every machine gets the skills in `external-skills.yaml`. Everything else is off until `local.yaml` lists it.

Run every command in Bash or Zsh; on Windows, in Git Bash with Developer Mode on. The examples keep repositories in
`~/Repositories`; use the folder this machine has them in.

## Set up a new machine

| Needs | For |
| --- | --- |
| Git | Everything |
| [`yq`](https://github.com/mikefarah/yq) v4 by Mike Farah | Every script. The Python package of the same name doesn't work |
| The AI clients | `plugins.sh` skips a client that isn't installed |
| Node 22.22 or later | `permissions.sh`, and the rules in Copilot CLI, OpenCode and Goose |
| `jq` | The Claude Code status line, and the hook that guards synced skill folders |

1. Get this repo. It has to be at `~/AI`; a link there to another folder works too.

   ```bash
   git clone https://github.com/bobthearsonist/ai.git ~/AI
   cd ~/AI
   ./setup.sh --skip-sync
   ```

   `setup.sh` creates `local.yaml` and turns on the git hooks that sync after each pull. On Linux, also run
   `ln -s ~/AI ~/ai`: the permission hook uses that spelling.

2. Get [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue), where most portable skills live. The second
   checkout, `-published`, is the one that clients read: it holds only merged work.

   ```bash
   git clone https://github.com/bobthearsonist/ai-catalogue.git ~/Repositories/ai-catalogue
   git -C ~/Repositories/ai-catalogue worktree add --detach ~/Repositories/ai-catalogue-published origin/main
   ```

3. Say what this machine uses in `local.yaml`. A *collection* is a repository and the skills you want from it. Replace the
   example `personal` collection with your own, or delete it.

   ```yaml
   collections:
     ai_catalogue:
       path: ~/Repositories/ai-catalogue-published
       ref: origin/main
       skills:
         - doc-style
         - security

   plugins:
     ai-repo-management:
       mode: published
       marketplace: bobthearsonist
       marketplace_source: bobthearsonist/ai
       delivers: ai-repo-management   # the skill it brings, so that no client lists it twice
   ```

   The [catalogue](https://github.com/bobthearsonist/ai-catalogue#catalogue) lists what there is.
   [Collections](collections.md) explains the entries for skill repositories, and [Plugins](plugins.md) those for
   plugins.

4. Install the plugins and link the skills:

   ```bash
   ./scripts/plugins.sh --dry-run
   ./scripts/plugins.sh
   ./scripts/sync.sh
   ```

   - Sync skips a collection whose folder is missing and still ends with `Done!`, so look for `SKIPPED`.
   - When two plugins come from a marketplace that is new to Copilot CLI, the first `plugins.sh` ends with an error that
     it is `already registered`. The plugins are installed all the same, and a second run ends without errors.

5. Link each client, and set up the status line and usage gate if you want them: [Client setup](client-support.md).
6. Write the shared permission rules to the clients: run `./scripts/permissions.sh --dry-run`, then
   `./scripts/permissions.sh`. See [Permissions](permissions.md).
7. Connect the clients to MCP servers, if this machine runs them:
   [ai-infrastructure, client configuration](https://github.com/bobthearsonist/ai-infrastructure/blob/main/clients/readme.md).
8. Check it: `./scripts/doctor.sh` must report no `FAIL`. Then follow [Check it](client-support.md#check-it).

## Update a machine

1. **Look for plans before you pull.** When a change needs work on each machine, a plan in this repo says what to do
   and in which order. Pulling first can break the machine.

   ```bash
   git -C ~/AI fetch
   git -C ~/AI ls-tree --name-only origin/main plans/
   ```

   Read the ones that apply with `git -C ~/AI show origin/main:plans/<name>.md`, and check the
   [open pull requests](https://github.com/bobthearsonist/ai/pulls) for more.

2. Pull, then sync. Each sync also moves every collection with a `ref` to its newest merged commit, so this updates the
   skills of all those repositories.

   ```bash
   cd ~/AI
   git pull --ff-only
   ./scripts/sync.sh
   ```

   A pull that brings something in syncs by itself, through the git hook.

3. Update the plugins, unless they [update by themselves](plugins.md#automatic-updates):

   ```bash
   claude plugin update <name>@<marketplace>
   copilot plugin update <name>@<marketplace>
   ```

4. Run `./scripts/permissions.sh`, then `./scripts/doctor.sh`.

## Add a skill

A skill that is merged into the catalogue, or into your own skill repository, stays off until `local.yaml` names it.

1. Add its name under `skills:` of the collection for its repository. A repository that isn't in `local.yaml` yet
   needs a [collection](collections.md) first.
2. Run `./scripts/sync.sh`, and check that `ls ~/AI/skills/<name>/SKILL.md` finds it.
3. Start a new session in the client.

## Remove a skill

This takes it off one machine. To remove it from a plugin that other machines use, follow
[the safe order](plugins.md#automatic-updates).

`sync.sh` never deletes the link of an entry you took out, so delete it too:

1. Take the name out of `local.yaml`.
2. Delete its link, then sync:

   ```bash
   rm ~/AI/skills/<name>
   ~/AI/scripts/sync.sh
   ```

A skill from `external-skills.yaml` comes back with every sync, because that file is the same on every machine.

## Remove a plugin or a whole repository

Uninstalling a plugin isn't enough when its repository is also a collection. `sync.sh` goes on linking its skills, and
without the plugin Claude Code loads them from there.

1. In `local.yaml`, take the plugin out of `plugins:` and the repository out of `collections:`.
2. Uninstall the plugin from each client that has it:

   ```bash
   claude plugin uninstall <name>@<marketplace>
   copilot plugin uninstall <name>
   ```

3. Delete the links into the repository, then sync:

   ```bash
   cd ~/AI
   find skills agents hooks -type l -lname '*/<repo-folder>/*' -print -delete
   ./scripts/sync.sh
   ```

4. If nothing else comes from the marketplace, remove it: `claude plugin marketplace remove <marketplace>`.

Files that the collection linked elsewhere through `links:`, such as a status line, stay until you delete them.

## When a skill doesn't show up

1. `ls -la ~/AI/skills/<name>`. If it is missing, `local.yaml` doesn't list it, or the last `sync.sh` skipped its
   collection.
2. If the link is there but broken, the collection's `path` or `skills_dir` is wrong, or its checkout is too old to have the
   skill. `sync.sh` warns when it can't update one.
3. If a plugin delivers it, Claude Code and Copilot CLI get it only from that plugin. Check that it is turned on with
   `claude plugin list` or `copilot plugin list`.
4. `SKILL.md` needs `name` and `description` in its frontmatter.
5. The client needs its [link](client-support.md), and a new session.
