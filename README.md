# AI Repository

![Portable AI Toolkit hero image](docs/assets/portable-ai-toolkit.svg)

Make the work you have invested in **skills and agents** portable across AI clients, machines, and repos.

This is for people who are tired of rebuilding the same AI workflows in Copilot, Claude Code, OpenCode, and project-local folders. Keep your real skill sources in repos you own, sync them into one shared toolkit, and point each client at the same reusable capabilities.

## Quick Start

```bash
# 0. Install the required YAML parser.
brew install yq

# 1. Clone and initialize the toolkit without fetching external skills yet.
git clone git@github.com:bobthearsonist/ai.git ~/AI
cd ~/AI
./setup.sh --skip-sync

# 2. Register your existing skills repo in local.yaml.
# Edit collections.personal.path and the skills list.
${EDITOR:-vi} local.yaml

# 3. Sync local collections and git-managed skills into ~/AI/skills.
./scripts/sync.sh
```

Then link your AI clients with [Client setup](docs/client-support.md), and check the result with `./scripts/doctor.sh`.

For the whole machine, with the public [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue), plugins and permission rules, follow [Set up or update a machine](docs/getting-started.md) instead.

## Need More Detail?

- **Set up or update a machine, add or remove a skill:** [Set up or update a machine](docs/getting-started.md)
- **Link Claude Code, Copilot, VS Code, OpenCode or Goose:** [Client setup](docs/client-support.md)
- **Connect clients to MCP servers:** [ai-infrastructure, client configuration](https://github.com/bobthearsonist/ai-infrastructure/blob/main/clients/readme.md)
- **Configure terminal GitHub Copilot CLI:** [GitHub Copilot CLI](docs/copilot-cli.md)
- **Bring existing local skills under this workflow:** [Migration guide](docs/migration-guide.md)
- **Configure `local.yaml` collections:** [Collections reference](docs/collections.md)
- **Change what is in Claude Code's settings file:** [Claude Code settings](docs/claude-code-settings.md)
- **Change a permission rule:** [Permissions](docs/permissions.md)
- **Develop plugins and choose dev or published copies:** [Plugins](docs/plugins.md)
- **Add or improve a shared skill:** [Contributing](CONTRIBUTING.md)
- **Understand the repo layout:** [Skills and agents architecture](docs/skills-agents-architecture.md)

## What Lives Here

This repo is a portability layer, not a dumping ground. It keeps the shared contract in one place and lets the actual skill sources live where they make sense.

**Source of truth:** `AGENTS.md` for shared instructions, `external-skills.yaml` for repo-managed skills, `local.yaml.example` for the collection template, `rules/` for tiny constraints, `prompts/` for reusable prompt text, `.rulesync/permissions.jsonc` for client permissions (see [Permissions](docs/permissions.md)), and `setup.sh` plus `scripts/` for automation.

**Local machine config:** `local.yaml` is gitignored and points at your personal, work, or team skill repos. This is where paths differ by machine.

**Generated/synced output:** `skills/`, `agents/`, their `*-without-plugins` views, and other collection links are produced by `scripts/sync.sh`. Do not make personal skills there directly; edit the source repo and sync again.

## Core Workflow

1. Keep your real skill source in a repo you own, such as `~/Repositories/my-ai-skills/skills/<name>/SKILL.md`.
2. Register that repo in `local.yaml` under `collections`.
3. Run `./scripts/sync.sh`.
4. Link your AI clients once, with [Client setup](docs/client-support.md).
5. Share broadly useful improvements by PR rather than editing synced output.

See the [migration guide](docs/migration-guide.md) for the full path from existing local skills to shared project or team skills.

## Repository Model

This repo separates source-of-truth content from generated/synced output:

- **Catalogue skills** are most of the portable ones. They live in the public [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue), and a machine gets the ones its `local.yaml` lists.
- **Internal skills** operate this toolkit. They live in this repo and are listed in `external-skills.yaml` with `type: internal`.
- **Git-fetched skills** from public sources are listed in `external-skills.yaml` with `type: git`; `sync.sh` copies them into `skills/`.
- **Personal or work skills** live in your own repos and are listed in `local.yaml`; `sync.sh` symlinks them into `skills/`.
- **Project-shared skills** should live in the project repo that needs them, usually under `.github/skills/` or `.claude/skills/`, when they are about that project. `local.yaml` can [serve them everywhere](docs/collections.md#skills-in-the-repository-they-are-about).
- **Plugins** are repos that also ship as Claude-format plugins (skills, agents, commands and hooks together). `local.yaml` lists them under `plugins:`; `scripts/plugins.sh` makes Claude Code and Copilot CLI load the working copy (`dev`) or the published one on each machine. See [Plugins](docs/plugins.md).

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md). In short: update source files, not synced output; keep skills focused and triggerable; include verification steps; and run `./scripts/doctor.sh` before opening a PR.

## Related Docs

- [Shell integration](docs/shell-integration.md)
- [Context Lens setup](https://github.com/bobthearsonist/ai-infrastructure/blob/main/platform/context-lens/README.md) (in ai-infrastructure)
