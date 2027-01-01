# AI Repository

![Portable AI Toolkit hero image](docs/assets/portable-ai-toolkit.svg)

**Write a skill, agent or rule once, and use it in every AI client on every machine.** This toolkit links shared
instructions, skills and agents into Claude Code, GitHub Copilot, VS Code, OpenCode and Goose, turns on plugins, and
writes one set of permission rules to all of them. The skills stay in repositories you own; it doesn't host or run
anything.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  catalogue["ai-catalogue<br/>portable skills, usage gate,<br/>status line"]:::ours
  own["Your own repositories<br/>private and project skills"]:::outside
  ai["ai, this repository<br/>instructions, rules, sync"]:::ours
  clients["AI clients on your machine"]:::outside
  infra["ai-infrastructure<br/>tools for the clients,<br/>as MCP servers"]:::ours
  services["Your services and data"]:::outside
  catalogue -->|"skills and plugins"| ai
  own -->|"skills and agents"| ai
  ai ==>|"everything they load"| clients
  clients -->|"tool calls"| infra
  infra -->|"searches, reads, acts"| services
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. Which repository does what. Blue is this set of public repositories, grey is outside it. Start with this one; each
works without the others.*

## Quick Start

Needs Git and [`yq`](https://github.com/mikefarah/yq) v4 by Mike Farah.

```bash
git clone https://github.com/bobthearsonist/ai.git ~/AI
cd ~/AI
./setup.sh --skip-sync
${EDITOR:-vi} local.yaml      # under "personal", set the path of your skills repository and the skills you want
./scripts/sync.sh
```

Then link your AI clients with [Client setup](docs/client-support.md), and check the result with `./scripts/doctor.sh`.

To set up a whole machine, with the public catalogue, plugins and permission rules, follow
[Set up or update a machine](docs/getting-started.md) instead.

## Repository Model

- **`external-skills.yaml`** lists what every machine gets: the skills of this toolkit, and public skills of others.
- **`local.yaml`** lists what one machine uses on top: the catalogue, private skills and plugins. It is never committed.
- **`skills/` and `agents/`** are output of `sync.sh`, except for the toolkit's own skills. Edit the source and sync again.

[Where a skill belongs](docs/skills-agents-architecture.md#where-a-skill-belongs) picks the repository for a new skill, and
[Sync Flow](docs/skills-agents-architecture.md#sync-flow) says how each kind is registered.

## Repo Map

| Path | What |
| --- | --- |
| `AGENTS.md` | The instructions that every client loads |
| `clients/` | Entry files for clients that need more than `AGENTS.md` |
| `.rulesync/` | The permission rules, and the hook that applies them |
| `scripts/`, `setup.sh` | Sync, plugins, permissions and the check |
| `rules/`, `prompts/` | Short constraints, and text to reuse |
| `evals/` | Tests of the instructions and skills |
| `plans/` | Changes in progress that a machine may have to act on |

## Links

- **Set up or update a machine, add or remove a skill:** [Set up or update a machine](docs/getting-started.md)
- **Link Claude Code, Copilot, VS Code, OpenCode or Goose:** [Client setup](docs/client-support.md)
- **Connect clients to MCP servers:** [ai-infrastructure, client configuration](https://github.com/bobthearsonist/ai-infrastructure/blob/main/clients/readme.md)
- **See what the catalogue has:** [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue)
- **Write a `local.yaml` entry:** [Collections](docs/collections.md)
- **Choose or develop plugins:** [Plugins](docs/plugins.md)
- **Change a permission rule:** [Permissions](docs/permissions.md)
- **Understand how it works, or place a new skill:** [Skills and agents architecture](docs/skills-agents-architecture.md)
- **Bring in skills you already have:** [Migration guide](docs/migration-guide.md)
- **Configure one client:** [Claude Code settings](docs/claude-code-settings.md), [GitHub Copilot CLI](docs/copilot-cli.md)
- **Add shell helpers:** [Shell integration](docs/shell-integration.md)
- **Contribute:** [Contributing](CONTRIBUTING.md)
