"""Tests for graphify-job.py, the Windows Job Object wrapper for rebuilds.

Run from anywhere:  python scripts/graphify/tests/test_graphify_job.py
The cap tests need Windows and are skipped elsewhere. They run with the CPU
cap off, because a hard CPU cap at below-normal priority can stall a test on a
busy machine; the CPU cap is set through the same call as the memory cap.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "graphify-job.py"
CAP_EXIT = 75
TIMEOUT_EXIT = 124


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True, text=True, timeout=300)


def script_file(body: str) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
    with handle:
        handle.write(body)
    return handle.name


class ArgumentTests(unittest.TestCase):
    def test_a_command_is_required(self):
        result = run("--memory-mb", "100")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no command given", result.stderr)

    def test_the_exit_status_is_the_commands(self):
        result = run("--cpu-percent", "0", "--",
                     sys.executable, "-c", "raise SystemExit(7)")
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)

    def test_in_process_runs_the_script_with_its_arguments(self):
        path = script_file("import sys\nprint('args', sys.argv[1:])\nraise SystemExit(5)\n")
        self.addCleanup(Path(path).unlink)
        result = run("--cpu-percent", "0", "--in-process", "--", path, "one", "two")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("args ['one', 'two']", result.stdout)

    def test_in_process_reports_an_uncaught_exception_as_exit_1(self):
        path = script_file("raise ValueError('boom')\n")
        self.addCleanup(Path(path).unlink)
        result = run("--cpu-percent", "0", "--in-process", "--", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ValueError: boom", result.stderr)


@unittest.skipUnless(sys.platform == "win32", "Job Objects exist only on Windows")
class JobObjectTests(unittest.TestCase):
    def test_a_command_that_fails_at_the_cap_exits_75(self):
        result = run("--memory-mb", "200", "--cpu-percent", "0", "--",
                     sys.executable, "-c", "b = bytearray(400 * 1024 * 1024)")
        self.assertEqual(result.returncode, CAP_EXIT, result.stdout + result.stderr)
        self.assertIn("MemoryError", result.stderr)
        self.assertIn("hit the cap", result.stdout)

    def test_a_failure_below_the_cap_keeps_its_own_status(self):
        result = run("--memory-mb", "200", "--cpu-percent", "0", "--",
                     sys.executable, "-c", "raise SystemExit(3)")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertNotIn("hit the cap", result.stdout)

    def test_the_time_limit_ends_the_job(self):
        result = run("--cpu-percent", "0", "--timeout-minutes", "0.05", "--",
                     sys.executable, "-c", "import time; time.sleep(120)")
        self.assertEqual(result.returncode, TIMEOUT_EXIT, result.stdout + result.stderr)
        self.assertIn("ending the job", result.stdout)

    def test_an_in_process_script_that_fails_at_the_cap_exits_75(self):
        path = script_file("b = bytearray(400 * 1024 * 1024)\n")
        self.addCleanup(Path(path).unlink)
        result = run("--memory-mb", "200", "--cpu-percent", "0", "--in-process", "--", path)
        self.assertEqual(result.returncode, CAP_EXIT, result.stdout + result.stderr)
        self.assertIn("MemoryError", result.stderr)

    def test_an_allocation_under_the_cap_succeeds(self):
        result = run("--memory-mb", "200", "--cpu-percent", "0", "--",
                     sys.executable, "-c", "b = bytearray(50 * 1024 * 1024); print('ok')")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok", result.stdout)
        self.assertIn("caps: memory 200 MB", result.stdout)

    def test_the_command_runs_below_normal_priority(self):
        probe = ("import ctypes; from ctypes import wintypes as w; "
                 "k = ctypes.WinDLL('kernel32'); "
                 "k.GetCurrentProcess.restype = w.HANDLE; "
                 "k.GetPriorityClass.argtypes = [w.HANDLE]; "
                 "print(hex(k.GetPriorityClass(k.GetCurrentProcess())))")
        result = run("--cpu-percent", "0", "--", sys.executable, "-c", probe)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0x4000", result.stdout)


if __name__ == "__main__":
    unittest.main()
