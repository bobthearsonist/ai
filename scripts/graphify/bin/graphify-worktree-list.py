#!/usr/bin/env python3
"""Regenerate the managed worktree block of the workspace .graphifyignore.

The workspace graph scans one root directory through a deny-all allowlist:
every canonical repo is re-included by name (``!platform/``), and a managed
block re-includes one linked worktree per canonical so that in-progress
branches are extracted in the same pass as the canonicals and cross-repo edges
form between them. This script rewrites only that block; everything outside it
is left byte for byte.

Selection, for each canonical re-included outside the block:

* Candidates are the canonical's linked worktrees (``git worktree list``) whose
  directory sits directly under the scan root, because a ``!name/`` re-include
  can only name a top-level directory. Worktrees nested inside a repo (for
  example ``app-a/.claude/worktrees/x``) or inside a container folder (for
  example ``fleet/app-a``) are never candidates.
* Detached-HEAD worktrees are skipped: they hold review checkouts, test fleets
  and mid-rebase states, not branch work, and fleets are created in batches
  that would otherwise all look equally fresh.
* Worktrees that git reports as prunable, or whose directory is gone, drop out.
* Activity is the timestamp of the last entry in the worktree's own HEAD
  reflog, which every commit, checkout, reset, merge and rebase appends to.
  The file's mtime is NOT used: ``git gc`` rewrites the reflogs of every
  worktree of a repo at once, and ``git status`` touches the index of any
  worktree an editor has open. When the reflog is empty the mtime of the
  worktree's HEAD file is the fallback.
* Candidates idle for longer than ``--max-age-days`` are dropped; of the rest,
  the most recently active wins (ties break by name, so output is stable).
* Hysteresis: the worktree the block lists now stays listed, while still
  eligible, until a rival's last activity is newer than its own by more than
  ``--switch-margin-min`` minutes. Without it, two sessions working in two
  worktrees of one repo would flip the entry, and force an incremental
  rebuild, on every commit. A listed worktree that is no longer eligible is
  replaced at once.

Scope (``--scope``, or ``graphify.worktree_scope`` in ~/ai/local.yaml):

* ``full`` (the default) re-includes each listed worktree whole.
* ``changed`` re-includes only what the worktree's branch changed, so the rest
  resolves to the canonical's identical copy instead of being indexed twice.
  The changed files are those that differ between the worktree's working tree
  and its merge-base with the default branch (origin/HEAD, else the canonical
  clone's HEAD), plus untracked files.
  Each maps to the nearest folder below the worktree root that holds a project
  file (``*.csproj``, ``*.sln``, ``package.json``, ``pyproject.toml``,
  ``go.mod``), else to its top-level folder, or to itself at the root. Files
  the hand-written ``**/name`` rules exclude anyway, and files whose folder is
  gone, are left out. The worktree falls back to ``full`` when nothing is left,
  when a root build file changed, when more than ``MAX_SCOPE_ENTRIES`` entries
  remain, or when git cannot produce the diff.

The block holds no timestamps, so running the script twice against the same
repos yields the same bytes, and ``--write`` leaves the file untouched when
nothing changed.

When ``--write`` changes the live file it first writes
``<scan root>/graphify-out/.worktree_list_changed``. The workspace rebuild hook
reads that marker to run an incremental pass that extracts newly listed
worktrees in full and evicts dropped ones; an ordinary hook rebuild only
re-extracts the files a commit touched.

Exit status: 0 on success, whether or not anything changed; 1 on error.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

BEGIN_PREFIX = "# --- BEGIN managed worktrees"
END_PREFIX = "# --- END managed worktrees ---"
BLOCK_HEADER = (
    "# --- BEGIN managed worktrees (regenerated; do not hand-edit) ---",
    "# Worktrees are flat siblings of their canonical clone, so the allowlist",
    "# above does not match them by name. Re-including the active ones puts",
    "# in-flight branch content in the same single extraction pass as the",
    "# canonicals, which is the only way cross-repo edges between them form.",
    "# One per canonical, most recently active; stale entries just add bulk.",
    "# Written by graphify-worktree-list.py; run it with --help for the rule.",
)
BLOCK_FOOTER = END_PREFIX
MARKER_NAME = ".worktree_list_changed"
DEFAULT_MAX_AGE_DAYS = 14.0
DEFAULT_SWITCH_MARGIN_MIN = 60.0
SCOPES = ("full", "changed")
DEFAULT_SCOPE = "full"
# Past this many entries a changed scope saves little, and graphify tests every
# ignore rule against every path it scans.
MAX_SCOPE_ENTRIES = 50
PROJECT_FILES = ("*.csproj", "*.sln", "package.json", "pyproject.toml", "go.mod")
# A change to one of these at the worktree root can alter how every project
# builds, so the whole worktree is indexed. Version pins (Directory.Packages.props,
# global.json, nuget.config) are left out: they change no source file, and a pin
# bump is the most common root change.
ROOT_BUILD_FILES = (*PROJECT_FILES, "Directory.Build.props", "Directory.Build.targets")
# Scope entries are written into ignore rules verbatim; a path with glob
# characters would match more than itself.
UNSAFE_PATH_RE = re.compile(r"[*?\[\]\\]|^\s|\s$|/\s|\s/")

# A plain top-level re-include such as "!platform/". Anything with glob
# characters or a nested path is not a canonical repo name.
CANONICAL_RE = re.compile(r"^!([^/*?\[\]!#\s][^/*?\[\]]*)/\s*$")
# The fields of a reflog line before the message:
# "<old> <new> <name> <email> <epoch> <tz>\t<message>"
REFLOG_TS_RE = re.compile(r"> (\d+) [+-]\d{4}(?:\t|$)")

# Repo-local variables (`git rev-parse --local-env-vars`). A git hook runs with
# some of these set for the repo that fired it; inherited by `git -C <other>`
# they would point the call at the wrong repository.
GIT_LOCAL_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)


class RegenError(Exception):
    pass


@dataclass
class Candidate:
    canonical: str
    name: str
    path: str
    activity: float | None = None
    activity_source: str = ""
    skip: str = ""
    # Folders ("src/app/") and root files to re-include; None means the whole worktree.
    scope: list[str] | None = None
    scope_note: str = ""


@dataclass
class Selection:
    picks: dict[str, Candidate] = field(default_factory=dict)
    candidates: list[Candidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # canonical -> the more recent rival the listed worktree was kept over
    held: dict[str, Candidate] = field(default_factory=dict)


# --- paths ---------------------------------------------------------------------

def to_native(path: str) -> str:
    """Turn a Git Bash path (/c/Repositories) into a native one on Windows."""
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])(/.*)?$", path)
        if m:
            path = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    return path


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def local_setting(key: str) -> str | None:
    """Read graphify.<key> from ~/ai/local.yaml; None when absent or unreadable."""
    local_yaml = Path.home() / "ai" / "local.yaml"
    try:
        in_graphify = False
        for line in local_yaml.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\S", line):
                in_graphify = line.startswith("graphify:")
                continue
            m = re.match(rf"^\s+{key}:\s*['\"]?([^'\"#]+?)['\"]?\s*(?:#.*)?$", line)
            if in_graphify and m:
                return m.group(1).strip()
    except OSError:
        pass
    return None


def default_scan_root() -> str:
    """Mirror graphify_resolve_scan_root in graphify-hook-lib.sh."""
    override = os.environ.get("GRAPHIFY_SCAN_ROOT_OVERRIDE", "").strip()
    if override:
        return to_native(override)
    scan_root = local_setting("scan_root")
    if scan_root:
        return to_native(scan_root)
    raise RegenError(
        "scan_root is not configured; pass --scan-root, set "
        "GRAPHIFY_SCAN_ROOT_OVERRIDE, or configure graphify.scan_root in ~/ai/local.yaml"
    )


# --- .graphifyignore -------------------------------------------------------------

def split_block(text: str) -> tuple[list[str], list[str] | None, list[str]]:
    """Split ignore-file text into (before, block, after) lists of lines.

    Lines keep their own line endings. ``block`` is None when the file has no
    managed block. Raises RegenError when the markers are malformed, because
    guessing where a damaged block ends could delete hand-written rules.
    """
    lines = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if line.startswith(BEGIN_PREFIX)]
    ends = [i for i, line in enumerate(lines) if line.startswith(END_PREFIX)]
    if not begins and not ends:
        return lines, None, []
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise RegenError(
            f"managed block markers are malformed ({len(begins)} BEGIN, {len(ends)} END); "
            "fix the file by hand before regenerating"
        )
    b, e = begins[0], ends[0]
    return lines[:b], lines[b:e + 1], lines[e + 1:]


def canonical_names(before: list[str], after: list[str]) -> list[str]:
    names: list[str] = []
    for line in (*before, *after):
        m = CANONICAL_RE.match(line.strip())
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return names


def scope_rules(name: str, scope: list[str]) -> list[str]:
    """Rules that narrow the re-included worktree <name>/ to the scope's entries.

    graphify, like git, cannot re-include a path below an excluded folder, so a
    bare !/name/src/app/ brings nothing back. Instead each level is opened in
    turn: deny everything in it, then re-include the next step down. ``scope``
    must be sorted and hold no entry below another.
    """
    rules = [f"/{name}/*"]
    opened: set[str] = set()
    for entry in scope:
        parts = entry.rstrip("/").split("/")
        for i in range(1, len(parts)):
            level = "/".join(parts[:i])
            if level not in opened:
                opened.add(level)
                rules += [f"!/{name}/{level}/", f"/{name}/{level}/*"]
        rules.append(f"!/{name}/{entry}")
    return rules


def render_block(entries: list[str], newline: str, scopes: dict[str, list[str]] | None = None) -> str:
    lines = [*BLOCK_HEADER]
    for e in entries:
        lines.append(f"!{e}/")
        if scopes and scopes.get(e):
            lines += scope_rules(e, scopes[e])
    lines.append(BLOCK_FOOTER)
    return newline.join(lines) + newline


def render_file(base_text: str, entries: list[str], scopes: dict[str, list[str]] | None = None) -> str:
    newline = "\r\n" if "\r\n" in base_text else "\n"
    before, block, after = split_block(base_text)
    new_block = render_block(entries, newline, scopes)
    if block is None:
        head = "".join(before)
        if head and not head.endswith(("\n", "\r")):
            head += newline
        return head + newline + new_block
    return "".join(before) + new_block + "".join(after)


def block_entries(text: str) -> list[str]:
    _, block, _ = split_block(text)
    out = []
    for line in block or []:
        m = CANONICAL_RE.match(line.strip())
        if m:
            out.append(m.group(1))
    return out


def hand_excludes(lines: list[str]) -> tuple[list[str], list[str]]:
    """Name globs of the hand-written ``**/name/`` and ``**/name`` rules: (folders, files)."""
    folders: list[str] = []
    files: list[str] = []
    for line in lines:
        m = re.match(r"^\*\*/([^/!#\s][^/]*?)(/?)\s*$", line.strip())
        if m:
            (folders if m.group(2) else files).append(m.group(1))
    return folders, files


# --- selection -------------------------------------------------------------------

def git_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in GIT_LOCAL_ENV:
        env.pop(key, None)
    return env


def list_worktrees(repo: str) -> list[dict[str, str]]:
    proc = subprocess.run(
        ["git", "-C", repo, "worktree", "list", "--porcelain"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=git_env(), timeout=60,
    )
    if proc.returncode != 0:
        raise RegenError(f"git worktree list failed in {repo}: {proc.stderr.strip()}")
    records = []
    for chunk in proc.stdout.replace("\r\n", "\n").strip().split("\n\n"):
        rec: dict[str, str] = {}
        for line in chunk.splitlines():
            key, _, value = line.partition(" ")
            rec[key] = value
        if "worktree" in rec:
            records.append(rec)
    return records


def worktree_gitdir(worktree: str) -> str | None:
    """Read the per-worktree git dir from the worktree's ``.git`` file."""
    try:
        content = Path(worktree, ".git").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.match(r"\s*gitdir:\s*(.+?)\s*$", content, re.M)
    if not m:
        return None
    gitdir = m.group(1)
    if not os.path.isabs(gitdir):
        gitdir = os.path.normpath(os.path.join(worktree, gitdir))
    return gitdir


