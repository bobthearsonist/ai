# Ledger protocol and CLI

## Invocation

```text
python scripts/resource_room.py --action inspect
python scripts/resource_room.py --action join --request-file ./join.json
python scripts/resource_room.py --action claim --request-json '{"sessionId": "...", "roomId": "...", "resources": [...]}'
```

- Options: `--root P`, `--registry P` (the [host file](types.md#the-host-file)), and the body as `--request-json J` or
  `--request-file F`. On Windows PowerShell 5.1 use `--request-file`.
- Root: `--root`, then `RESOURCE_LEDGER_ROOT`, then the host file's `root`, then
  `~/.resource-ledger`. A different root coordinates with nobody, so never use one
  to get around another session's claims.
- Each call prints one JSON envelope: `{"ok": true, "action": "...", "data": {...}}`
  or `{"ok": false, "code": "...", "message": "...", "data": {...}}`.
- Never delete the state lock; a busy one clears when its holder finishes.

| Exit | Codes | Meaning |
|---|---|---|
| 0 | | Success |
| 2 | `Invalid`, `Path`, `Schema`, `Unregistered`, `UnknownPool` | Malformed request or definition, unusable path, a root with another schema, a key of an unregistered type (`data.types`), or an unknown pool (`data.pools`) |
| 3 | `Conflict`, `Generation`, `Barrier`, `Timeout`, `Cancelled` | A live session holds an overlapping claim (and you did not wait), or the request contradicts current state; a generation or candidate is stale; a barrier is in the wrong state; a wait timed out; the request was cancelled. `Registered`: the type or alias name is taken. `Overlap`: another type owns the same command words. `Registered`, `Overlap` and a type's `Conflict` carry it in `data.type` |
| 4 | `Owner`, `Locked`, `Orphaned` | Not yours, a locked pool or a size above `max`, or an orphaned claim is in the way (`data.claimId`, `data.busy`) |
| 5 | `Host`, `State`, `Unexpected` | The root belongs to another host, the ledger is damaged or belongs to another root, or `join` came from an elevated process. `Unexpected`: check the types of the values you sent |
| 6 | `Busy`, `Capacity` | An earlier request is queued for it, a pool has no free place, the state lock is busy, or the claim is suspended by a freeze; `Capacity`: the pool is full while a running instance has no claims (`data.pool`, and `data.idle` lists their keys) |
| 7 | `Command` | The `run` script failed to start |

## Resources

A request declares resources as
`{"kind": "key" | "path", "identity": "...", "mode": "shared" | "exclusive"}`.
A `key` belongs to a [registered type](types.md#keys). A `path` is an absolute
local path, never the ledger root, and covers its subtree, compared
case-insensitively at name boundaries. Links in the path itself are followed; links inside
the subtree are not, so claim what they point to as well. Shared with shared is compatible; anything
with an exclusive side conflicts, across all rooms.

## Actions

Every request carries `sessionId`, except `inspect` and `join`. IDs are opaque;
keep their exact casing.

| Action | Request | Result and rules |
|---|---|---|
| `inspect` | none | `{state, alive: {<sessionId>: bool}, pools: [{name, kind, size, max, locked, used, free, over}], bootChanged, types, warnings}`. Never writes. Each of `types` is a definition with its `generation` and `aliases` |
| `join` | `purpose`, `roomKey` (or `roomId`, or a new room's `name`), `clientSession?`, `client?` | `sessionId`, `roomId`, `roomGeneration`, `types`, `warnings`. `clientSession` is the client's own session ID, which the guard uses to find your claims; it defaults to `CLAUDE_CODE_SESSION_ID`, then `COPILOT_AGENT_SESSION_ID`. `client` is for front ends that know their client process. Refused from an elevated process |
| `leave` | none | Releases your held claims and your request; your `attention` claims become `orphaned`; a claim whose `run` script still runs is kept, `busy`; a barrier you froze is thawed. Always succeeds |
| `record`, `message` | `roomId`, then `key`, `value: {}`; or `text`, `data?` | Immutable room metadata under a unique key, or a note to the room (`roomId: null`: every session sees it) |
| `claim` | `roomId`, `resources`, `purpose?`, `wait?` | `claimId` and the claim. All or none |
| `register` | `definition`, `expectedGeneration?`, `reason?`, `distinctFrom?`, `newPool?` | `{type, changed}`; see [Types](types.md) |
| `unregister` | `type`, `reason`, `into?` | `{removed, into, dropped}` |
| `report` | `type`, `running: [<key>]` | `{unmanaged, absent, cleared}`: every running instance of the type, as full keys; see [`listing` and `report`](types.md#listing-and-report) |
| `release` | `claimIds` and/or `requestIds` | Releases your claims or cancels your request. An `attention` claim also needs `resolved`, saying what you checked or repaired. Refuses a `freeze` claim (`thaw` it), a claim a freeze suspends, and a claim whose `run` script still runs (`Busy`) |
| `cohort` | `roomId`, `expectedGeneration`, `candidate`, `cohort: [sessionIds]`, `resources` | Defines a barrier over `resources` for the listed room members; the caller becomes its owner |
| `ready`, `unready` | `roomId`, `generation`, `candidate` | Cohort members only: promise, or withdraw the promise, to stop editing the barrier's resources |
| `freeze`, `thaw` | `roomId`, `generation`, `candidate` | Barrier owner only. `freeze` needs every member ready and takes an exclusive `freeze` claim on the resources; `thaw` drops it |
| `start` | `roomId`, `instance`, `wait?` | `{instance, converted}`. Records the instance running and takes a place in its type's pool, if the type has one. `instance` is a full key of a registered type. Needs your exclusive claim covering it, not suspended by a freeze. An unmanaged instance of that key is converted, not counted twice |
| `stopped` | `instance` | `{instance, wasRecorded}`. Records the instance stopped and frees its place. Needs every claim covering it to be yours, at least one of them exclusive and not suspended |
| `adopt` | `roomId`, plus `claimId`, or `instance` (with `unmanaged: true` for an unmanaged one) | `{claimId, adopted}` for a claim: an `orphaned` claim that is not `busy`, or an `attention` claim whose owner is dead, becomes yours; adopting a freeze claim makes you the barrier owner. The same dead session's abandoned claims that overlap it come with it (`also`), and it is refused while another session's claim overlaps them. A recorded instance that no live session's claim covers becomes managed by you, with a new exclusive claim on its key (`claimId`, `instance`). The ledger does not check that it is running |
| `note` | `key`, `text` | Adds a note to a key; the last 20 per key are kept and shown by `inspect` |
| `set-policy` | `pool`, `size`, `reason` | Changes a pool size and writes a host message. Refused (`Locked`) for a locked pool or above `max` |
| `run` | `roomId`, `scriptPath`, `sha256`, `parameters`, `resources`, `pool?`, `newPool?`, `timeoutSeconds?` | `{outcome, note, exitCode, claimId, stdoutTail, stderrTail, recorded}`; see Run |

## Waiting and grants

`claim` and `start` accept `wait: {"timeoutMs": N, "pollMs": N}`. `timeoutMs`
defaults to 300000 (0 to 86400000); `pollMs` defaults to 250 (50 to 5000).

- Waiting requests form one FIFO. A request is granted when no held claim and no
  earlier request overlaps it; a `start` also needs a free place in the pool and
  no earlier request for that pool. A raised pool size applies to waiters at once.
- Only the waiting call turns its request into a claim. If the waiting process
  dies, its request is cancelled, so a killed waiter never leaves a grant nobody
  knows about. Keep the call running; if your client limits foreground commands,
  run it in the background.
- On timeout the request is cancelled and the call fails `Timeout`. Keep the task
  and retry, or tell the user who holds the resource (`inspect`).
- A `claim` without `wait` behind an overlapping earlier request fails `Busy`;
  nobody jumps the queue.
- One request per session. `claim` with `wait` is refused (`Conflict`) while you
  hold an exclusive claim, because it could deadlock; your own freeze claim is the
  exception. It is also refused while an earlier request waits for a claim you
  hold: of two shared holders, the first may wait to upgrade and the second is
  refused. Claim everything you need in one request.
- A busy state lock does not cost a waiting request its place; the wait goes on
  until its deadline.
- An `orphaned` claim, or a dead session's `attention` claim, in the way fails
  `Orphaned` at once; see [recovery](recovery.md), also for a full pool.

## Liveness

- **Client.** `join` records the nearest ancestor of the CLI process that matches
  the host file's `clients`, or else the nearest one that is not a shell or
  launcher. `RESOURCE_LEDGER_CLIENT_PID`, or `client` in the request, overrides
  that.
- **Alive.** The recorded process still exists with the same start time, since the
  same boot. Access denied counts as alive. Idle time never makes a session dead.

## Sweep

Every write first settles what dead sessions and dead waiters left; see
[recovery](recovery.md#when-a-session-dies). A live session's claims are never
touched, and instances are cleared only by `stopped` and `report`.

## Run

`run` executes one Python script under a claim, for a heavy or risky change that
must finish or be noted.

- It creates one `kind: run` claim over `resources`, plus a place in the slot pool
  named by `pool`; `newPool: true` creates an unknown one with size 1. Your own claims, a freeze claim included, never block it; a claim that
  another session's freeze suspends gives no access. Its runner is the CLI
  process, and while that runs the claim cannot be released or adopted and
  keeps its slot, even after `leave` or the client's death. With no resources and no `pool` it creates no claim
  (`claimId: null`).
- `scriptPath` is an absolute local `.py` file. A
  private copy, checked against `sha256`, runs with the engine's own Python.
  `parameters` arrive on stdin as JSON. `timeoutSeconds` is 1 to 86400 (default
  3600).
- `run` does not wait: when a resource or the slot is taken, or an earlier request
  is queued for them, it fails at once.
- The script reports its outcome on its last stdout line that starts with
  `RESOURCE_LEDGER_OUTCOME `, followed by JSON
  `{"outcome": "no-effect" | "applied" | "partial", "note": "..."}`. Without that
  line, exit 0 means `applied` and anything else `partial`; a timeout is `partial`.
- `applied` and `no-effect` release the run claim and its place, and record the
  note.
- `partial` keeps the run claim's exclusive resources in `attention`, and the call
  still returns `ok: true` with the outcome in `data`. The
  owner clears it with `release` and `resolved`. Repair what the note
  describes before anything else touches those resources.
- Recording the outcome retries a busy state lock for minutes. If it still cannot
  be written the result has `recorded: false` and `recordError`; once the CLI
  exits the claim becomes `attention`.
- The script runs synchronously, waits for its children, and never prints
  credentials. Any process it leaves behind is killed when the run ends, so never
  start a stack that must outlive it from inside `run`.
- If the CLI itself is killed, processes the script started can outlive it on
  Linux and macOS, and on macOS the script can too.

## Limits

A session ID is a bearer token, so never act with another session's. Sessions in
WSL or on other machines use their own ledgers.
