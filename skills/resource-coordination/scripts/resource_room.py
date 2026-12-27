#!/usr/bin/env python3
"""Resource ledger engine and CLI (schema 3).

The ledger records which agent sessions hold, wait for or have abandoned a
resource. It never starts, stops or configures anything itself. ``Ledger`` is the
importable engine; ``main`` is the command-line wrapper around ``Ledger.call``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _datetime
import functools
import hashlib
import json
import os
import pathlib
import platform
import re
import socket
import subprocess
import sys
import time
import unicodedata
import uuid
from typing import Any, Iterator

if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ledger_keys  # noqa: E402
import ledger_proc  # noqa: E402
import ledger_registry  # noqa: E402
import ledger_types  # noqa: E402

SCHEMA = 3
ENGINE_VERSION = "3.0.0"
DEFAULT_ROOT = "~/.resource-ledger"
LOCK_WAIT_MS = 5000
EVENT_LIMIT = 200
NOTE_LIMIT = 20
MESSAGE_LIMIT = 1000
RECORD_LIMIT = 1000
RETENTION_SECONDS = 7 * 86400

EXIT_CODES = {
    "Invalid": 2, "Path": 2, "Schema": 2,
    "Conflict": 3, "Generation": 3, "Barrier": 3, "Timeout": 3, "Cancelled": 3,
    "Registered": 3, "Overlap": 3, "Unregistered": 2, "UnknownPool": 2,
    "Owner": 4, "Locked": 4, "Orphaned": 4,
    "Host": 5, "Busy": 6, "Capacity": 6, "Command": 7,
}

ACTIONS = (
    "inspect", "join", "leave", "record", "message", "claim", "release", "cohort", "ready", "unready",
    "freeze", "thaw", "start", "stopped", "adopt", "note", "set-policy", "run", "register", "unregister", "report",
)


class RoomError(Exception):
    def __init__(self, code: str, message: str, exit_code: int | None = None, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code or EXIT_CODES.get(code, 5)
        self.data = data


class LockBusy(RoomError):
    """The state lock was not obtained, so nothing was read or changed."""


def fail(code: str, message: str, exit_code: int | None = None, data: Any = None) -> None:
    raise RoomError(code, message, exit_code, data)


def iso(epoch: float) -> str:
    stamp = _datetime.datetime.fromtimestamp(epoch, _datetime.timezone.utc)
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


def epoch_of(value: str) -> float:
    return _datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def compact_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        fail("Invalid", f"Value is not JSON-safe: {error}")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest().upper()


def new_id() -> str:
    return str(uuid.uuid4())


def require_map(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        fail("Invalid", f"{name} must be a JSON object.")
    return value


def required(value: dict[str, Any], name: str) -> Any:
    if name not in value or value[name] is None:
        fail("Invalid", f"Missing {name}.")
    return value[name]


# Session IDs that harnesses expose to an agent's shell commands, in priority order.
HARNESS_SESSION_VARIABLES = ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID")


def harness_session() -> str | None:
    for name in HARNESS_SESSION_VARIABLES:
        value = os.environ.get(name, "").strip()
        if value and len(value) <= 4096:
            return value
    return None


def text(value: dict[str, Any], name: str) -> str:
    result = required(value, name)
    if not isinstance(result, str) or not result.strip() or len(result) > 4096:
        fail("Invalid", f"{name} must be a nonempty string (maximum 4096 characters).")
    return result


def assert_id(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) or ".." in value:
        fail("Invalid", "Identifiers must be 1-128 ASCII letters, numbers, dots, underscores or hyphens, without traversal.")


def assert_generation(actual: Any, expected: Any) -> None:
    if isinstance(expected, bool) or not isinstance(expected, int):
        fail("Invalid", "An explicit integer generation is required.")
    if actual != expected:
        fail("Generation", f"Expected generation {expected}; current generation is {actual}.", 3)


def _is_windows() -> bool:
    return os.name == "nt"


DEVICE_PREFIX = re.compile(r"^\\\\[?.]\\(?=[A-Za-z]:)")  # `\\?\C:\x` is `C:\x`


def local_path(raw: str) -> pathlib.Path:
    """An absolute path with links followed, so that every spelling of it is one resource."""
    if _is_windows():
        raw = DEVICE_PREFIX.sub("", raw.replace("/", "\\"))
        if not re.fullmatch(r'[A-Za-z]:\\[^*?"<>|:]*', raw):
            fail("Path", "Use a path on a drive, such as C:\\repo, without wildcards.")
        if any(part.rstrip(". ") != part and part not in (".", "..") for part in raw.split("\\")):
            fail("Path", "Windows drops a dot or space at the end of a name; leave it out.")
    else:
        raw = re.sub(r"^//+", "/", raw)
    if re.search(r"[\x00-\x1f]", raw) or not pathlib.Path(raw).is_absolute():
        fail("Path", "Use an absolute path.")
    try:
        return pathlib.Path(DEVICE_PREFIX.sub("", str(pathlib.Path(raw).resolve())))
    except (OSError, RuntimeError) as error:
        fail("Path", f"Cannot resolve {raw}: {error}")


@contextlib.contextmanager
def lock_file(path: pathlib.Path) -> Iterator[None]:
    """Hold one persistent lock file exclusively; never unlink it."""
    if _is_windows():
        import msvcrt

        busy = PermissionError  # versions up to 1.0.0 open it unshared, which refuses even the open
    else:
        import fcntl

        busy = BlockingIOError
    deadline = time.monotonic() + LOCK_WAIT_MS / 1000
    while True:
        handle = None
        try:
            handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            if _is_windows():
                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError as error:
            if handle is not None:
                os.close(handle)
            if not isinstance(error, busy):
                fail("Path", f"Cannot open the lock file: {error}")
            if time.monotonic() >= deadline:
                raise LockBusy("Busy", f"Exclusive lock is held: {path}. Retry; never delete lock files.")
            time.sleep(0.025)
    try:
        yield
    finally:
        if _is_windows():
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        os.close(handle)


def _host_identity() -> str:
    if _is_windows():
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                machine, _ = winreg.QueryValueEx(key, "MachineGuid")
        except OSError as error:
            fail("Host", f"Cannot obtain the Windows machine identity: {error}")
        return digest(f"{machine}|{os.environ.get('COMPUTERNAME', socket.gethostname())}")
    if sys.platform.startswith("linux"):
        try:
            machine = pathlib.Path("/etc/machine-id").read_text(encoding="ascii").strip()
        except OSError as error:
            fail("Host", f"Cannot obtain the Linux host identity: {error}")
        return digest(f"{machine}|{socket.gethostname()}")
    if sys.platform == "darwin":
        try:
            info = subprocess.run(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                                  check=True, capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError) as error:
            fail("Host", f"Cannot obtain the macOS host identity: {error}")
        match = re.search(r'"IOPlatformUUID"\s*=\s*"([A-Fa-f0-9-]{36})"', info)
        if match is None:
            fail("Host", "Cannot obtain the macOS hardware UUID.")
        return digest(f"{match.group(1)}|{socket.gethostname()}")
    fail("Host", f"Unsupported platform: {platform.system()}")


def path_identity(root: pathlib.Path) -> str:
    return str(root).upper() if _is_windows() else str(root)


# What every record has. Without this check a damaged ledger would fail half way through a
# request, while the guard, which asks for that request, still trusted it.
RECORDS = {name: frozenset(fields.split()) for name, fields in {
    "sessions": "id purpose client joined seen left",
    "rooms": "id key name owner members generation barrier created",
    "claims": "id owner roomId kind resources created state busy runner note suspendedBy",
    "requests": "id owner roomId sequence resources pool waiter created deadline",
    "instances": "key type pool state source startedBy startedAt absentSince",
    "records": "id roomId owner key canonicalKey value created",
    "messages": "id roomId owner text data created",
}.items()}
BARRIER = frozenset("generation candidate cohort resources ready dirty frozen owner claimId participantClaimIds".split())
RESOURCE = frozenset(("kind", "identity", "mode"))


def _check_records(state: dict[str, Any]) -> None:
    for name, fields in RECORDS.items():
        for item in state[name]:
            barrier = item.get("barrier") if name == "rooms" else None
            resources = [*item.get("resources", ()), *(barrier["resources"] if barrier else ())]
            if not (fields <= item.keys() and (barrier is None or BARRIER <= barrier.keys())
                    and all(RESOURCE <= resource.keys() for resource in resources)):
                fail("State", f"Malformed state: a record in {name}.")


def _new_state(root: pathlib.Path, host: str, boot: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "engine": ENGINE_VERSION, "root": path_identity(root), "host": host, "boot": boot,
        "revision": 0, "sequence": 0,
        "sessions": [], "rooms": [], "claims": [], "requests": [], "instances": [],
        "pools": {}, "notes": {}, "types": {}, "aliases": {},
        "listings": {},  # unused, but version 0.5.0 on the same root refuses a state without it
        "records": [], "messages": [], "events": [], "history": [],
    }


def get_session(state: dict[str, Any], ident: str) -> dict[str, Any]:
    assert_id(ident)
    found = [item for item in state["sessions"] if item["id"] == ident]
    if len(found) != 1 or found[0]["left"]:
        fail("Owner", "Unknown or departed session. Reuse your own durable session ID.")
    return found[0]


def get_room(state: dict[str, Any], ident: str, owner: str = "") -> dict[str, Any]:
    assert_id(ident)
    found = [item for item in state["rooms"] if item["id"] == ident]
    if len(found) != 1:
        fail("Invalid", "Unknown room.")
    if owner and owner not in found[0]["members"]:
        fail("Owner", "Session is not a member of this room.")
    return found[0]


def _iso_key(value: str) -> str:
    if value != value.strip() or re.search(r"[\x00-\x1f]", value):
        fail("Invalid", "Keys cannot contain control characters or surrounding whitespace.")
    return unicodedata.normalize("NFC", value).upper()


def convert_resources(resources: Any, *, exclusive: bool = False, allow_empty: bool = False) -> list[dict[str, str]]:
    """Validate requested resources. ``Ledger.resolve`` then settles their keys inside the transaction."""
    if not isinstance(resources, list) or (not resources and not allow_empty):
        fail("Invalid", "resources must be a nonempty JSON array.")
    result: list[dict[str, str]] = []
    for item in resources:
        item = require_map(item, "resource")
        kind = text(item, "kind").lower()
        mode = text(item, "mode").lower()
        ident = text(item, "identity")
        if kind not in ("key", "path") or mode not in ("shared", "exclusive"):
            fail("Invalid", "Resource kind must be key/path and mode shared/exclusive.")
        if kind == "path":
            ident = path_identity(local_path(ident))
        result.append({"kind": kind, "identity": ident, "mode": "exclusive" if exclusive else mode})
    return result


def _path_covers(held: str, wanted: str) -> bool:
    left, right = held.casefold(), wanted.casefold()
    return left == right or right.startswith(left.rstrip("\\/") + os.sep)


def _path_overlap(first: str, second: str) -> bool:
    return _path_covers(first, second) or _path_covers(second, first)


def is_exclusive(claim: dict[str, Any]) -> bool:
    return any(item["mode"] == "exclusive" for item in claim["resources"])


def assert_no_state_overlap(state: dict[str, Any], resources: list[dict[str, Any]]) -> None:
    for item in resources:
        if item["kind"] == "path" and _path_overlap(item["identity"], state["root"]):
            fail("Path", "Declared resources cannot contain or overlap the ledger state root.")


def add_event(state: dict[str, Any], action: str, owner: str, message: str = "", at: str = "") -> None:
    state["events"].append({"id": new_id(), "at": at or iso(time.time()), "action": action, "owner": owner,
                            "message": message})
    del state["events"][:-EVENT_LIMIT]


def add_history(state: dict[str, Any], at: str, what: str, **details: Any) -> None:
    state["history"].append({"at": at, "what": what, **details})
    del state["history"][:-EVENT_LIMIT]


def load_registry(path: str | None) -> dict[str, Any]:
    try:
        return ledger_registry.load(path)
    except Exception as error:  # a malformed registry must not look like an empty one
        fail("Invalid", f"Cannot load the host registry: {error}")


class Blocked:
    """An acquisition that cannot proceed yet; a ``wait`` turns it into a queued request."""

    def __init__(self, code: str, message: str, data: Any = None) -> None:
        self.code = code
        self.message = message
        self.data = data


def _parse_wait(value: Any) -> tuple[float, float] | None:
    if value is None or value is False:
        return None
    options = {} if value is True else require_map(value, "wait")
    timeout_ms = options.get("timeoutMs", 300000)
    poll_ms = options.get("pollMs", 250)
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 0 <= timeout_ms <= 86_400_000:
        fail("Invalid", "wait.timeoutMs must be an integer from 0 to 86400000.")
    if isinstance(poll_ms, bool) or not isinstance(poll_ms, int) or not 50 <= poll_ms <= 5000:
        fail("Invalid", "wait.pollMs must be an integer from 50 to 5000.")
    return timeout_ms / 1000, poll_ms / 1000


class Ledger:
    """The schema 3 engine. ``call`` returns an action's data or raises ``RoomError``."""

    def __init__(self, root: Any, registry: dict[str, Any] | None = None, *, processes: Any = None,
                 clock: Any = None, sleep: Any = None, boot: Any = None,
                 caller: dict[str, Any] | None = None) -> None:
        source = registry or {}
        self.registry = {"clients": list(source.get("clients") or []), "warnings": list(source.get("warnings") or []),
                         "pools": {name.casefold(): pool for name, pool in (source.get("pools") or {}).items()}}
        self.processes = processes or ledger_proc.SystemProcesses()
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self._boot = boot
        self.caller = dict(caller or {"pid": os.getpid()})
        self.root = local_path(os.path.expanduser(str(root)))
        if str(self.root) == self.root.anchor:
            fail("Path", "A filesystem root is not a coordination directory.")
        self.root.mkdir(parents=True, exist_ok=True)
        self.host = _host_identity()

    def verify(self) -> None:
        """Raise what any action on this root would raise, without the lock."""
        state = self._read()
        try:
            self._sweep(state)  # every write starts with it; this one is not saved
        except (LookupError, TypeError, ValueError, AttributeError) as error:
            fail("State", f"Malformed state: {type(error).__name__}: {error}")

    # ------------------------------------------------------------------ snapshot

    def _read(self) -> dict[str, Any]:
        path = self.root / "state.json"
        fresh = _new_state(self.root, self.host, self.current_boot())
        if not path.exists():
            # A first write that was refused or interrupted leaves only the lock and pending snapshots.
            if any(p.name != "state.lock" and p.suffix != ".pending" for p in self.root.iterdir()):
                fail("State", "Refusing initialization of a nonempty/legacy root.", 5)
            return fresh
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if envelope["schema"] == 2:
                fail("Schema", "This root holds a schema 2 ledger, which this engine no longer reads. "
                     f"Nothing migrates: use the fresh root {DEFAULT_ROOT} (or pass --root).")
            if envelope["schema"] != SCHEMA:
                fail("Schema", "Unsupported snapshot schema.")
            state = envelope["data"]
            if envelope["sha256"] != digest(compact_json(state)):
                fail("State", "Snapshot integrity check failed; preserve it for reconciliation.")
            state.setdefault("types", {})
            state.setdefault("aliases", {})
            for field, value in fresh.items():
                if field != "listings" and type(state.get(field)) is not type(value):
                    fail("State", f"Malformed state: {field}.")
            _check_records(state)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            fail("State", f"Malformed state: {type(error).__name__}: {error}")
        if state["root"] != fresh["root"]:
            fail("State", "Snapshot belongs to another root.")
        if state["host"] != self.host:
            fail("Host", "Snapshot belongs to another host.")
        return state

    def _save(self, state: dict[str, Any]) -> None:
        state["revision"] += 1
        encoded = compact_json({"schema": SCHEMA, "sha256": digest(compact_json(state)), "data": state})
        pending = self.root / f"snapshot-{new_id()}.pending"
        with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(encoded.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        deadline = time.monotonic() + 2
        while True:
            try:
                return os.replace(pending, self.root / "state.json")
            except OSError as error:
                # Windows refuses to replace a file that a guard is reading at this moment.
                if not isinstance(error, PermissionError) or time.monotonic() >= deadline:
                    fail("State", f"Cannot commit snapshot; ownership remains at the last committed state. Preserve "
                         f"{pending}. {error}")
                time.sleep(0.025)

    # ------------------------------------------------------------------ plumbing

    def _now(self) -> str:
        return iso(self.clock())

    def current_boot(self) -> str:
        boot = self._boot() if callable(self._boot) else self._boot
        return str(boot) if boot is not None else ledger_proc.boot_id()

    def caller_identity(self) -> dict[str, Any]:
        pid = self.caller["pid"]
        return {"pid": pid, "started": self.caller.get("started", self.processes.started(pid))}

    @contextlib.contextmanager
    def txn(self, *, write: bool = True) -> Iterator[dict[str, Any]]:
        """A locked transaction. The sweep is saved even when the action itself fails.

        Without that, a refused call would leave a dead session's claims looking
        held to a guard that reads the snapshot directly.
        """
        refused: RoomError | None = None
        with lock_file(self.root / "state.lock"):
            fresh = not (self.root / "state.json").exists()
            state = self._read()
            swept = None
            if write:
                before = compact_json(state)
                self._sweep(state)
                after = compact_json(state)
                if after != before:
                    swept = json.loads(after)
            try:
                yield state
            except RoomError as error:
                if swept is None:
                    raise
                state, refused = swept, error
            if write or fresh:
                self._save(state)
        if refused is not None:
            raise refused

    def session(self, state: dict[str, Any], owner: str) -> dict[str, Any]:
        found = get_session(state, owner)
        found["seen"] = self._now()
        return found

    def call(self, action: str, request: dict[str, Any] | None = None) -> Any:
        if action not in ACTIONS:
            fail("Invalid", f"Unknown action: {action}")
        request = require_map({} if request is None else request, "Request")
        owner = text(request, "sessionId") if "sessionId" in request else ""
        if action not in ("join", "inspect") and not owner:
            fail("Invalid", "sessionId is required.")
        name = action.replace("-", "_")
        if action in ("ready", "unready", "freeze", "thaw"):
            handler = functools.partial(self._barrier_action, action)
        elif hasattr(self, "_do_" + name):
            handler = getattr(self, "_do_" + name)
        else:
            import resource_room_operations as operations

            handler = functools.partial(getattr(operations, name), self)
        try:
            return handler(request, owner)
        except ledger_keys.KeyFormatError as error:
            fail("Invalid", str(error))

    # ------------------------------------------------------------------ liveness and sweep

    def session_alive(self, session: dict[str, Any], boot_changed: bool, cache: dict[Any, bool] | None = None) -> bool:
        if session["left"] or boot_changed:
            return False
        client = session["client"]
        if client is None:
            return True
        return self._alive(client["pid"], client.get("started"), cache)

    def _alive(self, pid: int, started: Any, cache: dict[Any, bool] | None = None) -> bool:
        if cache is None:
            return self.processes.alive(pid, started)
        key = (pid, started)
        if key not in cache:
            cache[key] = self.processes.alive(pid, started)
        return cache[key]

    def _runner_alive(self, claim: dict[str, Any], cache: dict[Any, bool] | None = None) -> bool:
        runner = claim["runner"]
        return (claim["kind"] == "run" and runner is not None
                and self._alive(runner["pid"], runner.get("started"), cache))

    def _survivors(self, session: dict[str, Any]) -> bool:
        """Whether processes of a dead client still run.

        The first look records them; later looks follow only those, so a process
        that reuses the client's PID cannot add to the set.
        """
        client = session["client"]
        if client is None:
            return False
        table = self.processes.table()
        known = session.get("survivors")
        if known is None:
            found = ledger_proc.live_descendants(self.processes, client["pid"], client.get("started"), table)
        else:
            alive: dict[int, Any] = {}
            for pid, started, exe in known:
                if pid in table and table[pid][1] == exe and self.processes.alive(pid, started):
                    alive[pid] = (pid, started, exe)
                    for item in ledger_proc.live_descendants(self.processes, pid, started, table):
                        alive[item[0]] = item
            found = list(alive.values())
        session["survivors"] = [list(item) for item in found]
        return any(ledger_proc.counts_as_survivor(item[2]) for item in found)

    def _sweep(self, state: dict[str, Any]) -> None:
        at = self._now()
        boot = self.current_boot()
        boot_changed = state["boot"] != boot
        cache: dict[Any, bool] = {}
        by_id = {item["id"]: item for item in state["sessions"]}
        for claim in list(state["claims"]):
            if (claim["kind"] == "run" and claim["state"] in ("held", "orphaned") and claim["runner"]
                    and (boot_changed or not self._runner_alive(claim, cache))):
                owner = by_id.get(claim["owner"])
                if (owner is None or owner["left"]) and not is_exclusive(claim):
                    self._drop_claims(state, [claim["id"]], at, "run ended")
                else:
                    self._to_attention(state, claim, "run interrupted", at)
        for session in state["sessions"]:
            if not session["left"] and not self.session_alive(session, boot_changed, cache):
                self._depart(state, session, dead=True, at=at)
                self._orphan_claims(state, session, boot_changed, at)
        survived: dict[str, bool] = {}
        for claim in list(state["claims"]):
            if not claim["busy"]:
                continue
            still = not boot_changed and self._runner_alive(claim, cache)
            owner = by_id.get(claim["owner"])
            if not still and not boot_changed and owner is not None and "survivors" in owner:
                if owner["id"] not in survived:
                    survived[owner["id"]] = self._survivors(owner)
                still = survived[owner["id"]]
            if not still:
                claim["busy"] = False
                if not is_exclusive(claim):
                    self._drop_claims(state, [claim["id"]], at, "busy ended")
        state["requests"] = [
            item for item in state["requests"]
            if not boot_changed and self._alive(item["waiter"]["pid"], item["waiter"].get("started"), cache)]
        self._drop_empty(state, at)
        self._prune_barriers(state)
        self._prune(state)
        state["boot"] = boot

    def _drop_empty(self, state: dict[str, Any], at: str) -> None:
        """A departed session's claim over no resources protects nothing once its script has ended."""
        gone = {item["id"] for item in state["sessions"] if item["left"]}
        self._drop_claims(state, [claim["id"] for claim in state["claims"]
                                  if claim["owner"] in gone and not claim["resources"]
                                  and not self._runner_alive(claim)], at, "nothing held")

    def _prune(self, state: dict[str, Any]) -> None:
        """Forget what has been unused for the retention period, so writes stay fast."""
        now = self.clock()
        at = iso(now)

        def expired(stamp: str) -> bool:
            return now - epoch_of(stamp) >= RETENTION_SECONDS

        claimed_rooms = {claim["roomId"] for claim in state["claims"]}
        claimed_rooms.update(item["roomId"] for item in state["requests"])
        rooms = []
        for room in state["rooms"]:
            frozen = room["barrier"] is not None and room["barrier"]["frozen"]
            if room["members"] or room["id"] in claimed_rooms or frozen:
                room.pop("emptySince", None)
            elif expired(room.setdefault("emptySince", at)):
                continue
            rooms.append(room)
        state["rooms"] = rooms
        kept_rooms = {room["id"] for room in rooms}
        state["records"] = [item for item in state["records"] if item["roomId"] in kept_rooms]
        state["messages"] = [item for item in state["messages"]
                             if item["roomId"] is None or item["roomId"] in kept_rooms][-MESSAGE_LIMIT:]
        excess = len(state["records"]) - RECORD_LIMIT
        if excess > 0:
            idle = {room["id"] for room in rooms if not room["members"]}
            gone = {item["id"] for item in [r for r in state["records"] if r["roomId"] in idle][:excess]}
            state["records"] = [item for item in state["records"] if item["id"] not in gone]

        used = {claim["owner"] for claim in state["claims"]}
        used.update(item["owner"] for item in state["requests"])
        used.update(item["startedBy"] for item in state["instances"])
        for room in rooms:
            barrier = room["barrier"]
            if barrier is not None:
                used.update(barrier["cohort"], barrier["ready"], [barrier["owner"]])
        state["sessions"] = [
            item for item in state["sessions"]
            if not item["left"] or item["id"] in used or not expired(item.get("leftAt") or item["seen"])]

    def _drop_claims(self, state: dict[str, Any], ids: list[str], at: str, why: str) -> None:
        gone = set(ids)
        for claim in state["claims"]:
            if claim["id"] in gone:
                add_history(state, at, "claim-released", claimId=claim["id"], owner=claim["owner"], why=why)
        state["claims"] = [claim for claim in state["claims"] if claim["id"] not in gone]

    @staticmethod
    def _prune_barriers(state: dict[str, Any]) -> None:
        live = {claim["id"] for claim in state["claims"]}
        for room in state["rooms"]:
            barrier = room["barrier"]
            if barrier is not None:
                barrier["participantClaimIds"] = [item for item in barrier["participantClaimIds"] if item in live]

    def add_note(self, state: dict[str, Any], resources: list[dict[str, Any]], owner: str, body: str, at: str) -> None:
        for item in resources:
            if item["kind"] == "key":
                entries = state["notes"].setdefault(item["identity"], [])
                entries.append({"by": owner, "at": at, "text": body})
                del entries[:-NOTE_LIMIT]

    def _to_attention(self, state: dict[str, Any], claim: dict[str, Any], note: str, at: str) -> None:
        claim["resources"] = [item for item in claim["resources"] if item["mode"] == "exclusive"]
        claim.update(state="attention", pool=None, runner=None, note=note)
        add_history(state, at, "claim-attention", claimId=claim["id"], note=note)

    def _depart(self, state: dict[str, Any], session: dict[str, Any], *, dead: bool, at: str) -> None:
        sid = session["id"]
        session.update(left=True, leftAt=at)
        state["requests"] = [item for item in state["requests"] if item["owner"] != sid]
        for room in state["rooms"]:
            room["members"] = [member for member in room["members"] if member != sid]
            barrier = room["barrier"]
            if barrier is None:
                continue
            if sid in barrier["cohort"]:
                barrier["cohort"].remove(sid)
                barrier["ready"] = [member for member in barrier["ready"] if member != sid]
                if not barrier["frozen"]:
                    barrier["dirty"] = True
            if barrier["owner"] == sid:
                if not barrier["frozen"]:
                    room["barrier"] = None
                    room["generation"] += 1
                elif not dead:
                    self._thaw(state, room, at)

    def _orphan_claims(self, state: dict[str, Any], session: dict[str, Any], boot_changed: bool, at: str) -> None:
        owned = [claim for claim in state["claims"]
                 if claim["owner"] == session["id"] and claim["state"] in ("held", "attention")]
        if not owned:
            return
        survived = not boot_changed and self._survivors(session)
        released = []
        for claim in owned:
            running = not boot_changed and self._runner_alive(claim)
            busy = survived or running
            if claim["state"] == "attention":
                claim["busy"] = busy
            elif is_exclusive(claim):
                claim.update(state="orphaned", busy=busy, pool=claim["pool"] if running else None)
                add_history(state, at, "claim-orphaned", claimId=claim["id"], owner=session["id"])
            elif busy:
                claim["busy"] = True
            else:
                released.append(claim["id"])
        self._drop_claims(state, released, at, "owner died")

    def _thaw(self, state: dict[str, Any], room: dict[str, Any], at: str) -> None:
        barrier = room["barrier"]
        for claim in state["claims"]:
            if claim["id"] in barrier["participantClaimIds"]:
                claim["suspendedBy"] = None
        if barrier["claimId"]:
            self._drop_claims(state, [barrier["claimId"]], at, "thawed")
        room["generation"] += 1
        room["barrier"] = None

    # ------------------------------------------------------------------ conflicts

    def conflicts(self, first: list[dict[str, Any]], second: list[dict[str, Any]]) -> bool:
        for left in first:
            for right in second:
                if left["kind"] != right["kind"] or "exclusive" not in (left["mode"], right["mode"]):
                    continue
                if left["kind"] == "key":
                    if ledger_keys.overlaps(left["identity"], right["identity"]):
                        return True
                elif _path_overlap(left["identity"], right["identity"]):
                    return True
        return False

    def covers(self, held: list[dict[str, Any]], wanted: dict[str, Any]) -> bool:
        """True when ``held`` already gives the access ``wanted`` asks for."""
        for item in held:
            if item["kind"] != wanted["kind"] or (wanted["mode"] == "exclusive" and item["mode"] != "exclusive"):
                continue
            if item["kind"] == "key" and ledger_keys.covers(item["identity"], wanted["identity"]):
                return True
            if item["kind"] == "path" and _path_covers(item["identity"], wanted["identity"]):
                return True
        return False

    def claims_covering_key(self, state: dict[str, Any], key: str) -> list[dict[str, Any]]:
        probe = {"kind": "key", "identity": key, "mode": "shared"}
        return [claim for claim in state["claims"] if self.covers(claim["resources"], probe)]

    def blockers(self, state: dict[str, Any], resources: list[dict[str, Any]], *, owner: str | None = None,
                 skip: Any = ()) -> list[dict[str, Any]]:
        return [claim for claim in state["claims"]
                if claim["id"] not in skip and claim["owner"] != owner and self.conflicts(claim["resources"], resources)]

    @staticmethod
    def abandoned(state: dict[str, Any], claim: dict[str, Any]) -> bool:
        """True when only adoption can clear the claim, so waiting for it is pointless."""
        if claim["state"] == "orphaned":
            return True
        return (claim["state"] == "attention" and not claim["busy"]
                and any(item["id"] == claim["owner"] and item["left"] for item in state["sessions"]))

    def raise_blockers(self, state: dict[str, Any], blockers: list[dict[str, Any]], subject: str) -> None:
        for claim in blockers:
            if self.abandoned(state, claim):
                fail("Orphaned", f"{subject} conflicts with abandoned claim {claim['id']}; adopt it (or wait for its "
                     "processes to end) instead of waiting.", data={"claimId": claim["id"], "busy": claim["busy"]})
        claim = blockers[0]
        fail("Conflict", f"{subject} conflicts with claim {claim['id']}, owner {claim['owner']}, room {claim['roomId']}.")

    def invalidate_readiness(self, state: dict[str, Any], resources: list[dict[str, Any]]) -> None:
        wanted = [item for item in resources if item["mode"] == "exclusive"]
        if not wanted:
            return
        for room in state["rooms"]:
            barrier = room["barrier"]
            if barrier is not None and not barrier["frozen"] and self.conflicts(wanted, barrier["resources"]):
                barrier["ready"] = []
                barrier["dirty"] = True

    # ------------------------------------------------------------------ types

    def resolve_key(self, state: dict[str, Any], identity: Any,
                    types: dict[str, ledger_types.Type] | None = None) -> str:
        """The canonical key of a registered type, with an alias replaced by the type it points at."""
        types = ledger_types.load(state)[0] if types is None else types
        try:
            kind, _, rest = str(identity).partition(":")
            kind = kind.casefold()
            known = types.get(state["aliases"].get(kind, kind))
            if rest.startswith("/") and known and [part["kind"] for part in known.parts] == ["path"]:
                right = ledger_keys.render(known.data, {known.parts[0]["name"]: rest})
                fail("Invalid", f"A folder in a key is written with its slashes encoded; use {right!r}.")
            kind, _, rest = ledger_keys.canonical(identity).partition(":")
            kind = state["aliases"].get(kind, kind)
            if kind not in types:
                self.unregistered(types, kind)
            key = kind + ":" + rest
            ledger_keys.check_parts(key, types[kind].data)
            key = ledger_keys.settle(key, types[kind].data)
        except ledger_keys.KeyFormatError as error:
            fail("Invalid", str(error))
        return key

    def resolve(self, state: dict[str, Any], resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        types = ledger_types.load(state)[0]
        return [dict(item, identity=self.resolve_key(state, item["identity"], types)) if item["kind"] == "key"
                else item for item in resources]

    @staticmethod
    def unregistered(types: dict[str, ledger_types.Type], name: str) -> None:
        fail("Unregistered", f"No resource type {name!r} is registered. Registered: "
             f"{', '.join(sorted(types)) or 'none'}. Use one of them or register the type.",
             data={"types": {key: types[key].about for key in sorted(types)}})

    @staticmethod
    def type_entry(state: dict[str, Any], kind: ledger_types.Type) -> dict[str, Any]:
        return {**kind.data, "generation": state["types"][kind.name].get("generation"),
                "aliases": sorted(old for old, new in state["aliases"].items() if new == kind.name)}

    def type_view(self, state: dict[str, Any]) -> dict[str, Any]:
        types, warnings = ledger_types.load(state)
        return {"types": [self.type_entry(state, types[name]) for name in sorted(types)],
                "warnings": warnings + self.registry["warnings"]}

    # ------------------------------------------------------------------ pools

    def pool_names(self, state: dict[str, Any]) -> list[str]:
        return sorted(set(state["pools"]) | set(self.registry["pools"]))

    def pool_info(self, state: dict[str, Any], name: str) -> dict[str, Any]:
        """A pool as the ledger records it, under what the host file fixes."""
        if name not in self.pool_names(state):
            fail("UnknownPool", f"Unknown pool {name!r}. Known: {', '.join(self.pool_names(state)) or 'none'}. "
                 "`register` or `run` with newPool: true creates it.", data={"pools": self.pool_names(state)})
        stored, host = state["pools"].get(name, {}), self.registry["pools"].get(name, {})
        kind = host.get("kind") or stored.get("kind") or "instance"
        locked, cap = bool(host.get("locked")), host.get("max")
        size = host.get("size") if locked else None
        if size is None:
            size = stored.get("size") or host.get("size") or 1
        if cap is not None:
            size = min(size, cap)
        if kind == "slot":
            used = sum(1 for claim in state["claims"] if claim.get("pool") == name)
        else:
            used = sum(1 for item in state["instances"] if item["pool"] == name)
        return {"name": name, "kind": kind, "size": size, "max": cap, "locked": locked, "used": used,
                "free": max(size - used, 0), "over": max(used - size, 0)}

    def require_pool(self, state: dict[str, Any], name: str, kind: str, owner: str, create: bool) -> None:
        """``name`` must be a pool of ``kind``; ``create`` adds a missing one with one place."""
        stored = state["pools"].get(name)
        if stored and "kind" not in stored and not self.registry["pools"].get(name, {}).get("kind"):
            stored["kind"] = kind  # resized by version 0.5.0, which kept kinds in the host file
        if create and name not in self.pool_names(state):
            state["pools"][name] = {"kind": kind, "size": 1, "generation": 1, "by": owner, "at": self._now(),
                                    "reason": "created with newPool"}
        if self.pool_info(state, name)["kind"] != kind:
            article = "an" if kind == "instance" else "a"
            fail("Invalid", f"{name!r} is not {article} {kind} pool.")

    # ------------------------------------------------------------------ waiting

    def acquire(self, action: str, owner: str, wait: Any, attempt: Any, template: dict[str, Any],
                *, deadlock_check: bool = False) -> Any:
        """Run ``attempt`` until it stops returning ``Blocked`` or the optional wait ends.

        ``attempt(state, queued)`` mutates state and returns its result, or returns
        ``Blocked``. A blocked attempt with a wait becomes one queued request that
        is re-evaluated, in FIFO order, on every poll.
        """
        options = _parse_wait(wait)
        queued_id = None
        started = self.clock()
        try:
            while True:
                try:
                    with self.txn() as state:
                        self.session(state, owner)
                        queued = next((item for item in state["requests"] if item["id"] == queued_id), None)
                        if queued_id and queued is None:
                            fail("Cancelled", "The queued request was cancelled.")
                        outcome = attempt(state, queued)
                        if not isinstance(outcome, Blocked):
                            if queued is not None:
                                state["requests"].remove(queued)
                            queued_id = None
                            add_event(state, action, owner, at=self._now())
                            return outcome
                        if options is None:
                            fail(outcome.code, outcome.message, data=outcome.data)
                        if options[0] <= 0:
                            fail("Timeout", outcome.message)
                        if queued is None:
                            if any(item["owner"] == owner for item in state["requests"]):
                                fail("Conflict", "One queued request per session is allowed.")
                            if deadlock_check and any(
                                    claim["owner"] == owner and claim["state"] == "held" and claim["kind"] != "freeze"
                                    and is_exclusive(claim) for claim in state["claims"]):
                                fail("Conflict", "Waiting while holding exclusive claims can deadlock; release them or "
                                     "claim everything in one call.")
                            mine = [claim["resources"] for claim in state["claims"]
                                    if claim["owner"] == owner and claim["kind"] != "freeze"]
                            if deadlock_check and any(
                                    self.conflicts(item["resources"], held)
                                    for item in state["requests"] for held in mine):
                                fail("Conflict", "An earlier request waits for a claim you hold, so waiting behind "
                                     "it can deadlock; release that claim first.")
                            state["sequence"] += 1
                            queued = {"id": new_id(), "owner": owner, "sequence": state["sequence"],
                                      "roomId": template["roomId"], "resources": template["resources"],
                                      "pool": template["pool"], "waiter": self.caller_identity(), "created": self._now(),
                                      "deadline": iso(started + options[0])}
                            state["requests"].append(queued)
                            queued_id = queued["id"]
                except LockBusy:
                    # Contention must not cost a waiter its place; only the deadline ends the wait.
                    if options is None or options[0] - (self.clock() - started) <= 0.001:
                        raise
                    self.sleep(options[1])
                    continue
                remaining = options[0] - (self.clock() - started)
                if remaining <= 0.001:
                    # If the lock is busy the request goes with this process at the next sweep.
                    with contextlib.suppress(LockBusy):
                        self.cancel_requests(owner, [queued_id])
                    queued_id = None
                    fail("Timeout", f"Still blocked after {int(options[0] * 1000)}ms: {outcome.message}")
                self.sleep(min(options[1], remaining))
        except BaseException:
            if queued_id:
                with contextlib.suppress(Exception):
                    self.cancel_requests(owner, [queued_id])
            raise

    def cancel_requests(self, owner: str, ids: list[str]) -> None:
        with self.txn() as state:
            state["requests"] = [item for item in state["requests"] if item["id"] not in ids]

    def earlier_requests(self, state: dict[str, Any], owner: str, queued: dict[str, Any] | None) -> list[dict[str, Any]]:
        return [item for item in state["requests"] if item["owner"] != owner
                and (queued is None or item["sequence"] < queued["sequence"])]

    # ------------------------------------------------------------------ inspect

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        boot_changed = state["boot"] != self.current_boot()
        cache: dict[Any, bool] = {}
        return {
            "state": state,
            "alive": {item["id"]: self.session_alive(item, boot_changed, cache) for item in state["sessions"]},
            "pools": [self.pool_info(state, name) for name in self.pool_names(state)],
            "bootChanged": boot_changed,
            **self.type_view(state),
        }

    def _do_inspect(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn(write=False) as state:
            return self.view(state)

    # ------------------------------------------------------------------ sessions

    def _resolve_client(self, request: dict[str, Any]) -> dict[str, Any] | None:
        if self.processes.is_elevated():
            fail("Host", "Refusing to join from an elevated process: an elevated CLI cannot be tied to its client "
                 "and its sessions would never be seen as alive.")
        explicit = request.get("client")
        if explicit is None:
            explicit = os.environ.get("RESOURCE_LEDGER_CLIENT_PID", "").strip() or None
        if explicit is not None:
            if isinstance(explicit, dict):
                explicit = explicit.get("pid")
            try:
                if isinstance(explicit, bool):
                    raise ValueError
                pid = int(explicit)
            except (TypeError, ValueError):
                fail("Invalid", "client must be a process ID.")
            found = ledger_proc.identify(self.processes, pid)
            if found is None:
                fail("Invalid", f"Client process {pid} is not running.")
            return found
        return ledger_proc.find_client(self.processes, self.caller["pid"], self.registry["clients"])

    def _do_join(self, request: dict[str, Any], owner: str) -> Any:
        if "roomId" in request and "roomKey" in request:
            fail("Invalid", "Select either roomId or roomKey, never both.")
        canonical_key = _iso_key(text(request, "roomKey")) if "roomKey" in request else None
        client = client_session = None
        purpose = text(request, "purpose") if (not owner or "purpose" in request) else ""
        if not owner:
            client = self._resolve_client(request)
            client_session = text(request, "clientSession") if "clientSession" in request else harness_session()
        room_name = text(request, "name") if "name" in request else None
        with self.txn() as state:
            at = self._now()
            if owner:
                session = self.session(state, owner)
            else:
                session = {"id": new_id(), "purpose": purpose, "clientSession": client_session, "client": client,
                           "joined": at, "seen": at, "left": False}
                state["sessions"].append(session)
                owner = session["id"]
            room = None
            if "roomId" in request:
                room = get_room(state, text(request, "roomId"))
            elif canonical_key is not None:
                room = next((item for item in state["rooms"] if item["key"] == canonical_key), None)
            if room is None:
                room = {"id": new_id(), "key": canonical_key, "name": room_name or canonical_key or purpose,
                        "owner": owner, "members": [], "generation": 0, "barrier": None, "created": at}
                state["rooms"].append(room)
            if owner not in room["members"]:
                room["members"].append(owner)
            add_event(state, "join", owner, at=at)
            return {"sessionId": owner, "roomId": room["id"], "roomGeneration": room["generation"],
                    "roomKey": room["key"], "client": session["client"],
                    "nextCohortOnly": room["barrier"] is not None and owner not in room["barrier"]["cohort"],
                    **self.type_view(state)}

    def _do_leave(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn() as state:
            at = self._now()
            session = next((item for item in state["sessions"] if item["id"] == owner), None)
            if session is not None and not session["left"]:
                self._depart(state, session, dead=False, at=at)
                released = []
                for claim in state["claims"]:
                    if claim["owner"] != owner:
                        continue
                    if self._runner_alive(claim):
                        claim["busy"] = True
                        if claim["state"] == "held" and is_exclusive(claim):
                            claim["state"] = "orphaned"
                    elif claim["state"] == "held":
                        released.append(claim["id"])
                    elif claim["state"] == "attention":
                        claim.update(state="orphaned", busy=False, pool=None, needsRepair=True)
                self._drop_claims(state, released, at, "left")
                self._drop_empty(state, at)
                self._prune_barriers(state)
                add_event(state, "leave", owner, at=at)
            return {"sessionId": owner, "left": True}

    # ------------------------------------------------------------------ records and messages

    def _do_record(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn() as state:
            self.session(state, owner)
            room = get_room(state, text(request, "roomId"), owner)
            key = text(request, "key")
            canonical = _iso_key(key)
            if any(item["roomId"] == room["id"] and item["canonicalKey"] == canonical for item in state["records"]):
                fail("Conflict", "Room record key already exists; records are immutable, including for their creator.")
            record = {"id": new_id(), "roomId": room["id"], "owner": owner, "key": key, "canonicalKey": canonical,
                      "value": require_map(required(request, "value"), "value"), "created": self._now()}
            state["records"].append(record)
            add_event(state, "record", owner, at=record["created"])
            return record

    def _do_message(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn() as state:
            self.session(state, owner)
            room_id = request.get("roomId")
            room = None if room_id is None else get_room(state, text(request, "roomId"), owner)
            message = {"id": new_id(), "roomId": room["id"] if room else None, "owner": owner,
                       "text": text(request, "text"), "data": require_map(request.get("data", {}), "data"),
                       "created": self._now()}
            state["messages"].append(message)
            add_event(state, "message", owner, at=message["created"])
            return message

    # ------------------------------------------------------------------ claims

    def _do_claim(self, request: dict[str, Any], owner: str) -> Any:
        room_id = text(request, "roomId")
        wanted = convert_resources(required(request, "resources"))
        purpose = request.get("purpose")
        if purpose is not None and not isinstance(purpose, str):
            fail("Invalid", "purpose must be a string.")

        def attempt(state: dict[str, Any], queued: dict[str, Any] | None) -> Any:
            room = get_room(state, room_id, owner)
            resources = template["resources"] = self.resolve(state, wanted)
            assert_no_state_overlap(state, resources)
            blockers = self.blockers(state, resources, owner=owner)
            if blockers:
                if any(self.abandoned(state, item) for item in blockers):
                    self.raise_blockers(state, blockers, "Claim")
                return Blocked("Conflict", f"Resources conflict with claim {blockers[0]['id']}, owner "
                               f"{blockers[0]['owner']}, room {blockers[0]['roomId']}.")
            ahead = [item for item in self.earlier_requests(state, owner, queued)
                     if self.conflicts(item["resources"], resources)]
            if ahead:
                return Blocked("Busy", f"Resources are queued for by an earlier request ({ahead[0]['id']}).")
            self.invalidate_readiness(state, resources)
            claim = self.new_claim(state, owner, room["id"], "claim", resources, purpose)
            return {"claimId": claim["id"], "claim": claim}

        template = {"roomId": room_id, "resources": wanted, "pool": None}
        return self.acquire("claim", owner, request.get("wait"), attempt, template, deadlock_check=True)

    def new_claim(self, state: dict[str, Any], owner: str, room_id: str | None, kind: str,
                  resources: list[dict[str, Any]], purpose: str | None = None, **extra: Any) -> dict[str, Any]:
        claim = {"id": new_id(), "owner": owner, "roomId": room_id, "kind": kind, "resources": resources,
                 "purpose": purpose, "created": self._now(), "state": "held", "busy": False, "runner": None,
                 "note": None, "suspendedBy": None, "pool": None, **extra}
        state["claims"].append(claim)
        return claim

    def _do_release(self, request: dict[str, Any], owner: str) -> Any:
        claim_ids = list(request.get("claimIds") or ([request["claimId"]] if "claimId" in request else []))
        request_ids = list(request.get("requestIds") or ([request["requestId"]] if "requestId" in request else []))
        if not claim_ids and not request_ids:
            fail("Invalid", "Provide claimIds and/or requestIds.")
        if any(not isinstance(item, str) for item in claim_ids + request_ids):
            fail("Invalid", "claimIds and requestIds must be arrays of strings.")
        resolved = request.get("resolved")
        if resolved is not None and (not isinstance(resolved, str) or not resolved.strip()):
            fail("Invalid", "resolved must say what was checked or repaired.")
        with self.txn() as state:
            self.session(state, owner)
            for ident in claim_ids:
                claim = next((item for item in state["claims"] if item["id"] == ident), None)
                if claim is None:
                    fail("Invalid", f"Unknown claim {ident}.")
                if claim["owner"] != owner:
                    fail("Owner", "Only the owning session can release a claim.")
                if claim["kind"] == "freeze":
                    fail("Barrier", "A freeze claim is released by thaw, never directly.")
                if self._runner_alive(claim):
                    fail("Busy", "Its run script is still running; the claim is settled when the run ends.")
                if claim["state"] == "attention" and resolved is None:
                    fail("Conflict", "This claim needs attention; repair what its note describes, then release it "
                         "with resolved: what you checked or repaired.")
                if claim["suspendedBy"] is not None:
                    fail("Busy", "This claim is suspended by a frozen barrier; thaw before release.")
            for ident in request_ids:
                queued = next((item for item in state["requests"] if item["id"] == ident), None)
                if queued is None:
                    fail("Invalid", f"Unknown request {ident}.")
                if queued["owner"] != owner:
                    fail("Owner", "Only the requester can cancel a request.")
            at = self._now()
            for claim in state["claims"]:
                if claim["id"] in claim_ids and claim["state"] == "attention":
                    self.add_note(state, claim["resources"], owner, f"resolved: {resolved}", at)
            self._drop_claims(state, claim_ids, at, "released")
            state["requests"] = [item for item in state["requests"] if item["id"] not in request_ids]
            self._prune_barriers(state)
            add_event(state, "release", owner, at=at)
            return {"released": claim_ids, "cancelled": request_ids}

    # ------------------------------------------------------------------ barriers

    def _cohort_claim_ids(self, state: dict[str, Any], room: dict[str, Any]) -> list[str]:
        barrier = room["barrier"]
        return [claim["id"] for claim in state["claims"]
                if claim["kind"] == "claim" and claim["state"] == "held" and claim["roomId"] == room["id"]
                and claim["owner"] in barrier["cohort"] and claim["suspendedBy"] is None
                and all(self.covers(barrier["resources"], item) for item in claim["resources"])]

    def _assert_available(self, state: dict[str, Any], resources: list[dict[str, Any]], skip: list[str]) -> None:
        assert_no_state_overlap(state, resources)
        blockers = self.blockers(state, resources, skip=skip)
        if blockers:
            self.raise_blockers(state, blockers, "The candidate's resources")

    def _do_cohort(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn() as state:
            self.session(state, owner)
            room = get_room(state, text(request, "roomId"), owner)
            if room["barrier"] is not None and room["owner"] != owner:
                fail("Owner", "An existing candidate remains owned by its captain until thaw.")
            assert_generation(room["generation"], required(request, "expectedGeneration"))
            if room["barrier"] is not None and room["barrier"]["frozen"]:
                fail("Conflict", "Thaw before changing the cohort/candidate.")
            cohort = required(request, "cohort")
            if not isinstance(cohort, list) or not cohort or len(set(cohort)) != len(cohort):
                fail("Invalid", "cohort must be an explicit, nonempty, unique session ID array.")
            if any(not isinstance(member, str) or member not in room["members"] for member in cohort):
                fail("Invalid", "Every cohort participant must already be a room member.")
            resources = self.resolve(state, convert_resources(required(request, "resources"), exclusive=True))
            assert_no_state_overlap(state, resources)
            room["owner"] = owner
            room["generation"] += 1
            room["barrier"] = {"generation": room["generation"], "candidate": text(request, "candidate"),
                               "cohort": cohort, "resources": resources, "ready": [], "dirty": False,
                               "frozen": False, "owner": owner, "claimId": None, "participantClaimIds": []}
            add_event(state, "cohort", owner, at=self._now())
            return room["barrier"]

    def _barrier_action(self, action: str, request: dict[str, Any], owner: str) -> Any:
        with self.txn() as state:
            self.session(state, owner)
            room = get_room(state, text(request, "roomId"), owner)
            barrier = room["barrier"]
            if barrier is None:
                fail("Invalid", "Define an explicit cohort first.")
            assert_generation(barrier["generation"], required(request, "generation"))
            if text(request, "candidate") != barrier["candidate"]:
                fail("Generation", "Candidate mismatch.")
            if action in ("ready", "unready"):
                if barrier["frozen"]:
                    fail("Conflict", "Frozen participants cannot change readiness.")
                if owner not in barrier["cohort"]:
                    fail("Owner", "Late joiners must wait for the next cohort generation.")
                if action == "ready":
                    if barrier["dirty"]:
                        fail("Generation", "An exclusive claim invalidated the candidate. Define a new cohort generation.")
                    self._assert_available(state, barrier["resources"], self._cohort_claim_ids(state, room))
                    if owner not in barrier["ready"]:
                        barrier["ready"].append(owner)
                else:
                    barrier["ready"] = [member for member in barrier["ready"] if member != owner]
            elif barrier["owner"] != owner:
                fail("Owner", "Only the barrier owner may freeze/thaw.")
            elif action == "freeze":
                if barrier["frozen"] or barrier["dirty"] or any(member not in barrier["ready"] for member in barrier["cohort"]):
                    fail("Barrier", "The exact cohort/candidate must be ready and unfrozen.")
                if any(item["owner"] == owner for item in state["requests"]):
                    fail("Conflict", "Cancel queued requests before freezing claims.")
                participants = self._cohort_claim_ids(state, room)
                self._assert_available(state, barrier["resources"], participants)
                claim = self.new_claim(state, owner, room["id"], "freeze", barrier["resources"])
                barrier.update(claimId=claim["id"], participantClaimIds=participants, frozen=True)
                for held in state["claims"]:
                    if held["id"] in participants:
                        held["suspendedBy"] = {"roomId": room["id"], "generation": barrier["generation"],
                                               "freezeClaimId": claim["id"]}
            else:
                if not barrier["frozen"]:
                    fail("Barrier", "The barrier is not frozen.")
                self._thaw(state, room, self._now())
            add_event(state, action, owner, at=self._now())
            return {"roomId": room["id"], "generation": room["generation"], "barrier": room["barrier"]}


# ---------------------------------------------------------------------- command line

def resolve_root(explicit: str | None, registry: dict[str, Any]) -> str:
    return explicit or os.environ.get("RESOURCE_LEDGER_ROOT") or registry.get("root") or DEFAULT_ROOT


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Resource ledger for cooperating agent sessions")
    parser.add_argument("--root")
    parser.add_argument("--registry")
    parser.add_argument("--action", required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--request-file")
    group.add_argument("--request-json", default="{}")
    args = parser.parse_args(argv)
    try:
        request = (json.loads(pathlib.Path(args.request_file).read_text(encoding="utf-8")) if args.request_file
                   else json.loads(args.request_json))
        request = require_map(request, "Request")
        if args.action not in ACTIONS:
            fail("Invalid", f"Unknown action: {args.action}")
        registry = load_registry(args.registry)
        data = Ledger(resolve_root(args.root, registry), registry).call(args.action, request)
        print(compact_json({"ok": True, "action": args.action, "data": data}))
        return 0
    except RoomError as error:
        body: dict[str, Any] = {"ok": False, "code": error.code, "message": str(error)}
        if error.data is not None:
            body["data"] = error.data
        print(compact_json(body))
        return error.exit_code
    except (json.JSONDecodeError, OSError, UnicodeError) as error:
        print(compact_json({"ok": False, "code": "Invalid", "message": str(error)}))
        return 2
    except Exception as error:  # callers read JSON, whatever happens
        print(compact_json({"ok": False, "code": "Unexpected", "message": f"{type(error).__name__}: {error}"}))
        return 5


if __name__ == "__main__":
    sys.modules.setdefault("resource_room", sys.modules[__name__])
    raise SystemExit(main())