def last_reflog_time(reflog: str) -> float | None:
    try:
        with open(reflog, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 16384))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        m = REFLOG_TS_RE.search(line)
        if m:
            return float(m.group(1))
    return None


def activity_of(worktree: str) -> tuple[float | None, str]:
    gitdir = worktree_gitdir(worktree)
    if gitdir is None:
        return None, "no readable .git file"
    ts = last_reflog_time(os.path.join(gitdir, "logs", "HEAD"))
    if ts is not None:
        return ts, "reflog"
    try:
        return os.stat(os.path.join(gitdir, "HEAD")).st_mtime, "HEAD mtime"
    except OSError:
        return None, "no HEAD"


def select(scan_root: str, canonicals: list[str], max_age_days: float, now: float,
           listed: frozenset[str] = frozenset(), switch_margin_s: float = 0.0) -> Selection:
    """Pick one worktree per canonical.

    ``listed`` holds the casefolded names the managed block lists now; one of
    them that is still eligible keeps its place unless the best rival is more
    than ``switch_margin_s`` seconds more recent.
    """
    sel = Selection()
    try:
        on_disk = {os.path.normcase(n): n for n in os.listdir(scan_root)}
    except OSError as exc:
        raise RegenError(f"cannot list scan root {scan_root}: {exc}") from exc
    cutoff = now - max_age_days * 86400

    for canonical in canonicals:
        repo = os.path.join(scan_root, canonical)
        if not os.path.isdir(repo):
            sel.notes.append(f"{canonical}: not found under the scan root; skipped")
            continue
        try:
            records = list_worktrees(repo)
        except (RegenError, OSError, subprocess.SubprocessError) as exc:
            sel.notes.append(f"{canonical}: {exc}; skipped")
            continue
        if not records or not same_path(records[0]["worktree"], repo):
            # The directory is itself a linked worktree of another repo; its
            # worktree list belongs to that repo, not to this canonical.
            sel.notes.append(f"{canonical}: is not the main checkout of its repository; skipped")
            continue

        for rec in records[1:]:
            path = to_native(rec["worktree"])
            cand = Candidate(canonical=canonical, name=os.path.basename(os.path.normpath(path)), path=path)
            sel.candidates.append(cand)
            if "bare" in rec:
                cand.skip = "bare"
            elif "prunable" in rec or not os.path.isdir(path):
                cand.skip = "missing"
            elif not same_path(os.path.dirname(os.path.normpath(path)), scan_root):
                cand.skip = "nested"
            elif "detached" in rec:
                cand.skip = "detached"
            if cand.skip:
                continue
            # Use the directory's on-disk spelling: graphify matches the
            # re-include against what it reads from the file system.
            cand.name = on_disk.get(os.path.normcase(cand.name), cand.name)
            cand.activity, cand.activity_source = activity_of(path)
            if cand.activity is None:
                cand.skip = cand.activity_source
            elif cand.activity < cutoff:
                cand.skip = "idle"
            if cand.skip:
                continue
            best = sel.picks.get(canonical)
            if (
                best is None
                or cand.activity > best.activity
                or (cand.activity == best.activity and cand.name.casefold() < best.name.casefold())
            ):
                sel.picks[canonical] = cand

        best = sel.picks.get(canonical)
        incumbents = [c for c in sel.candidates
                      if c.canonical == canonical and not c.skip and c.name.casefold() in listed]
        if best is not None and incumbents and best not in incumbents:
            incumbent = max(incumbents, key=lambda c: c.activity)
            if best.activity - incumbent.activity <= switch_margin_s:
                sel.picks[canonical] = incumbent
                sel.held[canonical] = best
    return sel


