---
name: resource-coordination
description: Coordinate agent sessions on one host that share local resources, through a ledger of claims on resource keys, FIFO waits, instance pools, ready/freeze barriers for shared checkouts, and a guard hook. Use before advising on, planning, or performing start, stop, use, rebuild, or deploy actions involving a local application stack, cluster, container or its loaded artifacts that other sessions may share, even when coordination is not mentioned; also for competing builds in a shared checkout, a guard deny, or claims left by a crashed or interrupted session. For plan-only or answer-only requests about these actions, load this skill without running ledger commands. Also use before restarting, recreating, or reconfiguring a shared always-on service other sessions rely on (containers, MCP gateways, browser bridges, NAS or network services). Read-only source inspection does not require coordination.
---

# Resource coordination

The ledger records who holds what on this host, so cooperating agent sessions
can share it. It never starts, stops or configures anything: you run the
domain's own tool while you hold the claim. Call `scripts/resource_room.py`
(standard-library Python 3.9+) with JSON requests. Never edit ledger files or
improvise locks.

## Safety rules

- Never stop or kill another session's resource to make room. Wait in FIFO
  order (`claim` with `wait`) or ask its owner.
- A live session's claims are never taken, however long it has been idle.
- Adopt only what no live session holds (`orphaned` claims, unmanaged
  instances), after checking the resource.
- Hold the claim for the whole time you change or rely on the resource, and
  release it when you finish.

**Blocked:** on any uncertainty (an undeclared type, an unclear key, an unknown
owner, a deny you do not understand), stop, tell the user what and why, and
wait. Never get the same effect another way.

## Plan-only requests

Load this guidance without running ledger or lifecycle commands. Begin with a
**Coordination safety** preface that copies the safety rules verbatim, then name
the exact keys, claim modes and steps.

## The model

- **Keys.** A resource is a key `type:part/part`, such as `broker:orders`; the
  bare `type:` covers every instance of the type. Files in a shared checkout are
  `path` resources and cover their subtree. Types come from the host registry
  and the fragments domain plugins ship.
- **Claims.** `exclusive` to change a resource, `shared` to rely on it. Claims
  with `wait` queue in one FIFO, and nobody jumps it.
- **Instances and pools.** `start` records an instance running and takes a place
  in its type's pool; `stopped` gives the place back. A listing finds running
  instances nobody started (`unmanaged`), and they take places too.
- **Barriers.** `cohort`, `ready`, `freeze` and `thaw` let one session build a
  checkout that others edit.
- **Run.** `run` executes one script under a claim and a pool slot. A `partial`
  outcome leaves its resources in `attention` for repair.

## Steps

1. Use the host's one root: `~/.resource-ledger`, unless `RESOURCE_LEDGER_ROOT`
   or the registry's `root` names another. Never use a different root to get
   around a claim.
2. `inspect`, then `join` with your `purpose`, a `roomKey` shared by every
   session on the same work, and your client's session ID as `clientSession`.
   Keep the returned `sessionId` and `roomId`.
3. Take the key from the domain skill. `claim` it with `wait` and a `timeoutMs`:
   exclusive to change it, shared to rely on it. Claim everything you need in
   one request, and keep the waiting call running until it returns.
4. Call `start` before the domain's start command, and `stopped` after its stop
   command.
5. Build or deploy through `run`, with the script, its SHA-256 and a slot `pool`.
   When other sessions edit the checkout, build inside a barrier.
6. `release` when you finish, then `leave`. A session ends with `leave` or with
   its client process, not when the CLI exits.
7. On `Busy` or `Timeout`, wait or retry. On `Orphaned`, `Capacity`, an
   `attention` claim, a reboot or a `Schema` refusal, read the recovery
   reference.

## Always-on services

Some services every session relies on without holding a claim: a gateway, the
container VM, the network (`ambient` in the registry). Before changing one, take
the exclusive claim, give the other sessions a heads-up through your client's
session messaging (or tell the user), and wait for "ready" or "hold". Send an
all-clear afterwards. Get the user's OK when the change reaches people, such as
a household network or remote users.

## The guard

On a host with a registry, the guard hook checks commands against its rules. A
deny names the exact `join` and `claim` requests and the current holders: follow
them, or wait. Never get around it with a script, an alias or another shell.

## References

| Read | When |
|---|---|
| [room-protocol.md](references/room-protocol.md) | Before composing a request beyond the steps above; for results, error codes, the FIFO, liveness, the sweep and `run` |
| [registry.md](references/registry.md) | Writing or reviewing a registry, a fragment, a type, a pool, a listing or a guard rule |
| [barriers.md](references/barriers.md) | Sessions edit a shared checkout and one of them builds or deploys it |
| [guard-mode.md](references/guard-mode.md) | A guard deny, prompt or fail-open notice needs explaining, or the hook needs setting up |
| [recovery.md](references/recovery.md) | `Orphaned`, `Capacity`, `attention`, a dead session, a reboot or a `Schema` refusal |

## Domain composition

Load the domain skill as well. It owns the types, pools and guard rules in its
fragment, which key each workflow claims, and the tools that start and stop
things. This skill names no product. It is cooperative coordination on one
host, not a security boundary, a scheduler or a daemon.
