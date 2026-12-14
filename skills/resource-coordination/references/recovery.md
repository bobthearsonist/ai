# Recovery and ownership

## First response

A root is Faulted while `inspect` shows `recoveryRequired` or `bootMismatch`: start
nothing new.

1. `inspect` the same absolute root. Preserve the fault, runtime claims, uses and the
   current operation's `id`, `generation`, `owner`, `phase`, results and error.
2. Resume **the recorded owning session ID**; release, cancellation and recovery never
   take over another session's ownership. If the ID is lost, recover it from inspection
   and ask the user; never invent a replacement.
3. Have every runtime-use owner release its own use. Release and cancel work across a
   boot mismatch; new work does not. Membership never expires by age.
4. Reconcile exact identities through the trusted adapter or the user. Never remove
   files, change timestamps or bypass pins to fake an empty slot.
5. Submit an explicit versioned recovery request; retry a pending activation only
   after recovery succeeds.

If every session departed before a reboot there is no live owner to resume. Only when
inspection shows no live sessions, claims, pending requests, operation, frozen barrier,
runtime target, ownership, participants, uses or prepared turn, `join` without
`sessionId`, `roomId` or `roomKey` to create a recovery-only session:

```json
{"client":"copilot","purpose":"reconcile idle root after reboot","name":"boot recovery","recoverBoot":true}
```

`recoveryOnly:true` does **not** clear the boot mismatch or authorize work. With that session ID, `recover`
with `confirm:"RECONCILE"`, `mode:"verify-stopped"` and the inspected
`runtimeGeneration`; it inspects every registered target and fails if any is running or
unknown. An idle ledger is not proof that native resources are stopped, and deleting
the root never bypasses a failed inventory.

`recoveryRequired` is true while any operation exists, even an executing one, and
`recover` cannot run (exit 6) while the original controller still executes. No
heartbeat, absent PID or old timestamp grants permission to recover.

## Exact recovery requests

For an existing operation every mode requires:

```json
{
  "sessionId":"<operation.owner>",
  "confirm":"RECONCILE",
  "operationId":"<operation.id>",
  "operationGeneration":12,
  "mode":"verify-stopped"
}
```

Without an operation (for example a boot mismatch) supply the current
`runtimeGeneration` instead, from a nondeparted successful runtime participant.
**Only the exact recorded owner** may recover an existing operation, and while a
prepared turn exists must also own that turn. Recovery associates the retained turn and
barrier even when `operation` is null; only that freeze and its suspended claims are
exempt.

| Mode | Required proof or behavior |
|---|---|
| `verify-stopped` | Read-only Inspect of **every active** registered target and any unresolved replacement must return stopped; content blockers are acceptable proof, never permission to Start |
| `stop-owned` | Explicitly authorizes scoped Stop only for established runtime- or operation-owned targets with nonempty identity state; merely requested or inspected targets are never owned; it can reconcile a returned partial-start identity while the target's ordinary status is still unknown, but never adopts inventory-only discoveries; all unowned or unknown other inventory blocks before any Stop; every target must inspect stopped afterwards |
| `adopt` | Also pass `targetId`, `fingerprint`, `descriptorGeneration`; exactly that target must inspect running and ready without blockers and all others stopped; its physical claims are obtained before adoption is recorded |
| `release-unstarted-run` | Same boot and exact owner and operation token. Only a faulted `run` whose first `Inspect` failed before any result, with no runtime, launch attempt or prepared reservation. It only archives the fault and releases its operation claim: no adapter call, no pin repair, nothing proved stopped, so a pending activation still needs fresh inventory |

`adopt` inspects the adopted target with `InspectAdopt` and every other target with
`Inspect`. Its result becomes target state only when the recovery succeeds; a faulted
recover, or the next recover of an operation whose process died, discards it. An adapter
that rejects `InspectAdopt` as an unknown action faults the recovery, grants no
ownership and leaves target state unchanged ([adapter-contract.md](adapter-contract.md)).

