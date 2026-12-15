---
name: resource-coordination
description: Coordinate concurrent host-local sessions, shared checkouts, physical resource claims, wait-and-claim, runtime handoffs, FIFO requests, and ready/freeze barriers. Use before advising on, planning, or performing start, stop, use, rebuild, or deploy actions involving a local application stack or its loaded artifacts that may be shared with other sessions, even when coordination is not mentioned; also use for competing builds, mutations, or recovery of an interrupted owned operation. For plan-only or answer-only requests about these shared-runtime actions, load this skill without executing coordinator commands. Also use before restarting, recreating, or reconfiguring a shared always-on service other sessions rely on (containers, MCP gateways, browser bridges, NAS or network services). Read-only source inspection does not require coordination. Provides a cross-platform Python coordinator with pinned domain adapters.
---

# Resource coordination

Use `scripts/resource_room.py` (standard library, Python 3.9+, no PowerShell) with
JSON requests; never improvise filesystem locking or edit coordinator state. Adapters
use the same Python/JSON subprocess contract and define their own platform needs.

## Terms

- **Blocked**: stop, tell the user what and why, and wait. Never do it another way.
  Covers any missing, unregistered, undeclared or ambiguous capability, adapter,
  effect or owner, and any uncertainty.
- **Faulted**: `inspect` shows `recoveryRequired` or `bootMismatch`. Start nothing new;
  follow [recovery.md](references/recovery.md).
- **Unknown**: an adapter cannot prove what is running. Blocked until the user adopts
  or reconciles it.
- **The user** is the human. Never assert what only the user can, such as
  `resourcesReconciled`.

## Choose by the resource first

- A **registered target** (one instance at a time; the coordinator starts and stops
  it) uses **Turn** mode: a runtime use to test or reproduce against it, a prepared
  turn to rebuild or deploy it (steps 4-6).
- An **always-on service** the coordinator never starts (a gateway container, a
  browser bridge, a NAS or network service) uses **Guard** mode: an exclusive `key`
  claim around a change, a shared one while you rely on it. It uses steps 1-3, the
  release-before-`leave` rule in step 6, and step 7; read
  [guard-mode.md](references/guard-mode.md).
- **Files in a shared checkout** take `path` edit claims (step 3).

Never register an always-on service as a target: one root allows one active
target, so the coordinator would stop one service to start another.

## Plan-only requests

For plan-only or answer-only requests, load this guidance without executing
coordinator or lifecycle commands. Begin with a **Coordination safety** preface.
Copy the applicable safety sentences below verbatim, then add task-specific
steps. Keep the runtime and its owner explicit; do not shorten these conditions
to "it" or descriptor-only shorthand.

- **Always:** Never stop or kill another session's runtime to make room. Request
  FIFO runtime access instead.
- **Already-running runtime:** Use the same target and its exact registered
  descriptor (`id`, `fingerprint`, generation). Keep the activated use throughout
  testing and release it afterwards.

## Steps

1. Resolve **one shared absolute root**, default `~/.resource-rooms` (the CLI default).
   Pass it explicitly across tool calls and elevation; a different root does not coordinate
   with this one, so never use a separate root to bypass another session's
   reservations. Keep live state off repositories and synchronized/network storage.
2. `inspect`, then `join`; keep the returned session and room IDs. `join` records your
   harness session ID as `clientSession` so guards outside the coordinator recognize
   your access. A canonical execution room uses `join.roomKey`; a display `name` alone
   creates distinct rooms. A session does not end when the CLI process exits.
3. Declare actual physical resources, not room labels. Acquire edit claims before
   edits and release only your own claims. Path claims include their subtree.
   `wait-claim` is for manual claims (edit claims and Guard-mode key claims). It
   never substitutes for the runtime FIFO: do not use it to queue for a
   registered target's use, startup, or loaded-artifact rebuild/deploy. Use the
   runtime FIFO in steps 4-6 for those operations. If a manual claim is
   unavailable, `wait-claim` the same resources (bound it with `timeoutMs`; after a
   timeout keep the task and retry) instead of stopping and relying on someone to
   notify you. It is not FIFO: coordinate edit order explicitly when waiting editors
   need a guaranteed order. Store immutable workflow metadata with `record`, notes
   with `message`.
4. Offline candidate: cohort, `ready`, `freeze`, `run`, `thaw`. If runtime resources
   overlap, **first** queue a candidate-bound `request` and acquire its FIFO `prepare`
   turn without starting artifacts. Then ready/freeze, build/deploy, `supersede-target`
   the stopped descriptor if it changed, activate that turn, and verify under its use.
   Release the use, park, thaw, then `release-turn`. Keep the freeze through
   verification. Details: [candidate-turns.md](references/candidate-turns.md).
5. For runtime use, register trusted pinned adapters and resolved descriptors
   ([adapter-contract.md](references/adapter-contract.md)), `request`, then
   `activate` when first in FIFO. Request only when ready to run and actively
   polling; otherwise do not queue, or `cancel`: an idle request at the head of the
   FIFO blocks every session behind it. On Queue or Busy, retry the same request or
   `cancel` it; never invoke an adapter to bypass the queue. If the target is already
   running, use its exact descriptor (`id`, `fingerprint`, and generation);
   do not register a duplicate to bypass the queue. Never stop or displace
   another session's runtime to make room; request access, wait, or coordinate
   with its owner. Keep the returned use through the entire test/reproduction
   window; `release-use` when finished. Never hold manual or frozen claims while
   queueing runtime access. A prepared turn is the explicit versioned exception
   **after** FIFO acquisition, never permission to queue while frozen.
6. Use `run` for heavy mutations with an explicit local script, SHA256, and complete
   atomic resource declaration. Runtime mutations require zero shared users. The
   script runs synchronously, waits for its children, exits nonzero on failure, and
   never detaches work, returns credentials or launches a second runtime.
   Release your uses/claims/turns and cancel your pending request before `leave`.
   Retire rebuilt descriptors only through verified stopped `supersede-target`.
   A single `activate` or `park` makes every adapter call it needs (inventory, Stop,
   Start, re-inventory) with no core timeout. If your client time-limits foreground
   commands, run these calls in the background and keep the session until they
   return. An interrupted call leaves an operation, so the root is Faulted: the
   owner session recovers it through [recovery.md](references/recovery.md); never
   retry blindly.
7. On uncertainty you are Blocked. Read ownership and follow explicit recovery; never
   steal by age, delete locks/state, kill by process name, or start another target
   after an incomplete stop/start.

References:
[room-protocol.md](references/room-protocol.md) (action schemas, claims, FIFO
scheduling, `run`), [candidate-turns.md](references/candidate-turns.md) (barriers,
prepared turns), [adapter-contract.md](references/adapter-contract.md) (adapters,
descriptor supersession and rebind), [guard-mode.md](references/guard-mode.md)
(Guard keys, the per-machine registry, the `scripts/guard.py` hooks that check Guard
claims and Turn uses), [recovery.md](references/recovery.md) (ownership, inventory,
boot identity, adapter pins or state failures).

## Domain composition

Load the domain skill separately: it owns resource policy, target descriptors and
lifecycle adapters, and an adapter may live outside this skill. Verify capabilities
against the installed tool: a missing one is Blocked, and an in-flight source change
is not installed. The engine knows no product lifecycle commands or workflow policy:
profiles and consumers own descriptor resolution, candidate identity, declared effects
and domain-specific evidence. This is cooperative coordination, **not** an OS
security boundary, distributed scheduler, daemon, or automatic legacy-room migration.
