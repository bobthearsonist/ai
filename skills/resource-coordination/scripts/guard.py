#!/usr/bin/env python3
"""Hook that checks shell commands and MCP tool calls against the resource ledger.

Sessions register resource types in the ledger, each with the command words and tool calls that
act on it (scripts/ledger_types.py). Before a call runs, the guard reads the ledger snapshot
and denies one that changes a resource the calling client session has not claimed
exclusively, naming the requests that would give it access.

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: leave every ledger session of the client session.
  check        Show what a command or tool call needs from the ledger.
  validate     Check the host file and the registered types; exit non-zero on errors.
  status       Show sessions, claims, instances and types (read-only).
  report       Summarise the guard log, including shadow-mode agreement with a reference guard.

Shadow mode ("shadow" in the host file, or RESOURCE_GUARD_SHADOW=1) evaluates every call and
logs the decision, optionally next to a reference guard's decision, but enforces nothing.

Design rules:
  - No ledger means no effect. The guard never creates one and reads it without the lock.
  - Fail open: when the guard, the host file or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.

It runs before every shell command and MCP tool call, so modules only some paths need are imported there.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # `python -I` leaves the script's folder off the path
    sys.path.insert(0, str(HERE))

import ledger_keys  # noqa: E402
import ledger_registry  # noqa: E402
import ledger_types  # noqa: E402

COORDINATOR = HERE / "resource_room.py"
DEFAULT_LOG = Path.home() / ".local" / "state" / "resource-coordination" / "guard.log"
OWN_PLUGIN = "resource-coordination"
SHELL_TOOLS = ("bash", "powershell", "monitor")
SCHEMA = 3
READ_RETRY = 0.2            # seconds to wait out a writer replacing the snapshot
LEDGER_TIMEOUT = 6
REFERENCE_BUDGET = 5        # seconds; the hook's own timeout is 15
MARKER_MAX_AGE = 86400      # markers older than this are deleted
LOG_MAX_BYTES = 5 * 1024 * 1024
HELD_STATES = ("held", "attention")  # an orphaned claim is not access
PURPOSE = "<what you are about to do>"


# Host ----------------------------------------------------------------------

def root_path(host: dict) -> Path:
    return Path(os.environ.get("RESOURCE_LEDGER_ROOT") or host["root"]).expanduser()


def plugin_name() -> str:
    """The name of the plugin this copy of the guard runs for (its own name outside a plugin)."""
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root:
        try:
            data = json.loads((Path(root) / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            if isinstance(data.get("name"), str) and data["name"]:
                return data["name"]
        except (OSError, ValueError, AttributeError):
            pass
    return OWN_PLUGIN


def installed_guards() -> set[str]:
    """Names of this plugin and of every installed plugin that ships a copy of the guard."""
    names = {plugin_name().casefold()}
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for base in (claude / "plugins", Path.home() / ".copilot" / "installed-plugins"):
        for depth in range(1, 6):
            for manifest in base.glob("*/" * depth + ".claude-plugin/plugin.json"):
                root = manifest.parent.parent
                if not ((root / "scripts" / "guard.py").is_file() or any(root.glob("skills/*/scripts/guard.py"))):
                    continue
                try:
                    names.add(str(json.loads(manifest.read_text(encoding="utf-8"))["name"]).casefold())
                except (OSError, ValueError, KeyError, TypeError):
                    pass
    return names


def another_guard_enforces(host: dict) -> bool:
    named = host["guard"]
    return bool(named) and named.casefold() != plugin_name().casefold()


def shadow_settings(host: dict) -> dict | None:
    """The host file decides; the environment can only turn shadow on when the file does
    not mention it at all, so `"shadow": false` always enforces."""
    setting = host.get("shadow")
    if "shadow" not in host and os.environ.get("RESOURCE_GUARD_SHADOW") == "1":
        setting = True
    if not setting:
        return None
    return setting if isinstance(setting, dict) else {}


# Ledger --------------------------------------------------------------------

def read_ledger(root: Path) -> dict | None:
    """The state in the ledger's snapshot, read without the lock; None when there is no ledger.

    Raises OSError or ValueError when there is one that cannot be read.
    """
    deadline = time.monotonic() + READ_RETRY
    while True:
        try:
            raw = (root / "state.json").read_bytes()
            break
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:  # Windows refuses a read while the file is being replaced
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)
    envelope = json.loads(raw.decode("utf-8"))
    state = envelope.get("data") if isinstance(envelope, dict) and envelope.get("schema") == SCHEMA else None
    if not isinstance(state, dict) or not all(isinstance(state.get(name, []), list)
                                              for name in ("sessions", "rooms", "claims", "instances")):
        raise ValueError(f"not a schema {SCHEMA} snapshot")
    return state


def engine_refusal(root: Path) -> str | None:
    """Why the coordinator would refuse this ledger (another machine's, a damaged one), if it would.

    A deny is only fair while the requests it prints can work.
    """
    import resource_room
    deadline = time.monotonic() + READ_RETRY
    while True:
        try:
            return resource_room.Ledger(root).verify()
        except resource_room.RoomError as error:
            if time.monotonic() >= deadline:
                return f"{error.code}: {error}"
            time.sleep(0.02)


def my_sessions(state: dict, client_session: str) -> list[str]:
    return [s["id"] for s in state.get("sessions", [])
            if s.get("clientSession") == client_session and not s.get("left")]


def keys_of(claim: dict, exclusive_only: bool = False) -> list[str]:
    return [r["identity"] for r in claim.get("resources", [])
            if r.get("kind") == "key" and (not exclusive_only or r.get("mode") == "exclusive")]


def active(claim: dict, states: tuple = HELD_STATES) -> bool:
    """A claim its owner may act on. One suspended by a frozen barrier waits for the thaw."""
    return claim.get("state", "held") in states and not claim.get("suspendedBy")


def covered(held: list[str], wanted: str) -> bool:
    try:
        return any(ledger_keys.covers(key, wanted) for key in held)
    except ledger_keys.KeyFormatError:
        return False


def overlapping(keys: list[str], wanted: list[str]) -> bool:
    try:
        return any(ledger_keys.overlaps(key, other) for key in keys for other in wanted)
    except ledger_keys.KeyFormatError:
        return False


def recorded(state: dict) -> set[str]:
    found = set()
    for item in state.get("instances", []):
        try:
            found.add(ledger_keys.canonical(item["key"]))
        except (ledger_keys.KeyFormatError, KeyError, TypeError):
            pass
    return found


# Deny text -----------------------------------------------------------------

def quoted(text: str, powershell: bool) -> str:
    return "'" + text.replace("'", "''") + "'" if powershell else shlex.quote(text)


def cli(root: Path, powershell: bool) -> str:
    python, coordinator, folder = (quoted(str(word), powershell) for word in (sys.executable, COORDINATOR, root))
    return f"{'& ' if powershell else ''}{python} {coordinator} --root {folder}"


def coordinator_call(root: Path, powershell: bool, action: str, **request) -> list[str]:
    """The lines an agent runs for one coordinator action, in the shell that was denied."""
    text = json.dumps(request)  # ASCII, so no console code page or PowerShell curly quote can change it
    if not powershell:
        return [f"{cli(root, False)} --action {action} --request-json {quoted(text, False)}"]
    # Windows PowerShell strips the quotes inside a JSON argument, so it goes through a file.
    return ["$request = [IO.Path]::GetTempFileName()",
            f"[IO.File]::WriteAllText($request, {quoted(text, True)})",
            f"{cli(root, True)} --action {action} --request-file $request"]


def holder_lines(state: dict, mine: list[str], session: str, wanted: list[str], missing: list[str],
                 call) -> list[str]:
    """What stands between the session and the keys, with the call that clears it where one does."""
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    lines = []
    for claim in state.get("claims", []):
        theirs = keys_of(claim)
        if not overlapping(theirs, wanted):
            continue
        shown = ", ".join(f"`{key}`" for key in theirs)
        owner = claim.get("owner")
        if owner in mine:
            if claim.get("suspendedBy"):
                lines.append(f"- Your claim on {shown} is suspended by a frozen barrier: only the session that "
                             "froze it may act until it thaws.")
            elif active(claim) and not keys_of(claim, exclusive_only=True):
                lines.append(f"- You hold only a shared claim on {shown}. Changing it needs an exclusive one: "
                             "release this one first, then claim exclusively:")
                lines += call("release", owner, claimIds=[claim.get("id")])
            elif owner != session and overlapping(theirs, missing):
                lines.append(f"- {shown} is held by another ledger session of yours. Release it there once its work "
                             "is done:")
                repaired = {"resolved": "<what you repaired>"} if claim.get("state") == "attention" else {}
                lines += call("release", owner, claimIds=[claim.get("id")], **repaired)
            continue
        holder = sessions.get(owner, {})
        status = claim.get("state", "held") + (", busy" if claim.get("busy") else "")
        lines.append(f"- {shown} ({status}): \"{claim.get('purpose') or holder.get('purpose', '?')}\" "
                     f"since {claim.get('created', '?')}")
        gone = claim.get("state") == "orphaned" or claim.get("state") == "attention" and holder.get("left")
        if gone and claim.get("busy"):
            lines.append("  Its session is gone but its processes still run; wait for them.")
        elif gone:
            lines.append("  Its session is gone, which is not access for you. If it really is, take the claim over:")
            lines += call("adopt", claimId=claim.get("id"))
        elif claim.get("state") == "attention":
            lines.append(f"  Needs attention ({claim.get('note')}): its owner repairs that, then releases it "
                         "with `resolved`.")
    return lines


def deny_reason(unmet: list, types: dict, state: dict, mine: list[str], root: Path, session_id: str,
                powershell: bool, noun: str = "command") -> str:
    """``unmet`` holds (need, keys with no claim, instances not recorded). ``noun`` says what was denied."""
    rooms: dict[str, str] = {}  # each ledger session of this client session, and a room it is in
    for room in state.get("rooms", []):
        rooms.update((member, room["id"]) for member in room.get("members", []) if member in mine)
    session = next(iter(rooms), "<sessionId>")
    missing = list(dict.fromkeys(key for _, keys, _ in unmet for key in keys))
    unstarted = list(dict.fromkeys(key for _, _, keys in unmet for key in keys))
    wanted = list(dict.fromkeys(missing + unstarted))

    def call(action: str, owner: str = session, **request) -> list[str]:
        place = {"roomId": rooms.get(owner, "<roomId>")} if action != "release" else {}
        return coordinator_call(root, powershell, action, sessionId=owner, **place, **request)

    def holder(key: str) -> str:
        """The session of mine whose claim covers the key: only that one may start it."""
        return next((claim["owner"] for claim in state.get("claims", []) if claim.get("owner") in rooms
                     and active(claim, ("held",)) and covered(keys_of(claim, exclusive_only=True), key)), session)

    lines = [f"Resource guard: this {noun} changes a shared resource, so take access to it first."]
    for need, keys, starting in unmet:
        shown = ", ".join(f"`{key}`" for key in dict.fromkeys(keys + starting))
        lines.append(f"- `{need.type}` ({types[need.type].about}): needs {shown}.")
        if not need.spelled:
            if types[need.type].shared and noun != "command":
                continue  # there is only one instance to name
            lines.append(f"  The {noun} does not spell out which instance it acts on (a variable, --all or no "
                         f"name), so it needs the whole type. Naming the instance in the {noun} avoids that.")
    if not rooms:
        lines += ["", "This session has not joined the ledger. Join, then use the sessionId and roomId it returns:",
                  *coordinator_call(root, powershell, "join", purpose=PURPOSE, roomKey=wanted[0],
                                    clientSession=session_id)]
    if missing:
        # The ledger refuses to queue a session that already holds something exclusively: it could deadlock.
        holding = any(claim.get("owner") == session and claim.get("state", "held") == "held"
                      and claim.get("kind") != "freeze" and any(r.get("mode") == "exclusive"
                                                                 for r in claim.get("resources", []))
                      for claim in state.get("claims", []))
        advice = ("Claim it all at once (you cannot wait while you hold an exclusive claim: if this is refused, "
                  "release what you hold and claim everything together with `wait`)" if holding
                  else "Claim it all at once (`wait` queues behind other sessions)")
        lines += ["", advice + f", then run the {noun} again:",
                  *call("claim", purpose=PURPOSE, **({} if holding else {"wait": {"timeoutMs": 60000}}),
                        resources=[{"kind": "key", "identity": key, "mode": "exclusive"} for key in missing])]
    shared = list(dict.fromkeys(need.type for need, _, _ in unmet if types[need.type].shared))
    if shared:
        lines += ["", f"Other sessions may rely on {', '.join(f'`{name}`' for name in shared)} without a claim. Before "
                      f"you run the {noun}, warn them through your client or with this host message, and wait for "
                      "objections:",
                  *coordinator_call(root, powershell, "message", sessionId=session, roomId=None,
                                    text="<what you will change and when>")]
    if unstarted:
        lines += ["", "This command starts an instance. Record it with `start` first (it takes a place in the pool, "
                      "if the type has one), and call `stopped` once it is gone:"]
        for key in unstarted:
            lines += call("start", holder(key), instance=key)
    held = holder_lines(state, mine, session, wanted, missing, call)
    if held:
        lines += ["", "In the way:", *held]
    fields = "`guard`, `starts` or `via`" if noun == "command" else "`tools`"
    lines += ["", f"If these words are wrong for this {noun}, any session may change them at any time: edit "
                  f"{fields} in the definition and register it again:"]
    for name in dict.fromkeys(need.type for need, _, _ in unmet):
        definition = {k: v for k, v in types[name].data.items() if v not in (None, [])}
        request = {"sessionId": session, "definition": definition,
                   "expectedGeneration": state["types"][name].get("generation"), "reason": "<why they are wrong>"}
        lines += coordinator_call(root, powershell, "register", **request)
    return "\n".join(lines)


# Log -----------------------------------------------------------------------

# Secrets after a key word, credentials in URLs, and long tokens. Paths are kept: a slash is
# not part of a token, so locations stay readable for tuning patterns.
SECRET = (r"(?i)(authorization[\"']?\s*[=:]\s*(?:bearer|basic|token|digest)?\s*)\S+"
          r"|((?:token|secret|password|passwd|api[_-]?key|x-auth[\w-]*|bearer)[\"']?\s*[=:]?\s*)\S+"
          r"|((?:\s-u|--user)\s+[^\s:]+:)\S+"
          r"|((?:\s-a|--pass(?:word)?)[\s=]+)\S+"
          r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
          r"|(?![0-9a-fA-F]{32,}\b)[A-Za-z0-9+_=-]{32,}")


def redact(text: str, limit: int = 400) -> str:
    text = text[:limit * 10]  # the token pattern takes quadratic time on a long run of digits

    def keep_prefix(match):
        return next((g for g in match.groups() if g), "") + "<redacted>"
    return re.sub(SECRET, keep_prefix, text)[:limit]


def log_path(host: dict) -> Path:
    return Path(host.get("log") or DEFAULT_LOG).expanduser()


def log_event(host: dict, event: dict) -> None:
    path = log_path(host)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}) + "\n")
    except OSError:
        pass


def first_notice(session_id: str, text: str) -> bool:
    """True once per client session for the same text."""
    if not session_id:
        return True
    import hashlib
    import tempfile
    folder = Path(tempfile.gettempdir()) / "resource-guard"
    digest = hashlib.sha256(f"{session_id}\0{text}".encode("utf-8", "replace")).hexdigest()[:24]
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / digest).touch(exist_ok=False)
    except FileExistsError:
        return False
    except OSError:
        return True
    for marker in folder.glob("*"):
        try:
            if marker.stat().st_mtime < time.time() - MARKER_MAX_AGE:
                marker.unlink()
        except OSError:
            pass
    return True


# Hook ----------------------------------------------------------------------

def normalize(payload: dict) -> dict:
    """Accept Claude Code (snake_case) and Copilot (camelCase, toolArgs as a JSON string) payloads."""
    args = payload.get("tool_input", payload.get("toolArgs"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"command": args}
    claude = bool(payload.get("transcript_path"))  # Claude Code always sends it; Copilot never does
    return {
        "session_id": str(payload.get("session_id") or payload.get("sessionId") or ""),
        "tool_name": str(payload.get("tool_name") or payload.get("toolName") or ""),
        "tool_input": args if isinstance(args, dict) else {},
        "cwd": str(payload.get("cwd") or ""),
        "client": "claude" if claude else "copilot" if "toolArgs" in payload or "sessionId" in payload else "other",
    }


def shape(reason: str) -> dict:
    """Both shapes: Copilot reads the top-level fields, Claude Code reads hookSpecificOutput."""
    decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
    return {**decision, "hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}


def is_shell(tool: str) -> bool:
    return tool.casefold() in SHELL_TOOLS


def log_text(event: dict) -> str:
    """What the log says about a call. Other tools' arguments can hold form values or messages,
    so they are left out altogether."""
    return redact(event["tool_input"]["command"]) if is_shell(event["tool_name"]) else event["tool_name"][:400]


def evaluate(host: dict, event: dict) -> tuple[dict | None, dict | None, list[str]]:
    """Return (deny output or None, log record or None, warnings) for one shell command or tool call."""
    root = root_path(host)
    try:
        state = read_ledger(root)
    except (OSError, ValueError) as error:
        return None, None, [f"Resource guard is off: the ledger at {root} cannot be read "
                            f"({type(error).__name__}: {error})."]
    if state is None:
        return None, None, []
    types, warnings = ledger_types.load(state)
    if is_shell(event["tool_name"]):
        noun, powershell = "command", event["tool_name"].casefold() == "powershell"
        needs = ledger_types.needs(types, event["tool_input"]["command"], event["cwd"], powershell)
    else:
        # The printed requests need a shell; Claude Code has Bash on Windows too, other clients may not.
        noun, powershell = "tool call", os.name == "nt" and event["client"] != "claude"
        needs = ledger_types.tool_needs(types, event["tool_name"], event["tool_input"], event["cwd"])
    if not needs:
        return None, None, warnings
    record = {"session": event["session_id"], "text": log_text(event), "cwd": event["cwd"],
              "tool": event["tool_name"], "client": event["client"],
              "types": list(dict.fromkeys(need.type for need in needs))}
    if noun != "command":
        record["patterns"] = [need.pattern for need in needs]
    session_id = event["session_id"]
    if not session_id:
        output = {"systemMessage": f"Resource guard allowed a {noun} on {', '.join(record['types'])} unchecked: "
                                   "the hook got no session id."}
        return output, {**record, "decision": "allow-no-session"}, warnings
    mine = my_sessions(state, session_id)

    def keys_in(*states: str) -> list[str]:
        return [key for claim in state.get("claims", []) if claim.get("owner") in mine and active(claim, states)
                for key in keys_of(claim, exclusive_only=True)]

    # The ledger records a start only under a `held` claim, so one in `attention` is not enough for it.
    held, startable = keys_in(*HELD_STATES), keys_in("held")
    running = recorded(state)
    unmet = []
    for need in needs:
        unstarted = [key for key in need.keys if need.starts and ledger_keys.canonical(key) not in running]
        missing = [key for key in need.keys if not covered(startable if key in unstarted else held, key)]
        if missing or unstarted:
            unmet.append((need, missing, unstarted))
    if not unmet:
        return None, {**record, "decision": "allow-held"}, warnings
    refusal = engine_refusal(root)
    if refusal:
        return None, None, [f"Resource guard is off: the coordinator refuses the ledger at {root} ({refusal})."]
    reason = deny_reason(unmet, types, state, mine, root, session_id, powershell, noun)
    record["types"] = list(dict.fromkeys(need.type for need, _, _ in unmet))
    return shape(reason), {**record, "decision": "deny"}, warnings


def start_reference(command: list[str], raw: str):
    """Start another guard on the same payload. It gets its own temp directory, so its
    once-per-session markers do not affect the copy that enforces."""
    import subprocess
    import tempfile
    folder = Path(tempfile.gettempdir()) / "resource-guard-reference"
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TMPDIR": str(folder), "TEMP": str(folder), "TMP": str(folder)}
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace", env=env,
                                   **({"start_new_session": True} if os.name == "posix" else {}))
    except OSError as error:
        return error
    return process, raw, time.time()


def finish_reference(started) -> tuple[str, str]:
    """Return (decision, reason). A crash, a non-zero exit or output on stderr is an error,
    never an allow, so a broken reference cannot look like agreement."""
    import signal
    import subprocess
    if isinstance(started, OSError):
        return f"error:{type(started).__name__}", ""
    process, raw, began = started
    try:
        out, err = process.communicate(raw, timeout=max(0.1, REFERENCE_BUDGET - (time.time() - began)))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL) if os.name == "posix" else process.kill()
        except OSError:
            process.kill()
        process.communicate()
        return "error:timeout", ""
    if process.returncode == 2:  # the standard hook way to block
        return "deny", redact(err.strip(), 200)
    if process.returncode:
        return f"error:exit {process.returncode}", redact(err.strip(), 200)
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        return "error:output", redact(out.strip(), 200)
    specific = data.get("hookSpecificOutput") if isinstance(data.get("hookSpecificOutput"), dict) else {}
    decision = specific.get("permissionDecision") or data.get("permissionDecision")
    if not decision and data.get("decision") == "block":
        decision = "deny"
    reason = specific.get("permissionDecisionReason") or data.get("permissionDecisionReason") or data.get("reason")
    return (str(decision) if decision else "allow"), redact(str(reason or ""), 200)


def pre_tool(payload: dict, raw: str = "") -> dict | None:
    event = normalize(payload)
    if not event["tool_name"] or (is_shell(event["tool_name"])
                                  and not isinstance(event["tool_input"].get("command"), str)):
        return None
    try:
        host = ledger_registry.load()
    except ledger_registry.RegistryError as error:
        message = f"Resource guard is off: the host file is unusable ({error})."
        return {"systemMessage": message} if first_notice(event["session_id"], message) else None
    if another_guard_enforces(host):
        return None
    shadow = shadow_settings(host)
    started = start_reference(shadow["compare"], raw or json.dumps(payload)) if shadow and shadow.get("compare") \
        else None
    output, record, warnings = evaluate(host, event)
    unseen = [text for text in host["warnings"] + warnings if first_notice(event["session_id"], text)]
    for text in unseen:
        log_event(host, {"session": event["session_id"], "event": "warning", "problem": text})
    if shadow is None:
        if record:
            log_event(host, record)
        if unseen:
            output = dict(output or {})
            output["systemMessage"] = " ".join(filter(None, [output.get("systemMessage"), *unseen]))
        return output
    ours = (output or {}).get("permissionDecision", "allow")
    reference, reference_reason = finish_reference(started) if started is not None else (None, "")
    if record or reference in ("deny", "ask"):
        record = record or {"session": event["session_id"], "types": [], "cwd": event["cwd"],
                            "tool": event["tool_name"], "client": event["client"], "text": log_text(event)}
        # A reason names keys, which can come from a tool's arguments: see `log_text`.
        shell = is_shell(event["tool_name"])
        reasons = {"our_reason": redact((output or {}).get("permissionDecisionReason", ""), 200),
                   **({"reference_reason": reference_reason} if reference else {})} if shell else {}
        log_event(host, {**record, "shadow": True, "ours": ours, **({"reference": reference} if reference else {}),
                         **reasons})
    return None


def leave(root: Path, session: str) -> str:
    import subprocess
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", "leave",
             "--request-json", json.dumps({"sessionId": session})],
            capture_output=True, text=True, timeout=LEDGER_TIMEOUT)
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError) as error:
        return type(error).__name__
    return "ok" if envelope.get("ok") else str(envelope.get("code"))


def session_end(payload: dict) -> list[str]:
    """Leave every ledger session of this client session; the engine settles what they held."""
    session_id = normalize(payload)["session_id"]
    try:
        host = ledger_registry.load()
    except ledger_registry.RegistryError:
        return []
    if not session_id or another_guard_enforces(host):
        return []
    root = root_path(host)
    try:
        state = read_ledger(root)
    except (OSError, ValueError) as error:
        done = [f"skipped: {type(error).__name__}: {error}"]
    else:
        if state is None:
            return []
        # In shadow mode, record what would happen without touching the ledger.
        shadow = shadow_settings(host) is not None
        done = [f"leave {sid}: " + ("shadow" if shadow else leave(root, sid))
                for sid in my_sessions(state, session_id)]
    log_event(host, {"session": session_id, "event": "session-end", "actions": done})
    return done


# Commands for people -------------------------------------------------------

def validate(host: dict) -> int:
    for warning in host["warnings"]:
        print(f"warning: {warning}")
    if host["guard"] and host["guard"].casefold() not in installed_guards():
        print(f"warning: no installed copy of the guard belongs to a plugin named {host['guard']!r}, so no copy "
              "may be enforcing")
    root = root_path(host)
    try:
        problems = ledger_types.load(read_ledger(root) or {})[1]
    except (OSError, ValueError) as error:
        problems = [f"the ledger at {root} cannot be read ({type(error).__name__}: {error})"]
    for problem in problems:
        print(f"problem: {problem}")
    print(f"{'failed' if problems else 'ok'}: host file {ledger_registry.registry_path()}, ledger {root}")
    return 1 if problems else 0


def check(host: dict, text: str, cwd: str, tool: str) -> int:
    types, problems = ledger_types.load(read_ledger(root_path(host)) or {})
    for problem in problems:
        print(f"problem: {problem}")
    if is_shell(tool):
        needs = ledger_types.needs(types, text, cwd, tool.casefold() == "powershell")
    else:
        arguments = json.loads(text)
        if not isinstance(arguments, dict):
            raise ValueError("a tool's arguments are one JSON object, such as {}")
        needs = ledger_types.tool_needs(types, tool, arguments, cwd)
    for need in needs:
        print(f"{need.type}: {', '.join(need.keys)}" + (" (starts)" if need.starts else "")
              + ("" if need.spelled else " (name not spelled)") + f"  <- {need.pattern}")
    return 0


def status(host: dict) -> int:
    root = root_path(host)
    try:
        state = read_ledger(root)
    except (OSError, ValueError) as error:
        print(f"ledger {root}: {type(error).__name__}: {error}")
        return 1
    if state is None:
        print(f"no ledger at {root}")
        return 0
    print(f"ledger {root}")
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    live = [s for s in sessions.values() if not s.get("left")]
    print(f"live sessions: {len(live)}")
    for session in live:
        print(f"  {session['id']}  client={session.get('clientSession') or '-'}  \"{session.get('purpose', '')}\"")
    print(f"claims: {len(state.get('claims', []))}")
    for claim in state.get("claims", []):
        keys = ", ".join(f"{r['identity']} ({r['mode']})" for r in claim.get("resources", []))
        flags = claim.get("state", "held") + (", busy" if claim.get("busy") else "") \
            + (", suspended" if claim.get("suspendedBy") else "")
        note = f" - {claim['note']}" if claim.get("note") else ""
        purpose = claim.get("purpose") or sessions.get(claim.get("owner"), {}).get("purpose", "?")
        print(f"  {claim['id']}  {claim.get('kind')}  {keys}  [{flags}]  by \"{purpose}\"{note}")
    if state.get("requests"):
        print(f"queued requests: {len(state['requests'])}")
    print(f"instances: {len(state.get('instances', []))}")
    for instance in state.get("instances", []):
        print(f"  {instance.get('key')}  {instance.get('source', '?')}  pool={instance.get('pool')}")
    types, problems = ledger_types.load(state)
    print(f"types: {len(types)}")
    for name, kind in sorted(types.items()):
        print(f"  {name}  pool={kind.pool}  {kind.about}")
    for problem in problems:
        print(f"problem: {problem}")
    return 0


def report(host: dict, since_hours: float, min_samples: int = 20) -> int:
    """Summarise the guard log: decisions per type and shadow agreement with a reference guard."""
    path = log_path(host)
    cutoff = time.time() - since_hours * 3600
    entries = []
    for file in (path.with_name(path.name + ".1"), path):
        if not file.exists():
            continue
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                when = time.mktime(time.strptime(entry["at"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, KeyError, TypeError):
                continue
            if when >= cutoff:
                entries.append(entry)
    print(f"{len(entries)} log entries in the last {since_hours:g} h ({path})")
    counts: dict[tuple[str, str], int] = {}
    for entry in entries:
        for name in entry.get("types") or ["-"]:
            key = (name, entry.get("decision") or entry.get("event", "?"))
            counts[key] = counts.get(key, 0) + 1
    for (name, decision), count in sorted(counts.items()):
        print(f"  {count:5d}  {decision:<18} {name}")
    shadow = [e for e in entries if e.get("shadow") and "reference" in e]
    if not shadow:
        return 0
    compared = [e for e in shadow if not str(e["reference"]).startswith("error")]
    differ = [e for e in compared if e.get("ours") != e["reference"]]
    print(f"shadow comparison: {len(compared) - len(differ)}/{len(compared)} agree, "
          f"{len(shadow) - len(compared)} reference errors")
    per_type: dict[str, list[int]] = {}
    for entry in compared:
        for name in entry.get("types") or ["(none)"]:
            per_type.setdefault(name, [0, 0])[entry.get("ours") == entry["reference"]] += 1
    print(f"per type (disagree/agree; fewer than {min_samples} samples is not yet proven):")
    for name, (bad, good) in sorted(per_type.items()):
        print(f"  {bad:4d}/{good:<4d} {name}" + ("" if bad + good >= min_samples else "  not yet proven"))
    for entry in differ[:20]:
        print(f"  ours={entry.get('ours')} reference={entry['reference']} "
              f"{','.join(entry.get('types') or ['-'])} cwd={entry.get('cwd', '')}  {entry.get('text', '')[:120]}")
    return 0


def people(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    sub.add_parser("status")
    reporter = sub.add_parser("report")
    reporter.add_argument("--since", type=float, default=24, help="hours of log to read")
    reporter.add_argument("--min-samples", type=int, default=20, help="samples a type needs to count as proven")
    checker = sub.add_parser("check")
    checker.add_argument("--tool", default="Bash", help="Bash, PowerShell or the full name of an MCP tool")
    checker.add_argument("--cwd", default="")
    checker.add_argument("text", help="the shell command, or an MCP tool's arguments as a JSON object")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        host = ledger_registry.load()
        if args.command == "validate":
            return validate(host)
        if args.command == "status":
            return status(host)
        if args.command == "report":
            return report(host, args.since, args.min_samples)
        return check(host, args.text, args.cwd, args.tool)
    except (OSError, ValueError) as error:
        print(error)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    hook = argv[0] if argv else ""
    if hook not in ("pre-tool", "session-end"):
        return people(argv)
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", "replace")  # not the console code page
        payload = json.loads(raw or "{}")
        payload = payload if isinstance(payload, dict) else {}
        if hook == "session-end":
            session_end(payload)
        elif decision := pre_tool(payload, raw):
            print(json.dumps(decision))
    except Exception as error:  # Fail open: a broken guard must never block work.
        print(json.dumps({"systemMessage": f"Resource guard skipped: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
