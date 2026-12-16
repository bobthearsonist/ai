#!/usr/bin/env python3
"""Run a command inside a Windows Job Object that caps its memory and CPU.

    graphify-job.py [--memory-mb N] [--cpu-percent P] -- <command> [args...]
    graphify-job.py [caps] --in-process -- <script.py> [args...]

--in-process runs the script in this interpreter after joining the job,
instead of starting another process: one process fewer, and the interpreter
may be anything that runs this file (a wrapper script, for instance). Start
this file without -I in that mode, so the script imports what it would
normally import.

The caps default to GRAPHIFY_JOB_MEMORY_MB and GRAPHIFY_JOB_CPU_PERCENT;
0 disables a cap. Every process in the job also runs at below-normal priority.

- Memory is the job's total committed memory. An allocation past it fails, so
  a rebuild that outgrows the cap dies with MemoryError instead of paging the
  whole machine.
- CPU is a hard cap on the job's share of all logical processors.
- The job is kill-on-close: stopping this wrapper stops the whole build.

graphify's own GRAPHIFY_REBUILD_MEMORY_LIMIT_MB relies on RLIMIT_DATA, which
does not exist on Windows; this wrapper is the Windows equivalent.

Outside Windows, or if the job cannot be set up, the command runs without caps
after a warning, so a missing cap never stops the graph from updating.
Exit status is the command's, except CAP_EXIT when the command failed after
the job reached its memory cap, so callers can tell a cap hit from a crash.
"""

import argparse
import os
import runpy
import subprocess
import sys
import traceback

DEFAULT_MEMORY_MB = 12288
DEFAULT_CPU_PERCENT = 25
CAP_EXIT = 75  # EX_TEMPFAIL: retrying with the same cap fails again


def _run_in_process(command):
    """Run command[0] as __main__ in this interpreter; return its exit status."""
    script = command[0]
    sys.argv = list(command)
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    try:
        runpy.run_path(script, run_name="__main__")
        return 0
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0
        print(exc.code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BaseException:  # match the interpreter: print the traceback, exit 1
        traceback.print_exc()
        return 1


def _env_int(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        print(f"[graphify-job] ignoring {name}={raw!r}: not an integer", file=sys.stderr)
        return default


def _create_job(memory_mb, cpu_percent):
    """Create the job, put this process in it, and return (job, query)."""
    import ctypes
    from ctypes import wintypes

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
        # The real struct ends in a union of CpuRate, Weight and Min/MaxRate;
        # only CpuRate is used here, and all three share one DWORD.
        _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    def fail(step):
        raise OSError(f"{step} failed: WinError {ctypes.get_last_error()}")

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        fail("CreateJobObjectW")

    limits = EXTENDED_LIMITS()
    flags = LIMIT_KILL_ON_JOB_CLOSE | LIMIT_PRIORITY_CLASS
    limits.BasicLimitInformation.PriorityClass = BELOW_NORMAL_PRIORITY_CLASS
    if memory_mb:
        flags |= LIMIT_JOB_MEMORY
        limits.JobMemoryLimit = memory_mb * 1024 * 1024
    limits.BasicLimitInformation.LimitFlags = flags
    if not kernel32.SetInformationJobObject(
            job, JobObjectExtendedLimitInformation,
            ctypes.byref(limits), ctypes.sizeof(limits)):
        fail("SetInformationJobObject(limits)")

    if cpu_percent:
        rate = CPU_RATE()
        rate.ControlFlags = CPU_RATE_ENABLE | CPU_RATE_HARD_CAP
        # CpuRate is in hundredths of a percent of all logical processors.
        rate.CpuRate = min(cpu_percent, 100) * 100
        if not kernel32.SetInformationJobObject(
                job, JobObjectCpuRateControlInformation,
                ctypes.byref(rate), ctypes.sizeof(rate)):
            fail("SetInformationJobObject(cpu rate)")

    # Joining the job before starting the command means every child inherits
    # it; no suspended start or resume is needed.
    if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        fail("AssignProcessToJobObject")

    def peak_mb():
        info = EXTENDED_LIMITS()
        if kernel32.QueryInformationJobObject(
                job, JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info), None):
            return info.PeakJobMemoryUsed // (1024 * 1024)
        return None

    return job, peak_mb


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run a command in a Windows Job Object with memory and CPU caps.")
    parser.add_argument("--memory-mb", type=int,
                        default=_env_int("GRAPHIFY_JOB_MEMORY_MB", DEFAULT_MEMORY_MB))
    parser.add_argument("--cpu-percent", type=int,
                        default=_env_int("GRAPHIFY_JOB_CPU_PERCENT", DEFAULT_CPU_PERCENT))
    parser.add_argument("--in-process", action="store_true",
                        help="run the command's first element as a Python script here")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given; put it after --")

    peak_mb = None
    if sys.platform == "win32":
        try:
            _job, peak_mb = _create_job(max(0, args.memory_mb), max(0, args.cpu_percent))
            print(f"[graphify-job] caps: memory {args.memory_mb or 'none'} MB, "
                  f"cpu {args.cpu_percent or 'none'}%, below-normal priority", flush=True)
        except OSError as exc:
            print(f"[graphify-job] WARNING: running without caps: {exc}", flush=True)
    else:
        print("[graphify-job] not Windows; running without a job object", flush=True)

    if args.in_process:
        status = _run_in_process(command)
    else:
        try:
            status = subprocess.call(command)
        except KeyboardInterrupt:
            status = 130
    if peak_mb is not None:
        peak = peak_mb()
        if peak is not None:
            # A refused allocation can count toward the peak, so it may read
            # above the cap.
            hit = bool(args.memory_mb) and peak >= args.memory_mb * 0.98
            print(f"[graphify-job] exit {status}; peak job memory {peak} MB"
                  f"{' (hit the cap)' if hit else ''}", flush=True)
            if status != 0 and hit:
                print(f"[graphify-job] failed at the memory cap; exiting {CAP_EXIT}", flush=True)
                return CAP_EXIT
    return status


if __name__ == "__main__":
    sys.exit(main())
