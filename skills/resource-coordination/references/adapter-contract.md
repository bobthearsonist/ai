# Adapter contract and descriptors

## Registering an adapter

Register a trusted absolute local Python `.py` adapter with a caller-supplied SHA256.
It runs under the coordinator's interpreter and ships independently of it:

```json
{"sessionId":"<own-session>","name":"local","path":"C:\\TrustedAdapters\\local_adapter.py","sha256":"<64-hex-digits>"}
```

Names cannot be overwritten, even by their registrant. The pin is checked on
registration, descriptor registration and **every invocation**; a changed pin blocks
and never silently replaces code. Deliver a changed adapter under a new name and path
after the prior runtime is safely parked. The registry selects the path: no target or
record can supply another command. Before an upgrade that changes adapter language or
fingerprints, park every runtime with the old release and move all participating
clients together. A non-Python registration from an older release stays readable
evidence but blocks lifecycle work; never rewrite its pins, descriptors or state, and
reconcile its inventory explicitly before using a new root.

## Invocation

An adapter reads one UTF-8 JSON object on standard input and writes exactly one UTF-8
JSON result to standard output (set the Python streams to UTF-8 explicitly). The
request is `{"action":"Inspect","target":{...}}` with the adapter-facing descriptor;
the internal descriptor generation is not passed:

```json
{"id":"local-target-v1","fingerprint":"resolved-composition-fingerprint","adapter":"local",
 "resources":[{"kind":"key","identity":"listener:localhost:45001","mode":"exclusive"}],
 "config":{},"state":{}}
```

`config` is domain-owned structured configuration, never command text. `state` is empty
at registration, then holds the **last persisted adapter result state**: exact process
identities (PID plus creation time and image or root), container IDs and other
non-secret ownership evidence.

The core calls **Inspect**, **Start**, **Stop**, and **InspectAdopt** during explicit
adoption. **Resolve**, which produces a descriptor, is domain-owned and never called by
the coordinator.

**InspectRebind** opts an adapter into pin recovery: the request is exactly
`{"action":"InspectRebind","originalTarget":{...},"target":{...}}`. It validates the old
fingerprint and original physical scope, rejects changes other than the reviewed pin or
dependency transition, and independently inventories that scope as stopped with no
blockers or unresolved ownership. It is read-only and never starts, stops, adopts or
edits the old pin; a failed inspection leaves the ledger unchanged.

**InspectAdopt** serves `recover mode:"adopt"`: the Inspect envelope with
`"action":"InspectAdopt"`, sent only for the target being adopted (every other target
gets plain Inspect). It is read-only and never Starts or Stops. Only InspectAdopt may
return state that records an externally started scope as owned, and only for a scope the
adapter can verify completely; plain Inspect never records ownership it was not given,
and reports an external start as `running` without it, or as `unknown`, which the core
blocks for a target it is not adopting. The core holds a running or unknown result as an
operation candidate, writes it to the target's state only when the recover succeeds, and
drops it when that recover completes, faults or is later reconciled; a stopped result is
recorded like Inspect. Once adopted, later Inspect and Stop calls receive that state, so
Inspect must recognise the scope from it and Stop must act on exactly that scope. An
adapter that rejects InspectAdopt as an unimplemented action faults the recover and
grants no ownership, with no fallback to plain Inspect; an older adapter that answers
every action as Inspect keeps the previous behaviour, adoption trusting its plain
Inspect result.

The result is one JSON object, with nothing else on standard output:

```json
{"status":"stopped","ready":false,"state":{},"blockers":[]}
```

Exit nonzero on a hard error: the coordinator persists the operation fault and requires
explicit recovery. Make the last standard-error line a one-line reason that is safe to
show the user, with no credentials, connection strings or raw native output; the
coordinator appends it, truncated, to the fault message.

## Required behavior

- Reject any action you do not implement with a nonzero exit; never answer an unknown
  action as Inspect. The core relies on that rejection when it adds actions.
- **Inspect** and **InspectAdopt** are read-only and inventory the real world, not
  recorded health. Detect unowned live resources, unknown identities, unexpected
  listeners and overlapping deployment ownership. Report `unknown` or blockers rather
  than inferring stopped from an absent record.
- **Start** acts only on the resolved target. Wait for readiness or return an explicit
  partial or unknown result. If anything launched before a failure, return `unknown`
  **with its identities**: the core cannot persist identities it never received. Name
  only resources that attempt owns, not foreign ones found by preflight, and never
  present a blocked preflight's unowned observations as a partial launch.
- **Stop** identity-checks and stops only resources attributable to this target and
  attempt. Preserve persistent data, volumes, repositories and shared infrastructure.
  Never kill by name or use blanket cleanup.
- State keeps identities that still need reconciliation: a later Inspect must not
  discard live partial-start identities, even when readiness or content drifts, so
  established cleanup stays possible.
- Unknown live ownership is not permission to stop it: report it in `blockers` until the
  user explicitly adopts or reconciles it.
- Check capabilities read-only. An absent tool or capability is Blocked: never install,
  elevate, configure or invoke a broad fallback.

Every Start and Stop result is persisted before further action, and the core **always
calls Inspect afterwards, including after thrown mutations**. A failing mutation still
faults even if the next inspection looks healthy, and recovery is explicit. A failed
Stop never leads to Start of a different target.

