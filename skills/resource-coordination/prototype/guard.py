#!/usr/bin/env python3
"""Hook that denies a command or tool call on a registered resource the session has not claimed.

  guard.py pre-tool     PreToolUse: JSON on stdin, a decision on stdout
  guard.py session-end  SessionEnd: release everything the session holds
  guard.py check TEXT   show what a command needs

Without a ledger it does nothing. When it fails, or cannot read the ledger, it allows the call and
says so. It never claims for a session, because nothing could guarantee the release.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import words  # noqa: E402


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
        lines.append(f"Other sessions rely on {', '.join(shared)} without a claim: warn them through your client first.")
    lines.append("If it only mentions these words, reword it. If a pattern is wrong, change it with `register --replace`. "
                 "Never get the same effect another way.")
    return "\n".join(lines)


def judge(session: str, tool: str, arguments: dict, cwd: str) -> dict | None:
    state = ledger.read(ledger.folder())
    needed = words.needs(state["types"], tool, arguments, cwd) if state else []
    if not needed:
        return None
    if not session:
        return {"systemMessage": "Resource guard allowed a call unchecked: the hook got no session ID."}
    held = [c["key"] for c in state["claims"] if c["session"] == session and c["mode"] == "exclusive"]
    missing = list(dict.fromkeys(key for key, _, _ in needed if not any(words.covers(own, key) for own in held)))
    unstarted = [key for key, _, starts in needed
                 if starts and not key.endswith(":") and key not in state["instances"]]
    if not missing and not unstarted:
        return None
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
    try:
        session, tool, arguments, cwd = event(json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace")))
        if argv == ["pre-tool"]:
            if decision := judge(session, tool, arguments, cwd):
                print(json.dumps(decision))
        elif session and ledger.read(ledger.folder()):
            ledger.Ledger(session=session).release()
    except Exception as error:  # a broken guard must never block work
        print(json.dumps({"systemMessage": f"Resource guard is off: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
