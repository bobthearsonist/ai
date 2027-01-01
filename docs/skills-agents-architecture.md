# Skills and Agents Architecture

This repo keeps reusable AI behavior in small, portable components.

## Component Types

- **Skill:** use when the content has procedures, decision points, or substantial domain knowledge. Source format: directory with `SKILL.md`.
- **Agent:** use when you need a named specialist persona that can load skills or tools. Source format: Markdown file with frontmatter.
- **Rule:** use when the guidance is a short constraint, usually under 10 lines. Source format: plain Markdown.
- **Prompt:** use when you need reusable text that can be copied or referenced. Source format: plain Markdown.

## Skill Sources

- **Internal repo skill:** configured in `external-skills.yaml` with `type: internal`; tracked directly in this repo.
- **Third-party git skill:** configured in `external-skills.yaml` with `type: git`; copied from `.external-cache`.
- **Catalogue skill:** most portable skills, in [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue); configured in a `local.yaml` collection.
- **Personal/work skill:** configured in a `local.yaml` collection; symlinked into `skills/`.
- **Skill about one repository:** lives in that repository under `.claude/skills/`, and can be a `local.yaml` collection as well; see [Collections](collections.md#skills-in-the-repository-they-are-about).
- **Project-local skill:** configured in the project repo; read directly by the client.

## Portability Flow

```mermaid
flowchart LR
    subgraph sources["Skill sources"]
        catalogue["ai-catalogue<br/>portable skills"]
        personal["Personal skills repo<br/><code>skills/*/SKILL.md</code>"]
        team["Team/work skills repo"]
        upstream["Shared upstream skills<br/><code>external-skills.yaml</code>"]
        project["Project-local skills<br/><code>.github/skills</code>"]
    end

    subgraph toolkit["~/AI toolkit"]
        config["local.yaml<br/>machine collections"]
        sync["scripts/sync.sh<br/>fetch + symlink"]
        shared["~/AI/skills<br/>shared output"]
    end

    subgraph clients["AI clients"]
        copilot["GitHub Copilot"]
        claude["Claude Code"]
        opencode["OpenCode, Goose"]
        others["Other clients"]
    end

    catalogue -->|"register"| config
    personal -->|"register"| config
    team -->|"register"| config
    upstream -->|"fetch"| sync
    config -->|"read"| sync
    sync -->|"publish"| shared
    shared -->|"load globally"| copilot
    shared -->|"load globally"| claude
    shared -->|"load globally"| opencode
    shared -->|"adapt paths"| others
    project -. "load per repo" .-> copilot
    project -. "load per repo" .-> claude
```

*D1. Where skills come from and how they reach each client. Dotted lines are skills that a client reads from the project itself.*

## Directory Layout

```text
~/AI/
├── AGENTS.md
├── external-skills.yaml
├── local.yaml
├── local.yaml.example
├── scripts/
│   ├── sync.sh
│   ├── plugins.sh
│   ├── permissions.sh
│   └── doctor.sh
├── clients/
├── skills/
├── skills-without-plugins/
├── agents/
├── agents-without-plugins/
├── rules/
├── prompts/
└── .rulesync/
```

`skills/` and `agents/` are mostly sync output and are gitignored. Add shared repo-owned skills with `git add -f` only when they are intentionally internal toolkit skills. The `*-without-plugins` views are rebuilt by every sync for clients that load plugins; see [Plugins](plugins.md).

## Sync Flow

Every client reads `skills/`, directly or through `skills-without-plugins/`, so what lands there decides where a change must be made:

| Source | Registered in | Lands in `skills/<name>` as | Edit it in | Editing `skills/<name>` instead |
| --- | --- | --- | --- | --- |
| Internal toolkit skill | `external-skills.yaml`, `type: internal` | the tracked source | `skills/<name>` itself | is the right place |
| Public git skill | `external-skills.yaml`, `type: git` | a copy from `.external-cache` | the upstream repo | is overwritten by the next sync |
| Collection skill | a `local.yaml` collection | a symlink into that checkout | the checkout | edits the checkout through the link |
| Published collection skill | a `local.yaml` collection with `ref` | a symlink into a detached worktree | your working clone, then merge to `ref` | leaves local changes that stop sync refreshing the worktree |

`external-skills.yaml` is shared and public, so private-access or machine-specific sources must be `local.yaml` collections. A git skill that fails to fetch keeps its previous copy, and `sync.sh` exits non-zero after finishing the rest.

`scripts/sync.sh` does not configure AI clients. It only prepares this repo's shared paths. See [Client setup](client-support.md) for that.

For skill design and quality guidance, use the `skill-creator`, `skill-design`, and `ai-repo-management` skills as the source of truth.

## Hooks

Hooks ship only inside plugins, not through `sync.sh`; Claude Code and Copilot CLI both run them. On a machine where `local.yaml` sets the plugin to `mode: dev`, hooks load from the working copy, so a change needs only a new session. Elsewhere a hook change needs that plugin repo's release loop (for `ai-private`, `docs/PLUGIN.md`), including the version bump. See [Plugins](plugins.md). The `hooks:` key in `local.yaml` still links files into `~/AI/hooks/`, but no client reads that folder.

## Agent Format

Top-level agents use a small frontmatter surface for broad client compatibility:

```yaml
---
name: skill-builder
description: Converts memory observations into reusable skills.
---
```

Client-specific agent formats can live under subdirectories when needed.
