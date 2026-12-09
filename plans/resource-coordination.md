# Resource Coordination - Plan

> Planned, 2 December 2026. Implementation not started.
> The design is agreed in outline. The research that was meant to verify it was stopped after one of ten reports, so Phase 0 closes the open facts before anything is built.

## What gets built

| # | Deliverable | Where it lives | Code? |
|---|---|---|---|
| 1 | Resource registry for the home Mac | `~/.config/agents-local/resource-coordination/registry.json` | data |
| 2 | Always-loaded rule for the home Mac | `~/.config/agents-local/.github/instructions/resource-coordination.instructions.md` | text |
| 3 | `SKILL.md` restructure and `references/guard-mode.md` | `ai` repo, `skills/resource-coordination/` | text |
| 4 | Guard-mode recognition cases | `ai-private`, `evals/cases/resource-coordination/` | eval cases |
| 5 | Generic guard hook with the new `claim` mode | `ai` repo, shipped through the `ai-private` plugin hooks | **yes** |
| 6 | Session-end release | same hook package | **yes** |
| 7 | Registry and rules for the work machine | that machine's local config | data, text |

Hooks ship through the plugin, not through the sync script, so a hook change needs a plugin release and a client restart.

## Phase 0: close the open facts (about half a day)

Each is a short test on a throwaway root or a read of the code. None changes anything live.

- [ ] Keys: exact-match only, or any hierarchy? Decides whether the registry must expand parents into children.
- [ ] Same-session upgrade from shared to exclusive: confirm it needs a release first.
- [ ] A Guard claim against a running target's declared key, and the reverse: confirm they conflict.
- [ ] `leave` with claims still held: confirm it refuses, with which exit code.
- [ ] Hook inputs: which `session_id` a subagent's tool call carries, and whether a deny from a `PreToolUse` hook behaves the same in background jobs.
- [ ] Whether a worktree-isolated background job may run the coordinator, which writes outside the worktree.
- [ ] Inventory: the real list of Docker projects on the home Mac, the NAS stacks, and the exact commands sessions use to change them.
- [ ] Measure from past transcripts how often the candidate patterns would have fired, and how many of those were harmless.

**Done when:** every **[unverified]** mark in the design is replaced by a result.

## Phase 1: home Mac registry and rule (no repo changes)

Registry format: JSON, because the coordinator and its hooks use only the standard library.

```json
{
  "root": "~/.resource-rooms",
  "resources": [
    {
      "key": "docker:mcpx",
      "mode": "guard",
      "ambient": true,
      "why": "MCP gateway: every session's MCP tools drop when it restarts",
      "rules": [
        { "id": "mcpx-container", "tool": "Bash",
          "pattern": "\\bdocker\\s+(restart|stop|kill|rm)\\b[^|;&]*\\bmcpx\\b" }
      ]
    },
    {
      "key": "host:docker-desktop",
      "mode": "guard",
      "ambient": true,
      "contains": ["docker:mcpx", "docker:qdrant-mcp", "docker:neko"],
      "rules": []
    }
  ]
}
```

Starter resources, to be confirmed against the Phase 0 inventory:

| Key | Covers | Ambient | Blast radius |
|---|---|---|---|
| `host:docker-desktop` | the Docker VM; contains every local stack | yes | all local sessions |
| `docker:mcpx` | the MCP gateway | yes | all local sessions, Claude Desktop |
| `docker:qdrant-mcp` | the search index, indexers and watchers | no | sessions searching or indexing |
| `docker:neko` | the signed-in agent browser | no | sessions driving that browser |
| `host:playwright-chrome-bridge` | the bridge to everyday Chrome | no | sessions using it; restarting it also orphans the gateway's session |
| `nas:<nas-host>:dsm` | reverse proxy, firewall, certificates, packages, virtual machines | yes | household, remote users |
| `nas:<nas-host>:docker:<stack>` | one NAS stack (the broker claims on 30 November belong here) | no | whatever uses that stack |
| `net:lan` | gateway, mesh, DNS | yes | household; can cut off the session making the change |
| `ha:core` | Home Assistant restarts | no | household automations |

The rule file says, in about ten lines: these keys are shared on this machine; load `resource-coordination` before changing one; claim exclusive before a change and shared during a long dependency; for ambient keys also send peers a heads-up and wait for replies; release when done. The key list in it is generated from the registry so the two cannot drift.

**Done when:** a fresh session asked to restart the gateway loads the skill and claims `docker:mcpx` before acting, with no hook installed.

## Phase 2: skill text and evals

