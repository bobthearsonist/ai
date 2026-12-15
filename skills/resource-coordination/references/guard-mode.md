# Guard mode and the guard hook

Guard mode protects shared, always-on things from side effects: a gateway
container, a browser bridge, a NAS service, the network. Others keep using the
resource while you act; the coordinator starts and stops nothing. It uses only
`join`, `claim`, `wait-claim`, `release`, `leave`, `inspect` and `message`.

## Keys

- Use `kind: "key"` with a lowercase `kind:name[:sub]` identity, such as
  `docker:mcpx` or `nas:<host>:dsm`. The ledger stores identities in uppercase
  and compares them case-insensitively.
- Keys are exact matches with no hierarchy. When one resource contains others
  (the Docker VM contains every local stack; a NAS reboot stops every NAS
  container), claim the parent and its children in one atomic `claim`.
- Start coarse. A key that is too broad costs a short wait; one that is too
  narrow misses a conflict.

## Flow

1. `join` with `roomKey` set to the key, so every session working on it lands in
   one room.
2. **Changing it:** `claim` the key with `mode: "exclusive"`. If it conflicts,
   `wait-claim` the same request with `timeoutMs`; on timeout, read `inspect`
   (claim `owner` → session `purpose`) and tell the user who holds it.
3. **Relying on it** for a long operation (an index run, a transfer, a test
   against it): hold a `mode: "shared"` claim for the whole window.
4. `release` as soon as the change or operation ends, then `leave`. A session's
   own claims conflict with each other, so release a shared or partial claim
   before claiming everything exclusively in one call.

Release Guard claims before queueing a Turn: a session holding manual claims
cannot `request` runtime access, and a session with a queued request cannot
take a manual claim. Plain `claim` and `wait-claim` are not blocked by an
in-flight Turn operation on unrelated resources, while a running target keeps
its declared resources claimed until it stops so a Guard claim on the same key
conflicts with it.

## Dependencies nobody claims

Every session depends on some resources (an MCP gateway, the container VM, the
network) without holding a shared claim, so the ledger cannot show who relies on
them. The registry marks these `ambient`. Before changing one, take the
exclusive claim, then send the other sessions a heads-up through your client's
session messaging (in Claude Code, `ListAgents` then `SendMessage`) and wait for
"ready" or "hold". Send an all-clear afterwards. Where the client has no session
messaging, tell the user instead. Get the user's OK when the blast radius
reaches people (household network, remote users, home automation).

## Registry

A machine opts in with a registry file, by default
`~/.config/agents-local/resource-coordination/registry.json`
(`RESOURCE_COORDINATION_REGISTRY` overrides it). Hostnames and machine names
belong there, never in this skill. Check it with `scripts/guard.py validate`.

