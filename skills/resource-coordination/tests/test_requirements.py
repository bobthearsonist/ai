"""One class per requirement the ledger has to meet."""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import time
import unittest
import unittest.mock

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


class ASharedCheckoutCanBeBuilt(Case):
    def test_the_builder_waits_for_editors_and_holds_off_new_ones(self):
        a, b, c = map(self.session, "abc")
        a.register("checkout", about="git checkouts", path=True)
        repo = f"checkout:{self.root.parent}/repo"
        b.claim([repo + "/src"], purpose="edit")
        building = self.later(a.claim, [repo], purpose="build", wait=60)
        self.refused("Held", c.claim, [repo + "/docs"])
        b.release()
        building()
        self.assertEqual("build", self.refused("Held", b.claim, [repo + "/src"]).data["blockers"][0]["purpose"])
        a.release()
        b.claim([repo + "/src"])


class QueuesUnderPressure(Case):
    def test_many_waiters_all_get_their_turn_and_others_are_not_held_up(self):
        a = self.session("a")
        a.register("gateway", **GATEWAY)
        a.register("box", **BOX)
        env = {**os.environ, "RESOURCE_LEDGER_CLIENT_PID": str(os.getpid())}
        runs = [subprocess.Popen([sys.executable, ledger.__file__, "--root", str(self.root), "--session", f"s{n}", "claim",
                                  key, "--for", "x", "--wait", "120", "--", sys.executable, "-c", ""],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                for n, key in enumerate(["gateway:"] * 14 + ["box:free"])]
        self.assertEqual([0] * 15, [run.wait() for run in runs])

    def test_waiters_are_served_in_order(self):
        a, b, c = map(self.session, "abc")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        second, third = (self.later(s.claim, ["gateway:"], wait=60) for s in (b, c))
        a.release()
        second()
        self.assertEqual(["c"], [w["session"] for w in self.state()["queue"]])
        b.release()
        third()

    def test_a_busy_lock_does_not_cost_a_waiter_its_place(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        with unittest.mock.patch.object(ledger, "LOCK_SECONDS", 0):
            waiting = self.later(b.claim, ["gateway:"], wait=60)
            with ledger.locked(self.root):
                time.sleep(3 * ledger.POLL_SECONDS)
            self.assertEqual(["b"], [w["session"] for w in self.state()["queue"]])
        a.release()
        waiting()

    def test_release_and_session_end_cancel_a_wait(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        waiting = self.later(b.claim, ["gateway:"], wait=60)
        b.release()
        self.refused("Cancelled", waiting)
        self.assertEqual([], self.state()["queue"])

    def test_a_holder_is_not_behind_those_who_wait_for_it(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"])
        waiting = self.later(b.claim, ["gateway:"], wait=60)
        self.assertEqual(0, a.run([sys.executable, "-c", ""], ["gateway:"], purpose="mine"))
        a.release()
        waiting()

    def test_circles_through_a_pool_or_a_queued_command_are_found(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        b.claim(["box:two"])
        waiting = self.later(b.start, "box:two", wait=60)
        self.refused("Deadlock", a.claim, ["box:two"], wait=60)
        b.release()
        self.refused("Cancelled", waiting) if self.state()["queue"] == [] else self.fail("still queued")
        b.claim(["box:two"])
        waiting = self.later(a.claim, ["box:two"], run="x", wait=60)
        self.refused("Deadlock", b.claim, ["box:one"], wait=60)
        a.release()
        self.refused("Cancelled", waiting)

    def test_new_commands_of_a_session_do_not_overtake_a_waiter(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        for shared in (True, False):
            with self.subTest(shared=shared):
                a.claim(["gateway:"], shared=shared, run="first")
                waiting = self.later(b.claim, ["gateway:"], wait=60)
                self.refused("Held", a.claim, ["gateway:"], shared=shared, run="second")
                self.refused("Held", a.claim, ["gateway:"], shared=shared)
                with a.change() as state:
                    state["claims"].clear()  # the command ends
                waiting()
                b.release()

    def test_a_full_pool_is_no_circle_while_another_session_can_free_a_place(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.resize("boxes", 2, "room")
        for session, name in ((a, "box:one"), (b, "box:two")):
            session.claim([name])
            session.start(name)
        a.claim(["box:three"])
        waiting = self.later(a.start, "box:three", wait=60)
        b.stopped("box:two")
        waiting()
        a.claim(["box:four"])
        self.refused("Deadlock", a.start, "box:four", wait=60)

    def test_two_waits_of_one_session_are_no_circle(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        b.claim(["box:two", "box:three"])
        first, second = (self.later(b.start, name, wait=60) for name in ("box:two", "box:three"))
        a.resize("boxes", 3, "room")
        first()
        second()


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
        self.refused("InUse", a.register, "box", replace=1, why="x", **{**BOX, "parts": "host,name"})
        self.refused("InUse", a.remove, "box")
        a.register("box", replace=1, why="purge too", **{**BOX, "guard": ["labctl purge <name>"]})
        self.assertIn("box:two", self.guard("a", "labctl purge two"))
        self.refused("Registered", self.session("b").register, "box", replace=1, why="stale", **BOX)
        self.assertIn("purge too", self.state()["messages"][-1]["text"])
        a.release()
        a.remove("box")

    def test_a_pattern_that_cannot_work_is_refused(self):
        self.session("a").register("gateway", **GATEWAY)
        file = self.root / "state.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "types": {"bad": {"about": "x"}}}))
        self.session("a").register("box", **BOX)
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

    def test_other_names_of_an_instance_are_the_same_key_in_claims_and_commands(self):
        a, b = self.session("a"), self.session("b")
        a.register("server", about="servers", aliases={"192.0.2.10": "files", "files.example": "files"},
                   guard=["ssh <host> ... docker stop|rm"], parts="host,area")
        a.claim(["server:files"])
        self.refused("Held", b.claim, ["server:192.0.2.10/docker"])
        for command in ("ssh -p 22 me@192.0.2.10 'cd /srv && sudo docker stop web'", "ssh files.example docker rm web"):
            self.assertIsNone(self.guard("a", command))
            self.assertIn("server:files", self.guard("b", command))
        self.assertIn("claim server: ", self.guard("b", 'ssh $HOST "docker stop web"'))
        self.assertIn("server:other", self.guard("a", "ssh other docker stop web"))

    def test_spellings_of_a_key_are_one_key(self):
        a, b = self.session("a"), self.session("b")
        a.register("checkout", about="git checkouts", path=True)
        for one, other in (("checkout:x", "checkout: x"), ("checkout:caf\u00e9", "checkout:cafe\u0301")):
            self.assertEqual(a.resolve(self.state(), one), a.resolve(self.state(), other))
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
        b.resize("boxes", 2, "agreed with a")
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

    def test_an_instance_found_running_takes_a_place_even_in_a_full_pool(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        b.claim(["box:two"])
        b.start("box:two", running=True)
        self.assertEqual({"box:one", "box:two"}, set(self.state()["instances"]))

    def test_a_new_size_says_who_agreed_what(self):
        a = self.session("a")
        a.register("box", **BOX)
        self.refused("Invalid", a.resize, "boxes", 2, "")
        a.resize("boxes", 2, "RAM allows two")
        self.assertEqual((2, "RAM allows two", "a"), tuple(self.state()["pools"]["boxes"][k] for k in ("size", "why", "by")))

    def unheld(self, session):
        """A wait nobody could end is refused at once, naming what to check."""
        self.kill("a")
        session.claim(["box:two"])
        error = self.refused("Unheld", session.start, "box:two", wait=3600)
        session.claim(["box:one"])
        return error.data["instances"]

    def test_an_instance_outlives_its_session_and_the_next_one_can_clear_it(self):
        a, b = self.session("a"), self.session("b")
        a.register("box", **BOX)
        a.claim(["box:one"])
        a.start("box:one")
        self.assertEqual(["box:one"], list(self.unheld(b)))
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


class SessionsWarnEachOther(Case):
    def test_a_message_reaches_every_session_with_its_next_claim(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.message("The gateway restarts at noon")
        self.assertEqual(["The gateway restarts at noon"], [m["text"] for m in b.claim(["gateway:"])["messages"]])
        self.assertIn(" message ", self.guard("a", "docker stop gateway"))


class DeadSessionsNeverBlock(Case):
    def test_a_dead_sessions_claim_is_dropped_and_the_next_holder_is_told(self):
        a, b, c = map(self.session, "abc")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], purpose="half an upgrade")
        self.kill("a")
        self.assertEqual("half an upgrade", b.claim(["gateway:"])["check"]["left"][0]["purpose"])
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

    def test_a_session_in_another_container_or_machine_counts_as_running(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.client["space"] = "pid:[1] elsewhere"
        a.claim(["gateway:"])
        self.kill("a")
        self.refused("Held", b.claim, ["gateway:"])
        a.release()
        b.claim(["gateway:"])

    def test_the_client_can_be_the_first_process_of_a_container(self):
        shell, agent = 999_999, os.getpid()
        table = {shell: (agent, "sh"), agent: (0, "claude")}
        with unittest.mock.patch.object(procs, "_table", lambda: table), \
                unittest.mock.patch.object(os, "getppid", lambda: shell), unittest.mock.patch.dict(os.environ):
            for name in ("RESOURCE_LEDGER_CLIENT_PID", "CLAUDE_PID"):
                os.environ.pop(name, None)
            self.assertEqual(agent, procs.client()["pid"])
        self.refused("NoClient", ledger.Ledger(self.root, "x", {"pid": 0, "started": None, "space": ""}).claim, ["a:"])

    def test_a_process_that_cannot_be_read_counts_as_running(self):
        def broken(_):
            raise OSError("no process table")
        original, procs.starts = procs.starts, broken
        self.addCleanup(setattr, procs, "starts", original)
        record = {"pid": 1, "started": 1, "space": procs.SPACE}
        self.assertEqual([record], procs.running([record]))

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
        self.assertIn("guard: off", self.run_script("guard.py", "pre-tool", stdin=payload).stdout)

    def test_it_never_denies_what_nobody_could_claim(self):
        self.session("a").register("gateway", **GATEWAY)
        file = self.root / "state.json"
        good = file.read_text()
        for field, record in (("queue", {"session": "x"}), ("claims", {"key": "gateway:"}), ("claims", 5)):
            with self.subTest(field, record=record):
                file.write_text(json.dumps({**json.loads(good), field: [record]}))
                self.assertIsNone(self.reason("b", "docker stop gateway"))
        file.write_text(good)
        if os.name != "nt" and os.geteuid():
            self.root.chmod(0o500)
            self.addCleanup(self.root.chmod, 0o700)
            self.assertIsNone(self.reason("b", "docker stop gateway"))
            self.root.chmod(0o700)
        self.assertIsNotNone(self.reason("b", "docker stop gateway"))

    def test_one_bad_definition_does_not_switch_off_the_others(self):
        self.session("a").register("gateway", **GATEWAY)
        file = self.root / "state.json"
        state = json.loads(file.read_text())
        state["types"].update(bad={"about": "x"}, worse={**state["types"]["gateway"], "guard": ["docker <"]})
        file.write_text(json.dumps(state))
        self.assertIsNotNone(self.reason("b", "docker stop gateway"))
        payload = json.dumps({"session_id": str(self.root), "tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.assertIn("type bad cannot be read", self.run_script("guard.py", "pre-tool", stdin=payload).stdout)
        self.assertEqual("", self.run_script("guard.py", "pre-tool", stdin=payload).stdout)

    def test_only_an_exclusive_claim_of_the_same_session_allows(self):
        a, b = self.session("a"), self.session("b")
        a.register("gateway", **GATEWAY)
        a.claim(["gateway:"], shared=True)
        self.assertIn("You hold gateway: (shared)", self.guard("a", "docker stop gateway"))
        a.claim(["gateway:"], purpose="update")
        self.assertIsNone(self.guard("a", "docker stop gateway"))
        self.assertIn("update", self.guard("b", "docker stop gateway"))

    def test_a_session_without_a_known_client_can_still_claim(self):
        original, procs._table = procs._table, lambda: {}
        self.addCleanup(setattr, procs, "_table", original)
        with unittest.mock.patch.dict(os.environ):
            for name in ("RESOURCE_LEDGER_CLIENT_PID", "CLAUDE_PID"):
                os.environ.pop(name, None)
            self.assertEqual(procs.identify(os.getppid()), procs.client())

    def test_a_person_can_choose_the_enforcing_copy_or_none(self):
        self.session("a").register("gateway", **GATEWAY)
        host = self.root.parent / "host.json"
        for named, denies in (("none", False), ("another-plugin", False), ("Resource-Coordination", True)):
            with self.subTest(named):
                host.write_text(json.dumps({"guard": named, "types": ["left over"]}))
                self.assertEqual(denies, self.reason("b", "docker stop gateway") is not None)

    def test_the_log_names_keys_but_never_the_command(self):
        self.session("a").register("gateway", **GATEWAY)
        self.guard("b", "TOKEN=hunter2 docker stop gateway")
        text = (self.root.parent / "guard.log").read_text()
        self.assertIn("docker restart|stop|rm gateway", text)
        self.guard("b", "docker stop gateway --token hunter3")
        self.assertNotIn("hunter", (self.root.parent / "guard.log").read_text())
        self.assertNotIn("hunter", text)

    def test_the_hook_launcher_finds_the_guard(self):
        if not shutil.which("sh"):
            self.skipTest("no sh")
        self.session("a").register("gateway", **GATEWAY)
        launcher = pathlib.Path(ledger.__file__).resolve().parent.parent / "hooks" / "run-guard.sh"
        payload = {"session_id": "b", "tool_name": "Bash", "tool_input": {"command": "docker stop gateway"}}
        done = subprocess.run(["sh", str(launcher), "pre-tool"], input=json.dumps(payload), capture_output=True, text=True,
                              env={**os.environ, "RESOURCE_LEDGER_ROOT": str(self.root), "RESOURCE_GUARD_CACHE": str(self.root),
                                   "RESOURCE_COORDINATION_REGISTRY": str(self.root / "none"),
                                   "RESOURCE_GUARD_LOG": str(self.root / "log")})
        self.assertIn('"deny"', done.stdout, done.stderr)

    def test_the_ledgers_own_calls_are_never_denied(self):
        self.session("a").register("gateway", **GATEWAY)
        self.assertIsNone(self.guard("b", "python3 x/ledger.py register gateway --guard 'docker stop gateway'"))


if __name__ == "__main__":
    unittest.main()
