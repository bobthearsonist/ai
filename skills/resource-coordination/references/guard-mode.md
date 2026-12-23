# The guard hook

`scripts/guard.py` runs as a `PreToolUse` and a `SessionEnd` hook. It never takes
a claim on a session's behalf: a hook cannot guarantee a matching release, and
claims do not expire.

## What it checks

It checks shell tools (`Bash`, `PowerShell`, `Monitor`) and MCP tools, not file
edits. It matches a command against the `guard` and `starts` patterns of the
[registered types](types.md), a command carried to another machine or container against
their [`via`](types.md#via) entries, and an MCP call's name and arguments against their
[`tools`](types.md#tools) patterns. Each key the command or call names needs your exclusive
claim, `held` or `attention` and not suspended by a frozen barrier. A shared
claim is not enough. A `starts` command also needs the instance recorded with
`start`, under a `held` claim.

Your claims are those of the sessions whose `clientSession` is the hook's session
ID. Claude Code subagents share their parent's ID, so they share its claims and
its session end. A client may give a subagent its own ID; that subagent must
`join` itself, with the `clientSession` its deny shows.

## A deny

A deny names:

- each type, its `about`, and the keys the command needs;
- the `join`, `claim` and `start` requests still to make, ready to run in the
  shell that was denied;
- what is in the way: other claims with their purposes, and the `release` or
  `adopt` call where one clears it;
- the `register` call that changes the type's words.

Make those requests, or wait. Never get the same effect another way.

When the words are wrong for the call (it only reads, or it acts on something
else), change `guard`, `starts`, `via` or `tools` with that `register` call and a `reason`. Any
session may, even while the type is in use.

## How a command is read

- The line is split on unquoted `;`, `&`, `|` and newlines, and each command is
  judged alone.
- A command counts only where it would run: after keywords, `VAR=x` assignments
  and wrappers (`sudo`, `env`, `timeout`, `xargs` and the like), in `$(...)`,
  backticks and script blocks, in `bash -c`, `pwsh -Command` and `cmd /c`, and in
  a heredoc fed to a shell. Text that is only quoted, searched or printed is not a
  command.
- What a command such as `ssh` or `kubectl exec` runs on its target is read only when a type
  declares that carrier in [`via`](types.md#via). It is then read by these same rules, and
  never matches a pattern for this machine.
- `cd`, `pushd`, `popd` and `Set-Location` set the folder for later commands, up to the
  end of a Bash subshell.
- A `PowerShell` call is read with PowerShell quoting.
- A command with `--help` is not judged, unless it also has a `--`.
- Calls to `resource_room.py` and `guard.py` are never judged.
- The first 100,000 characters are read, and the first 10,000 values of an MCP argument.

## Fail open

No ledger means the guard does nothing. The call is also allowed, with a
`systemMessage` saying why, when the ledger or the host file cannot be read, the
coordinator would refuse the ledger (damaged, or made on another machine), the
hook gets no session ID, or the guard itself fails. A stored definition that does
not validate is skipped with a warning. It can come from a newer version, so update first;
to repair it, register over it with `expectedGeneration` and a `reason`.

## When a session ends

The `SessionEnd` hook runs `leave` for each ledger session of the ending client
session: held claims are released, the waiting request is cancelled, and
`attention` claims become `orphaned` so another session can adopt them.

## Which copy runs

[Plugins](../../../docs/plugins.md#resource-coordination-guard-hooks) says how the
hooks are delivered, which copy of the guard enforces and how to register them in
Copilot CLI. The guard reads both Claude Code and Copilot payloads.

## Commands

| Command | Does |
|---|---|
| `guard.py check [--tool PowerShell] [--cwd D] "<command>"` | Prints the types, keys and patterns a command matches. Use it to test a registration |
| `guard.py check --tool <full MCP tool name> '<arguments as JSON>'` | The same for an MCP call; `'{}'` when it takes no arguments |
| `guard.py validate` | Checks the host file and the stored definitions |
| `guard.py status` | Prints sessions, claims, instances and types, without writing |
| `guard.py report [--since H]` | Summarises the log, including shadow-mode agreement |

Decisions are logged as JSON lines to the host file's `log` path (default
`~/.local/state/resource-coordination/guard.log`), readable by the owner only,
with credentials and long tokens redacted. For an MCP call the log holds the tool's
name and the patterns it matched, never its arguments: they can be form values or
messages.

## Shadow mode

With `shadow` set in the host file, the guard logs what it would decide and
enforces nothing, and its session end leaves no session. `RESOURCE_GUARD_SHADOW=1`
does the same when the file does not mention `shadow`.

`"shadow": {"compare": ["<command>", "<arg>"]}` also runs another guard on each
call and logs both decisions. To replace that guard, run shadow mode until
`guard.py report` shows enough samples of every type and no unexplained
disagreement, then turn shadow off and remove the other hook in one change.

## Limits

A change gets past the guard when it is made inside a script, through an alias, by
an ID no pattern names, through an MCP argument no pattern names (a device or area
instead of an entity), from a client whose hooks it does not see, or by handing the
command to another program: `eval`, `trap`, `Invoke-Expression`, `Start-Process`,
`find -exec`, a carrier no type declares in `via`, a less common wrapper (`doas`, `ionice`), or text
piped into a shell. It misreads a carrier whose options are in a variable
(`ssh $OPTS host ...`), and misses a remote `su -c`. It does not read the arms
of a `case`, a command written after its redirection (`2>log cmd`), nor the folder
given to `env -C`. It backs up the claim
discipline and is not a security boundary.
