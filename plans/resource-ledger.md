# Resource ledger (schema 3)

Turn `skills/resource-coordination` back into a ledger that cooperating agent
sessions consult. The engine records claims, queues, instance pools and notes;
it never starts, stops, configures or attributes a resource. Domain skills
describe their resources as registry data, and agents run each domain's own
tool while holding a claim. This goal absorbs the former guard-cutover goal: a
domain plugin moves onto the shared guard by shipping a registry fragment.

A domain plugin in another repository moves onto this release as its own goal. It
cannot finish before this one.

## Decisions

| # | Decision |
|---|---|
| D1 | Pools count instances or slots, never bytes. Sessions judge what an instance costs their host and agree pool sizes together |
| D2 | Any session may change a pool size with a recorded reason; the engine writes a host message. A pool `locked` in the host registry cannot be changed by agents; `max` caps raises |
| D3 | Detection stays, per instance: a type may declare a read-only listing command. Unclaimed running instances are flagged and take a pool place |
| D4 | `run` stays as a thin helper. A failure or interruption affects only the claims it created |
| D5 | One generic guard (`scripts/guard.py`), driven by registry data, with no resource names in its code. `ask` becomes `deny` for unattended calls |
| D6 | Per host. WSL and other hosts are out of scope; cross-host coordination comes later by agent-to-agent messaging |
| D7 | A fresh root, `~/.resource-ledger`, schema 3. The engine refuses a schema 2 root with a message naming the new root; nothing migrates. The cutover is a hard switch, not a shadow comparison |
| D8 | Dead sessions: shared claims released, exclusive claims `orphaned` and adoptable by any live session, except while the dead client's child processes still run. A live session's claims are never touched |
| D9 | CLI now; the engine is an importable `Ledger` class so an MCP front end can wrap it later |
| D10 | Deferred from v1: type `aliases`, waiting inside `run`, macOS liveness beyond best effort, Copilot subagent scoping |

## Work split

| Slice | Owns | Depends on |
|---|---|---|
| Lead | `scripts/ledger_keys.py` and `tests/test_keys.py` (written first), plugin manifest, commits | none |
| E engine | `scripts/resource_room.py`, `scripts/resource_room_operations.py`, `tests/test_resource_room.py` | `ledger_keys.py`; registry passed as the normalised dict below |
| G guard | `scripts/ledger_registry.py` (new), `scripts/guard.py`, `hooks/*`, `tests/test_guard.py`, `tests/test_registry.py` | `ledger_keys.py`; canned ledger states until E lands |
| D docs | `SKILL.md`, `references/*.md`, `docs/plugins.md`, `tests/README.md` | this plan |
| I integration | `tests/test_integration.py`, `tests/support/*` | E and G |

Implementers do not commit, push or touch `~/.resource-rooms`, `~/.resource-ledger`
or any real registry. Every test uses temporary directories.

## Interfaces

### Keys (`ledger_keys.py`)

- An identity is `type:` followed by parts joined by `/`; the bare `type:` is the
  type root. Part values are case-folded and percent-encode `%`, `/` and control
  characters; empty parts are invalid. A part declared `kind: path` is first made
  absolute and normalised (`os.path.normcase(os.path.abspath(...))`).
- `overlaps(a, b)`: same type, and one part list is a prefix of the other (the
  root has zero parts). `covers(held, wanted)`: `held`'s part list is a prefix of
  `wanted`'s. Keys never overlap `path:` resources; `path` resources keep the
  engine's subtree and link rules.
- `render(type_def, parts) -> str`, `parse(identity) -> (type, [parts])`,
  `canonical(identity) -> str`.
- The registry's v1 `contains` lists stay: a claim on a resource also claims the
  keys it contains (transitively), in the engine and the guard alike.

### Host registry, version 2 (`ledger_registry.py`)

Default path `~/.config/agents-local/resource-coordination/registry.json`
(`RESOURCE_COORDINATION_REGISTRY` overrides). Version 1 files still load (no
types or pools); a version 1 file with Turn-mode rules (`holder`, `route`,
`target`, `registered`) is a validation error that names the migration.

