"""Temporary host, stand-in clients and helpers for the integration tests."""
import itertools
import json
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SUPPORT = pathlib.Path(__file__).resolve().parent
SKILL = SUPPORT.parents[1]
SCRIPTS = SKILL / "scripts"
CLI = SCRIPTS / "resource_room.py"
GUARD = SCRIPTS / "guard.py"
FLAGS = 0x08000000 if os.name == "nt" else 0
# The base interpreter, because a virtual environment's launcher would add an ancestor of its own.
PYTHON = getattr(sys, "_base_executable", None) or sys.executable
STRIPPED = ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID", "RESOURCE_LEDGER_CLIENT_PID",
            "RESOURCE_LEDGER_INTERACTIVE", "RESOURCE_GUARD_SHADOW", "CLAUDE_PLUGIN_ROOT")


def box_registry(listing):
    return {
        "version": 2,
        "listingTtlSeconds": 60,
        "pools": [{"name": "boxes", "kind": "instance", "size": 1, "max": 3},
                  {"name": "heavy-build", "kind": "slot", "size": 1}],
        "types": [{"type": "box", "owner": "tests", "parts": [{"name": "name"}], "pool": "boxes",
                   "listing": listing("box")}],
        "resources": [{"key": "box:", "why": "shared test boxes", "rules": [
            {"id": "box-lifecycle", "mode": "claim", "all": [r"\bboxctl\s+(?:up|down)\b"],
             "instance": {"type": "box", "args_after": r"\bboxctl\s+(?:up|down)\b", "started": True}},
            {"id": "box-purge", "mode": "ask", "all": [r"\bboxctl\s+purge\b"], "message": "removes every box"},
        ]}],
    }


class Result:
    """One CLI or guard process that ended."""

    def __init__(self, body):
        self.rc, self.out, self.err = body["rc"], body["out"], body["err"]

    def json(self):
        try:
            return json.loads(self.out)
        except json.JSONDecodeError:
            raise AssertionError(f"not JSON (rc {self.rc}): {self.out!r} {self.err!r}") from None


class Pending:
    def __init__(self, client, ident):
        self.client, self.ident = client, ident

    def result(self, timeout=30):
        return Result(self.client.receive(self.ident, timeout))

    def done(self):
        return self.client.arrived(self.ident)

    def kill(self):
        assert self.client.receive(self.client.send({"kill": self.ident}), 10)["killed"], "the command had ended"


