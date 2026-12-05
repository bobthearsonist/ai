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
  (the Docker VM contains every local stack), claim the parent and its children
  in one atomic `claim`.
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
   own shared claim conflicts with its exclusive one, so release a shared claim
   before claiming exclusive.

Release Guard claims before queueing a Turn: a session holding manual claims
cannot `request` runtime access.

## Dependencies nobody claims

Every session depends on some resources (an MCP gateway, the container VM, the
network) without holding a shared claim, so the ledger cannot show who relies on
them. The registry marks these `ambient`. Before changing one, take the
exclusive claim, then send the other sessions a heads-up through the harness's
session messaging (in Claude Code, `ListAgents` then `SendMessage`) and wait for
"ready" or "hold". Send an all-clear afterwards. Get the user's OK when the
blast radius reaches people (household network, remote users).

## Registry

A machine opts in with a registry file, by default
`~/.config/agents-local/resource-coordination/registry.json`
(`RESOURCE_COORDINATION_REGISTRY` overrides it). Hostnames and machine names
belong there, never in this skill.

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
        {"id": "gateway-docker",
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
        {"id": "app-start", "mode": "route", "all": ["\\bstart-app-stack\\b"],
         "message": "The coordinator's adapter starts the app stack."}
      ]
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `key`, `contains` | The resource and the keys a claim on it must also cover |
| `mode` | `guard` (default) or `turn`; sets the default rule mode |
| `target` | Turn mode: the registered target ID a use or turn must be on |
| `ambient`, `why`, `message` | Text for the deny message |
| rule `tool` | Regex over the tool name; default `Bash\|PowerShell\|Monitor` |
| rule `all`, `none` | Regexes that must all match, and that must not match |
| rule `mode` | `claim`, `holder` or `route` (below) |
| rule `strict` | Deny until access is held; default true for `holder` and `route` |
| `ignore` | Command parts the guard never judges, such as commit messages |

Matching ignores case; use `(?-i:...)` inside a pattern for a case-sensitive
part. A shell command is split on unquoted `;`, `&`, `|` and newlines, and each
part is judged alone, so `git commit ... && docker restart x` still triggers.
`cd` and `pushd` parts set the working directory for the parts after them, and
the payload's working directory is the starting point; patterns see it on a
`# cwd: <path>` line. A part that runs `resource_room.py` is never judged.
For other tools, patterns see the tool input as JSON.

## The guard hook

`scripts/guard.py` reads the registry. Rule modes:

| Mode | Allows when the calling harness session holds | Use |
|---|---|---|
| `claim` | exclusive claims on the key and everything it `contains` | Guard mode |
| `holder` | an active runtime use, or the prepared turn, on the target | Turn: using the running instance |
| `route` | the prepared turn on the target | Turn: lifecycle, rebuild and deploy commands |

- `pre-tool` (PreToolUse): denies a matching call without the required access,
  naming the exact `join` (with `clientSession` pinned) and `claim` or `request`
  commands, any current holders, and recovery steps when the ledger reports a
  boot mismatch. A non-strict rule lets the identical command through once when
  it is retried within 10 minutes, so a false match costs one retry; holding the
  access clears that allowance. It never takes a claim itself and never creates
  the root.
- **Fail open:** if the registry is broken or the ledger cannot be read (for
  example lock contention), the call is allowed and a `systemMessage` says it was
  not checked.
- `session-end` (SessionEnd): cancels the session's queued requests, releases
  its manual claims, then leaves, except a session that takes part in a running
  target, whose leave could park it.
- `check [--tool T] [--cwd D] "<command>"`: prints the rules a command triggers.

Without a registry both hooks do nothing. Decisions are logged as JSON lines to
`~/.local/state/resource-coordination/guard.log` (registry `log` overrides it).

The guard matches command text. A change made inside a script, an alias or an
interpreter gets past it, and a hook only sees the tools its matcher routes. It
backs up the rule; it is not a boundary.

## Orphaned claims

Claims never expire, by design. When a session crashed while holding one,
`inspect`, show the user the holder and its purpose, and on their OK `release`
with the owner's `sessionId` from the snapshot. After a reboot the ledger
refuses most actions until one `recover`; see [recovery.md](recovery.md).
