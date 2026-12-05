#!/usr/bin/env python3
"""Registry-driven hook that checks tool calls against the resource coordinator.

A per-machine registry lists shared resources and the command patterns that
act on them. Before a matching tool call runs, the guard checks the coordinator
ledger for the access each matched rule requires from the calling harness session:

  claim   (Guard mode)  an exclusive claim on the resource and everything it contains
  holder  (Turn mode)   an active runtime use or the prepared turn on the target
  route   (Turn mode)   the prepared turn on the target (rebuild and deploy)
  deny    (Turn mode)   never; the coordinator's adapter performs this action

Without that access it denies the call once, naming every key or target the
command needs. A `claim` rule lets the identical command through when it is
retried soon after a denial and nobody else holds the resource, so a false match
costs one retry; `strict`, `holder`, `route` and `deny` rules deny until the
access is held.

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: cancel queued requests, release uses and manual claims, leave.
  check        Show which registry rules a command would trigger.
  validate     Check the registry and exit non-zero on errors.
  status       Show live sessions, claims, runtime and any recovery commands (read-only).

Design rules:
  - No registry file means no rules and no effect.
  - Never create the coordinator root: the ledger is read only when state.json exists.
  - Fail open: when the guard, the registry or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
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
MODES = ("claim", "holder", "route", "deny")
FLAGS = re.IGNORECASE | re.DOTALL
COORDINATOR_CALL = re.compile(
    r"""^\s*["']?(?:[^"'\s]*[/\\])?(?:python[\d.]*|py)(?:\.exe)?["']?(?:\s+-\S+)*\s+["']?[^"'\s]*resource_room\.py\b""",
    FLAGS)
CD = re.compile(r"""^\s*(?:cd|pushd)(?:\s+-[LPe@]+|\s+--)*\s+(?P<path>"[^"]*"|'[^']*'|[^\s<>]+)(?:\s+\d?[<>]{1,2}&?\s*\S+)*\s*$""")
HEREDOC = re.compile(r"""<<-?\s*(?P<q>['"]?)(?P<tag>[A-Za-z_]\w*)(?P=q)""")


class RegistryError(ValueError):
    pass


class Rule:
    def __init__(self, resource: dict, rule: dict):
        self.resource = resource
        self.rule = rule
        self.id = rule["id"]
        self.mode = rule.get("mode") or ("holder" if resource.get("mode") == "turn" else "claim")
        self.strict = rule.get("strict", self.mode != "claim")
        self.keys = [resource["key"], *resource.get("contains", [])]
        self.target = rule.get("target") or resource.get("target")


# Registry ------------------------------------------------------------------

def registry_path() -> Path:
    override = os.environ.get("RESOURCE_COORDINATION_REGISTRY")
    return Path(override).expanduser() if override else DEFAULT_REGISTRY


def validate_registry(registry) -> list[str]:
    errors = []
    if not isinstance(registry, dict) or not isinstance(registry.get("resources"), list):
        return ["expected an object with a 'resources' list"]
    keys, ids = set(), set()
    for pattern in registry.get("ignore", []):
        try:
            re.compile(pattern)
        except re.error as error:
            errors.append(f"ignore pattern {pattern!r}: {error}")
    for resource in registry["resources"]:
        key = resource.get("key")
        if not key:
            errors.append(f"resource without a key: {resource}")
            continue
        if key.casefold() in keys:
            errors.append(f"{key}: duplicate key")
        keys.add(key.casefold())
        if resource.get("mode", "guard") not in ("guard", "turn"):
            errors.append(f"{key}: mode must be guard or turn")
        for rule in resource.get("rules", []):
            rid = rule.get("id")
            if not rid:
                errors.append(f"{key}: rule without an id")
                continue
            if rid in ids:
                errors.append(f"{rid}: duplicate rule id")
            ids.add(rid)
            mode = rule.get("mode") or ("holder" if resource.get("mode") == "turn" else "claim")
            if mode not in MODES:
                errors.append(f"{rid}: unknown mode {mode!r}")
            if mode in ("holder", "route") and not (rule.get("target") or resource.get("target")):
                errors.append(f"{rid}: {mode} rules need a target")
            for field in ("tool", "all", "none"):
                values = rule.get(field, [])
                for pattern in [values] if isinstance(values, str) else values:
                    try:
                        re.compile(pattern)
                    except re.error as error:
                        errors.append(f"{rid}: {field} pattern {pattern!r}: {error}")
    for resource in registry["resources"]:
        for child in resource.get("contains", []):
            if child.casefold() not in keys:
                errors.append(f"{resource.get('key')}: contains unknown key {child}")
    return errors


