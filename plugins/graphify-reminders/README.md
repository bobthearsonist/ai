# Graphify reminders

This opt-in Claude Code plugin answers code-identifier searches from a running
Graphify graph server. When an agent greps for a name such as
`IStrategyDisabler` or `vault_path` below a folder that has a Graphify graph,
the `PreToolUse` hook asks the graph server what references that name across
the indexed repositories and worktrees, and adds the answer to the agent's
context. The search itself still runs.

The hook says nothing when:

- the pattern is text rather than a code name (most searches are: log lines,
  ticket numbers, config keys, phrases). Plain words such as `vault` or
  `Server`, and ALL_CAPS names, do not count as code names;
- no `graphify-out/graph.json` exists in the search path, the working
  directory, or an ancestor of either;
- that graph has no live server. The server writes
  `graphify-out/.server.json` next to the graph it serves; see
  [`scripts/graphify/README.md`](../../scripts/graphify/README.md#graph-server);
- the graph has no node for the name;
- the name was already looked up in this session.

A name that a workspace graph holds once per checkout (a repository and its
worktree) is answered for the copy in the searching session's checkout.

It runs for the Grep tool and for Bash commands that run `grep`, `rg` or
`git grep`, and for nothing else. Every error exits 0 with no output, so it never
blocks or fails a tool call.

Earlier versions printed a "MANDATORY: run graphify query" reminder before every
search and source-file read. Agents rarely acted on it: across 242 sessions,
about 1.7% of 47,500 reminders were followed by a graph query within the next
five tool calls, while each reminder added roughly half a second to the tool
call.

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

The hook needs Python 3 (`python` or `python3`) and Bash. On Windows, use Git
Bash rather than the WSL launcher. It answers only while a graph server runs;
its answers point agents at `graphify-ask`, the server's shell client, for
follow-up questions. Both come from `scripts/graphify/install.sh`.

## Settings

| Variable | Default | Effect |
| --- | --- | --- |
| `GRAPHIFY_ASSIST_TIMEOUT` | `4` | Seconds to wait for the graph server's answer. |

## Validate

From the repository root:

```bash
python plugins/graphify-reminders/tests/validate_graphify_hooks.py
```
