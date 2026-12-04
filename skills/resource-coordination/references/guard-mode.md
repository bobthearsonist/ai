# Guard mode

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
4. `release` as soon as the change or operation ends, then `leave`. To upgrade a
   shared claim to exclusive, release it first.

Release Guard claims before queueing a Turn: a session holding manual claims
cannot `request` runtime access.

## Dependencies nobody claims

Every session depends on some resources (an MCP gateway, the container VM, the
network) without holding a shared claim, so the ledger cannot show who relies on
them. The registry marks these `ambient`. Before changing one, take the
exclusive claim, then send the other sessions a heads-up through the harness's
session messaging and wait for "ready" or "hold". Send an all-clear afterwards.
Get the user's OK when the blast radius reaches people (household network,
remote users).

## Registry and hooks

A machine opts in with a registry file, by default
`~/.config/agents-local/resource-coordination/registry.json`
(`RESOURCE_COORDINATION_REGISTRY` overrides it). Hostnames and machine names
belong there, never in this skill.

```json
{
  "version": 1,
  "root": "~/.resource-rooms",
  "ignore": ["^\\s*git\\s+(?:commit|log|show|diff)\\b"],
  "resources": [
    {
      "key": "docker:gateway",
      "ambient": true,
      "why": "restarting it drops every session's tools",
      "contains": [],
      "rules": [
        {"id": "gateway-docker", "tool": "Bash",
         "all": ["\\bdocker\\b.*\\s(?:restart|stop|up|down)\\b", "\\bgateway\\b"],
         "none": ["\\bssh\\b"], "strict": false}
      ]
    }
  ]
}
```

A rule matches when `tool` (a regex over the tool name, default `Bash`) matches,
every `all` regex matches the command (or the JSON tool input for other tools),
and no `none` regex matches. Matching ignores case.

`scripts/guard.py` reads the registry:

- `pre-tool` (PreToolUse): when a call matches a rule and this harness session
  does not hold exclusive claims on the resource and everything it contains, it
  denies the call with the exact `join` and `claim` commands and any current
  holders. It denies once per session per rule (the retry passes) unless the
  rule is `strict`. It never takes a claim itself, never creates the root, and
  allows the call on any internal error.
- `session-end` (SessionEnd): releases this session's manual claims, then
  leaves, except a session that takes part in a running target, whose leave
  could park it.
- `check "<command>"`: prints the rules a command would trigger, for testing a
  registry.

Without a registry both hooks do nothing. Decisions are logged as JSON lines to
`~/.local/state/resource-coordination/guard.log` (registry `log` overrides it).

The guard matches command strings, so a change made inside a script, an alias or
unusual quoting gets past it. It backs up the rule; it is not a boundary.

## Orphaned claims

Claims never expire, by design. When a session crashed while holding one,
`inspect`, show the user the holder and its purpose, and on their OK `release`
with the owner's `sessionId` from the snapshot. After a reboot the ledger
refuses most actions until one `recover`; see [recovery.md](recovery.md).