- [ ] Restructure `SKILL.md`: choosing rule first, shared rules once (root, join, recovery), then a short section per mode. Guard detail goes in `references/guard-mode.md`.
- [ ] Amend the `wait-claim` sentence in `SKILL.md` and `room-protocol.md` so it is scoped to Turn, and say in the commit that this reverses a deliberate 18 November restriction for Guard only.
- [ ] Extend the description for Guard. It has 276 characters of room (748 of 1,024).
- [ ] Add Guard cases to the recognition suite: at least four that should trigger (restart a shared gateway container, recreate a stack another session is indexing against, change a NAS reverse-proxy rule, commit router or DNS config) and four that should not (`docker ps` or logs, a read-only ssh listing, editing a compose file without applying it, explaining a container).

**Done when:** the five existing cases still pass and the new ones pass, measured on the description alone with no machine-local rule staged. The read-only compose-file case is the one most likely to break.

## Phase 3: the guard hook

- [ ] Write the generic, registry-driven guard hook in the skill with its own tests, following the shape in the design. Do not copy code from the work-side plugin.
- [ ] Add the `claim` rule mode: allow when a non-departed coordinator session of this harness session holds the key in the required mode.
- [ ] Deny-once per session per rule, with the exact `join` and `claim` commands in the message; write every match to a local log.
- [ ] Register it in the `ai-private` plugin for `Bash` and the listed MCP tools; confirm it is a no-op on a machine with no registry.

**Done when:** on the home Mac an unclaimed `docker restart mcpx` is denied once with the claim command, the same command after claiming passes silently, a read-only `docker ps` never triggers, and removing the registry file makes the hook do nothing.

## Phase 4: endings and recovery

- [ ] `SessionEnd` hook: release this session's manual claims, then leave; skip `leave` when the session took part in a running target; never fail the session end.
- [ ] Write the orphan procedure into `recovery.md`: inspect, show the holder, release with the owner's ID on the user's OK.
- [ ] Write the reboot step into the home rule: with no targets registered, one `recover` (`verify-stopped`) after a restart. Test it on a throwaway root first, then once for real after the next reboot.

**Done when:** ending a session that holds a claim leaves no claim behind, and a reboot costs one command.

## Phase 5: work machine

- [ ] Write its registry: the application stack as Turn rules (`route` and `holder`), the build slot and shared checkouts as Guard rules.
- [ ] Decide whether that machine's existing guard keeps running or hands over to the generic one, and confirm only one of them fires per command.
- [ ] Run the recognition suite there, including the new Guard cases.
- [ ] Move every client on that root to the same skill release together.

## Phase 6: review after a week of logs

- [ ] From the guard log: matches per day, how many were real, how many retries went ahead without a claim. Tighten precise rules to deny-until-held; drop or narrow noisy ones.
- [ ] Decide on the multi-pool engine change. Default: not yet.

## Housekeeping

- [ ] Replace the "resource-coordination adapter" open item in Agent logged-in browser (neko) and the 25 November neko session note with a pointer to Guard claims.
- [ ] An inactive PowerShell copy of the skill sits in the plugin cache on the home Mac; remove it.

## Open questions

1. One `net:lan` key, or gateway and mesh separately? The plan assumes one.
2. Does the work machine already have a second thing that needs single-instance turns? If yes, the pool change moves up.
3. Deny-once as the starting strictness for every rule, or deny-until-held from day one for `net:lan` and `nas:<nas-host>:dsm`?

---

## Design

> Draft, 2 December 2026. Nothing here is built.
> Each fact is marked **[tested]** (run against a throwaway coordinator root in the 29-30 November session), **[report]** (from the one research report that finished before the research was stopped; it cites code lines and its own test runs), or **[unverified]**. The unverified items are Phase 0 of the plan.

### Summary

One coordinator, one root per machine, two named modes that share one claim table:

- **Guard** protects shared things from side effects. A session holds a *shared* claim while it relies on something and an *exclusive* claim while it changes it. The coordinator starts and stops nothing.
- **Turn** decides whose instance runs when only one can. It is today's adapters, targets and first-come queue, unchanged.

The engine needs no change for Guard. The work is around it: the skill text, a per-machine registry of what is shared, one guard hook that reads the registry, and a release step when a session ends.

### The problem

