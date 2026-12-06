#!/usr/bin/env python3
"""Registry-driven hook that checks tool calls against the resource coordinator.

A per-machine registry lists shared resources and the command patterns that
act on them. Before a matching tool call runs, the guard checks the coordinator
ledger for the access each matched rule requires from the calling harness session:

  claim   (Guard mode)  an exclusive claim on the resource and everything it contains
  holder  (Turn mode)   an active runtime use or the prepared turn on the target
  route   (Turn mode)   the prepared turn on the target (rebuild and deploy)
  deny    (Turn mode)   never; the coordinator's adapter performs this action
  ask     (any)         the user's approval: Claude Code shows a permission prompt

A rule can also depend on the ledger's registered targets: it applies when the
command names a registered target, and otherwise allows, asks or denies.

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
  report       Summarise the guard log, including shadow-mode agreement with a reference guard.

Shadow mode ("shadow" in the registry, or RESOURCE_GUARD_SHADOW=1) evaluates every call
and logs the decision, optionally next to a reference guard's decision, but enforces
nothing. Use it to compare this guard with another before switching over.

Design rules:
  - No registry file means no rules and no effect.
  - Never create the coordinator root: the ledger is read only when state.json exists.
  - Fail open: when the guard, the registry or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
import glob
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
MODES = ("claim", "holder", "route", "deny", "ask")
POLICIES = ("allow", "ask", "deny")
LOG_MAX_BYTES = 5 * 1024 * 1024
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
        self.registered = rule.get("registered")
        self.unreadable = rule.get("unreadable", "allow")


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
            if rule.get("unreadable", "allow") not in POLICIES:
                errors.append(f"{rid}: unreadable must be one of {POLICIES}")
            condition = rule.get("registered")
            if condition is not None:
                if not isinstance(condition, dict) or not isinstance(condition.get("fields", []), list):
                    errors.append(f"{rid}: registered needs an object with a 'fields' list")
                else:
                    if condition.get("otherwise", "allow") not in POLICIES:
                        errors.append(f"{rid}: registered.otherwise must be one of {POLICIES}")
                    for field in ("capture", "opaque"):
                        if condition.get(field):
                            try:
                                re.compile(condition[field])
                            except re.error as error:
                                errors.append(f"{rid}: registered.{field} pattern: {error}")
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
    for fragment in fragment_paths(path, registry):
        try:
            extra = json.loads(fragment.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RegistryError(f"{fragment}: {error}") from error
        if not isinstance(extra, dict):
            raise RegistryError(f"{fragment}: expected an object")
        registry["resources"] = list(registry.get("resources", [])) + list(extra.get("resources", []))
        registry["ignore"] = list(registry.get("ignore", [])) + list(extra.get("ignore", []))
    errors = validate_registry(registry)
    if errors:
        raise RegistryError(f"{path}: " + "; ".join(errors))
    return registry


def natural_key(text: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def fragment_paths(path: Path, registry: dict) -> list[Path]:
    """Registry fragments: every *.json in registry.d beside the registry, then each
    "include" glob's newest match (so a versioned plugin cache resolves to one copy)."""
    found = sorted((path.parent / "registry.d").glob("*.json"))
    for pattern in registry.get("include", []):
        matches = sorted(glob.glob(os.path.expanduser(pattern)), key=natural_key)
        if matches:
            found.append(Path(matches[-1]))
    return found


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

def marker_path(session_id: str, rule_id: str, text: str, shadow: bool = False) -> Path:
    digest = hashlib.sha256(f"{session_id}\0{rule_id}\0{text}".encode("utf-8", "replace")).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / ("resource-guard-shadow" if shadow else "resource-guard") / digest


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

SECRET = re.compile(r"(?i)((?:token|secret|password|passwd|api[_-]?key|authorization|bearer)[\"']?\s*[=:]?\s*)\S+"
                    r"|[A-Za-z0-9+/_=-]{32,}")


def redact(text: str, limit: int = 200) -> str:
    return SECRET.sub(lambda m: (m.group(1) or "") + "<redacted>", text)[:limit]


