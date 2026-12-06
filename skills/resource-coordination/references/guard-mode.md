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
cannot `request` runtime access.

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
| `target` | Turn mode: the registered target ID (any case); a rule-level `target` overrides it |
| `ambient`, `why`, `message` | Text for the deny message |
| rule `id` | Unique across the whole registry |
| rule `tool` | Regex over the tool name; default `Bash\|PowerShell\|Monitor` |
| rule `all`, `none` | Regexes that must all match, and that must not match |
| rule `scope` | `command` to match the whole command at once instead of each part |
| rule `mode` | `claim`, `holder`, `route`, `deny` or `ask` (below) |
| rule `strict` | Deny until access is held; default true for every mode except `claim` |
| rule `registered` | Apply the rule only when the command names a registered target (below) |
| rule `unreadable` | When the ledger cannot be read: `allow` (default), `ask` or `deny` |
| `ignore` | Command parts the guard never judges, such as commit messages |
| `include` | Globs of registry fragments to add; each glob's newest match is used |
| `shadow` | `true`, or `{"compare": [command...]}`: evaluate and log, enforce nothing |

Every `*.json` in a `registry.d` folder beside the registry is added as a fragment
too. A fragment holds `resources` and `ignore` only, so a plugin can ship its own
rules and a machine opts in by listing the plugin's file under `include`.

Matching ignores case; use `(?-i:...)` inside a pattern for a case-sensitive
part. Patterns scan at most the first 8,000 characters of a part; write option
lists so each token has a single parse, or a long command can backtrack.

How a shell command is read:

- It is split on unquoted `;`, `&`, `|` and newlines, and each part is judged
  alone, so `git commit ... && docker restart x` still triggers.
- Line continuations are joined, `#` comments dropped, and leading `(`, `{` and
  `!` removed. The contents of `$(...)` and backticks are judged as parts too.
- A heredoc body is folded into the line that opened it as one quoted argument,
  so `ssh host <<EOF ... EOF` reads as `ssh host '<body>'`.
- `cd` and `pushd` parts set the working directory for later parts (relative
  paths are resolved; a path with a variable makes it unknown), starting from
  the payload's working directory. `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` and
  `COMPOSE_PROJECT_DIRECTORY` assignments are tracked the same way. `all`
  patterns see these on `# cwd:` and `# env:` lines; `none` and `ignore`
  patterns see only the part.
- A part that runs this skill's `resource_room.py` is never judged.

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
applies the rule's mode; an unregistered one applies `otherwise` (`allow`,
`ask` or `deny`). A name the command does not spell literally (an `opaque`
match, or one with `$`, `*` or similar) counts as registered whenever a target
of that provider exists.

- `pre-tool` (PreToolUse): denies a matching call without the required access,
  once, listing every resource the command needs, the exact `join` (with
  `clientSession` pinned) and the `claim` or `request` commands, and current
  holders. A non-strict rule lets the identical command (same text and working
  directory) through once when it is retried within 10 minutes and no other
  session holds or waits for the resource; holding the access clears that
  allowance.
- **Busy ledger:** when another process holds the ledger lock, the guard retries
  once, then denies with "retry in a few seconds".
- **Fail open:** a broken registry, an unreadable ledger, a missing session ID
  or any internal error allows the call, with a `systemMessage` saying it was
  not checked.
- `session-end` (SessionEnd): cancels the session's queued requests, releases
  its runtime uses and manual claims, then leaves, except a session that takes
  part in a running target, whose leave could park it.
- `check [--tool T] [--cwd D] "<command>"` prints the rules a command triggers;
  `validate` checks the registry; `status` prints live sessions, claims, the
  runtime and, after a reboot, the recovery commands; `report [--since H]`
  summarises the log, including shadow-mode agreement.
- **Clients:** the guard reads Claude Code payloads and Copilot payloads
  (camelCase, `toolArgs` as a JSON string) and answers in both shapes. A Copilot
  subagent carries its own session ID, which never matches a claim, so under
  Copilot a strict rule allows one retry instead of denying forever.

The hooks ship as the `resource-coordination` plugin, rooted at this skill's
folder (`.claude-plugin/plugin.json`, `hooks/hooks.json`, `hooks/run-guard.sh`),
so the hook and the script it runs always come from the same version. Install
it from the marketplace that lists this skill; the skill itself is delivered
separately.

Without a registry the hooks do nothing. Decisions are logged as JSON lines to
`~/.local/state/resource-coordination/guard.log` (registry `log` overrides it).

## Limits and trust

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
2. Run this guard in shadow mode next to the old one, comparing decisions:
   `"shadow": {"compare": ["node", "<path to the old guard>"]}`. The old guard
   keeps enforcing; this one logs both decisions.
3. Read `guard.py report` until the decisions agree, adjusting the fragment.
4. Remove the old guard's hook and turn shadow mode off, in the same change.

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
