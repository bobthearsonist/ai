"""The CLI and the guard as separate processes, run by stand-in agent clients."""
import json
import os
import pathlib
import shutil
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "support"))

import harness  # noqa: E402
from harness import filled, key, path  # noqa: E402

WAIT = {"timeoutMs": 20000, "pollMs": 50}
# `labctl` is a made-up tool: only the words of its commands matter, and nothing runs it.
BOX = {"type": "box", "about": "labctl boxes, named as `labctl list` shows them", "pool": "boxes",
       "guard": ["labctl stop|delete <name>"], "starts": ["labctl up <name>"]}
BROKER = {"type": "broker", "about": "message brokers", "pool": "brokers",
          "guard": ["mqctl stop <name>"], "starts": ["mqctl up <name>"]}


class MadeUpToolTests(harness.Case):
    def files(self):
        return {str(item): item.read_bytes() for folder in (harness.SKILL, self.host.tmp / "config")
                for item in folder.rglob("*") if item.is_file() and "__pycache__" not in item.parts}

    def test_two_sessions_coordinate_on_a_new_resource_with_no_file_changed(self):
        before = self.files()
        first, second = self.host.client("a"), self.host.client("b", join=False)
        self.register(first, {
            "type": "sandbox", "about": "labctl sandboxes", "pool": "sandboxes",
            "guard": ["labctl stop|delete <name=default> --grace <_>"],
            "starts": ["labctl up <name=default> --grace <_>"], "listing": "labctl list --json"})
        held = first.call("claim", resources=[key("sandbox:demo")])["claimId"]
        first.call("start", instance="sandbox:demo")
        self.assert_allowed(first, "labctl up demo")

        command = "labctl stop --grace 5 demo"
        calls = harness.printed_calls(self.denied(second, command, "sandbox:demo", "work of a"))
        joined = self.ran(second.shell(filled(calls["join"][0], purpose="stop the demo")))
        ids = {"session": joined["sessionId"], "room": joined["roomId"], "purpose": "stop the demo"}
        waiting = second.shell(filled(calls["claim"][0], **ids))
        self.host.queued(1)
        self.assertFalse(waiting.done())
        first.call("release", claimIds=[held])

        granted = self.ran(waiting)
        self.assertEqual(ids["session"], self.host.claim_record(granted["claimId"])["owner"])
        self.assert_allowed(second, command)
        self.denied(first, command, "stop the demo")
        self.assertEqual(before, self.files())

    def test_an_overbroad_rule_can_be_changed_with_the_printed_register_call(self):
        session = self.host.client("a")
        self.register(session, {"type": "tool", "about": "a made-up script runner", "guard": ["python <name>"]})
        command = "python build.py"
        calls = harness.printed_calls(self.denied(session, command, "tool:build.py"))
        self.assert_allowed(session, f"python {harness.CLI.as_posix()} --action inspect")
        for blocks in calls.values():
            self.assert_allowed(session, blocks[0])

        register = filled(calls["register"][0], why="only one script matters")
        self.assertIn('"python <name>"', register)
        register = register.replace('"python <name>"', '"labctl stop <name>"')
        self.assert_allowed(session, register)
        self.assertTrue(self.ran(session.shell(register))["changed"])

        self.assert_allowed(session, command)
        self.denied(session, "labctl stop one", "tool:one")

    def test_a_hostile_command_line_is_answered_in_time(self):
        session = self.host.client("a")
        for definition in (BOX, BROKER, {"type": "app", "about": "apps run from a folder",
                                         "parts": [{"name": "dir", "kind": "path"}],
                                         "guard": ["appctl run --project|-p <dir=.>"]}):
            self.register(session, definition)
        lines = {
            "many names": "labctl stop " + " ".join(f"b{i}" for i in range(20000)),
            "many commands": ";".join(f"labctl stop b{i}" for i in range(6000)),
            "substitutions": "labctl stop " + "$(" * 50000,
            "quotes": "mqctl stop " + "\"'" * 50000,
            "nested shells": "bash -c \"" * 10000 + "appctl run",
            "flags": "appctl run " + "-p x " * 20000,
        }
        for name, command in lines.items():
            with self.subTest(name):
                began = time.monotonic()
                self.guard(session, command)
                self.assertLess(time.monotonic() - began, 6)


