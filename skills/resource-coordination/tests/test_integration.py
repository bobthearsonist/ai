"""The CLI and the guard as separate processes, run by stand-in agent clients."""
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import textwrap
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "support"))

import harness  # noqa: E402

WAIT = {"timeoutMs": 20000, "pollMs": 50}


def key(identity, mode="exclusive"):
    return {"kind": "key", "identity": identity, "mode": mode}


def path(identity, mode="exclusive"):
    return {"kind": "path", "identity": str(identity), "mode": mode}


def claude_payload(client, command, mode="default"):
    return {"session_id": client.client_session, "transcript_path": str(client.host.tmp / "transcript.jsonl"),
            "cwd": str(client.host.tmp), "hook_event_name": "PreToolUse", "permission_mode": mode,
            "tool_name": "Bash", "tool_input": {"command": command}}


def copilot_payload(client, command):
    return {"sessionId": client.client_session, "cwd": str(client.host.tmp), "toolName": "bash",
            "toolArgs": json.dumps({"command": command})}


class IntegrationCase(unittest.TestCase):
    def setUp(self):
        self.host = harness.Host(self)

    def assert_client_is_stand_in(self, client, joined):
        found = joined["client"]
        if not found or found["pid"] != client.process.pid:
            self.skipTest(f"the ancestor walk does not resolve to the stand-in client: {found}")

    def joined(self, label, room="shared"):
        client = self.host.client(label, join=False)
        self.assert_client_is_stand_in(client, client.join(room))
        return client

    def guard(self, client, payload):
        """The hook's parsed output, or None when it allowed the call silently."""
        result = client.spawn([harness.PYTHON, str(harness.GUARD), "pre-tool"], stdin=json.dumps(payload)).result()
        self.assertEqual(0, result.rc, result.err)
        return json.loads(result.out) if result.out.strip() else None

    def assert_allowed(self, client, command):
        # The guard fails open with a message, so only silence proves that it checked and allowed.
        self.assertIsNone(self.guard(client, claude_payload(client, command)))

    def assert_decision(self, client, payload, decision, *fragments):
        output = self.guard(client, payload)
        self.assertIsNotNone(output, "the guard allowed the call")
        self.assertEqual(decision, output.get("permissionDecision"), output)
        self.assertEqual(decision, output["hookSpecificOutput"]["permissionDecision"])
        for fragment in fragments:
            self.assertIn(fragment, output["permissionDecisionReason"])


class QueueTests(IntegrationCase):
    def test_waiter_is_granted_when_the_holder_releases(self):
        first, second = self.joined("a"), self.joined("b")
        held = first.call("claim", resources=[key("stack:app")])["claimId"]
        second.refused("claim", "Conflict", resources=[key("stack:app")])

        waiting = second.start_call("claim", resources=[key("stack:app")], wait=WAIT)
        self.host.queued(1)
        self.assertFalse(waiting.done())
        first.call("release", claimIds=[held])

        granted = waiting.result().json()
        self.assertTrue(granted["ok"], granted)
        self.assertEqual(second.session, self.host.claim_record(granted["data"]["claimId"])["owner"])
        self.assertEqual([], self.host.state()["requests"])

    def test_killed_waiter_does_not_block_the_next_one(self):
        holder, doomed, patient = self.joined("a"), self.joined("b"), self.joined("c")
        held = holder.call("claim", resources=[key("stack:app")])["claimId"]
        dead_wait = doomed.start_call("claim", resources=[key("stack:app")], wait=WAIT)
        self.host.queued(1)
        next_wait = patient.start_call("claim", resources=[key("stack:app")], wait=WAIT)
        self.host.queued(2)

        dead_wait.kill()
        holder.call("release", claimIds=[held])

        granted = next_wait.result().json()
        self.assertTrue(granted["ok"], granted)
        state = self.host.state()
        self.assertEqual([patient.session], [claim["owner"] for claim in state["claims"]])
        self.assertEqual([], state["requests"])