def load_registry() -> dict | None:
    path = registry_path()
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as handle:
        try:
            registry = json.load(handle)
        except json.JSONDecodeError as error:
            raise RegistryError(f"{path}: {error}") from error
    errors = validate_registry(registry)
    if errors:
        raise RegistryError(f"{path}: " + "; ".join(errors))
    return registry


def root_path(registry: dict) -> Path:
    override = os.environ.get("RESOURCE_ROOMS_ROOT")
    return Path(override or registry.get("root") or DEFAULT_ROOT).expanduser()


# Matching ------------------------------------------------------------------

def split_command(command: str) -> list[str]:
    """Split a shell command on unquoted ; & | and newlines, so each part is judged alone.

    Line continuations are joined and comments dropped. A heredoc body is folded into
    every part of the line that opens it, as one quoted argument, so
    `ssh host <<EOF ... EOF` is judged as `ssh host '<body>'`.
    """
    parts, current, quote, i = [], [], None, 0
    line_start = 0  # index in parts where the current line began

    def flush():
        parts.append("".join(current))
        current.clear()

    while i < len(command):
        char = command[i]
        if quote:
            current.append(char)
            if char == "\\" and quote in ('"', "$'") and i + 1 < len(command):
                current.append(command[i + 1])
                i += 1
            elif char == quote[-1]:
                quote = None
        elif char == "\\" and command[i + 1:i + 2] == "\n":
            i += 2  # line continuation
            continue
        elif char == "'" and current and current[-1] == "$":
            quote = "$'"
            current.append(char)
        elif char in "'\"":
            quote = char
            current.append(char)
        elif char == "\\" and i + 1 < len(command):
            current.append(command[i:i + 2])
            i += 1
        elif char == "#" and (not current or current[-1].isspace()):
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        elif char == "\n":
            flush()
            opener = next((m for m in (HEREDOC.search(p) for p in parts[line_start:]) if m), None)
            if opener:
                lines = command[i + 1:].split("\n")
                body, used = [], 0
                for line in lines:
                    used += len(line) + 1
                    if line.strip() == opener.group("tag"):
                        break
                    body.append(line.strip())
                folded = " '" + "; ".join(b for b in body if b) + "'"
                for index in range(line_start, len(parts)):
                    parts[index] = HEREDOC.sub("", parts[index]) + folded
                i += used
            line_start = len(parts)
        elif char in ";&|":
            flush()
        else:
            current.append(char)
        i += 1
    flush()
    cleaned = []
    for part in parts:
        part = part.strip()
        # Subshells, groups and negation do not change what the command does.
        part = re.sub(r"^(?:[({!]\s*)+", "", part)
        part = re.sub(r"(?:\s*[)}])+$", "", part).strip()
        if part:
            cleaned.append(part)
    return cleaned


SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
COMPOSE_ENV = re.compile(r"^(?:export\s+)?(COMPOSE_(?:FILE|PROJECT_NAME|PROJECT_DIRECTORY))=(\S+)\s*$")
MAX_MATCH_TEXT = 8000  # cap the text a pattern scans, so a huge command cannot stall the hook