class TypeTests(harness.Case):
    def test_one_resource_under_two_names_is_merged(self):
        first, second = self.host.client("a"), self.host.client("b")
        self.register(first, BROKER)
        other = {**BROKER, "type": "queue", "about": "queue servers"}
        refusal = second.refused("register", "Overlap", definition=other)
        self.assertEqual("broker", refusal["data"]["type"]["type"])
        self.register(second, other, distinctFrom={"broker": "thought to be something else"})
        self.denied(first, "mqctl stop a", "broker:a", "queue:a")

        first.call("unregister", type="queue", into="broker", reason="the same servers")

        held = first.call("claim", resources=[key("queue:a")])["claimId"]
        self.assertEqual("broker:a", self.host.claim_record(held)["resources"][0]["identity"])
        second.refused("claim", "Conflict", resources=[key("queue:a")])
        self.denied(second, "mqctl stop a", "broker:a", "work of a")
        first.call("start", instance="queue:a")
        self.assertEqual(["broker:a"], [item["key"] for item in self.host.state()["instances"]])
        self.assert_allowed(first, "mqctl up a")

    def test_a_type_in_use_keeps_its_parts_and_pool_but_takes_new_guard_words(self):
        owner, other = self.host.client("a"), self.host.client("b")
        generation = self.register(owner, BOX)["type"]["generation"]
        owner.call("claim", resources=[key("box:one")])
        change = {"expectedGeneration": generation, "reason": "purge changes a box too"}
        parts = {**BOX, "parts": [{"name": "host"}, {"name": "name"}],
                 "guard": ["labctl stop <host> <name>"], "starts": []}
        owner.refused("register", "Conflict", definition=parts, **change)
        owner.refused("register", "Conflict", definition={**BOX, "pool": "others"}, newPool=True, **change)
        self.assert_allowed(other, "labctl purge one")

        owner.call("register", definition={**BOX, "guard": ["labctl stop|delete|purge <name>"]}, **change)

        self.denied(other, "labctl purge one", "box:one")
        self.assert_allowed(owner, "labctl purge one")

    def test_registering_the_same_type_at_once_changes_it_once(self):
        sessions = [self.host.client(f"s{number}") for number in range(6)]
        pending = [session.start_call("register", definition=BOX, newPool=True) for session in sessions]
        results = [self.ran(item) for item in pending]
        self.assertEqual(1, sum(item["changed"] for item in results), results)
        self.assertEqual({1}, {item["type"]["generation"] for item in results})

    def test_a_leftover_host_file_is_ignored_with_a_warning(self):
        self.host.registry_file.write_text(json.dumps({
            "version": 2, "types": [{"type": "box"}], "resources": [{"key": "box:"}], "include": ["more/*.json"],
            "ignore": ["labctl"]}), encoding="utf-8")
        session = self.host.client("a")
        self.register(session, BOX)
        [warning] = self.host.inspect()["warnings"]
        for name in ("types", "resources", "include", "ignore"):
            self.assertIn(name, warning)

        self.assertIn("ignore", self.guard(session, "echo hello")["systemMessage"])
        self.denied(session, "labctl stop one", "box:one")


    def test_a_ledger_the_coordinator_refuses_denies_nothing(self):
        session = self.host.client("a")
        self.register(session, BOX)
        self.denied(session, "labctl stop one")
        file = self.host.root / "state.json"
        whole = file.read_text(encoding="utf-8")
        file.write_text(whole.replace("labctl boxes", "labctl b0xes"), encoding="utf-8")
        session.refused("inspect", "State")
        self.assertIn("integrity", self.guard(session, "labctl stop one")["systemMessage"])

    def test_an_alias_is_one_key_for_claims_notes_and_the_guard(self):
        first, second = self.host.client("a"), self.host.client("b")
        server = {"type": "server", "about": "servers", "parts": [{"name": "host"}],
                  "via": [{"command": "ssh <host>", "shell": True, "guard": ["labctl stop <_>"]}]}
        generation = self.register(first, server)["type"]["generation"]
        held = first.call("claim", resources=[key("server:10.0.0.2")])["claimId"]
        first.call("note", key="server:10.0.0.2", text="before the alias")
        named = {**server, "parts": [{"name": "host", "aliases": {"nas": ["10.0.0.2"]}}]}
        change = dict(definition=named, expectedGeneration=generation, reason="one server, two names")
        first.refused("register", "Conflict", **change)
        first.call("release", claimIds=[held])
        first.call("register", **change)
        notes = second.call("note", key="server:nas", text="after it")
        self.assertEqual(("server:nas", ["before the alias", "after it"]), (notes["key"], [n["text"] for n in notes["notes"]]))
        first.call("claim", resources=[key("server:10.0.0.2")])
        second.refused("claim", "Conflict", resources=[key("server:nas")])
        self.assertFalse(self.guard(first, "ssh nas 'labctl stop one'"))
        self.denied(second, "ssh 10.0.0.2 'labctl stop one'", "server:nas")

    def test_the_order_of_aliases_can_change_while_a_type_is_in_use(self):
        session = self.host.client("a")
        def box(*names):
            return {"type": "box", "about": "boxes", "parts": [{"name": "host", "aliases": {"nas": list(names)}}]}
        generation = self.register(session, box("a", "b"))["type"]["generation"]
        session.call("claim", resources=[key("box:a")])
        change = dict(expectedGeneration=generation, reason="tidier")
        session.refused("register", "Conflict", definition=box("a"), **change)
        self.assertTrue(session.call("register", definition=box("b", "a"), **change)["changed"])

    def test_a_merge_never_splits_one_instance_into_two_keys(self):
        session = self.host.client("a")
        self.register(session, {"type": "box", "about": "boxes", "parts": [{"name": "host", "aliases": {"nas": ["10.1"]}}]})
        server = {"type": "server", "about": "servers", "parts": [{"name": "host", "aliases": {"files": ["nas"]}}]}
        generation = self.register(session, server)["type"]["generation"]
        merge = dict(type="box", into="server", reason="the same machines")
        self.assertIn("'10.1' under 'files'", session.refused("unregister", "Conflict", **merge)["message"])
        self.register(session, {**server, "parts": [{"name": "host", "aliases": {"files": ["nas", "10.1"]}}]},
                      expectedGeneration=generation, reason="aliases of box")
        session.call("unregister", **merge)
        session.call("claim", resources=[key("box:10.1")])
        self.host.client("b").refused("claim", "Conflict", resources=[key("box:nas")])

    def test_a_refused_merge_says_which_alias_can_be_added(self):
        session = self.host.client("a")
        def named(name, aliases):
            return {"type": name, "about": name, "parts": [{"name": "host", "aliases": aliases}]}
        self.register(session, named("box", {"nas": ["10.1"]}))
        generation = self.register(session, named("srv", {"files": ["10.1"]}))["type"]["generation"]
        merge = dict(type="box", into="srv", reason="the same machines")
        self.assertIn("'nas' under 'files'", session.refused("unregister", "Conflict", **merge)["message"])
        self.register(session, named("srv", {"files": ["10.1"], "web": ["nas"]}), expectedGeneration=generation, reason="wrong")
        self.assertIn("'nas' and '10.1' are different", session.refused("unregister", "Conflict", **merge)["message"])
        self.register(session, named("srv", {"files": ["10.1", "nas"]}), expectedGeneration=generation + 1, reason="right")
        session.call("unregister", **merge)

    def test_merging_names_the_words_the_target_lacks(self):
        session = self.host.client("a")
        self.register(session, BROKER)
        self.register(session, {"type": "queue", "about": "queue servers", "guard": ["qadmin purge <name>"],
                                "tools": ["queue-mcp__purge name=<name>"],
                                "via": [{"command": "ssh <name>", "guard": ["qadmin drop"]}]})
        merged = session.call("unregister", type="queue", into="broker", reason="the same servers")
        self.assertEqual(["qadmin purge <name>", "queue-mcp__purge name=<name>", "ssh <name>: qadmin drop"], merged["dropped"])


