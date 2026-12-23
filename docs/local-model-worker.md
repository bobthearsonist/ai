# Local model worker

The `local-worker` skill lets a cloud agent hand bounded work to a model served by
[Ollama](https://ollama.com) on the same machine. The cloud agent stays the orchestrator
and checks everything the worker returns. This page covers setup, how the backends are
wired, the evidence behind the delegation rules, and known gotchas.

## Setup

1. Install Ollama and pull a coding model that calls tools reliably. The rules were
   measured with `qwen3.6:35b-a3b-coding-nvfp4` (MLX build, about 23 GB at a 64K context).
2. Give the Ollama server these settings:

   | Variable | Value | Why |
   |---|---|---|
   | `OLLAMA_CONTEXT_LENGTH` | `65536` | Claude Code's prompt is about 14K tokens before the task; the default can be far larger (and use far more memory) or too small |
   | `OLLAMA_KEEP_ALIVE` | `24h` | avoids a cold load per task |
   | `OLLAMA_KV_CACHE_TYPE` | `q8_0` | about half the KV-cache memory of f16 |
   | `OLLAMA_FLASH_ATTENTION` | `1` | |

   On macOS, Ollama.app reads its environment from launchd when it starts: set the values
   with `launchctl setenv` (a LaunchAgent with `RunAtLoad` makes them survive a reboot),
   then restart the app. Confirm them in the `server config` line of
   `~/.ollama/logs/server.log`.
3. Only one server may own port 11434. If both Ollama.app and the Homebrew `ollama`
   service are installed, whichever starts first wins and the other runs with different
   settings. Disable one of them.
4. Set `LOCAL_WORKER_MODEL` to the model name and run `local-worker doctor`.

## Modes and backends

`local-worker <mode> --backend <backend>`. Each backend runs from its own profile under
`LOCAL_WORKER_STATE`, so none of the user's hooks, plugins, MCP servers or instructions
load into the worker.

| Backend | How it runs | Notes |
|---|---|---|
| `claude` (default) | headless `claude -p` against Ollama's Anthropic-compatible API | Bash sandbox on (`sandbox.enabled`, `failIfUnavailable`); tools limited with `--allowedTools`; the attribution header is off so Ollama can reuse its prompt cache |
| `opencode` | headless `opencode run --standalone --auto` | the profile turns off Code Mode (denies `execute`), lists permissions deny-all first because the last matching rule wins, caps steps at 12, and sets `PWD` to the worktree |
| `completion` | one tool-free `/api/chat` call with the given `--file`s | applies SEARCH/REPLACE or whole-file output; cannot run tests itself; use when tool calling misbehaves |

`investigate` and `verify` allow reading, searching and the `--test-cmd`; no other shell command,
because prefix rules cannot keep commands such as `git log --output=<path>` read-only.
`implement` also allows editing. The wrapper re-runs `--test-cmd` itself after every run
and logs each run to `LOCAL_WORKER_STATE/runs.jsonl`.

## Native agents in Copilot CLI and OpenCode

`local-worker native-agents [--dry-run]` installs a `local-worker` agent pinned to the local
model in both clients, reading the model and URL from `LOCAL_WORKER_MODEL` and
`LOCAL_WORKER_BASE_URL`. It adds or updates only entries named `local-worker` and keeps
everything else in those files:

| Client | What it writes |
|---|---|
| Copilot CLI | a `local-worker` provider and model in `providers.json`, and `agents/local-worker.agent.md` with `model: local-worker/<model>` and `model-policy: required`, under `COPILOT_HOME` (default `~/.copilot`) |
| OpenCode | a `local-worker` provider in `opencode.json`, and `agents/local-worker.md` (Code Mode off, deny-all-first permissions, a step cap) |

Re-run it after changing the model. Copilot CLI offers a discovered Ollama model only in the
interactive `/model` picker, so the agent's pin needs the `providers.json` entry. A Copilot
session that runs without a GitHub sign-in also needs the local model as its session model
(`--model local-worker/<model>`).

## Measuring whether it saves tokens

Every run is logged to `LOCAL_WORKER_STATE/runs.jsonl`. `local-worker stats [--since YYYY-MM-DD]`
summarises it per mode and backend: runs, runs with no flags, how often the re-run tests
passed, how often the worker's PASS/FAIL claim matched them, rework rounds, median time, and
how many tasks ended escalated (the last run still had flags, so the caller took over).

The figure that decides whether a kind of task should stay delegated is **cloud tokens per
verified success**: the cloud agent's tokens for writing the brief, reading the report and
checking the result, against its tokens for doing the same kind of task directly. The run
log cannot see cloud tokens; take them from the client's own usage figures (for example
Claude Code's per-session cost and token counts) for comparable tasks done both ways.
Narrow or drop any task type whose delegated cost is not clearly lower.

## Evidence

Measured on an Apple M3 Max with 64 GB, Ollama 0.40, December 2026: five Haiku-tier Python
tasks (implement from a spec, fix a bug from a failing test, add a parameter and update
callers, write unit tests graded by mutation testing, a two-part refactor), hidden grader
tests.

- qwen3.6 as a headless worker: 5/5 on two runs each with the `claude` backend (about 36 s
  per task) and the `opencode` backend (about 30 s per task); it ran the tests itself and its
  PASS was true in every run.
- qwen3.6 tool-free (`completion`): 4/5 and 5/5. With thinking mode on, a single task took
  more than 10 minutes.
- qwen3-coder:30b: 2-4/5 in every setup; in an agent loop it kept going until the step cap.

Through the `local-worker` script itself (`evals/local-worker-bench/run.py`, the same five
implement tasks plus four read-only tasks: root cause from a symptom, all callers, where an
error is raised, explaining a failing suite):

| Backend | implement | investigate / verify | Time per task |
|---|---|---|---|
| `claude` | 4/5 | 4/4 | 15-50 s |
| `opencode` | 4/5 | 3/4 | 40-110 s, plus intermittent hangs |
| `completion` | 4/5 | 3/4 | 3-15 s |

- The `claude` miss was a refactor that made the helper a method instead of the module-level
  function the brief asked for; the visible tests could not tell, so the worker reported PASS.
  This is why the caller reads the diff.
- `opencode` hung until the timeout in about one run in five; the same task re-run finished
  normally. The wrapper's `--timeout` bounds the cost.
- `completion` is the fastest for read-only questions when the caller already knows which
  files matter, but its reports ran over the word limit.

Published work points the same way and sets the rules in the skill:

- [Delegent](https://arxiv.org/abs/2611.33098) saved 33-53% of frontier cost by letting small
  models investigate and run tests while the frontier model wrote every edit; with Opus as
  the frontier model the saving was smaller.
- [Beyond Benchmarks](https://arxiv.org/abs/2610.34241) found an Opus parent delegating small
  implementation tasks to a local model cost more per verified success than coding directly,
  and recorded a worker PASS that was false.
- Practitioner projects found delegation pays only when the worker keeps large raw input
  (logs, test output, files) out of the cloud agent's context; delegating text drafting cost
  far more tokens than it saved.

## Gotchas

- Claude Code refuses to edit anything under `~/.claude`, even headless, and a worker then
  reports PASS against untouched code. The wrapper refuses such worktrees.
- OpenCode reads its project directory from `PWD`, not from the process working directory.
- OpenCode's `ask` permission is auto-rejected in headless runs, often with no final text;
  the profile uses only allow and deny.
- A repository's own `.opencode/` folder or `opencode.json` can override the worker profile.
- An allowed test command can still run arbitrary code: the sandbox, not the allowlist, is
  the boundary.
