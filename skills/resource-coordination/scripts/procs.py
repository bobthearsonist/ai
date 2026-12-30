"""Which agent client called, and which recorded processes still run.

A process is its PID and start time, so a reused PID is never mistaken for it. A process whose
state cannot be read counts as running: dropping a live session's claims is the worse mistake.
That includes every process of another container or machine that shares the ledger's folder.
"""
from __future__ import annotations

import calendar
import contextlib
import os
import subprocess
import sys
import time

CLIENTS = {"claude", "copilot", "codex", "opencode", "goose"}
# Programs that can stand between a client and this script and end before the client does.
WRAPPERS = {"sh", "bash", "zsh", "dash", "fish", "pwsh", "powershell", "cmd", "py", "uv", "env", "timeout",
            "gtimeout", "nohup", "sudo", "gsudo", "xargs", "time", "nice", "make", "conhost", "wsl", "script"}

INITS = {"init", "systemd", "launchd", "tini", "docker-init", "catatonit"}  # they outlive every client


def _space() -> str:
    """Where this process's PIDs mean something: the machine and, on Linux, the container."""
    found = []
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            found.append(os.readlink("/proc/self/ns/pid"))
        with contextlib.suppress(OSError):
            found.append(open("/etc/machine-id", encoding="ascii").read().strip())
    return " ".join(found)


SPACE = _space()

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", ctypes.c_long), ("flags", wintypes.DWORD),
                    ("exe", ctypes.c_wchar * 260)]

    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))

    def _table():
        snapshot = _k32.CreateToolhelp32Snapshot(0x2, 0)
        entry, found = _Entry(), {}
        entry.dwSize = ctypes.sizeof(entry)
        more = _k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[entry.pid] = (entry.parent, entry.exe)
            more = _k32.Process32NextW(snapshot, ctypes.byref(entry))
        _k32.CloseHandle(snapshot)
        return found

    def _start(pid):
        """The start time, None when it cannot be read, or False when the process is gone."""
        handle = _k32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None if ctypes.get_last_error() == 5 else False  # 5: it runs as somebody else
        try:
            code, times = wintypes.DWORD(), [ctypes.c_ulonglong() for _ in range(4)]
            if _k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return False
            return times[0].value if _k32.GetProcessTimes(handle, *map(ctypes.byref, times)) else None
        finally:
            _k32.CloseHandle(handle)

    def starts(pids):
        return {pid: start for pid in pids if (start := _start(pid)) is not False}

elif sys.platform.startswith("linux"):
    def _stat(pid):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stream:
                head, _, tail = stream.read().rpartition(")")
        except OSError:
            return None
        return head.partition("(")[2], tail.split()

    def _table():
        found = {}
        for pid in filter(str.isdigit, os.listdir("/proc")):
            if stat := _stat(pid):
                found[int(pid)] = (int(stat[1][1]), stat[0])
        return found

    def starts(pids):
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as stream:
            boot = stream.read().strip()  # start times count from boot, so they repeat after one
        stats = {pid: _stat(pid) for pid in pids}
        return {pid: f"{boot}/{stat[1][19]}" for pid, stat in stats.items() if stat and stat[1][0] != "Z"}

else:
    def _ps(*args):
        return subprocess.run(["/bin/ps", *args], capture_output=True, text=True, timeout=10,
                              env={"LC_ALL": "C", "TZ": "UTC"})

    def _table():
        rows = (line.split(None, 2) for line in _ps("-axo", "pid=,ppid=,comm=").stdout.splitlines())
        return {int(row[0]): (int(row[1]), os.path.basename(row[2])) for row in rows if len(row) == 3}

    def starts(pids):
        if not pids:
            return {}
        result, found = _ps("-o", "pid=,stat=,lstart=", *(["-p", str(pids[0])] if len(pids) == 1 else ["-ax"])), {}
        if result.stderr.strip():
            raise OSError(result.stderr.strip())
        for pid, state, *when in map(str.split, result.stdout.splitlines()):
            if int(pid) in pids and "Z" not in state:
                found[int(pid)] = calendar.timegm(time.strptime(" ".join(when), "%a %b %d %H:%M:%S %Y"))
        return found


def running(records):
    """The records, each with a ``pid`` and ``started``, whose process still runs."""
    try:
        now = starts(sorted({record["pid"] for record in records if record["space"] == SPACE}))
    except (OSError, ValueError, subprocess.SubprocessError):
        return list(records)
    return [r for r in records if r["space"] != SPACE or r["pid"] in now and now[r["pid"]] in (None, r["started"])]


def identify(pid):
    return {"pid": pid, "started": starts([pid]).get(pid), "space": SPACE}


def client():
    """The agent client this script runs under."""
    for name in ("RESOURCE_LEDGER_CLIENT_PID", "CLAUDE_PID"):
        value = os.environ.get(name, "")
        if value.isdigit() and int(value) in starts([int(value)]):
            return identify(int(value))
    table, chain, pid = _table(), [], os.getppid()
    born = starts(list(table)) if os.name == "nt" else {}  # elsewhere a parent that ended is never named
    while pid > 0 and pid in table and pid not in [item[0] for item in chain]:
        if chain and (born.get(pid) or 0) > (born.get(chain[-1][0]) or born.get(pid) or 0):
            break  # newer than its child: the PID was used again
        name = table[pid][1].casefold()
        chain.append((pid, name[:-4] if name.endswith(".exe") else name))
        pid = table[pid][0]
    chain = [item for item in chain if item[1] not in INITS]
    known = [pid for pid, name in chain if name in CLIENTS]
    others = [pid for pid, name in chain if name not in WRAPPERS and not name.startswith("python")]
    outermost = [chain[-1][0] if chain else os.getppid()]  # a guess, but without one nobody could claim
    return identify((known or others or outermost)[0])
