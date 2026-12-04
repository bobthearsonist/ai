#!/usr/bin/env python3
"""Guard-mode hook for the resource coordinator.

Reads a per-machine registry of shared resources (Docker stacks, browser
bridges, NAS services...) and the command patterns that change them. Before a
matching tool call runs, it checks that the calling harness session holds an
exclusive claim on the resource in the coordinator ledger. Without one it
denies the call with the exact claim commands, once per session per rule
(rules marked "strict" deny until the claim is held).

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: release this session's manual claims, then leave.
  check        Show which registry rules a command would trigger.

Design rules:
  - No registry file means no rules and no effect.
  - Never create the coordinator root: the ledger is read only when state.json exists.
  - Fail open: any unexpected error allows the call. A crashed guard must not block work.
  - Never acquire a claim on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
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
INSPECT_TIMEOUT = 6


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
    if override:
        return Path(override).expanduser()
    return Path(registry.get("root") or DEFAULT_ROOT).expanduser()


def tool_text(tool_name: str, tool_input: dict) -> str:
    if tool_name == "Bash":
        return str(tool_input.get("command", ""))
    return json.dumps(tool_input, sort_keys=True)


def search(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE | re.DOTALL) is not None


def matching_rules(registry: dict, tool_name: str, tool_input: dict) -> list[tuple[dict, dict]]:
    """Return (resource, rule) pairs that this tool call triggers."""
    text = tool_text(tool_name, tool_input)
    if tool_name == "Bash":
        # Coordinator calls are how sessions take claims; never guard them.
        if "resource_room.py" in text:
            return []
        if any(search(pattern, text) for pattern in registry.get("ignore", [])):
            return []
    matches = []
    for resource in registry["resources"]:
        for rule in resource.get("rules", []):
            if not re.fullmatch(rule.get("tool", "Bash"), tool_name):
                continue
            if not all(search(pattern, text) for pattern in rule.get("all", [])):
                continue
            if any(search(pattern, text) for pattern in rule.get("none", [])):
                continue
            matches.append((resource, rule))
    return matches


def required_keys(resource: dict) -> list[str]:
    """A parent resource is claimed together with everything it contains."""
    return [resource["key"], *resource.get("contains", [])]


def inspect_ledger(root: Path) -> tuple[dict | None, str | None]:
    """Return (state, problem). A missing ledger is an empty state, not a problem."""
    if not (root / "state.json").is_file():
        return {"sessions": [], "claims": []}, None
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", "inspect"],
            capture_output=True, text=True, timeout=INSPECT_TIMEOUT,
        )
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return None, f"coordinator inspect failed: {type(error).__name__}"
    if not envelope.get("ok"):
        code = envelope.get("code") or envelope.get("error") or f"exit {completed.returncode}"
        message = envelope.get("message", "")
        return None, f"coordinator refused inspect ({code}): {message}".strip()
    return envelope["data"]["state"], None


def my_sessions(state: dict, client_session: str) -> set[str]:
    return {s["id"] for s in state.get("sessions", [])
            if s.get("clientSession") == client_session and not s.get("left")}


def claim_keys(claim: dict) -> dict[str, str]:
    return {r["identity"].casefold(): r["mode"] for r in claim.get("resources", []) if r.get("kind") == "key"}


def holds_all(state: dict, client_session: str, keys: list[str]) -> bool:
    mine = my_sessions(state, client_session)
    held = set()
    for claim in state.get("claims", []):
        if claim.get("owner") in mine:
            held |= {key for key, mode in claim_keys(claim).items() if mode == "exclusive"}
    return all(key.casefold() in held for key in keys)


def holders(state: dict, client_session: str, keys: list[str]) -> list[str]:
    mine = my_sessions(state, client_session)
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    wanted = {key.casefold() for key in keys}
    lines = []
    for claim in state.get("claims", []):
        overlap = {k: m for k, m in claim_keys(claim).items() if k in wanted}
        if not overlap or claim.get("owner") in mine:
            continue
        session = sessions.get(claim.get("owner"), {})
        held = ", ".join(f"{k} ({m})" for k, m in sorted(overlap.items()))
        lines.append(f"- {held}: \"{session.get('purpose', '?')}\" since {claim.get('created', '?')}")
    return lines


def marker_path(session_id: str, rule_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{session_id}-{rule_id}")
    return Path(tempfile.gettempdir()) / "resource-guard" / safe


def deny_reason(resource: dict, rule: dict, root: Path, held_by: list[str], problem: str | None) -> str:
    key = resource["key"]
    keys = required_keys(resource)
    claim = json.dumps({"sessionId": "<sessionId>", "roomId": "<roomId>",
                        "resources": [{"kind": "key", "identity": k, "mode": "exclusive"} for k in keys]})
    join = json.dumps({"client": "claude-code", "purpose": "<what you are about to do>",
                       "name": key, "roomKey": key})
    cli = f'python3 "{COORDINATOR}" --root "{root}"'
    lines = [
        f"Resource guard: this command changes the shared resource `{key}`"
        + (f" ({resource['why']})." if resource.get("why") else "."),
        "Other sessions on this machine may rely on it. Load the resource-coordination skill, "
        "then take an exclusive claim before running the command:",
        "",
        f"{cli} --action join --request-json '{join}'",
        f"{cli} --action claim --request-json '{claim}'",
        "",
        "If the claim conflicts, use --action wait-claim with the same request plus \"timeoutMs\", "
        "or tell the user who holds it. Release the claim and leave as soon as the change is done.",
    ]
    if len(keys) > 1:
        lines.append(f"`{key}` contains {', '.join(keys[1:])}; claim them all in the one call above.")
    if resource.get("ambient"):
        lines.append("Every session depends on this without holding a claim: before the change, send the "
                     "other sessions a heads-up (ListAgents, then SendMessage) and wait for 'ready' or "
                     "'hold'; send an all-clear afterwards.")
    if held_by:
        lines += ["", "Currently held by:", *held_by]
    if problem:
        lines += ["", f"Note: {problem}. After a reboot the ledger needs one `recover` call; "
                      "see the skill's recovery reference."]
    if not rule.get("strict"):
        lines += ["", "This check fires once per session for this rule, so a retry will pass. "
                      "Retry only after you hold the claim."]
    return "\n".join(lines)


def log_event(registry: dict, event: dict) -> None:
    path = Path(registry.get("log") or Path.home() / ".local/state/resource-coordination/guard.log").expanduser()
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
    tool_input = payload.get("tool_input") or {}
    session_id = payload.get("session_id") or "nosession"
    matches = matching_rules(registry, tool_name, tool_input)
    if not matches:
        return None
    root = root_path(registry)
    state, problem = inspect_ledger(root)
    for resource, rule in matches:
        keys = required_keys(resource)
        if state is not None and holds_all(state, session_id, keys):
            log_event(registry, {"session": session_id, "rule": rule["id"], "decision": "allow-held"})
            continue
        marker = marker_path(session_id, rule["id"])
        if not rule.get("strict") and marker.exists():
            log_event(registry, {"session": session_id, "rule": rule["id"], "decision": "allow-retry"})
            continue
        if not rule.get("strict"):
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        held_by = holders(state, session_id, keys) if state is not None else []
        log_event(registry, {"session": session_id, "rule": rule["id"], "decision": "deny"})
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": deny_reason(resource, rule, root, held_by, problem),
        }}
    return None


def coordinator(root: Path, action: str, request: dict) -> dict:
    completed = subprocess.run(
        [sys.executable, str(COORDINATOR), "--root", str(root), "--action", action,
         "--request-json", json.dumps(request)],
        capture_output=True, text=True, timeout=INSPECT_TIMEOUT,
    )
    return json.loads(completed.stdout or "{}")


def session_end(payload: dict) -> list[str]:
    """Release this harness session's manual claims, then leave. Never raises."""
    registry = load_registry()
    session_id = payload.get("session_id")
    if registry is None or not session_id:
        return []
    root = root_path(registry)
    state, problem = inspect_ledger(root)
    if state is None:
        return [f"skipped: {problem}"]
    mine = my_sessions(state, session_id)
    runtime = state.get("runtime") or {}
    in_runtime = set(runtime.get("participants") or [])
    in_runtime |= {u.get("owner") for u in runtime.get("uses") or []}
    if runtime.get("turn"):
        in_runtime.add(runtime["turn"].get("owner"))
    done = []
    for claim in state.get("claims", []):
        if claim.get("owner") in mine and claim.get("kind", "manual") == "manual":
            result = coordinator(root, "release", {"sessionId": claim["owner"], "claimId": claim["id"]})
            done.append(f"release {claim['id']}: {'ok' if result.get('ok') else result.get('code')}")
    for sid in sorted(mine):
        # The last runtime participant's leave parks (stops) the target; leave that to the session.
        if sid in in_runtime:
            done.append(f"leave {sid}: skipped (runtime participant)")
            continue
        result = coordinator(root, "leave", {"sessionId": sid})
        done.append(f"leave {sid}: {'ok' if result.get('ok') else result.get('code')}")
    log_event(registry, {"session": session_id, "event": "session-end", "actions": done})
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-tool")
    sub.add_parser("session-end")
    check = sub.add_parser("check")
    check.add_argument("--tool", default="Bash")
    check.add_argument("text", help="the Bash command, or a JSON tool input for other tools")
    args = parser.parse_args(argv)

    if args.command == "check":
        registry = load_registry()
        if registry is None:
            print(f"no registry at {registry_path()}")
            return 0
        tool_input = {"command": args.text} if args.tool == "Bash" else json.loads(args.text)
        for resource, rule in matching_rules(registry, args.tool, tool_input):
            print(f"{rule['id']}: needs {', '.join(required_keys(resource))}"
                  + (" (strict)" if rule.get("strict") else ""))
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
        print(f"resource guard: {type(error).__name__}: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