```json
{
  "version": 2,
  "root": "~/.resource-ledger",
  "guard": "acme-resources",
  "interactive": true,
  "clients": [{"exe": "claude.exe"}, {"exe": "copilot.exe"}, {"exe": "node.exe", "cmdline": "copilot"}],
  "listingTtlSeconds": 60,
  "pools": [
    {"name": "local-stack", "kind": "instance", "size": 1, "max": 4, "locked": false},
    {"name": "heavy-build", "kind": "slot", "size": 1}
  ],
  "types": [
    {
      "type": "k3d-cluster",
      "owner": "stack-tools",
      "parts": [{"name": "name", "about": "Cluster name as k3d cluster list prints it"}],
      "pool": "local-stack",
      "listing": {
        "command": ["k3d", "cluster", "list", "-o", "json"],
        "format": "json-array",
        "parts": {"name": "name"},
        "running": "serversRunning",
        "timeoutSeconds": 20
      }
    }
  ],
  "include": ["..."],
  "ignore": ["..."],
  "resources": ["...rules, below..."]
}
```

`load(path=None) -> dict` returns, after merging fragments:

```text
{root, guard, interactive, clients: [{exe (casefolded), cmdline (regex or None)}],
 listingTtlSeconds, pools: {name: {kind, size, max, locked, source}},
 types: {name: {type, owner, parts: [{name, kind}], pool, listing, source}},
 resources, ignore, errors: [str]}
```

- Fragments may carry `types`, `pools`, `resources` and `ignore`. A fragment's
  rule prefix is its file stem. A type defined identically twice is deduplicated;
  a different second definition is skipped and reported in `errors`, and the rest
  of that fragment still loads. The host registry's pool settings win over a
  fragment's.
- `listing.format`: `json-array`, `json-lines` or `lines`. `listing.parts` maps
  key parts to output fields (`lines` gives the whole line to the single part).
  `running` names a field whose truthy or nonzero value means running; absent
  means every listed instance runs. `timeoutSeconds` 1 to 60, default 20.
  `command[0]` is resolved to an absolute path through `PATH` (never the working
  directory). Listings come only from types in the host registry or in fragments
  it includes.
- `guard` names the plugin whose guard enforces; another installed copy of the
  guard exits silently. Absent means any copy enforces.

### Ledger, schema 3

`state.json` keeps today's lock file, atomic replace and host stamping. The guard
reads the snapshot without the lock (opened with delete sharing on Windows, then
checksum-verified).

```text
schema: 3, engine (version string), root, host, boot, revision, sequence
sessions:  {id, purpose, clientSession, client: {pid, started, exe} | null,
            joined, seen, left}
rooms:     {id, key, name, owner, members, barrier, created}   (no turn fields)
claims:    {id, owner, roomId, kind: claim | freeze | run, resources: [{kind, identity, mode}],
            purpose, created, state: held | orphaned | attention, busy: bool,
            runner: {pid, started} | null, note, suspendedBy}
requests:  {id, owner, roomId, sequence, resources, pool: {name, instance} | null,
            waiter: {pid, started}, created, deadline}
instances: {key, type, pool, state: running, source: managed | unmanaged,
            startedBy, startedAt, absentSince}
pools:     {name: {size, by, reason, generation, at}}      (ledger overrides only)
notes:     {key: [{by, at, text}]}                          (last 20 per key)
listings:  {type: {at, ok, error, seen: [{key, running}]}}
records, messages (roomId may be null for host messages), events, history (bounded)
```

### Liveness

- **Boot.** Windows: `KUSER_SHARED_DATA.BootId` (0x7FFE02C4); Linux
  `/proc/sys/kernel/random/boot_id`; macOS `kern.boottime`. Never wall-clock maths.
- **Client.** `join` records the nearest ancestor of the CLI process that matches
  `clients` (exe name, and `cmdline` regex when given), walking from the CLI's
  parent, at most 64 levels, stopping at an ancestor created after its child (PID
  reuse). `RESOURCE_LEDGER_CLIENT_PID`, or `client` in the `join` request (for
  front ends), overrides the walk. No match: the nearest ancestor that is not a
  shell or launcher (`sh`, `bash`, `pwsh`, `powershell`, `cmd`, `python`, `py`,
  `conhost`, `wsl`, `gsudo`). `join` from an elevated process is refused.
- **Alive.** Windows: Toolhelp32 snapshot for parent and exe; `OpenProcess(0x1000)`
  plus `GetProcessTimes` on the PID, compared as integer FILETIME ticks, plus
  `GetExitCodeProcess == 259`. Error 87 or a mismatch means dead; access denied
  means alive. Linux: `/proc/<pid>/stat` start time; state `Z` is dead.
