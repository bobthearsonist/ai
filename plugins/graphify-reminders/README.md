# Graphify reminders

This opt-in Claude Code / Copilot CLI plugin adds `PreToolUse` reminders to
query Graphify before raw source searches or reads. It is silent when no
`graphify-out/graph.json` exists in the current directory or an ancestor, so it
also works from nested directories and sibling worktrees below a shared scan
root.

## Install

Add the plugin to `local.yaml` in this repository:

```yaml
plugins:
  graphify-reminders:
    mode: published
    marketplace: bobthearsonist
    marketplace_source: bobthearsonist/ai
```

Then apply the configuration and start a new client session:

```bash
./scripts/plugins.sh
```

The hook requires Bash and a working Python 3 interpreter. On Windows, use Git
Bash rather than the WSL launcher.

If the legacy workspace hooks are still in `.claude/settings.json`, remove
their Graphify entries before enabling this plugin; otherwise each reminder
will fire twice.

## Validate

From the repository root:

```powershell
python plugins\graphify-reminders\tests\validate_graphify_hooks.py
```

The test suite may set `GRAPHIFY_REMINDER_SCAN_ROOT` to keep fixture discovery
inside an isolated workspace. Normal use does not need that variable.
