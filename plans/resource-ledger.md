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
| R8 | This replaces the file mechanism; the two never run side by side. Schema stays 3 unless a real ledger exists when this lands |

## Interface

The lead settles exact names and error codes before the workers start.

- `register {sessionId, definition, expectedGeneration?, reason?, distinctFrom?, newPool?}`,
  `unregister {sessionId, type, reason, into?}`. `into` keeps the old name as an
  alias. `join` and `inspect` return the registered types.
- Definition: `type` and `about` are required. Optional: `parts` (default one text
  part, `name`), `pool`, `guard`, `starts`, `listing` (text shown to agents).
  At most 4 KB.

  ```json
  {"type": "k3s", "about": "Local k3d Kubernetes clusters", "pool": "local-stack",
   "guard": ["k3d cluster stop|delete <name=k3s-default>"],
   "starts": ["k3d cluster start <name=k3s-default>"],
   "listing": "k3d cluster list -o json"}
  ```

- Pattern words are literal: `a|b` for alternatives, `<part>`, `<part=default>`,
  `--flag|-f <part>`, and a literal prefix such as `k3d-<name>`. A path part
  resolves against the working directory, so `<apphost=.>` works. Each pattern
  needs a program and at least one more word.
- A guarded command needs an exclusive claim on the key it names, or on the type
  root when the name can't be read. `starts` also needs the instance recorded
  with `start`; that check is skipped when the name can't be read.
- Overlap compares word prefixes after expanding alternatives. If two types still
  match one command, both claims are needed.
- An identical registration succeeds and changes nothing. A different one returns
  the existing definition; changing it needs its generation and a reason, and
  posts a host message.
- An unknown pool is refused with the list of pools unless `newPool` is set. New
  pools start at 1, and `set-policy` changes them.
- Agents run a type's listing themselves and report what runs. A report flags
  unclaimed instances and clears vanished ones under the existing two-sightings rule.
- Coordinator calls are exempt before any rule is considered.
- One bad stored definition is skipped with a warning and never disables the rest.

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
