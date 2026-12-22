# Recovery

Nothing in the ledger expires by age. A claim ends when its owner releases it,
when its owner leaves, or when its owner's client process dies. A live session's
claims are never taken, however long it has been idle; wait in the FIFO or ask
its owner.

## When a session dies

A session is dead when the client process recorded at `join` is gone, or, for a
session with no recorded client, when the host has rebooted. The next write to
the ledger sweeps it:

| What it had | Becomes |
|---|---|
| Shared claim | Released, unless the client's child processes still run |
| Exclusive `held` claim | `orphaned`; `busy: true` while the client's child processes still run |
| `attention` claim | Stays `attention` |
| Waiting request | Cancelled |
| Cohort membership | Removed; an unfrozen barrier becomes dirty |
| Its freeze claim | `orphaned`; whoever adopts it owns the barrier and can thaw it |
| `run` claim whose runner still runs | Kept, `busy`, with its slot, until the script ends |
| `run` claim whose runner died | `attention`, noted "run interrupted" |

Child processes are those the client started that outlive it, such as a server
or a build; compiler servers (`VBCSCompiler`, `MSBuild`) and `conhost` do not
count. They are recorded when the session is first found dead, so a later
process that reuses the client's process ID does not count.

Departed sessions and empty rooms that nothing refers to are forgotten after 7
days, along with those rooms' records and messages.

## Claim states

| State | Gives guard access | Next step |
|---|---|---|
| `held` | Yes, to its owner | The owner releases it when done |
| `orphaned` | No | Any live session may `adopt` it |
| `orphaned`, `busy: true` | No | Wait: the dead client's processes still run. Adopt once they exit; if they never do, ask the user |
| `attention` | Yes, to its owner | The owner repairs what the note describes; the owner then `release`s it with `resolved`. When the owner is dead, any live session may adopt it directly. It stays `attention`, with its note, under the new owner |

## Adopt

- **An orphaned claim.** A request that fails `Orphaned` names the claim. Read its
  purpose and notes with `inspect`, check the resource's real state with the
  domain's read-only tools, then `adopt {roomId, claimId}`. The claim is yours:
  finish or undo the dead session's work, or release it. A dead session's
  `attention` claim is adopted the same way and keeps its state and note, as
  does one its owner left behind: repair what the note describes, then `release`
  it with `resolved`.
- **An unmanaged instance.** A listing found it running and no session started
  it. `inspect` with `detect: true` shows it; `Capacity` lists idle ones in
  `data.idle`. `adopt {roomId, instance, unmanaged: true}` refreshes the type's
  listing first and clears the instance if it is gone; otherwise you get an
  exclusive claim on it. Without `unmanaged: true` it adopts a managed instance
  whose claim holder is gone. An unmanaged instance may be the user's own: ask
  before stopping it.
- The engine refuses to adopt a `busy` claim, or anything a live session's claim
  covers. A dead session's overlapping claims are adopted together.

## A full pool

`Capacity` means the pool is full and some running instance has no claims.
Either stop one of the `data.idle` instances (claim it exclusively, or adopt it
if unmanaged; run the domain's stop command; call `stopped`), or raise the pool
with `set-policy` and a reason other sessions can read. Without idle instances, a
full pool is a normal wait: `start` with `wait`. If a dead session's claim
covers one of the pool's instances, `start` fails `Orphaned` instead: adopt it.
The same error names a dead session's `attention` claim wherever it is in the way.

## After a reboot

`inspect` reports `bootChanged`. Every session from before the reboot is dead,
and the first write sweeps them as above. Then:

1. Adopt the orphaned claims you need, after checking each resource.
2. For a type with a listing, `inspect` with `detect: true`; instances that are
   gone clear after two listings one TTL apart, or at once through `adopt`.
3. For a type without a listing, claim the key exclusively, check the instance
   yourself, and call `stopped` if it is not running.

## A schema 2 root

A root written by schema 2 is refused with `Schema`; the message names the
schema 3 root. Nothing migrates: use the schema 3 root (default
`~/.resource-ledger`), take fresh claims there, and leave the old root for the
user to remove.

## Other faults

| Symptom | Next step |
|---|---|
| Busy state lock | Retry. Never delete the lock |
| `Host`, or missing or malformed state | Blocked: preserve the root and ask the user. Never edit or delete ledger files |
| `join` refused from an elevated process | Run the CLI unelevated; elevate only the domain command |
| A live session holds what you need | `claim` with `wait`, or ask its owner. Never stop its resource to make room |
| A `run` returned `partial` | Its exclusive resources stay in `attention` for you. Repair them, then `release` the claim with `resolved` |
