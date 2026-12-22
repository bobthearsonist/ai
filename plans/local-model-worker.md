# Local model worker

Goal: cloud Claude (and other harnesses) hand work to a local model on this Mac
(Ollama, `qwen3.6:35b-a3b-coding-nvfp4`) wherever that saves cloud tokens
without losing quality.

## Decisions

- One `local-worker` wrapper, run as a separate process from a skill. No meta
  harness and no routing proxy, so the worker never touches the Anthropic login.
- Two settings per call:
  - **Mode.** `investigate` / `verify` is the default: the local model searches,
    reads, runs tests or repros and returns at most 150 words with file:line
    evidence, and never edits. `implement` (edit and run tests) is only for
    Haiku-tier tasks where the code is much longer than the brief.
  - **Backend**, interchangeable: `claude` (headless Claude Code, the default),
    `opencode` (headless OpenCode), `completion` (one tool-free completion).
- Claude re-checks every result: it re-runs the tests and checks any fact a fix
  depends on. A worker's PASS is a hint, not proof.
- Success is measured as Claude tokens per verified success, compared with Claude
  doing the same kind of task directly.
- qwen3-coder:30b is not used as a worker; thinking mode is off.

## Steps

1. [x] **Ollama tuning** (machine-local). Done: 0.40.25, the four settings applied through the `local.ollama-env` LaunchAgent and confirmed in the server log.
   - Still open: the Homebrew `ollama` service is also installed and races Ollama.app for port 11434 at login. Only the user can decide whether to disable it; it is unloaded for the current login only.
2. [ ] **`local-worker` skill and wrapper** (built and tested on all backends; waiting for the paired skill eval, blocked on an expired Claude credential in the Keychain) in `skills/local-worker/`.
   - Script interface: `local-worker <investigate|verify|implement> --backend <claude|opencode|completion> <worktree> <brief-file>`, plus `continue <id> <note>` for one rework round.
   - One isolated profile per backend:
     - claude: a `CLAUDE_CONFIG_DIR` with the worker CLAUDE.md and sandbox settings
     - opencode: an XDG config with Code Mode denied, ordered V2 permissions, a step cap, and `PWD` set to the worktree
   - It returns a compact report: status, the test exit code and output tail, a diffstat, denied tool calls, and the worker's final line fenced as untrusted.
   - Refuses worktrees under `~/.claude`.
   - Persistent doc: `docs/local-model-worker.md`, covering the setup, the evidence and the gotchas.
3. [x] **Benchmark** in `evals/local-worker-bench/` (`run.py`); results are in `docs/local-model-worker.md`.
   - Port the existing implement tasks (5 Python tasks with hidden graders), then add investigate tasks: find a bug from a symptom, explain a failing test, find all callers.
   - Score file:line accuracy and report length per backend.
4. [ ] **Triggering.** The delegation bar, the never-local list and the verify and escalate rules live in the skill, not AGENTS.md (skill-specific rules stay out of AGENTS.md).
   - Measure how often agents pick the skill when they should, using the local-worker eval suite and the run log.
   - Only if triggering is weak: add a one-line AGENTS.md pointer, proven by the agents-md eval suite.
5. [ ] **Measure for two weeks on real work.**
   - Compare modes and backends by Claude tokens per verified success, the trigger rate and the escalation rate.
   - Record a default backend per task type, and narrow or drop any category that doesn't save tokens.
6. [ ] **Optional, after step 5:**
   - native local agents for Copilot CLI and OpenCode via rulesync (`copilotcli` `modelPolicy: required`; `opencode` with the same four settings)
   - a Delegent-style relay that routes by model name, so Claude Code's own subagents run locally; this needs a decision on subscription logins through a gateway first

## Open questions

- Which Claude Code setting enables the Bash sandbox for the worker profile? Check the current docs in step 2.
- Does Copilot CLI accept a `providers.json` model on a built-in subagent in `subagents.agents`? This is undocumented; check it in step 6.