class QueueTests(harness.Case):
    def setUp(self):
        super().setUp()
        self.register(self.host.client("setup"), BOX)

    def test_killed_waiter_does_not_block_the_next_one(self):
        holder, doomed, patient = self.host.client("a"), self.host.client("b"), self.host.client("c")
        held = holder.call("claim", resources=[key("box:app")])["claimId"]
        dead_wait = doomed.start_call("claim", resources=[key("box:app")], wait=WAIT)
        self.host.queued(1)
        next_wait = patient.start_call("claim", resources=[key("box:app")], wait=WAIT)
        self.host.queued(2)

        dead_wait.kill()
        holder.call("release", claimIds=[held])

        self.ran(next_wait)
        state = self.host.state()
        self.assertEqual([patient.session], [claim["owner"] for claim in state["claims"]])
        self.assertEqual([], state["requests"])

    def test_pool_of_one_queues_the_second_instance_until_the_policy_raises_it(self):
        first, second = self.host.client("a"), self.host.client("b")
        first.call("claim", resources=[key("box:one")])
        first.call("start", instance="box:one")
        second.call("claim", resources=[key("box:two")])
        second.refused("start", "Busy", instance="box:two")

        waiting = second.start_call("start", instance="box:two", wait=WAIT)
        self.host.queued(1)
        self.assertFalse(waiting.done())
        first.call("set-policy", pool="boxes", size=2, reason="room for both")

        self.ran(waiting)
        self.assertEqual({"box:one", "box:two"}, {item["key"] for item in self.host.state()["instances"]})
        pool = self.host.pool("boxes")
        self.assertEqual((2, 2, 0), (pool["size"], pool["used"], pool["free"]))
        self.assertIn("room for both", self.host.state()["messages"][-1]["text"])

    def test_unmanaged_instance_takes_a_place_is_flagged_and_is_adopted(self):
        session = self.host.client("a")
        session.call("claim", resources=[key("box:mine")])

        found = session.call("report", type="box", running=["box:stray"])
        self.assertEqual(["box:stray"], found["unmanaged"])
        self.assertEqual(1, self.host.pool("boxes")["used"])
        refusal = session.refused("start", "Capacity", instance="box:mine")
        self.assertEqual(["box:stray"], refusal["data"]["idle"])
        session.refused("adopt", "Invalid", instance="box:stray")

        adopted = session.call("adopt", instance="box:stray", unmanaged=True)

        self.assertEqual("managed", self.host.state()["instances"][0]["source"])
        claim = self.host.claim_record(adopted["claimId"])
        self.assertEqual((session.session, "held"), (claim["owner"], claim["state"]))