def log_event(registry: dict, event: dict) -> None:
    path = Path(registry.get("log") or DEFAULT_LOG).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}) + "\n")
    except OSError:
        pass


def normalize(payload: dict) -> dict:
    """Accept Claude Code (snake_case) and Copilot (camelCase, toolArgs as a JSON string) payloads."""
    args = payload.get("tool_input", payload.get("toolArgs"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"command": args}
    return {
        "session_id": payload.get("session_id") or payload.get("sessionId") or "",
        "tool_name": payload.get("tool_name") or payload.get("toolName") or "",
        "tool_input": args if isinstance(args, dict) else {},
        "cwd": payload.get("cwd") or "",
        # Claude Code's payload always carries transcript_path; Copilot's never does.
        "claude": isinstance(payload.get("transcript_path"), str) and payload["transcript_path"] != "",
        "copilot": bool(os.environ.get("COPILOT_HOOK_DEPTH")) or (
            payload.get("sessionId") is not None and not payload.get("session_id")),
    }


def shape(level: str, reason: str) -> dict:
    """Both shapes: Copilot reads the top-level fields, Claude Code reads hookSpecificOutput."""
    return {"permissionDecision": level, "permissionDecisionReason": reason,
            "hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": level,
                                   "permissionDecisionReason": reason}}


def field_values(target: dict, path: str) -> set[str]:
    """Values at a dotted path in a target record; `name[]` walks a list."""
    values = [target]
    for step in path.split("."):
        many, key = step.endswith("[]"), step[:-2] if step.endswith("[]") else step
        found = []
        for value in values:
            if isinstance(value, dict) and key in value:
                found.extend(value[key] if many and isinstance(value[key], list) else [value[key]])
        values = found
    return {str(v).casefold() for v in values if isinstance(v, (str, int))}


def registered_status(rule: Rule, text: str, state: dict) -> str | None:
    """`registered` when the command names a target the ledger registers, `unregistered` when it
    names one it does not, None when the rule has no such condition. A name the command does not
    spell literally counts as registered whenever a target of that kind exists."""
    condition = rule.registered
    if not condition:
        return None
    targets = state.get("targets") or []
    if condition.get("provider"):
        targets = [t for t in targets if (t.get("config") or {}).get("provider") == condition["provider"]]
    if condition.get("opaque") and search(condition["opaque"], text):
        return "registered" if targets else "unregistered"
    match = re.search(condition["capture"], text, FLAGS) if condition.get("capture") else None
    name = (match.groupdict().get("name") if match else None) or condition.get("default")
    if name is None or re.search(r"[$`*?\[\]{}%]", name):
        return "registered" if targets else "unregistered"
    names = {v for t in targets for f in condition.get("fields", []) for v in field_values(t, f)}
    return "registered" if name.casefold() in names else "unregistered"


def ask_or_deny(event: dict, reason: str) -> dict:
    if event["claude"]:
        return shape("ask", reason)
    return shape("deny", reason + " This client cannot show an approval prompt from a hook, so this is denied "
                                  "instead: ask the user to run the command in their own terminal.")


def ask_reason(rules: list[Rule]) -> str:
    lines = [f"Resource guard: this command acts on {', '.join('`' + r.resource['key'] + '`' for r in rules)}, "
             "which needs your approval."]
    for rule in rules:
        text = rule.rule.get("message") or rule.resource.get("message") or rule.resource.get("why")
        if text:
            lines.append(f"- `{rule.resource['key']}`: {text}")
    lines.append("Approving here applies to this exact command only.")
    return "\n".join(lines)


