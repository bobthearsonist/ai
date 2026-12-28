#!/usr/bin/env python3
"""Count how the current ledger was used on this machine: which actions, and what went wrong.

  python usage.py [--root LEDGER] [FOLDER ...]    more folders to search for .jsonl session logs

It reads the ledger and the session logs of Claude Code and Copilot CLI, and writes nothing. It prints
counts, times and session IDs, never commands, keys or messages.
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import sys

LOGS = ("~/.claude/projects", "~/.copilot/session-state")
CUT = {"run", "cohort", "ready", "unready", "freeze", "thaw", "record", "note", "unregister", "adopt", "report"}
ACTION = re.compile(r"--action[ =]+[\"']?([a-z]+(?:-[a-z]+)*)")
OUTCOME = re.compile(r'outcome[\\"]*: ?[\\"]*(applied|no-effect|partial)')
CODE = re.compile(r'ok[\\"]*: ?false.{0,80}?code[\\"]*: ?[\\"]*([A-Z][A-Za-z]+)')
TRIAL = re.compile(r"[\\/]tests[\\/]|--root[ =]+\S*(?:tmp|temp|scratch)", re.I)


def parts(row: dict) -> list[dict]:
    """The tool calls and results in one line of a Claude Code or a Copilot CLI log."""
    content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    if isinstance(content, list):
        return [{"call": item.get("id"), "input": item.get("input")} if item.get("type") == "tool_use" else
                {"result": item.get("tool_use_id"), "text": json.dumps(item.get("content"))}
                for item in content if isinstance(item, dict) and item.get("type") in ("tool_use", "tool_result")]
    data = row.get("data")
    if row.get("type") == "tool.execution_start":
        return [{"call": data.get("toolCallId"), "input": data.get("arguments")}]
    if row.get("type") == "tool.execution_complete":
        return [{"result": data.get("toolCallId"), "text": json.dumps(data.get("result"))}]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default="~/.resource-ledger")
    parser.add_argument("folders", nargs="*")
    args = parser.parse_args()
    actions, codes, outcomes = collections.Counter(), collections.Counter(), collections.Counter()
    uses, seen, files = collections.defaultdict(set), set(), 0
    for folder in (*LOGS, *args.folders):
        for path in pathlib.Path(folder).expanduser().rglob("*.jsonl"):
            files += 1
            calls = set()
            session = path.stem if path.stem != "events" else path.parent.name
            with open(path, encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if "resource_room" not in line and not calls:
                        continue
                    try:
                        found = parts(json.loads(line))
                    except (ValueError, AttributeError, TypeError):
                        continue
                    for part in found:
                        if part.get("call"):
                            given = part["input"]
                            text = given.get("command") if isinstance(given, dict) else given
                            if not isinstance(text, str) or "resource_room" not in text or TRIAL.search(text) \
                                    or part["call"] in seen:  # a forked session repeats its parent's calls
                                continue
                            seen.add(part["call"])
                            calls.add(part["call"])
                            for action in ACTION.findall(text):
                                actions[action] += 1
                                if action in CUT:
                                    uses[session].add(action)
                        elif part.get("result") in calls:
                            codes.update(CODE.findall(part["text"]))
                            outcomes.update(OUTCOME.findall(part["text"]))
    print(f"{files} session logs")
    for title, counts in (("actions", actions), ("refusals", codes), ("outcomes of `run`", outcomes)):
        print(f"{title}: " + (", ".join(f"{name} {count}" for name, count in counts.most_common()) or "none"))
    print("sessions that used a part to be cut:" + ("" if uses else " none"))
    for session, names in sorted(uses.items()):
        print(f"  {session}  {', '.join(sorted(names))}")
    try:
        state = json.loads((pathlib.Path(args.root).expanduser() / "state.json").read_text(encoding="utf-8"))["data"]
        print("ledger: " + ", ".join(f"{len(state[name])} {name}" for name in (
            "types", "pools", "instances", "claims", "records", "notes", "aliases")))
        kinds = collections.Counter(pool.get("kind") for pool in state["pools"].values())
        print(f"pools by kind: {dict(kinds)}")
        print("recent events: " + ", ".join(f"{name} {count}" for name, count in collections.Counter(
            event["action"] for event in state["events"]).most_common()))
    except (OSError, ValueError, KeyError) as error:
        print(f"ledger not read: {type(error).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