# --- scope -----------------------------------------------------------------------

def git_out(repo: str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=git_env(), timeout=120,
    )
    if proc.returncode != 0:
        raise RegenError(f"git {args[0]} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout


def changed_files(canonical_dir: str, worktree: str) -> list[str]:
    """Files the worktree's branch changed, as worktree-relative paths.

    The base is the merge-base with the default branch as origin names it
    (origin/HEAD), else with the canonical clone's HEAD. Not the canonical's
    HEAD first: a canonical clone that lags origin would fold every upstream
    change since its last pull into the set. Committed, staged, unstaged and
    untracked changes all count.
    """
    try:
        base = git_out(canonical_dir, "rev-parse", "--verify", "-q", "refs/remotes/origin/HEAD").strip()
    except RegenError:
        base = git_out(canonical_dir, "rev-parse", "HEAD").strip()
    fork = git_out(worktree, "merge-base", "HEAD", base).strip()
    out = git_out(worktree, "diff", "--name-only", "--no-renames", "-z", fork, "--")
    out += git_out(worktree, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted({p for p in out.split("\0") if p})


def scope_entry(worktree: str, rel: str, has_project: dict[str, bool]) -> str:
    """The nearest folder above ``rel`` and below the root holding a project file;
    else ``rel``'s top-level folder, or ``rel`` itself at the root."""
    parts = rel.split("/")
    for i in range(len(parts) - 1, 0, -1):
        folder = "/".join(parts[:i])
        if folder not in has_project:
            try:
                names = os.listdir(os.path.join(worktree, folder))
            except OSError:
                names = []
            has_project[folder] = any(fnmatch.fnmatch(n, g) for n in names for g in PROJECT_FILES)
        if has_project[folder]:
            return folder + "/"
    return parts[0] + "/" if len(parts) > 1 else parts[0]


def worktree_scope(canonical_dir: str, worktree: str,
                   excludes: tuple[list[str], list[str]]) -> tuple[list[str] | None, str]:
    """(entries to re-include, reason); entries is None for the whole worktree."""
    try:
        changed = changed_files(canonical_dir, worktree)
    except (RegenError, OSError, subprocess.SubprocessError) as exc:
        return None, f"no diff ({exc})"
    if not changed:
        return None, "no changes"
    folder_globs, file_globs = excludes
    has_project: dict[str, bool] = {}
    picked: set[str] = set()
    for rel in changed:
        parts = rel.split("/")
        if len(parts) == 1 and any(fnmatch.fnmatch(rel, g) for g in ROOT_BUILD_FILES):
            return None, f"root build file {rel} changed"
        if (any(fnmatch.fnmatch(p, g) for p in parts[:-1] for g in folder_globs)
                or any(fnmatch.fnmatch(parts[-1], g) for g in file_globs)):
            continue  # the canonical's copy is not indexed either
        if not os.path.isdir(os.path.join(worktree, *parts[:-1])):
            continue  # its whole folder was deleted; nothing is left to index
        entry = scope_entry(worktree, rel, has_project)
        if os.path.exists(os.path.join(worktree, entry)):
            picked.add(entry)
    scope: list[str] = []
    for entry in sorted(picked):
        if not any(entry.startswith(k) for k in scope if k.endswith("/")):
            scope.append(entry)
    if not scope:
        return None, "no indexable changes"
    if len(scope) > MAX_SCOPE_ENTRIES:
        return None, f"{len(scope)} changed entries, over {MAX_SCOPE_ENTRIES}"
    unsafe = next((e for e in scope if UNSAFE_PATH_RE.search(e)), None)
    if unsafe:
        return None, f"path {unsafe!r} cannot be written as a plain rule"
    return scope, f"{len(scope)} changed entr{'y' if len(scope) == 1 else 'ies'}"


def apply_scope(sel: Selection, scan_root: str, excludes: tuple[list[str], list[str]]) -> None:
    for pick in sel.picks.values():
        pick.scope, pick.scope_note = worktree_scope(
            os.path.join(scan_root, pick.canonical), pick.path, excludes)


# --- writing ---------------------------------------------------------------------

def atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        # A reader holding the file open makes Windows refuse the rename for a
        # moment; graphify only reads it briefly, so retry instead of failing.
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.25)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_text(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


# --- CLI -------------------------------------------------------------------------

def age_text(ts: float | None, now: float) -> str:
    if ts is None:
        return "-"
    days = (now - ts) / 86400
    return f"{days:.1f}d" if days >= 1 else f"{days * 24:.1f}h"


def report(sel: Selection, now: float, explain: bool, out) -> None:
    for canonical, pick in sorted(sel.picks.items(), key=lambda kv: kv[1].name.casefold()):
        others = [c for c in sel.candidates if c.canonical == canonical and c is not pick]
        print(f"  {canonical:16s} -> {pick.name}  ({age_text(pick.activity, now)} ago, {pick.activity_source}; "
              f"{len(others)} other worktree(s))", file=out)
        if pick.scope_note:
            kind = "changed" if pick.scope else "full"
            print(f"  {'':16s}    scope: {kind}, {pick.scope_note}", file=out)
        rival = sel.held.get(canonical)
        if rival is not None:
            lead_min = (rival.activity - pick.activity) / 60
            print(f"  {'':16s}    kept: {rival.name} is only {lead_min:.0f} min more recent, "
                  "inside the switch margin", file=out)
    without = sorted({c.canonical for c in sel.candidates} - set(sel.picks))
    if without:
        print(f"  no active worktree: {', '.join(without)}", file=out)
    skipped: dict[str, int] = {}
    for c in sel.candidates:
        if c.skip:
            skipped[c.skip] = skipped.get(c.skip, 0) + 1
    if skipped:
        print("  skipped: " + ", ".join(f"{n} {k}" for k, n in sorted(skipped.items())), file=out)
    for note in sel.notes:
        print(f"  note: {note}", file=out)
    if explain:
        for c in sorted(sel.candidates, key=lambda c: (c.canonical.casefold(), c.name.casefold())):
            if sel.picks.get(c.canonical) is c:
                status = "PICK"
            elif sel.held.get(c.canonical) is c:
                status = "margin"
            else:
                status = c.skip or "older"
            print(f"    {c.canonical:16s} {status:8s} {age_text(c.activity, now):>7s}  {c.path}", file=out)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Regenerate the managed worktree block of the workspace .graphifyignore.",
        epilog="The selection rule is described at the top of this file.",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="print the block and the selection; write nothing (the default)")
    mode.add_argument("--write", action="store_true",
                      help="rewrite the managed block when it differs")
    p.add_argument("--scan-root", help="workspace root (default: GRAPHIFY_SCAN_ROOT_OVERRIDE, "
                   "then graphify.scan_root in ~/ai/local.yaml)")
    p.add_argument("--ignore-file", help="ignore file to read (default: <scan root>/.graphifyignore)")
    p.add_argument("--template", help="take everything outside the managed block from this file "
                   "instead of the ignore file")
    p.add_argument("--output", help="write here instead of the ignore file; no change marker is written")
    p.add_argument("--marker", help="change marker to write when the file changes (default: "
                   f"<scan root>/graphify-out/{MARKER_NAME} when writing the live file)")
    p.add_argument("--max-age-days", type=float,
                   default=float(os.environ.get("GRAPHIFY_WORKTREE_MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS)),
                   help=f"drop worktrees idle longer than this (default {DEFAULT_MAX_AGE_DAYS:g}, "
                   "or GRAPHIFY_WORKTREE_MAX_AGE_DAYS)")
    p.add_argument("--switch-margin-min", type=float,
                   default=float(os.environ.get("GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN", DEFAULT_SWITCH_MARGIN_MIN)),
                   help="keep the listed worktree until a rival is this many minutes more recent "
                   f"(default {DEFAULT_SWITCH_MARGIN_MIN:g}, or GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN)")
    p.add_argument("--scope", choices=SCOPES,
                   help="re-include each listed worktree whole, or only the folders its branch "
                   f"changed (default: graphify.worktree_scope in ~/ai/local.yaml, else {DEFAULT_SCOPE})")
    p.add_argument("--explain", action="store_true", help="list every candidate and why it was or was not picked")
    p.add_argument("--quiet", action="store_true", help="with --write, print only when the file changes")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        scan_root = to_native(args.scan_root) if args.scan_root else default_scan_root()
        scan_root = os.path.normpath(scan_root)
        ignore_file = Path(to_native(args.ignore_file)) if args.ignore_file else Path(scan_root, ".graphifyignore")
        target = Path(to_native(args.output)) if args.output else ignore_file
        now = time.time()
        live_text = read_text(ignore_file)
        base_text = read_text(Path(to_native(args.template))) if args.template else live_text
        before, _, after = split_block(base_text)
        canonicals = canonical_names(before, after)
        if not canonicals:
            raise RegenError(f"no canonical re-includes found in {args.template or ignore_file}")
        # The incumbents come from the block as it stands on disk, also when
        # --template supplies the rest of the file.
        try:
            live_entries = block_entries(live_text)
        except RegenError:
            if not args.template:
                raise
            print(
                "graphify-worktree-list: warning: live managed block is malformed; "
                "ignoring its incumbent entries because --template was supplied",
                file=sys.stderr,
            )
            live_entries = []
        listed = frozenset(n.casefold() for n in live_entries)
        scope = args.scope or local_setting("worktree_scope") or DEFAULT_SCOPE
        if scope not in SCOPES:
            raise RegenError(f"graphify.worktree_scope is {scope!r}; expected one of {', '.join(SCOPES)}")
        sel = select(scan_root, canonicals, args.max_age_days, now,
                     listed=listed, switch_margin_s=max(args.switch_margin_min, 0.0) * 60)
        if scope == "changed":
            apply_scope(sel, scan_root, hand_excludes([*before, *after]))
        entries = sorted((c.name for c in sel.picks.values()), key=str.casefold)
        scopes = {c.name: c.scope for c in sel.picks.values() if c.scope}
        new_text = render_file(base_text, entries, scopes)
    except (RegenError, OSError, UnicodeDecodeError) as exc:
        print(f"graphify-worktree-list: {exc}", file=sys.stderr)
        return 1

    if not args.write:
        print(f"# scan root: {scan_root}  (max age {args.max_age_days:g} days, "
              f"switch margin {args.switch_margin_min:g} min, scope {scope})", file=sys.stderr)
        report(sel, now, args.explain, sys.stderr)
        sys.stdout.write(render_block(entries, "\n", scopes))
        return 0

    current_text = live_text if target == ignore_file else (read_text(target) if target.exists() else "")
    if new_text == current_text:
        if not args.quiet:
            print(f"graphify-worktree-list: unchanged ({len(entries)} worktree(s))")
        if args.explain:
            report(sel, now, True, sys.stderr)
        return 0

    if target == ignore_file:
        old_entries = set(live_entries)
    elif current_text:
        try:
            old_entries = set(block_entries(current_text))
        except RegenError:
            if not args.template:
                raise
            print(
                "graphify-worktree-list: warning: output managed block is malformed; "
                "treating its incumbent entries as empty because --template was supplied",
                file=sys.stderr,
            )
            old_entries = set()
    else:
        old_entries = set()
    added = sorted(set(entries) - old_entries, key=str.casefold)
    removed = sorted(old_entries - set(entries), key=str.casefold)
    summary = (" ".join([*(f"+{n}" for n in added), *(f"-{n}" for n in removed)])
               or "worktree scope or block format changed")

    marker = None
    if args.marker:
        marker = Path(to_native(args.marker))
    elif not args.output and Path(scan_root, "graphify-out").is_dir():
        marker = Path(scan_root, "graphify-out", MARKER_NAME)
    try:
        if marker is not None:
            # Written before the ignore file, so a crash in between costs one
            # redundant incremental pass rather than a list the graph never
            # catches up with. The nonce lets the rebuild clear exactly the
            # marker it acted on and keep one written while it ran.
            stamp = f"{time.time_ns()}-{os.getpid()} {summary}\n"
            atomic_write(marker, stamp.encode("utf-8"))
        atomic_write(target, new_text.encode("utf-8"))
    except OSError as exc:
        print(f"graphify-worktree-list: write failed: {exc}", file=sys.stderr)
        return 1
    print(f"graphify-worktree-list: updated {target}: {summary}")
    if args.explain:
        report(sel, now, True, sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
