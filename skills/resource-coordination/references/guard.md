# The guard hook

`scripts/guard.py` runs as a `PreToolUse` and a `SessionEnd` hook, for shell tools
and MCP tools, not file edits. It never takes a claim for a session: a hook cannot
guarantee the release.

A command or call that matches a `--guard` pattern needs the session's exclusive
claim on the key it names; a shared one is not enough. One that matches a `--start` pattern also needs the
instance recorded with `start`. A client's subagents share its session ID, and so
its claims.

## A deny

It names the types and keys, prints the calls to make, ready for the shell that was
denied, and shows who holds what is in the way. Make those calls, or wait. If the
command only mentions the words, reword it. If a pattern is wrong,
[change it](types.md#change-or-remove-a-type).

`ledger.py claim KEY --for ... -- command` is judged too: the command may change only what
that line claims, or what the session already holds.

## Fail open

Without a ledger the guard does nothing. It allows the call and says so once per
session when the ledger is unreadable or read-only, when no claim could be made,
when the hook gets no session ID, or when the guard itself fails. A type that cannot
be read is skipped, and the others still count.

## When a session ends

`session-end` releases everything the session holds or waits for, except the claims of commands
that still run.

## Which copy runs

[Plugins](https://github.com/bobthearsonist/ai/blob/main/docs/plugins.md#resource-coordination-guard-hooks)
says how the hook is delivered. A person can create
`~/.config/agents-local/resource-coordination/registry.json` with
`{"guard": "<plugin name>"}` to choose the one plugin whose copy decides, or
`"none"` to switch the guard off. Never create or change that file yourself.

Decisions are logged to `~/.local/state/resource-coordination/guard.log` with the
type and pattern, never the command or the names in it.

## Settings for tests and unusual hosts

| Variable | Sets |
|---|---|
| `RESOURCE_LEDGER_ROOT` | The ledger's folder |
| `RESOURCE_LEDGER_CLIENT_PID` | The process that stands for the session, when it is not recognised |
| `RESOURCE_COORDINATION_REGISTRY`, `RESOURCE_GUARD_LOG` | The host file and the log |

## Limits

A change gets past the guard inside a script or an alias, by an ID or argument that
no pattern names, through `eval`, `find -exec`, text piped into a shell or a
`$(...)` inside a heredoc, or from a client whose hooks it does not see. A command run in a container through
`docker exec` can be mistaken for one of this machine. It backs up the claim
discipline and is not a security boundary.
