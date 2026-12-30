# Slim the resource ledger

Goal: bring `skills/resource-coordination` back to a small engine, by removing
features rather than compressing code. Resources stay data that sessions
register; no resource ever needs a code or file change.

The old `scripts/` had 4,672 lines, and the first version 2,516. The new one has
1,400. The target was 1,300: more than 200 lines fix what two independent
reviews proved, and cutting them would break requirements again. The old version
stays in use everywhere until step 5.

## Requirements

These are the core requirements in the skill's README, and slimming must not
weaken any of them. A cut that does is not made, whatever it saves. Check every
cut against them, with a test that fails without the behaviour:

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

Seven actions instead of 21:

| Action | Covers |
|---|---|
| `register` | Add, change or remove a type; set a pool's size |
| `claim` | Shared or exclusive, with an optional wait in the queue; with `-- command`, for as long as that command runs |
| `message` | Tell every session, in any client, before and after a disruptive change |
| `release` | Give up claims or a place in the queue |
| `inspect` | Types, pools, holders, waiters |
| `start`, `stopped` | Take and free an instance's place in its pool |

- **No `join` or rooms.** A session is its client's session ID plus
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

- **A command's own claim.** It belongs to the wrapper and the command, not to
  the session, so it ends exactly when they do. An earlier wrapper whose claim
  outlived it blocked other sessions for 41 and 50 minutes. A command that fails
  or is killed leaves a mark that the next holder is shown.
- **The guard never denies what nobody could claim**, such as on a damaged or
  read-only ledger, and one unreadable type does not switch off the others.

## Cuts, checked against why each part was added

The commits, pull requests, old plans and past sessions were searched for the
failure behind each part. A part that answers a real failure stays, or something
smaller answers that failure and has a test.

| Part | Why it was there | Decision |
|---|---|---|
| `run` | A failed or interrupted run may affect only its own claims | Smaller: `claim ... -- command` |
| Its script hash, time limit, clean-up of leftover processes and outcome texts | In the design; no failure found | Cut |
| Barriers | In the first version; no failure found, and no use on the home machine | Cut, once the work machine's use is checked |
| `message` | Carried every warning before a NAS or gateway restart, also between clients | Kept |
| `record`, `note`, rooms | In the design; never used on the home machine | Cut |
| `aliases` | Two sessions could each hold one host under two names | Kept |
| `via` | Quoted `ssh` commands were missed, and remote ones taken for local ones | Smaller: `ssh <host> ...` patterns; other carriers can still be mistaken for local commands |
| `tools` | A restart through MCP was not guarded | Smaller: MCP calls are `guard` patterns |
| Reading substitutions, heredocs, comments and joined flags | Each form was missed once | Kept for the forms that failed, not in general |
| A type's `generation` | Two sessions changing one type | Kept |
| `report` and unmanaged instances | Instances started outside the ledger | Smaller: `start --running` |
| Refusing a ledger from another host | In the first version. It locked every session out when macOS changed its host name, but it also kept containers apart: without it, one that shared the folder took claims another still held | Smaller: a claim made in another container counts as held |
| Merging types with `into` | In the design; no failure found | Cut |
| `adopt`, `orphaned`, `attention` | Work left half done | Smaller: the mark for the next holder |
| A dead client's child processes keep its claim, on Windows only | In the design | Smaller: only for a command run by `claim`, on every system |
| Separate claims for subagents | Settled earlier as no special handling | Two commands of one session still exclude each other |

What this costs: the guard misses commands inside scripts or unusual quoting,
and can stop a harmless command that only mentions the words. A process that a
wrapped command leaves in the background is not followed.

## Check on the work machine

The home machine never used `run`, barriers, `record` or `note`, so it cannot show
whether they fixed something elsewhere. Step 3 goes on meanwhile; a finding here
can bring a part back. The release (step 5) waits for this check.

Nothing here changes the ledger in use. From a clone of this repository:

```text
git fetch origin
git worktree add ../ai-ledger-slim feat/ledger-slim-prototype
cd ../ai-ledger-slim/skills/resource-coordination/prototype
python usage.py
python -m unittest discover -s tests -p "test_*.py"
```

1. [ ] **Tests.** They have never run on Windows. Keep the output of any failure.
   Run them on `feat/ledger-slim-engine` too, in `skills/resource-coordination`.
   There, also check that `C:\repo`, `C:\repo.`, `/c/repo` and `\\localhost\c$\repo`
   give one key, or decide which of them to refuse as the old version did.
2. [ ] **Use.** `usage.py` prints counts and session IDs only. Its refusals and
   outcomes can include output of the skill's own tests.
3. [ ] **Reasons.** For each session it lists under a part to be cut, read what
   that part was for, and answer:
   - `run`: did anything rely on the time limit, on the clean-up of leftover
     processes, on the script hash, or on `partial` keeping the claim until the
     repair? Did a client die while a build went on?
   - Barriers: would an exclusive claim on the checkout have done, with each
     editor holding a claim on what it edits? Did anyone rely on the listed
     sessions being named, or on claims coming back after the thaw?
   - `record`, `note`: did another session read them later?
   - `unregister` with `into`, `adopt`, `report`: what would have gone wrong
     without them?
4. [ ] **Callers.** Search the private marketplace for `resource_room.py` and list
   the skills and scripts that call it, with the actions they use.

This repository is public. Write down conclusions only, such as "barriers: used 9
times, a claim would have done"; no names, paths, keys or commands from work.
Record them in the table under Cuts, then delete this section.

## Steps

1. [x] **Prototype** the seven actions and the guard, with tests that follow the
   nine requirements.
2. [x] **Decide** what to cut: the table above. It is provisional until the
   check on the work machine above.
3. [x] **Replace** the engine, its tests and the skill text here. Ledgers do not
   migrate: the new version has its own root, `~/.resource-ledger-4`, and refuses
   any other version's.
   - Of the host file, only `guard` stays. `root` and the log have variables, and
     locked or capped pools had no use.
   - Two reviewers compared every old test with the new code and attacked it. What
     they proved is fixed, with a test for each.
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
5. [ ] **Release**, after the check on the work machine. On each host, register the
   types again: patterns do not convert, since `<_>` becomes `*` or `...`, and
   `via` and `tools` become `ssh` and MCP patterns. Then replace the vendored copy in the private marketplace with a
   `git-subdir` source pinned to a commit `sha`, update its bug workflow
   skill, which uses barriers, `run` and `record`, update every client on a host together, and check the guard in a fresh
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
  new one 427. It misses none, and the extra ones are almost all sessions that
  tested the guard. Replaying 147 real claims in order gave no refusal that was
  wrong.