class DeadClientTests(harness.Case):
    def test_a_dead_registrar_leaves_its_type_and_an_adoptable_claim(self):
        doomed, bystander = self.host.client("a"), self.host.client("b")
        self.register(doomed, BOX)
        shared = doomed.call("claim", resources=[key("box:read", "shared")])["claimId"]
        abandoned = doomed.call("claim", resources=[key("box:app")])["claimId"]
        untouched = bystander.call("claim", resources=[key("box:other")])["claimId"]
        before = self.host.claim_record(untouched)

        doomed.kill()
        heir = self.host.client("c")

        self.assertIsNone(self.host.claim_record(shared))
        self.assertEqual("orphaned", self.host.claim_record(abandoned)["state"])
        self.assertEqual(["box"], [item["type"] for item in self.host.inspect()["types"]])
        self.assertEqual(before, self.host.claim_record(untouched))
        heir.refused("claim", "Orphaned", resources=[key("box:app")])
        heir.refused("adopt", "Conflict", claimId=untouched)
        command = "labctl stop app"
        calls = harness.printed_calls(self.denied(heir, command, "orphaned"))
        self.ran(heir.shell(calls["adopt"][0]))
        adopted = self.host.claim_record(abandoned)
        self.assertEqual((heir.session, "held"), (adopted["owner"], adopted["state"]))
        self.assert_allowed(heir, command)