def command_units(tool_input: dict, cwd: str) -> list[tuple[str, str]]:
    """Return (text, context) pairs to match: one per command part, or the whole JSON input.

    The context carries the working directory and compose variables that earlier parts set.
    """
    command = tool_input.get("command")
    if not isinstance(command, str):
        return [(json.dumps(tool_input, sort_keys=True), f"# cwd: {cwd}" if cwd else "")]
    units, env = [], {}
    pending = split_command(command)
    while pending:
        part = pending.pop(0)
        for inner in SUBSTITUTION.finditer(part):
            pending[:0] = split_command(inner.group(1) or inner.group(2) or "")
        moved = CD.match(part)
        if moved:
            path = moved.group("path").strip("'\"")
            if path == "-" or "$" in path:
                cwd = ""  # unknown
            elif path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", path) or not cwd:
                cwd = path
            else:
                cwd = posixpath.normpath(f"{cwd}/{path}")
            continue
        setting = COMPOSE_ENV.match(part)
        if setting:
            env[setting.group(1)] = setting.group(2)
            continue
        context = "\n".join([f"# cwd: {cwd}"] * bool(cwd) + [f"# env: {k}={v}" for k, v in env.items()])
        units.append((part, context))
    return units


def search(pattern: str, text: str) -> bool:
    return re.search(pattern, text[:MAX_MATCH_TEXT], FLAGS) is not None


def exempt(registry: dict, text: str) -> bool:
    """Coordinator calls and ignored commands are not judged (their substitutions still are)."""
    if COORDINATOR_CALL.search(text) and ("resource-coordination/scripts/resource_room.py" in text.replace("\\", "/")
                                          or str(COORDINATOR) in text):
        return True
    return any(search(p, text) for p in registry.get("ignore", []))


def rule_matches(raw: dict, tool_name: str, text: str, context: str) -> bool:
    if not re.fullmatch(raw.get("tool", "Bash|PowerShell|Monitor"), tool_name, FLAGS):
        return False
    scope = f"{text}\n{context}" if context else text
    return all(search(p, scope) for p in raw.get("all", [])) and not any(search(p, text) for p in raw.get("none", []))


def matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[tuple[Rule, str]]:
    """Return (rule, matched text) pairs that this tool call triggers.

    Rules with "scope": "command" see the whole command at once, for actions split across
    parts (for example `pgrep -f x | xargs kill`); every other rule sees one part at a time.
    """
    matches, seen = [], set()
    units = command_units(tool_input, cwd)
    whole = tool_input.get("command") if isinstance(tool_input.get("command"), str) else json.dumps(tool_input)
    for resource in registry["resources"]:
        for raw in resource.get("rules", []):
            if raw.get("scope") == "command" and rule_matches(raw, tool_name, whole, f"# cwd: {cwd}" if cwd else ""):
                seen.add(raw["id"])
                matches.append((Rule(resource, raw), whole))
    for text, context in units:
        if exempt(registry, text):
            continue
        for resource in registry["resources"]:
            for raw in resource.get("rules", []):
                if raw["id"] in seen or raw.get("scope") == "command":
                    continue
                if rule_matches(raw, tool_name, text, context):
                    seen.add(raw["id"])
                    matches.append((Rule(resource, raw), text))
    return matches


# Ledger --------------------------------------------------------------------

def inspect_ledger(root: Path) -> tuple[dict | None, dict, str | None]:
    """Return (state, flags, problem). A missing ledger is an empty state, not a problem.

    A busy ledger (another process holds the state lock) is retried once; a problem that
    starts with "busy" is transient.
    """
    state, flags, problem = _inspect_once(root)
    if problem and problem.startswith("busy"):
        time.sleep(0.3)
        state, flags, problem = _inspect_once(root)
    return state, flags, problem


def _inspect_once(root: Path) -> tuple[dict | None, dict, str | None]:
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
        if code == "Busy":
            return None, {}, "busy: another process holds the coordinator ledger"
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


def same_target(rule: Rule, item: dict) -> bool:
    return rule.target is None or str(item.get("targetId", "")).casefold() == rule.target.casefold()


def has_access(rule: Rule, state: dict, mine: set[str]) -> bool:
    runtime = state.get("runtime") or {}
    turn = runtime.get("turn") or {}
    holds_turn = turn.get("owner") in mine and same_target(rule, turn)
    if rule.mode == "deny":
        return False
    if rule.mode == "route":
        return holds_turn
    if rule.mode == "holder":
        return holds_turn or any(u.get("owner") in mine and same_target(rule, u) for u in runtime.get("uses") or [])
    exclusive = held_keys(state, mine, "exclusive")
    return all(key.casefold() in exclusive for key in rule.keys)


