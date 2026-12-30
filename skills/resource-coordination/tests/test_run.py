"""`claim ... -- command`: the claim belongs to the command, not to its wrapper or its session."""
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from support import Case, ledger, procs  # noqa: E402

# Runs until its file is removed, then exits with the code it was given.
WORK = "import pathlib,sys,time\np=pathlib.Path(sys.argv[1])\nwhile p.exists(): time.sleep(.02)\nsys.exit(int(sys.argv[2]))"


class RunCase(Case):
    def setUp(self):
        super().setUp()
        self.admin = self.session("admin")
        self.admin.register("stack", about="stacks", guard=["stackctl deploy <name>"])
        self.admin.resize("builds", 1, "RAM")

    def begin(self, session, *claim, code=0, name="work"):
        """Start a wrapped command, and return (wrapper, file that keeps it running)."""
        self.session(session)
        file = self.root.parent / name
        file.touch()
        wrapper = subprocess.Popen(
            [sys.executable, ledger.__file__, "--root", str(self.root), "--session", session, "claim", *claim,
             "--for", "deploy", "--", sys.executable, "-c", WORK, str(file), str(code)], stderr=subprocess.PIPE, text=True,
            stdout=subprocess.PIPE, env={**os.environ, "RESOURCE_LEDGER_CLIENT_PID": str(self.clients[session].pid)})
        self.addCleanup(wrapper.stdout.close)
        self.addCleanup(wrapper.stderr.close)
        self.addCleanup(wrapper.wait)
        self.addCleanup(file.unlink, missing_ok=True)
        while wrapper.poll() is None and not any(len(c.get("processes", [])) == 2 and c["session"] == session
                                                 for c in self.state()["claims"]):
            time.sleep(0.01)
        return wrapper, file

    def left(self, session, key="stack:one"):
        return [item["why"] for item in session.claim([key]).get("check", {}).get("left", [])]


class TheClaimLastsAsLongAsTheCommand(RunCase):
    def test_success_frees_it_and_failure_leaves_a_mark_on_its_own_keys_only(self):
        b = self.session("b")
        for code, expected in ((0, []), (3, ["its command failed with exit code 3"])):
            wrapper, file = self.begin("a", "stack:one", code=code)
            self.refused("Held", b.claim, ["stack:one"])
            b.claim(["stack:two"])
            file.unlink()
            self.assertEqual(code, wrapper.wait())
            self.assertEqual(expected, self.left(b))
            self.assertEqual([], self.left(b, "stack:two"))
            b.release()

    def test_a_dead_client_or_an_ended_session_does_not_free_it(self):
        b = self.session("b")
        wrapper, file = self.begin("a", "stack:one")
        self.assertIn("kept while their command runs", self.session("a").release())
        self.run_script("guard.py", "session-end", stdin=json.dumps({"session_id": "a"}))
        self.kill("a")
        self.refused("Held", b.claim, ["stack:one"])
        file.unlink()
        self.assertEqual(0, wrapper.wait())
        self.assertEqual([], self.left(b))

    def test_a_killed_wrapper_frees_it_when_the_command_ends_though_the_session_lives(self):
        b = self.session("b")
        wrapper, file = self.begin("a", "stack:one")
        wrapper.kill()
        wrapper.wait()
        self.refused("Held", b.claim, ["stack:one"])
        waiting = self.later(b.claim, ["stack:one"], wait=60)
        file.unlink()
        self.assertEqual("its command was killed", waiting()["check"]["left"][0]["why"])
        self.assertIsNone(self.clients["a"].poll())

    def test_the_command_is_recorded_even_when_that_fails_at_first(self):
        self.recorded_after(ledger.procs, "identify", 3, subprocess.TimeoutExpired("ps", 1))
        self.recorded_after(ledger, "write", 2, OSError("No space left on device"))

    def recorded_after(self, module, name, call, error):
        """Run a command while one call of a function fails: the one that records the command."""
        b, file = self.session("b"), self.root.parent / "work"
        file.touch()
        real, calls = getattr(module, name), []

        def failing(*args):
            calls.append(args)
            if len(calls) == call:
                raise error
            return real(*args)
        with unittest.mock.patch.object(module, name, failing):
            running = threading.Thread(target=b.run, args=([sys.executable, "-c", WORK, str(file), "0"], ["stack:one"]))
            running.start()
            while not any(len(c["processes"]) == 2 for c in self.state()["claims"]):
                time.sleep(0.02)
            file.unlink()
            running.join()
        self.assertEqual([], self.state()["claims"])

    @unittest.skipIf(os.name == "nt", "process groups")
    def test_a_killed_wrapper_and_command_block_nobody(self):
        b = self.session("b")
        wrapper, _ = self.begin("a", "stack:one")
        child = self.state()["claims"][0]["processes"][1]["pid"]
        os.kill(wrapper.pid, signal.SIGKILL)
        os.kill(child, signal.SIGKILL)
        wrapper.wait()
        while procs.running([{**procs.identify(child)}]):
            time.sleep(0.02)
        self.assertEqual(["its command was killed"], self.left(b))

    def test_a_claim_of_the_session_stays_and_does_not_block_its_command(self):
        a, b = self.session("a"), self.session("b")
        a.claim(["stack:one"])
        wrapper, file = self.begin("a", "stack:one")
        a.release()
        self.refused("Held", b.claim, ["stack:one"])
        a.claim(["stack:one"])
        file.unlink()
        wrapper.wait()
        self.refused("Held", b.claim, ["stack:one"])

    def test_two_commands_of_one_session_do_not_overlap(self):
        first, file = self.begin("a", "stack:one")
        second, _ = self.begin("a", "stack:one", name="second")
        self.assertEqual(ledger.NOT_RUN, second.wait())
        self.assertEqual("Held", json.loads(second.stdout.read())["code"])
        waiting = self.later(self.session("a").claim, ["stack:one"], run="x", wait=60)
        file.unlink()
        first.wait()
        waiting()


class SlotsAndRefusals(RunCase):
    def test_a_slot_is_taken_while_it_runs_even_when_all_its_processes_are_killed(self):
        first, file = self.begin("a", "stack:one", "--slot", "builds")
        second, _ = self.begin("b", "stack:two", "--slot", "builds", name="second")
        self.assertEqual(ledger.NOT_RUN, second.wait())
        first.kill()
        first.wait()
        file.unlink()
        third, file = self.begin("b", "stack:two", "--slot", "builds", "--wait", "60", name="third")
        file.unlink()
        self.assertEqual(0, third.wait())

    def test_a_command_that_cannot_start_leaves_nothing(self):
        a = self.session("a")
        self.refused("NotRun", a.run, ["no-such-program"], ["stack:one"], purpose="x")
        self.refused("Invalid", a.run, ["x"], ["stack:one"], purpose="x", slot="unknown")
        self.assertEqual(([], []), (self.state()["claims"], self.state()["check"]))


class TheGuardReadsTheCommand(RunCase):
    def test_the_command_needs_what_its_line_claims(self):
        line = "python3 x/ledger.py claim {} --for x -- stackctl deploy one"
        self.assertIsNone(self.guard("a", line.format("stack:one")))
        self.assertIn("stack:one", self.guard("a", line.format("stack:two")))
        self.assertIn("stack:one", self.guard("a", line.format("stack:one --shared")))
        self.assertIn("stack:one", self.guard("a", line.format("stack:one") + "; stackctl deploy one"))


if __name__ == "__main__":
    unittest.main()
