# Barriers

A barrier lets one session build or deploy from a checkout that other sessions
are editing. Every participant stops editing, the owner freezes the checkout,
builds and verifies, then thaws it. All participants join one room (the same
`roomKey`) first.

The requests are `cohort`, `ready`, `unready`, `freeze` and `thaw`
([actions](room-protocol.md#actions)). `candidate` labels what is being built,
such as a commit. `resources` are the scopes the build reads and writes, usually
the checkout's paths; the barrier treats them as exclusive.

## Cohort, ready, freeze

- While the room has no barrier, any member may call `cohort` with the room's
  current generation and becomes the barrier owner; of several calls with one
  generation, one wins. Only the owner may replace a barrier, while it is
  unfrozen. Members must already be in the room.
- `ready` promises not to edit inside the scopes until `unready` (before the
  freeze) or the thaw. A member keeps its own claims from this room that lie
  entirely inside the scopes, so split a claim that mixes inside and outside
  resources. Other claims overlapping the scopes block `ready`.
- An exclusive claim that overlaps the scopes, or a member's death, makes an
  unfrozen barrier dirty: `ready` fails `Generation` until the owner defines a new
  cohort.
- `freeze` needs every member ready, a clean barrier and no waiting request from
  the owner. It takes an exclusive `freeze` claim on the scopes and suspends the
  members' contained claims: no writes, `run`, `start`, `stopped` or release on
  the strength of them. Everyone else, shared readers included, waits.
- While frozen, the owner may still `claim` with `wait`.

## Thaw

- `thaw` drops the freeze claim, restores the suspended claims, removes the
  barrier and advances the room generation. `release` never releases a freeze
  claim.
- If the owner leaves while frozen, the barrier is thawed. If the owner dies, the
  freeze claim becomes `orphaned`; a live member that adopts it, with the dead
  owner's other claims that overlap it, becomes the owner and can thaw.
- A `run` still executing when its session leaves or dies keeps its own claim
  until the script ends, even if the barrier is thawed.

## A build in a shared checkout

1. All participants `join` with the same `roomKey`.
2. The owner `claim`s the stack it deploys to exclusively, with `wait`.
3. The owner calls `cohort`; each member calls `ready`; the owner calls `freeze`.
4. The owner calls `run` with the build-and-deploy script, `resources` naming the
   checkout scopes and the stack, and `pool` naming the slot pool for
   builds. The run claim sits alongside the owner's own claims, which never
   conflict with it.
5. The owner verifies against the stack under the same claim.
6. The owner calls `thaw`, then `release`s the stack's claim.

If `run` returns `partial`, its claim stays in `attention`. Keep the freeze, repair
what the note describes, `release` that claim with `resolved`, and thaw only once
the checkout and the stack are consistent.