def evaluate(registry: dict, payload: dict, shadow: bool = False) -> tuple[dict | None, dict | None]:
    """Return (hook output or None, log event or None) for one tool call."""
    event = normalize(payload)
    session_id = event["session_id"]
    matches = matching_rules(registry, event["tool_name"], event["tool_input"], event["cwd"])
    if not matches:
        return None, None
    ids = [rule.id for rule, _ in matches]
    command = redact(str(event["tool_input"].get("command") or json.dumps(event["tool_input"])))
    record = {"session": session_id, "rules": ids, "text": command}
    if not session_id:
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: the hook got no session id."},
                {**record, "decision": "allow-no-session"})
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if problem and problem.startswith("busy"):
        return (shape("deny", "Resource guard: the coordinator ledger is busy (another session is writing it), so "
                              "this change to a shared resource could not be checked. Retry in a few seconds."),
                {**record, "decision": "deny-busy"})
    if state is None:
        policies = {rule.unreadable for rule, _ in matches}
        reason = f"Resource guard: {problem}, so this command on a shared resource cannot be checked."
        if "deny" in policies:
            return shape("deny", reason + " Fix the ledger, or ask the user."), {**record, "decision": "deny-unreadable"}
        if "ask" in policies:
            return ask_or_deny(event, reason), {**record, "decision": "ask-unreadable"}
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: {problem}."},
                {**record, "decision": "allow-unreadable", "problem": problem})
    if not shadow:
        prune_markers()
    mine = my_sessions(state, session_id)
    whole = json.dumps([event["tool_input"], event["cwd"]], sort_keys=True)
    unmet, asks = [], []
    for rule, text in matches:
        status = registered_status(rule, text, state)
        if status == "unregistered":
            otherwise = rule.registered.get("otherwise", "allow")
            if otherwise == "allow":
                continue
            if otherwise == "ask":
                asks.append(rule)
                continue
        if rule.mode == "ask":
            asks.append(rule)
            continue
        marker = marker_path(session_id, rule.id, whole, shadow)
        if status != "unregistered" and has_access(rule, state, mine):
            if not shadow:
                marker.unlink(missing_ok=True)
            continue
        # Copilot subagents carry their own session ids, which never match a claim, so a
        # strict rule would block them forever; they get the retry allowance instead.
        strict = (rule.strict or status == "unregistered") and not event["copilot"]
        unmet.append((rule, marker, strict))
    if unmet:
        retryable = all(not strict and not others(rule, state, mine) and marker.exists()
                        and time.time() - marker.stat().st_mtime < RETRY_WINDOW for rule, marker, strict in unmet)
        if retryable:
            for _, marker, _ in unmet:
                marker.unlink(missing_ok=True)
            return None, {**record, "rules": [r.id for r, _, _ in unmet], "decision": "allow-retry"}
        for rule, marker, strict in unmet:
            if not strict:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
        rules = [rule for rule, _, _ in unmet]
        return (shape("deny", deny_reason(rules, root, session_id, state, mine, flags)),
                {**record, "rules": [r.id for r in rules], "decision": "deny"})
    if asks:
        return ask_or_deny(event, ask_reason(asks)), {**record, "rules": [r.id for r in asks], "decision": "ask"}
    return None, {**record, "decision": "allow-held"}


def shadow_settings(registry: dict) -> dict | None:
    setting = registry.get("shadow")
    if os.environ.get("RESOURCE_GUARD_SHADOW") == "1" and not setting:
        setting = True
    if not setting:
        return None
    return setting if isinstance(setting, dict) else {}


