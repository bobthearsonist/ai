---
name: resource-coordination
description: Coordinate agent sessions on one host that share local resources, through a ledger of claims, FIFO waits, instance pools, commands run under a claim, and a guard hook. Use before advising on, planning, or performing start, stop, use, rebuild, or deploy actions involving a local application stack, cluster, container or its loaded artifacts that other sessions may share, even when coordination is not mentioned; also for competing builds in a shared checkout, a guard deny, claims left by a crashed or interrupted session, or registering a new shared resource type. For plan-only or answer-only requests about these actions, load this skill without running ledger commands. Also use before restarting, recreating, or reconfiguring a shared always-on service other sessions rely on (containers, MCP gateways, browser bridges, NAS or network services). Read-only source inspection does not require coordination.
---

# Resource coordination

The ledger records who holds what on this host, so cooperating agent sessions can
share it. It never starts, stops or configures anything: you run the resource's
own tool while you hold the claim. Call `scripts/ledger.py` (standard-library
Python 3.9+; `--help` on each action lists its options). Never edit ledger files or
improvise locks.

It works unattended: decide from the ledger, and stop for the user only where
these rules say so.

## Safety rules

- Never stop or kill another session's resource to make room. Wait in FIFO order
  (`claim` with `--wait`) or ask its owner.
- A live session's claims are never taken, however long it has been idle.
- Take over only what no live session holds, after checking the resource.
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

A resource is a **key** `type:part/part`, such as `broker:orders`. A key covers
every longer one, and `type:` covers every instance. Any session registers a
**type**, and the guard then protects its commands. An `exclusive` **claim**, the
default, lets you change a resource; a `--shared` one lets you rely on it. Waiting
claims queue in one FIFO. **Instances** take places in a **pool** from `start` to
`stopped`.

## Steps

1. `inspect` lists types, pools, holders, waiters and messages. Use the host's one
   ledger; never use a different `--root` to get around a claim.
2. Use the existing type when one fits, and never register a second name for the
   same thing. Otherwise [register](references/types.md) it.
3. Claim everything you need in one request, and keep a waiting call running until
   it returns:

   ```sh
   python scripts/ledger.py claim broker:orders --for "upgrade it" --wait 300
   ```

   If the result has `check`, earlier work there stopped half way: look at the
   resource's real state first. Read its `messages` too.
4. For a build, a deploy or any other change that is one command, let the claim
   last exactly as long as the command:

   ```sh
   python scripts/ledger.py claim checkout:/repo stack:web --for "deploy" --slot builds -- ./deploy.sh
   ```

   `--slot` also takes a place in a pool. Never start something this way that must
   outlive the command.
5. For a type with a pool, `start` the key before the start command, and call
   `stopped` after the stop command.
6. `release` when you finish.

## Rules that always apply

- An exit code never proves something stopped. Check that it is gone before
  calling `stopped`.
- After a partial stop, start nothing else until it is resolved.
- Never rebuild files that a running process has loaded.
- To build from a checkout that other sessions edit, claim the checkout
  exclusively. Editors hold a claim on what they edit, so the builder waits for
  them, and new edits wait for the builder.
- Put no secrets in anything written to the ledger: every session reads it.
- When you find something running that the ledger does not know, claim it and
  `start --running` it, and ask the user before stopping it.

## Always-on services

Some services every session relies on, often without a claim: a gateway, a
database server, the network. Register them with `--shared`, and never stop
one to make room. Before changing one, take the exclusive claim, warn the other
sessions with `message` or your client's session messaging, and wait for
objections. Send an all-clear afterwards. Get the user's OK when the change
reaches people, such as a household network or remote users.

## When a request is refused

| Code | Do |
|---|---|
| `Held` | Wait with `--wait`, or ask the sessions in `blockers` |
| `Deadlock` | They wait for what you hold: release it, then claim everything together |
| `Unheld` | The pool is full of instances nobody holds: claim one, check it, and call `stopped` once it is gone |
| `Overlap`, `Registered` | The resource already has a type: use it |
| `Cancelled` | Your session released this wait: claim again if you still need it |
| `Busy` | Retry. Never delete the lock |
| `Failed` | The ledger is damaged or from another version: preserve it and ask the user |

## The guard

The guard hook checks shell commands and MCP tool calls against the registered types. A deny names
the calls to make and the current holders: follow them, or wait. Never get
around it with a script, an alias or another shell.

## References

| Read | When |
|---|---|
| [types.md](references/types.md) | Registering or changing a type, a pattern or a pool |
| [guard.md](references/guard.md) | A deny needs explaining, a pattern needs testing, or the hook needs setting up |

A domain skill, when there is one, says which keys each workflow claims and which
tools start and stop things. This is cooperation on one host, not a security
boundary or a scheduler.
