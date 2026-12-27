"""Tests for the schema 3 resource ledger engine and its CLI.

Most tests drive the in-process ``Ledger`` with a fake process table and clock.
Only a handful of tests start real processes: the CLI, the concurrent-claim and
registration races, run scripts and Windows liveness.
"""
import copy
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
CLI = SCRIPTS / "resource_room.py"

import ledger_keys  # noqa: E402
import ledger_proc  # noqa: E402
import ledger_registry  # noqa: E402
import resource_room as rr  # noqa: E402
import resource_room_operations as operations  # noqa: E402

REGISTRY = {
    "clients": [{"exe": "claude.exe", "cmdline": None}, {"exe": "node.exe", "cmdline": "copilot"}],
    "pools": {
        "local-stack": {"kind": "instance", "size": 1, "max": 3, "locked": False},
        "builds": {"kind": "slot", "size": 1, "max": None, "locked": False},
        "pinned": {"kind": "instance", "size": 1, "max": None, "locked": True},
    },
}


def definition(name, **fields):
    return {"type": name, "about": f"Test {name}", **fields}


# Registered by the first session that joins a test's ledger.
TYPES = [definition(name) for name in ("repo", "tool", "candidate", "squash", "stack", "a")] + [
    definition("k3d-cluster", pool="local-stack"),
    definition("broker", parts=[{"name": "host"}, {"name": "queue"}]),
]


def key(identity, mode="exclusive"):
    return {"kind": "key", "identity": identity, "mode": mode}


