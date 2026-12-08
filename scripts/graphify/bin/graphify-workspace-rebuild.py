#!/usr/bin/env python3
"""Rebuild the workspace graph; run by graphify-hook-lib.sh under its rebuild lock.

Never run this directly: the mutex lives in the shell library
(graphify_with_lock), and an unlocked rebuild can race another writer. To run
a manual rebuild through the same path, set GRAPHIFY_REBUILD_MODE and call
graphify_launch_rebuild (see scripts/graphify/README.md).

Environment:
  GRAPHIFY_WORKSPACE_PATH  workspace root (the graph is <root>/graphify-out)
  GRAPHIFY_CHANGED         newline-separated workspace-relative changed paths
  GRAPHIFY_REBUILD_MODE    auto (default), incremental or full
  GRAPHIFY_FORCE           1/true/yes lets the rebuilt graph shrink
  GRAPHIFY_REBUILD_TIMEOUT seconds before the rebuild is aborted (default 600;
                           needs SIGALRM, so it has no effect on Windows)

In auto mode the .worktree_list_changed marker asks for an incremental pass:
the manifest diff extracts a newly listed worktree in full and the ignore-rule
sweep evicts a dropped one. graphify-worktree-list.py writes it when the
managed list changes, the hooks write it when a listed directory is checked
out anew, and this script writes it when a path rebuild fails. Otherwise only the changed paths are re-extracted, which
never brings a newly listed worktree's untouched files into the graph.
"""

from __future__ import annotations

import inspect
import os
import re
import signal
import sys
import time
from pathlib import Path

MARKER = Path("graphify-out") / ".worktree_list_changed"
GRAPH = Path("graphify-out") / "graph.json"
PENDING = Path("graphify-out") / ".pending_changes"


def log(msg: str) -> None:
    print(f"[graphify-workspace] {msg}", flush=True)


def to_native(path: str) -> str:
    """Turn a Git Bash path (/c/Repositories) into a native one on Windows.

    The launcher already passes a native path; this covers a caller whose
    environment kept MSYS from converting one.
    """
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])(/.*)?$", path)
        if m:
            path = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    return path


def read_marker() -> str | None:
    try:
        return MARKER.read_text(encoding="utf-8")
    except OSError:
        return None


def clear_marker(seen: str) -> None:
    # Remove only the marker this pass acted on. A list change written while
    # the rebuild ran carries a new nonce and must survive for the next pass.
    try:
        if MARKER.read_text(encoding="utf-8") == seen:
            MARKER.unlink()
    except OSError:
        pass


def queue_paths(changed: list[Path]) -> None:
    """Append paths to graphify's queue, which its next locked rebuild drains."""
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    with open(PENDING, "a", encoding="utf-8") as fh:
        fh.write("".join(f"{os.fspath(p)}\n" for p in changed))


def keep_for_next_launch(changed: list[Path], has_incremental: bool) -> None:
    """Make sure the next launch redoes the work of a failed path rebuild.

    graphify drains .pending_changes once it holds its lock, so a run that
    then fails has used up its own paths and any that other requests queued.
    Put its own paths back, and where graphify can derive a change set, leave
    the marker: the next launch, even one with no paths, then runs an
    incremental pass, which finds the rest because a failed rebuild does not
    update graphify's manifest.
    """
    try:
        queue_paths(changed)
        if has_incremental:
            tmp = MARKER.with_name(f"{MARKER.name}.{os.getpid()}.tmp")
            tmp.write_text(f"{time.time_ns()}-{os.getpid()} retry after a failed rebuild\n",
                           encoding="utf-8")
            os.replace(tmp, MARKER)
            log("the next launch runs an incremental pass to redo this change set")
        else:
            log("queued the change set again for the next rebuild")
    except OSError as exc:
        log(f"could not keep the change set for the next launch: {exc}")


# --- graphify internals ------------------------------------------------------
# graphify has no public rebuild API, so this calls private functions in
# graphify.watch that an upgrade may rename or re-sign. These two functions
# are the only code that touches them; adapt them here when graphify changes.
# The stub in tests/test-hooks.sh mimics the same signature.


def engine_has_incremental() -> bool:
    """Whether the installed graphify can derive the change set itself."""
    from graphify.watch import _rebuild_code

    return "incremental" in inspect.signature(_rebuild_code).parameters


