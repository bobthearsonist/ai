#!/usr/bin/env python3
"""Report how often Claude Code sessions launch subagents without being asked.

Reads the local transcripts, makes no model calls, and prints counts only
unless --show-requests is given. Use --split with the time a rule went live:

    scripts/delegation-report.py --split 2026-01-31T09:00Z

Sessions are grouped by when they started, because instructions load then: a
session that was already open may still be following the old ones. A fork counts
from the start of the session it was copied from.

A turn is the work between two messages from the user, including messages sent
while the agent was working.
"""
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

AGENTS = r"(?:agents?|sub-? ?agents?|teams?|teammates)(?![-.]\w| (?:SDK|service|app|city)\b)"
COUNT = r"(?:an?|the|some|more|multiple|several|few|couple|of|another|parallel|background|separate|\d+|two|three|four|five)"
ASKED = re.compile(
    r"\bthread(?:ed|ing)?\b.{0,12}\bout\b|\bfan(?:ning)?[ -]?out\b|\bparalleli[sz]e\b|\bdelegate (?:this|that|it|them|these|the)\b"
    r"|\b(?:do|run|work|build|review|them|this|it|these|those|all|both)\b[^.?!\n]{0,20}\bin parallel\b"
    rf"|\b(?:use|using|with|spin up|spawn|launch|start)\s+(?:{COUNT}\s+){{0,3}}{AGENTS}\b",
    re.I,
)
NEGATED = re.compile(r"\b(?:don'?t|do not|no need to|without|(?<!why )not|never|stop|instead of)\s+(?:\w+\s+){0,2}$", re.I)
# Text the client adds under the user role; none of it was typed by the user.
NOT_TYPED = ("<", "Another Claude session", "[Request", "This session is being continued", "Base directory", "Caveat")


def asks_for_agents(text):
    return len(text) < 1500 and any(not NEGATED.search(text[: m.start()]) for m in ASKED.finditer(text))


def parse_time(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.astimezone()


def entry_time(entry):
    try:
        return parse_time(entry["timestamp"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def typed_text(source, content):
    """Return what the user typed, or None for text that came from elsewhere.

    `source` is the record that says who wrote it. promptSource alone is not
    enough: the desktop app logs typed prompts as "sdk", with a human origin.
    """
    origin = source.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if source.get("isMeta") or source.get("isCompactSummary") or kind not in (None, "human"):
        return None
    if source.get("promptSource") in ("sdk", "system") and kind != "human":
        return None
    if isinstance(content, list):
        content = "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str):
        return None
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S)
    # Pasted text is someone else's wording, so it can't count as a request.
    text = re.sub(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", "[pasted]", text, flags=re.S).strip()
    command = re.search(r"<command-name>(.*?)</command-name>", text, re.S)
    if command:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return f"{command[1].strip()} {args[1].strip() if args else ''}".strip()
    return None if not text or text.startswith(NOT_TYPED) else text


def read_message(entry):
    """Return (id, text) for a message from the user, including one sent mid-turn."""
    if entry.get("type") == "user":
        message = entry.get("message")
        return entry.get("uuid"), typed_text(entry, message.get("content") if isinstance(message, dict) else None)
    attachment = entry.get("attachment")
    if isinstance(attachment, dict) and attachment.get("type") == "queued_command" and attachment.get("commandMode") == "prompt":
        return attachment.get("source_uuid") or entry.get("uuid"), typed_text(attachment, attachment.get("prompt"))
    return None, None


def read_session(path):
    """Return one record per message from the user, with the work that followed it."""
    turns, turn, seen, messages = [], None, set(), set()
    for line in path.open(errors="replace"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        message_id, text = read_message(entry)
        time = entry_time(entry)
        if text and time and message_id not in messages:
            messages.add(message_id)
            turn = {"id": message_id, "time": time, "text": text, "asked": asks_for_agents(text),
                    "session": path.stem, "tools": 0, "agents": 0, "workflows": 0}
            turns.append(turn)
        elif entry.get("type") == "assistant" and turn:
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                # A streamed message is logged in several entries that repeat its blocks.
                if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("id") in seen:
                    continue
                seen.add(block.get("id"))
                turn["tools"] += 1
                turn["agents"] += block.get("name") in ("Agent", "Task")
                turn["workflows"] += block.get("name") == "Workflow"
    for t in turns:
        t["started"] = turns[0]["time"]
    return turns


def load(projects, exclude=()):
    """Read every main transcript, counting a message copied into a fork once."""
    turns = {}
    for path in projects.rglob("*.jsonl"):
        if "subagents" in path.parts or path.stem in exclude:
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
    print(f"{name}: {len({t['session'] for t in turns})} sessions, {len(turns)} messages")
    print(f"  messages that asked for agents:     {share(sum(t['asked'] for t in turns), len(turns))}")
    print(f"  long unasked turns using any agent: {share(used, len(unasked))}")
    print(f"  long unasked turns using several:   {share(several, len(unasked))}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", type=parse_time, help="compare sessions started before and after this ISO time")
    parser.add_argument("--since", type=parse_time, help="ignore messages sent before this ISO time")
    parser.add_argument("--long", type=int, default=30, help="tool calls that make a turn long (default: 30)")
    parser.add_argument("--exclude", action="append", default=[], metavar="ID", help="session ID to leave out; repeatable")
    parser.add_argument("--show-requests", action="store_true", help="also print messages that asked for agents (private)")
    parser.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects")
    args = parser.parse_args()

    turns = [t for t in load(args.projects, args.exclude) if not args.since or t["time"] >= args.since]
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
