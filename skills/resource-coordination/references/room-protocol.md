# Room protocol and CLI

## Invocation

Select one root for every cooperating client, never one per task and never a parallel
root to bypass reservations: local storage off repositories and synchronized storage,
in a directory whose ACLs are limited to trusted participants. A shared cross-user root works only when every caller selects
it. Resolve paths before elevation.

```text
python .\scripts\resource_room.py --root C:\Coordination\ResourceRooms --action inspect
python .\scripts\resource_room.py --root C:\Coordination\ResourceRooms --action join --request-file .\join-request.json
```

`--request-json '<json>'` passes the body inline. Each call returns one UTF-8 JSON
envelope: `{"ok":true,"action":"join","data":{...}}` or
`{"ok":false,"code":"Conflict","message":"..."}`. Exit codes: **0** success;
**2** invalid input, path or platform; **3** conflict, queue, generation, barrier or
required-yield failure; **4** owner mismatch; **5** fault, inventory, pin, state or
reconciliation failure; **6** actively held lock or runtime users; **7** run-script
native failure. Adapter or script exceptions also exit nonzero: read the durable
operation for the original error and phase. A successful `request` means **queued**,
not usable.

The helper exclusively owns `state.json` (a checksummed atomic snapshot bound to host,
root and boot) and the persistent `state.lock` and `operation.lock`. Never edit the
snapshot or its checksum, and never delete a lock file to force progress. Missing,
malformed or incompatible state
is Blocked: preserve it and ask the user. Every client sharing a root must use this
implementation; never mix coordinator releases against one root.

## Actions

Bodies are JSON objects; `sessionId` is required except on `inspect` and a first
`join`. Returned IDs are opaque (keep exact casing). Target IDs are case-insensitive
opaque strings, never filenames; adapter names are ASCII letters, digits, dots,
underscores or hyphens (maximum 128). Numbers and booleans are JSON types, and arrays
stay arrays even when empty or singleton.

