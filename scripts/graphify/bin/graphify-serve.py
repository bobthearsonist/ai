#!/usr/bin/env python3
"""Keep the workspace graph loaded and answer queries over local HTTP.

Loading a large workspace graph takes about a minute, and the graphify CLI pays
that cost on every query. This launcher runs graphify's MCP server over
Streamable HTTP so the graph stays in memory. The server reloads graph.json
after each rebuild and answers from the previous copy while it reloads.

It also writes <scan_root>/graphify-out/.server.json while it runs. Clients
such as the graphify-reminders plugin read that file to find the server for the
graph they resolved, so a per-repository graph without a server is never
answered from the workspace graph.

Run it with the interpreter that can import graphify, for example:

    "$(. ~/.local/bin/graphify-hook-lib.sh && graphify_detect_python)" \\
        ~/.local/bin/graphify-serve.py

Options:
  --scan-root DIR  workspace root (default: GRAPHIFY_SCAN_ROOT_OVERRIDE, then
                   graphify.scan_root in ~/ai/local.yaml)
  --host HOST      bind address (default 127.0.0.1; the server has no auth)
  --port PORT      port (default 7050, or GRAPHIFY_SERVER_PORT)
  --log PATH       append output here (default ~/.cache/graphify-server.log);
                   needed under pythonw, which has no console
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import sys
import time
from pathlib import Path

DISCOVERY = ".server.json"


def to_native(path: str) -> str:
    """Turn a Git Bash path (/c/Repositories) into C:/Repositories on Windows."""
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])(/.*)?$", path)
        if m:
            return f"{m.group(1).upper()}:{m.group(2) or '/'}"
    return path


def default_scan_root() -> str | None:
    """Mirror graphify_resolve_scan_root in graphify-hook-lib.sh."""
    override = os.environ.get("GRAPHIFY_SCAN_ROOT_OVERRIDE", "").strip()
    if override:
        return to_native(override)
    local_yaml = Path.home() / "ai" / "local.yaml"
    try:
        in_graphify = False
        for line in local_yaml.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\S", line):
                in_graphify = line.startswith("graphify:")
                continue
            m = re.match(r"^\s+scan_root:\s*['\"]?([^'\"#]+?)['\"]?\s*(?:#.*)?$", line)
            if in_graphify and m:
                return to_native(m.group(1).strip())
    except OSError:
        pass
    return None


def lower_priority() -> None:
    """Reloading the graph after a rebuild is CPU-heavy; keep it behind real work."""
    try:
        if os.name == "nt":
            import ctypes

            below_normal = 0x4000
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetPriorityClass(handle, below_normal)
        else:
            os.nice(10)
    except (OSError, AttributeError):
        pass


def redirect_output(log: Path) -> None:
    """pythonw has no console, so stdout and stderr would be None."""
    log.parent.mkdir(parents=True, exist_ok=True)
    stream = open(log, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = stream


def publish(path: Path, url: str, graph: Path) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({
        "url": url,
        "pid": os.getpid(),
        "graph": graph.as_posix(),
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }), encoding="utf-8")
    os.replace(tmp, path)


def withdraw(path: Path) -> None:
    # Remove only our own record: a second server may have replaced it.
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--scan-root")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("GRAPHIFY_SERVER_PORT", "7050")))
    p.add_argument("--log", default=str(Path.home() / ".cache" / "graphify-server.log"))
    args = p.parse_args(argv)

    if sys.stdout is None or not sys.stdout.isatty():
        redirect_output(Path(args.log))

    scan_root = args.scan_root or default_scan_root()
    if not scan_root:
        print("graphify-serve: no scan root; pass --scan-root or configure "
              "graphify.scan_root in ~/ai/local.yaml", file=sys.stderr)
        return 2
    graph = Path(to_native(scan_root)) / "graphify-out" / "graph.json"
    if not graph.is_file():
        print(f"graphify-serve: no graph at {graph}; build it first", file=sys.stderr)
        return 1

    try:
        from graphify.serve import serve_http
    except ImportError as exc:
        print(f"graphify-serve: this interpreter cannot import graphify's server ({exc}); "
              'run it with the python that has graphifyy[mcp] installed', file=sys.stderr)
        return 1

    lower_priority()
    url = f"http://{args.host}:{args.port}/mcp"
    record = graph.parent / DISCOVERY
    print(f"[graphify-serve] {time.strftime('%Y-%m-%d %H:%M:%S')} serving {graph} at {url}",
          flush=True)
    publish(record, url, graph)
    atexit.register(withdraw, record)
    # Stateless JSON responses let a client send one tools/call per request,
    # with no session to open or keep alive.
    serve_http(str(graph), host=args.host, port=args.port,
               stateless=True, json_response=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
