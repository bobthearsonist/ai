#!/usr/bin/env python3
"""PreToolUse hook: answer a code-symbol search from the Graphify graph.

When an agent searches for a single code identifier (Grep, or grep/rg/git grep
in a shell command) below a directory that has a Graphify graph with a running
graph server, this asks the server which nodes reference that identifier and
adds the answer to the agent's context. The search still runs.

The hook is silent, by design, when:
- the pattern is not shaped like a code identifier (most searches are text);
- no graphify-out/graph.json exists in the search path, the working directory
  or an ancestor of either;
- that graph has no live server (graphify-out/.server.json, written by
  graphify-serve.py, is missing or names a port that does not answer);
- the graph has no node for the identifier;
- the identifier was already looked up in this session.

Every failure exits 0 with no output, so the hook never blocks a tool call.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

CONNECT_TIMEOUT = 0.3
CALL_TIMEOUT = float(os.environ.get("GRAPHIFY_ASSIST_TIMEOUT", "4"))
MAX_CONTEXT = 1800
SEARCH_COMMANDS = re.compile(r"(?:^|[\s;&|(])(grep|rg|git\s+grep)\s")
# Options of grep/rg/git grep that take a value, so their value is not the pattern.
VALUE_OPTIONS = {"-A", "-B", "-C", "-m", "-g", "-t", "-T", "-f", "--max-count", "--glob",
                 "--type", "--type-not", "--include", "--exclude", "--exclude-dir",
                 "--context", "--after-context", "--before-context"}


def identifier(pattern: str) -> str | None:
    """The code identifier a search pattern looks for, or None.

    A plain word such as `vault` or `Server` names too many things to be worth
    a lookup, so a hit needs the shape of a code name: camelCase or PascalCase
    with an inner capital, or snake_case. ALL_CAPS names are mostly settings
    and environment variables, which the graph does not model.
    """
    p = pattern.strip()
    p = re.sub(r"^(\^|\\b|\\<)+|(\$|\\b|\\>)+$", "", p)
    # Foo.Bar and Foo::Bar: the member is what the search is after.
    p = re.split(r"\\?\.|::", p)[-1]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{3,}", p):
        return None
    if p.isupper():
        return None
    camel = re.search(r"[a-z0-9][A-Z]", p) is not None
    snake = "_" in p.strip("_") and re.search(r"[a-z]", p) is not None
    return p if camel or snake else None


def shell_pattern(command: str) -> str | None:
    """The pattern of the first grep, rg or git grep in a shell command."""
    m = SEARCH_COMMANDS.search(command)
    if not m:
        return None
    rest = command[m.end():]
    rest = re.split(r"(?<![|])\|(?![|])|;|&&|\|\|", rest, maxsplit=1)[0]
    try:
        tokens = shlex.split(rest, posix=True)
    except ValueError:
        return None
    skip = False
    for tok in tokens:
        if skip:
            skip = False
            continue
        if tok in ("-e", "--regexp"):
            continue
        if tok in VALUE_OPTIONS:
            skip = True
            continue
        if tok.startswith("-"):
            continue
        return tok
    return None


def search_target(tool: str, args: dict) -> tuple[str | None, str | None]:
    """(pattern, explicit search path) for a supported search tool call."""
    if tool == "Grep":
        return str(args.get("pattern") or ""), (str(args.get("path") or "") or None)
    if tool in ("Bash", "PowerShell"):
        return shell_pattern(str(args.get("command") or "")), None
    return None, None


def find_graph(start: Path) -> Path | None:
    for d in (start, *start.parents):
        g = d / "graphify-out" / "graph.json"
        if g.is_file():
            return g
    return None


def server_for(graph: Path) -> str | None:
    """URL of the live server for this graph, read from its discovery record.

    graph.json may be a link to the workspace graph (a pointer folder), so the
    record is looked up next to the file it resolves to.
    """
    try:
        record = graph.resolve().parent / ".server.json"
        info = json.loads(record.read_text(encoding="utf-8"))
        url = str(info["url"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    u = urlparse(url)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), CONNECT_TIMEOUT):
            return url
    except OSError:
        return None


def call_tool(url: str, name: str, arguments: dict) -> str | None:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })
    try:
        with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    result = payload.get("result") or {}
    if result.get("isError"):
        return None
    texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
    return "\n".join(t for t in texts if t).strip() or None


def seen_before(session: str, symbol: str) -> bool:
    """Record the lookup; True when this session already asked about symbol."""
    state_dir = Path(tempfile.gettempdir()) / "graphify-assist"
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session or "no-session")[:80]
    state = state_dir / f"{safe}.json"
    try:
        seen = set(json.loads(state.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        seen = set()
    if symbol in seen:
        return True
    seen.add(symbol)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(sorted(seen)), encoding="utf-8")
    except OSError:
        pass
    return False


def checkout_of(path: str) -> str:
    """First folder of a graph-relative path: the repo or worktree that holds it."""
    return path.replace("\\", "/").split("/", 1)[0]


def result_lines(text: str) -> list[str]:
    """The `- Label [relation] path:Lnn` lines of an `affected` answer."""
    return [line for line in text.splitlines() if line.startswith("- ")]


def ambiguous_paths(text: str) -> list[str]:
    """Files listed by an `Ambiguous: 'X' matches N nodes` answer."""
    if not text.startswith("Ambiguous:"):
        return []
    return [line.strip() for line in text.splitlines()
            if line.startswith("  ") and not line.startswith("    ") and line.strip()]


def lookup(url: str, symbol: str, here: str | None) -> tuple[list[str], str | None]:
    """What references symbol: (result lines, checkout they were chosen for).

    A workspace graph that indexes a worktree holds every file of its repo
    twice, so a bare name usually matches one node per checkout, and graph
    edges between those twins cannot be trusted to stay in their own checkout.
    Ask about every copy, then keep the referrers in the caller's checkout (or,
    outside every copy, the shortest-named one: the canonical clone) plus those
    in unrelated repos. A name defined in genuinely different files is left
    alone: guessing between them would mislead.
    """
    text = call_tool(url, "affected", {"target": symbol, "depth": 1})
    if not text:
        return [], None
    paths = ambiguous_paths(text)
    if not paths:
        return result_lines(text), None
    copies = {checkout_of(p) for p in paths}
    if len({p.replace("\\", "/").split("/", 1)[-1] for p in paths}) != 1:
        return [], None
    mine = here if here in copies else min(copies, key=len)
    with ThreadPoolExecutor(max_workers=min(len(paths), 4)) as pool:
        answers = list(pool.map(
            lambda p: call_tool(url, "affected", {"target": f"{p}::{symbol}", "depth": 1}),
            paths[:4]))
    kept: list[str] = []
    for answer in answers:
        for line in result_lines(answer or ""):
            where = checkout_of(line.rsplit("] ", 1)[-1])
            if (where == mine or where not in copies) and line not in kept:
                kept.append(line)
    return kept, mine


def checkout_here(start: Path, graph: Path) -> str | None:
    """The top-level folder of the graph's root that start lies in, if any."""
    try:
        rel = start.resolve().relative_to(graph.parent.parent.resolve())
    except (OSError, ValueError):
        return None
    return rel.parts[0] if rel.parts else None


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    args = payload.get("tool_input")
    if not isinstance(args, dict):
        return
    pattern, path = search_target(str(payload.get("tool_name") or ""), args)
    symbol = identifier(pattern) if pattern else None
    if not symbol:
        return

    starts = []
    if path:
        p = Path(path)
        starts.append(p if p.is_dir() else p.parent)
    starts.append(Path(str(payload.get("cwd") or os.getcwd())))
    found = next(((s, g) for s, g in ((s, find_graph(s)) for s in starts) if g), None)
    if found is None:
        return
    start, graph = found
    url = server_for(graph)
    if url is None or seen_before(str(payload.get("session_id") or ""), symbol):
        return

    lines, checkout = lookup(url, symbol, checkout_here(start, graph))
    if not lines:
        return
    text = "\n".join(lines)
    if len(text) > MAX_CONTEXT:
        text = text[:MAX_CONTEXT].rsplit("\n", 1)[0] + "\n- ..."
    try:
        built = time.strftime("%Y-%m-%d %H:%M", time.localtime(graph.resolve().stat().st_mtime))
    except OSError:
        built = "unknown"
    scope = f" (the copy in {checkout}/)" if checkout else ""
    context = (
        f"Graphify graph ({graph.parent.parent.as_posix()}, built {built}): what directly "
        f"references `{symbol}`{scope}:\n{text}\n"
        "Your search still runs. The graph is structural and can miss calls made "
        "through dependency injection or reflection. For callers further out, "
        f"`graphify-ask affected {symbol} 2`; also `graphify-ask neighbors|query|path` "
        "(about a second each)."
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "additionalContext": context}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - an advisory hook must never fail the tool call
        pass
    sys.exit(0)