class Client:
    """A stand-in agent client process and, once joined, its ledger session."""

    def __init__(self, host, label):
        self.host, self.label = host, label
        self.client_session = f"cs-{label}"
        self.session = self.room = None
        self.process = subprocess.Popen(
            [host.interpreter, str(SUPPORT / "client.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=host.env, cwd=str(host.tmp), creationflags=FLAGS)
        self.ids = itertools.count(1)
        self.replies = {}
        self.ready = threading.Condition()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in iter(self.process.stdout.readline, b""):
            body = json.loads(line)
            with self.ready:
                self.replies[body["id"]] = body
                self.ready.notify_all()

    def send(self, request):
        ident = next(self.ids)
        self.process.stdin.write((json.dumps({"id": ident, **request}) + "\n").encode("utf-8"))
        self.process.stdin.flush()
        return ident

    def arrived(self, ident):
        with self.ready:
            return ident in self.replies

    def receive(self, ident, timeout):
        with self.ready:
            if not self.ready.wait_for(lambda: ident in self.replies, timeout):
                raise AssertionError(f"client {self.label}: no reply within {timeout}s")
            return self.replies.pop(ident)

    def spawn(self, argv, stdin="", timeout=30, env=None):
        return Pending(self, self.send({"argv": argv, "stdin": stdin, "timeout": timeout, "env": env or {}}))

    def start_call(self, action, **request):
        """Start a CLI action without waiting for it."""
        if self.session and action != "join":
            request.setdefault("sessionId", self.session)
        if action in ("claim", "start", "adopt", "run", "cohort", "ready", "freeze", "thaw"):
            request.setdefault("roomId", self.room)
        return self.spawn([PYTHON, str(CLI), "--action", action, "--request-json", json.dumps(request)])

    def call(self, action, **request):
        """The data of an action that must succeed."""
        result = self.start_call(action, **request).result()
        body = result.json()
        if result.rc != 0 or not body["ok"]:
            raise AssertionError(f"{self.label} {action} failed (rc {result.rc}): {result.out}")
        return body["data"]

    def refused(self, action, code, **request):
        """The error envelope of an action that must fail with ``code``."""
        result = self.start_call(action, **request).result()
        body = result.json()
        if body["ok"] or body["code"] != code or result.rc == 0:
            raise AssertionError(f"{self.label} {action}: expected {code}, got rc {result.rc}: {result.out}")
        return body

    def join(self, room_key="shared"):
        data = self.call("join", purpose=f"work of {self.label}", roomKey=room_key,
                         clientSession=self.client_session)
        self.session, self.room = data["sessionId"], data["roomId"]
        return data

    def kill(self):
        self.process.kill()
        self.process.wait(10)

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait(10)
        self.reader.join(5)
        self.process.stdout.close()


class Host:
    """A temporary host: its registry, ledger root, world file and environment."""

    def __init__(self, test):
        self.tmp = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="ledger-it-")))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.test = test
        for name in ("temp", "home", "config", "cache"):
            (self.tmp / name).mkdir()
        self.root = self.tmp / "ledger"
        self.registry_file = self.tmp / "config" / "registry.json"
        self.log = self.tmp / "guard.log"
        self.world_file = self.tmp / "world.json"
        self.world()
        self.interpreter, exe = self._stand_in()
        temp = str(self.tmp / "temp")
        self.env = {key: value for key, value in os.environ.items() if key not in STRIPPED}
        self.env.update(RESOURCE_COORDINATION_REGISTRY=str(self.registry_file),
                        RESOURCE_LEDGER_ROOT=str(self.root), RESOURCE_GUARD_CACHE=str(self.tmp / "cache"),
                        TEMP=temp, TMP=temp, TMPDIR=temp,
                        HOME=str(self.tmp / "home"), USERPROFILE=str(self.tmp / "home"))
        registry = box_registry(self.listing)
        registry.update(root=str(self.root), log=str(self.log), clients=[{"exe": exe}])
        self.registry_file.write_text(json.dumps(registry), encoding="utf-8")
        resolved = pathlib.Path(self.inspect()["state"]["root"])
        test.assertIn(self.tmp, resolved.parents, "the ledger root must be temporary")

    def _stand_in(self):
        if os.name == "nt":
            path = pathlib.Path(PYTHON).with_name("pythonw.exe")
            if not path.is_file():
                raise unittest.SkipTest(f"no pythonw.exe beside {PYTHON} to stand in for an agent client")
            return str(path), path.name
        if not sys.platform.startswith("linux"):
            raise unittest.SkipTest("stand-in clients need Windows or Linux process names")
        link = self.tmp / "standin"
        link.symlink_to(os.path.realpath(PYTHON))
        return str(link), link.name

    def listing(self, type_name):
        return {"command": [PYTHON, str(SUPPORT / "fake_listing.py"), str(self.world_file), type_name],
                "format": "json-array", "parts": {"name": "name"}, "timeoutSeconds": 20}

    def world(self, **instances):
        self.world_file.write_text(json.dumps(instances), encoding="utf-8")

    def client(self, label, join=True):
        client = Client(self, label)
        self.test.addCleanup(client.close)
        if join:
            client.join()
        return client

    def inspect(self):
        done = subprocess.run([PYTHON, str(CLI), "--action", "inspect"], capture_output=True, env=self.env,
                              cwd=str(self.tmp), timeout=30, creationflags=FLAGS)
        body = json.loads(done.stdout.decode("utf-8") or "{}")
        self.test.assertTrue(body.get("ok"), f"inspect failed: {done.stdout!r} {done.stderr!r}")
        return body["data"]

    def state(self):
        return self.inspect()["state"]

    def pool(self, name):
        return next(item for item in self.inspect()["pools"] if item["name"] == name)

    def claim_record(self, claim_id):
        return next((item for item in self.state()["claims"] if item["id"] == claim_id), None)

    def until(self, predicate, what, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        raise AssertionError(f"timed out waiting for {what}")

    def queued(self, count):
        self.until(lambda: len(self.state()["requests"]) == count, f"{count} queued request(s)")