def reference_decision(command: list[str], raw: str) -> str:
    """Run another guard on the same payload and read its decision. It gets its own temp
    directory, so its once-per-session markers do not affect the copy that enforces."""
    folder = Path(tempfile.gettempdir()) / "resource-guard-reference"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(command, input=raw, capture_output=True, text=True, timeout=10,
                                   env={**os.environ, "TMPDIR": str(folder), "TEMP": str(folder), "TMP": str(folder)})
        out = json.loads(completed.stdout) if completed.stdout.strip() else {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return f"error:{type(error).__name__}"
    decision = (out.get("hookSpecificOutput") or {}).get("permissionDecision") or out.get("permissionDecision")
    return decision or "allow"


def pre_tool(payload: dict, raw: str = "") -> dict | None:
    registry = load_registry()
    if registry is None:
        return None
    shadow = shadow_settings(registry)
    output, record = evaluate(registry, payload, shadow is not None)
    if shadow is None:
        if record:
            log_event(registry, record)
        return output
    ours = "allow"
    if output and "hookSpecificOutput" in output:
        ours = output["hookSpecificOutput"]["permissionDecision"]
    reference = reference_decision(shadow["compare"], raw or json.dumps(payload)) if shadow.get("compare") else None
    if record or (reference and reference != "allow"):
        event = normalize(payload)
        base = record or {"session": event["session_id"], "rules": [],
                          "text": redact(str(event["tool_input"].get("command", "")))}
        log_event(registry, {**base, "shadow": True, "ours": ours, **({"reference": reference} if reference else {})})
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
    """Cancel this harness session's requests, release its uses and manual claims, then leave."""
    registry = load_registry()
    session_id = normalize(payload)["session_id"]
    if registry is None or not session_id:
        return []
    # In shadow mode, record what would happen without touching the ledger.
    act = (lambda *_: "shadow") if shadow_settings(registry) is not None else coordinator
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
                        + act(root, "cancel", {"sessionId": request["owner"], "requestId": request["id"]}))
    for use in runtime.get("uses") or []:
        if use.get("owner") in mine:
            # Releasing a use keeps the target warm; only leave can park it.
            done.append(f"release-use {use['id']}: "
                        + act(root, "release-use", {"sessionId": use["owner"], "useId": use["id"]}))
    for claim in state.get("claims", []):
        if claim.get("owner") in mine and claim.get("kind") == "manual":
            done.append(f"release {claim['id']}: "
                        + act(root, "release", {"sessionId": claim["owner"], "claimId": claim["id"]}))
    for sid in sorted(mine):
        # The last runtime participant's leave parks (stops) the target; leave that to the session.
        if sid in busy:
            done.append(f"leave {sid}: skipped (runtime participant)")
        else:
            done.append(f"leave {sid}: " + act(root, "leave", {"sessionId": sid}))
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


def report(since_hours: float) -> int:
    """Summarise the guard log: decisions per rule and shadow agreement with a reference guard."""
    registry = load_registry() or {}
    path = Path(registry.get("log") or DEFAULT_LOG).expanduser()
    cutoff = time.time() - since_hours * 3600
    entries = []
    for file in (path.with_name(path.name + ".1"), path):
        if not file.exists():
            continue
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                when = time.mktime(time.strptime(entry["at"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, KeyError, json.JSONDecodeError):
                continue
            if when >= cutoff:
                entries.append(entry)
    print(f"{len(entries)} log entries in the last {since_hours:g} h ({path})")
    counts: dict[tuple[str, str], int] = {}
    for entry in entries:
        decision = entry.get("decision") or entry.get("event", "?")
        for rule in entry.get("rules") or ["-"]:
            counts[(rule, decision)] = counts.get((rule, decision), 0) + 1
    for (rule, decision), count in sorted(counts.items()):
        print(f"  {count:5d}  {decision:<18} {rule}")
    shadow = [e for e in entries if e.get("shadow") and "reference" in e]
    if shadow:
        agree = [e for e in shadow if e.get("ours") == e.get("reference")]
        print(f"shadow comparison: {len(agree)}/{len(shadow)} agree")
        for entry in [e for e in shadow if e not in agree][:20]:
            print(f"  ours={entry.get('ours'):<6} reference={entry.get('reference'):<6} "
                  f"{','.join(entry.get('rules') or ['-'])}  {entry.get('text', '')[:100]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-tool")
    sub.add_parser("session-end")
    sub.add_parser("validate")
    sub.add_parser("status")
    reporter = sub.add_parser("report")
    reporter.add_argument("--since", type=float, default=24, help="hours of log to read")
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
    if args.command == "report":
        return report(args.since)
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
        raw = sys.stdin.read()
        payload = json.loads(raw or "{}")
        if args.command == "pre-tool":
            decision = pre_tool(payload if isinstance(payload, dict) else {}, raw)
            if decision:
                print(json.dumps(decision))
        else:
            session_end(payload if isinstance(payload, dict) else {})
    except Exception as error:  # Fail open: a broken guard must never block work.
        print(json.dumps({"systemMessage": f"Resource guard skipped: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
