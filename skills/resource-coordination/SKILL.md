---
name: resource-coordination
description: Coordinate agent sessions on one host that share local resources, through a ledger of claims, FIFO waits, instance pools, barriers for shared checkouts, and a guard hook. Use before advising on, planning, or performing start, stop, use, rebuild, or deploy actions involving a local application stack, cluster, container or its loaded artifacts that other sessions may share, even when coordination is not mentioned; also for competing builds in a shared checkout, a guard deny, claims left by a crashed or interrupted session, or registering a new shared resource type. For plan-only or answer-only requests about these actions, load this skill without running ledger commands. Also use before restarting, recreating, or reconfiguring a shared always-on service other sessions rely on (containers, MCP gateways, browser bridges, NAS or network services). Read-only source inspection does not require coordination.
---

# Resource coordination

The ledger records who holds what on this host, so cooperating agent sessions can
share it. It never starts, stops or configures anything: you run the resource's
own tool while you hold the claim. Call `scripts/resource_room.py`
(standard-library Python 3.9+) with JSON requests. Never edit ledger files or
improvise locks.

It works unattended: decide from the ledger, and stop for the user only where
these rules say so.

## Safety rules

- Never stop or kill another session's resource to make room. Wait in FIFO order
  (`claim` with `wait`) or ask its owner.
- A live session's claims are never taken, however long it has been idle.
- Adopt only what no live session holds (`orphaned` claims, unmanaged instances),
  after checking the resource.
- Hold the claim for the whole time you change or rely on the resource, and
  release it when you finish.

**Blocked:** on an unclear key, an unknown owner or a deny you do not understand,
stop, tell the user what and why, and wait. Never get the same effect another
way. A type that is not registered is not a reason to stop: register it.

## Plan-only requests

Load this guidance without running ledger or lifecycle commands. Begin with a
**Coordination safety** preface that copies the safety rules verbatim, then name
the exact keys, claim modes and steps.

## The model

A resource is a **key** `type:part/part`, such as `broker:orders`; `type:` covers
every instance. Any session registers a **type**, and the guard then protects its
commands. An `exclusive` **claim** lets you change a resource and a `shared` one
rely on it; waiting claims queue in one FIFO. **Instances** take places in a
**pool** from `start` to `stopped`. A **barrier** freezes a shared checkout for
one builder, and `run` executes one script under a claim.

## Steps

1. Use the host's one root: `~/.resource-ledger`, unless `RESOURCE_LEDGER_ROOT`
   or the host file names another. Never use a different root to get around a
   claim.
2. `join` with your `purpose`, a `roomKey` shared by every session on the same
   work, and your client's session ID as `clientSession`. Keep the returned
   `sessionId` and `roomId`. The result lists the registered `types`; `inspect`
   also shows the `pools`.
3. Use the existing type when one fits, and never register a second name for the
   same thing. Otherwise `register` it, then claim:

   ```json
   {"sessionId": "<sessionId>", "definition": {"type": "broker", "about": "Local brokers, by container name",
    "guard": ["docker stop|rm broker-<name>"]}}
   ```

4. `claim` the key with `wait` and a `timeoutMs`: exclusive to change it, shared
   to rely on it. Claim everything you need in one request, and keep the waiting
   call running until it returns.
5. Call `start` before the start command, and `stopped` after the stop command.
6. Build or deploy through `run`, with the script, its SHA-256 and a slot `pool`.
   When other sessions edit the checkout, build inside a barrier.
7. `release` when you finish, then `leave`. A session ends with `leave` or with
   its client process, not when the CLI exits.
8. On `Busy` or `Timeout`, wait or retry. On `Orphaned`, `Capacity`, an
   `attention` claim, a reboot or a `Schema` refusal, read the recovery
   reference.

## Rules that always apply

- An exit code never proves something stopped. Check that it is gone before
  calling `stopped`.
- After a partial stop, start nothing else until it is resolved.
- Never rebuild files that a running process has loaded.
- Put no secrets in anything written to the ledger (definitions, notes, messages,
  records, run parameters): every session reads it.
- When you find something running that the ledger does not know, `report` it, and
  ask the user before stopping it.

## Always-on services

Some services every session relies on, often without a claim: a gateway, a
database server, the network. Register them with `"shared": true`, and never stop
one to make room. Before changing one, take the exclusive claim, warn the other
sessions with your client's session messaging or a host `message` (`roomId`
null), and wait for objections. Send an all-clear afterwards. Get the user's OK when the change
reaches people, such as a household network or remote users.

## The guard

The guard hook checks shell commands and MCP tool calls against the registered types. A deny names
the requests to make and the current holders: follow them, or wait. Never get
around it with a script, an alias or another shell.

## References

| Read | When |
|---|---|
| [types.md](references/types.md) | Registering or changing a type, a pattern or a pool; `report`; the host file |
| [room-protocol.md](references/room-protocol.md) | Composing other requests; results, error codes, the FIFO, liveness and `run` |
| [barriers.md](references/barriers.md) | Sessions edit a shared checkout and one of them builds or deploys it |
| [guard-mode.md](references/guard-mode.md) | A guard deny or notice needs explaining, or the hook needs setting up |
| [recovery.md](references/recovery.md) | `Orphaned`, `Capacity`, `attention`, a dead session, a reboot or `Schema` |

A domain skill, when there is one, says which keys each workflow claims and which
tools start and stop things. This is cooperation on one host, not a security
boundary or a scheduler.