def others(rule: Rule, state: dict, mine: set[str]) -> list[str]:
    """Describe other sessions holding or queued for what the rule protects."""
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


# Deny text -----------------------------------------------------------------

def marker_path(session_id: str, rule_id: str, text: str) -> Path:
    digest = hashlib.sha256(f"{session_id}\0{rule_id}\0{text}".encode("utf-8", "replace")).hexdigest()[:24]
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


def recovery_lines(root: Path, state: dict) -> list[str]:
    """Exact commands to reconcile a ledger after a reboot, for a ledger with dead sessions."""
    live = [s for s in state.get("sessions", []) if not s.get("left")]
    generation = (state.get("runtime") or {}).get("generation", 0)
    lines = ["", "The ledger reports a reboot (boot mismatch): join and claim fail until it is reconciled. "
             "Show the user these steps and get their OK first; they use the recorded IDs of sessions "
             "that no longer run."]
    for claim in state.get("claims", []):
        if claim.get("kind") == "manual":
            lines.append(f"{cli(root)} --action release --request-json "
                         f"'{json.dumps({'sessionId': claim['owner'], 'claimId': claim['id']})}'")
    if live:
        lines.append(f"{cli(root)} --action recover --request-json '" + json.dumps(
            {"sessionId": live[0]["id"], "confirm": "RECONCILE", "mode": "verify-stopped",
             "runtimeGeneration": generation}) + "'")
        for session in live:
            lines.append(f"{cli(root)} --action leave --request-json '{json.dumps({'sessionId': session['id']})}'")
    else:
        lines.append("No session is live: join with \"recoverBoot\": true, then run recover (verify-stopped).")
    lines.append("If a target is registered, verify-stopped inspects it first; see the skill's recovery.md.")
    return lines


def deny_reason(rules: list[Rule], root: Path, session_id: str, state: dict, mine: set[str], flags: dict) -> str:
    claim_rules = [r for r in rules if r.mode == "claim"]
    turn_rules = [r for r in rules if r.mode != "claim"]
    names = ", ".join(f"`{r.resource['key']}`" for r in rules)
    lines = [f"Resource guard: this command acts on the shared resource(s) {names}."]
    for rule in rules:
        why = rule.resource.get("why")
        if why:
            lines.append(f"- `{rule.resource['key']}`: {why}")
        if rule.rule.get("message") or rule.resource.get("message"):
            lines.append(f"  {rule.rule.get('message') or rule.resource['message']}")
    first_key = rules[0].resource["key"]
    join = json.dumps({"client": "claude-code", "purpose": "<what you are about to do>",
                       "name": first_key, "roomKey": first_key, "clientSession": session_id})
    lines += ["", "Load the resource-coordination skill. Join once (reuse your session if you already joined):",
              f"{cli(root)} --action join --request-json '{join}'"]
    if claim_rules:
        keys = list(dict.fromkeys(k for r in claim_rules for k in r.keys))
        claim = json.dumps({"sessionId": "<sessionId>", "roomId": "<roomId>",
                            "resources": [{"kind": "key", "identity": k, "mode": "exclusive"} for k in keys]})
        lines += ["", "Guard mode: other sessions may rely on this. Take one exclusive claim on all of it before "
                  "running the command:", f"{cli(root)} --action claim --request-json '{claim}'",
                  "If it conflicts, retry with --action wait-claim plus \"timeoutMs\", or tell the user who "
                  "holds it. Release the claim and leave as soon as the change is done."]
        mine_exclusive = held_keys(state, mine, "exclusive")
        mine_shared = held_keys(state, mine, "shared")
        if any(k.casefold() in mine_shared for k in keys):
            lines.append("You hold a shared claim on part of this: release it first (your own shared claim "
                         "conflicts with your exclusive one).")
        if any(k.casefold() in mine_exclusive for k in keys):
            lines.append("You already hold an exclusive claim on part of this: release that partial claim, "
                         "then claim everything above in one call.")
        if any(r.resource.get("ambient") for r in claim_rules):
            lines.append("Every session depends on this without holding a claim: before the change, send the "
                         "other sessions a heads-up through your client's session messaging (in Claude Code, "
                         "ListAgents then SendMessage) and wait for 'ready' or 'hold'; send an all-clear after.")
    for rule in turn_rules:
        target = rule.target or "<targetId>"
        if rule.mode == "deny":
            lines += ["", f"`{rule.id}`: do not run this yourself. The coordinator's adapter starts and stops "
                      f"`{target}`: queue with --action request, then --action activate (it starts the target "
                      "if needed); stopping happens through --action park."]
            continue
        request = {"sessionId": "<sessionId>", "roomId": "<roomId>", "targetId": target,
                   "fingerprint": "<from inspect>", "descriptorGeneration": "<from inspect>",
                   "purpose": "<what you are about to do>"}
        if rule.mode == "holder":
            lines += ["", f"Turn mode (`{rule.id}`): only one instance runs at a time. Queue for `{target}`, "
                      "then --action activate when first, keep the returned use for the whole test, and "
                      "--action release-use when finished:",
                      f"{cli(root)} --action request --request-json '{json.dumps(request)}'"]
        else:
            request.update({"barrierGeneration": "<from cohort>", "candidate": "<your candidate>"})
            lines += ["", f"Turn mode (`{rule.id}`): rebuilds and deploys of `{target}` run inside a prepared turn. "
                      "In order: --action cohort (define your candidate), a candidate-bound request, --action "
                      "prepare when first in the queue, then ready and freeze, run this command, activate the "
                      "turn and verify, release the use, park, thaw, release-turn. See SKILL.md step 4.",
                      f"{cli(root)} --action request --request-json '{json.dumps(request)}'"]
    held = [line for r in rules for line in others(r, state, mine)]
    if held:
        lines += ["", "Currently held or queued by:", *dict.fromkeys(held)]
    if flags.get("bootMismatch"):
        lines += recovery_lines(root, state)
    elif state.get("operation"):
        op = state["operation"]
        lines += ["", f"Note: an operation is in progress ({op.get('action', 'operation')} by session "
                      f"{op.get('owner', '?')}); claims still work, but runtime transitions wait for it."]
    if all(not r.strict for r in rules) and not held:
        lines += ["", "If you are sure this command does not change these resources, re-running the identical "
                      "command within 10 minutes passes once. Otherwise take the access first."]
    return "\n".join(lines)


