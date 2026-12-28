"""One class per requirement the ledger has to meet."""
import json
import os
import pathlib
import shlex
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from support import BOX, GATEWAY, Case, ledger, procs  # noqa: E402


class LiveWorkIsNeverTrampled(Case):
    def test_an_exclusive_claim_keeps_others_out_until_released(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], purpose="update it")
        self.assertEqual("update it", self.refused("Held", b.claim, ["gateway:"]).data["blockers"][0]["purpose"])
        self.refused("Held", b.claim, ["gateway:"], shared=True)
        a.release()
        b.claim(["gateway:"])

    def test_a_request_for_several_keys_takes_all_or_none(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        self.refused("Held", b.claim, ["box:two", "box:one"])
        self.assertEqual(["box:one"], [c["key"] for c in self.state()["claims"]])

    def test_a_key_covers_the_longer_ones(self):
        a, b = self.session("a"), self.session("b")
        a.register("pod", about="pods", parts="ns,name", guard=["kubectl delete pod <name> -n <ns=default>"])
        a.claim(["pod:test"])
        self.refused("Held", b.claim, ["pod:test/web"])
        self.refused("Held", b.claim, ["pod:"])
        b.claim(["pod:prod/web"])
        b.claim(["pod:testing"])

    def test_racing_sessions_get_one_grant(self):
        self.session("a").register("gateway", **GATEWAY)
        runs = [subprocess.Popen(
            [sys.executable, ledger.__file__, "--root", str(self.root), "--session", f"s{n}",
             "claim", "gateway:", "--for", "race"], stdout=subprocess.DEVNULL,
            env={**os.environ, "RESOURCE_LEDGER_CLIENT_PID": str(os.getpid())}) for n in range(8)]
        self.assertEqual([0] + [1] * 7, sorted(run.wait() for run in runs))


class AnyResourceCanBeRegistered(Case):
    def test_registering_is_enough_to_guard_a_new_tool(self):
        a = self.session("a")
        self.assertIsNone(self.guard("b", "labctl stop one"))
        a.register("box", **BOX)
        self.assertIn("box:one", self.guard("b", "labctl stop one"))
        self.refused("Unregistered", a.claim, ["other:one"])

    def test_a_definition_can_change_while_in_use_but_not_its_keys(self):
        a = self.session("a")
        a.register("box", **BOX)
        a.claim(["box:one"])
        self.refused("Registered", a.register, "box", **{**BOX, "guard": []})
        self.refused("InUse", a.register, "box", replace=True, **{**BOX, "parts": "host,name"})
        self.refused("InUse", a.remove, "box")
        a.register("box", replace=True, **{**BOX, "guard": ["labctl purge <name>"]})
        self.assertIn("box:two", self.guard("a", "labctl purge two"))
        a.release()
        a.remove("box")

    def test_a_pattern_that_cannot_work_is_refused(self):
        for bad in ("docker", "docker stop <na", "docker stop <other>", "<name> stop"):
            with self.subTest(bad):
                self.refused("Invalid", self.session("a").register, "box", about="x", guard=[bad])


class OneResourceHasOneName(Case):
    def test_a_type_for_the_same_commands_is_refused_unless_it_says_why(self):
        a = self.session("a")
        a.register("gateway", **GATEWAY)
        twin = {"about": "containers", "guard": ["docker stop <name>"]}
        self.assertIn("gateway", self.refused("Overlap", a.register, "container", **twin).data["types"])
        a.register("container", distinct="any other container", **twin)

    def test_spellings_of_a_key_are_one_key(self):
        a, b = self.session("a"), self.session("b")
        a.register("checkout", about="git checkouts", path=True)
        real, link = self.root.parent / "repo", self.root.parent / "link"
        (real / "sub").mkdir(parents=True)
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            link = real
        a.claim([f"checkout:{real}"])
        self.refused("Held", b.claim, [f"checkout:{link}/sub/.."])
        self.refused("Held", b.claim, [f"CHECKOUT:{link}/sub"])


class PoolsLimitInstances(Case):
    def test_a_full_pool_refuses_until_a_place_is_free_or_the_size_grows(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        a.start("box:one")
        b.claim(["box:two"])
        self.assertEqual("box:one", self.refused("Held", b.start, "box:two").data["blockers"][0]["instance"])
        b.resize("boxes", 2)
        b.start("box:two")
        self.refused("NotHeld", b.stopped, "box:one")
        a.stopped("box:one")
        self.assertEqual(["box:two"], list(self.state()["instances"]))

    def test_waiting_for_a_place(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        b.claim(["box:two"])
        waiting = self.later(b.start, "box:two", wait=60)
        a.stopped("box:one")
        self.assertEqual("box:two", waiting()["started"])

    def test_an_instance_outlives_its_session_and_the_next_one_can_clear_it(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        self.kill("a")
        b.claim(["box:one", "box:two"])
        self.refused("Held", b.start, "box:two")
        b.stopped("box:one")
        b.start("box:two")


class CompatibleWorkSharesAndTheRestQueues(Case):
    def test_shared_claims_coexist(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], shared=True)
        b.claim(["gateway:"], shared=True)
        self.refused("Held", a.claim, ["gateway:"])
        b.release()
        self.assertEqual("exclusive", a.claim(["gateway:"])["mode"])
        self.assertEqual(1, len(self.state()["claims"]))

    def test_the_queue_is_first_come_first_served(self):
        a, b, c = map(self.session, "abc")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], shared=True)
        waiting = self.later(b.claim, ["gateway:"], wait=60)
        self.refused("Held", c.claim, ["gateway:"], shared=True)
        a.release()
        waiting()
        self.assertEqual(["b"], [item["session"] for item in self.state()["claims"]])

    def test_a_wait_that_times_out_leaves_the_queue(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        self.refused("Held", b.claim, ["gateway:"], wait=0.1)
        self.assertEqual([], self.state()["queue"])

    def test_the_request_that_would_close_a_circle_is_refused(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        b.claim(["box:two"])
        waiting = self.later(a.claim, ["box:two"], wait=60)
        self.refused("Deadlock", b.claim, ["box:one"], wait=60)
        b.release()
        waiting()


class DeadSessionsNeverBlock(Case):
    def test_a_dead_sessions_claim_is_dropped_and_the_next_holder_is_told(self):
        a, b, c = map(self.session, "abc")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], purpose="half an upgrade")
        self.kill("a")
        self.assertEqual("half an upgrade", b.claim(["gateway:"])["check"]["died"][0]["purpose"])
        b.release()
        self.assertNotIn("check", c.claim(["gateway:"]))

    def test_a_session_lives_while_any_of_its_processes_does(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], shared=True)
        ledger.Ledger(self.root, "a", b.client).claim(["gateway:"], shared=True)
        self.kill("a")
        self.assertEqual(1, len(b.inspect()["claims"]))

    def test_a_reused_pid_is_not_the_old_process(self):
        a = self.session("a")
        self.assertEqual([a.client], procs.running([a.client, {**a.client, "started": 1}]))

    def test_a_process_that_cannot_be_read_counts_as_running(self):
        def broken(_):
            raise OSError("no process table")
        original, procs.starts = procs.starts, broken
        self.addCleanup(setattr, procs, "starts", original)
        self.assertEqual([{"pid": 1, "started": 1}], procs.running([{"pid": 1, "started": 1}]))

    def test_a_killed_wait_leaves_the_queue(self):
        a = self.session("a")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        run = subprocess.Popen([sys.executable, ledger.__file__, "--root", str(self.root), "--session", "b", "claim",
                                "gateway:", "--for", "x", "--wait", "600"], stdout=subprocess.DEVNULL,
                               env={**os.environ, "RESOURCE_LEDGER_CLIENT_PID": str(os.getpid())})
        while not self.state()["queue"]:
            pass
        run.kill()
        run.wait()
        self.assertEqual([], a.inspect()["queue"])


