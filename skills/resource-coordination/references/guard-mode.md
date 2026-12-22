# The guard hook

`scripts/guard.py` runs as a `PreToolUse` and a `SessionEnd` hook. Before a tool
call it reads the host registry, finds the rules the call triggers, and checks
the ledger for the claim each rule needs. It never takes a claim on a session's
behalf: a hook cannot guarantee a matching release, and claims do not expire.
Without a registry the hooks do nothing. The registry format, rule modes and
unattended handling are in the registry reference.

## Which copy runs

- The plugin's hooks call `hooks/run-guard.sh`. It looks for `guard.py` beside
  it, at `../scripts/guard.py`, or at
  `../skills/resource-coordination/scripts/guard.py`, runs it with the first
  Python 3.9 or later it finds, and exits 0 when there is no guard or no Python.
- When several plugins ship a copy of the guard, the registry's `guard` key names
  the plugin whose copy enforces; every other copy exits silently.

## Before a tool call (`pre-tool`)

- A call that triggers a rule and lacks the access its mode needs is denied. The
  deny lists every resource the command needs, the exact `join` (with
  `clientSession` pinned) and `claim` requests, and the current holders with
  their purposes.
- The guard finds your claims through the hook payload's session ID, which `join`
  stored as `clientSession`. Claude Code subagents share their parent's session
  ID, so they share its claims, its retry allowances and its session end. A
  client may give a subagent its own ID; that subagent must `join` itself, with
  the `clientSession` its deny shows.
- A claim suspended by a frozen barrier gives no access; the freeze owner's
  freeze claim does.
- `ask` shows a permission prompt in Claude Code and becomes a deny for
  unattended calls, which include every payload without `transcript_path`.
- The guard reads the ledger snapshot without taking the ledger's lock, and
  checks its checksum.

## How a command is read

- Command words are normalised before matching: a leading path, quotes, `&`, and
  `.exe`, `.cmd` or `.ps1` are stripped, and `N>file` is parsed as a redirection.
  When that drops something, `all` patterns also see `# raw:` (the part as
  typed) and, for a command run by path, `# script:` (the resolved path).
- Quotes around a single plain word are optional: `--context "dev"` matches a
  pattern written for `--context dev`.
- A shell command is split on unquoted `;`, `&`, `|` and newlines, and each part
  is judged alone, so `git commit ... && docker restart x` still triggers. A rule
  with `scope: command` sees the whole command instead.
- A `PowerShell` call is read with PowerShell quoting: a backslash is literal, a
  backtick escapes and continues lines, and here-strings are quoted text.
  Elsewhere the shell is read as Bash, where `"C:\dir\"` counts as a Windows
  path when reading it as an escaped quote would leave the line unterminated.
- Line continuations are joined, `#` comments dropped, and leading `(`, `{` and
  `!` and unbalanced closing brackets removed. The contents of `$(...)` and
  backticks are judged as parts too, except inside single quotes and quoted-tag
  heredocs.
- A heredoc body is folded into the line that opened it as one quoted argument,
  so `ssh host <<EOF ... EOF` reads as `ssh host '<body>'`.
- A rule's `command` patterns match only in command position: after keywords,
  `VAR=x` assignments and wrappers (`sudo`, `gsudo`, `env`, `time`, `nice`,
  `timeout`, `nohup`, `winpty`, `setsid`, `stdbuf`, `xargs`, `command`, `&`),
  inside script blocks, and inside `bash -c`, `pwsh -Command` and `cmd /c`
  scripts. Text a command only mentions or searches for does not match. Such a
  rule's `instance` condition reads each matching command from its command word,
  with any `cd` inside the script applied.
- `cd`, `chdir`, `pushd`, `popd` and `Set-Location`, `sl`, `Push-Location`,
  `Pop-Location` parts set the working directory for later parts (relative paths
  are resolved; a path with a variable makes it unknown), starting from the
  payload's working directory. `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` and
  `COMPOSE_PROJECT_DIRECTORY` assignments are tracked the same way. `all`
  patterns see these on `# cwd:` and `# env:` lines; `none` and `ignore` patterns
  see only the part.
- A part that runs `resource_room.py` is never judged, and neither is an
  `ignore`d part, unless it writes a file (`>`, `>>`, `tee`, `dd of=`, `cp`, `mv`,
  `sed -i`): `echo ... > file` is judged like any other write.
- For tools other than shells, patterns see the tool input as JSON.
- Matching ignores case (use `(?-i:...)` for a case-sensitive part), scans at
  most the first 8,000 characters of a part, and runs under a deadline. Where the
  platform has interval timers the deadline interrupts a search; on Windows it is
  only checked between searches. Matching past the deadline fails open with a
  message. Write option lists with a single parse per token so a long command
  cannot backtrack.

## When a session ends (`session-end`)

The hook runs `leave` for each ledger session of the ending client session: held
claims are released, the waiting request is cancelled, and `attention` claims
become `orphaned` so another session can adopt them.

## Fail open

A broken host registry, an unreadable ledger, a missing session ID, or any
internal error allows the call, with a `systemMessage` saying it was not checked.
A rule with `unreadable: ask` or `deny` opts out for an unreadable ledger. A
fragment that fails to load is skipped, and the next call of each session
carries a notice once, as does every guarded call. A pattern probe that cannot
run rejects nothing, and only passing probes are cached.

## Clients

The guard reads Claude Code payloads and Copilot payloads (camelCase, `toolArgs`
as a JSON string) and answers each in its own shape. The payload's shape decides
the client, never the environment. A Copilot hook registered at user level sends
Claude-style payloads, which the log records as client `other`.

Plugin delivery and Copilot CLI hook registration are in
[Plugins](../../../docs/plugins.md#resource-coordination-guard-hooks).

## Commands

| Command | Does |
|---|---|
| `guard.py check [--tool T] [--cwd D] "<command>"` | Prints the rules a command triggers |
| `guard.py validate` | Checks the registry and its fragments; fails on an `include` that matches no file, warns on a `guard` name no installed copy has |
| `guard.py status` | Prints the ledger's sessions, claims, instances and pools |
| `guard.py report [--since H]` | Summarises the log, including shadow-mode agreement |

A `PowerShell` deny prints its coordinator commands for PowerShell, passing each
request through `--request-file`. `hooks/run-guard.sh` remembers which
interpreter it found in `~/.cache/resource-guard/interpreter`
(`RESOURCE_GUARD_CACHE` overrides the folder).

Decisions are logged as JSON lines to the registry's `log` path, created readable
by the owner only. Command text is kept for tuning, with credentials,
authorization values and long tokens redacted.

## Shadow mode and replacing another guard

Two guards on the same command give two sets of instructions, so each host has
one enforcing guard per resource. To replace another guard with this one, run
this guard in `shadow` mode with the other guard as its `compare` reference until
`guard.py report` shows every rule sampled and no unexplained disagreement, then
turn shadow off and remove the other guard's hook in the same change. Turning
shadow back on is the rollback.

## Limits

The guard reads command text. A change made inside a script, through an alias, by
container ID only, in a string handed to `eval` or `Invoke-Expression` (for
`command` rules), or from a client whose hooks it does not see gets past it. It
backs up the claim discipline and is not a security boundary.
