# Ledger protocol and CLI

## Invocation

```text
python scripts/resource_room.py --action inspect
python scripts/resource_room.py --action join --request-file ./join.json
python scripts/resource_room.py --action claim --request-json '{"sessionId": "...", "roomId": "...", "resources": [...]}'
```

- Options: `--root P`, `--registry P`, and the body as `--request-json J` or
  `--request-file F`. On Windows PowerShell 5.1 use `--request-file`.
- Root: `--root`, then `RESOURCE_LEDGER_ROOT`, then the registry's `root`, then
  `~/.resource-ledger`. A different root coordinates with nobody, so never use one
  to get around another session's claims.
- Each call prints one JSON envelope: `{"ok": true, "action": "...", "data": {...}}`
  or `{"ok": false, "code": "...", "message": "...", "data": {...}}`.
- The engine owns `state.json` and its lock under the root. Never edit the state,
  and never delete the lock to force progress; a busy lock clears when the holder
  finishes, so retry.

| Exit | Codes | Meaning |
|---|---|---|
| 0 | | Success |
| 2 | `Invalid`, `Path`, `Schema` | Malformed request, unusable path, or a root with another schema |
| 3 | `Conflict`, `Generation`, `Barrier`, `Timeout`, `Cancelled` | A live session holds an overlapping claim (and you did not wait), or the request contradicts current state; a generation or candidate is stale; a barrier is in the wrong state; a wait timed out; the request was cancelled |
| 4 | `Owner`, `Locked`, `Orphaned` | Not yours, a locked pool or a size above `max`, or an orphaned claim is in the way (`data.claimId`, `data.busy`) |
| 5 | `Host` | The root belongs to another host, or `join` came from an elevated process |
| 6 | `Busy`, `Capacity` | An earlier request is queued for it, a pool has no free place, the state lock is busy, or the claim is suspended by a freeze; `Capacity`: the pool is full while a running instance has no claims (`data.pool`, and `data.idle` lists their keys) |
| 7 | `Command`, `Listing` | The `run` script or a listing command failed to execute |

## Resources

A request declares resources as
`{"kind": "key" | "path", "identity": "...", "mode": "shared" | "exclusive"}`.

- Keys follow the registry's key rules: `type:part/part`, case-folded, and the bare
  `type:` covers every instance of the type. A key's `contains` list in the
  registry is claimed with it.
- A path is an absolute local path and covers its subtree, compared
  case-insensitively and at name boundaries (`C:\Work\A` does not overlap
  `C:\Work\AB`). Never declare the ledger root.
- Shared with shared is compatible; anything with an exclusive side conflicts.
  Claims are global across rooms.
- Change a resource under an exclusive claim; rely on it under a shared one.

## Actions

Every request carries `sessionId`, except `inspect` and `join`. IDs are opaque;
keep their exact casing.

| Action | Request | Result and rules |
|---|---|---|
| `inspect` | `detect?: true` | `{state, alive: {<sessionId>: bool}, pools: [{name, kind, size, used, free, over}], bootChanged}`. Plain `inspect` never writes; `detect` runs the listings, then merges them |
| `join` | `purpose`, `roomKey` (or `roomId`, or a new room's `name`), `clientSession?`, `client?` | `sessionId`, `roomId`, `roomGeneration`. `clientSession` is the client's own session ID, which the guard uses to find your claims; it defaults to `CLAUDE_CODE_SESSION_ID`, then `COPILOT_AGENT_SESSION_ID`. `client` is for front ends that know their client process. Refused from an elevated process |
| `leave` | none | Releases your held claims and your request; your `attention` claims become `orphaned`; a claim whose `run` script still runs is kept, `busy`; a barrier you froze is thawed. Always succeeds |
| `record` | `roomId`, `key`, `value: {}` | Immutable room metadata under a unique key; use a new key for a new fact |
| `message` | `roomId`, `text`, `data?` | Immutable note to the room. `roomId: null` is a host message every session sees |
| `claim` | `roomId`, `resources`, `purpose?`, `wait?` | `claimId` and the claim. All or none |
| `release` | `claimIds` and/or `requestIds` | Releases your claims or cancels your request. An `attention` claim also needs `resolved`, saying what you checked or repaired. Refuses a `freeze` claim (`thaw` it), a claim a freeze suspends, and a claim whose `run` script still runs (`Busy`) |
| `cohort` | `roomId`, `expectedGeneration`, `candidate`, `cohort: [sessionIds]`, `resources` | Defines a barrier over `resources` for the listed room members; the caller becomes its owner |
| `ready`, `unready` | `roomId`, `generation`, `candidate` | Cohort members only: promise, or withdraw the promise, to stop editing the barrier's resources |
| `freeze`, `thaw` | `roomId`, `generation`, `candidate` | Barrier owner only. `freeze` needs every member ready and takes an exclusive `freeze` claim on the resources; `thaw` drops it |
| `start` | `roomId`, `instance`, `wait?` | `{instance, converted}`. Records the instance running and takes a place in its type's pool, if the type has one. `instance` is a full key of a declared type. Needs your exclusive claim covering it, not suspended by a freeze. An unmanaged instance of that key is converted, not counted twice |
| `stopped` | `instance` | `{instance, wasRecorded}`. Records the instance stopped and frees its place. Needs every claim covering it to be yours, at least one of them exclusive and not suspended |
| `adopt` | `roomId`, plus `claimId`, or `instance` (with `unmanaged: true` for an unmanaged one) | `{claimId, adopted}` for a claim: an `orphaned` claim that is not `busy`, or an `attention` claim whose owner is dead, becomes yours; adopting a freeze claim makes you the barrier owner. The same dead session's abandoned claims that overlap it come with it (`also`), and it is refused while another session's claim overlaps them. An instance no live session's claim covers becomes managed by you, with a new exclusive claim on its key (`claimId`); its type's listing is refreshed first, and an instance that is gone is cleared (`cleared: true`) |
| `note` | `key`, `text` | Adds a note to a key; the last 20 per key are kept and shown by `inspect` |
| `set-policy` | `pool`, `size`, `reason` | Changes a pool size and writes a host message. Refused for a `locked` pool or above `max` |
| `run` | `roomId`, `scriptPath`, `sha256`, `parameters`, `resources`, `pool?`, `timeoutSeconds?` | `{outcome, note, exitCode, claimId, stdoutTail, stderrTail, recorded}`; see Run |

## Waiting and grants

`claim` and `start` accept `wait: {"timeoutMs": N, "pollMs": N}`. `timeoutMs`
defaults to 300000 (0 to 86400000); `pollMs` defaults to 250 (50 to 5000).

- Waiting requests form one FIFO ordered by arrival. A request is granted when no
  held claim overlaps it and no earlier request overlaps it. A `start` also needs
  a free place in the pool and no earlier request for that pool.
- Only the waiting call turns its request into a claim. If the waiting process
  dies, its request is cancelled, so a killed waiter never leaves a grant nobody
  knows about. Keep the call running; if your client limits foreground commands,
  run it in the background.
- Each poll re-reads the pool size, so a raise takes effect for waiters at once.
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
- Fail fast: an `orphaned` claim in the way fails `Orphaned` with its ID; a full
  instance pool where some running instance has no claims fails `Capacity` with
  `data.idle` (stop one, or raise the pool with `set-policy`), and one held by
  a dead session's claim fails `Orphaned`. A dead session's `attention` claim in
  the way fails `Orphaned` too.

## Instances

An instance is a running thing in a pool, named by its key. The ledger records it;
your domain's own tool starts and stops it.

1. `claim` the instance key exclusively.
2. `start` it in the ledger (with `wait` if the pool is full), then run the
   domain's start command. If that command fails, call `stopped`. The key names
   every part of a type declared in the registry.
3. To stop it, run the domain's stop command, then `stopped`, then `release`.

A running instance that a listing finds and no session started is `unmanaged`: it
is flagged and takes a pool place. `adopt` it with `unmanaged: true` to manage it.

## Liveness

- **Boot.** The ledger stamps the host's boot identity (Windows boot ID, Linux
  `boot_id`, macOS boot time on a best-effort basis), never clock arithmetic.
