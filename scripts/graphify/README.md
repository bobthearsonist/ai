# Graphify workspace tooling

This directory contains opt-in Git hooks, an installer, an allowlist example, and
tests for keeping a shared [Graphify](https://github.com/safishamsi/graphify)
workspace graph up to date.

## Graphify setup diagrams

In VS Code, use **Markdown Preview Enhanced: Open Preview** to render these blocks locally with PlantUML.

### Worktree-aware workspace indexing

**Why index worktrees at all?**
- **Active work happens in sibling worktrees, not main checkouts.** Canonical clones stay on default branches while feature and bugfix sessions run in flat sibling worktrees (`repo-a-feat/`, `repo-b-fix/`). If worktrees aren't indexed, agents either get `'graph file not found'` or query stale default-branch code that misses their in-progress changes.
- **Cross-repo changes span in-flight branches.** Indexing active worktrees in the same pass as the canonical repos lets Graphify build cross-repo and cross-branch edges (e.g., `repo-a-feat` ↔ `repo-b-fix`), while ancestor lookup resolves symbol ties to the caller's current worktree first.
- **Bounded scope.** Selecting at most one active branch worktree per repo (with a 60-minute switch margin) keeps current work visible without bloating the graph with stale, review, or detached fleet checkouts.

Same folders (`repo-a/`, `repo-b/`, plus active sibling worktrees `repo-a-feat/` and `repo-b-fix/`), showing what breaks or stays isolated in **stock Graphify** versus how our **config files, custom hooks, and patched fork** work together.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 13
skinparam roundCorner 10
skinparam shadowing false
skinparam nodesep 22
skinparam ranksep 24
skinparam ArrowColor #475569
skinparam ArrowFontSize 11
skinparam rectangle {
  FontColor #0F172A
  BackgroundColor #FFFFFF
  BorderColor #64748B
  BackgroundColor<<gap>> #FEE2E2
  BorderColor<<gap>> #DC2626
  BackgroundColor<<custom>> #DBEAFE
  BorderColor<<custom>> #2563EB
  BackgroundColor<<cfg>> #F3E8FF
  BorderColor<<cfg>> #7E22CE
  BackgroundColor<<shared>> #DCFCE7
  BorderColor<<shared>> #15803D
}
hide stereotype

title Functional differences & configuration: Stock Graphify vs. Custom Worktree Setup

package "Stock Graphify (out of the box)" as stock #F8FAFC {
  rectangle "**Main checkouts**\nrepo-a/   ·   repo-b/" as s_main
  rectangle "**Sibling worktrees**\nrepo-a-feat/   ·   repo-b-fix/" as s_wt

  rectangle "**Isolated per-repo graphs**\nrepo-a/graphify-out/graph.json\nrepo-b/graphify-out/graph.json\n<i>No cross-repo edges · 512 MiB cap</i>" as s_graphs #F1F5F9
  rectangle "**Worktrees skipped / pruned**\nParent scans prune linked worktrees\nNo automatic worktree selection" <<gap>> as s_pruned

  rectangle "**Agent in repo-a-feat/**" as s_agent
  rectangle "**Query fails**\n'graph file not found'\n<i>Only checks cwd/graphify-out</i>" <<gap>> as s_fail

  s_main -down-> s_graphs : per-repo hooks\n(commit, checkout)
  s_wt -[#DC2626,dashed]down-> s_pruned : excluded
  s_agent -[#DC2626,dashed]down-> s_fail : graphify query
  s_graphs -[hidden]down- s_agent
}

package "Our Custom Setup (config + workspace hooks + patched fork)" as custom #EFF6FF {
  rectangle "**Machine config: <home>/ai/local.yaml**\ngraphify.scan_root: <workspace>\ngraphify.output_dir: <optional>" <<cfg>> as c_local
  rectangle "**Git config (each coupled repo)**\ncore.hooksPath = <home>/.local/bin/githooks\n<i>Inherited by linked worktrees</i>" <<cfg>> as c_gitcfg

  rectangle "**Custom workspace hooks**\n• Triggers: commit, checkout, merge, rebase\n• Serializes rebuilds with workspace lock\n• Runs worktree selector (60m switch margin)" <<custom>> as c_hooks

  rectangle "**Allowlist: scan_root/.graphifyignore**\n/~*/  <i>(deny all top-level dirs)</i>\n!repo-a/   !repo-b/  <i>(manual main repos)</i>\n!repo-a-feat/   !repo-b-fix/  <i>(generated: 1/repo)</i>\n~*~*/bin/  ~*~*/obj/  ~*~*/.history/  <i>(noise excluded)</i>" <<cfg>> as c_ignore

  rectangle "**Patched Graphify fork**\n• Keeps explicitly re-included linked worktrees\n• Raises graph.json size cap to 2 GiB" <<custom>> as c_engine

  rectangle "**One shared workspace graph**\nscan_root/graphify-out/graph.json\n<b>Cross-repo & cross-branch edges</b>\n(repo-a-feat ↔ repo-b-fix)\n<i>Optional: junction/symlink to output_dir</i>" <<shared>> as c_graph

  rectangle "**Agent in repo-a-feat/**" as c_agent

  c_local -[#7E22CE]down-> c_hooks : locates scan_root
  c_gitcfg -[#7E22CE]down-> c_hooks : routes Git events
  c_hooks -[#2563EB,thickness=2]down-> c_ignore : updates managed\nworktree block
  c_ignore -[#7E22CE,thickness=2]down-> c_engine : defines scan scope
  c_engine -[#2563EB,thickness=2]down-> c_graph : single-pass AST rebuild
  c_agent -[#15803D,thickness=2]up-> c_graph : **Fork: ancestor walk-up**\nresolves cwd branch first
}

s_wt -[hidden]right- c_local

legend bottom
  |<#FEE2E2> Stock gap / failure |<#F3E8FF> Config files & values |<#DBEAFE> Custom hooks & fork patches |<#DCFCE7> Shared cross-repo + worktree graph |
endlegend
@enduml
```

Install the patched engine and the workspace hook bundle, then build the initial graph once with `graphify update <scan_root>`. The hooks keep an existing graph up to date. The optional output link changes where files are stored; the hooks still write through `scan_root/graphify-out`.

### Data flow on commit

The sequence assumes an initial graph exists and the checkout belongs to the workspace. Labels distinguish stock behavior from our hooks and fork changes.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 13
skinparam shadowing false
skinparam sequenceMessageAlign center
hide footbox

actor "You" as user
participant "Git\nSTANDARD" as git #F1F5F9
participant "Workspace hook\nCUSTOM" as hook #DBEAFE
participant "Rebuild worker\nCUSTOM" as worker #DBEAFE
database ".graphifyignore\nWORKSPACE CONFIG" as scope #F3E8FF
participant "Graphify engine\nPATCHED FORK" as engine #DBEAFE
database "graph.json\nSTANDARD OUTPUT" as graph #DCFCE7

user -> git: Commit in a repo\nor worktree
git -> hook: post-commit\nvia core.hooksPath
hook -> hook: Read scan_root via yq;\ncollect workspace-relative paths
hook ->> worker: Launch background update
git --> user: Return without\nwaiting for rebuild

worker -> scope: Refresh managed\nworktree entries
worker -> worker: Take workspace lock
alt Worktree selection changed
  worker -> engine: Scan for additions and removals
else Ordinary commit to an indexed checkout
  worker -> engine: Re-index the changed paths
end
engine -> scope: Read scan rules
note over scope, engine #EFF6FF
  **Standard:** AST extraction and graph output.
  **Fork change:** keep re-included worktrees
  that stock Graphify would prune here.
end note
engine -> graph: Write structural index
@enduml
```

### Graphify runtime topology

The host builds and queries the index without Docker. The optional MCP container is a separate serving path.

```plantuml
@startuml
!theme plain
skinparam backgroundColor #FFFFFF
skinparam defaultFontName "Segoe UI"
skinparam defaultFontSize 14
skinparam roundCorner 10
skinparam shadowing false
skinparam nodesep 34
skinparam ranksep 28
skinparam ArrowColor #475569
skinparam ArrowFontSize 12

title Graphify runtime topology

package "Host" as host #F8FAFC {
  rectangle "**Git checkouts**\nAllowlisted repos + selected worktrees" as sources #FFFFFF
  rectangle "**Workspace indexer**\nCustom Git hooks + patched Graphify" as builder #DBEAFE
  rectangle "**AI sessions**\nClaude Code / Copilot" as agents #FFFFFF
  rectangle "**Local Graphify CLI**\nPatched ancestor lookup" as cli #DBEAFE
  artifact "**Shared workspace index**\n<workspace>/graphify-out/graph.json" as graph #DCFCE7

  sources -[#2563EB,thickness=2]down-> builder : Git events + source files
  builder -[#2563EB,thickness=2]down-> graph : builds and updates
  agents -down-> cli : local queries
  cli -down-> graph : reads from a parent directory
  sources -[hidden]right- agents
}

package "Docker (optional)" as docker #FFF7ED {
  component "**Graphify MCP server**\nStreamable HTTP; serves only" as server #FFEDD5
}
rectangle "**MCP client**\nIf configured" as mcp_client #FFFFFF

graph .down.> server : read via bind mount\nat /data/graph.json
mcp_client .right.> server : HTTP query
@enduml
```

An MCP client can query the container over Streamable HTTP if explicitly configured. The ordinary local agent path uses the CLI, not the container or the MCP gateway.

## Workspace setup

Use a workspace graph when several repositories form a coupled system and need
cross-repository relationships. Independent repositories can continue to use a
normal per-repository graph. Both modes can coexist because their
`graphify-out/` directories are separate.

### Prerequisites

Install Graphify and its skill:

```bash
uv tool install graphifyy
# or: pipx install graphifyy
graphify install
```

The workspace worktree behavior requires the incremental rebuild and explicit
worktree re-include support from the
[`feat/workspace-0.9.125` fork branch](https://github.com/bobthearsonist/graphify/tree/feat/workspace-0.9.125).
The installer performs a non-blocking engine check and points there when either
feature is absent. The Graphify CLI's bare `<path>` invocation may request an
LLM API key, but the initial `graphify update <scan_root>` build and the hooks use
AST-only internals and do not need one.

The hooks locate the interpreter that belongs to the `graphify` CLI, including
`uv` and `pipx` installations on Windows, macOS, and Linux. Set
`GRAPHIFY_PYTHON` to an explicit Python executable to override that discovery;
the configured interpreter must be able to `import graphify`.

### 1. Choose the workspace scope

Pick a parent `scan_root` that contains the repositories and their flat-sibling
worktrees. The deny-then-allow pattern is important:

```gitignore
/*/
!app-a/
!app-b/
!shared-lib/
```

The anchored `/*/` rule denies every top-level directory. Each `!name/` line
then admits one canonical checkout and everything below it. Do not use `*/`;
that would also deny folders inside the re-included repositories.

Start from `workspace.graphifyignore.example`, replace `app-a`, `app-b`, and
`shared-lib` with the real canonical repository directory names, and keep the
generic generated-content exclusions. Do not add temporary worktree names: the
installer and hooks maintain the block between the managed-worktree markers.

### 2. Configure Graphify

Put the scan root in `~/ai/local.yaml`:

```yaml
graphify:
  scan_root: /path/to/coupled/repos
  output_dir: /path/to/workspace/graphify-out
```

`output_dir` is optional, but keeping generated graph artifacts outside the
source tree is recommended. The hooks still write through
`<scan_root>/graphify-out`, so create a directory junction on Windows:

```powershell
cmd /c mklink /J C:\path\to\coupled\repos\graphify-out C:\path\to\workspace\graphify-out
```

On macOS or Linux, use a symbolic link instead:

```bash
ln -s /path/to/workspace/graphify-out /path/to/coupled/repos/graphify-out
```

### 3. Install the hooks and initialize the allowlist

Prepare a machine- or workspace-specific copy of the example:

```bash
cp scripts/graphify/workspace.graphifyignore.example my-workspace.graphifyignore
# edit my-workspace.graphifyignore before continuing
```

Dry-run the installer, then apply the selected template:

```bash
sh scripts/graphify/install.sh \
  --scan-root <scan_root> \
  --template my-workspace.graphifyignore \
  --dry-run

sh scripts/graphify/install.sh \
  --scan-root <scan_root> \
  --template my-workspace.graphifyignore
```

The installer is safe for an existing workspace:

- without `--template`, an existing `<scan_root>/.graphifyignore` is preserved
  byte for byte and a note reports that it was left untouched;
- if the live allowlist is missing, it is initialized from
  `workspace.graphifyignore.example`;
- `--template PATH` explicitly initializes or replaces the live allowlist with
  that file and regenerates the managed block;
- `--no-ignore` skips all allowlist handling;
- `--bin DIR` selects another installation directory;
- `--dry-run` previews script and allowlist changes without writing into the
  scan root, including when that directory does not exist yet.

Replaced files are backed up under
`~/.cache/graphify-install-backup/<timestamp>/`. Files are copied rather than
symlinked because Windows symlinks require elevation or Developer Mode.

Opt each coupled repository into the shared dispatcher:

```bash
git -C <repo> config core.hooksPath ~/.local/bin/githooks
```

Linked worktrees inherit that repository configuration. A Husky repository is
handled by the dispatcher, which runs the repository's own Husky event after the
Graphify implementation while skipping stale Graphify hook copies. If
`<common-git-dir>/hooks/<event>` already exists and is executable, the
dispatcher runs it too, so opting in does not silently disable an existing
repository hook. A pre-existing hook may also be moved into
`<common-git-dir>/hooks/<event>.d/` before setting `core.hooksPath`; every
executable in that directory is dispatched after the legacy hook.

### 4. Build the first graph

The hooks update an existing graph; the initial graph must be complete:

```bash
graphify update <scan_root>
```

Changes made while the first build runs are queued in
`graphify-out/.pending_changes` and drained when the build reaches its merge
step.

## The scripts

Edit the source under `scripts/graphify/`; the copies in `~/.local/bin/` are
installation output and are overwritten by the next install.

| File | Role |
| --- | --- |
| `bin/githooks/graphify-hook-dispatch.source` | Shared dispatcher installed under each supported event name. It runs Graphify first, then repo-local `<event>.d` extras and Husky. |
| `bin/graphify-workspace-hook.sh` | Handles `post-commit` and `post-checkout`. |
| `bin/graphify-post-merge-hook.sh` | Handles `post-merge` and diffs `ORIG_HEAD..HEAD`, preserving all files from a multi-commit pull. |
| `bin/graphify-post-rewrite-hook.sh` | Handles rebases and amended commits. |
| `bin/graphify-hook-lib.sh` | Resolves the scan root, classifies checkouts, detects Python, queues changes, and serializes detached rebuilds. |
| `bin/graphify-worktree-list.py` | Regenerates the managed worktree block. |
| `bin/graphify-workspace-rebuild.py` | Runs the locked rebuild through Graphify's private engine functions. |
| `workspace.graphifyignore.example` | Sanitized allowlist template with generic repository placeholders and noise exclusions. |
| `install.sh` | Installs the hooks and safely initializes or explicitly replaces the workspace allowlist. |
| `tests/` | Real-Git hook tests plus Python worktree-selection tests. |

Changed paths retain the top-level directory that supplied them. A canonical
commit becomes `app-a/...`; a commit in `app-a-feature/...` remains under that
worktree name. The hooks do nothing for a checkout that the live allowlist does
not explicitly include.

The hook path requires `GRAPHIFY_SCAN_ROOT_OVERRIDE` or `graphify.scan_root` in
`~/ai/local.yaml`; the shell hook reads the YAML setting through `yq`, while
the worktree-list script parses it directly. With neither value configured, the
hooks skip quietly and explicit installer/list commands report how to configure
the scan root. The hooks skip active rebase, merge, and cherry-pick operations,
honour `GRAPHIFY_SKIP_HOOK=1`, and send detached rebuild output to
`~/.cache/graphify-workspace-rebuild.log`.

## Rebuild locking

Every hook launch:

1. regenerates the managed worktree block outside the lock;
2. takes the workspace mutex by atomically creating
   `graphify-out/.rebuild.lock.d`;
3. waits up to `GRAPHIFY_LOCK_WAIT` (120 seconds by default), appending changes
   to `.pending_changes` if another holder keeps the lock;
4. runs `graphify-workspace-rebuild.py`, which calls Graphify's private
   rebuild path and lets Graphify drain queued work;
5. keeps paths and requests an incremental retry if a path-scoped rebuild
   fails.

The lock records a process ID and heartbeat. A dead owner, or a holder silent
past `GRAPHIFY_LOCK_TTL` (3600 seconds), is replaced using rename-and-verify
rules that prevent another contender from losing its mutex. This shell-level
mutex remains necessary because a manual `graphify update` can otherwise race a
hook rebuild and Graphify's own lock can be a no-op on some filesystems.

To run a manual rebuild through the same path:

```bash
GRAPHIFY_REBUILD_MODE=full GRAPHIFY_LOCK_WAIT=14400 \
  sh -c '. ~/.local/bin/graphify-hook-lib.sh &&
         graphify_launch_rebuild "" "$(graphify_resolve_scan_root)"'
```

`GRAPHIFY_REBUILD_MODE=incremental` derives the full changed set from Graphify's
manifest. The rebuild is complete once
`graphify-out/.rebuild.lock.d` disappears.

Large change lists are appended to `.pending_changes` and requested as an
incremental pass when they exceed `GRAPHIFY_CHANGED_MAX_BYTES` (256 KiB). This
avoids passing an environment block too large for a detached process.

## Resource limits and pausing

A hook rebuild runs inside `graphify-job.py`, a Windows Job Object that holds
every process of the rebuild:

| Setting | Default | Effect |
| --- | --- | --- |
| `GRAPHIFY_JOB_MEMORY_MB` | `12288` | Cap on the job's committed memory. An allocation past it fails, so the rebuild exits with `MemoryError` instead of paging the machine; `0` removes the cap. |
| `GRAPHIFY_JOB_CPU_PERCENT` | `25` | Hard cap on the job's share of all logical processors; `0` removes it. |
| `GRAPHIFY_JOB_TIMEOUT_MINUTES` | `600` | Wall-clock limit; at it the whole job is ended with exit 124. Below-normal priority on a saturated machine can stall a run, and the lock heartbeat would keep a stalled holder looking alive. `0` removes it. |
| `GRAPHIFY_MAX_WORKERS` | `2` | Parallel extraction processes (Graphify's own default is one per CPU). |

The job also runs at below-normal priority and is killed with the wrapper, so
ending the `graphify-job.py` process ends the rebuild. The log records the caps
and the job's peak memory for each run; `(hit the cap)` marks a run in which
Windows reported that the cap refused an allocation (the peak can then read
above the cap). Graphify's
own `GRAPHIFY_REBUILD_MEMORY_LIMIT_MB` uses POSIX rlimits and has no effect on
Windows. Outside Windows the wrapper runs the rebuild without caps.

The hooks inherit their environment from whatever runs git, so a value set in
one shell reaches only the hooks that shell starts. For a machine-wide value,
put it in `~/ai/local.yaml`, which the launcher reads (through `yq`) whenever
the variable is unset:

```yaml
graphify:
  job_memory_mb: 24576
  job_cpu_percent: 25
  max_workers: 2
```

To stop rebuilds without losing changes, create the pause file:

```bash
touch ~/.cache/graphify-paused     # or the path in GRAPHIFY_PAUSE_FILE
```

While it exists, each launch only appends its changed paths to
`.pending_changes`. Remove it and the next locked rebuild drains the queue; to
catch up at once, run the manual incremental rebuild above.

A rebuild that fails at the memory cap (`graphify-job.py` exits 75), crashes,
or finishes after skipping files for lack of memory creates the pause file
itself, because every retry would end the same way. The file names the reason;
fix it (usually by raising `GRAPHIFY_JOB_MEMORY_MB`), then delete the file. Any
rebuild that ends abnormally, a time limit included, queues its changes and
asks for an incremental pass, so nothing is lost. A manual rebuild started
while paused prints that and fails.

## Worktree selection

Canonical repositories remain on their default branches while active branch
work happens in flat siblings. `graphify-worktree-list.py` updates one
managed entry per canonical repository:

- the worktree is directly below `scan_root`; nested and container-directory
  worktrees cannot be named by a top-level `!name/` rule;
- it is attached to a branch, because detached checkouts are generally review,
  fleet, or mid-rebase states;
- Git still reports it as present and non-prunable;
- its HEAD reflog activity is within 14 days, configurable with
  `--max-age-days` or `GRAPHIFY_WORKTREE_MAX_AGE_DAYS`.

Activity comes from the last HEAD reflog entry, with HEAD-file mtime only as a
fallback. File modification times are deliberately ignored because Git GC can
rewrite all reflogs while editor status checks alter worktree index files.

The most recently active eligible worktree wins. To avoid switching on every
commit between two simultaneous sessions, a listed worktree keeps its place
until a rival is more than 60 minutes newer; configure that with
`--switch-margin-min` or `GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN`.

The selector runs at the start of every hook-launched rebuild. A managed block
change writes `graphify-out/.worktree_list_changed`, forcing the next incremental
pass to extract a newly listed worktree in full and evict a removed one. An
ordinary path rebuild cannot do that because unchanged files in a newly listed
worktree never appear in a commit diff.

Inspect the decision without changing the live file:

```bash
python ~/.local/bin/graphify-worktree-list.py --explain
```

`--write` updates only the managed block and is idempotent. Edit the hand-written
rules in your local template and pass that template to the installer; do not
hand-edit the managed entries.

### Worktree scope

By default each listed worktree is re-included whole, so a worktree of a large
repository duplicates nearly all of its canonical. Set
`graphify.worktree_scope: changed` in `~/ai/local.yaml`, or pass
`--scope changed`, to re-include only what the worktree's branch changed:

- the changed files run from the merge-base with `origin/HEAD` (else the
  canonical clone's HEAD) to the working tree, plus untracked files;
- each maps to the nearest folder below the worktree root that holds a
  `*.csproj`, `*.sln`, `package.json`, `pyproject.toml` or `go.mod`, else to
  its top-level folder, or to itself when it sits at the root;
- files that the hand-written `**/name` rules exclude anyway are left out;
- the whole worktree is used instead when nothing indexable changed, when a
  root project file or `Directory.Build.props`/`.targets` changed, when more
  than 50 entries remain, or when git cannot produce the diff.

graphify, like git, cannot re-include a path below an excluded folder, so a
bare `!repo-feature/src/app/` brings nothing back. The block keeps the
worktree's own re-include and opens each level in turn:

```gitignore
!repo-feature/
/repo-feature/*
!/repo-feature/src/
/repo-feature/src/*
!/repo-feature/src/app/
```

Keeping `!repo-feature/` also keeps the hooks treating the worktree as indexed.
A scope change rewrites the block, so it triggers the same incremental pass as
a list change: newly included folders are extracted and dropped ones evicted.
Everything outside the scope resolves to the canonical clone's copy, which is
only as current as that clone's last pull.

## After a Graphify upgrade

Graphify has no public rebuild API. The rebuild driver calls
`graphify.watch._rebuild_code` and `_apply_resource_limits`, and workspace
support also depends on `graphify.detect._explicitly_reincluded`. Check the
installed signatures and functions:

```bash
"$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)" -c \
  "import inspect, graphify.detect as d, graphify.watch as w;
   print(inspect.signature(w._rebuild_code));
   assert hasattr(d, '_explicitly_reincluded')"
```

If a private function was renamed or re-signed, update
`engine_has_incremental` and `engine_rebuild` in
`bin/graphify-workspace-rebuild.py`, then reinstall. The test stub mirrors the
expected signature, so the tests cannot detect an upstream engine change.

Also verify that Graphify's own rebuild lock still excludes a second holder.
The manual `graphify update` command relies on that lock even though hook
rebuilds use the workspace mutex:

```bash
"$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)" -c "
import pathlib, tempfile, graphify.watch as w
with tempfile.TemporaryDirectory() as d:
    with w._rebuild_lock(pathlib.Path(d)) as a, w._rebuild_lock(pathlib.Path(d)) as b:
        print('graphify lock works' if a and not b else 'NO LOCK: a graphify update can race the hooks')
"
```

If the lock is missing or ineffective, do not run manual `graphify update`
builds while hooks may fire. Use the locked manual rebuild command above.

## Trade-offs and gotchas

- Installing both a stock per-repository hook and this shared dispatcher in
  the same repository causes duplicate rebuilds.
- Graphify normally writes `graphify-out/` inside the scan tree; use a junction
  or symlink when artifacts must live elsewhere.
- A `!repo/` entry admits generated files too, so retain the generic noise rules
  when adapting the example.
- Re-included worktrees must be direct siblings of the canonical repository.
- The Graphify engine remains installed separately; this repository ships the
  host tooling, not a Python wheel.
