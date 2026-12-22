# Recovery

Nothing in the ledger expires by age. A claim ends when its owner releases it or
leaves, or when its owner's client process dies.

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

Child processes are those the client started that outlive it, such as a server or
a build, recorded when the session is first found dead. `VBCSCompiler`,
`MSBuild` and `conhost` do not count.

Departed sessions and empty rooms that nothing refers to are forgotten after 7
days, along with those rooms' records and messages.

`held` and `attention` claims give their owner guard access; `orphaned` ones give
nobody any. Wait for a `busy` claim's processes to exit; if they never do, ask
the user. An `attention` claim's owner repairs what its note describes, then
`release`s it with `resolved`.

## Adopt

- **An orphaned claim.** A request that fails `Orphaned` names it. Read its
  purpose and notes with `inspect`, check the resource's real state with the
  tool's read-only commands, then `adopt {roomId, claimId}`, and finish or undo
  the dead session's work. A dead session's `attention` claim is adopted the same
  way and keeps its state and note.
- **An instance.** `inspect` shows the recorded ones, and `Capacity` lists those
  without a claim in `data.idle`. Adopting does not check that the instance runs,
  so look first; if it is gone, `claim` its key, call `stopped` and `release`.
  Otherwise `adopt {roomId, instance}` gives you an exclusive claim on it, with
  `unmanaged: true` when no session started it. An unmanaged instance may be the
  user's own: ask before stopping it.
- The engine refuses to adopt a `busy` claim, or anything a live session's claim
  covers. A dead session's overlapping claims are adopted together.

## A full pool

`Capacity` means some running instance in a full pool has no claim. Take one of
`data.idle`: claim it, shut it down with its own tool, check that it is gone and
call `stopped`. Or `set-policy` a larger size. With none idle, `start` with `wait`.

## After a reboot

`inspect` reports `bootChanged`. Every session from before the reboot is dead,
and the first write sweeps them as above. Recorded instances stay. Then:

1. For each type with instances, run its `listing` and send `report`; instances
   that are gone clear after two reports 60 seconds apart.
2. Adopt the orphaned claims you need, after checking each resource.

## A wrong guard word

When a deny names a resource the command does not touch,
[change the type's words](types.md#change-a-definition); any session may.

## Other faults

| Symptom | Next step |
|---|---|
| Busy state lock | Retry. Never delete the lock |
| `Schema` | The message names the schema 3 root. Use it and take fresh claims; nothing migrates, and the user removes the old root |
| `Host`, or missing or malformed state | Blocked: preserve the root and ask the user. Never edit or delete ledger files |
| `join` refused from an elevated process | Run the CLI unelevated; elevate only the resource's own command |
| `Unregistered` | Use a registered type, or [register](types.md) one |
| `run` returned `partial` | Repair what its note describes, then `release` the claim with `resolved` |
