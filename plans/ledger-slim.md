# Slim the resource ledger

Goal: bring `skills/resource-coordination` back to a small engine, by removing
features rather than compressing code. Resources stay data that sessions
register; no resource ever needs a code or file change.

Today `scripts/` has 4,672 lines, and the first version had 2,516. The prototype
in `skills/resource-coordination/prototype/` has under 950, against a target of
1,300. Nothing is broken today, so the current version stays in use until step 4.

## Requirements

Check every cut against these:

1. Sessions on one machine never trample each other's live work.
2. Any resource becomes manageable by registering it, with no file changes.
3. Every session finds the same resource under the same name.
4. Each kind has a limit that sessions can agree to change.
5. Compatible work shares; conflicting work waits in one fair queue.
6. A dead session never blocks the machine; a live one is never taken over.
7. It works unattended.
8. A guard catches sessions that forget, and a mistake in it locks nobody out.
9. It only coordinates, on one machine.

Two kinds of resource must keep working: one always-on instance that everybody
shares, and several instances limited by a pool.

## Proposed design

Six actions instead of 21:

| Action | Covers |
|---|---|
| `register` | Add, change or remove a type; set a pool's size |
| `claim` | Shared or exclusive, with an optional wait in the queue |
| `release` | Give up claims or a place in the queue |
| `inspect` | Types, pools, holders, waiters |
| `start`, `stopped` | Take and free an instance's place in its pool |

- **No `join`, rooms or messages.** A session is its client's session ID plus
  its client process, recorded with its first claim.
- **Dead sessions.** Their claims are dropped, and the next claimant is told that
  the last holder died, so it checks the resource first. This replaces `adopt`
  and the `orphaned` and `attention` states.
- **Guard.** Split the command at quotes, spaces and separators. A registered
  pattern matches when its words follow each other with only options between
  them; `...` lets anything stand there, and `*` is a wildcard. Allowing any gap by
  default denies twice as many commands as today, mostly text that is written to
  files. A heredoc counts only when a shell reads it, and `git`,
  `echo` and `grep` are skipped. Keep `<name>` and `<name=default>`; a name that
  cannot be read needs a claim on the whole type. It fails open.
- **Liveness.** A process whose state cannot be read counts as running, because
  nothing keeps a claim that was dropped by mistake.

## Cuts

| Cut | Instead |
|---|---|
| Barriers: `cohort`, `ready`, `unready`, `freeze`, `thaw` | Exclusive claim on the checkout path |
| `run` and its process tracking | Claim, run your own command, release |
| Rooms, `message`, `record`, `note` | The client's own session messaging |
| `via`, `aliases` | An ordinary pattern: `ssh files\|192.0.2.10 ... docker stop\|rm` |
| `tools` | An MCP call as a `guard` pattern: `hub__call domain=core service=stop` |
| Substitutions, heredocs, nested shells in the guard | Accept the misses |

Registered types do use `via`, `aliases` and `tools`, to guard a NAS and Home
Assistant, so their replacements must work before those types move.

What this costs: the guard misses commands inside scripts or unusual quoting,
and can stop a harmless command that only mentions the words. A script killed
halfway no longer leaves a marker of its own. A remote host kept in a variable
is missed when the pattern lists hosts by name.

## To confirm with the owner before step 2

- **Dropping `run`.** The owner chose to keep it earlier. Recommended: drop it.
- **Dropping barriers.** A bug workflow skill in a private marketplace uses them,
  along with `run`, `message` and `record`, and needs a small rewrite.
  Recommended: drop them.

## Steps

1. [x] **Prototype** the six actions and the guard, with tests that follow the
   nine requirements.
2. [ ] **Decide** the two points above with the prototype in hand.
3. [ ] **Replace** the engine, its tests and the skill text here. Choose how
   ledgers move: existing definitions must still load, or be registered again in
   a new root. An old and a new version must never write the same root, because
   clients update at different times. The prototype refuses any other version's
   ledger and uses its own root. Also settle:
   - Rewrite the registered types by hand; their patterns do not convert, since
     `<_>` becomes `*` or `...`.
   - Which host file settings stay: `root`, `log`, `guard`, `clients`, and locked
     or capped pools. The prototype reads none and writes no log.
   - Run the tests on Windows. Its process code is new and has never run there.
4. [ ] **Make the plugin usable straight from this repository**, so that other
   marketplaces can point at it instead of copying it:
   - Give the plugin its own root with the skill in `skills/` below it. Copilot
     CLI does not run the hooks of a plugin whose root holds `SKILL.md`.
   - Stop choosing the enforcing copy by the plugin name in `plugin.json`: a
     marketplace may list the plugin under another name, and a host file that
     names that one switches this copy off. Host files written for the old name
     must not silently lose the guard.
   - Keep the plugin's name in marketplaces that already ship it, since other
     plugins depend on it.
5. [ ] **Release**: replace the vendored copy in the private marketplace with a
   `git-subdir` source pinned to a commit `sha`, update its bug workflow skill,
   update every client on a host together, and check the guard in a fresh
   session of each client.
6. [ ] **Finish**: update the docs and delete this plan.

## Facts that save time

- Claude Code 2.1.358 and Copilot CLI 1.0.119 both install a marketplace entry
  with a `git-subdir` source and a `sha`. In Claude Code the install took 45
  seconds once and over 60 another time on a busy machine; check that this is
  acceptable, and that every user of the private marketplace can reach GitHub.
- This repository's CI does not run the skill's tests. Run all of them on Windows
  and Linux by hand.
- Two current tests in `test_types.py` have a 5-second limit and fail on a loaded
  machine. Don't carry wall-clock limits over.
- The best check of the guard is to replay the commands in past session
  transcripts through the old and the new one, and read the differences. On one
  machine, of 25,000 distinct candidates the current guard matches 399 and the
  prototype 454. The extra ones are almost all sessions that tested the guard;
  one real command is missed, with its host in a variable.
