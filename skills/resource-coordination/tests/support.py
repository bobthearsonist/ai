"""Stand-in clients: each session is a real process, so it can live, die and run commands."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

CODE = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(CODE))

import ledger  # noqa: E402
import procs  # noqa: E402

BOX = {"about": "labctl boxes, as `labctl list` shows them", "pool": "boxes",
       "guard": ["labctl stop|delete <name>"], "start": ["labctl up <name>"]}
GATEWAY = {"about": "the gateway", "shared": True, "guard": ["docker restart|stop|rm gateway"]}


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve() / "ledger"
        self.clients = {}

    def session(self, name):
        """A session of this name, whose client process runs until ``kill``."""
        if name not in self.clients:
            process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
            self.clients[name] = process
            self.addCleanup(self.kill, name)
        return ledger.Ledger(self.root, name, procs.identify(self.clients[name].pid))

    def kill(self, name):
        process = self.clients[name]
        process.kill()
        process.wait()
        process.stdin.close()

    def state(self):
        return ledger.read(self.root)

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(ledger.Refused) as caught:
            call(*args, **kwargs)
        self.assertEqual(code, caught.exception.code, caught.exception)
        return caught.exception

    def later(self, call, *args, **kwargs):
        """Run a waiting call in a thread, and return once it is queued."""
        result = {}

        def work():
            try:
                result["value"] = call(*args, **kwargs)
            except ledger.Refused as error:
                result["error"] = error
        before = len(self.state()["queue"])
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        while thread.is_alive() and len(self.state()["queue"]) <= before:
            time.sleep(0.01)

        def finish():
            thread.join()
            if "error" in result:
                raise result["error"]
            return result["value"]
        return finish

    def run_script(self, script, *args, stdin="", **env):
        clean = {k: v for k, v in os.environ.items() if k not in ledger.SESSION_VARIABLES + ("CLAUDE_PID",)}
        return subprocess.run([sys.executable, str(CODE / script), *args], input=stdin, capture_output=True, text=True,
                              env={**clean, "RESOURCE_LEDGER_ROOT": str(self.root),
                                   "RESOURCE_COORDINATION_REGISTRY": str(self.root.parent / "host.json"),
                                   "RESOURCE_GUARD_LOG": str(self.root.parent / "guard.log"), **env})

    def guard(self, name, command, tool="Bash", cwd=""):
        """The reason of a deny, or None."""
        arguments = command if isinstance(command, dict) else {"command": command}
        payload = {"session_id": name, "tool_name": tool, "tool_input": arguments, "cwd": cwd}
        done = self.run_script("guard.py", "pre-tool", stdin=json.dumps(payload))
        self.assertEqual((0, ""), (done.returncode, done.stderr))
        return json.loads(done.stdout)["permissionDecisionReason"] if done.stdout else None

    def reason(self, name, command):
        """The same, when the hook may answer with a warning instead."""
        payload = json.dumps({"session_id": name, "tool_name": "Bash", "tool_input": {"command": command}})
        done = self.run_script("guard.py", "pre-tool", stdin=payload)
        return json.loads(done.stdout or "{}").get("permissionDecisionReason")
