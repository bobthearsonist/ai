#!/usr/bin/env python3
"""Resource ledger engine and CLI (schema 3).

The ledger records which agent sessions hold, wait for or have abandoned a
resource. It never starts, stops or configures anything itself. ``Ledger`` is the
importable engine; ``main`` is the command-line wrapper around ``Ledger.call``.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import datetime as _datetime
import hashlib
import json
import os
import pathlib
import platform
import re
import socket
import stat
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
    "Owner": 4, "Locked": 4, "Orphaned": 4,
    "Host": 5, "Busy": 6, "Capacity": 6, "Command": 7, "Listing": 7,
}

ACTIONS = (
    "inspect", "join", "leave", "record", "message", "claim", "release", "cohort", "ready", "unready",
    "freeze", "thaw", "start", "stopped", "adopt", "note", "set-policy", "run",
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


def _canonical_path(raw: str, *, must_exist: bool = False, file: bool = False) -> pathlib.Path:
    if not isinstance(raw, str) or not raw or re.search(r"[\x00-\x1f]", raw):
        fail("Path", "An absolute local path is required.")
    path = pathlib.Path(raw)
    if not path.is_absolute():
        fail("Path", "Use an absolute local path.")
    if _is_windows():
        if not re.match(r"^[A-Za-z]:\\", raw) or "/" in raw or re.search(r'[*?"<>|]', raw):
            fail("Path", "Use a fully qualified local drive path with backslashes, without wildcards or alternate streams.")
        if re.search(r"^[A-Za-z]:\\", raw) is None:
            fail("Path", "UNC and device paths are unsupported.")
        for part in raw[3:].split("\\"):
            if (part in (".", "..") or part.endswith((" ", "."))
                    or re.match(r"(?i)^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\.|$)", part)):
                fail("Path", f"Ambiguous or traversal path component: {part}")
        if len(raw) >= 2 and raw[1] == ":":
            drive_type = _windows_drive_type(raw[:3])
            if drive_type != 3:
                fail("Path", "Coordination and resource paths must use a local fixed drive, not network/removable storage.")
    elif raw.startswith("//"):
        fail("Path", "Network paths are unsupported.")
    else:
        if any(part in (".", "..") for part in re.split(r"[/\\]", raw)):
            fail("Path", "Traversal path components are unsupported.")

    try:
        _assert_no_symlink_ancestors(path)
        full = path.resolve(strict=False)
    except OSError as error:
        fail("Path", f"Cannot resolve path: {error}")
    if must_exist and not full.exists():
        fail("Path", f"Path does not exist: {full}")
    _assert_local_filesystem(full)
    if file and (not full.is_file() or full.is_symlink()):
        fail("Path", f"Expected an existing regular file: {full}")
    if file and full.exists():
        try:
            if full.stat().st_nlink > 1:
                fail("Path", "Hard-linked files are ambiguous resource identities.")
        except OSError as error:
            fail("Path", f"Cannot establish file identity: {error}")
    return full


def _assert_local_filesystem(path: pathlib.Path) -> None:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if sys.platform.startswith("linux"):
        network_types = {
            "9p", "afs", "ceph", "cifs", "davfs", "fuse.sshfs", "glusterfs", "nfs", "nfs4", "smb3",
        }
        try:
            best: tuple[int, str] = (-1, "")
            for line in pathlib.Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
                fields = line.split()
                separator = fields.index("-")
                mountpoint = fields[4].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
                mount = pathlib.Path(mountpoint)
                try:
                    if probe == mount or mount in probe.parents:
                        if len(str(mount)) > best[0]:
                            best = (len(str(mount)), fields[separator + 1])
                except ValueError:
                    continue
        except (OSError, ValueError, IndexError) as error:
            fail("Path", f"Cannot determine the local filesystem for {path}: {error}")
        if best[0] < 0:
            fail("Path", f"Cannot determine the mounted filesystem for {path}.")
        if best[1].casefold() in network_types:
            fail("Path", "Coordination state and resources must use local storage, not a network filesystem.")
    elif sys.platform == "darwin":
        try:
            fs_type = subprocess.run(
                ["/usr/bin/stat", "-f", "%T", str(probe)], check=True,
                capture_output=True, text=True, timeout=5,
            ).stdout.strip().casefold()
        except (OSError, subprocess.SubprocessError) as error:
            fail("Path", f"Cannot determine the local filesystem for {path}: {error}")
        if fs_type in {"nfs", "smbfs", "webdav", "afpfs", "sshfs"}:
            fail("Path", "Coordination state and resources must use local storage, not a network filesystem.")


def _windows_drive_type(root: str) -> int:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetDriveTypeW.argtypes = (ctypes.c_wchar_p,)
    kernel32.GetDriveTypeW.restype = ctypes.c_uint
    return int(kernel32.GetDriveTypeW(root))


def _assert_no_symlink_ancestors(path: pathlib.Path) -> None:
    current = path
    while True:
        try:
            if current.exists() or current.is_symlink():
                if current.is_symlink():
                    fail("Path", f"Symbolic links/reparse points are unsupported: {current}")
                if _is_windows():
                    import ctypes

                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    kernel32.GetFileAttributesW.argtypes = (ctypes.c_wchar_p,)
                    kernel32.GetFileAttributesW.restype = ctypes.c_uint
                    attrs = kernel32.GetFileAttributesW(str(current))
                    if attrs != 0xFFFFFFFF and attrs & 0x400:
                        fail("Path", f"Symbolic links/reparse points are unsupported: {current}")
        except OSError as error:
            fail("Path", f"Cannot safely inspect path ancestor {current}: {error}")
        if current.parent == current:
            break
        current = current.parent


def _safe_resource_path(raw: str) -> pathlib.Path:
    full = _canonical_path(raw)
    if not full.is_dir():
        if full.is_file():
            try:
                if full.stat().st_nlink > 1:
                    fail("Path", "Hard-linked files are ambiguous resource identities.")
            except OSError as error:
                fail("Path", f"Cannot establish file identity: {error}")
        return full
    pending = [full]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    child = pathlib.Path(entry.path)
                    if entry.is_symlink():
                        fail("Path", f"A subtree claim cannot traverse a symbolic link/reparse descendant: {child}")
                    if _is_windows():
                        import ctypes

                        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                        kernel32.GetFileAttributesW.argtypes = (ctypes.c_wchar_p,)
                        kernel32.GetFileAttributesW.restype = ctypes.c_uint
                        attrs = kernel32.GetFileAttributesW(str(child))
                        if attrs != 0xFFFFFFFF and attrs & 0x400:
                            fail("Path", f"A subtree claim cannot traverse a symbolic link/reparse descendant: {child}")
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(child)
                    elif entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink > 1:
                        fail("Path", f"A hard-linked descendant makes this subtree ambiguous: {child}")
        except RoomError:
            raise
        except OSError as error:
            fail("Path", f"Cannot establish an alias-free resource subtree {full}: {error}")
    return full


def _skip_ws(source: str, index: int) -> int:
    while index < len(source) and source[index] in " \t\r\n":
        index += 1
    return index


def _raw_member(source: str, name: str) -> str:
    """Return a JSON object's property's original bytes for legacy checksum validation."""
    decoder = json.JSONDecoder()
    index = _skip_ws(source, 0)
    if index >= len(source) or source[index] != "{":
        fail("State", "Malformed snapshot envelope.", 5)
    index += 1
    while True:
        index = _skip_ws(source, index)
        if index >= len(source) or source[index] == "}":
            break
        key, index = decoder.raw_decode(source, index)
        index = _skip_ws(source, index)
        if index >= len(source) or source[index] != ":":
            fail("State", "Malformed snapshot envelope.", 5)
        start = _skip_ws(source, index + 1)
        _, end = decoder.raw_decode(source, start)
        if key == name:
            return source[start:end]
        index = _skip_ws(source, end)
        if index < len(source) and source[index] == ",":
            index += 1
        else:
            break
    fail("State", f"Missing snapshot.{name}.", 5)


def _lock_file(path: pathlib.Path, *, wait_ms: int = 2000) -> tuple[Any, bool]:
    """Open and exclusively lock one persistent lock file; never unlink it."""
    _canonical_path(str(path))
    created = False
    deadline = time.monotonic() + wait_ms / 1000
    if _is_windows():
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        )
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        create_new = 1
        open_always = 4
        invalid = wintypes.HANDLE(-1).value
        handle = kernel32.CreateFileW(str(path), 0xC0000000, 0, None, create_new, 0x80 | 0x00200000, None)
        if handle == invalid:
            error = ctypes.get_last_error()
            if error == 80:
                handle = kernel32.CreateFileW(str(path), 0xC0000000, 0, None, open_always, 0x80 | 0x00200000, None)
            else:
                fail("Path", f"Cannot safely open lock file {path} (Windows error {error}).")
        else:
            created = True
        while handle == invalid:
            error = ctypes.get_last_error()
            if error != 32 or time.monotonic() >= deadline:
                raise LockBusy("Busy", f"Exclusive lock is held: {path}. Retry; never delete lock files.", 6)
            time.sleep(0.025)
            handle = kernel32.CreateFileW(str(path), 0xC0000000, 0, None, open_always, 0x80 | 0x00200000, None)
        return _WindowsLock(handle, path, kernel32), created

    import fcntl

    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        try:
            fd = os.open(path, flags, 0o600)
            created = True
        except FileExistsError:
            flags &= ~os.O_EXCL
            fd = os.open(path, flags, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink > 1:
            fail("Path", f"Lock must be a regular file: {path}.")
    except OSError as error:
        fail("Path", f"Cannot safely open lock file {path}: {error}")
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _PosixLock(fd), created
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise LockBusy("Busy", f"Exclusive lock is held: {path}. Retry; never delete lock files.", 6)
            time.sleep(0.025)


class _PosixLock:
    def __init__(self, fd: int) -> None:
        self.fd = fd

    def write(self, data: bytes) -> None:
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, data)
        os.fsync(self.fd)

    def close(self) -> None:
        import fcntl

        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


class _WindowsLock:
    def __init__(self, handle: Any, path: pathlib.Path, kernel32: Any) -> None:
        self.handle = handle
        self.path = path
        self.kernel32 = kernel32
        import ctypes
        from ctypes import wintypes

        self.kernel32.SetFilePointerEx.argtypes = (
            wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD,
        )
        self.kernel32.SetFilePointerEx.restype = wintypes.BOOL
        self.kernel32.SetEndOfFile.argtypes = (wintypes.HANDLE,)
        self.kernel32.SetEndOfFile.restype = wintypes.BOOL
        self.kernel32.WriteFile.argtypes = (
            wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
        )
        self.kernel32.WriteFile.restype = wintypes.BOOL
        self.kernel32.FlushFileBuffers.argtypes = (wintypes.HANDLE,)
        self.kernel32.FlushFileBuffers.restype = wintypes.BOOL

    def write(self, data: bytes) -> None:
        import ctypes
        from ctypes import wintypes

        if not self.kernel32.SetFilePointerEx(self.handle, 0, None, 0) or not self.kernel32.SetEndOfFile(self.handle):
            fail("State", f"Cannot truncate lock owner metadata for {self.path}.", 5)
        written = wintypes.DWORD()
        buffer = ctypes.create_string_buffer(data)
        if not self.kernel32.WriteFile(self.handle, buffer, len(data), ctypes.byref(written), None):
            fail("State", f"Cannot write lock owner metadata for {self.path}.", 5)
        self.kernel32.FlushFileBuffers(self.handle)

    def close(self) -> None:
        self.kernel32.CloseHandle(self.handle)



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


def _lock_owner(lock: Any, action: str, session_id: str, started: Any) -> None:
    payload = {"token": new_id(), "action": action, "sessionId": session_id, "pid": os.getpid(),
               "processStarted": started, "acquired": iso(time.time())}
    lock.write(compact_json(payload).encode("utf-8"))


def _canonical_root(root: pathlib.Path) -> str:
    return str(root).upper() if _is_windows() else str(root)


def _new_state(root: pathlib.Path, host: str, boot: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "engine": ENGINE_VERSION, "root": _canonical_root(root), "host": host, "boot": boot,
        "revision": 0, "sequence": 0,
        "sessions": [], "rooms": [], "claims": [], "requests": [], "instances": [],
        "pools": {}, "notes": {}, "listings": {},
        "records": [], "messages": [], "events": [], "history": [],
    }


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _record(value: Any, name: str, fields: tuple[str, ...]) -> None:
    if not isinstance(value, dict) or any(field not in value for field in fields):
        fail("State", f"Malformed {name} record.")


def _validate_resources(resources: Any, *, allow_empty: bool = False) -> None:
    if not isinstance(resources, list) or (not resources and not allow_empty):
        fail("State", "Malformed stored resource array.")
    for item in resources:
        if (not isinstance(item, dict) or any(key not in item for key in ("kind", "identity", "mode"))
                or item["kind"] not in ("key", "path") or item["mode"] not in ("shared", "exclusive")
                or not isinstance(item["identity"], str) or not item["identity"].strip()):
            fail("State", "Malformed stored resource identity/mode.")
        if item["kind"] == "path" and not pathlib.Path(item["identity"]).is_absolute():
            fail("State", "Stored resource path is not absolute.")


def _validate_state(state: dict[str, Any]) -> None:
    for field in ("schema", "root", "host", "boot", "revision", "sequence", "sessions", "rooms", "claims",
                  "requests", "instances", "pools", "notes", "listings", "records", "messages", "events", "history"):
        required(state, field)
    if state["schema"] != SCHEMA:
        fail("Schema", "Unsupported state schema.")
    for field in ("sessions", "rooms", "claims", "requests", "instances", "records", "messages", "events", "history"):
        if not isinstance(state[field], list):
            fail("State", f"Invalid state array: {field}")
    for field in ("pools", "notes", "listings"):
        if not isinstance(state[field], dict):
            fail("State", f"Invalid state map: {field}")
    for field in ("revision", "sequence"):
        if not _integer(state[field]) or state[field] < 0:
            fail("State", f"Invalid state counter: {field}")
    for collection in ("sessions", "rooms", "claims", "requests", "events", "records", "messages"):
        ids: set[str] = set()
        for item in state[collection]:
            if not isinstance(item, dict):
                fail("State", f"Malformed {collection} record.")
            ident = text(item, "id")
            assert_id(ident)
            if ident in ids:
                fail("State", f"Invalid/duplicate {collection} ID.")
            ids.add(ident)
    sessions = {item["id"] for item in state["sessions"]}
    rooms = {item["id"] for item in state["rooms"]}
    for item in state["sessions"]:
        _record(item, "session", ("purpose", "client", "joined", "seen", "left"))
        if not isinstance(item["left"], bool) or not (item["client"] is None or isinstance(item["client"], dict)):
            fail("State", "Invalid session record.")
    for room in state["rooms"]:
        _record(room, "room", ("key", "name", "owner", "members", "generation", "barrier", "created"))
        if (not isinstance(room["owner"], str) or not isinstance(room["members"], list)
                or any(member not in sessions for member in room["members"]) or not _integer(room["generation"])):
            fail("State", "Invalid room ownership.")
        barrier = room["barrier"]
        if barrier is not None:
            _record(barrier, "barrier", ("generation", "candidate", "cohort", "resources", "ready", "dirty",
                                         "frozen", "owner", "claimId", "participantClaimIds"))
            if (not isinstance(barrier["cohort"], list) or not isinstance(barrier["ready"], list)
                    or not isinstance(barrier["participantClaimIds"], list)
                    or not isinstance(barrier["dirty"], bool) or not isinstance(barrier["frozen"], bool)):
                fail("State", "Invalid stored barrier.")
            _validate_resources(barrier["resources"])
    for claim in state["claims"]:
        _record(claim, "claim", ("owner", "roomId", "kind", "resources", "created", "state", "busy",
                                 "runner", "note", "suspendedBy"))
        if (claim["kind"] not in ("claim", "freeze", "run") or claim["state"] not in ("held", "orphaned", "attention")
                or claim["owner"] not in sessions or (claim["roomId"] is not None and claim["roomId"] not in rooms)):
            fail("State", "Invalid stored claim ownership/kind.")
        _validate_resources(claim["resources"], allow_empty=claim["kind"] == "run")
    previous = 0
    for item in state["requests"]:
        _record(item, "request", ("owner", "roomId", "sequence", "resources", "pool", "waiter", "created", "deadline"))
        if (item["owner"] not in sessions or not _integer(item["sequence"]) or item["sequence"] <= previous
                or item["sequence"] > state["sequence"]):
            fail("State", "Invalid FIFO request ownership/order.")
        _validate_resources(item["resources"], allow_empty=True)
        previous = item["sequence"]
    for item in state["instances"]:
        _record(item, "instance", ("key", "type", "pool", "state", "source", "startedBy", "startedAt", "absentSince"))
        if item["source"] not in ("managed", "unmanaged"):
            fail("State", "Invalid instance source.")
    for item in state["records"]:
        _record(item, "record", ("roomId", "owner", "key", "canonicalKey", "value", "created"))
        if item["roomId"] not in rooms or not isinstance(item["owner"], str) or not isinstance(item["value"], dict):
            fail("State", "Invalid room record.")
    for item in state["messages"]:
        _record(item, "message", ("roomId", "owner", "text", "data", "created"))
        if ((item["roomId"] is not None and item["roomId"] not in rooms) or not isinstance(item["owner"], str)
                or not isinstance(item["text"], str) or not isinstance(item["data"], dict)):
            fail("State", "Invalid message.")


class RoomStore:
    def __init__(self, root: pathlib.Path, host: str, boot: str, action: str, session_id: str, started: Any) -> None:
        self.root = root
        self.host = host
        self.boot = boot
        self.action = action
        self.session_id = session_id
        self.started = started

    def _read(self) -> dict[str, Any]:
        state_path = self.root / "state.json"
        _canonical_path(str(state_path))
        if not state_path.exists():
            # A first write that was refused or interrupted leaves only the lock and pending snapshots.
            if any(p.name != "state.lock" and p.suffix != ".pending" for p in self.root.iterdir()):
                fail("State", "Refusing initialization of a nonempty/legacy root.")
            return _new_state(self.root, self.host, self.boot)
        try:
            raw = state_path.read_text(encoding="utf-8")
            envelope = json.loads(raw)
            require_map(envelope, "snapshot")
            if required(envelope, "schema") == 2:
                fail("Schema", f"This root holds a schema 2 ledger, which this engine no longer reads. "
                     f"Nothing migrates: use the fresh root {DEFAULT_ROOT} (or pass --root).")
            if envelope["schema"] != SCHEMA:
                fail("Schema", "Unsupported snapshot schema.")
            state = require_map(required(envelope, "data"), "snapshot.data")
            if text(envelope, "sha256") != digest(_raw_member(raw, "data")):
                fail("State", "Snapshot integrity check failed; preserve it for reconciliation.")
            _validate_state(state)
            if state["root"] != _canonical_root(self.root):
                fail("State", "Snapshot belongs to another root.")
            if state["host"] != self.host:
                fail("Host", "Snapshot belongs to another host.")
            return state
        except RoomError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            fail("State", f"Malformed state: {error}")

    def _save(self, state: dict[str, Any]) -> None:
        state["revision"] += 1
        data_json = compact_json(state)
        encoded = compact_json({"schema": SCHEMA, "sha256": digest(data_json), "data": state}).encode("utf-8")
        pending = self.root / f"snapshot-{new_id()}.pending"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(pending, flags, 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        deadline = time.monotonic() + (2 if _is_windows() else 0)
        while True:
            try:
                os.replace(pending, self.root / "state.json")
                if not _is_windows():
                    directory_fd = os.open(self.root, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                return
            except OSError as error:
                if not _is_windows() or getattr(error, "winerror", None) not in (5, 32, 33) or time.monotonic() >= deadline:
                    fail("State", f"Cannot commit snapshot; ownership remains at the last committed state. Preserve {pending}. {error}")
                time.sleep(0.025)

    @contextlib.contextmanager
    def transaction(self, *, read_only: bool = False) -> Iterator[dict[str, Any]]:
        lock, _ = _lock_file(self.root / "state.lock", wait_ms=LOCK_WAIT_MS)
        try:
            fresh = not (self.root / "state.json").exists()
            state = self._read()
            _lock_owner(lock, self.action, self.session_id, self.started)
            yield state
            if not read_only or fresh:
                self._save(state)
        finally:
            lock.close()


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


def key_identity(identity: Any, types: dict[str, Any] | None = None) -> str:
    try:
        key = ledger_keys.canonical(identity)
        type_def = (types or {}).get(ledger_keys.parse(key)[0])
        if type_def is not None:
            ledger_keys.check_paths(key, type_def)
        return key
    except ledger_keys.KeyFormatError as error:
        fail("Invalid", str(error))


def convert_resources(resources: Any, *, exclusive: bool = False, allow_empty: bool = False,
                      types: dict[str, Any] | None = None) -> list[dict[str, str]]:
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
            ident = str(_safe_resource_path(ident))
            if _is_windows():
                ident = ident.upper()
        else:
            ident = key_identity(ident, types)
        result.append({"kind": kind, "identity": ident, "mode": "exclusive" if exclusive else mode})
    return result


def _path_overlap(first: str, second: str) -> bool:
    left, right = first.casefold(), second.casefold()
    if left == right:
        return True
    sep = "\\" if _is_windows() else os.sep
    left_prefix, right_prefix = left.rstrip("\\/") + sep, right.rstrip("\\/") + sep
    return left.startswith(right_prefix) or right.startswith(left_prefix)


def _path_covers(held: str, wanted: str) -> bool:
    left, right = held.casefold(), wanted.casefold()
    sep = "\\" if _is_windows() else os.sep
    return left == right or right.startswith(left.rstrip("\\/") + sep)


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


def normalise_registry(registry: dict[str, Any] | None) -> dict[str, Any]:
    source = dict(registry or {})
    ttl = source.get("listingTtlSeconds", 60)
    result = {
        "root": source.get("root"), "guard": source.get("guard"), "interactive": source.get("interactive", True),
        "clients": [dict(item) for item in source.get("clients") or []],
        "listingTtlSeconds": ttl if isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and ttl > 0 else 60,
        "pools": {name: dict(value) for name, value in (source.get("pools") or {}).items()},
        "types": {name: dict(value) for name, value in (source.get("types") or {}).items()},
        "resources": list(source.get("resources") or []), "ignore": list(source.get("ignore") or []),
        "errors": list(source.get("errors") or []),
    }
    for name, pool in result["pools"].items():
        pool.setdefault("kind", "instance")
        pool.setdefault("size", 1)
        pool.setdefault("max", None)
        pool.setdefault("locked", False)
    for name, kind in result["types"].items():
        kind.setdefault("type", name)
        kind.setdefault("parts", [{"name": "name", "kind": "text"}])
        kind.setdefault("pool", None)
        kind.setdefault("listing", None)
    return result


def _load_registry_file(path: pathlib.Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        fail("Invalid", f"Cannot read registry {path}: {error}")
    raw = require_map(raw, "Registry")
    clients = [{"exe": str(item.get("exe", "")).casefold(), "cmdline": item.get("cmdline") or None}
               for item in raw.get("clients") or [] if isinstance(item, dict)]
    pools = {item["name"]: {key: value for key, value in item.items() if key != "name"}
             for item in raw.get("pools") or [] if isinstance(item, dict) and "name" in item}
    types: dict[str, Any] = {}
    for item in raw.get("types") or []:
        if isinstance(item, dict) and "type" in item:
            parts = [{"name": part["name"], "kind": part.get("kind", "text")} for part in item.get("parts") or []
                     if isinstance(part, dict) and "name" in part]
            types[item["type"]] = {**item, "parts": parts or [{"name": "name", "kind": "text"}]}
    return {"root": raw.get("root"), "guard": raw.get("guard"), "interactive": raw.get("interactive", True),
            "clients": clients, "listingTtlSeconds": raw.get("listingTtlSeconds", 60), "pools": pools,
            "types": types, "resources": raw.get("resources") or [], "errors": []}


def load_registry(path: str | None) -> dict[str, Any]:
    """The host registry through ``ledger_registry`` when it exists, else a minimal reader."""
    try:
        import ledger_registry
    except ImportError:
        ledger_registry = None  # type: ignore[assignment]
    if ledger_registry is not None:
        try:
            return ledger_registry.load(path)
        except RoomError:
            raise
        except Exception as error:  # a malformed registry must not look like an empty one
            fail("Invalid", f"Cannot load the host registry: {error}")
    chosen = path or os.environ.get("RESOURCE_COORDINATION_REGISTRY") or "~/.config/agents-local/resource-coordination/registry.json"
    return _load_registry_file(pathlib.Path(os.path.expanduser(chosen)))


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
                 listing_runner: Any = None, clock: Any = None, sleep: Any = None, boot: Any = None,
                 caller: dict[str, Any] | None = None) -> None:
        self.registry = normalise_registry(registry)
        self.processes = processes or ledger_proc.SystemProcesses()
        self.listing_runner = listing_runner or ledger_proc.run_listing
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self._boot = boot
        self.caller = dict(caller or {"pid": os.getpid()})
        resolved = _canonical_path(os.path.normpath(os.path.expanduser(str(root))))
        if str(resolved) == resolved.anchor:
            fail("Path", "A filesystem root is not a coordination directory.")
        resolved.mkdir(parents=True, exist_ok=True)
        self.root = _canonical_path(str(resolved), must_exist=True)
        self.host = _host_identity()
        self.contains: dict[str, list[str]] = {}
        for item in self.registry["resources"]:
            if isinstance(item, dict) and item.get("key") and item.get("contains"):
                try:
                    self.contains[ledger_keys.canonical(item["key"])] = [
                        ledger_keys.canonical(child) for child in item["contains"]]
                except ledger_keys.KeyFormatError:
                    continue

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
    def txn(self, action: str, owner: str = "", *, write: bool = True) -> Iterator[dict[str, Any]]:
        """A locked transaction. The sweep is saved even when the action itself fails.

        Without that, a refused call would leave a dead session's claims looking
        held to a guard that reads the snapshot directly.
        """
        started = self.processes.started(os.getpid()) if write else None
        store = RoomStore(self.root, self.host, self.current_boot(), action, owner, started)
        refused: RoomError | None = None
        with store.transaction(read_only=not write) as state:
            swept_changes = False
            if write:
                before = compact_json(state)
                self._sweep(state)
                swept = copy.deepcopy(state)
                swept_changes = compact_json(state) != before
            try:
                yield state
            except RoomError as error:
                if not swept_changes:
                    raise
                state.clear()
                state.update(swept)
                refused = error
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
        handler = getattr(self, "_do_" + action.replace("-", "_"))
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

    def expand(self, resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.contains:
            return resources
        result = []
        for item in resources:
            result.append(item)
            if item["kind"] == "key":
                for child in ledger_keys.expand_contains([item["identity"]], self.contains)[1:]:
                    result.append({"kind": "key", "identity": child, "mode": item["mode"]})
        return result

    def conflicts(self, first: list[dict[str, Any]], second: list[dict[str, Any]]) -> bool:
        for left in self.expand(first):
            for right in self.expand(second):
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
        for item in self.expand(held):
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

    # ------------------------------------------------------------------ pools

    def pool_info(self, state: dict[str, Any], name: str) -> dict[str, Any]:
        registered = self.registry["pools"].get(name)
        if registered is None:
            fail("Invalid", f"Unknown pool: {name}")
        override = state["pools"].get(name)
        size = override["size"] if override and not registered["locked"] else registered["size"]
        if registered["kind"] == "slot":
            used = sum(1 for claim in state["claims"] if claim.get("pool") == name)
        else:
            used = sum(1 for item in state["instances"] if item["pool"] == name)
        return {"name": name, "kind": registered["kind"], "size": size, "max": registered["max"],
                "locked": registered["locked"], "used": used, "free": max(size - used, 0), "over": max(used - size, 0)}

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
                    with self.txn(action, owner) as state:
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
        with self.txn("release", owner) as state:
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
            "pools": [self.pool_info(state, name) for name in sorted(self.registry["pools"])],
            "bootChanged": boot_changed,
        }

    def _do_inspect(self, request: dict[str, Any], owner: str) -> Any:
        detect = request.get("detect", False)
        if not isinstance(detect, bool):
            fail("Invalid", "detect must be a boolean.")
        if detect:
            import resource_room_operations as operations

            return operations.detect(self, owner)
        with self.txn("inspect", owner, write=False) as state:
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
        with self.txn("join", owner) as state:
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
                    "nextCohortOnly": room["barrier"] is not None and owner not in room["barrier"]["cohort"]}

    def _do_leave(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn("leave", owner) as state:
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
        with self.txn("record", owner) as state:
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
        with self.txn("message", owner) as state:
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
        resources = convert_resources(required(request, "resources"), types=self.registry["types"])
        purpose = request.get("purpose")
        if purpose is not None and not isinstance(purpose, str):
            fail("Invalid", "purpose must be a string.")

        def attempt(state: dict[str, Any], queued: dict[str, Any] | None) -> Any:
            room = get_room(state, room_id, owner)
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

        template = {"roomId": room_id, "resources": resources, "pool": None}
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
        with self.txn("release", owner) as state:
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

    def _scope_covers(self, scopes: list[dict[str, Any]], resource: dict[str, Any]) -> bool:
        return any(
            scope["kind"] == resource["kind"] and (
                ledger_keys.covers(scope["identity"], resource["identity"]) if scope["kind"] == "key"
                else _path_covers(scope["identity"], resource["identity"]))
            for scope in scopes)

    def _cohort_claim_ids(self, state: dict[str, Any], room: dict[str, Any]) -> list[str]:
        barrier = room["barrier"]
        return [claim["id"] for claim in state["claims"]
                if claim["kind"] == "claim" and claim["state"] == "held" and claim["roomId"] == room["id"]
                and claim["owner"] in barrier["cohort"] and claim["suspendedBy"] is None
                and all(self._scope_covers(barrier["resources"], item) for item in claim["resources"])]

    def _assert_available(self, state: dict[str, Any], resources: list[dict[str, Any]], skip: list[str]) -> None:
        assert_no_state_overlap(state, resources)
        blockers = self.blockers(state, resources, skip=skip)
        if blockers:
            self.raise_blockers(state, blockers, "The candidate's resources")

    def _do_cohort(self, request: dict[str, Any], owner: str) -> Any:
        with self.txn("cohort", owner) as state:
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
            resources = convert_resources(required(request, "resources"), exclusive=True, types=self.registry["types"])
            assert_no_state_overlap(state, resources)
            room["owner"] = owner
            room["generation"] += 1
            room["barrier"] = {"generation": room["generation"], "candidate": text(request, "candidate"),
                               "cohort": cohort, "resources": resources, "ready": [], "dirty": False,
                               "frozen": False, "owner": owner, "claimId": None, "participantClaimIds": []}
            add_event(state, "cohort", owner, at=self._now())
            return room["barrier"]

    def _barrier_action(self, action: str, request: dict[str, Any], owner: str) -> Any:
        with self.txn(action, owner) as state:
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

    def _do_ready(self, request: dict[str, Any], owner: str) -> Any:
        return self._barrier_action("ready", request, owner)

    def _do_unready(self, request: dict[str, Any], owner: str) -> Any:
        return self._barrier_action("unready", request, owner)

    def _do_freeze(self, request: dict[str, Any], owner: str) -> Any:
        return self._barrier_action("freeze", request, owner)

    def _do_thaw(self, request: dict[str, Any], owner: str) -> Any:
        return self._barrier_action("thaw", request, owner)

    # ------------------------------------------------------------------ pool, instance and run actions

    def _do_start(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.start(self, request, owner)

    def _do_stopped(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.stopped(self, request, owner)

    def _do_adopt(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.adopt(self, request, owner)

    def _do_note(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.note(self, request, owner)

    def _do_set_policy(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.set_policy(self, request, owner)

    def _do_run(self, request: dict[str, Any], owner: str) -> Any:
        import resource_room_operations as operations

        return operations.run(self, request, owner)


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


if __name__ == "__main__":
    sys.modules.setdefault("resource_room", sys.modules[__name__])
    raise SystemExit(main())