class ItWorksUnattended(Case):
    def test_the_calls_a_deny_prints_lead_to_the_command(self):
        self.session("a").register("box", **BOX)
        self.session("b")
        env = {"RESOURCE_LEDGER_CLIENT_PID": str(self.clients["b"].pid)}
        for _ in range(2):  # the claim, then the place in the pool
            calls = [shlex.split(line) for line in self.guard("b", "labctl up one").splitlines() if "--session" in line]
            wanted = next(c for c in calls if ("start" if self.state()["claims"] else "claim") in c)
            done = self.run_script("ledger.py", *wanted[2:], **env)
            self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIsNone(self.guard("b", "labctl up one"))

    def test_the_session_end_hook_releases_everything(self):
        a = self.session("a")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        self.run_script("guard.py", "session-end", stdin=json.dumps({"session_id": "a"}))
        self.assertEqual(([], {}), (self.state()["claims"], self.state()["sessions"]))


class TheGuardLocksNobodyOut(Case):
    def test_it_does_nothing_without_a_ledger_and_allows_with_a_broken_one(self):
        self.assertIsNone(self.guard("a", "docker stop gateway"))
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        (self.root / "state.json").write_text('{"version": 3}')
        payload = json.dumps({"session_id": "a", "tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.assertIn("guard is off", self.run_script("guard.py", "pre-tool", stdin=payload).stdout)

    def test_only_an_exclusive_claim_of_the_same_session_allows(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], shared=True)
        self.assertIn("You hold gateway: (shared)", self.guard("a", "docker stop gateway"))
        a.claim(["gateway:"], purpose="update")
        self.assertIsNone(self.guard("a", "docker stop gateway"))
        self.assertIn("update", self.guard("b", "docker stop gateway"))

    def test_the_ledgers_own_calls_are_never_denied(self):
        self.session("a").register("gateway", **GATEWAY)
        self.assertIsNone(self.guard("b", "python3 x/ledger.py register gateway --guard 'docker stop gateway'"))


if __name__ == "__main__":
    unittest.main()