Recovery never invokes Start. Inventory modes persist every adapter result under a
**new** operation token and generation: after a failed recovery, which keeps ownership,
inspect again for the new ID and generation. `operation.ownedTargets` is authoritative
for an unfinished operation; `previousTarget` and `requestedTarget` are diagnostic
pointers, never permission to stop anything.

`launchAttempts` records Start intent, not ownership. Ownership comes only from a valid
Start result with owned runtime state, a completed activation or a **successful**
adoption; inventory-only discovery and failed adoption never grant it, and every stopped
inspection revokes it (`runtime.owned:false`). If the controller or adapter died before
returning owned identities, reconcile the exact resources outside the helper and
`verify-stopped`, or adopt a ready, verified target; never turn launch intent into a
force-stop.

For a failed or interrupted generic `run` not eligible for `release-unstarted-run`, also
supply `{"resourcesReconciled":true}`, only after the script's exact child processes and
every declared physical effect have been checked and quiesced and the user has
confirmed it; never because the PID is gone or time elapsed, and scoped to named
resources, never "kill all" cleanup.

For a prepared candidate, recovery keeps `runtime.turn`, the frozen barrier and the
suspended claims. A failed Start can retry through that turn; a successful adoption
consumes its one activation, so finish with `release-use`, `park`, `thaw`,
`release-turn`. A failed `prepare` keeps its operation claims and pending request, not a
turn: recover, then retry or cancel it. A failed supersession or expansion keeps
`operation.pendingDescriptor` and any union claim, and must prove stopped before
anything completes.

Successful recovery preserves sessions, claims, turns, barriers, records and pending
requests; removes only the reservations it reconciled; advances the runtime generation;
reconciles boot identity; and grants **no** use. Owners then cancel or retry their
requests and turns, or thaw the recovered barrier with its turn token, parking an
adopted prepared runtime first. Adoption never lets a target jump the queue.

## Fault cases

| Symptom | Safe next action |
|---|---|
| Failed or partial Stop | Keep the slot occupied and Faulted; repair the exact owned shutdown, then `stop-owned` or `verify-stopped`; never start another target |
| Partial Start | Reconcile only that attempt's persisted identities; retain data; no automatic rollback to the previous target |
| Unknown or unexpected running target | Explicit adoption with a matching descriptor, or ask the user to stop it from their own terminal, then stopped proof |
| Adapter changed on disk | Restore the exact pinned script to reconcile its runtime; new code needs a new registered name and path after safe parking (`rebind-adapter` with `oldAdapters` for several unusable pins) |
| Long-held use or manual claim | Ask or resume that owner to release; no timeout, force release or session GC |
| Changed descriptor, config or composition | Park and reconcile, then `supersede-target` the stopped generation; `confirm: "EXPAND_STOPPED"` may only add tuples |
| Owned runtime not ready, or content drift | Reject reuse and Start; an authorized park can still Stop established identities |
| Prepared turn holder gone | Resume its exact owner; recover any operation, park if needed, thaw, `release-turn`; never expire the turn |
| Malformed or missing snapshot, wrong root or host, incompatible schema | Blocked: preserve the evidence and ask the user; restoring the root needs a reviewed procedure run by the user, never JSON editing by agents |
| Orphan `.pending` snapshot | Non-authoritative: never promote it over the committed state merely because it is newer |
| Busy state lock | Retry; if an operation is hung, inspect its controller and resources and never delete the lock |

There is deliberately no `force`, `expire`, `clear-all`, live registry replacement or
delete-owner action; only stopped `supersede-target` replaces a generation.

## Limits

Only cooperating clients on the same root are covered; registration does not discover
every process on the host, and a PID alone never establishes identity.

Never migrate a live legacy room automatically. Quiesce all legacy participants and
their runtime resources, get the user's explicit approval, select the shared root,
register and inspect complete descriptors, and start new memberships. Keep the old state
as evidence until the user approves cleanup, and never mix legacy and coordinator
writers while claiming exclusivity.