### Identity versus readiness

A content hash mismatch alone is not unknown process identity.

| Result | Core behavior |
|---|---|
| `running`, `ready:true`, no blockers | Eligible for established reuse or explicit adoption |
| `running`, `ready:false`, optional blockers | Identity established but unsuitable for use or Start: reject reuse; scoped Stop only with prior launch or adoption ownership |
| `stopped`, `ready:false`, optional content blockers | Quiescence proved: accept for cleanup, offline rebuild and supersession; blockers still forbid Start |
| `unknown` | Identity or inventory ambiguity: blocks normal mutation regardless of recorded ownership |
| Unexpected `running` | Blocks normal mutation; inspection alone never establishes ownership |

The engine inventories **all active registered descriptors** before activation or
reuse, after stop and after start, but cannot see a target no registered adapter can
see: register a complete relevant inventory, and have adapters detect unregistered
conflicts in their domain. An incomplete inventory is not evidence of machine-wide
exclusivity.

## Descriptor lifecycle

Each descriptor generation and fingerprint is immutable. A `request` must match both
the fingerprint and the `generation` returned by registration or supersession.
Resource identities and modes stay exactly covered, except for the stopped expansion
below. Changed composition, including repeated generations of the same target ID, uses
`supersede-target` after verified parking (or inside a stopped prepared turn).

### Supersession

`supersede-target` takes the old `targetId`, `fingerprint` and `descriptorGeneration`
plus a complete replacement `target` with empty `state` (and the turn token when
prepared). The same target ID is supported for repeated rebuilds, and so is a distinct
unused ID. A changed adapter needs a new pinned registry name and path; restore the old
pin first if its stopped proof is needed.

It requires no active runtime or uses, no outstanding request referencing the old
generation, and exclusive old physical resources. Outside a prepared turn any queue
takes priority; inside an unactivated frozen turn the owner may refresh only that turn's
descriptor. Replacement resources must be the exact canonical identity and mode set; a
different physical topology needs a separately reviewed inventory-registration
workflow, not this action.

The old descriptor, every other active one and the replacement must each inspect as
stopped (content blockers are acceptable for that proof but still forbid Start).
Retirement and registration commit **together**, the old generation lands in
`history[].retired`, and there is no standalone retire. A failed replacement inspection
keeps the old descriptor and `operation.pendingDescriptor` for recovery.

### Additive expansion

A stopped descriptor with an incomplete resource set is widened by `supersede-target`
with `confirm: "EXPAND_STOPPED"`; any other `confirm` value is invalid, and without it
exact scope equality applies. Expansion requires all of:

- the new `targetId` equals the old one;
- every existing `(kind, identity, mode)` tuple is retained unchanged, with no
  omission, identity rebind or mode change;
- at least one tuple is added;
- no prepared turn, queued work, runtime users, outstanding request or other operation.

The union of old and new resources is claimed exclusively before any inspection, so
manual claims, frozen-turn conflicts and queued ownership block it. No Start or Stop is
issued. On success the old generation moves to history as `descriptor-expansion` with
`addedResources`. On failure the old descriptor, `operation.pendingDescriptor` and the
union claim remain until recovery proves the pending inventory stopped.

### Rebind from an unusable adapter pin

Use `rebind-adapter` only when the old pins cannot prove quiescence. Register a reviewed
replacement under a distinct name without altering the old files or registrations. The
request has `protocolVersion: 1`, `confirm: "REBIND_STOPPED"`, exactly one of
`oldAdapter` (one exact registered `name` and `sha256`) or `oldAdapters` (a nonempty
array of distinct exact registrations, compared case-insensitively), `newAdapter` (the
exact registered `name` and `sha256`, differing from every old name) and `targets`.
Each `targets` entry has the old `targetId`, `fingerprint` and `descriptorGeneration`
plus a complete replacement `target` with empty `state`, the same ID and the exact
canonical resource list in the same order. Every target owned by a selected old pin
appears exactly once, each selected pin owns at least one target, and no unselected
target appears; any other mapping fails before an adapter call. The replacement must
implement `InspectRebind`.

It requires the same boot, no unfinished operation, runtime, use or turn, no claims
overlapping the migrated resources and no queue entries for migrated targets. The
replacement pin inspects each migrated target against its original descriptor without
loading any old pin, every other target passes normal `Inspect` on its own pin, and all
results must be stopped and unblocked; any failure or coordinator revision change aborts
before commit. Success advances every migrated generation in one commit, archives each
old descriptor, writes one `adapter-rebind` history record per target with its actual
old registration, and leaves unrelated requests and claims unchanged. It cannot stop an
unmanaged runtime or change topology.

## Trust boundary

Session IDs are ownership tokens against accidental cross-session interference, not
secrets or authorization against hostile users. Trusted ACLs and a shared root are
prerequisites. Hash checks detect changed scripts, but a local administrator or an
adapter's mutable imported dependencies can bypass the protocol: pin and deliver those
through the domain's own procedure. Keep credentials, connection strings, dashboard
tokens, environment dumps and secret-bearing command lines out of descriptors, state,
blockers and output.
