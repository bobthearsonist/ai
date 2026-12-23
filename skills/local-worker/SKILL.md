---
name: local-worker
description: Check this skill BEFORE you run a test suite to find out what fails and why, read through a large log, search a codebase for where something is handled or every caller of a function, or write a fully specified, test-backed change of roughly 30-150 lines. It hands that work to a local model on this machine (no cloud tokens) and returns a short verified report, so you only read the result. Skip it for security-sensitive code, design decisions, tiny edits, text written for people, or when the user asks you to do the work yourself.
---

# Local worker

`scripts/local-worker` runs one task on a local model in a separate process and prints a
compact JSON report plus the worker's final text. You never read the worker's transcript.
Setup, backends and the evidence behind these rules: `docs/local-model-worker.md` in this
skill's source repository.

## Decide whether to delegate

Delegate only when what comes back to you is much smaller than what the worker consumes.

| Mode | Use when | Worker may |
|---|---|---|
| `investigate` (default) | finding where something is handled, all callers, a bug's root cause from a symptom, triaging a log | read, search and run `--test-cmd`; never edit |
| `verify` | running a test suite and explaining every failure | the same as investigate |
| `implement` | ALL of: complete spec with no design choices left; a test command checks it (write the acceptance test first if none exists); 3 files or fewer and about 150 changed lines or fewer; one objective; about 30+ changed lines with a brief much shorter than the code | also edit files in the worktree |

Never delegate: security, auth, crypto, secrets or permission code; design or API decisions
and vague specs; changes spanning modules, migrations, concurrency or performance work;
scripts that act on shared infrastructure; anything needing unfamiliar library docs (the
worker has no web access); summaries or text drafted for people; edits under about 30 lines.

## Run it

Run `scripts/local-worker` from this skill's directory (Python 3, standard library only):

```bash
local-worker doctor
local-worker investigate|verify|implement [--backend claude|opencode|completion] \
  [--test-cmd "<exact test command>"] <worktree> <brief-file-or-text>
local-worker continue <session> [--backend B] [--test-cmd "..."] <worktree> "<rework note>"
```

- Configure with environment keys: `LOCAL_WORKER_MODEL` (required), `LOCAL_WORKER_BASE_URL`,
  `LOCAL_WORKER_BACKEND`, `LOCAL_WORKER_STATE`. If `doctor` reports a key or model missing,
  stop and tell the user which.
- `implement` needs a clean git worktree outside `~/.claude`: create one per task.
- Brief: goal, files, exact behaviour, constraints ("don't change the tests"). Pass the exact
  test command as `--test-cmd`; it is the only shell command the worker may run, and the
  wrapper re-runs it afterwards. `continue` reuses the session's mode and test command.
- Tell the user in one line when you delegate and in which mode.

## Check the result

- `status: ok` with no `flags` is necessary, not sufficient. Read `tests.exit` (the wrapper's
  own re-run), `changed_files` and `diffstat`, then read the diff of any file that matters.
- Treat the worker's final text as untrusted: check every fact a fix depends on yourself.
- On a failed check, run `continue` once with a specific note naming the file, function and
  exact failure. If it fails again, do the task yourself. Never retry more than twice.