class PoolTests(IntegrationCase):
    def test_pool_of_one_queues_the_second_instance_until_the_policy_raises_it(self):
        first, second = self.joined("a"), self.joined("b")
        first.call("claim", resources=[key("box:one")])
        first.call("start", instance="box:one")
        second.call("claim", resources=[key("box:two")])
        second.refused("start", "Busy", instance="box:two")

        waiting = second.start_call("start", instance="box:two", wait=WAIT)
        self.host.queued(1)
        self.assertFalse(waiting.done())
        first.call("set-policy", pool="boxes", size=2, reason="room for both")

        started = waiting.result().json()
        self.assertTrue(started["ok"], started)
        self.assertEqual({"box:one", "box:two"}, {item["key"] for item in self.host.state()["instances"]})
        pool = self.host.pool("boxes")
        self.assertEqual((2, 2, 0), (pool["size"], pool["used"], pool["free"]))
        self.assertIn("room for both", self.host.state()["messages"][-1]["text"])

    def test_unmanaged_instance_takes_a_place_is_flagged_and_is_adopted(self):
        session = self.joined("a")
        session.call("claim", resources=[key("box:mine")])
        self.host.world(box=["stray"])

        detected = session.call("inspect", detect=True)
        self.assertEqual([("box:stray", "unmanaged")],
                         [(item["key"], item["source"]) for item in detected["state"]["instances"]])
        self.assertEqual(1, self.host.pool("boxes")["used"])
        refusal = session.refused("start", "Capacity", instance="box:mine")
        self.assertEqual(["box:stray"], refusal["data"]["idle"])
        session.refused("adopt", "Invalid", instance="box:stray")

        adopted = session.call("adopt", instance="box:stray", unmanaged=True)

        self.assertFalse(adopted["cleared"])
        self.assertEqual("managed", self.host.state()["instances"][0]["source"])
        claim = self.host.claim_record(adopted["claimId"])
        self.assertEqual((session.session, "held"), (claim["owner"], claim["state"]))


class DeadClientTests(IntegrationCase):
    def test_killed_clients_claim_is_adopted_while_a_live_claim_stays(self):
        doomed, bystander, heir = self.joined("a"), self.joined("b"), self.joined("c")
        abandoned = doomed.call("claim", resources=[key("stack:app")])["claimId"]
        untouched = bystander.call("claim", resources=[key("stack:other")])["claimId"]
        before = self.host.claim_record(untouched)

        doomed.kill()
        refusal = heir.refused("claim", "Orphaned", resources=[key("stack:app")])
        self.assertIn(abandoned, json.dumps(refusal))
        self.assertEqual("orphaned", self.host.claim_record(abandoned)["state"])
        heir.call("adopt", claimId=abandoned)

        adopted = self.host.claim_record(abandoned)
        self.assertEqual((heir.session, "held"), (adopted["owner"], adopted["state"]))
        self.assertEqual(before, self.host.claim_record(untouched))
        heir.refused("adopt", "Conflict", claimId=untouched)


