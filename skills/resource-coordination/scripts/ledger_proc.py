"""Process, boot and subprocess helpers for the resource ledger.

Everything here is a thin, replaceable layer over the operating system: the
ledger takes an object with the ``SystemProcesses`` interface so tests can pass a
fake process table. ``started`` values are opaque integers that only ever get
compared for equality (Windows FILETIME ticks, Linux clock ticks since boot,
macOS epoch seconds).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Iterable, Mapping, Sequence

MAX_WALK = 64
SHELLS = {"sh", "bash", "zsh", "pwsh", "powershell", "cmd", "py", "conhost", "wsl", "gsudo"}
IGNORED_DESCENDANTS = {"vbcscompiler", "msbuild", "conhost"}
STILL_ACTIVE = 259


class ListingError(Exception):
    """A listing command failed, timed out or produced unusable output."""


def exe_stem(name: str) -> str:
    stem = name.casefold()
    return stem[:-4] if stem.endswith(".exe") else stem


def is_shell(name: str) -> bool:
    stem = exe_stem(name)
    return stem in SHELLS or stem.startswith("python")


def is_windows() -> bool:
    return os.name == "nt"


# --------------------------------------------------------------------------- Windows

if is_windows():
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class _FileTime(ctypes.Structure):
        _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))

    class _ProcessEntry(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
        )

    class _BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        )

    class _IoCounters(ctypes.Structure):
        _fields_ = tuple((name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount"))

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(_FileTime),) * 4
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _advapi32.GetTokenInformation.restype = wintypes.BOOL

    def _creation_ticks(handle: Any) -> int | None:
        created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
        if not _kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                         ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return (created.high << 32) | created.low

    class _UnicodeString(ctypes.Structure):
        _fields_ = (("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p))

    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long

    def _command_line(pid: int) -> str | None:
        handle = _kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            needed = wintypes.ULONG()
            # 60 is ProcessCommandLineInformation; the first call only reports the size.
            _ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(needed))
            if not needed.value:
                return None
            buffer = ctypes.create_string_buffer(needed.value)
            if _ntdll.NtQueryInformationProcess(handle, 60, buffer, needed.value, ctypes.byref(needed)) < 0:
                return None
            value = _UnicodeString.from_buffer(buffer)
            return ctypes.wstring_at(value.Buffer, value.Length // 2) if value.Buffer else None
        finally:
            _kernel32.CloseHandle(handle)

    class KillOnCloseJob:
        """A Job Object that kills every process still inside it when closed."""

        def __init__(self) -> None:
            self.handle = _kernel32.CreateJobObjectW(None, None)
            self.ok = bool(self.handle)
            if self.ok:
                limits = _ExtendedLimits()
                limits.BasicLimitInformation.LimitFlags = 0x2000
                self.ok = bool(_kernel32.SetInformationJobObject(
                    self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)))

        def assign(self, process: subprocess.Popen) -> None:
            if self.ok:
                _kernel32.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process._handle)))

        def close(self) -> None:
            if self.handle:
                _kernel32.TerminateJobObject(self.handle, 1)
                _kernel32.CloseHandle(self.handle)
                self.handle = None
else:
    class KillOnCloseJob:  # type: ignore[no-redef]
        """POSIX stand-in: the child runs in its own session so its group can be killed."""

        def __init__(self) -> None:
            self.process: subprocess.Popen | None = None

        def assign(self, process: subprocess.Popen) -> None:
            self.process = process

        def close(self) -> None:
            if self.process is not None:
                import signal
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass
                self.process = None


# --------------------------------------------------------------------------- process table

class SystemProcesses:
    """Real process facts for the current platform."""

    def table(self) -> dict[int, tuple[int, str]]:
        """Every live process as ``{pid: (parent pid, exe name)}``."""
        if is_windows():
            return self._windows_table()
        if sys.platform.startswith("linux"):
            return self._linux_table()
        return self._ps_table()

    def started(self, pid: int) -> int | None:
        if is_windows():
            handle = _kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                return _creation_ticks(handle)
            finally:
                _kernel32.CloseHandle(handle)
        if sys.platform.startswith("linux"):
            parsed = self._linux_stat(pid)
            return parsed[2] if parsed else None
        return self._ps_started(pid)

    def cmdline(self, pid: int) -> str | None:
        """The command line on Windows and Linux; None when it cannot be read."""
        if is_windows():
            return _command_line(pid)
        if sys.platform.startswith("linux"):
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as stream:
                    return stream.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            except OSError:
                return None
        return None

    def alive(self, pid: int, started: int | None) -> bool:
        if is_windows():
            handle = _kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                # 5 = access denied: the process exists but belongs to someone else.
                return ctypes.get_last_error() == 5
            try:
                if started is not None:
                    ticks = _creation_ticks(handle)
                    if ticks is not None and ticks != started:
                        return False
                code = wintypes.DWORD()
                if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == STILL_ACTIVE
            finally:
                _kernel32.CloseHandle(handle)
        if sys.platform.startswith("linux"):
            parsed = self._linux_stat(pid)
            if parsed is None or parsed[3] == "Z":
                return False
            return started is None or parsed[2] == started
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return started is None or self._ps_started(pid) == started

    def is_elevated(self) -> bool:
        if is_windows():
            token = wintypes.HANDLE()
            if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), 8, ctypes.byref(token)):
                return False
            try:
                elevated = wintypes.DWORD()
                size = wintypes.DWORD()
                if not _advapi32.GetTokenInformation(token, 20, ctypes.byref(elevated), 4, ctypes.byref(size)):
                    return False
                return bool(elevated.value)
            finally:
                _kernel32.CloseHandle(token)
        return hasattr(os, "geteuid") and os.geteuid() == 0

    @staticmethod
    def _windows_table() -> dict[int, tuple[int, str]]:
        snapshot = _kernel32.CreateToolhelp32Snapshot(0x2, 0)
        if snapshot in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), "Cannot snapshot the process table")
        result: dict[int, tuple[int, str]] = {}
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                result[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
                more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        return result

    @staticmethod
    def _linux_stat(pid: int) -> tuple[str, int, int, str] | None:
        """``(comm, ppid, start ticks, state)`` from /proc, or None when the process is gone."""
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stream:
                text = stream.read()
        except OSError:
            return None
        close = text.rfind(")")
        if close < 0:
            return None
        fields = text[close + 2:].split()
        try:
            return text[text.find("(") + 1:close], int(fields[1]), int(fields[19]), fields[0]
        except (IndexError, ValueError):
            return None

    def _linux_table(self) -> dict[int, tuple[int, str]]:
        result: dict[int, tuple[int, str]] = {}
        for name in os.listdir("/proc"):
            if name.isdigit():
                parsed = self._linux_stat(int(name))
                if parsed is not None:
                    result[int(name)] = (parsed[1], parsed[0])
        return result

    @staticmethod
    def _ps_table() -> dict[int, tuple[int, str]]:
        output = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True,
                                timeout=10, check=False).stdout
        result: dict[int, tuple[int, str]] = {}
        for line in output.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                result[int(parts[0])] = (int(parts[1]), os.path.basename(parts[2]))
        return result

    @staticmethod
    def _ps_started(pid: int) -> int | None:
        import datetime
        try:
            text = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                                  timeout=5, check=False).stdout.strip()
            return int(datetime.datetime.strptime(text, "%a %b %d %H:%M:%S %Y").timestamp())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None


def boot_id() -> str:
    """An identifier that changes only when the machine reboots (never wall-clock maths)."""
    if is_windows():
        # KUSER_SHARED_DATA.BootId is mapped read-only at a fixed address in every process.
        return str(ctypes.c_ulong.from_address(0x7FFE02C4).value)
    if sys.platform.startswith("linux"):
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as stream:
            return stream.read().strip()
    text = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                          timeout=5, check=True).stdout
    return text.split("sec = ", 1)[1].split(",", 1)[0]


# --------------------------------------------------------------------------- client walk

def _matches(processes: Any, pid: int, exe: str, clients: Sequence[Mapping[str, Any]]) -> bool:
    for client in clients:
        if exe.casefold() != str(client.get("exe", "")).casefold():
            continue
        pattern = client.get("cmdline")
        if not pattern:
            return True
        command = processes.cmdline(pid)
        # Guessing from the name alone could record an unrelated, short-lived process as the client.
        if command is not None and re.search(pattern, command):
            return True
    return False


def find_client(processes: Any, caller_pid: int, clients: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The nearest ancestor of ``caller_pid`` that is an agent client.

    Walks from the caller's parent for at most ``MAX_WALK`` levels and stops at an
    ancestor created after its child, which means the parent PID was reused. When
    no ancestor matches ``clients`` the nearest non-shell ancestor stands in.
    """
    table = processes.table()
    chain: list[tuple[int, str, int | None]] = []
    child_started = processes.started(caller_pid)
    current = table.get(caller_pid, (0, ""))[0]
    for _ in range(MAX_WALK):
        entry = table.get(current)
        if entry is None or current in {item[0] for item in chain}:
            break
        started = processes.started(current)
        if started is not None and child_started is not None and started > child_started:
            break
        chain.append((current, entry[1], started))
        child_started, current = started, entry[0]
    for pid, exe, started in chain:
        if _matches(processes, pid, exe, clients):
            return {"pid": pid, "started": started, "exe": exe}
    for pid, exe, started in chain:
        if not is_shell(exe):
            return {"pid": pid, "started": started, "exe": exe}
    return None