- **Seen.** Every call by a session updates `seen`; `inspect` shows idle time.

### Sweep (first step of every write)

1. Dead sessions (client gone, or boot changed for a `null` client): shared
   claims released, requests cancelled, exclusive `held` claims become
   `orphaned`, `attention` claims stay `attention`, session marked left, cohort
   memberships removed (an unfrozen barrier becomes dirty; a dead owner's freeze
   claim becomes `orphaned`). While the dead client has surviving descendants
   (created after it; excluding `VBCSCompiler`, `MSBuild`, `conhost`), its
   orphaned claims carry `busy: true` and its shared claims are kept.
2. Requests whose `waiter` is gone are cancelled.
3. `run` claims whose `runner` is gone become `attention` with note "run interrupted".
4. Instances are cleared only by `stopped`, or by two listings at least one TTL
   apart that both miss them, and never while a live session's claim covers them
   or within one TTL of `startedAt`.

### Waiting and grants

- One `requests` list ordered by `sequence`. A request is granted when no held
  claim overlaps it and no earlier request overlaps it; a pool request also needs
  a free place and no earlier request for that pool. Only the waiter's own call
  turns its request into a claim, so a killed waiter never leaves an unknown grant.
- A `claim` without `wait` behind an overlapping earlier request fails `Busy`.
  One request per session. `claim` with `wait` is refused while the session holds
  exclusive claims (deadlock), except for its own freeze claim.
- `wait: {timeoutMs, pollMs}`; `pollMs` default 250 (50 to 5000). Each poll
  re-reads pool size. Timeout cancels the request and returns `Timeout`.
- An orphaned claim in the way fails fast with `Orphaned` and its ID. A full
  instance pool where some running instance has no claims fails fast with
  `Capacity` and `data.idle` (stop one, or raise the pool).

### Actions (18)

| Action | Request (beyond `sessionId`) | Result |
|---|---|---|
| `inspect` | `detect?: true` | `{state, alive: {sid: bool}, pools: [{name, kind, size, used, free, over}], bootChanged}`; plain `inspect` never writes; `detect` runs listings then merges |
| `join` | `purpose, roomKey? or name?, clientSession?, client?` | session and room IDs |
| `leave` | | releases held claims and requests; `attention` claims become `orphaned`; always succeeds |
| `record`, `message` | as schema 2; `message` with `roomId: null` is a host message | |
| `claim` | `roomId, resources, purpose?, wait?` | claim ID |
| `release` | `claimIds?` or `requestIds?` | never releases `freeze` or `attention` claims |
| `cohort`, `ready`, `unready`, `freeze`, `thaw` | as schema 2 | |
| `start` | `roomId, instance, wait?` | needs an exclusive claim covering the instance; takes a place in the type's instance pool; an unmanaged instance of that key is converted, not counted twice |
| `stopped` | `instance` | needs the only claim covering the instance, exclusive |
| `adopt` | `roomId` plus `claimId`, or `instance` and `unmanaged: true` | orphaned claims (not `busy`) pass to the caller; an instance is adoptable when no live session's claim covers it; refreshes that type's listing first and clears what is gone |
| `note` | `key, text` | |
| `set-policy` | `pool, size, reason` | `Locked`, or above `max`, refused; writes a host message |
| `run` | `roomId, scriptPath, sha256, parameters, resources, pool?, timeoutSeconds?` | `{outcome, note, exitCode, claimId, stdoutTail, stderrTail}` |

`run`: creates one `kind: run` claim over `resources` not already covered by the
caller's own claims (its freeze claim included), plus a `slot` pool place when
`pool` is given, with `runner` set to the CLI process. It copies the script to a
private file, rechecks the SHA-256, runs it with `sys.executable` in a
kill-on-close job, parameters on stdin, `timeoutSeconds` default 3600. The
outcome is the last stdout line starting `RESOURCE_LEDGER_OUTCOME `, followed by
JSON `{"outcome": "no-effect"|"applied"|"partial", "note": "..."}`; without it,
exit 0 is `applied` and anything else `partial`; a timeout is `partial`.
`applied` and `no-effect` release the run claim and its place and write the note;
`partial` keeps the run claim's exclusive resources in `attention`. A `partial`
run returns `ok: true` with the outcome in `data`.