```json
{
  "version": 1,
  "root": "~/.resource-rooms",
  "ignore": ["^\\s*git\\s+commit\\b"],
  "resources": [
    {
      "key": "docker:gateway",
      "ambient": true,
      "why": "restarting it drops every session's tools",
      "rules": [
        {"id": "gateway-docker", "strict": true,
         "all": ["\\bdocker\\b.*\\s(?:restart|stop|up|down)\\b", "\\bgateway\\b"],
         "none": ["^\\s*(?:sudo\\s+)?ssh\\b"]}
      ]
    },
    {
      "key": "stack:app",
      "mode": "turn",
      "target": "app-stack",
      "rules": [
        {"id": "app-tests", "mode": "holder", "all": ["\\brun-integration-tests\\b"]},
        {"id": "app-deploy", "mode": "route", "all": ["\\bdeploy-app-artifacts\\b"]},
        {"id": "app-lifecycle", "mode": "deny", "all": ["\\b(?:start|stop)-app-stack\\b"],
         "message": "The coordinator's adapter starts and stops the app stack."}
      ]
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `key`, `contains` | The resource and the keys a claim on it must also cover |
| `mode` | `guard` (default) or `turn`; sets the default rule mode |
| `target` | Turn mode: the registered target ID (any case), or `*` for any target; a rule-level `target` overrides it |
| `ambient`, `why`, `message` | Text for the deny message |
| rule `id` | Unique across the whole registry |
| rule `tool` | Regex over the tool name; default `Bash\|PowerShell\|Monitor` |
| rule `all`, `none` | Regexes that must all match, and that must not match |
| rule `scope` | `command` to match the whole command at once instead of each part |
| rule `mode` | `claim`, `holder`, `route`, `deny` or `ask` (below) |
| rule `strict` | Deny until access is held; default true for every mode except `claim` |
| rule `registered` | Apply the rule only when the command names a registered target (below) |
| rule `unreadable` | When the ledger cannot be read: `allow` (default), `ask` or `deny` |
| rule `requires_ledger` | Apply only when the ledger exists on this machine |
| rule `reason` | Replace the generated instructions for this rule in deny and ask text |
| `ignore` | Command parts the guard never judges, such as commit messages |
| `include` | Globs of registry fragments to add; each glob's newest match is used |
| `shadow` | `true`, or `{"compare": [command...]}`: evaluate and log, enforce nothing. `RESOURCE_GUARD_SHADOW=1` turns it on only when the registry has no `shadow` key |

Every `*.json` in a `registry.d` folder beside the registry is added as a fragment
too. A fragment holds `version`, `resources` and `ignore` only, so a plugin can
ship its own rules and a machine opts in by listing the plugin's file under
`include`. Each fragment is loaded on its own: its rule IDs are prefixed with
its name (`<file or folder>/<id>`), its `ignore` patterns apply to its own rules
only, and a fragment that fails to parse or validate is skipped and logged while
the rest of the registry keeps working; a skipped fragment adds a notice to the
next guarded call. Fragments must be regular files under 256 KB. `include` tries
each glob's matches newest first (natural version order of the path) and uses
the first valid one; a relative glob resolves against the registry's folder.

Unknown keys anywhere in the registry are errors, and `version` must be the
schema version this guard reads (1), so a typo or a newer feature never loads as
a silently weaker rule. Patterns with a nested quantifier (`(a*)*`) are rejected,
and matching for one call stops after 4 seconds where the platform allows it,
failing open with a message.

Matching ignores case; use `(?-i:...)` inside a pattern for a case-sensitive
part. Patterns scan a part in overlapping 8,000-character windows, so one match
must fit in 4,000 characters (windows past a part's first stop 2 seconds after
the call starts reading the command, so parse time counts); write option lists
so each token has a single parse, or a long command can backtrack.

How a shell command is read:

- It is split on unquoted `;`, `&`, `|` and newlines (not inside `2>&1` or
  `&>`), and each part is judged alone, so `git commit ... && docker restart x`
  still triggers.
- Line continuations are joined and leading `(`, `{` and `!` removed. An
  unquoted `#` at the start of a part or after a whitespace character skips the
  rest of its line, so only `scope: command` rules see that text. The contents
  of `$(...)` and backticks are judged as parts too,
  except where the shell would not run them: in single quotes, after a
  backslash, or in a heredoc with a quoted delimiter (`<<'EOF'`). A `PowerShell`
  command follows PowerShell's rules: a backtick escapes, `$(...)` runs except
  in single-quoted strings and `@'...'@`, and `@(...)` runs only outside quotes.
  A substitution nested more than 32 deep is read to its closing `)` without
  further nesting and judged quote-blind: whole, as fragments split at `;`,
  `&`, `|` and newlines, and through its innermost substitutions.
- A heredoc body is folded into the line that opened it as one quoted argument,
  so `ssh host <<EOF ... EOF` reads as `ssh host '<body>'`. Fed to a shell that
  reads its script from stdin (`sh`, `bash`, `zsh`, `dash`, `ksh`, `ash`, `mksh`,
  `pwsh` or `powershell`, also after `sudo`, `doas`, `env`, `exec`, `nice`,
  `nohup`, `time` or `command`: `bash <<EOF`, `cat <<EOF | sh`,
  `pwsh -Command - <<EOF`), its commands are judged as parts instead; any other
  program's heredoc body stays data.
- `cd` and `pushd` parts set the working directory for later parts (relative
  paths are resolved; a path with a variable makes it unknown), starting from
  the payload's working directory. `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` and
  `COMPOSE_PROJECT_DIRECTORY` assignments are tracked the same way. `all`
  patterns see these on `# cwd:` and `# env:` lines; `none` and `ignore`
  patterns see only the part.
- A part that runs this skill's `resource_room.py` is never judged, and neither is
  an `ignore`d part, unless it writes a file (`>`, `>>`, `tee`, `dd of=`, `cp`,
  `mv`, `sed -i`): `echo ... > file` is judged like any other write.

For other tools, patterns see the tool input as JSON.

## The guard hook

`scripts/guard.py` reads the registry. Rule modes:

| Mode | Allows when the calling harness session holds | Use |
|---|---|---|
| `claim` | exclusive claims on the key and everything it `contains` | Guard mode |
| `holder` | an active runtime use, or the prepared turn, on the target | Turn: testing or reproducing against the running instance |
| `route` | the prepared turn on the target | Turn: rebuilding or deploying loaded artifacts |
| `deny` | never | Turn: the adapter's own start and stop commands |
| `ask` | the user's approval | Anything only the user should decide, such as creating untracked infrastructure |

`ask` returns a permission prompt in Claude Code. Other clients cannot answer a
prompt from a hook, so they get a deny that tells the agent to ask the user to
run the command in their own terminal.

A `registered` condition ties a rule to the ledger's targets:

```json
{"id": "cluster-lifecycle", "mode": "deny", "all": ["\\bcluster\\s+(?:start|stop)\\b"],
 "registered": {"provider": "k3d", "fields": ["config.k3d.name", "config.containers[].name"],
                "capture": "\\bcluster\\s+(?:start|stop)\\s+(?P<name>\\S+)", "default": "k3s-default",
                "opaque": "\\s(?:-a|--all)\\b", "otherwise": "ask"}}
```

The `capture` group `name` (or `default`) is compared, ignoring case, with the
values at `fields` in targets whose `config.provider` matches. A registered name
applies the rule's mode; an unregistered one applies `otherwise` (`ask` by
default, or `allow` or `deny`). A name the command does not spell literally (an `opaque`
match, or one with `$`, `*` or similar) counts as registered whenever a target
of that provider exists, or always with `opaque_always`. The rule is judged on
every part of a chained command, and applies when any part names a registered
target.

- `args_after`: take every positional word after this pattern, parsed like a
  shell (quotes removed, flags and redirections skipped), as the names. Prefer
  it to `capture`: `stop 'x'`, `stop --wait x` and `stop a x` all name `x`.
- `capture_all`: compare every match of `capture`, not just the first.
- `any_target`: registered whenever a target of the provider exists.
- A field can be an object: `{"path": "resources[].identity", "strip":
  "k3d-cluster:", "template": "k3d-{value}-", "match": "prefix"}` strips a
  prefix from the value, builds the expected name from the template, and
  compares by prefix (for names derived from a registered one) or equality.

- `pre-tool` (PreToolUse): denies a matching call without the required access,
  once, listing every resource the command needs, the exact `join` (with
  `clientSession` pinned) and the `claim` or `request` commands, and current
  holders. A non-strict rule lets the identical command (same text and working
  directory) through once when it is retried within 10 minutes and no other
  session holds or waits for the resource; holding the access clears that
  allowance.
- **Busy ledger:** when another process holds the ledger lock, the guard retries
  once, then denies with "retry in a few seconds".
- **Fail open:** a broken base registry, an unreadable ledger, a missing session
  ID or any internal error allows the call, with a `systemMessage` saying it
  was not checked. Two opt-in exceptions: a rule's `unreadable: ask` or `deny`,
  and the busy-ledger deny above.
- `session-end` (SessionEnd): cancels the session's queued requests, releases
  its runtime uses and manual claims, then leaves, except a session that takes
  part in a running target, whose leave could park it.
- `check [--tool T] [--cwd D] "<command>"` prints the rules a command triggers;
  `validate` checks the registry; `status` prints live sessions, claims, the
  runtime and, after a reboot, the recovery commands; `report [--since H]`
  summarises the log, including shadow-mode agreement.
- **Clients:** the guard reads Claude Code payloads and Copilot payloads
  (camelCase, `toolArgs` as a JSON string) and answers in both shapes. A Copilot
  subagent's runtime use is recorded under its own session ID, which never
  matches (the client is decided by the payload shape, never the environment), so under Copilot `holder` and `route` rules allow one retry. Guard
  claims stay strict: the printed `join` pins the session ID.
- **Copilot CLI** installs this plugin as a single skill (its `SKILL.md` is at the
  root) and does not run its hooks. Register them as a user-level Copilot hook
  instead, `~/.copilot/hooks/resource-coordination.json`, with the same
  `PreToolUse` and `SessionEnd` entries calling Copilot's installed copy:
  `sh "$HOME/.copilot/installed-plugins/<marketplace>/resource-coordination/hooks/run-guard.sh" pre-tool`.
  Use plain tool names in the matcher (`Bash|PowerShell|Edit|Write|...`): Copilot
  compares those with its own and the Claude names, but treats any other matcher
  as a case-sensitive regex against its own lowercase names. Copilot sends
  Claude-style payloads to these hooks, so the log records the client as `other`.

The `resource-coordination` plugin is rooted at this skill's folder
(`.claude-plugin/plugin.json`, `hooks/hooks.json`, `hooks/run-guard.sh`). A
plugin with `SKILL.md` at its root also loads that skill, so the plugin
delivers the skill, the hooks and the script together, at one version. A machine
that also syncs the skill folder should mark it as plugin-delivered (for this
toolkit, `plugins.resource-coordination.delivers: resource-coordination` in
`local.yaml`), or the skill is listed twice. The manifest has no `version`, so
each commit is a new version and `plugin update` picks it up. The launcher runs
under `sh`; on Windows that needs Git Bash, as Claude Code itself does.

Without a registry the hooks do nothing. Decisions are logged as JSON lines to
`~/.local/state/resource-coordination/guard.log` (registry `log` overrides it),
created readable by the owner only. Command text is kept for tuning, with
credentials, authorization values and long tokens redacted.

## Limits and trust

The guard never acquires a claim on a session's behalf: `PreToolUse` cannot
guarantee a matching release and claims do not expire, so auto-acquiring would
leave orphaned claims on crash or interruption.

The guard reads command text. A change made inside a script, through an alias, by
container ID only, or from a client whose hooks it does not see gets past it; it
backs up the rule and is not a security boundary. The coordinator is cooperative:
a session ID is a bearer token, so a session that reads another's ID from
`inspect` can release its claims, and the retry markers in the temp directory are
not secret. Subagents share their parent's harness session ID, so they share its
claims, retry allowances and session end. On Windows PowerShell 5.1, pass JSON
with `--request-file` rather than an inline `--request-json`.

## Writing Turn rules

Register the target first (the ID is in `inspect`); a `holder` or `route` rule
for an unregistered target denies until it exists. Map tests and reproduction to
`holder`, rebuilds and deploys of loaded artifacts to `route`, and the adapter's
own start and stop commands to `deny`, with a `registered` condition when the
same command can also act on things the coordinator does not track. Reading logs
and status needs no rule.

## Combining with another guard

Two guards on the same command give two sets of instructions, so each machine
has one enforcing guard per resource. To replace a domain plugin's own guard
with this one:

1. Express the plugin's rules as a registry fragment that the plugin ships, and
   list it under `include` in the machine's registry.
2. Replay a corpus of real commands through both guards offline (registered,
   unregistered, opaque, chained, Copilot and unreadable cases) and fix the
   fragment until they agree; keep the corpus as a test in the plugin's repo.
3. Run this guard in shadow mode next to the old one, comparing decisions:
   `"shadow": {"compare": ["node", "<path to the old guard>"]}`. The old guard
   keeps enforcing; this one logs both decisions, the cwd, tool, client and both
   reasons. The reference runs alongside the evaluation with a 5 second budget,
   and a crash, bad output or a non-zero exit is logged as an error, never as an
   allow; exit code 2 and `"decision": "block"` count as denies. A reference that
   runs too long is killed with its whole process group.
4. Read `guard.py report` and switch over only when every rule has enough
   samples (`--min-samples`, default 20), no disagreement is unexplained over a
   week, both clients you use appear, and the `ask` and unreadable paths have
   been exercised.
5. Switch over in order: install this plugin and confirm it runs, turn shadow
   mode off, then remove the old guard's hook in its own plugin release. To roll
   back, turn shadow mode back on and restore the old hook.

## After a reboot or a crash

Claims never expire, by design. When a session crashed holding one, show the
user the holder and its purpose (`guard.py status`), and on their OK `release`
with the owner's `sessionId` from the snapshot.

After a reboot, join and claim fail until the ledger is reconciled, and the
recovery-only join is refused while any session never left. Release still works
under a boot mismatch, so with the user's OK:

1. `release` each dead session's manual claims with its recorded `sessionId`.
2. `recover` with `confirm: "RECONCILE"`, `mode: "verify-stopped"` and the
   runtime generation from `inspect`, as any session that never left. With no
   registered target this inspects nothing.
3. `leave` each dead session.

`guard.py status` and the guard's deny message print these commands with the
real IDs. With registered targets, follow [recovery.md](recovery.md).
