# Resource ledger: register resources in the ledger

`skills/resource-coordination` lets agent sessions on one machine share resources
through claims, queues and pools (schema 3, on the default branch). Resource
types, pools and guard rules still come from JSON files, so managing something new
means changing a file. Move them into the ledger: an agent registers a small blob
with one call, and every session sees it.

A domain plugin in another repository adopts this release as its own goal and
cannot finish before this one.

## Core requirements

The README opens with these, and every review checks against them.

1. Sessions on one machine never trample each other's live work.
2. Any resource can be managed by registering it. No skill, plugin, code or file changes.
3. Every session finds the same resource under the same name.
4. Each kind of resource has a limit on how many run at once, which sessions can agree to change.
5. Compatible work shares; conflicting work waits in one fair queue.
6. A dead session never blocks the machine, and a live one is never taken over.
7. It works unattended, with no prompts for a person.
8. A guard catches sessions that forget, and a mistake in it can't lock anyone out.
9. It only coordinates: agents run their own tools, on one machine.

## Decisions

| # | Decision |
|---|---|
| R1 | Types live in the ledger state, for the whole root rather than per room, and outlive the session that registered them |
| R2 | A registration is inert data. No regular expressions, no `deny` or `ask` rules, and the ledger never runs a registered command |
| R3 | `claim` and `start` on an unregistered type are refused with the list of registered types. `path` resources need no registration |
| R4 | Guarded command words identify a resource: two types may not own overlapping words unless the registrar says why they differ |
| R5 | Guard words can always be changed, because that is the way out of a bad rule. Parts, pool and removal are refused while the type is in use |
| R6 | The guard reads the ledger snapshot directly, without the lock or a second process. No ledger, or an unreadable one, means allow |
| R7 | The host file is optional and holds only what a person fixes: root, guard owner, clients, shadow, and locked or capped pools |
| R8 | This replaces the file mechanism. Schema stays 3 with no migration: version 0.5.0 (`d2459dd`), already installed on real hosts, and this one can share a root, because each keeps the fields the other needs. A 0.5.0 session does not see aliases or parts, so it can still write a second key for one resource. Keys in use when a type is first registered are adopted. A host file left over from 0.5.0 is a normal case |

## Interface

- Definition: `type` and `about` are required. Optional: `parts`
  (`[{"name", "kind"?: "text"|"path", "about"?}]`, default one text part, `name`),
  `pool`, `guard`, `starts` (lists of patterns), `listing` (text shown to agents), `shared`
  (default false; true means one always-on instance that everybody uses, which takes no
  `pool` or `starts` and makes a deny ask for a warning to the other sessions).
  At most 4 KB. `ledger_types.Type(raw)` validates it for the engine and the guard.

  ```json
  {"type": "k3s", "about": "Local k3d Kubernetes clusters", "pool": "local-stack",
   "guard": ["k3d cluster stop|delete <name=k3s-default>"],
   "starts": ["k3d cluster start <name=k3s-default>"],
   "listing": "k3d cluster list -o json"}
  ```

- Patterns are literal words: `a|b` for alternatives, `<part>`, `<part=default>`,
  `--flag|-f <part>`, a literal prefix such as `k3d-<name>`, and `<_>` for a word or
  flag value that names nothing. A flag without a part must be present. The last
  positional part takes every further word. A path part resolves against the working
  directory, so `<apphost=.>` works. A pattern needs a program and one more word.
- A guarded command needs an exclusive claim on the key it names, or on the type
  root when the name can't be read (`$X`, `--all`, xargs, no part in the pattern).
  `starts`, which names every part or none, also needs the instance recorded with `start`; that check is skipped when
  the name can't be read.
- Overlap compares positional words after expanding alternatives, flags aside. If
  two types still match one command, both claims are needed.

| Action | Request | Result and refusals |
|---|---|---|
| `register` | `definition`, `expectedGeneration?`, `reason?`, `distinctFrom?: {"<type>": "<why>"}`, `newPool?: true` | `{type, changed}`. Identical: success, `changed: false`. Different without a generation, or an alias's name: `Registered`. Stale generation: `Generation`. A change needs `reason` and posts a host message. Shared words: `Overlap`. Pool not known: `UnknownPool`, unless `newPool` creates it with size 1. Parts or pool changed in use: `Conflict` |
| `unregister` | `type`, `reason`, `into?` | `{removed, into, dropped}`. In use: `Conflict`. `dropped` lists patterns of the old type that `into` lacks. `into` needs the same part kinds; it keeps the old name as an alias, moves notes, and re-points older aliases. Naming an alias removes the alias |
| `report` | `type`, `running: [<key>]` | `{unmanaged, absent, cleared}`. Flags instances nobody started; clears one that two reports at least 60 s apart both miss, never while a live session's claim covers it or within 60 s of its `start` |
| `run` | adds `newPool?: true` | Creates the named slot pool with size 1 |
| `join`, `inspect` | | Also return `types` (each definition with `generation` and `aliases`) and `warnings` |

- `Registered`, `Overlap` and `Conflict` carry the existing entry in `data.type`;
  `Unregistered` (a key of an unknown type, in any request) carries `data.types`;
  `UnknownPool` carries `data.pools`. `Registered` and `Overlap` exit 3, the other
  two exit 2.
- A key has at most the declared parts; a slash inside a name is written `%2F`.
- In use means a claim in any state, a queued request, a barrier or a recorded
  instance has a key of the type. Keys are resolved (alias, folder spelling) inside
  the transaction that uses them.
- State: `types: {name: {definition, generation, by, at, reason, distinctFrom}}`,
  `aliases: {old: name}`, `pools: {name: {kind, size, ...}}`. `listings`
  stays as an empty map, which 0.5.0 requires. A snapshot without `types` or `aliases` reads as having none.
- Host file (`ledger_registry.load`): `root`, `log`, `guard`, `clients`, `shadow`,
  and `pools` (`name`, `kind?`, `size?`, `max?`, `locked?`). Any other key is
  ignored, with one warning that names them all.
- The guard reads `state.json` directly and considers shell tools only.
  Coordinator calls are exempt before any rule is considered.
- One bad stored definition is skipped with a warning, never disables the rest, and
  can be registered over.

## Removed

`include`, `registry.d`, fragments and their merging, version 1 files, `types`,
`resources` and `ignore` in the host file, regex rules with their probe and
deadline code, `contains`, `ambient`, and the guard's `inspect` subprocess.

## Steps

1. Lead: settle the interface; write the shared command matcher and its tests.
2. Workers, in parallel: engine; guard; skill and references.
3. Integration tests. One proves requirement 2: two sessions coordinate, and are
   guarded, on a made-up resource with no file changed. Others replay an overbroad
   rule, a slow pattern, one resource under two names, and a type changed in use.
4. Adversarial review against the core requirements; fixes; Windows and Linux runs.
5. `README.md` in the skill, for people: the core requirements, then how it works
   with Mermaid diagrams. `SKILL.md` does not point to it.
6. Pull request. Merge only on the owner's word.
7. Finish: once the domain plugin runs on this release, move lasting facts into the
   references and delete this plan.

## Open

- [ ] Copilot subagent scoping by `agent_id`
- [ ] Whether `run` accepts scripts other than Python