def identify(processes: Any, pid: int) -> dict[str, Any] | None:
    entry = processes.table().get(pid)
    if entry is None:
        return None
    return {"pid": pid, "started": processes.started(pid), "exe": entry[1]}


def live_descendants(processes: Any, pid: int, started: int | None,
                     table: Mapping[int, tuple[int, str]] | None = None) -> list[tuple[int, int | None, str]]:
    """``(pid, started, exe)`` of the running processes that ``pid`` started, directly or not.

    When ``pid`` now names a different process, only children older than that
    process can be ours; the rest belong to whoever reused the number.
    """
    table = processes.table() if table is None else table
    current = processes.started(pid)
    reused = started is not None and current is not None and current != started
    pending, seen, found = [(pid, started)], {pid}, []
    while pending:
        parent, parent_started = pending.pop()
        for child, (ppid, exe) in table.items():
            if ppid != parent or child in seen:
                continue
            child_started = processes.started(child)
            if parent_started is not None and child_started is not None and child_started < parent_started:
                continue
            if reused and parent == pid and (child_started is None or child_started >= current):
                continue
            seen.add(child)
            found.append((child, child_started, exe))
            pending.append((child, child_started))
    return found


def counts_as_survivor(exe: str) -> bool:
    return exe_stem(exe) not in IGNORED_DESCENDANTS


