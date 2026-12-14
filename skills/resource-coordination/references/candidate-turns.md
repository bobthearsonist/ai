# Candidate barriers and prepared turns

## Barriers

`cohort` snapshots a participant list, candidate identity and scopes. While
`room.barrier` is null, any current member may submit `cohort` with the exact
`expectedGeneration` to become `room.owner` (captain), create the candidate and
advance the generation. This is the only captain handoff: no unfinished or faulted
operation and no same-room prepared turn may exist, and an existing candidate, turn or
operation is never transferred. Once a candidate exists only its captain may replace it
while unfrozen; another member cannot take over, even an unready candidate. Finish or
thaw it and release its turn first. Concurrent boundary requests with the same expected
generation admit one candidate: the loser inspects and respects it instead of
overriding.

Every member acknowledges the current generation and candidate with `ready`, which
promises an edit pause until `unready` (before freeze) or `thaw` (after); late joiners
wait for the next cohort (`nextCohortOnly`). An exclusive claim touching a candidate
clears all readiness and marks it dirty: define a new cohort generation after
finishing edits. A participant may keep manual claims owned by the cohort, from this
room, with every resource entirely inside the candidate scopes. Split a claim that
mixes inside and outside scopes; broader parents are not waived. Runtime claims, other
rooms' claims and nonparticipants' claims still conflict.

`freeze` (barrier owner only, once all are ready) records the eligible claim IDs in
`barrier.participantClaimIds`, sets each claim's `suspendedBy` to that freeze, and
takes the exclusive candidate reservation. Suspension means no participant writes or
claim release, not lost ownership. Only the owner's declared combined `run` and
prepared runtime transitions may use those scopes. Late joiners cannot change the
cohort or reach the reservation, and shared reads of a frozen scope wait too;
unrelated scopes stay available. An interrupted build keeps the freeze and suspended
claims until owned recovery succeeds. `thaw` then restores the claims and removes only
the freeze reservation; a frozen operation must complete or reconcile first. Owners
release their restored claims when they finish.

## Prepared turns

Use a prepared turn when frozen source or output scopes overlap runtime resources.
Never freeze then queue (deadlock), start an old artifact to obtain a slot, thaw
between build and verification, or omit a physical resource to avoid the overlap.

1. Finish edits, define the exact clean cohort and candidate, and release the
   requesting owner's manual claims. Other members may keep contained claims but must
   finish editing before `ready`. `request` with `barrierGeneration` and `candidate`,
   holding no manual, freeze, use or turn while waiting.
2. At the FIFO head, `prepare`. It takes a heavy-operation lease, needs zero runtime
   uses, exclusively reserves the union of candidate and target scopes, inventories
   and stops the old target, and commits a durable turn. It never starts anything, so
   stopped content blockers or missing build artifacts do not prevent it; an unknown or
   unexpected running identity still blocks.
3. `ready` and `freeze` under the turn. Only this room, generation and candidate are
   exempt; no other candidate or runtime may use the reservation.
4. `run` offline build and deploy under the freeze and the turn token, declaring all
   effects; scopes must lie wholly inside the reserved union. Resolve the descriptor
   after the build and `supersede-target` if it changed
   ([adapter-contract.md](adapter-contract.md)).
5. `activate` with the turn token: it uses the registered generation, requires the
   exact freeze and grants one verification use. Keep that use and the freeze through
   verification. Other requests may queue behind the turn but cannot activate.
6. `release-use`, `park`, `thaw`, then `release-turn`. Park before restoring write
   claims. Use the latest turn generation after supersession.

Request shapes, in order. `token` is `turnId` plus `turnGeneration`; `frozen` is
`roomId`, `generation`, `candidate` plus the token.

```text
request  {roomId, targetId, fingerprint, descriptorGeneration, purpose, barrierGeneration, candidate}
prepare  {requestId}                  -> turn {id, generation}
ready    {frozen}                     each cohort member, with its own sessionId
freeze   {frozen}
run      {roomId, scriptPath, sha256, parameters, effects:"offline", resources, barrierGeneration, candidate, token}
supersede-target {targetId, fingerprint, descriptorGeneration, target, token}
                                      only if the rebuild changed the descriptor; the result carries the new turn generation
activate {token}                      -> use {id}; verify while holding it
release-use {useId}
park     {token, runtimeGeneration}
thaw     {frozen}
release-turn {token}
```

A `turn` has `id`, `generation`, `owner`, `roomId`, `barrierGeneration`, `candidate`,
`targetId`, `fingerprint`, `descriptorGeneration`, exclusive `resources`, `claimId` and
`activated`. `prepare` consumes the FIFO request and returns generation 1;
supersession increments the generation atomically and stale tokens fail. One completed
activation is allowed per turn, and a successful adoption during recovery consumes it.
The candidate cannot be redefined until the turn is released. No timeout expires a
turn.

Cancel a queued request with `cancel`, and an acquired but unfrozen, stopped turn with
`release-turn`; a frozen turn must thaw first. Failed or crashed work retains the
operation, turn, freeze and suspended claims until exact-owner recovery, which
preserves the turn and freeze for retry or cancellation. Prepared turns serialize heavy
mutations as well as runtime access; unrelated unclaimed work and nonoverlapping manual
claims stay possible.
