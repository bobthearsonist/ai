# Moved skills on every machine

Goal: every machine loads the skills and scripts that left `ai-private` from their new repositories.
The old copies are gone from `ai-private` main, so **a machine that updates `ai-private` before it is
set up loses them, the usage gate and the status line included.**

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  local["local.yaml, not committed<br/>[CHANGED]<br/>names the new sources"]:::changed
  private["ai-private<br/>[CHANGED]<br/>keeps only private skills"]:::changed
  catalogue["ai-catalogue<br/>[CHANGED] nine skills,<br/>usage gate, status line"]:::changed
  own["ai-infrastructure, and the private<br/>dotfiles and playbook repositories<br/>[CHANGED] one skill each"]:::changed
  scripts["sync.sh and plugins.sh"]:::outside
  clients["Claude Code, Copilot CLI,<br/>OpenCode"]:::outside
  local -->|"what to load from where"| scripts
  catalogue -->|"skills, gate, status line"| scripts
  own -->|"the skill about<br/>that repository"| scripts
  private -->|"private skills"| scripts
  private -.->|"[REMOVED]<br/>the moved ones"| scripts
  scripts -->|"links and plugins"| clients
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
  classDef changed fill:#fff0d9,stroke:#c77700,stroke-width:3px,color:#3d2600
  linkStyle 1,2 stroke:#2e7d32,stroke-width:3px
  linkStyle 4 stroke:#c62828,stroke-width:3px,stroke-dasharray:2 4
```

*D1. What changes. Amber is changed, grey stays, green lines are new and the red one is gone.*

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant Y as You
  participant P as ai-private
  participant N as New repositories
  participant C as Clients
  rect rgb(255, 240, 217)
    Note over Y,C: Update first: the machine loses them
    Y->>P: pull
    P-->>C: skills, gate and status line vanish
  end
  rect rgb(227, 244, 231)
    Note over Y,C: Set up first
    Y->>N: check out main
    Y->>C: sync from the new repositories
    Y->>C: see the new gate block
    Y->>P: pull
    P-->>C: only the old copies vanish
  end
```

*D2. The same update in the wrong order, in amber, and in the right one, in green.*

## Requirements

1. The machine is never without a usage gate: the new one is seen to block before `ai-private` is updated.
2. No skill stays listed twice: an entry leaves the `private` collection when it joins its new one, and the
   `ai-private` plugin stops delivering it with the update.
3. A machine takes only what it uses. Nothing here is on by default.
4. Values that belong to one machine stay in its `local.yaml`.

Out of scope: the skills that stay in `ai-private`.

## Where things went