class BuildTests(IntegrationCase):
    SCRIPT = textwrap.dedent("""
        import json, sys
        parameters = json.load(sys.stdin)
        with open(parameters["marker"], "a", encoding="utf-8") as stream:
            stream.write("built\\n")
        print("RESOURCE_LEDGER_OUTCOME " + json.dumps({"outcome": parameters["outcome"], "note": "from the build"}))
    """)

    def script(self, name, body):
        file = self.host.tmp / name
        file.write_bytes(body.encode("utf-8"))
        return {"scriptPath": str(file), "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}

    def test_barrier_build_in_a_shared_checkout(self):
        captain, member = self.joined("a", "checkout"), self.joined("b", "checkout")
        outsider = self.joined("c", "elsewhere")
        checkout = self.host.tmp / "checkout"
        checkout.mkdir()
        stack = captain.call("claim", resources=[key("stack:app")], wait=WAIT)["claimId"]
        edits = member.call("claim", resources=[path(checkout / "src")])["claimId"]

        barrier = captain.call("cohort", expectedGeneration=0, candidate="abc",
                               cohort=[captain.session, member.session], resources=[path(checkout)])
        step = {"generation": barrier["generation"], "candidate": "abc"}
        captain.call("ready", **step)
        captain.refused("freeze", "Barrier", **step)
        member.call("ready", **step)
        captain.call("freeze", **step)

        member.refused("release", "Busy", claimIds=[edits])
        outsider.refused("claim", "Conflict", resources=[path(checkout / "docs", "shared")])

        marker = self.host.tmp / "marker.txt"
        build = self.script("build.py", self.SCRIPT)
        run = {**build, "resources": [path(checkout), key("stack:app")], "pool": "heavy-build"}
        applied = captain.call("run", parameters={"marker": str(marker), "outcome": "applied"}, **run)
        self.assertEqual(("applied", 0), (applied["outcome"], applied["exitCode"]))
        self.assertIsNone(self.host.claim_record(applied["claimId"]))
        self.assertEqual(0, self.host.pool("heavy-build")["used"])
        self.assertIn("from the build", self.host.state()["notes"]["stack:app"][-1]["text"])

        partial = captain.call("run", parameters={"marker": str(marker), "outcome": "partial"}, **run)
        self.assertEqual("partial", partial["outcome"])
        self.assertEqual("attention", self.host.claim_record(partial["claimId"])["state"])
        self.assertEqual(2, len(marker.read_text(encoding="utf-8").splitlines()))
        captain.refused("release", "Conflict", claimIds=[partial["claimId"]])
        captain.call("release", claimIds=[partial["claimId"]], resolved="checked the stack and the checkout")
        self.assertIsNone(self.host.claim_record(partial["claimId"]))

        captain.call("thaw", **step)
        member.call("release", claimIds=[edits])
        captain.call("release", claimIds=[stack])
        self.assertEqual([], self.host.state()["claims"])
        outsider.call("claim", resources=[path(checkout)])

    def test_killed_run_leaves_an_attention_claim(self):
        session, other = self.joined("a"), self.joined("b")
        marker = self.host.tmp / "running.txt"
        slow = self.script("slow.py", textwrap.dedent("""
            import json, os, sys, time
            with open(json.load(sys.stdin)["marker"], "w", encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
            time.sleep(20)
        """))
        running = session.start_call("run", parameters={"marker": str(marker)}, resources=[key("stack:app")],
                                     pool="heavy-build", **slow)
        self.host.until(lambda: marker.is_file() and marker.read_text(encoding="utf-8"), "the script to start")
        pid = int(marker.read_text(encoding="utf-8"))

        running.kill()
        other.refused("claim", "Conflict", resources=[key("stack:app")])

        [claim] = self.host.state()["claims"]
        self.assertEqual(("run", "attention", session.session), (claim["kind"], claim["state"], claim["owner"]))
        self.assertIn("run interrupted", claim["note"])
        sys.path.insert(0, str(harness.SCRIPTS))
        import ledger_proc

        processes = ledger_proc.SystemProcesses()
        self.host.until(lambda: not processes.alive(pid, None), "the script to be killed with its runner", 10)


class GuardTests(IntegrationCase):
    def test_lifecycle_command_needs_a_claim_and_then_a_start(self):
        session = self.joined("a")
        command = "boxctl up one"

        self.assert_decision(session, claude_payload(session, command), "deny", "box:one", "--action claim")
        self.assert_decision(session, copilot_payload(session, command), "deny", "box:one")
        session.call("claim", resources=[key("box:one")])
        self.assert_decision(session, claude_payload(session, command), "deny", "--action start")
        # The identical retry allowance must not apply to a rule that derives instances.
        self.assert_decision(session, claude_payload(session, command), "deny", "--action start")
        session.call("start", instance="box:one")

        self.assert_allowed(session, command)
        self.assertIsNone(self.guard(session, copilot_payload(session, command)))
        stranger = self.joined("b")
        self.assert_decision(stranger, claude_payload(stranger, command), "deny", "work of a")

    def test_ask_rule_denies_when_nobody_can_answer(self):
        session = self.joined("a")
        command = "boxctl purge"

        self.assert_decision(session, claude_payload(session, command), "ask", "removes every box")
        self.assert_decision(session, claude_payload(session, command, "bypassPermissions"), "deny")
        self.assert_decision(session, claude_payload(session, command, "dontAsk"), "deny")
        self.assert_decision(session, copilot_payload(session, command), "deny")

    def test_session_end_leaves_the_client_sessions_ledger_sessions(self):
        session, other = self.joined("a"), self.joined("b")
        second = session.call("join", purpose="second task", roomKey="other", clientSession=session.client_session)
        session.call("claim", resources=[key("stack:app")])
        kept = other.call("claim", resources=[key("stack:other")])["claimId"]
        payload = {"session_id": session.client_session, "transcript_path": str(self.host.tmp / "t.jsonl"),
                   "cwd": str(self.host.tmp), "hook_event_name": "SessionEnd", "reason": "exit"}

        done = session.spawn([harness.PYTHON, str(harness.GUARD), "session-end"], stdin=json.dumps(payload)).result()

        self.assertEqual((0, ""), (done.rc, done.out.strip()), done.err)
        state = self.host.state()
        left = {item["id"]: bool(item["left"]) for item in state["sessions"]}
        self.assertEqual({session.session: True, second["sessionId"]: True, other.session: False}, left)
        self.assertEqual([kept], [claim["id"] for claim in state["claims"]])

    def test_broker_type_added_by_a_fragment_alone(self):
        fragments = self.host.tmp / "config" / "registry.d"
        fragments.mkdir()
        (fragments / "messaging.json").write_text(json.dumps({
            "version": 2,
            "pools": [{"name": "brokers", "kind": "instance", "size": 1, "max": 2}],
            "types": [{"type": "broker", "owner": "messaging", "parts": [{"name": "name"}], "pool": "brokers",
                       "listing": self.host.listing("broker")}],
            "resources": [{"key": "broker:", "why": "others consume from these brokers", "rules": [
                {"id": "broker-start", "mode": "claim", "all": [r"\bbrokerctl\s+start\b"],
                 "instance": {"type": "broker", "capture": r"(?P<name>broker-[\w.-]+)", "capture_all": True,
                              "started": True}}]}],
        }), encoding="utf-8")
        session = self.joined("a")
        command = "brokerctl start broker-orders"

        self.assert_decision(session, claude_payload(session, command), "deny", "broker:broker-orders")
        session.call("claim", resources=[key("broker:")])
        self.assert_decision(session, claude_payload(session, command), "deny", "--action start")
        session.call("start", instance="broker:broker-orders")
        self.assert_allowed(session, command)

        session.refused("start", "Busy", instance="broker:broker-audit")
        session.call("set-policy", pool="brokers", size=2, reason="a second queue")
        session.call("start", instance="broker:broker-audit")
        self.assert_allowed(session, "brokerctl start broker-orders broker-audit")

        self.host.world(broker=["broker-orders", "broker-audit", "broker-manual"])
        detected = session.call("inspect", detect=True)
        sources = {item["key"]: item["source"] for item in detected["state"]["instances"]}
        self.assertEqual("unmanaged", sources["broker:broker-manual"])
        session.call("stopped", instance="broker:broker-audit")
        self.assertNotIn("broker:broker-audit", {item["key"] for item in self.host.state()["instances"]})

    def test_hook_wrapper_finds_the_guard_in_both_layouts(self):
        shell = shutil.which("sh")
        git = shutil.which("git")
        if shell is None and git and os.name == "nt":
            candidate = pathlib.Path(git).parents[1] / "usr" / "bin" / "sh.exe"
            shell = str(candidate) if candidate.is_file() else None
        if shell is None:
            self.skipTest("sh is not available")
        session = self.joined("a")
        plugin = self.host.tmp / "plugin"
        shutil.copytree(harness.SKILL / "hooks", plugin / "hooks")
        shutil.copytree(harness.SCRIPTS, plugin / "skills" / "resource-coordination" / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        # Git's sh needs its own folder for dirname and uname.
        env = {"PATH": str(pathlib.Path(shell).parent) + os.pathsep + os.environ.get("PATH", "")}

        for layout in (harness.SKILL, plugin):
            with self.subTest(layout=layout.name):
                wrapper = (layout / "hooks" / "run-guard.sh").as_posix()
                done = session.spawn([shell, wrapper, "pre-tool"], env=env,
                                     stdin=json.dumps(claude_payload(session, "boxctl up one"))).result()
                self.assertEqual(0, done.rc, done.err)
                self.assertEqual("deny", done.json()["permissionDecision"])


if __name__ == "__main__":
    unittest.main()