class FakeProcesses:
    def __init__(self):
        self.procs = {}
        self.elevated = False
        self.add(1, 0, "cmd.exe", 10)

    def add(self, pid, ppid, exe, started, cmdline=None):
        self.procs[pid] = {"ppid": ppid, "exe": exe, "started": started, "cmdline": cmdline, "alive": True}

    def kill(self, pid):
        self.procs[pid]["alive"] = False

    def table(self):
        return {pid: (item["ppid"], item["exe"]) for pid, item in self.procs.items() if item["alive"]}

    def started(self, pid):
        item = self.procs.get(pid)
        return item["started"] if item and item["alive"] else None

    def cmdline(self, pid):
        item = self.procs.get(pid)
        return item["cmdline"] if item else None

    def alive(self, pid, started):
        item = self.procs.get(pid)
        return bool(item and item["alive"] and (started is None or item["started"] == started))

    def is_elevated(self):
        return self.elevated


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Agent:
    """One agent session: its own client process, CLI process and Ledger bound to them."""

    def __init__(self, world, name, exes, cmdlines, real_time):
        self.world, self.name, self.hook = world, name, None
        world.next_pid += 10
        base, parent = world.next_pid, 1
        self.pids = []
        for index, exe in enumerate(exes + ["python.exe"]):
            pid = base + index
            world.procs.add(pid, parent, exe, 1000 + pid, (cmdlines or {}).get(exe))
            self.pids.append(pid)
            parent = pid
        self.client_pid, self.cli_pid = self.pids[0], self.pids[-1]
        options = {"processes": world.procs, "boot": lambda: world.boot, "caller": {"pid": self.cli_pid}}
        if not real_time:
            options.update(clock=world.clock, sleep=self.sleep)
        self.ledger = rr.Ledger(world.root, world.registry, **options)
        self.sid = self.rid = None

    def die(self):
        for pid in self.pids:
            self.world.procs.kill(pid)

    def sleep(self, seconds):
        self.world.clock.now += seconds
        if self.hook:
            self.hook()

    def call(self, action, request=None, **fields):
        body = dict(request or {}, **fields)
        if self.sid and action not in ("join",) and "sessionId" not in body:
            body["sessionId"] = self.sid
        return self.ledger.call(action, body)

    def join(self, **fields):
        data = self.call("join", {"purpose": self.name, "roomKey": "shared-room", **fields})
        self.sid, self.rid = data["sessionId"], data["roomId"]
        if not self.world.seeded:
            self.world.seeded = True
            for item in TYPES:
                self.register(item)
        return data

    def register(self, raw, **fields):
        return self.call("register", definition=raw, **fields)

    def claim(self, *keys, mode="exclusive", **fields):
        resources = [key(item, mode) if isinstance(item, str) else item for item in keys]
        return self.call("claim", roomId=self.rid, resources=resources, **fields)

    def release(self, claim):
        return self.call("release", claimIds=[claim["claimId"]])

    def report(self, *running, kind="k3d-cluster"):
        return self.call("report", type=kind, running=list(running))

    def start(self, instance, **fields):
        return self.call("start", roomId=self.rid, instance=instance, **fields)

    def run(self, script, resources=None, **fields):
        path, sha = script
        return self.call("run", roomId=self.rid, scriptPath=str(path), sha256=sha, parameters=fields.pop("parameters", {}),
                         resources=resources or [], **fields)


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ledger-test-")
        self.addCleanup(self.temp.cleanup)
        self.tmp = pathlib.Path(self.temp.name)
        self.root = self.tmp / "ledger"
        self.procs = FakeProcesses()
        self.clock = Clock()
        self.boot = "boot-1"
        self.next_pid = 100
        self.registry = copy.deepcopy(REGISTRY)
        self.seeded = False
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID", "RESOURCE_LEDGER_CLIENT_PID",
                     "RESOURCE_LEDGER_ROOT"):
            os.environ.pop(name, None)

    # -- fakes and helpers

    def agent(self, name="agent", exes=("claude.exe", "pwsh.exe"), cmdlines=None, join=True, real_time=False):
        item = Agent(self, name, list(exes), cmdlines, real_time)
        if join:
            item.join()
        return item

    @property
    def world(self):
        return self

    def state(self):
        for attempt in range(100):
            try:
                return json.loads((self.root / "state.json").read_text(encoding="utf-8"))["data"]
            except PermissionError:  # the engine is replacing the snapshot right now
                time.sleep(0.01)
        self.fail("state.json stayed locked.")

    def fails(self, code, function, *args, **kwargs):
        with self.assertRaises(rr.RoomError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return caught.exception

    def claim_state(self, claim_id):
        return next(item for item in self.state()["claims"] if item["id"] == claim_id)

    def script(self, body):
        path = self.tmp / f"script-{len(list(self.tmp.glob('script-*.py')))}.py"
        path.write_text("import json, sys\nparams = json.load(sys.stdin)\n" + body, encoding="utf-8")
        return path, hashlib.sha256(path.read_bytes()).hexdigest().upper()

    def in_thread(self, function):
        box = {}

        def target():
            try:
                box["value"] = function()
            except BaseException as error:
                box["error"] = error

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread, box

    def wait_for(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("Condition not reached in time.")


# ---------------------------------------------------------------------- keys, conflicts, paths

class ConflictTests(LedgerCase):
    def test_hierarchical_keys_and_type_roots(self):
        first, second = self.agent("first"), self.agent("second")
        held = first.claim("k3d-cluster:Dev")
        self.fails("Conflict", second.claim, "k3d-cluster:dev")
        self.fails("Conflict", second.claim, "k3d-cluster:")
        second.claim("k3d-cluster:other")
        second.claim("broker:one")
        first.release(held)
        root = second.claim("k3d-cluster:", mode="shared")
        self.assertTrue(root["claimId"])

    def test_shared_claims_coexist_and_block_exclusive(self):
        first, second = self.agent("first"), self.agent("second")
        first.claim("repo:main", mode="shared")
        second.claim("repo:main", mode="shared")
        self.fails("Conflict", self.agent("third").claim, "repo:main")

    def test_own_claims_never_block_the_owner(self):
        first = self.agent("first")
        first.claim("repo:main", mode="shared")
        first.claim("repo:main")

    def test_equal_identity_never_conflicts_across_kinds(self):
        first, second = self.agent("first"), self.agent("second")
        path = str(self.tmp / "cross-kind")
        first.claim("tool:cross-kind")
        second.claim({"kind": "path", "identity": path, "mode": "exclusive"})

    def test_path_claims_conflict_with_descendants(self):
        first, second = self.agent("first"), self.agent("second")
        parent = self.tmp / "workspace"
        child = parent / "src"
        held = first.claim({"kind": "path", "identity": str(parent), "mode": "exclusive"})
        self.fails("Conflict", second.claim, {"kind": "path", "identity": str(child), "mode": "exclusive"})
        second.claim({"kind": "path", "identity": str(self.tmp / "sibling"), "mode": "exclusive"})
        first.release(held)
        second.claim({"kind": "path", "identity": str(child), "mode": "exclusive"})

    def test_a_linked_folder_and_its_target_are_one_path(self):
        first, second = self.agent("first"), self.agent("second")
        real, link = self.tmp / "real", self.tmp / "link"
        real.mkdir()
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
        else:
            link.symlink_to(real)
        self.addCleanup(link.rmdir if os.name == "nt" else link.unlink)
        first.claim({"kind": "path", "identity": str(link / "src"), "mode": "exclusive"})
        spellings = ["{}", "\\\\?\\{}", "//?/{}", "\\\\.\\{}"] if os.name == "nt" else ["{}", "/{}", "//{}"]
        for spelling in spellings:
            self.fails("Conflict", second.claim, {"kind": "path", "identity": spelling.format(real), "mode": "exclusive"})

    @unittest.skipUnless(os.name == "nt", "Windows spellings")
    def test_ambiguous_windows_paths_are_refused(self):
        drive, rest = str(self.tmp)[0], str(self.tmp)[3:]
        first = self.agent("first")
        for path in (rf"{self.tmp}\new.", rf"{self.tmp}\new \src", rf"{self.tmp}\*", rf"{self.tmp}\new::$DATA",
                     rf"\\localhost\{drive}$\{rest}", rf"\\?\UNC\localhost\{drive}$\{rest}",
                     rf"\\?\GLOBALROOT\Device\HarddiskVolume1\{rest}", r"\\?\Volume{0}\x"):
            self.fails("Path", first.claim, {"kind": "path", "identity": path, "mode": "exclusive"})

    def test_paths_cannot_overlap_the_ledger_root(self):
        first = self.agent("first")
        self.fails("Path", first.claim, {"kind": "path", "identity": str(self.root), "mode": "exclusive"})

    def test_invalid_keys_are_rejected(self):
        first = self.agent("first")
        self.fails("Invalid", first.claim, "no-type-prefix")
        self.fails("Invalid", first.claim, "repo:a//b")

    def test_tampered_snapshot_is_rejected(self):
        first = self.agent("first")
        path = self.root / "state.json"
        envelope = json.loads(path.read_text(encoding="utf-8"))
        envelope["data"]["revision"] += 1
        path.write_text(json.dumps(envelope, separators=(",", ":")), encoding="utf-8")
        self.fails("State", first.call, "inspect")

    def rewrite(self, change):
        path = self.root / "state.json"
        data = json.loads(path.read_text(encoding="utf-8"))["data"]
        change(data)
        path.write_text(json.dumps({"schema": 3, "sha256": rr.digest(rr.compact_json(data)),
                                    "data": data}), encoding="utf-8")

    def test_a_ledger_that_cannot_work_is_refused_before_it_is_used(self):
        first = self.agent("first")
        first.claim("repo:a")
        good = (self.root / "state.json").read_text(encoding="utf-8")
        for code, change in (
                ("State", lambda data: data["claims"].append({"id": "x"})),
                ("State", lambda data: data["rooms"].append({"id": "x"})),
                ("State", lambda data: data["requests"].append({"id": "x"})),
                ("State", lambda data: data["sessions"].append("x")),
                ("State", lambda data: data["claims"][0]["resources"].append({"kind": "key"})),
                ("State", lambda data: data["rooms"][0].update(barrier={"resources": []})),
                ("State", lambda data: data.update(pools=[])),
                ("State", lambda data: data.update(root="ELSEWHERE")),
                ("Host", lambda data: data.update(host="another"))):
            (self.root / "state.json").write_text(good, encoding="utf-8")
            self.rewrite(change)
            for action in ("inspect", "leave"):
                self.fails(code, first.call, action)
            with self.assertRaises(rr.RoomError):  # the guard asks this before it denies
                rr.Ledger(self.root).verify()

    def test_the_guard_learns_of_a_ledger_no_write_can_use(self):
        first, _ = self.agent("first"), self.agent("second")
        first.ledger.verify()
        self.rewrite(lambda data: data["sessions"][1].update(client={}))
        self.fails("State", first.ledger.verify)

    def test_only_whole_folder_names_overlap(self):
        first, second = self.agent("first"), self.agent("second")
        first.claim({"kind": "path", "identity": str(self.tmp / "repo"), "mode": "exclusive"})
        second.claim({"kind": "path", "identity": str(self.tmp / "repo2"), "mode": "exclusive"})
        self.fails("Path", second.claim, {"kind": "path", "identity": "repo", "mode": "exclusive"})

    def test_schema_two_root_is_refused_naming_the_new_root(self):
        self.root.mkdir()
        (self.root / "state.json").write_text('{"schema":2,"sha256":"x","data":{}}', encoding="utf-8")
        error = self.fails("Schema", self.agent("first", join=False).call, "inspect")
        self.assertIn(".resource-ledger", str(error))

    def test_removed_actions_are_unknown(self):
        first = self.agent("first")
        for action in ("register-adapter", "register-target", "supersede-target", "rebind-adapter", "request",
                       "prepare", "activate", "release-use", "release-turn", "cancel", "park", "recover",
                       "wait-claim"):
            with self.subTest(action=action):
                error = self.fails("Invalid", first.call, action)
                self.assertIn("Unknown action", str(error))


# ---------------------------------------------------------------------- sessions, rooms, barriers

class SessionTests(LedgerCase):
    def test_keyed_join_and_inspect_is_read_only(self):
        first = self.agent("first", join=False)
        third = first.call("join", {"purpose": "keyed", "name": "canonical", "roomKey": "Cafe\u0301"})
        fourth = self.agent("fourth", join=False).call(
            "join", {"purpose": "same", "name": "ignored", "roomKey": "Caf\u00e9"})
        self.assertEqual(third["roomId"], fourth["roomId"])
        self.assertEqual(third["roomKey"], "CAF\u00c9")
        before = self.state()["revision"]
        view = first.call("inspect")
        self.assertEqual(view["state"]["schema"], 3)
        self.assertFalse(view["bootChanged"])
        self.assertEqual(self.state()["revision"], before)
        self.assertEqual({item["name"] for item in view["pools"]}, {"local-stack", "builds", "pinned"})
        self.assertEqual(view["warnings"], [])

    def test_client_session_is_recorded_or_taken_from_the_harness(self):
        first = self.agent("first", join=False)
        first.join()
        self.assertIsNone(self.state()["sessions"][0]["clientSession"])
        os.environ["CLAUDE_CODE_SESSION_ID"] = "claude-1"
        second = self.agent("second")
        third = self.agent("third", join=False)
        third.join(clientSession="explicit-1")
        sessions = {item["id"]: item for item in self.state()["sessions"]}
        self.assertEqual(sessions[second.sid]["clientSession"], "claude-1")
        self.assertEqual(sessions[third.sid]["clientSession"], "explicit-1")
        self.fails("Invalid", self.agent("fourth", join=False).join, clientSession=" ")

    def test_records_messages_and_readiness(self):
        first, second = self.agent("first"), self.agent("second")
        record = first.call("record", roomId=first.rid, key="candidate", value={"revision": 1})
        self.assertEqual(record["value"], {"revision": 1})
        self.fails("Conflict", first.call, "record", roomId=first.rid, key="CANDIDATE", value={"revision": 2})
        message = second.call("message", roomId=first.rid, text="ready", data={"source": "test"})
        self.assertEqual(message["data"], {"source": "test"})
        host = second.call("message", roomId=None, text="to the host")
        self.assertIsNone(host["roomId"])
        barrier = first.call("cohort", roomId=first.rid, expectedGeneration=0, candidate="v1",
                             cohort=[first.sid, second.sid], resources=[key("candidate:records")])
        readiness = {"roomId": first.rid, "generation": barrier["generation"], "candidate": "v1"}
        second.call("ready", readiness)
        second.call("unready", readiness)
        self.assertEqual(self.state()["rooms"][0]["barrier"]["ready"], [])
        second.call("ready", readiness)
        self.agent("late").claim("candidate:records")
        self.assertTrue(self.state()["rooms"][0]["barrier"]["dirty"])
        self.assertEqual(self.state()["rooms"][0]["barrier"]["ready"], [])
        second.call("leave")
        departed = next(item for item in self.state()["sessions"] if item["id"] == second.sid)
        self.assertTrue(departed["left"])
        self.assertNotIn(second.sid, self.state()["rooms"][0]["members"])

    def test_freeze_suspends_participant_claims_until_thaw(self):
        first, second = self.agent("first"), self.agent("second")
        mine = second.claim("repo:main", mode="shared")
        barrier = first.call("cohort", roomId=first.rid, expectedGeneration=0, candidate="c",
                             cohort=[first.sid, second.sid], resources=[key("repo:main")])
        readiness = {"roomId": first.rid, "generation": barrier["generation"], "candidate": "c"}
        first.call("ready", readiness)
        second.call("ready", readiness)
        first.call("freeze", readiness)
        self.assertIsNotNone(self.claim_state(mine["claimId"])["suspendedBy"])
        self.fails("Busy", second.call, "release", claimIds=[mine["claimId"]])
        self.fails("Conflict", self.agent("third").claim, "repo:main", mode="shared")
        freeze = next(item for item in self.state()["claims"] if item["kind"] == "freeze")
        self.fails("Barrier", first.call, "release", claimIds=[freeze["id"]])
        first.call("thaw", readiness)
        self.assertIsNone(self.claim_state(mine["claimId"])["suspendedBy"])
        self.assertFalse([item for item in self.state()["claims"] if item["kind"] == "freeze"])

    def test_leave_releases_held_and_orphans_attention(self):
        first, second = self.agent("first"), self.agent("second")
        held = first.claim("repo:held")
        partial = first.run(self.script(
            "print('RESOURCE_LEDGER_OUTCOME ' + json.dumps({'outcome': 'partial', 'note': 'half done'}))\n"),
            resources=[key("repo:half")])
        self.assertEqual(self.claim_state(partial["claimId"])["state"], "attention")
        self.fails("Conflict", first.call, "release", claimIds=[partial["claimId"]])
        first.call("leave")
        self.assertEqual(self.claim_state(partial["claimId"])["state"], "orphaned")
        self.assertFalse([item for item in self.state()["claims"] if item["id"] == held["claimId"]])
        self.assertEqual(first.call("leave"), {"sessionId": first.sid, "left": True})
        self.assertEqual(second.call("adopt", roomId=second.rid, claimId=partial["claimId"])["claimId"],
                         partial["claimId"])

    def test_notes_keep_the_last_twenty(self):
        first = self.agent("first")
        for index in range(25):
            first.call("note", key="k3d-cluster:Dev", text=f"n{index}")
        notes = self.state()["notes"]["k3d-cluster:dev"]
        self.assertEqual(len(notes), 20)
        self.assertEqual(notes[-1]["text"], "n24")
        self.assertEqual(notes[0]["text"], "n5")


# ---------------------------------------------------------------------- liveness and the client walk

class ClientTests(LedgerCase):
    def test_nearest_listed_ancestor_is_the_client(self):
        outer = self.agent("outer", exes=("claude.exe", "claude.exe", "pwsh.exe"), join=False)
        data = outer.join()
        self.assertEqual(data["client"]["exe"], "claude.exe")
        self.assertEqual(data["client"]["pid"], outer.pids[1])

    def test_unmatched_chain_falls_back_to_nearest_non_shell_ancestor(self):
        agent = self.agent("a", exes=("Code.exe", "pwsh.exe", "cmd.exe"), join=False)
        self.assertEqual(agent.join()["client"]["exe"], "Code.exe")

    def test_all_shell_chain_gives_an_unknown_client(self):
        agent = self.agent("a", exes=("pwsh.exe", "cmd.exe"), join=False)
        self.assertIsNone(agent.join()["client"])

    def test_cmdline_pattern_is_used_only_where_available(self):
        match = self.agent("a", exes=("node.exe", "pwsh.exe"), cmdlines={"node.exe": "node copilot-cli.js"}, join=False)
        self.assertEqual(match.join()["client"]["exe"], "node.exe")
        other = self.agent("b", exes=("claude.exe", "node.exe"), cmdlines={"node.exe": "node server.js"}, join=False)
        self.assertEqual(other.join()["client"]["exe"], "claude.exe")
        unknown = self.agent("c", exes=("claude.exe",), join=False)
        self.assertEqual(unknown.join()["client"]["exe"], "claude.exe")
        unreadable = self.agent("d", exes=("claude.exe", "node.exe", "pwsh.exe"), join=False)
        self.assertEqual(unreadable.join()["client"]["exe"], "claude.exe", "an unread command line matches no pattern")

    def test_ancestor_created_after_its_child_stops_the_walk(self):
        agent = self.agent("a", exes=("claude.exe", "pwsh.exe"), join=False)
        self.procs.procs[agent.pids[1]]["started"] = self.procs.procs[agent.cli_pid]["started"] + 5
        self.assertIsNone(agent.join()["client"])

    def test_override_through_environment_and_request(self):
        agent = self.agent("a", exes=("pwsh.exe",), join=False)
        self.assertIsNone(agent.join()["client"])
        self.procs.add(900, 1, "Custom.exe", 5000)
        os.environ["RESOURCE_LEDGER_CLIENT_PID"] = "900"
        self.assertEqual(self.agent("b", join=False).join()["client"],
                         {"pid": 900, "started": 5000, "exe": "Custom.exe"})
        os.environ["RESOURCE_LEDGER_CLIENT_PID"] = "1"
        self.assertEqual(self.agent("c", join=False).join(client=900)["client"]["pid"], 900)
        self.fails("Invalid", self.agent("d", join=False).join, client=424242)

    def test_join_from_an_elevated_process_is_refused(self):
        self.procs.elevated = True
        self.fails("Host", self.agent("a", join=False).join)

    def test_pid_reuse_reads_as_dead(self):
        first, second = self.agent("first"), self.agent("second")
        held = first.claim("repo:main")
        first.die()
        self.procs.add(first.client_pid, 1, "claude.exe", 99_999)
        view = second.call("inspect")
        self.assertFalse(view["alive"][first.sid])
        second.call("note", key="repo:main", text="sweep")
        self.assertEqual(self.claim_state(held["claimId"])["state"], "orphaned")

    def test_unknown_client_is_alive_until_the_boot_changes(self):
        first = self.agent("first", exes=("pwsh.exe",))
        second = self.agent("second")
        shared = first.claim("repo:shared", mode="shared")
        held = first.claim("repo:held")
        second.call("note", key="repo:x", text="sweep")
        self.assertEqual(self.claim_state(held["claimId"])["state"], "held")
        self.boot = "boot-2"
        view = second.call("inspect")
        self.assertTrue(view["bootChanged"])
        self.assertFalse(view["alive"][first.sid])
        self.agent("third")
        self.assertEqual(self.claim_state(held["claimId"])["state"], "orphaned")
        self.assertFalse([item for item in self.state()["claims"] if item["id"] == shared["claimId"]])
        self.assertEqual(self.state()["boot"], "boot-2")
        self.assertTrue(self.state()["sessions"][0]["left"])

    def test_boot_change_ends_every_session(self):
        first, second = self.agent("first"), self.agent("second")
        held = first.claim("repo:main")
        self.boot = "boot-2"
        third = self.agent("third")
        self.assertEqual(self.claim_state(held["claimId"])["state"], "orphaned")
        self.fails("Owner", second.call, "note", key="repo:main", text="gone")
        self.assertTrue(third.claim("repo:other"))


class SweepTests(LedgerCase):
    def test_dead_session_releases_shared_orphans_exclusive_and_spares_the_living(self):
        dead, live, other = self.agent("dead"), self.agent("live"), self.agent("other")
        shared = dead.claim("repo:shared", mode="shared")
        held = dead.claim("repo:held")
        mine = live.claim("repo:live")
        dead.die()
        other.call("note", key="repo:x", text="sweep")
        state = self.state()
        self.assertFalse([item for item in state["claims"] if item["id"] == shared["claimId"]])
        self.assertEqual(self.claim_state(held["claimId"])["state"], "orphaned")
        self.assertEqual(self.claim_state(mine["claimId"])["state"], "held")
        self.assertTrue(next(item for item in state["sessions"] if item["id"] == dead.sid)["left"])

    def test_orphaned_claim_in_the_way_fails_fast_even_when_waiting(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        dead.die()
        error = self.fails("Orphaned", other.claim, "repo:held", wait={"timeoutMs": 5000})
        self.assertEqual(error.data["claimId"], held["claimId"])
        self.assertEqual(self.state()["requests"], [])

    def test_dead_waiter_request_is_dropped(self):
        holder, waiter, other = self.agent("holder"), self.agent("waiter"), self.agent("other")
        holder.claim("repo:main")

        def hook():
            waiter.hook = None
            self.procs.kill(waiter.cli_pid)
            other.call("note", key="repo:x", text="sweep")
            self.assertEqual(self.state()["requests"], [])

        waiter.hook = hook
        self.fails("Cancelled", waiter.claim, "repo:main", wait={"timeoutMs": 5000, "pollMs": 50})

    def test_dead_runner_leaves_the_run_claim_needing_attention(self):
        runner, other = self.agent("runner"), self.agent("other")
        with runner.ledger.txn() as state:
            claim = runner.ledger.new_claim(
                state, runner.sid, runner.rid, "run",
                [key("repo:a"), key("repo:b", "shared")], runner={"pid": 999, "started": 5})
        other.call("note", key="repo:x", text="sweep")
        swept = self.claim_state(claim["id"])
        self.assertEqual((swept["state"], swept["note"]), ("attention", "run interrupted"))
        self.assertEqual([item["identity"] for item in swept["resources"]], ["repo:a"])
        self.fails("Conflict", other.claim, "repo:a")

    def test_dead_cohort_member_dirties_the_barrier(self):
        first, second = self.agent("first"), self.agent("second")
        barrier = first.call("cohort", roomId=first.rid, expectedGeneration=0, candidate="c",
                             cohort=[first.sid, second.sid], resources=[key("repo:main")])
        first.call("ready", roomId=first.rid, generation=barrier["generation"], candidate="c")
        second.die()
        first.call("note", key="repo:x", text="sweep")
        stored = self.state()["rooms"][0]["barrier"]
        self.assertTrue(stored["dirty"])
        self.assertEqual(stored["cohort"], [first.sid])

    def test_dead_freeze_owner_leaves_an_orphaned_freeze_claim(self):
        first, second = self.agent("first"), self.agent("second")
        barrier = first.call("cohort", roomId=first.rid, expectedGeneration=0, candidate="c",
                             cohort=[first.sid], resources=[key("repo:main")])
        readiness = {"roomId": first.rid, "generation": barrier["generation"], "candidate": "c"}
        first.call("ready", readiness)
        first.call("freeze", readiness)
        first.die()
        second.call("note", key="repo:x", text="sweep")
        freeze = next(item for item in self.state()["claims"] if item["kind"] == "freeze")
        self.assertEqual(freeze["state"], "orphaned")
        second.call("adopt", roomId=second.rid, claimId=freeze["id"])
        self.assertEqual(self.state()["rooms"][0]["barrier"]["owner"], second.sid)

    def test_surviving_descendants_keep_the_claim_busy_and_unadoptable(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        shared = dead.claim("repo:shared", mode="shared")
        self.procs.add(700, dead.client_pid, "dotnet.exe", 1000 + dead.client_pid + 50)
        self.procs.add(701, dead.client_pid, "conhost.exe", 1000 + dead.client_pid + 51)
        dead.die()
        self.fails("Busy", other.call, "adopt", roomId=other.rid, claimId=held["claimId"])
        stored = self.claim_state(held["claimId"])
        self.assertEqual((stored["state"], stored["busy"]), ("orphaned", True))
        self.assertTrue(self.claim_state(shared["claimId"])["busy"])
        self.procs.kill(700)
        other.call("note", key="repo:x", text="sweep")
        self.assertFalse(self.claim_state(held["claimId"])["busy"])
        self.assertFalse([item for item in self.state()["claims"] if item["id"] == shared["claimId"]])
        self.assertEqual(other.call("adopt", roomId=other.rid, claimId=held["claimId"])["claimId"], held["claimId"])

    def test_helper_processes_do_not_count_as_descendants(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        for pid, exe in ((710, "VBCSCompiler.exe"), (711, "MSBuild.exe"), (712, "conhost.exe")):
            self.procs.add(pid, dead.client_pid, exe, 1000 + dead.client_pid + 60)
        dead.die()
        other.call("note", key="repo:x", text="sweep")
        self.assertFalse(self.claim_state(held["claimId"])["busy"])

    def test_adopting_a_claim_with_a_live_holder_is_refused(self):
        holder, other = self.agent("holder"), self.agent("other")
        held = holder.claim("repo:held")
        self.fails("Conflict", other.call, "adopt", roomId=other.rid, claimId=held["claimId"])
        self.fails("Invalid", other.call, "adopt", roomId=other.rid, claimId="no-such-claim")

    def test_adopting_an_orphaned_claim_passes_it_to_the_caller(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        dead.die()
        other.call("adopt", roomId=other.rid, claimId=held["claimId"])
        adopted = self.claim_state(held["claimId"])
        self.assertEqual((adopted["owner"], adopted["state"]), (other.sid, "held"))
        other.release(held)


# ---------------------------------------------------------------------- waiting and FIFO

class WaitingTests(LedgerCase):
    def test_wait_is_granted_once_the_holder_releases(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        held = holder.claim("repo:main")
        polls = []

        def hook():
            polls.append(len(self.state()["requests"]))
            if len(polls) == 2:
                holder.release(held)

        waiter.hook = hook
        result = waiter.claim("repo:main", wait={"timeoutMs": 5000, "pollMs": 50})
        self.assertTrue(result["claimId"])
        self.assertEqual(polls, [1, 1])
        self.assertEqual(self.state()["requests"], [])

    def test_timeout_leaves_no_request(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        holder.claim("repo:main")
        self.fails("Timeout", waiter.claim, "repo:main", wait={"timeoutMs": 300, "pollMs": 50})
        self.assertEqual(self.state()["requests"], [])
        self.assertGreaterEqual(self.clock.now - 1_800_000_000.0, 0.29)

    def test_claim_behind_a_queued_request_is_busy_and_order_is_fifo(self):
        holder, first, second = self.agent("holder"), self.agent("first"), self.agent("second")
        held = holder.claim("repo:main")

        def hook():
            first.hook = None
            holder.release(held)
            self.fails("Busy", second.claim, "repo:main")

        first.hook = hook
        granted = first.claim("repo:main", wait={"timeoutMs": 5000, "pollMs": 50})
        self.fails("Conflict", second.claim, "repo:main")
        first.release(granted)
        second.claim("repo:main")

    def test_two_waiters_are_served_in_arrival_order(self):
        holder, first, second = (self.agent(n, real_time=True) for n in ("holder", "first", "second"))
        held = holder.claim("repo:main")
        wait = {"timeoutMs": 20000, "pollMs": 50}
        _, one = self.in_thread(lambda: first.claim("repo:main", wait=wait))
        self.wait_for(lambda: len(self.state()["requests"]) == 1)
        _, two = self.in_thread(lambda: second.claim("repo:main", wait=wait))
        self.wait_for(lambda: len(self.state()["requests"]) == 2)
        holder.release(held)
        self.wait_for(lambda: "value" in one)
        self.assertNotIn("value", two)
        self.assertEqual([item["owner"] for item in self.state()["requests"]], [second.sid])
        first.release(one["value"])
        self.wait_for(lambda: "value" in two)
        self.assertEqual(self.state()["requests"], [])

    def test_a_queued_request_can_be_cancelled_by_its_owner(self):
        holder, waiter = self.agent("holder", real_time=True), self.agent("waiter", real_time=True)
        holder.claim("repo:main")
        _, box = self.in_thread(lambda: waiter.claim("repo:main", wait={"timeoutMs": 20000, "pollMs": 50}))
        self.wait_for(lambda: len(self.state()["requests"]) == 1)
        request_id = self.state()["requests"][0]["id"]
        self.fails("Owner", holder.call, "release", requestIds=[request_id])
        waiter.call("release", requestIds=[request_id])
        self.wait_for(lambda: "error" in box)
        self.assertEqual(box["error"].code, "Cancelled")

    def test_waiting_while_holding_exclusive_claims_is_refused(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        holder.claim("repo:main")
        waiter.claim("repo:mine")
        self.fails("Conflict", waiter.claim, "repo:main", wait={"timeoutMs": 500})
        self.assertEqual(self.state()["requests"], [])

    def test_a_second_shared_holder_cannot_also_wait_to_upgrade(self):
        first, second = self.agent("first"), self.agent("second")
        first.claim("repo:main", mode="shared")
        mine = second.claim("repo:main", mode="shared")

        def hook():
            first.hook = None
            self.fails("Conflict", second.claim, "repo:main", wait={"timeoutMs": 5000, "pollMs": 50})
            second.release(mine)

        first.hook = hook
        self.assertTrue(first.claim("repo:main", wait={"timeoutMs": 5000, "pollMs": 50})["claimId"])

    def test_wait_options_are_validated(self):
        agent = self.agent("a")
        self.fails("Invalid", agent.claim, "repo:x", wait={"pollMs": 1})
        self.fails("Invalid", agent.claim, "repo:x", wait={"timeoutMs": -1})


# ---------------------------------------------------------------------- pools and instances

class PoolTests(LedgerCase):
    def start_cluster(self, agent, name, *, keep_claim=True):
        held = agent.claim(f"k3d-cluster:{name}")
        agent.start(f"k3d-cluster:{name}")
        if not keep_claim:
            agent.release(held)
        return held

    def pool(self, view, name="local-stack"):
        return next(item for item in view["pools"] if item["name"] == name)

    def test_start_needs_an_exclusive_claim_covering_the_instance(self):
        agent = self.agent("a")
        self.fails("Owner", agent.start, "k3d-cluster:dev")
        agent.claim("k3d-cluster:dev", mode="shared")
        self.fails("Owner", agent.start, "k3d-cluster:dev")
        agent.claim("k3d-cluster:")
        started = agent.start("k3d-cluster:dev")
        self.assertEqual(started["instance"]["source"], "managed")
        self.assertEqual(self.pool(agent.call("inspect")), {
            "name": "local-stack", "kind": "instance", "size": 1, "max": 3, "locked": False,
            "used": 1, "free": 0, "over": 0})

    def test_start_validates_the_instance_key(self):
        agent = self.agent("a")
        agent.claim("k3d-cluster:")
        self.fails("Unregistered", agent.start, "unknown-type:dev")
        self.fails("Invalid", agent.start, "k3d-cluster:")
        self.fails("Invalid", agent.start, "broker:onlyhost")

    def test_full_pool_with_an_idle_instance_fails_with_capacity(self):
        first, second = self.agent("first"), self.agent("second")
        self.start_cluster(first, "a", keep_claim=False)
        second.claim("k3d-cluster:b")
        error = self.fails("Capacity", second.start, "k3d-cluster:b")
        self.assertEqual(error.data["idle"], ["k3d-cluster:a"])
        self.assertEqual(error.exit_code, 6)

    def test_full_pool_of_claimed_instances_is_busy_and_start_wait_is_granted_by_stopped(self):
        first, second = self.agent("first"), self.agent("second")
        self.start_cluster(first, "a")
        second.claim("k3d-cluster:b")
        self.fails("Busy", second.start, "k3d-cluster:b")

        def hook():
            second.hook = None
            self.assertEqual(len(self.state()["requests"]), 1)
            first.call("stopped", instance="k3d-cluster:a")

        second.hook = hook
        second.start("k3d-cluster:b", wait={"timeoutMs": 5000, "pollMs": 50})
        self.assertEqual([item["key"] for item in self.state()["instances"]], ["k3d-cluster:b"])
        self.assertEqual(self.state()["requests"], [])

    def test_start_wait_is_granted_by_a_policy_change(self):
        first, second, third = self.agent("first"), self.agent("second"), self.agent("third")
        self.start_cluster(first, "a")
        second.claim("k3d-cluster:b")

        def hook():
            second.hook = None
            third.call("set-policy", pool="local-stack", size=2, reason="more headroom for a parallel branch")

        second.hook = hook
        second.start("k3d-cluster:b", wait={"timeoutMs": 5000, "pollMs": 50})
        self.assertEqual(len(self.state()["instances"]), 2)

    def test_stopped_needs_the_only_claim_covering_the_instance_exclusively(self):
        first, second = self.agent("first"), self.agent("second")
        self.fails("Owner", first.call, "stopped", instance="k3d-cluster:a")
        self.start_cluster(first, "a")
        self.fails("Owner", second.call, "stopped", instance="k3d-cluster:a")
        first.claim("k3d-cluster:", mode="shared")
        self.assertTrue(first.call("stopped", instance="k3d-cluster:a")["wasRecorded"],
                        "the caller's own second claim is no obstacle")

    def test_stopped_removes_the_instance(self):
        first = self.agent("first")
        self.start_cluster(first, "a")
        self.assertTrue(first.call("stopped", instance="k3d-cluster:a")["wasRecorded"])
        self.assertEqual(self.state()["instances"], [])

    def test_set_policy_rules_and_host_message(self):
        first = self.agent("first")
        self.fails("Locked", first.call, "set-policy", pool="pinned", size=2, reason="because")
        error = self.fails("Locked", first.call, "set-policy", pool="local-stack", size=4, reason="because")
        self.assertIn("capped", str(error))
        self.fails("Invalid", first.call, "set-policy", pool="local-stack", size=0, reason="because")
        self.fails("UnknownPool", first.call, "set-policy", pool="nope", size=2, reason="because")
        info = first.call("set-policy", pool="local-stack", size=3, reason="three stacks fit this host")
        self.assertEqual((info["size"], info["free"]), (3, 3))
        recorded = self.state()["pools"]["local-stack"]
        self.assertEqual((recorded["size"], recorded["by"], recorded["generation"]), (3, first.sid, 1))
        host = [item for item in self.state()["messages"] if item["roomId"] is None]
        self.assertIn("three stacks fit this host", host[0]["text"])

    def test_a_pool_held_by_a_dead_session_fails_at_once_naming_its_claim(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = self.start_cluster(dead, "a")
        dead.die()
        other.claim("k3d-cluster:b")
        before = self.clock.now
        error = self.fails("Orphaned", other.start, "k3d-cluster:b", wait={"timeoutMs": 60_000})
        self.assertEqual(error.data["claimId"], held["claimId"])
        self.assertEqual((self.clock.now, self.state()["requests"]), (before, []))

    def test_shrinking_never_evicts(self):
        first = self.agent("first")
        first.call("set-policy", pool="local-stack", size=2, reason="two for now")
        self.start_cluster(first, "a")
        self.start_cluster(first, "b")
        first.call("set-policy", pool="local-stack", size=1, reason="back to one")
        view = first.call("inspect")
        self.assertEqual((self.pool(view)["used"], self.pool(view)["over"]), (2, 1))
        self.assertEqual(len(self.state()["instances"]), 2)

    def test_unmanaged_instances_count_against_the_pool(self):
        agent = self.agent("a")
        self.assertEqual(agent.report("k3d-cluster:Stray")["unmanaged"], ["k3d-cluster:stray"])
        self.assertEqual(self.pool(agent.call("inspect"))["used"], 1)
        agent.claim("k3d-cluster:new")
        error = self.fails("Capacity", agent.start, "k3d-cluster:new")
        self.assertEqual(error.data["idle"], ["k3d-cluster:stray"])

    def test_starting_an_unmanaged_instance_converts_it_without_a_second_place(self):
        agent = self.agent("a")
        agent.report("k3d-cluster:x")
        agent.claim("k3d-cluster:x")
        self.assertTrue(agent.start("k3d-cluster:x")["converted"])
        self.assertEqual([(item["source"], item["startedBy"]) for item in self.state()["instances"]],
                         [("managed", agent.sid)])
        self.assertEqual(self.pool(agent.call("inspect"))["used"], 1)

    def test_the_host_file_locks_or_caps_a_size_the_ledger_recorded(self):
        agent = self.agent("a")
        agent.call("set-policy", pool="local-stack", size=3, reason="three")
        for host, size in (({"max": 2}, 2), ({"locked": True, "size": None}, 3), ({"locked": True, "size": 1}, 1),
                           ({"size": 5}, 3)):
            agent.ledger.registry["pools"]["local-stack"] = {"kind": "instance", **host}
            self.assertEqual(self.pool(agent.call("inspect"))["size"], size, host)


# ---------------------------------------------------------------------- reports and adoption

class ReportTests(LedgerCase):
    def started(self):
        agent = self.agent("a")
        held = agent.claim("k3d-cluster:a")
        agent.start("k3d-cluster:a")
        return agent, held

    def test_an_instance_is_cleared_by_two_misses_a_minute_apart_and_never_under_a_live_claim(self):
        agent, held = self.started()
        self.clock.now += 100
        self.assertEqual(agent.report()["absent"], ["k3d-cluster:a"])
        self.clock.now += 100
        self.assertEqual(agent.report(), {"unmanaged": [], "absent": ["k3d-cluster:a"], "cleared": []})
        agent.release(held)
        self.assertEqual(agent.report()["cleared"], ["k3d-cluster:a"])
        self.assertEqual(self.state()["instances"], [])

    def test_a_single_miss_a_fresh_start_or_a_sighting_does_not_clear(self):
        agent, held = self.started()
        agent.release(held)
        for seconds in (5, 30):
            self.clock.now += seconds
            self.assertEqual(agent.report()["cleared"], [])
        self.clock.now += 61
        self.assertEqual(agent.report("k3d-cluster:a"), {"unmanaged": [], "absent": [], "cleared": []})
        self.assertIsNone(self.state()["instances"][0]["absentSince"])
        self.assertEqual(agent.report()["cleared"], [])

    def test_an_old_report_does_not_bring_back_a_stopped_instance(self):
        agent, _ = self.started()
        agent.call("stopped", instance="k3d-cluster:a")
        self.clock.now += 59
        self.assertEqual(agent.report("k3d-cluster:a")["unmanaged"], [])
        self.clock.now += 2
        self.assertEqual(agent.report("k3d-cluster:a")["unmanaged"], ["k3d-cluster:a"])

    def test_running_keys_are_validated(self):
        agent = self.agent("a")
        for bad in ("repo:x", "k3d-cluster:"):
            self.fails("Invalid", agent.call, "report", type="k3d-cluster", running=[bad])
        self.fails("Invalid", agent.call, "report", type="k3d-cluster", running="k3d-cluster:a")
        self.fails("Unregistered", agent.call, "report", type="nope", running=[])

    def test_adopting_an_instance_takes_the_claim(self):
        first, held = self.started()
        second = self.agent("second")
        self.fails("Conflict", second.call, "adopt", roomId=second.rid, instance="k3d-cluster:a")
        first.release(held)
        result = second.call("adopt", roomId=second.rid, instance="k3d-cluster:a")
        self.assertEqual(result["instance"]["startedBy"], second.sid)
        self.fails("Invalid", second.call, "adopt", roomId=second.rid, instance="k3d-cluster:gone")

    def test_adopting_an_unmanaged_instance_needs_the_flag_and_makes_it_managed(self):
        agent, other = self.agent("a"), self.agent("other")
        agent.report("k3d-cluster:x")
        self.fails("Invalid", agent.call, "adopt", roomId=agent.rid, instance="k3d-cluster:x")
        result = agent.call("adopt", roomId=agent.rid, instance="k3d-cluster:x", unmanaged=True)
        self.assertEqual(result["instance"]["source"], "managed")
        self.assertEqual(self.claim_state(result["claimId"])["owner"], agent.sid)
        self.fails("Conflict", other.call, "adopt", roomId=other.rid, instance="k3d-cluster:x", unmanaged=True)

    def test_adopting_an_instance_behind_an_orphaned_claim_points_at_the_claim(self):
        dead, held = self.started()
        other = self.agent("other")
        dead.die()
        error = self.fails("Orphaned", other.call, "adopt", roomId=other.rid, instance="k3d-cluster:a")
        self.assertEqual(error.data["claimId"], held["claimId"])


# ---------------------------------------------------------------------- registered types

class TypeTests(LedgerCase):
    def stored(self, name):
        return self.state()["types"][name]

    def test_register_is_idempotent_and_a_change_needs_the_generation_and_a_reason(self):
        agent = self.agent("a")
        raw = definition("queue", listing="broker list", guard=["broker purge <name>"])
        self.assertTrue(agent.register(raw)["changed"])
        again = agent.register(raw)
        self.assertEqual((again["changed"], again["type"]["generation"], again["type"]["listing"]),
                         (False, 1, "broker list"))
        changed = dict(raw, about="Broker queues")
        error = self.fails("Registered", agent.register, changed)
        self.assertEqual((error.exit_code, error.data["type"]["about"]), (3, "Test queue"))
        self.fails("Generation", agent.register, changed, expectedGeneration=7, reason="clearer")
        self.fails("Invalid", agent.register, changed, expectedGeneration=1)
        self.assertEqual(agent.register(changed, expectedGeneration=1, reason="clearer")["type"]["generation"], 2)
        self.assertIn("Type queue changed by session 'a': clearer", [m["text"] for m in self.state()["messages"]])
        self.fails("Generation", agent.register, definition("new"), expectedGeneration=1)
        self.fails("Invalid", agent.register, {"type": "new"})

    def test_unregistered_keys_name_what_is_registered(self):
        agent = self.agent("a")
        for attempt in (lambda: agent.claim("nope:x"), lambda: agent.call("note", key="nope:x", text="n"),
                        lambda: agent.call("stopped", instance="nope:x")):
            error = self.fails("Unregistered", attempt)
            self.assertEqual((error.exit_code, error.data["types"]["repo"]), (2, "Test repo"))
            self.assertIn("k3d-cluster", str(error))

    def test_shared_words_need_a_reason_why_they_differ(self):
        agent = self.agent("a")
        agent.register(definition("one", guard=["mytool stop <name>"]))
        second = definition("two", guard=["mytool stop|drop <name>"])
        error = self.fails("Overlap", agent.register, second)
        self.assertEqual((error.exit_code, error.data["type"]["type"]), (3, "one"))
        self.assertIn("mytool stop <name>", str(error))
        self.assertIn("mytool stop|drop <name>", str(error))
        for bad in ({"missing": "why"}, {"one": " "}, {"two": "why"}):
            self.fails("Invalid", agent.register, second, distinctFrom=bad)
        agent.register(second, distinctFrom={"one": "another cluster"})
        agent.register(dict(second, about="Two"), expectedGeneration=1, reason="reword")
        self.assertEqual(self.stored("two")["distinctFrom"], {"one": "another cluster"})
        # The reason on either record is enough.
        agent.register(definition("one", guard=["mytool stop|drop <name>"]), expectedGeneration=1, reason="wider")
        agent.call("unregister", type="one", reason="gone")
        self.assertEqual(self.stored("two")["distinctFrom"], {})

    def test_guard_words_change_while_another_session_holds_the_type(self):
        first, second = self.agent("first"), self.agent("second")
        raw = definition("box", guard=["mytool stop <name>"])
        first.register(raw)
        first.claim("box:a")
        result = second.register(definition("box", about="Boxes"), expectedGeneration=1, reason="rule was too broad")
        self.assertEqual(result["type"]["guard"], [])

    def assert_in_use(self, agent):
        for raw in (definition("k3d-cluster", pool="local-stack", parts=[{"name": "cluster"}]),
                    definition("k3d-cluster")):
            error = self.fails("Conflict", agent.register, raw, expectedGeneration=1, reason="r")
            self.assertEqual(error.data["type"]["type"], "k3d-cluster")
        self.fails("Conflict", agent.call, "unregister", type="k3d-cluster", reason="r")
        self.fails("Conflict", agent.call, "unregister", type="k3d-cluster", reason="r", into="repo")

    def test_parts_pool_and_removal_are_refused_while_a_claim_or_instance_has_a_key(self):
        agent = self.agent("a")
        held = agent.claim("k3d-cluster:a", mode="shared")
        self.assert_in_use(agent)
        agent.release(held)
        held = agent.claim("k3d-cluster:a")
        agent.start("k3d-cluster:a")
        agent.release(held)
        self.assert_in_use(agent)

    def test_a_queued_request_or_a_barrier_is_use_too(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        holder.claim("k3d-cluster:a")
        holder.start("k3d-cluster:a")
        waiter.claim("k3d-cluster:b")

        def only_the_queued_start():
            waiter.hook = None
            with holder.ledger.txn() as state:
                kept = state["claims"], state["instances"]
                state["claims"], state["instances"] = [], []
            self.assert_in_use(holder)
            with holder.ledger.txn() as state:
                state["claims"], state["instances"] = kept

        waiter.hook = only_the_queued_start
        self.fails("Timeout", waiter.start, "k3d-cluster:b", wait={"timeoutMs": 100, "pollMs": 50})

        third = self.agent("third")

        def only_the_queued_claim():
            third.hook = None
            with holder.ledger.txn() as state:
                state["claims"], state["instances"] = [], []
            self.assert_in_use(holder)

        third.hook = only_the_queued_claim
        third.claim("k3d-cluster:a", wait={"timeoutMs": 5000, "pollMs": 50})

        with holder.ledger.txn() as state:
            state["claims"] = []
        holder.call("cohort", roomId=holder.rid, expectedGeneration=0, candidate="c", cohort=[holder.sid],
                    resources=[key("k3d-cluster:z")])
        self.assert_in_use(holder)

    def test_one_bad_stored_definition_is_skipped_and_can_be_replaced(self):
        agent = self.agent("a")
        for name in ("repo", "tool"):
            with agent.ledger.txn() as state:
                state["types"][name] = {"definition": {"type": name}}
        view = agent.call("inspect")
        self.assertEqual(len(view["warnings"]), 2)
        self.assertNotIn("repo", [item["type"] for item in view["types"]])
        agent.claim("a:x")
        self.fails("Unregistered", agent.claim, "repo:x")
        self.assertTrue(agent.register(definition("repo"))["changed"])
        agent.claim("repo:x")
        agent.call("unregister", type="tool", reason="broken")
        self.assertEqual(agent.call("inspect")["warnings"], [])

    def test_a_definition_this_version_cannot_read_is_replaced_only_on_purpose(self):
        agent = self.agent("a")
        generation = agent.register(definition("server"))["type"]["generation"]
        with agent.ledger.txn() as state:
            state["types"]["server"]["definition"]["later"] = True
        error = self.fails("Registered", agent.register, definition("server"))
        self.assertIn(f"expectedGeneration {generation} and a reason", str(error))
        self.fails("Invalid", agent.register, definition("server"), expectedGeneration=generation)
        changed = agent.register(definition("server"), expectedGeneration=generation, reason="agreed")
        self.assertEqual(changed["type"]["generation"], generation + 1)

    def test_a_recent_stop_is_remembered_under_the_key_an_alias_gives(self):
        agent = self.agent("a")
        generation = agent.register(definition("box", pool="local-stack"))["type"]["generation"]
        held = agent.claim("box:old")["claimId"]
        agent.start("box:old")
        agent.call("stopped", instance="box:old")
        agent.call("release", claimIds=[held])
        agent.register(definition("box", pool="local-stack", parts=[{"name": "name", "aliases": {"new": ["old"]}}]),
                       expectedGeneration=generation, reason="two names")
        self.assertEqual(agent.report("box:old", kind="box")["unmanaged"], [])

    def test_replacing_a_bad_definition_keeps_the_shape_of_keys_in_use(self):
        agent = self.agent("a")
        agent.claim("broker:h/q")
        with agent.ledger.txn() as state:
            state["types"]["broker"] = {"definition": {"type": "broker"}}
        self.fails("Conflict", agent.register, definition("broker"))
        agent.register(definition("broker", parts=[{"name": "host"}, {"name": "queue"}]))

    def test_registering_again_restores_a_pool_the_host_file_no_longer_has(self):
        agent = self.agent("a")
        raw = definition("vm", pool="machines")
        agent.register(raw, newPool=True)
        with agent.ledger.txn() as state:
            del state["pools"]["machines"]
        agent.claim("vm:a")
        self.fails("UnknownPool", agent.start, "vm:a")
        self.assertTrue(agent.register(raw, newPool=True)["changed"])
        agent.start("vm:a")

    def test_a_shared_type_is_used_by_many_and_changed_by_one(self):
        first, second, third = self.agent("first"), self.agent("second"), self.agent("third")
        raw = definition("gateway")
        first.register(raw)
        users = [agent.claim("gateway:main", mode="shared") for agent in (first, second)]
        first.register(dict(raw, shared=True), expectedGeneration=1, reason="always on")
        self.fails("Invalid", first.register, dict(raw, shared=True, pool="local-stack"), expectedGeneration=2, reason="x")
        pooled = definition("vm", pool="local-stack")
        first.register(pooled)
        self.fails("Invalid", first.register, dict(pooled, shared=True), expectedGeneration=1, reason="x")
        first.release(users[0])
        self.fails("Conflict", third.claim, "gateway:main")
        second.release(users[1])
        third.claim("gateway:main")

    def test_a_reason_for_an_overlap_can_be_added_later(self):
        agent = self.agent("a")
        one = definition("one", guard=["onectl stop <name>"])
        agent.register(one)
        agent.register(definition("two"))
        self.assertTrue(agent.register(one, distinctFrom={"two": "another tool"})["changed"])
        self.assertFalse(agent.register(one, distinctFrom={"two": "another tool"})["changed"])
        agent.register(definition("two", guard=["onectl stop <name>"]), expectedGeneration=1, reason="same words")
        self.fails("Invalid", agent.register, one, distinctFrom={"two": "x" * 501})

    def test_a_slash_or_folder_typed_plainly_names_the_key_to_use(self):
        agent = self.agent("a")
        agent.register(definition("app", parts=[{"name": "dir", "kind": "path"}]))
        other = self.agent("b")
        other.claim("repo:org%2Fapp")
        for attempt in (lambda: agent.claim("repo:org/app"), lambda: agent.claim("repo:org/app", mode="shared"),
                        lambda: agent.claim("repo:org/app", wait={"timeoutMs": 1000}),
                        lambda: agent.start("repo:org/app"),
                        lambda: agent.report("repo:org/app", kind="repo")):
            self.assertIn("repo:org%2Fapp", str(self.fails("Invalid", attempt)))
        self.assertEqual(self.state()["requests"], [])
        folder = "/c/Repos/App" if os.name == "nt" else "/srv/App"
        right = ledger_keys.render(definition("app", parts=[{"name": "dir", "kind": "path"}]), {"dir": folder})
        self.assertIn(repr(right), str(self.fails("Invalid", agent.claim, "app:" + folder)))
        agent.claim(right)

    def test_types_outlive_the_session_that_registered_them(self):
        first = self.agent("first")
        first.register(definition("mine"))
        first.call("leave")
        second = self.agent("second")
        second.register(definition("theirs"))
        second.die()
        self.clock.now += 8 * 86400
        self.boot = "boot-2"
        third = self.agent("third")
        names = [item["type"] for item in third.call("inspect")["types"]]
        self.assertLessEqual({"mine", "theirs", "repo"}, set(names))
        self.assertEqual(names, sorted(names))
        third.claim("mine:x", "theirs:x")

    def test_into_keeps_the_old_name_working(self):
        agent = self.agent("a")
        for name in ("oldest", "old"):
            agent.register(definition(name, pool="local-stack"))
        agent.call("note", key="old:x", text="kept")
        agent.call("unregister", type="oldest", reason="same thing", into="old")
        self.fails("Invalid", agent.call, "unregister", type="old", reason="r", into="broker")
        self.fails("Invalid", agent.call, "unregister", type="old", reason="r", into="oldest")
        result = agent.call("unregister", type="old", reason="same thing", into="k3d-cluster")
        self.assertEqual(result, {"removed": "old", "into": "k3d-cluster", "dropped": []})
        self.assertEqual(self.state()["aliases"], {"old": "k3d-cluster", "oldest": "k3d-cluster"})
        self.assertEqual(self.state()["notes"]["k3d-cluster:x"][0]["text"], "kept")
        held = agent.claim("Oldest:x")
        self.assertEqual(held["claim"]["resources"][0]["identity"], "k3d-cluster:x")
        self.assertEqual(agent.start("old:x")["instance"]["key"], "k3d-cluster:x")
        self.assertEqual(agent.report("old:x", kind="oldest"), {"unmanaged": [], "absent": [], "cleared": []})
        self.assertTrue(agent.call("stopped", instance="old:x")["wasRecorded"])
        error = self.fails("Registered", agent.register, definition("old"))
        self.assertEqual(error.data["type"]["aliases"], ["old", "oldest"])
        agent.call("unregister", type="old", reason="unused")
        self.assertEqual(self.state()["aliases"], {"oldest": "k3d-cluster"})
        agent.release(held)
        agent.call("unregister", type="k3d-cluster", reason="unused")
        self.assertEqual(self.state()["aliases"], {})

    def test_a_waiter_on_an_alias_queues_the_real_key(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        holder.register(definition("old"))
        holder.call("unregister", type="old", reason="same thing", into="repo")
        held = holder.claim("repo:x")

        def hook():
            waiter.hook = None
            self.assertEqual(self.state()["requests"][0]["resources"][0]["identity"], "repo:x")
            holder.release(held)

        waiter.hook = hook
        self.assertTrue(waiter.claim("old:x", wait={"timeoutMs": 5000, "pollMs": 50})["claimId"])

    def test_new_pools_of_both_kinds_need_no_host_file(self):
        self.registry = None
        agent = self.agent("a", join=False)
        self.seeded = True
        agent.join()
        error = self.fails("UnknownPool", agent.register, definition("vm", pool="vms"))
        self.assertEqual((error.exit_code, error.data["pools"]), (2, []))
        agent.register(definition("vm", pool="VMs"), newPool=True)
        script = self.script("print('hi')\n")
        self.assertEqual(self.fails("UnknownPool", agent.run, script, pool="jobs").data["pools"], ["vms"])
        self.assertEqual(agent.run(script, pool="jobs", newPool=True)["outcome"], "applied")
        pools = {item["name"]: (item["kind"], item["size"]) for item in agent.call("inspect")["pools"]}
        self.assertEqual(pools, {"vms": ("instance", 1), "jobs": ("slot", 1)})
        self.assertEqual(agent.call("set-policy", pool="jobs", size=2, reason="two")["kind"], "slot")
        self.fails("Invalid", agent.run, script, pool="vms")
        self.fails("Invalid", agent.register, definition("job", pool="jobs"))

        self.registry = {"pools": {"jobs": {"kind": None, "size": None, "max": 1, "locked": False}}}
        capped = self.agent("b").ledger.call("inspect", {})["pools"][0]
        self.assertEqual((capped["name"], capped["kind"], capped["size"]), ("jobs", "slot", 1))


class ReleasedStateTests(LedgerCase):
    """tests/support/released_state.json was written by version 0.5.0, which had no types in the ledger: session a
    holds and started sandbox:demo and owes a repair on repo:main; session b waits for sandbox:demo."""

    def setUp(self):
        super().setUp()
        self.seeded = True
        host_file = self.tmp / "resource-coordination.json"  # as version 0.5.0 left it
        host_file.write_text(json.dumps({
            "version": 2, "clients": REGISTRY["clients"], "include": ["skills/*/resources.json"], "interactive": False,
            "listingTtlSeconds": 60, "pools": [{"name": "stacks", "size": 1}],
            "types": [{"type": "sandbox", "parts": [{"name": "name"}], "pool": "stacks"}],
            "resources": [{"key": "sandbox:", "rules": []}]}), encoding="utf-8")
        self.registry = ledger_registry.load(host_file)
        self.a, self.b, self.c = (self.agent(name, join=False) for name in "abc")
        self.released = json.loads((SCRIPTS.parent / "tests/support/released_state.json").read_text(encoding="utf-8"))
        state = dict(self.released, root=rr.path_identity(self.a.ledger.root), host=self.a.ledger.host)
        for agent, record in zip((self.a, self.b), state["sessions"]):
            agent.sid, agent.rid = record["id"], state["rooms"][0]["id"]
        data = rr.compact_json(state)
        (self.root / "state.json").write_text(
            '{"schema":3,"sha256":"%s","data":%s}' % (rr.digest(data), data), encoding="utf-8")
        self.held, self.owed = ({"claimId": item["id"]} for item in state["claims"])

    def test_registering_a_type_in_use_adopts_what_is_there(self):
        self.c.join()
        self.fails("Unregistered", self.c.claim, "sandbox:demo")
        self.assertTrue(self.c.register(definition("sandbox", pool="stacks"))["changed"])
        view = self.c.call("inspect")
        [pool] = view["pools"]
        self.assertEqual((pool["kind"], pool["size"], pool["used"]), ("instance", 2, 1))
        self.assertEqual(len(view["state"]["requests"]), 1)
        self.fails("Conflict", self.c.claim, "sandbox:demo")
        self.a.release(self.held)
        self.fails("Busy", self.c.claim, "sandbox:demo")
        self.b.claim("sandbox:demo", wait={"timeoutMs": 0})

    def test_a_first_registration_must_fit_the_keys_in_use(self):
        self.c.join()
        with self.c.ledger.txn() as state:
            self.c.ledger.new_claim(state, self.a.sid, self.a.rid, "claim", [key("image:org/app")])
        error = self.fails("Conflict", self.c.register, definition("image"))
        self.assertIn("image:org/app", str(error))
        self.c.register(definition("image", parts=[{"name": "org"}, {"name": "name"}]))

    def test_work_on_an_unregistered_type_can_be_finished(self):
        self.assertTrue(self.a.call("stopped", instance="sandbox:demo")["wasRecorded"])
        self.a.release(self.held)
        self.a.call("release", claimIds=[self.owed["claimId"]], resolved="repaired")
        self.b.call("release", requestIds=[self.released["requests"][0]["id"]])
        state = self.state()
        self.assertEqual((state["claims"], state["requests"], state["instances"]), ([], [], []))
        self.assertEqual(state["pools"]["stacks"]["size"], 2)

    def test_the_released_version_finds_every_field_it_requires(self):
        self.root = self.tmp / "fresh"
        self.seeded = True
        self.agent("new")
        self.assertLessEqual(set(self.released), set(self.state()))


class FolderKeyTests(LedgerCase):
    def test_a_misspelled_folder_key_is_refused_everywhere(self):
        fleet = definition("fleet", parts=[{"name": "folder", "kind": "path"}])
        agent = self.agent("a")
        agent.register(fleet)
        good = ledger_keys.render(fleet, {"folder": str(self.tmp / "App")})
        agent.claim(good)
        for bad in ("fleet:relative/app", "fleet:relative"):
            self.fails("Invalid", agent.claim, bad)
            self.fails("Invalid", agent.call, "start", roomId=agent.rid, instance=bad)
            self.fails("Invalid", agent.run, self.script("pass\n"), resources=[key(bad)])
        agent.call("start", roomId=agent.rid, instance=good)


class RunTests(LedgerCase):
    OUTCOME = "print('RESOURCE_LEDGER_OUTCOME ' + json.dumps({'outcome': %r, 'note': %r}))\n"

    def outcome_script(self, outcome, note="done"):
        return self.script(self.OUTCOME % (outcome, note))

    def test_applied_releases_the_claim_and_writes_the_note(self):
        agent = self.agent("a")
        result = agent.run(self.outcome_script("applied", "rebuilt"), resources=[key("repo:main")])
        self.assertEqual((result["outcome"], result["note"], result["exitCode"]), ("applied", "rebuilt", 0))
        self.assertEqual(self.state()["claims"], [])
        self.assertEqual(self.state()["notes"]["repo:main"][0]["text"], "run applied: rebuilt")
        self.assertIn("RESOURCE_LEDGER_OUTCOME", result["stdoutTail"])

    def test_no_effect_releases_the_claim(self):
        agent = self.agent("a")
        result = agent.run(self.outcome_script("no-effect"), resources=[key("repo:main")])
        self.assertEqual(result["outcome"], "no-effect")
        self.assertEqual(self.state()["claims"], [])

    def test_partial_keeps_exclusive_resources_in_attention(self):
        agent, other = self.agent("a"), self.agent("other")
        result = agent.run(self.outcome_script("partial", "half"),
                           resources=[key("repo:main"), key("repo:ref", "shared")])
        self.assertEqual(result["outcome"], "partial")
        stored = self.claim_state(result["claimId"])
        self.assertEqual((stored["state"], stored["note"], stored["kind"]), ("attention", "half", "run"))
        self.assertEqual([item["identity"] for item in stored["resources"]], ["repo:main"])
        self.fails("Conflict", other.claim, "repo:main")
        other.claim("repo:ref", mode="shared")

    def test_exit_code_decides_without_an_outcome_line(self):
        agent = self.agent("a")
        self.assertEqual(agent.run(self.script("print('hi')\n"), resources=[key("repo:a")])["outcome"], "applied")
        failed = agent.run(self.script("print('oops'); sys.stderr.write('bad'); sys.exit(3)\n"),
                           resources=[key("repo:b")])
        self.assertEqual((failed["outcome"], failed["exitCode"]), ("partial", 3))
        self.assertIn("bad", failed["stderrTail"])

    def test_a_script_that_changed_since_it_was_approved_is_refused(self):
        agent = self.agent("a")
        path, sha = self.outcome_script("applied")
        path.write_text(path.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
        self.fails("Invalid", agent.run, (path, sha), resources=[key("repo:main")])
        self.assertEqual(self.state()["claims"], [])

    def test_the_run_claim_and_slot_place_exist_only_while_it_runs(self):
        agent = self.agent("a")
        script = self.script(
            "data = json.load(open(params['state'], encoding='utf-8'))['data']\n"
            "print(json.dumps([[c['kind'], c['state'], c['pool'], c['runner']['pid']] for c in data['claims']]))\n"
            "print('RESOURCE_LEDGER_OUTCOME {\"outcome\": \"applied\", \"note\": \"\"}')\n")
        result = agent.run(script, resources=[key("repo:main")], pool="builds",
                           parameters={"state": str(self.root / "state.json")})
        self.assertEqual(json.loads(result["stdoutTail"].splitlines()[0]), [["run", "held", "builds", agent.cli_pid]])
        self.assertEqual(self.state()["claims"], [])
        view = agent.call("inspect")
        self.assertEqual(next(item for item in view["pools"] if item["name"] == "builds")["used"], 0)

    def test_the_outcome_survives_a_busy_state_lock(self):
        for attempts, recorded in ((60, True), (2, False)):
            with self.subTest(recorded=recorded):
                agent = self.agent("a")
                locks, pauses = [], []
                real = ledger_proc.run_process

                def run_then_lock(*args, **kwargs):
                    result = real(*args, **kwargs)
                    locks.append(rr.lock_file(self.root / "state.lock"))
                    locks[-1].__enter__()
                    return result

                def pause(seconds):
                    pauses.append(seconds)
                    if recorded and len(pauses) == 3:
                        locks.pop().__exit__(None, None, None)

                agent.ledger.sleep = pause
                with mock.patch.object(ledger_proc, "run_process", run_then_lock), \
                        mock.patch.object(rr, "LOCK_WAIT_MS", 20), \
                        mock.patch.object(operations, "RECORD_ATTEMPTS", attempts):
                    result = agent.run(self.outcome_script("applied"), resources=[key(f"repo:{attempts}")])
                for lock in locks:
                    lock.__exit__(None, None, None)
                self.assertEqual((result["outcome"], result["recorded"]), ("applied", recorded))

    def test_the_outcome_survives_a_ledger_that_cannot_be_written(self):
        agent = self.agent("a")
        full = mock.patch.object(os, "fsync", side_effect=OSError(28, "No space left on device"))
        real = ledger_proc.run_process

        def run_then_fill_the_disk(*args, **kwargs):
            result = real(*args, **kwargs)
            full.start()
            self.addCleanup(full.stop)
            return result

        with mock.patch.object(ledger_proc, "run_process", run_then_fill_the_disk):
            result = agent.run(self.outcome_script("applied"), resources=[key("repo:main")])
        self.assertEqual((result["outcome"], result["recorded"]), ("applied", False))
        self.assertIn("No space left", result["recordError"])

    def test_slot_pool_has_one_place(self):
        agent = self.agent("a")
        with agent.ledger.txn() as state:
            agent.ledger.new_claim(state, agent.sid, agent.rid, "run", [], runner={"pid": agent.cli_pid}, pool="builds")
        self.fails("Busy", agent.run, self.outcome_script("applied"), resources=[], pool="builds")
        self.fails("Invalid", agent.run, self.outcome_script("applied"), resources=[], pool="local-stack")

    def test_a_partial_slot_run_frees_its_place(self):
        agent = self.agent("a")
        result = agent.run(self.outcome_script("partial"), resources=[key("repo:main")], pool="builds")
        self.assertIsNone(self.claim_state(result["claimId"])["pool"])
        agent.run(self.outcome_script("applied"), resources=[key("repo:other")], pool="builds")

    def test_run_inside_its_own_claim_and_freeze(self):
        first, second = self.agent("first"), self.agent("second")
        mine = first.claim("repo:main")
        covered = first.run(self.outcome_script("partial"), resources=[key("repo:main"), key("repo:extra")])
        self.assertEqual([item["identity"] for item in self.claim_state(covered["claimId"])["resources"]],
                         ["repo:main", "repo:extra"])
        self.assertEqual(self.claim_state(mine["claimId"])["state"], "held")
        first.release(mine)
        self.fails("Conflict", second.claim, "repo:main")
        self.fails("Conflict", first.call, "release", claimIds=[covered["claimId"]])
        self.fails("Invalid", first.call, "release", claimIds=[covered["claimId"]], resolved=" ")
        first.call("release", claimIds=[covered["claimId"]], resolved="rebuilt from clean")
        self.assertEqual(self.state()["notes"]["repo:main"][-1]["text"], "resolved: rebuilt from clean")
        second.release(second.claim("repo:main"))

        barrier = first.call("cohort", roomId=first.rid, expectedGeneration=0, candidate="c",
                             cohort=[first.sid, second.sid], resources=[key("squash:branch")])
        readiness = {"roomId": first.rid, "generation": barrier["generation"], "candidate": "c"}
        first.call("ready", readiness)
        second.call("ready", readiness)
        first.call("freeze", readiness)
        self.fails("Conflict", second.claim, "squash:branch")
        result = first.run(self.outcome_script("applied"), resources=[key("squash:branch")])
        self.assertEqual(result["outcome"], "applied")
        self.assertFalse([item for item in self.state()["claims"] if item["kind"] == "run"])
        self.assertTrue([item for item in self.state()["claims"] if item["kind"] == "freeze"])

    def test_a_failed_run_affects_only_its_own_keys(self):
        first, second = self.agent("first"), self.agent("second")
        mine = first.claim("repo:mine")
        theirs = second.claim("repo:theirs")
        first.run(self.script("sys.exit(9)\n"), resources=[key("repo:run")])
        self.assertEqual(self.claim_state(mine["claimId"])["state"], "held")
        self.assertEqual(self.claim_state(theirs["claimId"])["state"], "held")
        self.fails("Conflict", second.claim, "repo:run")

    def test_a_run_blocked_by_another_claim_does_not_start(self):
        first, second = self.agent("first"), self.agent("second")
        first.claim("repo:main")
        marker = self.tmp / "ran.txt"
        script = self.script(f"open({str(marker)!r}, 'w').write('x')\n")
        self.fails("Conflict", second.run, script, resources=[key("repo:main")])
        self.assertFalse(marker.exists())

    def test_timeout_is_a_partial_outcome(self):
        agent = self.agent("a")
        started = time.monotonic()
        result = agent.run(self.script("import time\ntime.sleep(60)\n"), resources=[key("repo:main")], timeoutSeconds=1)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result["outcome"], "partial")
        self.assertIn("timed out", result["note"])
        self.assertEqual(self.claim_state(result["claimId"])["state"], "attention")


# ---------------------------------------------------------------------- abandoned, suspended and running claims

class HoldTests(LedgerCase):
    def running_claim(self, agent, *resources, pool=None, pid=800):
        """A run claim whose script is a process of its own, as if ``run`` were in progress."""
        self.procs.add(pid, 1, "python.exe", 1000 + agent.client_pid + 5)  # not below the client, as with a client override
        runner = {"pid": pid, "started": self.procs.started(pid)}
        with agent.ledger.txn() as state:
            claim = agent.ledger.new_claim(state, agent.sid, agent.rid, "run", list(resources), runner=runner, pool=pool)
        return claim["id"], runner

    def sweep(self, agent):
        agent.call("note", key="repo:x", text="sweep")

    def freeze(self, owner, members, resource):
        barrier = owner.call("cohort", roomId=owner.rid, expectedGeneration=0, candidate="c",
                             cohort=[item.sid for item in members], resources=[key(resource)])
        readiness = {"roomId": owner.rid, "generation": barrier["generation"], "candidate": "c"}
        for item in members:
            item.call("ready", readiness)
        owner.call("freeze", readiness)
        return readiness

    def test_a_dead_clients_run_is_not_adoptable_while_its_script_runs(self):
        dead, other = self.agent("dead"), self.agent("other")
        claim_id, runner = self.running_claim(dead, key("repo:a"))
        dead.die()
        self.fails("Busy", other.call, "adopt", roomId=other.rid, claimId=claim_id)
        self.procs.kill(runner["pid"])
        other.call("adopt", roomId=other.rid, claimId=claim_id)

    def test_finishing_a_run_leaves_a_claim_that_changed_hands(self):
        first, other = self.agent("first"), self.agent("other")
        claim_id, runner = self.running_claim(first, key("repo:a"))
        with other.ledger.txn() as state:
            next(item for item in state["claims"] if item["id"] == claim_id).update(owner=other.sid, runner=None)
        operations._finish_run(first.ledger, first.sid, claim_id, runner, [key("repo:a")], "applied", "", first.rid)
        self.assertEqual(self.claim_state(claim_id)["owner"], other.sid)

    def test_an_orphaned_run_still_receives_its_outcome(self):
        for outcome in ("applied", "partial"):
            with self.subTest(outcome):
                first = self.agent("first-" + outcome)
                claim_id, runner = self.running_claim(first, key("repo:" + outcome), pid=800 + len(outcome))
                first.call("leave")
                operations._finish_run(first.ledger, first.sid, claim_id, runner, [], outcome, "n", first.rid)
                left = [item["state"] for item in self.state()["claims"] if item["id"] == claim_id]
                self.assertEqual(left, [] if outcome == "applied" else ["attention"])

    def test_release_and_leave_keep_a_claim_whose_script_runs(self):
        first, other = self.agent("first"), self.agent("other")
        claim_id, runner = self.running_claim(first, key("repo:a"))
        shared_id, _ = self.running_claim(first, key("repo:s", "shared"), pid=801)
        self.fails("Busy", first.call, "release", claimIds=[claim_id])
        first.call("leave")
        self.sweep(other)
        self.assertEqual((self.claim_state(claim_id)["state"], self.claim_state(claim_id)["busy"]), ("orphaned", True))
        self.fails("Busy", other.call, "adopt", roomId=other.rid, claimId=claim_id)
        self.fails("Conflict", other.claim, "repo:s")
        self.procs.kill(801)
        self.sweep(other)
        self.assertFalse([item for item in self.state()["claims"] if item["id"] == shared_id])

    def test_an_orphaned_run_keeps_its_slot_until_the_script_ends(self):
        dead, other = self.agent("dead"), self.agent("other")
        _, runner = self.running_claim(dead, key("repo:a"), pool="builds")
        dead.die()
        script = self.script("print('hi')\n")
        self.fails("Busy", other.run, script, pool="builds")
        self.procs.kill(runner["pid"])
        self.assertEqual(other.run(script, pool="builds")["outcome"], "applied")

    def test_a_live_shared_run_blocks_adopting_the_exclusive_claim_it_overlaps(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:a")
        _, runner = self.running_claim(dead, key("repo:a", "shared"))
        dead.die()
        self.fails("Busy", other.call, "adopt", roomId=other.rid, claimId=held["claimId"])
        self.procs.kill(runner["pid"])
        other.call("adopt", roomId=other.rid, claimId=held["claimId"])

    def test_a_dead_sessions_attention_claim_fails_waiters_at_once(self):
        dead, other = self.agent("dead"), self.agent("other")
        dead.claim("k3d-cluster:a")
        dead.start("k3d-cluster:a")
        failed = dead.run(self.script("sys.exit(3)\n"), resources=[key("k3d-cluster:a")])
        dead.die()
        self.sweep(other)
        with other.ledger.txn() as state:  # leave only the claim that needs attention
            state["claims"] = [item for item in state["claims"] if item["id"] == failed["claimId"]]
        before = self.clock.now
        for attempt in (lambda: other.claim("k3d-cluster:a", wait={"timeoutMs": 60_000}),
                        lambda: (other.claim("k3d-cluster:b"), other.start("k3d-cluster:b", wait={"timeoutMs": 60_000}))):
            error = self.fails("Orphaned", attempt)
            self.assertEqual(error.data["claimId"], failed["claimId"])
        self.assertEqual((self.clock.now, self.state()["requests"]), (before, []))

    def test_an_adopted_freeze_can_be_thawed_long_after(self):
        dead, other = self.agent("dead"), self.agent("other", join=False)
        other.join(roomKey="another-room")
        readiness = self.freeze(dead, [dead], "repo:a")
        dead.die()
        self.sweep(other)
        freeze = next(item for item in self.state()["claims"] if item["kind"] == "freeze")
        other.call("adopt", roomId=other.rid, claimId=freeze["id"])
        for _ in range(2):
            self.clock.now += 8 * 86400
            self.sweep(other)
        other.call("thaw", readiness)
        self.assertEqual(self.state()["claims"], [])

    def test_a_departed_sessions_claim_over_nothing_is_dropped(self):
        for leaves in (True, False):
            with self.subTest(leaves=leaves):
                first, second = self.agent("first"), self.agent("second")
                first.run(self.script("sys.exit(3)\n"), pool="builds")
                first.call("leave") if leaves else first.die()
                self.sweep(second)
                self.assertEqual(self.state()["claims"], [])

    def test_a_running_script_keeps_its_slot_claim_over_nothing(self):
        first, second = self.agent("first"), self.agent("second")
        claim_id, runner = self.running_claim(first, pool="builds")
        first.call("leave")
        self.sweep(second)
        self.assertEqual(self.claim_state(claim_id)["pool"], "builds")
        self.procs.kill(runner["pid"])
        self.sweep(second)
        self.assertEqual(self.state()["claims"], [])

    def test_adopting_takes_the_dead_sessions_overlapping_claims_together(self):
        dead, first, second = self.agent("dead"), self.agent("first"), self.agent("second")
        one = dead.claim("broker:a")
        two = dead.claim("broker:a", "broker:b")
        three = dead.claim("broker:b/c")
        dead.die()
        result = first.call("adopt", roomId=first.rid, claimId=one["claimId"])
        self.assertEqual(sorted(result["also"]), sorted([two["claimId"], three["claimId"]]))
        self.fails("Conflict", second.call, "adopt", roomId=second.rid, claimId=two["claimId"])

    def test_adopting_is_refused_when_a_live_claim_overlaps(self):
        dead, live, other = self.agent("dead"), self.agent("live"), self.agent("other")
        held = dead.claim("repo:a")
        dead.die()
        self.sweep(other)
        with live.ledger.txn() as state:
            live.ledger.new_claim(state, live.sid, live.rid, "claim", [key("repo:a")])
        self.fails("Conflict", other.call, "adopt", roomId=other.rid, claimId=held["claimId"])

    def test_a_suspended_claim_gives_no_access(self):
        owner, member = self.agent("owner"), self.agent("member")
        member.claim("k3d-cluster:a")
        member.start("k3d-cluster:a")
        self.freeze(owner, [owner, member], "k3d-cluster:a")
        marker = self.tmp / "ran.txt"
        script = self.script(f"open({str(marker)!r}, 'w').write('x')\n")
        self.fails("Conflict", member.run, script, resources=[key("k3d-cluster:a")])
        self.assertFalse(marker.exists())
        self.fails("Owner", member.start, "k3d-cluster:a")
        self.fails("Owner", member.call, "stopped", instance="k3d-cluster:a")

    def test_the_freeze_owner_can_still_run(self):
        owner = self.agent("owner")
        owner.claim("repo:a")
        self.freeze(owner, [owner], "repo:a")
        self.assertEqual(owner.run(self.script("print('hi')\n"), resources=[key("repo:a")])["outcome"], "applied")

    def test_a_reused_client_pid_does_not_make_strangers_descendants(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        dead.die()
        self.procs.add(dead.client_pid, 1, "explorer.exe", 90_000)
        self.procs.add(700, dead.client_pid, "notepad.exe", 90_001)
        other.call("adopt", roomId=other.rid, claimId=held["claimId"])

    def test_survivors_are_fixed_when_the_client_is_first_found_dead(self):
        dead, other = self.agent("dead"), self.agent("other")
        held = dead.claim("repo:held")
        self.procs.add(700, dead.client_pid, "dotnet.exe", 1000 + dead.client_pid + 50)
        dead.die()
        self.sweep(other)
        self.procs.kill(700)
        # A stranger that took the client's number and has already exited leaves this child behind.
        self.procs.add(702, dead.client_pid, "notepad.exe", 90_001)
        other.call("adopt", roomId=other.rid, claimId=held["claimId"])

    def test_adopting_keeps_a_repair_owed_and_its_note(self):
        for leaves in (False, True):
            with self.subTest(leaves=leaves):
                first, second = self.agent("first"), self.agent("second", join=False)
                second.join(roomKey="another-room")
                resource = f"repo:half-{leaves}"
                failed = first.run(self.script(
                    "print('RESOURCE_LEDGER_OUTCOME {\\\"outcome\\\": \\\"partial\\\", \\\"note\\\": \\\"half\\\"}')\n"),
                    resources=[key(resource)])
                first.call("leave") if leaves else first.die()
                room = self.claim_state(failed["claimId"])["roomId"]
                second.call("adopt", roomId=second.rid, claimId=failed["claimId"])
                adopted = self.claim_state(failed["claimId"])
                self.assertEqual((adopted["owner"], adopted["state"], adopted["note"]),
                                 (second.sid, "attention", "half"))
                if not leaves:
                    self.assertEqual(adopted["roomId"], room, "only the owner of an attention claim changes")
                self.fails("Conflict", second.release, failed)
                second.call("release", claimIds=[failed["claimId"]], resolved="rebuilt")

    def test_adopting_an_instance_never_clears_a_live_sessions_record(self):
        first, second = self.agent("first"), self.agent("second")
        first.claim("k3d-cluster:a")
        first.start("k3d-cluster:a")
        self.fails("Conflict", second.call, "adopt", roomId=second.rid, instance="k3d-cluster:a")
        self.assertEqual([item["key"] for item in self.state()["instances"]], ["k3d-cluster:a"])


class DurabilityTests(LedgerCase):
    def test_a_refused_first_write_does_not_wedge_a_fresh_root(self):
        agent = self.agent("a", join=False)
        self.fails("Invalid", agent.call, "join", {"purpose": "a", "roomId": "nope"})
        (self.root / "snapshot-x.pending").write_text("", encoding="utf-8")
        self.assertTrue(agent.join()["sessionId"])

    def test_lock_contention_does_not_cost_a_waiter_its_place(self):
        holder, waiter = self.agent("holder"), self.agent("waiter")
        held = holder.claim("repo:main")
        locks, polls = [], []

        def hook():
            polls.append(len(self.state()["requests"]))
            if len(polls) == 1:
                locks.append(rr.lock_file(self.root / "state.lock"))
                locks[-1].__enter__()
            elif len(polls) == 3:
                locks.pop().__exit__(None, None, None)
                holder.release(held)

        waiter.hook = hook
        with mock.patch.object(rr, "LOCK_WAIT_MS", 30):
            self.assertTrue(waiter.claim("repo:main", wait={"timeoutMs": 60_000, "pollMs": 50})["claimId"])
        self.assertEqual(polls[:3], [1, 1, 1])

    def test_unused_sessions_and_rooms_are_pruned_but_nothing_live(self):
        gone = self.agent("gone", join=False)
        gone.join(roomKey="old-room")
        gone.call("message", roomId=gone.rid, text="bye")
        gone.call("note", key="repo:x", text="kept")
        gone.call("leave")
        holder = self.agent("holder", join=False)
        holder.join(roomKey="held-room")
        held = holder.claim("repo:main")
        holder.die()
        live = self.agent("live")
        self.clock.now += 8 * 86400
        live.call("message", roomId=None, text="hi")
        state = self.state()
        self.assertEqual({item["id"] for item in state["sessions"]}, {holder.sid, live.sid})
        self.assertEqual({item["id"] for item in state["rooms"]}, {holder.rid, live.rid})
        self.assertEqual([item["text"] for item in state["messages"]], ["hi"])
        self.assertEqual(self.claim_state(held["claimId"])["owner"], holder.sid)

    def test_messages_and_records_are_capped(self):
        agent = self.agent("a")
        with mock.patch.object(rr, "MESSAGE_LIMIT", 3), mock.patch.object(rr, "RECORD_LIMIT", 1):
            for index in range(6):
                agent.call("message", roomId=agent.rid, text=str(index))
            agent.call("record", roomId=agent.rid, key="kept", value={})
            agent.call("record", roomId=agent.rid, key="kept-too", value={})
            agent.call("message", roomId=agent.rid, text="last")
        self.assertLessEqual(len(self.state()["messages"]), 4)
        self.assertEqual(len(self.state()["records"]), 2, "a live room's records are never dropped")

    def test_non_ascii_run_parameters_arrive_intact(self):
        agent = self.agent("a")
        value = "caf\u00e9 \u4e2d\u6587"
        script = self.script("print(json.dumps(params['v']))\n")
        result = agent.run(script, resources=[key("repo:a")], parameters={"v": value})
        self.assertEqual(json.loads(result["stdoutTail"].splitlines()[0]), value)


# ---------------------------------------------------------------------- real processes

@unittest.skipUnless(os.name == "nt", "Windows liveness")
class WindowsLivenessTests(unittest.TestCase):
    def test_a_killed_child_with_an_open_handle_reads_as_dead(self):
        system = ledger_proc.SystemProcesses()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            started = system.started(child.pid)
            self.assertIsInstance(started, int)
            self.assertTrue(system.alive(child.pid, started))
            self.assertFalse(system.alive(child.pid, started + 1))
            child.kill()
            child.wait()  # the Popen handle stays open, so the process object still exists
            self.assertFalse(system.alive(child.pid, started))
        finally:
            child.kill()
            child.wait()

    def test_the_command_line_of_another_process_is_readable(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "marker-argument"])
        try:
            self.assertIn("marker-argument", ledger_proc.SystemProcesses().cmdline(child.pid))
        finally:
            child.kill()
            child.wait()

    def test_boot_id_is_stable_and_pids_are_reported(self):
        system = ledger_proc.SystemProcesses()
        self.assertEqual(ledger_proc.boot_id(), ledger_proc.boot_id())
        self.assertTrue(ledger_proc.boot_id().isdigit())
        parent, exe = system.table()[os.getpid()]
        self.assertTrue(exe.casefold().startswith("python"))
        self.assertFalse(system.alive(0x7FFFFFF0, None))


class RunnerTests(unittest.TestCase):
    def test_threaded_reads_survive_chatty_children(self):
        result = ledger_proc.run_process([sys.executable, "-c", "print('x' * 3000000)"], timeout=30)
        self.assertEqual(len(result.stdout.strip()), ledger_proc.KEEP_BYTES - len(os.linesep))

    def test_a_program_that_cannot_start_raises(self):
        with self.assertRaises(OSError):
            ledger_proc.run_process([str(SCRIPTS / "no-such-program")], timeout=5)


# ---------------------------------------------------------------------- CLI

class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ledger-cli-")
        self.addCleanup(self.temp.cleanup)
        self.tmp = pathlib.Path(self.temp.name)
        self.root = self.tmp / "ledger"
        self.registry = self.tmp / "registry.json"
        self.registry.write_text("{}", encoding="utf-8")
        self.env = os.environ.copy()
        for name in ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID", "RESOURCE_LEDGER_ROOT"):
            self.env.pop(name, None)
        self.env["RESOURCE_COORDINATION_REGISTRY"] = str(self.registry)
        self.env["RESOURCE_LEDGER_CLIENT_PID"] = str(os.getpid())

    def invoke(self, action, request=None, *, root=True, extra=(), env=None, check=True, interpreter=("-I",)):
        command = [sys.executable, *interpreter, str(CLI), "--action", action]
        if root:
            command += ["--root", str(self.root if root is True else root)]
        command += list(extra) + ["--request-json", json.dumps(request or {}, separators=(",", ":"))]
        process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                 env=env or self.env, timeout=60)
        try:
            envelope = json.loads(process.stdout)
        except json.JSONDecodeError as error:
            self.fail(f"Invalid CLI JSON (exit {process.returncode}): {process.stdout} {process.stderr}: {error}")
        if check and process.returncode:
            self.fail(f"Action {action} failed ({process.returncode}): {envelope}")
        return process, envelope

    def data(self, action, request=None, **kwargs):
        return self.invoke(action, request, **kwargs)[1]["data"]

    def join(self, purpose, **extra):
        return self.data("join", {"purpose": purpose, "roomKey": "cli-room", **extra})

    def register(self, session, raw, **fields):
        return self.invoke("register", {"sessionId": session["sessionId"], "definition": raw}, **fields)

    def test_an_unexpected_error_is_still_json(self):
        process, reply = self.invoke("release", {"sessionId": self.join("a")["sessionId"], "claimIds": 5}, check=False)
        self.assertEqual((5, "Unexpected"), (process.returncode, reply["code"]))

    def together(self, action, requests):
        """The same action from real processes at once, as ``(exit code, envelope)`` each."""
        processes = [subprocess.Popen(
            [sys.executable, "-I", str(CLI), "--root", str(self.root), "--action", action,
             "--request-json", json.dumps(request)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.env)
            for request in requests]
        try:
            results = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=30)
                self.assertFalse(stderr)
                results.append((process.returncode, json.loads(stdout)))
            return results
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()

    def test_every_action_runs_through_the_cli(self):
        first, second = self.join("first"), self.join("second")
        sid, rid = first["sessionId"], first["roomId"]
        both = {"sessionId": sid}

        def call(action, **fields):
            return self.data(action, {**both, **fields})

        self.assertTrue(call("register", definition=definition("box", pool="stack"), newPool=True)["changed"])
        claim = call("claim", roomId=rid, resources=[key("box:one")])
        call("record", roomId=rid, key="r", value={"n": 1})
        call("message", roomId=rid, text="hello", data={})
        started = call("start", roomId=rid, instance="box:one")
        self.assertEqual(started["instance"]["source"], "managed")
        call("note", key="box:one", text="a note")
        self.assertEqual(call("set-policy", pool="stack", size=2, reason="room for two")["size"], 2)
        self.assertEqual(call("report", type="box", running=["box:one", "box:stray"])["unmanaged"], ["box:stray"])
        call("stopped", instance="box:one")
        self.assertEqual(self.invoke("adopt", {**both, "roomId": rid, "claimId": claim["claimId"]},
                                     check=False)[1]["code"], "Conflict")
        barrier = call("cohort", roomId=rid, expectedGeneration=0, candidate="c",
                       cohort=[sid, second["sessionId"]], resources=[key("box:cohort")])
        readiness = {"roomId": rid, "generation": barrier["generation"], "candidate": "c"}
        call("ready", **readiness)
        self.data("ready", {"sessionId": second["sessionId"], **readiness})
        call("unready", **readiness)
        call("ready", **readiness)
        call("freeze", **readiness)
        call("thaw", **readiness)
        script = self.tmp / "script.py"
        script.write_text("import json, sys\njson.load(sys.stdin)\n"
                          "print('RESOURCE_LEDGER_OUTCOME {\"outcome\": \"applied\", \"note\": \"ok\"}')\n",
                          encoding="utf-8")
        result = call("run", roomId=rid, scriptPath=str(script), sha256=hashlib.sha256(script.read_bytes()).hexdigest(),
                      parameters={}, resources=[key("box:run")])
        self.assertEqual(result["outcome"], "applied")
        call("release", claimIds=[claim["claimId"]])
        call("register", definition=definition("crate"))
        self.assertEqual(call("unregister", type="crate", reason="unused")["removed"], "crate")
        self.assertTrue(call("leave")["left"])
        view = self.data("inspect")
        self.assertEqual((view["state"]["schema"], [item["type"] for item in view["types"]]), (3, ["box"]))
        self.assertEqual(self.invoke("wait-claim", both, check=False)[0].returncode, 2)

    def test_concurrent_registrations_agree_on_one_definition(self):
        sessions = [self.join("first"), self.join("second")]
        same = self.together("register", [{"sessionId": s["sessionId"], "definition": definition("box")}
                                          for s in sessions])
        self.assertEqual(sorted((code, body["data"]["changed"]) for code, body in same), [(0, False), (0, True)])
        different = self.together("register", [{"sessionId": s["sessionId"],
                                                "definition": definition("crate", about=str(index))}
                                               for index, s in enumerate(sessions)])
        self.assertEqual(sorted(code for code, _ in different), [0, 3])
        winner = next(body["data"]["type"] for code, body in different if code == 0)
        loser = next(body for code, body in different if code == 3)
        self.assertEqual((loser["code"], loser["data"]["type"]), ("Registered", winner))

    def test_concurrent_processes_cannot_both_claim_exclusively(self):
        sessions = [self.join("first"), self.join("second")]
        self.register(sessions[0], definition("race"))
        results = self.together("claim", [{"sessionId": s["sessionId"], "roomId": s["roomId"],
                                           "resources": [key("race:claim")]} for s in sessions])
        self.assertEqual(sorted(code for code, _ in results), [0, 3])
        claims = self.data("inspect")["state"]["claims"]
        self.assertEqual(len(claims), 1)
        winner = next(body["data"] for code, body in results if code == 0)
        self.assertEqual(claims[0]["id"], winner["claimId"])

    def test_conflict_and_wait_timeout_exit_codes(self):
        first, second = self.join("first"), self.join("second")
        self.register(first, definition("repo"))
        mine = {"sessionId": first["sessionId"], "roomId": first["roomId"], "resources": [key("repo:main")]}
        self.data("claim", mine)
        process, body = self.invoke("claim", {**mine, "sessionId": second["sessionId"]}, check=False)
        self.assertEqual((process.returncode, body["code"]), (3, "Conflict"))
        process, body = self.invoke("claim", {**mine, "sessionId": second["sessionId"],
                                              "wait": {"timeoutMs": 400, "pollMs": 50}}, check=False)
        self.assertEqual((process.returncode, body["code"]), (3, "Timeout"))
        self.assertEqual(self.data("inspect")["state"]["requests"], [])

    def test_exit_codes_follow_the_error_code(self):
        self.join("first")
        for action, request, code, exit_code in (
            ("claim", {"sessionId": "nobody", "roomId": "x", "resources": [key("a:b")]}, "Owner", 4),
            ("record", {}, "Invalid", 2),
            ("nonsense", {}, "Invalid", 2),
        ):
            process, body = self.invoke(action, request, check=False)
            self.assertEqual((process.returncode, body["code"]), (exit_code, code))

    def test_cli_json_is_utf8_independent_of_console_encoding(self):
        session = self.join("first")
        env = dict(self.env, PYTHONIOENCODING="ascii")
        data = self.data("message", {"sessionId": session["sessionId"], "roomId": session["roomId"],
                                     "text": "caf\u00e9 \u4e2d\u6587", "data": {}}, env=env)
        self.assertEqual(data["text"], "caf\u00e9 \u4e2d\u6587")

    def test_root_refuses_to_initialize_a_nonempty_legacy_directory(self):
        legacy = self.tmp / "legacy"
        legacy.mkdir()
        (legacy / "old.json").write_text("{}", encoding="utf-8")
        process, body = self.invoke("inspect", root=legacy, check=False)
        self.assertEqual((process.returncode, body["code"]), (5, "State"))

    def test_schema_two_root_is_refused_with_a_pointer_to_the_new_root(self):
        self.root.mkdir()
        (self.root / "state.json").write_text('{"schema":2,"sha256":"x","data":{}}', encoding="utf-8")
        process, body = self.invoke("inspect", check=False)
        self.assertEqual((process.returncode, body["code"]), (2, "Schema"))
        self.assertIn(".resource-ledger", body["message"])

    def test_root_precedence(self):
        registry = self.tmp / "with-root.json"
        from_registry = self.tmp / "from-registry"
        registry.write_text(json.dumps({"root": str(from_registry)}), encoding="utf-8")
        from_env, explicit = self.tmp / "from-env", self.tmp / "explicit"
        env = dict(self.env, RESOURCE_COORDINATION_REGISTRY=str(registry))
        env.pop("RESOURCE_LEDGER_ROOT", None)
        self.invoke("inspect", root=False, env=env)
        self.assertTrue((from_registry / "state.json").exists())
        env["RESOURCE_LEDGER_ROOT"] = str(from_env)
        self.invoke("inspect", root=False, env=env)
        self.assertTrue((from_env / "state.json").exists())
        self.invoke("inspect", root=explicit, env=env)
        self.assertTrue((explicit / "state.json").exists())
        with mock.patch.dict(os.environ):
            os.environ.pop("RESOURCE_LEDGER_ROOT", None)
            self.assertEqual(rr.resolve_root(None, {}), rr.DEFAULT_ROOT)
        with mock.patch.dict(os.environ, {"RESOURCE_LEDGER_ROOT": ""}):
            self.assertEqual(rr.resolve_root(None, {"root": "x"}), "x")

    def test_plain_python_import_of_the_cli_works_in_isolated_mode(self):
        process = subprocess.run(
            [sys.executable, "-I", "-c",
             f"import importlib.util as u; s = u.spec_from_file_location('rr', {str(CLI)!r}); m = u.module_from_spec(s);"
             " s.loader.exec_module(m); print(m.SCHEMA)"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(process.stdout.strip(), "3", process.stderr)


if __name__ == "__main__":
    unittest.main()