def engine_rebuild(*, changed: list[Path] | None = None, incremental: bool = False,
                   force: bool = False) -> bool:
    """Rebuild the graph of the current directory; True on success.

    changed re-extracts only those paths; incremental diffs the scan against
    graphify's manifest (graphify ignores it when force is set and rebuilds
    in full); neither re-extracts everything. force lets the graph shrink.
    """
    from graphify.watch import _apply_resource_limits, _rebuild_code

    _apply_resource_limits()
    kwargs: dict = {"force": force}
    if incremental:
        kwargs["incremental"] = True
    elif changed is not None:
        kwargs["changed_paths"] = changed
    return _rebuild_code(Path("."), **kwargs)


def main() -> int:
    workspace = to_native(os.environ.get("GRAPHIFY_WORKSPACE_PATH", "."))
    changed = [Path(p.strip()) for p in os.environ.get("GRAPHIFY_CHANGED", "").splitlines() if p.strip()]
    mode = os.environ.get("GRAPHIFY_REBUILD_MODE", "auto").strip().lower() or "auto"
    force = os.environ.get("GRAPHIFY_FORCE", "").lower() in ("1", "true", "yes")
    if mode not in ("auto", "incremental", "full"):
        log(f"unknown GRAPHIFY_REBUILD_MODE={mode!r}; expected auto, incremental or full")
        return 2

    has_incremental = False
    in_workspace = False
    try:
        os.chdir(workspace)
        in_workspace = True
        marker = read_marker()
        has_incremental = engine_has_incremental()
        requested = mode
        if mode == "auto":
            if marker is not None and has_incremental:
                mode = "incremental"
            elif marker is not None:
                log("the worktree list changed, but this graphify has no incremental mode; "
                    "run a full rebuild to bring the new list into the graph")
        if mode == "incremental" and not has_incremental:
            log("this graphify has no incremental mode; use GRAPHIFY_REBUILD_MODE=full")
            return 1
        if mode == "auto" and not changed:
            return 0
        if requested == "auto" and not GRAPH.is_file():
            # The first build is a manual one. A path rebuild with no graph
            # would write a graph of just these files, and graphify would
            # record the whole scan in its manifest, so that first build would
            # then find nothing to do; an incremental one would run in full.
            # The paths are queued: a first build that is running drains them
            # when it finishes.
            log(f"no graph at {workspace}/{GRAPH.as_posix()} yet; build it first with "
                f"graphify update {workspace}")
            if changed:
                try:
                    queue_paths(changed)
                    log(f"queued {len(changed)} changed path(s) for that build")
                except OSError as exc:
                    log(f"could not queue the change set: {exc}")
            return 0

        timeout = int(os.environ.get("GRAPHIFY_REBUILD_TIMEOUT", "600"))
        if timeout > 0 and hasattr(signal, "SIGALRM"):
            def _expire(*_):
                raise TimeoutError(f"rebuild exceeded {timeout}s")
            signal.signal(signal.SIGALRM, _expire)
            signal.alarm(timeout)

        if mode == "full":
            log(f"full rebuild of the workspace graph at {workspace}")
            ok = engine_rebuild(force=force)
        elif mode == "incremental":
            why = marker.split(" ", 1)[-1].strip() if marker else "requested"
            log(f"incremental rebuild of the workspace graph at {workspace} (reason: {why})")
            # The manifest diff covers this event's changed paths as well.
            ok = engine_rebuild(incremental=True, force=force)
        else:
            log(f"{len(changed)} file(s) changed; rebuilding workspace graph at {workspace}")
            ok = engine_rebuild(changed=changed, force=force)
            if not ok:
                keep_for_next_launch(changed, has_incremental)
        if ok and marker is not None and mode in ("full", "incremental"):
            clear_marker(marker)
        return 0 if ok else 1
    except Exception as exc:
        log(f"rebuild failed: {exc}")
        # An incremental pass keeps its marker until it succeeds; a path
        # rebuild needs its paths kept.
        if in_workspace and mode == "auto" and changed:
            keep_for_next_launch(changed, has_incremental)
        return 1


if __name__ == "__main__":
    sys.exit(main())