- **Home Mac: side effects.** Sessions restart or reconfigure things other sessions rely on (the MCP gateway, the indexing stack, NAS services, the home network). Capacity is not the issue.
- **Work machine: one instance at a time.** Only one local application stack can run, so sessions take turns.
- **Recognition is the weak point on both.** On the home Mac the skill is installed and healthy, but no rule, hook or domain skill tells an agent what is shared, and its description is worded for "a local application stack". The ledger there held 0 adapters and 0 targets. **[tested]** The skill's history shows the same pattern: it was not loaded when it applied, and the strict recognition gate in the evals was never met. **[report]**
- Recognition is inconsistent, not absent: on 30 November another session claimed `<NAS-HOST>:MQTT-BROKER` before each broker restart on the NAS. **[tested]**

### The two modes

| | Guard | Turn |
|---|---|---|
| Question | May I change this while others rely on it? | Whose instance gets to run now? |
| Others while you act | keep running | drain, then their instance is stopped |
| Engine actions | `join`, `claim`, `wait-claim`, `release`, `leave`, `inspect`, `message` | adapters, targets, `request`, `activate`, `park`, cohort, freeze, `run` |
| Who starts and stops things | the session | the coordinator, through a pinned adapter |
| Waiting | `wait-claim` with a timeout (polling, not first-come) | strict first-come queue |
| Home Mac | Docker stacks, NAS, network, Home Assistant | nothing today |
| Work machine | shared checkouts, the build slot, always-on services | the application stack |

**Choosing rule (goes at the top of `SKILL.md`):** if your action needs a *different instance* from the one others are using, take a Turn. If it only *changes something others rely on*, take a Guard claim.

#### Why not adapters for always-on services

The protocol "enforces one active target and one heavy mutation per root". Registering the MCP gateway and the indexing stack as targets would make the coordinator stop one to start the other. This is structural: the state has a single `runtime` object and a single `operation` object. **[report]**

#### How the modes share one root

- Plain `claim` and `wait-claim` are not blocked by a Turn operation in flight. **[report]**
- A session that holds manual claims cannot queue for a Turn, and a session with a queued request cannot take a claim. Release Guard claims before queueing. **[report]**
- A running target keeps its declared resources claimed until it stops, so a Guard claim on the same key should conflict with it. **[unverified]**

### Guard mode in detail

#### Resource keys

- Kind `key`, lowercase in the registry (the engine stores them uppercase **[tested]**), shaped `kind:name[:sub]`: `docker:mcpx`, `nas:<nas-host>:dsm`, `net:lan`.
- Start coarse. A key that is too broad costs a short wait; one that is too narrow misses a conflict.
- Treat keys as exact-match with no hierarchy **[unverified]**. Containment lives in the registry: a parent lists its children, and a claim on the parent claims them all in one atomic call.
- Checkouts stay as `path` claims, as today.

#### The flow

1. `join` with a stable `roomKey` for the resource (so sessions land in one room).
2. Changing it: `claim` exclusive. If refused, `wait-claim` with a `timeoutMs`; on timeout, tell the user who holds it (from `inspect`: claim -> owner -> session purpose).
3. Relying on it for a long operation (an index run, a transfer, a test): `claim` shared for the duration.
4. `release` as soon as the change or the operation is done, then `leave`.

Tested on a throwaway root with three sessions in separate rooms: two shared claims on `docker:mcpx` coexist; an exclusive claim is refused with `Conflict`; `wait-claim` times out with exit 3 and no claim; after both releases it is granted at once. **[tested]**

Upgrading shared to exclusive: release the shared claim first, then claim exclusive **[unverified]**.

#### Dependencies nobody claims

Every session depends on the MCP gateway, the Docker VM and the LAN without ever holding a shared claim, so the ledger cannot show who relies on them. For resources the registry marks `ambient`:

1. Take the exclusive claim (this still stops two sessions changing it at once).
2. Send a heads-up to the other sessions over the harness's session-to-session messages and wait for "ready" or "hold". Sessions already do this by hand: on 30 November one announced a mesh relay reflash this way, and on 27 November another asked nine peers who owned uncommitted work. **[tested]** **[report]**
3. Get the user's OK when the blast radius goes beyond local sessions (household network, remote users).
4. Afterwards send the all-clear, so a session whose tools vanished knows why.

The coordinator's own `message` action is not used for this: nothing makes other sessions read it.

### The guard hook

A guard of this shape already runs on the work machine as a `PreToolUse` hook: a rule table, a lookup of the calling session by `clientSession`, fail-open behavior, and a decision returned in both the Claude Code and Copilot shapes. It checks Turn access only and never looks at claims. That code belongs to the work side and stays there. **[report]**

The generic guard in this skill follows the same shape, is written fresh, and adds one mode:

| Rule mode | Allows when | Use |
|---|---|---|
| `route` | never; tells the agent which coordinator action does it | Turn lifecycle and rebuild commands typed into a shell |
| `holder` | this session holds a runtime use or the turn | Turn: using the running instance |
| `claim` (new) | this session holds a claim on the rule's key in the required mode | Guard |

Design rules, most of them already proven by that guard **[report]**:

- **Driven by the per-machine registry.** No registry, no rules, no effect. This is what keeps it silent on a machine that already runs its own guard.
- **Check that `state.json` exists before calling `inspect`.** `inspect` creates a missing root and takes the state lock.
- **Match the session correctly.** One harness session can own several coordinator sessions; take those whose `clientSession` equals the hook's `session_id` and that have not left.
- **Fail open.** Any exception, an unreadable ledger, or a `Boot` or `Host` refusal allows the command and says why. A crashed hook must never block work.
- **Start as deny-once.** The first matching command in a session is denied with the exact claim command to run; the retry passes. This is the convention `skill-check.sh` already uses, and unlike a permission prompt it works in background jobs. Tighten a rule to deny-until-held only after reviewing a week of logs.
- **Exempt** read-only commands, `--help`, and anything that calls `resource_room.py`.
- **Log every match** (time, session, rule, decision) to a local file. That log is the evidence for tightening rules.

**Rejected: the hook taking the claim itself around one command.** Nothing can guarantee the release (a `PreToolUse` hook cannot release, and claims never expire by design). An earlier acquire-run-release wrapper left orphaned claims that blocked other sessions for most of an hour. **[report]**

Known gaps: the guard reads command strings, so a mutation hidden in a script, an alias or unusual quoting gets past it. It is a backstop for the rule, not a boundary.

### When a session ends, crashes or the machine reboots

- **Session end:** a `SessionEnd` hook releases the session's manual claims, then leaves. It must tolerate refusal (`leave` fails under a boot or host mismatch). It must not `leave` a session that took part in a running target, because the last participant leaving parks (stops) the target. **[report]**
- **Crash:** the hook does not run and the claim stays. Claims never expire, and the engine has no heartbeat, by design. The procedure: `inspect`, show the user the holder and its purpose, and on their OK release it using the owner's session ID from the snapshot. That is how every past orphan was cleared. **[report]**
- **Reboot:** every action except `inspect`, `release`, `release-use`, `cancel` and `message` fails with `Boot` until one `recover`. With no targets registered (the home Mac) that is one safe `verify-stopped` call. **[report]** The home Mac's root has not crossed a reboot yet, so this is untested there.
- **Hostname drift:** every action fails with `Host`. Fixed on the home Mac on 29 November by pinning HostName.

### Decisions kept and amended

| Decision | Status in this design |
|---|---|
| One root per machine; never parallel roots | Kept. Both modes use it. |
| No expiry, no stealing by age, no clean-up by PID, no daemon | Kept. Hence no auto-acquire, and orphans are cleared by a person. |
| Cooperative, not a security boundary | Kept. The guard is a backstop. |
| The engine knows no product policy; domain layers own it | Kept. The registry is that layer. |
| Public repos carry no hostnames or private values | Kept. The registry is machine-local. |
| Guard hooks fail open and do nothing where no ledger exists | Kept, and extended: nothing without a registry. |
| `wait-claim` is "never for queueing runtime use, startup, or loaded-artifact rebuild/deploy" | **Amended, openly.** It stays forbidden as a substitute for the Turn queue. It becomes the intended wait in Guard mode. |
| A global "shared local stacks" instruction (removed 25 November) | Not reintroduced. Recognition comes from a machine-local rule and the guard; the evals keep measuring the description alone. |
| "One active target per root" | Kept for now. See below. |

### Deferred: more than one Turn pool

If a machine ever needs two independent single-instance things, the one-target rule makes them exclude each other. The fix is to let targets exclude each other only when their declared resources conflict, with competing stacks sharing an exclusive `slot:<pool>` key. It is a schema-level change with a second consumer (any guard that reads `state.runtime`), and every client on a root must move together. **[report]** Do it only when a second pool actually exists.

### Limits

- Coordination is voluntary and covers sessions on one machine. It does not see cloud sessions, the other machine, Home Assistant automations, NAS scheduled jobs, clicks in an admin UI, or other people on the network.
- Guard waiting is not first-come. A steady stream of shared holders can starve a session waiting to change something. Unlikely with a handful of sessions.
- Sessions, events and history in the ledger never shrink. **[report]**
- Copilot session matching is not verified; the existing guard falls back to deny-once there. **[report]**
