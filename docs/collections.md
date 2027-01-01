# Collections Reference

Collections let this repo compose skills, agents, hooks, and related config from local source repos without committing machine-specific paths.

`local.yaml` is gitignored. Copy `local.yaml.example` and edit it for each machine.

## Minimal Collection

```yaml
collections:
  personal:
    path: ~/Repositories/my-ai-skills
    skills:
      - code-review
      - release-notes
```

This links:

```text
~/AI/skills/code-review -> ~/Repositories/my-ai-skills/skills/code-review
~/AI/skills/release-notes -> ~/Repositories/my-ai-skills/skills/release-notes
```

## Collection Fields

| Field | Default | Purpose |
| --- | --- | --- |
| `path` | required | Source repo or directory for the collection |
| `ref` | none | `<remote>/<branch>` to move a detached checkout to before linking (see below) |
| `skills_dir` | `skills` | Directory under `path` that contains skills |
| `agents_dir` | `agents` | Directory under `path` that contains agents |
| `hooks_dir` | `hooks` | Directory under `path` that contains hooks |
| `skills` | empty | Skill directories to link into `~/AI/skills` |
| `agents` | empty | Agent files/directories to link into `~/AI/agents` |
| `hooks` | empty | Hook files/directories to link into `~/AI/hooks` |
| `links` | empty | Other root-level links to expose from the collection |
| `plugin` | none | Plugin under `plugins:` that also delivers this collection's skills and agents (see below). An object-form item can set its own `plugin` instead |

Collections whose `path` does not exist are skipped. This lets the same `local.yaml` work on personal and work machines if only some source repos are available.

## Plugin Collections

When a collection's repo also ships as a Claude-format plugin, name the plugin:

```yaml
collections:
  private:
    path: ~/Repositories/ai-private
    plugin: ai-private
    skills:
      - home-assistant
```

If `ai-private` is listed under `plugins:` on this machine, `sync.sh` still links the collection's skills and agents into `skills/` and `agents/` for clients without plugin support, but leaves them out of `skills-without-plugins/` and `agents-without-plugins/`, which Claude Code and Copilot CLI read. Those clients get them from the plugin instead. See [Plugins](plugins.md).

## Published Skills

A collection that points at your working checkout serves whatever branch is checked out, including unmerged and uncommitted work. To serve merged skills to every client instead, point a collection at a dedicated detached worktree and give it a `ref`:

```bash
git -C ~/Repositories/company-ai worktree add --detach ~/Repositories/company-ai-published origin/main
```

```yaml
collections:
  work_published:
    path: ~/Repositories/company-ai-published
    ref: origin/main
    skills:
      - incident-response
```

Each sync fetches the remote and moves the worktree to `ref` before linking. It leaves the worktree where it is, with a warning, when it is on a branch, has local changes, or the fetch fails.

Pulling this repo starts a sync too, so a collection with a `ref` can move to its newest commit without you asking for it. Take the `ref` line out to keep a collection where it is, for example while you prepare the machine for a change.

## AI Catalogue

[ai-catalogue](https://github.com/bobthearsonist/ai-catalogue) holds most portable skills. Its [README](https://github.com/bobthearsonist/ai-catalogue#readme) lists them, with the `local.yaml` entry for each kind of content. Nothing in it is on by default: a skill that is merged there reaches a machine only after you add it to `skills:` and sync.

## Skills in the Repository They Are About

A skill about one repository, such as how to run its indexer, lives in that repository under `.claude/skills/`, so that it changes together with the code. An agent working in that repository finds it there. To have it everywhere, give it a collection with its own detached worktree and `skills_dir`:

```bash
git -C ~/Repositories/ai-infrastructure worktree add --detach ~/Repositories/ai-infrastructure-published origin/main
```

```yaml
collections:
  ai_infrastructure_published:
    path: ~/Repositories/ai-infrastructure-published
    ref: origin/main
    skills_dir: .claude/skills
    skills:
      - qdrant-indexer
```

Use the repository's default branch in `ref`, such as `origin/master`.

## Item Forms

String form:

```yaml
skills:
  - code-review
```

Object form with rename:

```yaml
skills:
  - source: reviewer
    name: code-review
```

Object form for one item that a plugin also ships, when the rest of the collection does not come from that plugin (see [Plugins](plugins.md)):

```yaml
skills:
  - source: incident-response
    plugin: incident-response
```

Object form with external target:

```yaml
links:
  - source: statusline/statusline.sh
    target: ~/.claude/statusline.sh
```

`target` paths support `~` expansion.

This one is the status line from ai-catalogue. Use this form for files an application only reads, such as a status-line script or a hook command. Point the setting at the stable `target` rather than at a path inside the collection's repository, which differs between machines. A setting that names a missing script fails silently: the status line stays empty or the hook never runs. Sync does not replace a `target` that already exists as a regular file.

## Agents That Differ per Client

Agent files for Claude Code, Copilot CLI and OpenCode need different frontmatter as soon as they name tools, models or MCP servers. Keep one file per client in the source repo. List the Claude Code one under `agents:`, and link the others to the folders their clients read:

```yaml
collections:
  my_agents:
    path: ~/Repositories/my-ai-skills-published
    ref: origin/main
    agents_dir: agents/claude-code
    agents:
      - reviewer.md
    links:
      - source: agents/copilot/reviewer.agent.md
        target: ~/.copilot/agents/reviewer.agent.md
      - source: agents/opencode/reviewer.md
        target: ~/.config/opencode/agent/reviewer.md
```

Don't name a `plugin` for an agent that opens its own MCP connections: Claude Code ignores those in a plugin's agent file.

## Layout Examples

Default `skills/` directory:

```yaml
collections:
  personal:
    path: ~/Repositories/my-ai-skills
    skills:
      - code-review
```

Flat skill repo:

```yaml
collections:
  personal-flat:
    path: ~/Repositories/my-flat-skills
    skills_dir: ""
    skills:
      - code-review
```

Work repo with renamed public skills:

```yaml
collections:
  work:
    path: ~/Repositories/company-ai
    skills:
      - source: dotnet
        name: company-dotnet
      - source: incident-response
        name: company-incident-response
    agents:
      - company-agent.md
```

Expose a whole config directory:

```yaml
collections:
  personal:
    path: ~/Repositories/my-ai-skills
    links:
      - claude
```

Prefer directory links for application-written config. File symlinks can be replaced by apps that write through an atomic temp-file rename. The sign is a file link that turns back into a regular file after the application saves; `ls -la` on the path shows a regular file instead of a link.