Removed actions are rejected as unknown: `register-adapter`, `register-target`,
`supersede-target`, `rebind-adapter`, `request`, `prepare`, `activate`,
`release-use`, `release-turn`, `cancel`, `park`, `recover`, `wait-claim`.

### CLI and library

- `resource_room.py --action A [--root P] [--registry P] (--request-json J | --request-file F)`.
  The file keeps its name: the guard exempts calls to it.
- Root: `--root`, then `RESOURCE_LEDGER_ROOT`, then the registry's `root`, then
  `~/.resource-ledger`.
- Output `{"ok", "action", "data"}` or `{"ok": false, "code", "message", "data"?}`.
  Exit codes: 2 `Invalid` `Path` `Schema`; 3 `Conflict` `Generation` `Barrier`
  `Timeout` `Cancelled`; 4 `Owner` `Locked` `Orphaned`; 5 `Host`; 6 `Busy`
  `Capacity`; 7 `Command` `Listing`.
- `Ledger(root, registry, *, processes, listing_runner, clock, sleep, boot, caller).call(action, request)`
  returns data or raises `RoomError`; the CLI wraps it; unit tests use it with fakes.
- Listings and process enumeration run outside the state lock; their results
  merge in a short transaction with a revision check. Listing commands run in a
  kill-on-close job with threaded reads and a hard deadline. A failing listing is
  recorded and never fails `claim` or `start`.

### Guard rules

Modes: `claim` (an exclusive `held` or `attention` claim covering every key the
command names), `use` (any such claim), `ask`, `deny`. An `orphaned` claim is not
access. A rule's `instance` condition derives keys from the command:

```json
{"id": "cluster-lifecycle", "mode": "claim", "all": ["\\bk3d\\s+cluster\\s+(?:start|stop|delete|edit)\\b"],
 "instance": {"type": "k3d-cluster", "args_after": "\\bcluster\\s+(?:start|stop|delete|edit)\\b",
              "default": {"name": "k3s-default"}, "opaque": "\\s(?:-a|--all)\\b",
              "otherwise": "ask", "started": true}}
```

- Name sources, in order: `flags` (`{"name": ["-e", "--environment"]}`),
  `capture` (regex with named groups equal to part names; `capture_all`),
  `args_after`, `cwd` (regex over the working directory), `default`. `map`
  rewrites values (`{"name": {"main": "default"}}`), `strip` removes a prefix,
  `fixed` supplies parts, `subkey` appends a part.
- Every key the command names must be covered. A name the command does not spell
  (an `opaque` match, `$`, `*`) needs a claim on the type root; otherwise
  `otherwise` applies (`ask` by default).
- `started: true` also requires the instance to be recorded running (`start`
  called), so lifecycle commands respect the pool.
- Command words are normalised before matching: path, quotes, `&` and
  `.exe`/`.cmd`/`.ps1` stripped; `N>file` parsed as a redirection. On Windows,
  matching runs under a deadline in a worker thread.
- Unattended: `ask` becomes `deny` when the registry says `interactive: false`,
  `RESOURCE_LEDGER_INTERACTIVE=0` is set, the payload's `permission_mode` is
  `bypassPermissions` or `dontAsk`, or the payload is Copilot-shaped.
- `session-end` runs `leave` for each of the client session's ledger sessions.
- The retry allowance stays for rules without `instance`; it never applies to
  `instance` rules.
- Kept: fragments, shadow mode, splitting, heredoc folding, fail-open, Copilot
  payloads, `check`, `validate`, `status`, `report` (status and deny text rewritten
  for schema 3).
- `hooks/run-guard.sh` finds `guard.py` beside it, at `../scripts/guard.py`, or at
  `../skills/resource-coordination/scripts/guard.py`, and exits 0 when none exists.

## Steps

Done: plans, keys, the engine, guard and docs slices, integration tests, and two
review rounds with their fixes. The code and `references/` are now the authority
where they are more specific than Interfaces above. Remaining:

1. **Release.** The plugin manifest has no version (every commit is one); add the
   release note to `docs/plugins.md` (schema 3, fresh root, v1 Turn rules refused).
   Push, open the PR; merge only on the owner's word.
2. **Finish.** Once the domain plugin runs on this release, move the durable facts
   above into the references and delete this plan.

## Open

- [ ] Copilot subagent scoping by `agent_id` (deferred, D10)
- [ ] Whether `run` accepts scripts other than Python