# --------------------------------------------------------------------------- running commands

def resolve_executable(name: str) -> str:
    """Resolve a command through PATH only; the working directory is never searched."""
    if os.path.dirname(name):
        if os.path.isabs(name) and os.path.isfile(name):
            return name
        raise ListingError(f"Command {name!r} must be a bare name or an absolute path.")
    extensions = [""]
    if is_windows() and not os.path.splitext(name)[1]:
        extensions = [item for item in os.environ.get("PATHEXT", ".EXE;.CMD;.BAT").split(os.pathsep) if item]
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory or not os.path.isabs(directory):
            continue
        for extension in extensions:
            candidate = os.path.join(directory, name + extension)
            if os.path.isfile(candidate) and (is_windows() or os.access(candidate, os.X_OK)):
                return candidate
    raise ListingError(f"Command {name!r} was not found on PATH.")


class ProcessResult:
    def __init__(self, returncode: int | None, stdout: str, stderr: str, timed_out: bool) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out


if sys.platform.startswith("linux"):
    import ctypes
    import signal

    # Loaded here because a child between fork and exec must not import or load anything.
    _libc = ctypes.CDLL(None, use_errno=True)

    def _die_with(parent: int) -> None:
        """Run in the child: be killed when the thread that forked it exits, however it exits."""
        _libc.prctl(1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG
        if os.getppid() != parent:  # the parent died before the signal was armed
            os.kill(os.getpid(), signal.SIGKILL)


def run_process(argv: Sequence[str], *, stdin_text: str | None = None, timeout: float,
                keep: int = 1 << 20, env: Mapping[str, str] | None = None) -> ProcessResult:
    """Run ``argv`` without a shell in a kill-on-close job under a hard deadline.

    The pipes are drained by threads so a chatty child cannot block, and only the
    last ``keep`` bytes of each stream are retained.
    """
    options: dict[str, Any] = {
        "stdin": subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
        "env": dict(env) if env is not None else None,
    }
    if is_windows():
        options["creationflags"] = 0x08000000
    else:
        options["start_new_session"] = True
    if sys.platform.startswith("linux"):
        parent = os.getpid()
        options["preexec_fn"] = lambda: _die_with(parent)
    job = KillOnCloseJob()
    try:
        process = subprocess.Popen(list(argv), **options)
    except (OSError, ValueError) as error:
        job.close()
        raise ListingError(f"Cannot start {argv[0]!r}: {error}") from error
    job.assign(process)
    buffers = {"out": bytearray(), "err": bytearray()}

    def pump(stream: Any, key: str) -> None:
        sink = buffers[key]
        try:
            for chunk in iter(lambda: stream.read(65536), b""):
                sink.extend(chunk)
                if len(sink) > keep * 2:
                    del sink[:len(sink) - keep]
        except (OSError, ValueError):
            pass

    def feed() -> None:
        try:
            process.stdin.write(stdin_text.encode("utf-8"))
            process.stdin.close()
        except (OSError, ValueError):
            pass

    threads = [threading.Thread(target=pump, args=(process.stdout, "out"), daemon=True),
               threading.Thread(target=pump, args=(process.stderr, "err"), daemon=True)]
    if stdin_text is not None:
        threads.append(threading.Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        job.close()
        if timed_out:
            process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        deadline = time.monotonic() + 3
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    text = {key: bytes(value[-keep:]).decode("utf-8", "replace") for key, value in buffers.items()}
    return ProcessResult(process.returncode, text["out"], text["err"], timed_out)


def run_listing(command: Sequence[str], timeout: float) -> str:
    """The default listing runner: stdout of a read-only command, or ``ListingError``."""
    argv = [resolve_executable(command[0]), *command[1:]]
    result = run_process(argv, timeout=timeout, keep=8 << 20)
    if result.timed_out:
        raise ListingError(f"Listing timed out after {timeout:g}s.")
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1:] or [""]
        raise ListingError(f"Listing exited with code {result.returncode}. {detail[0][:300]}".strip())
    return result.stdout
