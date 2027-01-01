# Skills and agents architecture

How skills and agents get from the repositories that hold them to the AI clients on a machine, and which repository a
skill belongs in.

## The parts

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  repos["Skill repositories<br/>ai-catalogue, and yours"]:::outside
  shared["external-skills.yaml<br/>what every machine gets"]:::ours
  local["local.yaml<br/>what this machine uses"]:::ours
  markets["Plugin marketplaces"]:::outside
  sync["sync.sh"]:::ours
  plugins["plugins.sh"]:::ours
  full[("skills/, agents/<br/>everything")]:::ours
  views[("skills-without-plugins/,<br/>agents-without-plugins/")]:::ours
  other["OpenCode, Goose"]:::outside
  both["Claude Code, Copilot CLI"]:::outside
  repos -->|"files"| sync
  shared -->|"names"| sync
  local -->|"names"| sync
  local -->|"plugin names"| plugins
  markets -->|"plugins"| plugins
  sync -->|"links or copies"| full
  full -->|"all but what<br/>plugins deliver"| views
  full -->|"reads"| other
  views -->|"reads"| both
  plugins -->|"installs in"| both
  classDef ours fill:#dcebfb,stroke:#1f5fa8,stroke-width:2px,color:#0d2743
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
```

*D1. How skills, agents and plugins reach a client. Blue is this repo on a machine, at `~/AI`. Grey is outside it.*

The second pair of folders exists because Claude Code and Copilot CLI would otherwise list a skill twice: once from its
plugin and once from the folder. [Plugins](plugins.md#keep-skills-from-loading-twice) has the details.

Instructions and permission rules take other ways: one link for each client ([Client setup](client-support.md)), and
`permissions.sh` ([Permissions](permissions.md)).

## How a merged skill reaches a machine

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant Y as You
  participant S as sync.sh
  participant P as -published checkout
  participant F as ~/AI/skills
  participant C as AI client
  rect rgb(227, 244, 231)
    Note over Y,S: local.yaml lists the skill
    Y->>S: run it, or pull ~/AI
    S->>P: fetch, and move to origin/main
    S->>F: link every skill that is listed
    S->>F: rebuild the folders without plugins
    C->>F: read at the start of a session
  end
  rect rgb(253, 228, 226)
    Note over S,P: It can't fetch, or the checkout has changes
    S-->>Y: a warning
    Note over P,C: Old skills stay as they were,<br/>a new one is missing
  end
```

*D2. From merged to loaded, in green. In red, what a failure leaves behind.*

The client reads a checkout that only holds merged work, so an unfinished branch never reaches it. A collection without a
`ref` skips step 2 and serves whatever is checked out: see [Published Skills](collections.md#published-skills).

## Where a skill belongs

Go down the list. The first line that fits decides:

| The skill | Belongs in |
| --- | --- |
| is published by someone else | their repository. List it in `external-skills.yaml` |
| is about one repository, such as how to run its indexer | that repository, in `.claude/skills/`, so that it changes together with the code |
| is private, or about one organization | a private skills repository of your own |
| operates this toolkit | this repository, in `skills/` |
| could be useful to anyone | [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue) |

## Sync Flow

Where a skill lives decides how it is registered, and where you edit it:

| Source | Registered in | Lands in `skills/<name>` as | Edit it in | Editing `skills/<name>` instead |
| --- | --- | --- | --- | --- |
| Skill of this toolkit | `external-skills.yaml`, `type: internal` | the tracked source | `skills/<name>` itself | is the right place |
| Someone else's skill | `external-skills.yaml`, `type: git` | a copy from `.external-cache` | the upstream repo | is overwritten by the next sync |
| Any other repository | a `local.yaml` collection with `ref` | a link into a `-published` checkout | your working clone, then merge | leaves local changes that stop sync from updating the checkout |
| Any other repository, unmerged work | a `local.yaml` collection | a link into your working clone | the clone | edits the clone through the link |

- `external-skills.yaml` is public and every machine gets what it lists. Private or optional sources are always
  `local.yaml` collections: see [Collections](collections.md).
- `skills/` and `agents/` are gitignored, because they are mostly output. Add a skill of this toolkit with `git add -f`.
- A git skill that can't be fetched keeps its previous copy. `sync.sh` finishes the rest and then exits with an error.

## Component Types

| Type | Use it for | Format |
| --- | --- | --- |
| Skill | Procedures, decision points or a lot of knowledge | A folder with `SKILL.md` |
| Agent | A named specialist that can load skills and tools | Markdown with frontmatter |
| Rule | A constraint of less than about 10 lines | Markdown in `rules/` |
| Prompt | Text to copy or refer to | Markdown in `prompts/` |

The `skill-design` and `skill-tooling` skills in [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue) say what
makes a good one.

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
