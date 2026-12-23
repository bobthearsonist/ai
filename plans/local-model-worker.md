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
2. [x] **`local-worker` skill and wrapper** in `skills/local-worker/` (PR #69): investigate, verify and implement modes; claude, opencode and completion backends from isolated profiles; compact report; `continue`; `doctor`; `stats`; `native-agents`. Paired skill eval: automatic triggering 0/18, guards unchanged.
3. [x] **Benchmark** in `evals/local-worker-bench/` (`run.py`); results are in `docs/local-model-worker.md`.
4. [x] **Triggering** (PR #71, stacked on #69): a one-line AGENTS.md pointer. agents-md eval: lift on test-run triage, the security guard unchanged, no other regressions.
5. [ ] **Measure for two weeks on real work** (tooling done; measurement starts when #69 and #71 merge).
   - `local-worker stats` gives runs, verified runs, honest claims, rework and escalation per mode and backend.
   - Compare cloud tokens per verified success against doing the same kinds of task directly, using the client's own usage figures (method in `docs/local-model-worker.md`).
   - Record a default backend per task type; narrow or drop any category that doesn't save tokens.
6. Optional:
   - [x] Native local agents for Copilot CLI and OpenCode: `local-worker native-agents` (installed on this machine). Not yet seen: a signed-in Copilot session handing work to the agent, because the Copilot quota was exhausted.
   - [ ] A Delegent-style relay that routes by model name, so Claude Code's own subagents run locally. This needs the user's decision on sending a subscription login through a gateway.

## Open questions

- Does Copilot CLI accept a `providers.json` model on a built-in subagent in `subagents.agents`? Undocumented and untested.
- Should the Homebrew `ollama` service be disabled for good? It races Ollama.app for the port at login.
