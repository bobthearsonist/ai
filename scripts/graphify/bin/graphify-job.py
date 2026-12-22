#!/usr/bin/env python3
"""Run a command inside a Windows Job Object that caps its memory and CPU.

    graphify-job.py [--memory-mb N] [--cpu-percent P] [--timeout-minutes M] -- <command> [args...]
    graphify-job.py [caps] --in-process -- <script.py> [args...]

--in-process runs the script in this interpreter after joining the job,
instead of starting another process: one process fewer, and the interpreter
may be anything that runs this file (a wrapper script, for instance). Start
this file without -I in that mode, so the script imports what it would
normally import.

The caps default to GRAPHIFY_JOB_MEMORY_MB, GRAPHIFY_JOB_CPU_PERCENT and
GRAPHIFY_JOB_TIMEOUT_MINUTES; 0 disables a cap. Every process in the job also
runs at below-normal priority.

- Memory is the job's total committed memory. An allocation past it fails, so
  a rebuild that outgrows the cap dies with MemoryError instead of paging the
  whole machine.
- CPU is a hard cap on the job's share of all logical processors.
- The time limit is wall-clock. Below-normal priority on a saturated machine
  can stall a run for a long time, and the rebuild lock's heartbeat would keep
  a stalled holder looking alive, so the whole job is ended at the limit.
- The job is kill-on-close: stopping this wrapper stops the whole build.

graphify's own GRAPHIFY_REBUILD_MEMORY_LIMIT_MB relies on rlimits, which do
not exist on Windows; this wrapper is the Windows equivalent.

Outside Windows, or if the job cannot be set up, the command runs without caps
after a warning, so a missing cap never stops the graph from updating.
Exit status is the command's, except CAP_EXIT when the command failed after
the job refused an allocation at its memory cap, and TIMEOUT_EXIT when the
time limit ended the job.
"""

import argparse
import os
import runpy
import subprocess
import sys
import threading
import traceback

DEFAULT_MEMORY_MB = 12288
DEFAULT_CPU_PERCENT = 25
DEFAULT_TIMEOUT_MINUTES = 600
CAP_EXIT = 75       # EX_TEMPFAIL: retrying with the same cap fails again
TIMEOUT_EXIT = 124  # as coreutils timeout


def _run_in_process(command):
    """Run command[0] as __main__ here; return (exit status, hit MemoryError)."""
    script = command[0]
    sys.argv = list(command)
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    try:
        runpy.run_path(script, run_name="__main__")
        return 0, False
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0, False
        print(exc.code, file=sys.stderr)
        return 1, False
    except KeyboardInterrupt:
        return 130, False
    except MemoryError:
        traceback.print_exc()
        return 1, True
    except BaseException:  # match the interpreter: print the traceback, exit 1
        traceback.print_exc()
        return 1, False


def _env_number(name, default, kind=int):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, kind(raw))
    except ValueError:
        print(f"[graphify-job] ignoring {name}={raw!r}: not a number", file=sys.stderr)
        return default