| Item | New home | Path |
|---|---|---|
| `ai-session-recovery`, `keeper-commander`, `live-deploy`, `obsidian-links`, `obsidian-notes`, `opencode-setup`, `security`, `ui-fix-evidence`, `work-tracking` | [ai-catalogue](https://github.com/bobthearsonist/ai-catalogue) | `skills/` |
| Usage gate, with the script that wakes stopped sessions | ai-catalogue | `plugins/usage-gate/` |
| Status line | ai-catalogue | `statusline/` |
| `qdrant-indexer` | [ai-infrastructure](https://github.com/bobthearsonist/ai-infrastructure) | `.claude/skills/` |
| `herdr-config` | the private dotfiles repository | `.claude/skills/` |
| `dotfiles-workflow` | the private playbook repository for Macs | `.claude/skills/` |
| Check before edits in synced skill folders | this repository | `ai-repo-management` plugin |
| Session-start reminder, Obsidian append hook | none, dropped | |

## Steps

1. **Move the skills and scripts.** Done.
2. **Set up every machine that uses `ai-private`**, as below. *See it work:* `./scripts/doctor.sh` reports
   no failure, and the gate check prints `USAGE GATE`.
3. **Reset the `ai-catalogue` checkouts on the other machines**, as in the first part below.
   *See it work:* `git status` in each checkout says nothing about diverged branches.
4. **Delete this plan** once both are done on every machine.

## Set up a machine

The examples use `~/Repositories`. Use the folder that this machine keeps its repositories in.

**Every machine with an `ai-catalogue` checkout.** Its main branch was rewritten to bring the old
commits along, so a pull fails or merges both versions. First check that the clone has no commits of
its own; the first command must print nothing.

```bash
git -C ~/Repositories/ai-catalogue log --oneline main --not --remotes
git -C ~/Repositories/ai-catalogue fetch origin
git -C ~/Repositories/ai-catalogue switch main
git -C ~/Repositories/ai-catalogue reset --keep origin/main
git -C ~/Repositories/ai-catalogue-published checkout --detach origin/main
```

A branch that started from the old main needs one more step, with the commit it started from:
`git rebase --onto origin/main <that commit>`

Without the `-published` checkout, create it:
`git -C ~/Repositories/ai-catalogue worktree add --detach ~/Repositories/ai-catalogue-published origin/main`

**It uses `ai-private`.** Work through all steps in one go. Not pulling isn't enough to stay safe: where
the plugin comes from the marketplace with automatic updates, Claude Code fetches the new version by
itself. If `claude plugin list` already shows `ai-private` 3.23.0 or later, the old gate is gone, so do
steps 1 to 5 at once.

1. Is the settings file still a link into `ai-private`? The update would delete it, with all Claude Code
   settings of this machine. If the command prints `still linked`, first follow
   [Claude Code settings](../docs/claude-code-settings.md) to give the machine a file of its own.

   ```bash
   [ -L ~/.claude/settings.json ] && echo "still linked"
   ```

2. Update this repository: `git -C ~/AI pull --ff-only`.
3. Edit `~/AI/local.yaml`. Take every item of the table out of the `private` collection, with its
   `hooks:` and `links:` entries, and add the ones that this machine uses:

   ```yaml
   collections:
     ai_catalogue:
       path: ~/Repositories/ai-catalogue-published
       ref: origin/main
       skills:
         - obsidian-notes            # and the others that this machine uses
       links:
         - source: statusline/statusline.sh
           target: ~/.claude/statusline.sh

   plugins:
     usage-gate:
       mode: published
       marketplace: bobthearsonist
       marketplace_source: bobthearsonist/ai
     ai-repo-management:
       mode: published
       marketplace: bobthearsonist
       marketplace_source: bobthearsonist/ai
       delivers: ai-repo-management
   ```

   A skill that lives in the repository it is about needs a collection of its own, on a detached
   checkout of that repository. Use `origin/master` as `ref` where that is the default branch:

   ```yaml
     ai_infrastructure_published:
       path: ~/Repositories/ai-infrastructure-published
       ref: origin/main
       skills_dir: .claude/skills
       skills: [qdrant-indexer]
   ```

4. Apply it. Sync doesn't delete the links of items that left `local.yaml`, so the first command removes
   all links into `ai-private`, and sync makes the ones that are still listed again. If
   `~/.claude/statusline.sh` is a plain file, sync leaves it alone, so remove it first.

   ```bash
   cd ~/AI
   find skills agents hooks -type l -lname '*/ai-private/*' -print -delete
   ./scripts/plugins.sh --dry-run
   ./scripts/plugins.sh
   ./scripts/sync.sh
   ./scripts/doctor.sh
   ```

   Until step 8, clients that load the `ai-private` plugin list the moved skills twice. That is harmless.

5. Start a new Claude Code session, run `/usage-gate:usage-gate` and ask it to connect the status line.
   After its first reply, check in a terminal that the gate blocks. This sets the limit to 0% for one
   message only and must print `USAGE GATE`:

   ```bash
   USAGE_GATE_5H=0 claude -p "hi"
   ```

   An off switch or an unlock of the old gate doesn't carry over, so a machine where the old gate was
   turned off starts to block here.

6. Does this machine wake stopped sessions with the script from `ai-private`? Switch to the new one now,
   because the update deletes the script that the old schedule runs. The
   [usage gate's README](https://github.com/bobthearsonist/ai-catalogue/blob/main/plugins/usage-gate/README.md)
   has the command. On Windows it replaces the old task. On macOS and Linux, remove the old schedule too.
7. Take the old gate out, if it is there: the `usage-gate.sh` entries under `hooks` in
   `~/.claude/settings.json`. If they stay, every message and tool call runs a script that the update
   deletes. The gate refuses to let an agent delete the script itself, so type this in the session:
   `! rm ~/.claude/hooks/usage-gate.sh`
8. Only now update `ai-private`, with the command for the way it is installed:

   ```bash
   git -C ~/Repositories/ai-private pull --ff-only      # a checkout
   claude plugin update ai-private@bobthearsonist       # from the marketplace
   ```

9. The old gate can leave these in `~/.claude`. They are unused, and you delete them yourself:
   `usage-gate-off`, `usage-gate-override`, `usage-gate-overrides`, `usage-gate.log` and files that start
   with `rate-limit-state`.
