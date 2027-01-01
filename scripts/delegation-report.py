#!/usr/bin/env python3
"""Report how often Claude Code sessions launch subagents without being asked.

Reads the local transcripts, makes no model calls, and prints counts only
unless --show-requests is given. Use --split with the time a rule went live:

    scripts/delegation-report.py --split 2026-01-31T09:00Z

Sessions are grouped by when they started, because instructions load then: a
session that was already open may still be following the old ones.
"""
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ASKED = re.compile(
    r"\bthread(ed|ing)?\b.{0,12}\bout\b|\bfan(ning)?[ -]?out\b|\bin parallel\b"
    r"|\b(use|using|with|spin up|spawn|launch) (a |an |the |some |more )?"
    r"(teams?|agents|sub-? ?agents?|agent teams?|background agents?)\b",
    re.I,
)
# Text the client adds under the user role; none of it was typed by the user.
NOT_TYPED = ("<", "Another Claude session", "[Request", "This session is being continued", "Base directory", "Caveat")


def parse_time(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.astimezone()


def typed_text(entry):
    if entry.get("isMeta") or entry.get("isCompactSummary") or entry.get("promptSource") == "sdk":
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", content or "", flags=re.S).strip()
    return None if not text or text.startswith(NOT_TYPED) else text


def read_session(path):
    """Return one record per typed prompt, with the work that followed it."""
    turns, turn, seen = [], None, set()
    for line in path.open(errors="replace"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        if entry.get("type") == "user":
            text = typed_text(entry)
            if text and entry.get("timestamp"):
                turn = {"id": entry.get("uuid"), "time": parse_time(entry["timestamp"]), "text": text,
                        "asked": len(text) < 1500 and bool(ASKED.search(text)),
                        "session": path.stem, "tools": 0, "agents": 0, "workflows": 0}
                turns.append(turn)
        elif entry.get("type") == "assistant" and turn:
            content = (entry.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                # A streamed message is logged in several entries that repeat its blocks.
                if block.get("type") != "tool_use" or block["id"] in seen:
                    continue
                seen.add(block["id"])
                turn["tools"] += 1
                turn["agents"] += block["name"] in ("Agent", "Task")
                turn["workflows"] += block["name"] == "Workflow"
    for t in turns:
        t["started"] = turns[0]["time"]
    return turns


def load(projects):
    """Read every main transcript, counting a prompt copied into a fork once."""
    turns = {}
    for path in projects.rglob("*.jsonl"):
        if "subagents" in path.parts:
            continue
        for turn in read_session(path):
            kept = turns.get(turn["id"])
            if not kept or turn["tools"] > kept["tools"]:
                turns[turn["id"]] = turn
    return list(turns.values())


def share(part, whole):
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "0/0"


def report(name, turns, long):
    unasked = [t for t in turns if t["tools"] >= long and not t["asked"]]
    used = sum(t["agents"] + t["workflows"] > 0 for t in unasked)
    several = sum(t["agents"] > 1 or t["workflows"] > 0 for t in unasked)
    print(f"{name}: {len({t['session'] for t in turns})} sessions, {len(turns)} prompts")
    print(f"  prompts that asked for agents:      {share(sum(t['asked'] for t in turns), len(turns))}")
    print(f"  long unasked turns using any agent: {share(used, len(unasked))}")
    print(f"  long unasked turns using several:   {share(several, len(unasked))}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", type=parse_time, help="compare sessions started before and after this ISO time")
    parser.add_argument("--since", type=parse_time, help="ignore prompts sent before this ISO time")
    parser.add_argument("--long", type=int, default=30, help="tool calls that make a turn long (default: 30)")
    parser.add_argument("--exclude", action="append", default=[], metavar="ID", help="session ID to leave out; repeatable")
    parser.add_argument("--show-requests", action="store_true", help="also print prompts that asked for agents (private)")
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    args = parser.parse_args()

    turns = [t for t in load(args.projects) if t["session"] not in args.exclude
             and (not args.since or t["time"] >= args.since)]
    if args.split:
        # A session that spans the split is neither group: its later turns may follow either version.
        report("Before the split", [t for t in turns if t["time"] < args.split], args.long)
        report("Older sessions, after the split", [t for t in turns if t["started"] < args.split <= t["time"]], args.long)
        report("Sessions started after the split", [t for t in turns if t["started"] >= args.split], args.long)
    else:
        report("All sessions", turns, args.long)
    if args.show_requests:
        for t in sorted((t for t in turns if t["asked"]), key=lambda t: t["time"]):
            print(f"{t['time'].astimezone(timezone.utc):%Y-%m-%d %H:%MZ} {t['session']} {' '.join(t['text'].split())[:160]}")


if __name__ == "__main__":
    main()