class BuildTests(harness.Case):
    def test_slot_pool_made_by_run_refuses_a_second_run(self):
        first, second = self.host.client("a"), self.host.client("b")
        marker, gate = self.host.tmp / "marker.txt", self.host.tmp / "gate"
        run = {**self.script(), "pool": "heavy", "newPool": True}
        running = first.start_call("run", parameters={"marker": str(marker), "gate": str(gate)}, **run)
        self.marked(marker)

        second.refused("run", "Busy", parameters={"marker": str(marker)}, **run)
        gate.touch()

        self.assertEqual("applied", self.ran(running)["outcome"])
        pool = self.host.pool("heavy")
        self.assertEqual(("slot", 1, 0), (pool["kind"], pool["size"], pool["used"]))
        self.assertEqual(1, len(marker.read_text(encoding="utf-8").split()))

    def test_freeze_build_verify_thaw_in_a_shared_checkout(self):
        captain, member = self.host.client("a", "checkout"), self.host.client("b", "checkout")
        outsider = self.host.client("c", "elsewhere")
        self.register(captain, BOX)
        checkout = self.host.tmp / "checkout"
        checkout.mkdir()
        stack = captain.call("claim", resources=[key("box:app")])["claimId"]
        edits = member.call("claim", resources=[path(checkout / "src"), key("box:web")])["claimId"]
        command = "labctl stop web"
        self.assert_allowed(member, command)

        barrier = captain.call("cohort", expectedGeneration=0, candidate="abc",
                               cohort=[captain.session, member.session],
                               resources=[path(checkout), key("box:web")])
        step = {"generation": barrier["generation"], "candidate": "abc"}
        captain.call("ready", **step)
        captain.refused("freeze", "Barrier", **step)
        member.call("ready", **step)
        captain.call("freeze", **step)

        self.denied(member, command, "suspended")
        member.refused("release", "Busy", claimIds=[edits])
        outsider.refused("claim", "Conflict", resources=[path(checkout / "docs", "shared")])

        marker = self.host.tmp / "marker.txt"
        run = {**self.script(), "resources": [path(checkout), key("box:app")], "pool": "heavy", "newPool": True}
        applied = captain.call("run", parameters={"marker": str(marker)}, **run)
        self.assertEqual(("applied", 0), (applied["outcome"], applied["exitCode"]))
        self.assertIsNone(self.host.claim_record(applied["claimId"]))
        self.assertIn("built", self.host.state()["notes"]["box:app"][-1]["text"])

        partial = captain.call("run", parameters={"marker": str(marker), "outcome": "partial"}, **run)
        self.assertEqual("attention", self.host.claim_record(partial["claimId"])["state"])
        self.assertEqual(2, len(marker.read_text(encoding="utf-8").split()))
        captain.call("release", claimIds=[stack])
        captain.refused("start", "Owner", instance="box:app")
        printed = harness.printed_calls(self.denied(captain, "labctl up app", "--action claim"))
        stack = self.ran(captain.shell(filled(printed["claim"][0], purpose="repair")))["claimId"]
        self.ran(captain.shell(printed["start"][0]))
        self.assert_allowed(captain, "labctl up app")
        captain.call("stopped", instance="box:app")
        captain.call("release", claimIds=[stack])
        captain.refused("release", "Conflict", claimIds=[partial["claimId"]])
        captain.call("release", claimIds=[partial["claimId"]], resolved="checked the box and the checkout")
        self.assert_allowed(captain, command)
        self.denied(member, command)

        captain.call("thaw", **step)
        self.assert_allowed(member, command)
        member.call("release", claimIds=[edits])
        self.assertEqual([], self.host.state()["claims"])
        outsider.call("claim", resources=[path(checkout)])

    def test_killed_run_leaves_an_attention_claim(self):
        session, other = self.host.client("a"), self.host.client("b")
        self.register(session, BOX)
        marker = self.host.tmp / "marker.txt"
        running = session.start_call(
            "run", parameters={"marker": str(marker), "gate": str(self.host.tmp / "never")},
            resources=[key("box:app")], **self.script())
        pid = self.marked(marker)

        running.kill()
        other.refused("claim", "Conflict", resources=[key("box:app")])

        [claim] = self.host.state()["claims"]
        self.assertEqual(("run", "attention", session.session), (claim["kind"], claim["state"], claim["owner"]))
        self.assertIn("run interrupted", claim["note"])
        sys.path.insert(0, str(harness.SCRIPTS))
        import ledger_proc

        processes = ledger_proc.SystemProcesses()
        self.host.until(lambda: not processes.alive(pid, None), "the script to be killed with its runner", 10)