class _Job:
    """A Windows Job Object that this process has joined."""

    JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT = 9
    JOB_OBJECT_MSG_JOB_MEMORY_LIMIT = 10

    def __init__(self, memory_mb, cpu_percent):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        JobObjectAssociateCompletionPortInformation = 7
        JobObjectExtendedLimitInformation = 9
        JobObjectCpuRateControlInformation = 15
        LIMIT_PRIORITY_CLASS = 0x00000020
        LIMIT_JOB_MEMORY = 0x00000200
        LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        CPU_RATE_ENABLE = 0x1
        CPU_RATE_HARD_CAP = 0x4
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class EXTENDED_LIMITS(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMITS),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class CPU_RATE(ctypes.Structure):
            # The real struct ends in a union of CpuRate, Weight and
            # Min/MaxRate; only CpuRate is used, and all three share one DWORD.
            _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]

        class COMPLETION_PORT(ctypes.Structure):
            _fields_ = [("CompletionKey", wintypes.LPVOID), ("CompletionPort", wintypes.HANDLE)]

        self._EXTENDED_LIMITS = EXTENDED_LIMITS
        self._extended_class = JobObjectExtendedLimitInformation
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.CreateIoCompletionPort.restype = wintypes.HANDLE
        k.CreateIoCompletionPort.argtypes = [
            wintypes.HANDLE, wintypes.HANDLE, ctypes.c_size_t, wintypes.DWORD]
        k.GetQueuedCompletionStatus.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(wintypes.LPVOID), wintypes.DWORD]
        self._k = k

        def fail(step):
            raise OSError(f"{step} failed: WinError {ctypes.get_last_error()}")

        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            fail("CreateJobObjectW")

        limits = EXTENDED_LIMITS()
        flags = LIMIT_KILL_ON_JOB_CLOSE | LIMIT_PRIORITY_CLASS
        limits.BasicLimitInformation.PriorityClass = BELOW_NORMAL_PRIORITY_CLASS
        if memory_mb:
            flags |= LIMIT_JOB_MEMORY
            limits.JobMemoryLimit = memory_mb * 1024 * 1024
        limits.BasicLimitInformation.LimitFlags = flags
        if not k.SetInformationJobObject(self.handle, JobObjectExtendedLimitInformation,
                                         ctypes.byref(limits), ctypes.sizeof(limits)):
            fail("SetInformationJobObject(limits)")

        if cpu_percent:
            rate = CPU_RATE()
            rate.ControlFlags = CPU_RATE_ENABLE | CPU_RATE_HARD_CAP
            # CpuRate is in hundredths of a percent of all logical processors.
            rate.CpuRate = min(cpu_percent, 100) * 100
            if not k.SetInformationJobObject(self.handle, JobObjectCpuRateControlInformation,
                                             ctypes.byref(rate), ctypes.sizeof(rate)):
                # Fair-share scheduling (Remote Desktop hosts) refuses this;
                # the memory and time limits still matter.
                print("[graphify-job] WARNING: no CPU cap: WinError "
                      f"{ctypes.get_last_error()}", flush=True)

        # Windows posts JOB_OBJECT_MSG_JOB_MEMORY_LIMIT to this port when the
        # cap refuses an allocation; that tells a cap hit from any other
        # failure even when the peak stayed below the cap. Without a port the
        # peak heuristic below still applies.
        self._port = k.CreateIoCompletionPort(wintypes.HANDLE(-1), None, 0, 1)
        if self._port:
            assoc = COMPLETION_PORT(None, self._port)
            if not k.SetInformationJobObject(self.handle, JobObjectAssociateCompletionPortInformation,
                                             ctypes.byref(assoc), ctypes.sizeof(assoc)):
                self._port = None

        # Joining the job before starting the command means every child
        # inherits it; no suspended start or resume is needed.
        if not k.AssignProcessToJobObject(self.handle, k.GetCurrentProcess()):
            fail("AssignProcessToJobObject")

    def peak_mb(self):
        info = self._EXTENDED_LIMITS()
        if self._k.QueryInformationJobObject(self.handle, self._extended_class,
                                             self._ctypes.byref(info),
                                             self._ctypes.sizeof(info), None):
            return info.PeakJobMemoryUsed // (1024 * 1024)
        return None

    def memory_limit_refused(self):
        """Whether the memory cap refused an allocation; None when unknown."""
        if not self._port:
            return None
        from ctypes import byref, c_size_t
        from ctypes.wintypes import DWORD, LPVOID
        refused = False
        msg, key, overlapped = DWORD(), c_size_t(), LPVOID()
        while self._k.GetQueuedCompletionStatus(self._port, byref(msg), byref(key),
                                                byref(overlapped), 0):
            if msg.value in (self.JOB_OBJECT_MSG_JOB_MEMORY_LIMIT,
                             self.JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT):
                refused = True
        return refused

    def terminate(self, exit_code):
        self._k.TerminateJobObject(self.handle, exit_code)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run a command in a Windows Job Object with memory and CPU caps.")
    parser.add_argument("--memory-mb", type=int,
                        default=_env_number("GRAPHIFY_JOB_MEMORY_MB", DEFAULT_MEMORY_MB))
    parser.add_argument("--cpu-percent", type=int,
                        default=_env_number("GRAPHIFY_JOB_CPU_PERCENT", DEFAULT_CPU_PERCENT))
    parser.add_argument("--timeout-minutes", type=float,
                        default=_env_number("GRAPHIFY_JOB_TIMEOUT_MINUTES",
                                            DEFAULT_TIMEOUT_MINUTES, float))
    parser.add_argument("--in-process", action="store_true",
                        help="run the command's first element as a Python script here")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given; put it after --")
    memory_mb = max(0, args.memory_mb)
    timeout = max(0.0, args.timeout_minutes)

    job = None
    if sys.platform == "win32":
        try:
            job = _Job(memory_mb, max(0, args.cpu_percent))
            print(f"[graphify-job] caps: memory {memory_mb or 'none'} MB, "
                  f"cpu {args.cpu_percent or 'none'}%, "
                  f"time {f'{timeout:g} min' if timeout else 'none'}, below-normal priority",
                  flush=True)
        except OSError as exc:
            print(f"[graphify-job] WARNING: running without caps: {exc}", flush=True)
    else:
        print("[graphify-job] not Windows; running without a job object", flush=True)

    timer = None
    if job is not None and timeout:
        def expire():
            print(f"[graphify-job] still running after {timeout:g} min; ending the job "
                  f"(exit {TIMEOUT_EXIT})", flush=True)
            job.terminate(TIMEOUT_EXIT)
        timer = threading.Timer(timeout * 60, expire)
        timer.daemon = True
        timer.start()

    memory_error = False
    if args.in_process:
        status, memory_error = _run_in_process(command)
    else:
        try:
            status = subprocess.call(command)
        except KeyboardInterrupt:
            status = 130
    if timer is not None:
        timer.cancel()

    if job is not None:
        peak = job.peak_mb()
        refused = job.memory_limit_refused()
        if refused is None:  # no port to ask, so infer it from the peak
            refused = peak is not None and peak >= memory_mb * 0.98
        # A refused allocation can count toward the peak, which may then read
        # above the cap.
        hit = bool(memory_mb) and (refused or memory_error)
        print(f"[graphify-job] exit {status}; peak job memory {peak} MB"
              f"{' (hit the cap)' if hit else ''}", flush=True)
        if status != 0 and hit:
            print(f"[graphify-job] failed at the memory cap; exiting {CAP_EXIT}", flush=True)
            return CAP_EXIT
    return status


if __name__ == "__main__":
    sys.exit(main())