# Hooks ---------------------------------------------------------------------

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
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    matches = matching_rules(registry, tool_name, tool_input, payload.get("cwd") or "")
    if not matches:
        return None
    ids = [rule.id for rule, _ in matches]
    if not session_id:
        log_event(registry, {"rules": ids, "decision": "allow-no-session"})
        return {"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: the hook got no session id."}
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if problem and problem.startswith("busy"):
        log_event(registry, {"session": session_id, "rules": ids, "decision": "deny-busy"})
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "Resource guard: the coordinator ledger is busy (another session is "
                "writing it), so this change to a shared resource could not be checked. Retry in a few seconds."}}
    if state is None:
        log_event(registry, {"session": session_id, "rules": ids, "decision": "allow-unreadable", "problem": problem})
        return {"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: {problem}."}
    prune_markers()
    mine = my_sessions(state, session_id)
    # A retry allowance belongs to the whole command, so a denied command cannot carry a different one.
    whole = json.dumps([tool_input, payload.get("cwd") or ""], sort_keys=True)
    unmet = []
    for rule, _ in matches:
        marker = marker_path(session_id, rule.id, whole)
        if has_access(rule, state, mine):
            marker.unlink(missing_ok=True)
        else:
            unmet.append((rule, marker))
    if not unmet:
        log_event(registry, {"session": session_id, "rules": ids, "decision": "allow-held"})
        return None
    retryable = all(
        not rule.strict and not others(rule, state, mine)
        and marker.exists() and time.time() - marker.stat().st_mtime < RETRY_WINDOW
        for rule, marker in unmet)
    if retryable:
        for _, marker in unmet:
            marker.unlink(missing_ok=True)
        log_event(registry, {"session": session_id, "rules": [r.id for r, _ in unmet], "decision": "allow-retry"})
        return None
    for rule, marker in unmet:
        if not rule.strict:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
    rules = [rule for rule, _ in unmet]
    log_event(registry, {"session": session_id, "rules": [r.id for r in rules], "decision": "deny"})
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": deny_reason(rules, root, session_id, state, mine, flags),
    }}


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
    """Cancel this harness session's requests, release its uses and manual claims, then leave."""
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
    busy = set(runtime.get("participants") or [])
    if runtime.get("turn"):
        busy.add(runtime["turn"].get("owner"))
    operation = state.get("operation") or {}
    done = []
    for request in state.get("requests") or []:
        if request.get("owner") in mine and request.get("id") != operation.get("requestId"):
            done.append(f"cancel {request['id']}: "
                        + coordinator(root, "cancel", {"sessionId": request["owner"], "requestId": request["id"]}))
    for use in runtime.get("uses") or []:
        if use.get("owner") in mine:
            # Releasing a use keeps the target warm; only leave can park it.
            done.append(f"release-use {use['id']}: "
                        + coordinator(root, "release-use", {"sessionId": use["owner"], "useId": use["id"]}))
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


