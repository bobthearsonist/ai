# Plugins

`local.yaml` lists the plugins this machine installs under `plugins:`. `scripts/plugins.sh`
installs them; `scripts/sync.sh` reads which plugins are listed.

## Keep skills from loading twice

A client that loads a plugin and also reads a skill folder containing the same skills lists
each one twice. To prevent that, `sync.sh` builds two views next to `skills/` and `agents/`:

| Folder | Contains | Read by |
|---|---|---|
| `skills/`, `agents/` | everything | clients without plugin support |
| `skills-without-plugins/`, `agents-without-plugins/` | everything except items a configured plugin delivers | Claude Code, Copilot CLI |

An item counts as plugin-delivered when it is tied to a plugin listed under `plugins:` on this
machine by:

- a `local.yaml` collection with `plugin: <name>`, for all its skills and agents
- a single object-form collection item with `plugin: <name>`, for just that item
- an `external-skills.yaml` entry with `plugin: <name>`
- `plugins.<name>.delivers` in `local.yaml`, one skill name or a list of them, for skills the
  plugin also ships on this machine, such as this repo's internal skills, without naming that
  plugin in shared files. Sync warns about a name that is not in `skills/`.

A machine that does not configure the plugin keeps those items in the views. Run
`./scripts/sync.sh` after changing `plugins:` to rebuild the views.
