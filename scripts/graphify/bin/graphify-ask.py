#!/usr/bin/env python3
"""Ask the running Graphify graph server a question; answers in about a second.

The graphify CLI parses the whole graph on every call, which takes about a
minute on a large workspace graph. graphify-serve.py keeps the graph loaded;
this client finds that server for the graph above the current directory (via
graphify-out/.server.json) and calls one of its tools.

Usage:
  graphify-ask affected NAME [DEPTH]   what references NAME (callers, implementers)
  graphify-ask neighbors NAME          NAME's direct neighbours with edge details
  graphify-ask node NAME               where NAME is defined, its type and degree
  graphify-ask query "QUESTION"        keyword-seeded subgraph (slower, ~20 s, and noisier)
  graphify-ask path FROM TO            shortest path between two names, either direction
  graphify-ask stats                   graph size and build information

Options (before the command):
  --url URL   server to ask (default: the one recorded next to the graph)
  --budget N  token budget for neighbors and query (default 2000)

Exit status: 0 answered, 1 the server returned an error, 3 no running server.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


def find_server(start: Path) -> tuple[str | None, Path | None]:
    for d in (start, *start.parents):
        graph = d / "graphify-out" / "graph.json"
        if graph.is_file():
            try:
                record = graph.resolve().parent / ".server.json"
                return str(json.loads(record.read_text(encoding="utf-8"))["url"]), graph
            except (OSError, ValueError, KeyError, TypeError):
                return None, graph
    return None, None


def reachable(url: str) -> bool:
    u = urlparse(url)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), 1):
            return True
    except OSError:
        return False


def call(url: str, tool: str, arguments: dict) -> tuple[bool, str]:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if "error" in payload:
        return False, str(payload["error"].get("message", payload["error"]))
    result = payload.get("result") or {}
    text = "\n".join(c.get("text", "") for c in result.get("content") or []
                     if c.get("type") == "text").strip()
    return not result.get("isError"), text


def checkout_of(path: str) -> str:
    return path.replace("\\", "/").split("/", 1)[0]


def ambiguous_paths(text: str) -> list[str]:
    """Files listed by an `Ambiguous: 'X' matches N nodes` answer."""
    if not text.startswith("Ambiguous:"):
        return []
    return [line.strip() for line in text.splitlines()
            if line.startswith("  ") and not line.startswith("    ") and line.strip()]


def location(line: str) -> str:
    """Graph-relative file of a result line (`at=path:L1` or a trailing `] path:L1`)."""
    if " at=" in line:
        return line.rsplit(" at=", 1)[-1]
    return line.rsplit("] ", 1)[-1]


def resolve_twins(url: str, tool: str, arguments: dict, key: str, text: str,
                  here: str | None) -> str | None:
    """Answer for the caller's copy of a name the workspace graph holds twice.

    A graph that indexes a worktree holds every file of its repo once per
    checkout, so a bare name matches one node per copy, and edges between the
    copies can land on the wrong twin. For affected/neighbors this asks about
    every copy and keeps the lines located in the caller's checkout (outside
    every copy, the shortest-named one, the canonical clone) or in unrelated
    repos; for node it picks that copy. None when the name is defined in
    genuinely different files.
    """
    paths = ambiguous_paths(text)
    if not paths or len({p.replace("\\", "/").split("/", 1)[-1] for p in paths}) != 1:
        return None
    copies = {checkout_of(p) for p in paths}
    mine = here if here in copies else min(copies, key=len)
    if tool in ("get_node", "shortest_path"):
        # Qualify whichever argument was ambiguous and ask again; a path has two.
        named = re.match(r"Ambiguous: '(.+?)' matches", text)
        key = next((k for k in ("label", "source", "target")
                    if named and arguments.get(k) == named.group(1)
                    and "::" not in arguments[k]), None)
        if key is None:
            return None
        chosen = next(p for p in paths if checkout_of(p) == mine)
        arguments = {**arguments, key: f"{chosen}::{arguments[key]}"}
        ok, answer = call(url, tool, arguments)
        if not ok:
            return None
        if answer.startswith("Ambiguous:"):
            return resolve_twins(url, tool, arguments, key, answer, here)
        return answer
    name = arguments[key]
    header: list[str] = []
    kept: list[str] = []
    for p in paths[:4]:
        ok, answer = call(url, tool, {**arguments, key: f"{p}::{name}"})
        for line in (answer.splitlines() if ok else []):
            if not line.lstrip().startswith(("-", "<--", "-->")):
                if not header and line.strip():
                    header.append(line)
                continue
            where = checkout_of(location(line).strip())
            if (where == mine or where not in copies) and line not in kept:
                kept.append(line)
    note = f"(the copy in {mine}/, merged across {len(copies)} indexed checkouts)"
    return "\n".join([*header[:1], note, *(kept or ["No results."])])


def checkout_here(graph: Path) -> str | None:
    try:
        rel = Path(os.getcwd()).resolve().relative_to(graph.parent.parent.resolve())
    except (OSError, ValueError):
        return None
    return rel.parts[0] if rel.parts else None


def request(argv: list[str], budget: int) -> tuple[str, dict]:
    cmd, rest = argv[0], argv[1:]
    if cmd == "affected" and len(rest) in (1, 2):
        args = {"target": rest[0]}
        if len(rest) == 2:
            args["depth"] = int(rest[1])
        return "affected", args
    if cmd == "neighbors" and len(rest) == 1:
        return "get_neighbors", {"label": rest[0], "token_budget": budget}
    if cmd == "node" and len(rest) == 1:
        return "get_node", {"label": rest[0]}
    if cmd == "query" and rest:
        return "query_graph", {"question": " ".join(rest), "token_budget": budget}
    if cmd == "path" and len(rest) == 2:
        # "How are these connected" rarely cares which way an edge points.
        return "shortest_path", {"source": rest[0], "target": rest[1], "undirected": True}
    if cmd == "stats" and not rest:
        return "graph_stats", {}
    raise ValueError(cmd)


def main(argv: list[str]) -> int:
    # Answers hold arrows, dashes and non-ASCII names; a Windows console
    # defaults to a legacy code page that cannot print them.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    url = None
    budget = 2000
    while argv and argv[0].startswith("--"):
        if argv[0] == "--url" and len(argv) > 1:
            url, argv = argv[1], argv[2:]
        elif argv[0] == "--budget" and len(argv) > 1:
            budget, argv = int(argv[1]), argv[2:]
        else:
            break
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0
    try:
        tool, arguments = request(argv, budget)
    except (ValueError, IndexError):
        print(__doc__.strip(), file=sys.stderr)
        return 2

    graph = None
    if url is None:
        url, graph = find_server(Path(os.getcwd()))
    if url is None or not reachable(url):
        where = f" for {graph.resolve()}" if graph else ""
        print(f"graphify-ask: no running graph server{where}. Start one with "
              "graphify-serve.py (see scripts/graphify/README.md), or use the slower "
              "`graphify query` / `graphify explain` CLI.", file=sys.stderr)
        return 3
    key = {"affected": "target", "get_neighbors": "label", "get_node": "label",
           "shortest_path": "source"}.get(tool)
    try:
        ok, text = call(url, tool, arguments)
        if ok and key and graph is not None and text.startswith("Ambiguous:"):
            text = resolve_twins(url, tool, arguments, key, text, checkout_here(graph)) or text
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(f"graphify-ask: {url}: {exc}", file=sys.stderr)
        return 1
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
