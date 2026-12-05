#!/usr/bin/env python3
"""Registry-driven hook that checks tool calls against the resource coordinator.

A per-machine registry lists shared resources and the command patterns that
act on them. Before a matching tool call runs, the guard checks the coordinator
ledger for the access the rule requires from the calling harness session:

  claim   (Guard mode)  an exclusive claim on the resource and everything it contains
  holder  (Turn mode)   an active runtime use or the prepared turn on the target
  route   (Turn mode)   the prepared turn; otherwise the coordinator performs the action

Without that access it denies the call with the exact coordinator commands to
run. A `claim` rule lets the same command through when it is retried soon after
a denial, so a false match costs one retry; `holder`, `route` and `strict`
rules deny until the access is held.

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: cancel queued requests, release manual claims, leave.
  check        Show which registry rules a command would trigger.

Design rules:
  - No registry file means no rules and no effect.
  - Never create the coordinator root: the ledger is read only when state.json exists.
  - Fail open: when the guard or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
COORDINATOR = HERE / "resource_room.py"
DEFAULT_REGISTRY = Path.home() / ".config" / "agents-local" / "resource-coordination" / "registry.json"
DEFAULT_ROOT = Path.home() / ".resource-rooms"
DEFAULT_LOG = Path.home() / ".local" / "state" / "resource-coordination" / "guard.log"
LEDGER_TIMEOUT = 6
RETRY_WINDOW = 600          # seconds a denied command may be retried
MARKER_MAX_AGE = 86400      # markers older than this are deleted
FLAGS = re.IGNORECASE | re.DOTALL
COORDINATOR_CALL = re.compile(r"^\s*(?:\S*/)?(?:python[\d.]*|py)(?:\.exe)?(?:\s+-\S+)*\s+\S*resource_room\.py\b", FLAGS)
CD = re.compile(r"^\s*(?:cd|pushd)\s+(?P<path>\"[^\"]*\"|'[^']*'|\S+)\s*$")


class Rule:
    def __init__(self, resource: dict, rule: dict):
        self.resource = resource
        self.rule = rule
        self.id = rule["id"]
        self.mode = rule.get("mode") or ("holder" if resource.get("mode") == "turn" else "claim")
        self.strict = rule.get("strict", self.mode != "claim")
        self.keys = [resource["key"], *resource.get("contains", [])]
        self.target = rule.get("target") or resource.get("target")


def registry_path() -> Path:
    override = os.environ.get("RESOURCE_COORDINATION_REGISTRY")
    return Path(override).expanduser() if override else DEFAULT_REGISTRY


def load_registry() -> dict | None:
    path = registry_path()
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as handle:
        registry = json.load(handle)
    if not isinstance(registry, dict) or not isinstance(registry.get("resources"), list):
        raise ValueError(f"{path}: expected an object with a 'resources' list")
    return registry


def root_path(registry: dict) -> Path:
    override = os.environ.get("RESOURCE_ROOMS_ROOT")
    return Path(override or registry.get("root") or DEFAULT_ROOT).expanduser()


def split_command(command: str) -> list[str]:
    """Split a shell command on unquoted ; & | and newlines, so each part is judged alone."""
    parts, current, quote, i = [], [], None, 0
    while i < len(command):
        char = command[i]
        if quote:
            current.append(char)
            if char == "\\" and quote == '"' and i + 1 < len(command):
                current.append(command[i + 1])
                i += 1
            elif char == quote:
                quote = None
        elif char in "'\"":
            quote = char
            current.append(char)
        elif char == "\\" and i + 1 < len(command):
            current.append(command[i:i + 2])
            i += 1
        elif char in ";&|\n":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
        i += 1
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def command_units(tool_name: str, tool_input: dict, cwd: str) -> list[tuple[str, str]]:
    """Return (text, cwd) pairs to match: one per command part, or the whole JSON input."""
    command = tool_input.get("command")
    if not isinstance(command, str):
        return [(json.dumps(tool_input, sort_keys=True), cwd)]
    units = []
    for part in split_command(command):
        moved = CD.match(part)
        if moved:
            path = moved.group("path").strip("'\"")
            cwd = path if path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", path) else f"{cwd}/{path}"
            continue
        units.append((part, cwd))
    return units


def search(pattern: str, text: str) -> bool:
    return re.search(pattern, text, FLAGS) is not None


def matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[tuple[Rule, str]]:
    """Return (rule, matched text) pairs that this tool call triggers."""
    matches, seen = [], set()
    for text, where in command_units(tool_name, tool_input, cwd):
        if COORDINATOR_CALL.search(text) or any(search(p, text) for p in registry.get("ignore", [])):
            continue
        context = f"{text}\n# cwd: {where}" if where else text
        for resource in registry["resources"]:
            for raw in resource.get("rules", []):
                if raw["id"] in seen or not re.fullmatch(raw.get("tool", "Bash|PowerShell|Monitor"), tool_name, FLAGS):
                    continue
                if not all(search(p, context) for p in raw.get("all", [])):
                    continue
                if any(search(p, text) for p in raw.get("none", [])):
                    continue
                seen.add(raw["id"])
                matches.append((Rule(resource, raw), text))
    return matches


def inspect_ledger(root: Path) -> tuple[dict | None, dict, str | None]:
    """Return (state, flags, problem). A missing ledger is an empty state, not a problem."""
    if not (root / "state.json").is_file():
        return {"sessions": [], "claims": [], "requests": [], "runtime": {}}, {}, None
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", "inspect"],
            capture_output=True, text=True, timeout=LEDGER_TIMEOUT,
        )
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return None, {}, f"the coordinator ledger could not be read ({type(error).__name__})"
    if not envelope.get("ok"):
        code = envelope.get("code") or f"exit {completed.returncode}"
        return None, {}, f"the coordinator refused inspect ({code}: {envelope.get('message', '')})"
    data = envelope["data"]
    flags = {k: data.get(k) for k in ("bootMismatch", "recoveryRequired") if data.get(k)}
    return data["state"], flags, None


def my_sessions(state: dict, client_session: str) -> set[str]:
    return {s["id"] for s in state.get("sessions", [])
            if s.get("clientSession") == client_session and not s.get("left")}


def claim_keys(claim: dict) -> dict[str, str]:
    return {r["identity"].casefold(): r["mode"] for r in claim.get("resources", []) if r.get("kind") == "key"}


def held_keys(state: dict, mine: set[str], mode: str) -> set[str]:
    held = set()
    for claim in state.get("claims", []):
        if claim.get("owner") in mine:
            held |= {key for key, m in claim_keys(claim).items() if m == mode}
    return held


def has_access(rule: Rule, state: dict, mine: set[str]) -> bool:
    runtime = state.get("runtime") or {}
    turn = runtime.get("turn") or {}
    on_target = (lambda item: rule.target is None or item.get("targetId") == rule.target)
    holds_turn = turn.get("owner") in mine and on_target(turn)
    if rule.mode == "route":
        return holds_turn
    if rule.mode == "holder":
        return holds_turn or any(u.get("owner") in mine and on_target(u) for u in runtime.get("uses") or [])
    exclusive = held_keys(state, mine, "exclusive")
    return all(key.casefold() in exclusive for key in rule.keys)


def holders(rule: Rule, state: dict, mine: set[str]) -> list[str]:
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    lines = []
    if rule.mode == "claim":
        wanted = {key.casefold() for key in rule.keys}
        for claim in state.get("claims", []):
            overlap = {k: m for k, m in claim_keys(claim).items() if k in wanted}
            if overlap and claim.get("owner") not in mine:
                purpose = sessions.get(claim.get("owner"), {}).get("purpose", "?")
                held = ", ".join(f"{k} ({m})" for k, m in sorted(overlap.items()))
                lines.append(f"- {held}: \"{purpose}\" since {claim.get('created', '?')}")
    else:
        runtime = state.get("runtime") or {}
        for use in runtime.get("uses") or []:
            if use.get("owner") not in mine:
                lines.append(f"- use of {use.get('targetId')}: \"{use.get('purpose', '?')}\"")
        for request in state.get("requests") or []:
            lines.append(f"- queued for {request.get('targetId')}: \"{request.get('purpose', '?')}\"")
    return lines


def marker_path(session_id: str, rule_id: str, text: str) -> Path:
    digest = hashlib.sha256(f"{session_id}\0{rule_id}\0{text}".encode()).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / "resource-guard" / digest


def prune_markers() -> None:
    folder = Path(tempfile.gettempdir()) / "resource-guard"
    cutoff = time.time() - MARKER_MAX_AGE
    for marker in folder.glob("*") if folder.is_dir() else []:
        try:
            if marker.stat().st_mtime < cutoff:
                marker.unlink()
        except OSError:
            pass


def cli(root: Path) -> str:
    return f'"{sys.executable}" "{COORDINATOR}" --root "{root}"'


def deny_reason(rule: Rule, root: Path, session_id: str, state: dict | None, mine: set[str], flags: dict) -> str:
    resource, key = rule.resource, rule.resource["key"]
    join = json.dumps({"client": "claude-code", "purpose": "<what you are about to do>",
                       "name": key, "roomKey": key, "clientSession": session_id})
    lines = [f"Resource guard: this command acts on the shared resource `{key}`"
             + (f" ({resource['why']})." if resource.get("why") else ".")]
    if rule.rule.get("message") or resource.get("message"):
        lines += [rule.rule.get("message") or resource["message"]]
    if rule.mode == "claim":
        claim = json.dumps({"sessionId": "<sessionId>", "roomId": "<roomId>",
                            "resources": [{"kind": "key", "identity": k, "mode": "exclusive"} for k in rule.keys]})
        lines += ["Other sessions on this machine may rely on it. Load the resource-coordination skill, "
                  "then take an exclusive claim (Guard mode) before running the command:", "",
                  f"{cli(root)} --action join --request-json '{join}'",
                  f"{cli(root)} --action claim --request-json '{claim}'", "",
                  "If the claim conflicts, use --action wait-claim with the same request plus \"timeoutMs\", "
                  "or tell the user who holds it. Release the claim and leave as soon as the change is done."]
        if len(rule.keys) > 1:
            lines.append(f"`{key}` contains {', '.join(rule.keys[1:])}; claim them all in the one call above.")
        shared = held_keys(state, mine, "shared") if state else set()
        if any(k.casefold() in shared for k in rule.keys):
            lines.append("You already hold a shared claim on it: release that claim first, then claim exclusive "
                         "(a session's own shared claim conflicts with its exclusive one).")
        if resource.get("ambient"):
            lines.append("Every session depends on this without holding a claim: before the change, send the other "
                         "sessions a heads-up through your harness's session messaging (in Claude Code, ListAgents "
                         "then SendMessage) and wait for 'ready' or 'hold'; send an all-clear afterwards.")
    else:
        target = rule.target or "<targetId>"
        lines += ["Only one instance can run at a time, so this goes through the runtime FIFO (Turn mode). "
                  "Load the resource-coordination skill, join, and queue for the target:", "",
                  f"{cli(root)} --action join --request-json '{join}'",
                  f"{cli(root)} --action request --request-json '" + json.dumps(
                      {"sessionId": "<sessionId>", "roomId": "<roomId>", "targetId": target,
                       "fingerprint": "<from inspect>", "descriptorGeneration": "<from inspect>",
                       "purpose": "<what you are about to do>"}) + "'", ""]
        if rule.mode == "route":
            lines.append("Do not run this command yourself: the coordinator's adapter starts and stops the target. "
                         "Rebuilds and deploys run inside a prepared turn (cohort, ready, freeze, prepare).")
        else:
            lines.append("When your request is first in the queue, --action activate it and keep the returned use "
                         "for the whole test; --action release-use when finished.")
    if state:
        others = holders(rule, state, mine)
        if others:
            lines += ["", "Currently held or queued by:", *others]
    if flags:
        lines += ["", "The ledger needs recovery first (" + ", ".join(sorted(flags)) + "): after a reboot or an "
                  "interrupted operation, join and claim fail until one `recover`; see the skill's recovery.md."]
    if not rule.strict:
        lines += ["", "If you are sure this command does not change the resource, re-running the identical command "
                      "within 10 minutes passes once. Otherwise take the claim first."]
    return "\n".join(lines)


def log_event(registry: dict, event: dict) -> None:
    path = Path(registry.get("log") or DEFAULT_LOG).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}) + "\n")
    except OSError:
        pass


def pre_tool(payload: dict) -> dict | None:
    registry = load_registry()
    if registry is None:
        return None
    tool_name = payload.get("tool_name", "")
    session_id = payload.get("session_id") or ""
    matches = matching_rules(registry, tool_name, payload.get("tool_input") or {}, payload.get("cwd") or "")
    if not matches:
        return None
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if state is None:
        log_event(registry, {"session": session_id, "rules": [r.id for r, _ in matches], "decision": "allow-unreadable",
                             "problem": problem})
        return {"systemMessage": f"Resource guard allowed {', '.join(r.id for r, _ in matches)} unchecked: {problem}."}
    prune_markers()
    mine = my_sessions(state, session_id) if session_id else set()
    for rule, text in matches:
        marker = marker_path(session_id, rule.id, text)
        if has_access(rule, state, mine):
            marker.unlink(missing_ok=True)
            log_event(registry, {"session": session_id, "rule": rule.id, "decision": "allow-held"})
            continue
        if not rule.strict and session_id and marker.exists() and time.time() - marker.stat().st_mtime < RETRY_WINDOW:
            marker.unlink(missing_ok=True)
            log_event(registry, {"session": session_id, "rule": rule.id, "decision": "allow-retry"})
            continue
        if not rule.strict and session_id:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        log_event(registry, {"session": session_id, "rule": rule.id, "decision": "deny"})
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": deny_reason(rule, root, session_id, state, mine, flags),
        }}
    return None


def coordinator(root: Path, action: str, request: dict) -> str:
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", action,
             "--request-json", json.dumps(request)],
            capture_output=True, text=True, timeout=LEDGER_TIMEOUT,
        )
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return type(error).__name__
    return "ok" if envelope.get("ok") else str(envelope.get("code"))


def session_end(payload: dict) -> list[str]:
    """Cancel this harness session's queued requests, release its manual claims, then leave."""
    registry = load_registry()
    session_id = payload.get("session_id")
    if registry is None or not session_id:
        return []
    root = root_path(registry)
    state, _, problem = inspect_ledger(root)
    if state is None:
        log_event(registry, {"session": session_id, "event": "session-end", "skipped": problem})
        return [f"skipped: {problem}"]
    mine = my_sessions(state, session_id)
    runtime = state.get("runtime") or {}
    busy = set(runtime.get("participants") or []) | {u.get("owner") for u in runtime.get("uses") or []}
    if runtime.get("turn"):
        busy.add(runtime["turn"].get("owner"))
    operation = state.get("operation") or {}
    done = []
    for request in state.get("requests") or []:
        if request.get("owner") in mine and request.get("id") != operation.get("requestId"):
            done.append(f"cancel {request['id']}: "
                        + coordinator(root, "cancel", {"sessionId": request["owner"], "requestId": request["id"]}))
    for claim in state.get("claims", []):
        if claim.get("owner") in mine and claim.get("kind") == "manual":
            done.append(f"release {claim['id']}: "
                        + coordinator(root, "release", {"sessionId": claim["owner"], "claimId": claim["id"]}))
    for sid in sorted(mine):
        # The last runtime participant's leave parks (stops) the target; leave that to the session.
        if sid in busy:
            done.append(f"leave {sid}: skipped (runtime participant)")
        else:
            done.append(f"leave {sid}: " + coordinator(root, "leave", {"sessionId": sid}))
    log_event(registry, {"session": session_id, "event": "session-end", "actions": done})
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-tool")
    sub.add_parser("session-end")
    check = sub.add_parser("check")
    check.add_argument("--tool", default="Bash")
    check.add_argument("--cwd", default="")
    check.add_argument("text", help="the shell command, or a JSON tool input for other tools")
    args = parser.parse_args(argv)

    if args.command == "check":
        registry = load_registry()
        if registry is None:
            print(f"no registry at {registry_path()}")
            return 0
        tool_input = json.loads(args.text) if args.text.lstrip().startswith("{") else {"command": args.text}
        for rule, text in matching_rules(registry, args.tool, tool_input, args.cwd):
            print(f"{rule.id}: {rule.mode} {', '.join(rule.keys)}" + (" (strict)" if rule.strict else ""))
        return 0

    try:
        payload = json.load(sys.stdin)
        if args.command == "pre-tool":
            decision = pre_tool(payload)
            if decision:
                print(json.dumps(decision))
        else:
            session_end(payload)
    except Exception as error:  # Fail open: a broken guard must never block work.
        print(json.dumps({"systemMessage": f"Resource guard skipped: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