def status() -> int:
    registry = load_registry()
    if registry is None:
        print(f"no registry at {registry_path()}")
        return 0
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if state is None:
        print(f"ledger {root}: {problem}")
        return 1
    print(f"ledger {root}" + (f" ({', '.join(sorted(flags))})" if flags else ""))
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    live = [s for s in sessions.values() if not s.get("left")]
    print(f"live sessions: {len(live)}")
    for session in live:
        print(f"  {session['id']}  client={session.get('clientSession', '-')}  \"{session.get('purpose', '')}\"")
    print(f"claims: {len(state.get('claims', []))}")
    for claim in state.get("claims", []):
        keys = ", ".join(f"{r['identity']} ({r['mode']})" for r in claim.get("resources", []))
        purpose = sessions.get(claim.get("owner"), {}).get("purpose", "?")
        print(f"  {claim['id']}  {claim.get('kind')}  {keys}  by \"{purpose}\"")
    runtime = state.get("runtime") or {}
    if runtime.get("targetId"):
        print(f"runtime: {runtime.get('targetId')} {runtime.get('status')} uses={len(runtime.get('uses') or [])}")
    if flags.get("bootMismatch"):
        print("\n".join(recovery_lines(root, state)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-tool")
    sub.add_parser("session-end")
    sub.add_parser("validate")
    sub.add_parser("status")
    check = sub.add_parser("check")
    check.add_argument("--tool", default="Bash")
    check.add_argument("--cwd", default="")
    check.add_argument("text", help="the shell command, or a JSON tool input for other tools")
    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] in (["pre-tool"], ["session-end"]):
        args, _ = parser.parse_known_args(raw[:1])
    else:
        args = parser.parse_args(raw)

    if args.command == "validate":
        try:
            registry = load_registry()
        except RegistryError as error:
            print(error)
            return 1
        print(f"no registry at {registry_path()}" if registry is None else f"ok: {registry_path()}")
        return 0
    if args.command == "status":
        return status()
    if args.command == "check":
        registry = load_registry()
        if registry is None:
            print(f"no registry at {registry_path()}")
            return 0
        try:
            tool_input = json.loads(args.text) if args.tool not in ("Bash", "PowerShell", "Monitor") else None
        except json.JSONDecodeError:
            tool_input = None
        tool_input = tool_input if isinstance(tool_input, dict) else {"command": args.text}
        for rule, text in matching_rules(registry, args.tool, tool_input, args.cwd):
            print(f"{rule.id}: {rule.mode} {', '.join(rule.keys if rule.mode == 'claim' else [str(rule.target)])}"
                  + (" (strict)" if rule.strict else ""))
        return 0

    try:
        payload = json.load(sys.stdin)
        if args.command == "pre-tool":
            decision = pre_tool(payload if isinstance(payload, dict) else {})
            if decision:
                print(json.dumps(decision))
        else:
            session_end(payload if isinstance(payload, dict) else {})
    except Exception as error:  # Fail open: a broken guard must never block work.
        print(json.dumps({"systemMessage": f"Resource guard skipped: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