| Action | Request fields | Ownership and result |
|---|---|---|
| `inspect` | none | Full snapshot with `bootMismatch`, `recoveryRequired`; no lifecycle calls |
| `join` | first session: `client`, `purpose`; new room: `name`; existing room: `roomId`, or `roomKey` instead; optional existing `sessionId`; optional `clientSession` (the harness's own session ID, stored on a new session; defaults to `CLAUDE_CODE_SESSION_ID`, then `COPILOT_AGENT_SESSION_ID`; pass it only from a client that sets neither); `recoverBoot:true` only for an unowned idle root after reboot | Returns `sessionId`, `roomId`, `roomKey`, `roomGeneration`, `nextCohortOnly`. A recovery-only join also returns `recoveryOnly:true` and does not reconcile boot |
| `record` | `roomId`, `key`, `value:{}` | Member; immutable room-keyed metadata, no replacement even by its creator; returns record `id` |
| `message` | `roomId`, `text`, optional `data:{}` | Member; immutable note, allowed during freeze, fault and boot mismatch |
| `claim` | `roomId`, `resources` | Member; all or none; returns claim `id` |
| `wait-claim` | `roomId`, `resources`; optional `timeoutMs` (default 300000, maximum 86400000), `pollMs` (default 1000, range 10-5000) | Retries a manual claim on transient contention; returns `claim`, `attempts`, `waitedMilliseconds`; a timeout exits 3 with no claim |
| `release` | `claimId` | Owner only, manual claims only |
| `cohort` | `roomId`, `expectedGeneration`, `candidate`, `cohort:[sessionIds]`, `resources` | At an idle candidate boundary any member becomes captain; an existing unfrozen candidate stays captain-only |
| `ready`, `unready` | `roomId`, `generation`, `candidate`; current `turnId`, `turnGeneration` when prepared | Explicit cohort member only |
| `freeze`, `thaw` | `roomId`, `generation`, `candidate`; current `turnId`, `turnGeneration` when prepared | Barrier owner only; thaw needs a stopped prepared runtime |
| `register-adapter` | `name`, absolute `path`, `sha256` | Trusted explicit registration; returns the immutable registry entry |
| `register-target` | `target` descriptor | Any member; returns the immutable descriptor with `generation`; no lifecycle call |
| `supersede-target`, `rebind-adapter` | [adapter-contract.md](adapter-contract.md) | Stopped-only descriptor and pin changes |
| `request` | `roomId`, `targetId`, `fingerprint`, `descriptorGeneration`, `purpose`; optional `barrierGeneration`, `candidate` | Session owns no manual, freeze or turn claims or uses; one pending request per session; returns `id`, `sequence` |
| `prepare` | `requestId` | Candidate request owner at FIFO head with zero runtime users; inspects and stops, reserves candidate and target resources, never Starts; returns `turn`, `runtime` |
| `activate` | ordinary: `requestId`; prepared: `turnId`, `turnGeneration` | FIFO requester, or the exact prepared owner with the frozen candidate; inventory, then activate or reuse; returns `runtime`, `use` |
| `release-use` | `useId` | Use owner only; the runtime stays warm |
| `cancel` | `requestId` | Pending request owner only; cannot cancel an executing or faulted activation |
| `release-turn` | `turnId`, `turnGeneration` | Exact owner; stopped and unfrozen only |
| `park` | `runtimeGeneration`; current turn token when prepared | A successful current runtime participant with zero users; the prepared-turn owner only while reserved; fresh lease and verified stop |
| `run` | `roomId`, absolute `scriptPath`, `sha256`, `parameters:{}`, `effects`, `resources`; optional frozen `barrierGeneration`, `candidate`; current turn token when prepared | One heavy operation; see Run scripts |
| `leave` | none | Needs owned claims, uses, turns, requests, operations and cohorts finished; the last participant parks automatically |
| `recover` | `confirm:"RECONCILE"`, `mode`, expected operation or runtime identity, mode fields | Exact owning session only; `adopt` inspects the adopted target with `InspectAdopt` (an adapter that rejects it faults the recover); see [recovery.md](recovery.md) |

`resources` is an array of `{"kind":"path"|"key","identity":"...","mode":"shared"|"exclusive"}`.
Every descriptor and operation declares at least one actual physical resource, using
one kind consistently: identical identities declared with different kinds conflict
when either is exclusive. `target` has `id`, `fingerprint`, `adapter`, `resources`,
`config:{}`, `state:{}`; initial state is empty; `config` and adapter state are opaque
JSON, never command text or secrets.

## Rooms, records and wait-claim

For a canonical execution room pass the same opaque `roomKey` on every concurrent first
`join`, never an inspect-then-create check:

```json
{"client":"copilot","purpose":"shared execution","name":"display label","roomKey":"workflow:<resolved-target-id>"}
```

Keys are immutable, NFC-normalized, case-insensitive and stored uppercase. `name` is
needed only for a new room and never renames one; `roomId` and `roomKey` are mutually
exclusive; unkeyed joins create distinct rooms. Keyed joins never transfer existing
candidate ownership or recycle keys after departures. `room.owner` is the current
captain, initially the creator. A boot mismatch rejects `join` except `recoverBoot:true` on a
completely idle root ([recovery.md](recovery.md)).

`wait-claim` is for manual claims only (edit claims and Guard-mode key claims, see
[guard-mode.md](guard-mode.md)); runtime access always uses the FIFO. It retries only
transient contention and claims in the same transaction that sees the resource free; it
holds no lock while sleeping and leaves no watcher. A claim that commits survives even
if the client exits before the reply: inspect and release your own. Polling is not FIFO,
so edit order needs explicit coordination.

`record.key` is unique per room and immutable (use a new versioned key for a new fact);
`message.text` is nonempty, maximum 4096 characters. Keep secrets, large logs and
binaries out of both.

## Claims

Claims are global across rooms. Shared with shared is compatible; either exclusive
mode conflicts. A path denotes itself **and its descendants**, case-insensitive and
boundary-aware (`C:\Work\A` does not overlap `C:\Work\AB`). Keys are NFC
case-insensitive identities, and different kinds never overlap. Paths are absolute
local physical paths (no symbolic links, reparse points, hard links, network or
removable drives): declare narrow scopes, since the descendant scan is expensive, and
never alias a path, change mounts while a scope is held, or declare the coordinator's
own root.

A session's own overlapping exclusive claims still conflict: for an ordinary `run`,
release overlapping manual claims first. The exceptions are a frozen candidate
([candidate-turns.md](candidate-turns.md)) and an exclusive runtime mutation that has
drained all users.

## Runtime scheduling

One **active target** and one **heavy mutation** per root; no exclusion is claimed
against other roots, nonparticipants or unregistered resources. Requests are strictly
FIFO, including same-target ones: a head request matching the active descriptor shares
its runtime generation while other uses remain, and a queued different target stops
later same-target users jumping it. Switching waits for every current use; there is no
time slice and no daemon, so transitions progress only when called. Request only when
ready to run and actively polling; cancel and leave otherwise, because an idle request
at the head of the queue blocks every session.

Before any transition or reuse the core inspects every registered descriptor through
its pinned adapter; unknown or unexpected running inventory faults the operation. It
stops the old target, persists the result, inspects it and the full inventory, then
starts the next. Running targets keep their claims until stopped. Successful `run`
mutations advance the runtime generation. Releasing the last use leaves the target warm.

Runtime claims belong to the target (`owner:null`, `targetId`). `runtime.participants`
lists sessions that successfully used or adopted it: a participant may release and leave
while another remains, any remaining participant can `park` after all uses drain, the
last participant's `leave` parks first, and an unrelated member cannot park. A faulted
or interrupted operation still needs its exact recorded owner. A successful stopped
inspection sets `runtime.owned:false`, so a later manual restart cannot inherit
permission to Stop or reuse. A queued requester may switch once users drain.

## Run scripts

`run` executes an explicit caller-supplied Python `.py` script with a checked SHA256,
never command text recovered from a room. `parameters` goes to stdin as JSON; output
lines return as `data.output` and are not journaled. Declare every physical side effect:
it is not a sandbox and cannot infer omitted ones. The whole claim set is acquired
atomically or the call fails at once, leaving no claims or operation record. A session
with a pending runtime request cannot acquire claims.

- `effects:"offline"`: normal build, restore and artifact work; active-runtime claims
  are not exempt, so writes to loaded outputs block.
- `effects:"runtime"`: also `targetId`, `fingerprint`, `descriptorGeneration`,
  `runtimeGeneration`. The target must be active with no uses (the caller's included)
  and no queued runtime request; target resources are added exclusively and success
  advances the runtime generation. Inside a prepared turn the already-held slot runs
  ahead of later requests, which may queue, but the call still needs zero uses and the
  exact active descriptor and runtime generations.
- Add `barrierGeneration` and `candidate` for your own frozen room, and `turnId`,
  `turnGeneration` for a prepared turn ([candidate-turns.md](candidate-turns.md)).

Scripts run synchronously, wait for children, exit nonzero on failure, and never detach
work, return credentials or launch a second runtime. A failed or interrupted script is
not retried and keeps the operation and claims for explicit reconciliation: the engine
cannot prove script effects quiescent, so recovery needs the user's
`resourcesReconciled` attestation plus adapter inspection ([recovery.md](recovery.md)).
Prefer a domain wrapper with inspectable ownership.
