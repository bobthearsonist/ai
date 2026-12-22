"""Temporary host, stand-in clients and helpers for the integration tests."""
import hashlib
import itertools
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

SUPPORT = pathlib.Path(__file__).resolve().parent
SKILL = SUPPORT.parents[1]
SCRIPTS = SKILL / "scripts"
CLI = SCRIPTS / "resource_room.py"
GUARD = SCRIPTS / "guard.py"
FLAGS = 0x08000000 if os.name == "nt" else 0
# The shell an agent has here, as (hook tool name, command that reads a script from stdin).
TOOL, SHELL = (("PowerShell", ["powershell", "-NoProfile", "-NonInteractive", "-Command", "-"]) if os.name == "nt"
               else ("Bash", ["sh", "-s"]))
# The base interpreter, because a virtual environment's launcher would add an ancestor of its own.
PYTHON = getattr(sys, "_base_executable", None) or sys.executable
STRIPPED = ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID", "RESOURCE_LEDGER_CLIENT_PID",
            "RESOURCE_LEDGER_INTERACTIVE", "RESOURCE_GUARD_SHADOW", "CLAUDE_PLUGIN_ROOT")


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

    def result(self, timeout=100):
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
            [PYTHON, str(SUPPORT / "client.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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

    def shell(self, script):
        """Start ``script`` in the platform's shell, as the agent would run it."""
        return self.spawn(SHELL, stdin=script + "\n", timeout=90)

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
    """A temporary machine: an empty home, a ledger root and, unless a test writes one, no host file."""

    def __init__(self, test):
        self.tmp = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="ledger-it-")))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.test = test
        for name in ("temp", "home", "config"):
            (self.tmp / name).mkdir()
        self.root = self.tmp / "ledger"
        self.registry_file = self.tmp / "config" / "registry.json"
        temp = str(self.tmp / "temp")
        self.env = {key: value for key, value in os.environ.items() if key not in STRIPPED}
        self.env.update(RESOURCE_COORDINATION_REGISTRY=str(self.registry_file), RESOURCE_LEDGER_ROOT=str(self.root),
                        TEMP=temp, TMP=temp, TMPDIR=temp,
                        HOME=str(self.tmp / "home"), USERPROFILE=str(self.tmp / "home"))
        resolved = pathlib.Path(self.inspect()["state"]["root"])
        test.assertIn(self.tmp, resolved.parents, "the ledger root must be temporary")

    def client(self, label, join=True, room="shared"):
        client = Client(self, label)
        self.test.addCleanup(client.close)
        if join:
            found = client.join(room)["client"]
            self.test.assertEqual(client.process.pid, found["pid"], f"the client found is not the stand-in: {found}")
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


# A stand-in for a build: it says it runs, waits for its gate, and reports the outcome it was told to.
SCRIPT = textwrap.dedent("""
    import json, os, sys, time
    given = json.load(sys.stdin)
    with open(given["marker"], "a", encoding="utf-8") as stream:
        stream.write(f"{os.getpid()}\\n")
    deadline = time.monotonic() + 30
    while given.get("gate") and not os.path.exists(given["gate"]) and time.monotonic() < deadline:
        time.sleep(0.05)
    print("RESOURCE_LEDGER_OUTCOME " + json.dumps({"outcome": given.get("outcome", "applied"), "note": "built"}))
""")


def key(identity, mode="exclusive", kind="key"):
    return {"kind": kind, "identity": str(identity), "mode": mode}


def path(identity, mode="exclusive"):
    return key(identity, mode, "path")


def filled(call, **values):
    """A printed call with its placeholders filled in, and nothing else changed."""
    for placeholder, value in (("<sessionId>", "session"), ("<roomId>", "room"),
                               ("<what you are about to do>", "purpose"), ("<why they are wrong>", "why")):
        if value in values:
            call = call.replace(placeholder, values[value])
    return call


class Case(unittest.TestCase):
    """A test on its own temporary host, with the hook and the ledger's CLI at hand."""
    def setUp(self):
        self.host = Host(self)

    def register(self, client, definition, **request):
        return client.call("register", definition=definition, newPool=True, **request)

    def hook(self, client, payload, event="pre-tool"):
        """The hook's parsed output, or None when it said nothing."""
        result = client.spawn([PYTHON, str(GUARD), event], stdin=json.dumps(payload)).result()
        self.assertEqual(0, result.rc, result.err)
        return result.json() if result.out.strip() else None

    def guard(self, client, command, tool=TOOL):
        return self.hook(client, {
            "session_id": client.client_session, "transcript_path": str(self.host.tmp / "transcript.jsonl"),
            "cwd": str(self.host.tmp), "hook_event_name": "PreToolUse", "tool_name": tool,
            "tool_input": {"command": command}})

    def assert_allowed(self, client, command):
        # The guard fails open with a message, so only silence proves that it checked and allowed.
        self.assertIsNone(self.guard(client, command))

    def denied(self, client, command, *fragments):
        output = self.guard(client, command)
        self.assertIsNotNone(output, f"the guard allowed {command[:200]!r}")
        self.assertEqual("deny", output.get("permissionDecision"), output)
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        for fragment in fragments:
            self.assertIn(fragment, output["permissionDecisionReason"])
        return output["permissionDecisionReason"]

    def ran(self, pending):
        """The data of a printed call that must have succeeded."""
        result = pending.result()
        body = result.json()
        self.assertTrue(body["ok"], result.out + result.err)
        return body["data"]

    def script(self):
        file = self.host.tmp / "build.py"
        file.write_bytes(SCRIPT.encode("utf-8"))
        return {"scriptPath": str(file), "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}

    def marked(self, marker):
        self.host.until(lambda: marker.is_file() and marker.read_text(encoding="utf-8"), "the script to start")
        return int(marker.read_text(encoding="utf-8").split()[0])


def printed_calls(reason):
    """The coordinator calls a deny prints, by action: the exact lines an agent would copy."""
    lines, calls = reason.splitlines(), {}
    for index, line in enumerate(lines):
        found = re.search(r"resource_room\.py'? .*--action (\S+)", line)
        if found:
            # PowerShell's form is three lines: a temporary file, its content, then the call.
            start = index - 2 if "--request-file" in line else index
            calls.setdefault(found.group(1), []).append("\n".join(lines[start:index + 1]))
    return calls