class HookTests(harness.Case):
    def test_lifecycle_command_needs_a_claim_and_then_a_start(self):
        session = self.host.client("a")
        self.register(session, BOX)
        command = "labctl up one"
        copilot = {"sessionId": session.client_session, "cwd": str(self.host.tmp), "toolName": "bash",
                   "toolArgs": json.dumps({"command": command})}

        self.denied(session, command, "box:one", "--action claim")
        self.assertEqual("deny", self.hook(session, copilot)["permissionDecision"])
        session.call("claim", resources=[key("box:one")])
        self.denied(session, command, "--action start")
        session.call("start", instance="box:one")

        self.assert_allowed(session, command)
        self.assertIsNone(self.hook(session, copilot))
        self.denied(self.host.client("b"), command, "work of a")

    def test_session_end_leaves_the_client_sessions_ledger_sessions(self):
        session, other = self.host.client("a"), self.host.client("b")
        self.register(session, BOX)
        second = session.call("join", purpose="second task", roomKey="other", clientSession=session.client_session)
        session.call("claim", resources=[key("box:app")])
        kept = other.call("claim", resources=[key("box:other")])["claimId"]

        self.assertIsNone(self.hook(session, {
            "session_id": session.client_session, "transcript_path": str(self.host.tmp / "t.jsonl"),
            "cwd": str(self.host.tmp), "hook_event_name": "SessionEnd", "reason": "exit"}, "session-end"))

        state = self.host.state()
        left = {item["id"]: bool(item["left"]) for item in state["sessions"]}
        self.assertEqual({session.session: True, second["sessionId"]: True, other.session: False}, left)
        self.assertEqual([kept], [claim["id"] for claim in state["claims"]])

    def test_hook_wrapper_finds_the_guard_in_both_layouts(self):
        shell = shutil.which("sh")
        git = shutil.which("git")
        if shell is None and git and os.name == "nt":
            candidate = pathlib.Path(git).parents[1] / "usr" / "bin" / "sh.exe"
            shell = str(candidate) if candidate.is_file() else None
        if shell is None:
            self.skipTest("sh is not available")
        session = self.host.client("a")
        self.register(session, BOX)
        plugin = self.host.tmp / "plugin"
        shutil.copytree(harness.SKILL / "hooks", plugin / "hooks")
        shutil.copytree(harness.SCRIPTS, plugin / "skills" / "resource-coordination" / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        # Git's sh needs its own folder for dirname and uname.
        env = {"PATH": str(pathlib.Path(shell).parent) + os.pathsep + os.environ.get("PATH", "")}
        payload = {"session_id": session.client_session, "transcript_path": str(self.host.tmp / "t.jsonl"),
                   "cwd": str(self.host.tmp), "tool_name": "Bash", "tool_input": {"command": "labctl up one"}}

        for layout in (harness.SKILL, plugin):
            with self.subTest(layout=layout.name):
                wrapper = (layout / "hooks" / "run-guard.sh").as_posix()
                done = session.spawn([shell, wrapper, "pre-tool"], env=env, stdin=json.dumps(payload)).result()
                self.assertEqual(0, done.rc, done.err)
                self.assertEqual("deny", done.json()["permissionDecision"])


if __name__ == "__main__":
    unittest.main()