- **Client.** `join` records the nearest ancestor of the CLI process that matches
  the registry's `clients`, walking up from the CLI's parent at most 64 levels and
  stopping at an ancestor created after its child (PID reuse).
  `RESOURCE_LEDGER_CLIENT_PID`, or `client` in the request, overrides the walk.
  An entry with `cmdline` matches only when
  the process's command line can be read (Windows and Linux) and matches. With no
  match, it records the nearest ancestor that is not a shell or launcher
  (`sh`, `bash`, `pwsh`, `powershell`, `cmd`, `python`, `py`, `conhost`, `wsl`,
  `gsudo`).
- **Alive.** The recorded process still exists with the same start time. Access
  denied counts as alive.
- **Seen.** Every call updates the session's `seen`; `inspect` shows idle time.
  Idle time never makes a session dead.

## Sweep

Every write first sweeps:

1. **Dead sessions** (client process gone, or the boot changed for a session with
   no client): shared claims are released, requests cancelled, exclusive `held`
   claims become `orphaned`, `attention` claims stay `attention`, the session is
   marked left and removed from cohorts (an unfrozen barrier becomes dirty; a dead
   owner's freeze claim becomes `orphaned`). While the dead client still has
   running descendants (other than `VBCSCompiler`, `MSBuild` and `conhost`), its
   orphaned claims are `busy: true` and its shared claims are kept.
2. Requests whose waiting process is gone are cancelled.
3. `run` claims whose runner is gone become `attention`, noted "run interrupted".
4. Instances are cleared only by `stopped`, or by two listings at least one TTL
   apart that both miss them; never while a live session's claim covers them, and
   never within one TTL of their `start`.

A live session's claims are never touched.

## Run

`run` executes one Python script under a claim, for a heavy or risky change that
must finish or be noted.

- It creates one `kind: run` claim over `resources`, plus a place in the slot pool
  named by `pool`. Your own claims, a freeze claim included, never block it; a claim that
  another session's freeze suspends gives no access. Its runner is the CLI
  process, and while that runs the claim cannot be released or adopted and
  keeps its slot, even after `leave` or the client's death. With no resources and no `pool` it creates no claim
  (`claimId: null`).
- It copies the script to a private file, checks the SHA-256 again, and runs it
  with the engine's own Python in a kill-on-close job. `parameters` arrive on
  stdin as ASCII-escaped JSON. `timeoutSeconds` defaults to 3600.
- `run` does not wait: when a resource or the slot is taken, or an earlier request
  is queued for them, it fails at once.
- `scriptPath` is an absolute local `.py` file, with backslashes on Windows. `timeoutSeconds` is 1 to 86400.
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
- A failure or interruption affects only the claims the run created.
- The script runs synchronously, waits for its children, and never prints
  credentials. Any process it leaves behind is killed when the run ends, so never
  start a stack that must outlive it from inside `run`.
- If the CLI itself is killed, processes the script started can outlive it on
  Linux and macOS, and on macOS the script can too.

## Limits

The ledger is cooperative, not a security boundary: a session ID is a bearer
token, so never act with another session's ID. It coordinates one host; sessions
in WSL or on other machines use their own ledgers.
