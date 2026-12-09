# Graphify workspace tooling

This directory contains opt-in Git hooks, an installer, an allowlist example, and
tests for keeping a shared [Graphify](https://github.com/safishamsi/graphify)
workspace graph up to date.

## Graphify setup diagrams

The sources are in [`diagrams/`](diagrams/) as PlantUML. After editing one, render it to SVG
next to its source, for example with a local PlantUML server:

```bash
curl -s --data-binary @diagrams/runtime-topology.puml \
     -H 'Content-Type: text/plain; charset=utf-8' \
     http://127.0.0.1:8787/svg -o diagrams/runtime-topology.svg
```

### Worktree-aware workspace indexing

**Why index worktrees at all?**
- **Active work happens in sibling worktrees, not main checkouts.** Canonical clones stay on default branches while feature and bugfix sessions run in flat sibling worktrees (`repo-a-feat/`, `repo-b-fix/`). If worktrees aren't indexed, agents either get `'graph file not found'` or query stale default-branch code that misses their in-progress changes.
- **Cross-repo changes span in-flight branches.** Indexing active worktrees in the same pass as the canonical repos lets Graphify build cross-repo and cross-branch edges (e.g., `repo-a-feat` ↔ `repo-b-fix`), while ancestor lookup resolves symbol ties to the caller's current worktree first.
- **Bounded scope.** Selecting at most one active branch worktree per repo (with a 60-minute switch margin) keeps current work visible without bloating the graph with stale, review, or detached fleet checkouts.

Same folders (`repo-a/`, `repo-b/`, plus active sibling worktrees `repo-a-feat/` and `repo-b-fix/`), showing what breaks or stays isolated in **stock Graphify** versus how our **config files, custom hooks, and patched fork** work together.

![Stock Graphify compared with the worktree-aware workspace setup](diagrams/stock-vs-workspace.svg)

Install the patched engine and the workspace hook bundle, then build the initial graph once with `graphify update <scan_root>`. The hooks keep an existing graph up to date. The optional output link changes where files are stored; the hooks still write through `scan_root/graphify-out`.

### Data flow on commit

The sequence assumes an initial graph exists and the checkout belongs to the workspace. Labels distinguish stock behavior from our hooks and fork changes.

![What happens on a commit](diagrams/commit-data-flow.svg)

### Graphify runtime topology

Git hooks keep one workspace graph current. A graph server holds that graph in memory so agents get
answers in about a second: the `graphify-reminders` plugin answers code-name searches through it, and
`graphify-ask` asks it structural questions. The `graphify` CLI still works without a server, at about
a minute per call on a workspace graph.

![How the graph is built and how agents reach it](diagrams/runtime-topology.svg)

See [Graph server](#graph-server) for running it.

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

## Graph server

The `graphify` CLI parses the whole graph on every call, which takes about a
minute on a large workspace graph. `graphify-serve.py` loads it once and serves
Graphify's MCP tools (`affected`, `get_node`, `get_neighbors`, `query_graph`,
`shortest_path`, `graph_stats` and the rest) over Streamable HTTP on
`127.0.0.1:7050`. A 380,000-node workspace graph takes about a minute and a half
to load and about 1.7 GB of memory; each answer then takes about a second. The
server reloads the graph after a rebuild changes `graph.json`, answering from
the previous copy until the new one is loaded, and runs at below-normal
priority.

While it runs, the server records itself in
`<scan_root>/graphify-out/.server.json` (`url`, `pid`, `graph`, `started`) and
removes the record when it exits. Clients find a server through that file, next
to the graph they would otherwise read. The server has no authentication and
listens on the loopback interface only.

Run it from the Graphify tool environment, so it imports the patched engine:

```bash
py=$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)
"$py" ~/.local/bin/graphify-serve.py        # --port, --scan-root, --log
```

Without a terminal its output goes to `~/.cache/graphify-server.log`. To start
it at logon on Windows, run `pythonw.exe` from the same folder as that Python
with the script's path, for example from a Task Scheduler task.

| Option | Default | Effect |
| --- | --- | --- |
| `--scan-root` | `GRAPHIFY_SCAN_ROOT_OVERRIDE`, then `graphify.scan_root` | Workspace whose `graphify-out/graph.json` is served. |
| `--port` | `GRAPHIFY_SERVER_PORT`, then `7050` | Loopback port. |
| `--log` | `~/.cache/graphify-server.log` | Output file when there is no terminal. |

`graphify-ask` is the shell client:

```bash
graphify-ask affected IStrategyDisabler 2   # what references it, two hops out
graphify-ask neighbors StrategyDisabler     # direct edges, with file and line
graphify-ask node StrategyDisabler          # where it is defined
graphify-ask path FailedStateFilterAttribute StrategyDisabler   # either direction
graphify-ask query "strategy disabler"      # keyword-seeded; about 20 s and noisier
```

It exits 3 when no server runs for the graph above the current folder. MCP
clients can connect to the `url` in `.server.json` directly. The
`graphify-reminders` plugin uses the same server to answer an agent's grep for a
code name before the search runs.

A workspace graph that indexes a worktree holds every file of that repository
once per checkout, so a bare name such as `StrategyDisabler` matches one node
per copy and the server answers "Ambiguous". `graphify-ask` and the plugin
resolve such names to the copy in the caller's checkout (outside every copy, the
canonical clone) and merge results across the copies, keeping lines from that
checkout and from unrelated repositories. A name defined in genuinely different
files stays ambiguous; qualify it as `path::Name`.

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
| `bin/graphify-serve.py` | Keeps the workspace graph loaded and serves it over MCP; see [Graph server](#graph-server). |
| `bin/graphify-ask`, `bin/graphify-ask.py` | Shell client for the graph server. Needs only the Python standard library. |
| `diagrams/` | PlantUML sources and rendered SVGs for the diagrams above. |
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
