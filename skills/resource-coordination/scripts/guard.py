#!/usr/bin/env python3
"""Hook that denies a command or tool call on a registered resource the session has not claimed.

  guard.py pre-tool     PreToolUse: JSON on stdin, a decision on stdout
  guard.py session-end  SessionEnd: release everything the session holds
  guard.py check TEXT   show what a command needs

Without a ledger it does nothing. When it fails, or cannot read the ledger, it allows the call and
says so. It never claims for a session, because nothing could guarantee the release.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import words  # noqa: E402


HOST_FILE = "~/.config/agents-local/resource-coordination/registry.json"
LOG = "~/.local/state/resource-coordination/guard.log"
LOG_BYTES = 1_000_000


def enforces() -> bool:
    """Whether this copy decides. A person can name one plugin's copy, or "none", in the host file."""
    path = Path(os.environ.get("RESOURCE_COORDINATION_REGISTRY") or HOST_FILE).expanduser()
    named = json.loads(path.read_text(encoding="utf-8-sig")).get("guard") if path.is_file() else None
    if not named:
        return True
    plugin = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
    manifest = plugin / ".claude-plugin" / "plugin.json"
    own = json.loads(manifest.read_text(encoding="utf-8"))["name"] if manifest.is_file() else "resource-coordination"
    return named.casefold() == own.casefold()


def log(session: str, tool: str, needed: list, denied: bool) -> None:
    """Record a decision by type and pattern, to tune patterns with. Commands, tool arguments and the
    names read from them may hold secrets, so they stay out."""
    path = Path(os.environ.get("RESOURCE_GUARD_LOG") or LOG).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"at": ledger.now(), "session": session, "tool": tool, "denied": denied,
                                     "needs": sorted({(key.partition(":")[0], pattern) for key, pattern, _ in needed})
                                     }) + "\n")
    except OSError:
        pass


def event(payload: dict) -> tuple[str, str, dict, str]:
    """``(session, tool, arguments, folder)`` from a Claude Code or a Copilot payload."""
    arguments = payload.get("tool_input", payload.get("toolArgs"))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = {"command": arguments}
    return (str(payload.get("session_id") or payload.get("sessionId") or ""),
            str(payload.get("tool_name") or payload.get("toolName") or ""),
            arguments if isinstance(arguments, dict) else {}, str(payload.get("cwd") or ""))


def call(session: str, powershell: bool, *arguments: str) -> str:
    """A ledger call, ready to run in the shell that was denied."""
    line = [sys.executable, str(Path(ledger.__file__).resolve())]
    if os.environ.get("RESOURCE_LEDGER_ROOT"):
        line += ["--root", str(ledger.folder())]
    line += ["--session", session, *arguments]
    if powershell:
        return "& " + " ".join("'" + word.replace("'", "''") + "'" for word in line)
    return shlex.join(line)


def deny(state: dict, session: str, missing: list[str], unstarted: list[str], powershell: bool) -> str:
    kinds = dict.fromkeys(key.partition(":")[0] for key in missing + unstarted)
    lines = ["Resource guard: this changes a shared resource, so claim it first."]
    lines += [f"- {kind}: {state['types'][kind]['about']}" for kind in kinds]
    if missing:
        lines += ["Claim, run it again, and release when you are done:",
                  call(session, powershell, "claim", *missing, "--for", "<what you will do>", "--wait", "60"),
                  call(session, powershell, "release", *missing)]
        if any(key.endswith(":") and not state["types"][key[:-1]]["shared"] for key in missing):
            lines.append("(A key without a name covers every instance: the name was missing or could not be read.)")
    for key in unstarted:
        lines += ["It starts an instance. After the claim, take its place in the pool:",
                  call(session, powershell, "start", key)]
    for claim in state["claims"]:
        if any(words.overlap(claim["key"], key) for key in missing):
            owner = "You hold" if claim["session"] == session else f"Session {claim['session']} holds"
            lines.append(f"{owner} {claim['key']} ({claim['mode']}) since {claim['since']}: {claim['purpose']}")
    if shared := [kind for kind in kinds if state["types"][kind]["shared"]]:
        lines.append(f"Other sessions rely on {', '.join(shared)} without a claim. Warn them first, and again when done:")
        lines.append(call(session, powershell, "message", "<what you will change and when>"))
    lines.append("If it only mentions these words, reword it. If a pattern is wrong, change it with `register`. "
                 "Never get the same effect another way.")
    return "\n".join(lines)


def warn(session: str, text: str) -> dict | None:
    """A message for the user, once per session: a fault must not repeat on every call."""
    seen = Path(tempfile.gettempdir()) / f"resource-guard-{hashlib.sha256((session + text).encode()).hexdigest()[:20]}"
    try:
        seen.touch(exist_ok=False)
    except FileExistsError:
        return None
    except OSError:
        pass
    return {"systemMessage": f"Resource guard: {text}"}


def judge(session: str, tool: str, arguments: dict, cwd: str) -> dict | None:
    state = ledger.read(ledger.folder())
    problems: list[str] = []
    needed = words.needs(state["types"], tool, arguments, cwd, problems) if state else []
    if not needed:
        return warn(session, "; ".join(problems)) if problems else None
    if not session:
        return {"systemMessage": "Resource guard allowed a call unchecked: the hook got no session ID."}
    held = [c["key"] for c in state["claims"] if c["session"] == session and c["mode"] == "exclusive"
            and "run" not in c]  # that one is for its own command
    missing = list(dict.fromkeys(key for key, _, _ in needed if not any(words.covers(own, key) for own in held)))
    unstarted = [key for key, _, starts in needed
                 if starts and not key.endswith(":") and key not in state["instances"]]
    if not missing and not unstarted:
        return log(session, tool, needed, False)
    if problem := ledger.Ledger().usable():  # never ask for a claim that cannot be made
        return warn(session, f"off, because no session could claim. {problem}")
    log(session, tool, needed, True)
    decision = {"permissionDecision": "deny", "permissionDecisionReason": deny(
        state, session, missing, unstarted, tool.casefold() == "powershell")}
    return {**decision, "hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}  # Copilot, Claude Code


def main(argv: list[str]) -> int:
    if argv[:1] == ["check"] and len(argv) == 2:
        state = ledger.read(ledger.folder()) or ledger.EMPTY
        for key, pattern, starts in words.needs(state["types"], "Bash", {"command": argv[1]}, os.getcwd()):
            print(f"{key}{' (starts)' if starts else ''}  <- {pattern}")
        return 0
    if argv not in (["pre-tool"], ["session-end"]):
        print(__doc__)
        return 2
    session = ""
    try:
        session, tool, arguments, cwd = event(json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace")))
        if not enforces():
            return 0
        if argv == ["pre-tool"]:
            if decision := judge(session, tool, arguments, cwd):
                print(json.dumps(decision))
        elif session and ledger.read(ledger.folder()):
            ledger.Ledger(session=session).release()
    except Exception as error:  # a broken guard must never block work
        if message := warn(session, f"off. {type(error).__name__}: {error}"):
            print(json.dumps(message))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
