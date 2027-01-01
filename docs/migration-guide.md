# Migration guide

Bring skills that already sit in a client's folder into repositories you own, so that every client and machine can use
them.

1. **Find them.** Each skill is a folder with a `SKILL.md` that has `name` and `description` in its frontmatter.

   | Client | Folder |
   | --- | --- |
   | Claude Code | `~/.claude/skills` |
   | GitHub Copilot | `~/.copilot/skills` |
   | OpenCode | `~/.config/opencode/skills` |
   | Goose | `~/.config/goose/skills`, `~/.agents/skills` |
   | A project | `.github/skills`, `.claude/skills`, `.agents/skills`, `.opencode/skills` |

2. **Pick a repository for each one** with
   [Where a skill belongs](skills-agents-architecture.md#where-a-skill-belongs). `~/AI/skills` is never the answer: it is
   output of the sync, and isn't committed.
3. **Move it there and commit it.** In a repository of your own, the path is `skills/<name>/SKILL.md`.
4. **Register the repository** in `local.yaml`, as in [Collections](collections.md), and run `./scripts/sync.sh`.
5. **Swap the client's folder for the link.** Move the old folder aside, because neither the link command nor the sync
   replaces a real one:

   ```bash
   mv ~/.claude/skills ~/.claude/skills.before-ai-repo
   ```

   Then link the client with [Client setup](client-support.md).
6. **Delete the old folder** once the client lists the skills you expect.
