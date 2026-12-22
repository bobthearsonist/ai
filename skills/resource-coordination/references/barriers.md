# Barriers

A barrier lets one session build or deploy from a checkout that other sessions
are editing. Every participant stops editing, the owner freezes the checkout,
builds and verifies, then thaws it. All participants join one room (the same
`roomKey`) first.

## Requests

```text
cohort   {roomId, expectedGeneration, candidate, cohort: [sessionIds], resources}
ready    {roomId, generation, candidate}       each cohort member, with its own sessionId
unready  {roomId, generation, candidate}
freeze   {roomId, generation, candidate}       barrier owner
thaw     {roomId, generation, candidate}       barrier owner
```

`candidate` is a label for what is being built, such as a commit. `resources` are
the scopes the build reads and writes, usually the checkout's paths; the barrier
treats them as exclusive.

## Cohort

- While the room has no barrier, any member may call `cohort` with the room's
  current generation. It becomes the barrier owner, and the room generation
  advances. Of several calls with the same `expectedGeneration`, one wins; the
  others `inspect` and respect it.
- Once a barrier exists, only its owner may replace it, and only while it is
  unfrozen. Nobody takes over another session's barrier.
- Every cohort member must already be in the room. A session that joins later
  waits for the next cohort.

## Ready

- `ready` promises that the member will not edit inside the scopes until it calls
  `unready` (before the freeze) or the owner thaws.
- A member may keep its own claims from this room whose resources lie entirely
  inside the scopes; the freeze suspends them. Split a claim that mixes inside and
  outside resources. Other claims overlapping the scopes block `ready`.
- An exclusive claim that overlaps the scopes of an unfrozen barrier clears every
  `ready` and makes the barrier dirty; so does a member's death. A dirty barrier
  refuses `ready` with `Generation`, and the owner defines a new cohort.

## Freeze and thaw

- `freeze` needs every member ready, a clean barrier, and no waiting request from
  the owner. It takes an exclusive `freeze` claim on the scopes and suspends the
  members' contained claims: no writes, `run`, `start`, `stopped` or release on
  the strength of them until thaw. The owner's freeze claim still permits its own.
  Everyone else,
  shared readers of a frozen scope included, waits.
- `thaw` drops the freeze claim, restores the suspended claims, removes the
  barrier and advances the room generation. Members release their restored claims
  when they finish. `release` never releases a freeze claim; only `thaw` does.
- While frozen, the owner may still `claim` with `wait`: its own freeze claim does
  not count as a held exclusive claim for the deadlock rule.
- If the owner `leave`s while frozen, the barrier is thawed. If the owner dies
  while frozen, its freeze claim becomes `orphaned`; a live member that adopts it
  becomes the barrier owner and can thaw. The dead owner's other claims that
  overlap the freeze pass to it too.
- A `run` still executing when its session leaves or dies keeps its own claim
  until the script ends, even if the barrier is thawed.

## A build in a shared checkout

The owner holds three things at once: a claim on what the build changes outside
the checkout (such as the stack it deploys to), the freeze on the checkout, and a
slot for the build itself.

1. All participants `join` with the same `roomKey`.
2. The owner `claim`s the stack it deploys to exclusively, with `wait`.
3. The owner calls `cohort`; each member calls `ready`; the owner calls `freeze`.
4. The owner calls `run` with the build-and-deploy script, `resources` naming the
   checkout scopes and the stack, and `pool` naming the host's slot pool for
   builds. The run claim sits alongside the owner's own claims, which never
   conflict with it.
5. The owner verifies against the stack under the same claim.
6. The owner calls `thaw`, then `release`s the stack's claim.

If `run` returns `partial`, its claim stays in `attention`. Keep the freeze, repair
what the note describes, `release` that claim with `resolved`, and thaw only once
the checkout and the stack are consistent.
