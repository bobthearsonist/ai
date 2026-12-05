"""Tests for scripts/guard.py against the real coordinator on throwaway roots."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
GUARD = SCRIPTS / "guard.py"
COORDINATOR = SCRIPTS / "resource_room.py"

ADAPTER = (
    "import json, pathlib, sys\n"
    "request = json.load(sys.stdin)\n"
    "path = pathlib.Path(request['target']['config']['stateFile'])\n"
    "if request['action'] == 'Start':\n"
    "    path.write_text('active')\n"
    "if request['action'] == 'Stop':\n"
    "    path.unlink(missing_ok=True)\n"
    "active = path.exists()\n"
    "print(json.dumps({'status': 'running' if active else 'stopped', 'ready': active,\n"
    "                  'state': {'launchId': 'owned'} if active else {}, 'blockers': []}))\n"
)

REGISTRY = {
    "ignore": [r"^\s*git\s+commit\b"],
    "resources": [
        {"key": "docker:gateway", "why": "test gateway", "ambient": True,
         "rules": [{"id": "gateway-restart", "all": [r"\bdocker\s+restart\b", r"\bgateway\b"],
                    "none": [r"^\s*ssh\b"]}]},
        {"key": "net:lan", "rules": [{"id": "lan-commit", "strict": True, "all": [r"\buci\s+commit\b"]}]},
        {"key": "host:docker", "contains": ["docker:gateway"],
         "rules": [{"id": "docker-quit", "all": [r"quit app \"?Docker"]}]},
        {"key": "ha:core", "rules": [{"id": "ha-restart", "tool": r"mcp__.*__restart_ha"}]},
        {"key": "stack:app", "mode": "turn", "target": "app",
         "rules": [{"id": "app-test", "all": [r"\brun-app-tests\b"]},
                   {"id": "app-start", "mode": "route", "all": [r"\bstart-app-stack\b"],
                    "message": "The app stack is started by the coordinator."}]},
    ],
}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="guard-test-")))
        self.root = self.tmp / "rooms"
        self.registry = self.tmp / "registry.json"
        self.registry.write_text(json.dumps({**REGISTRY, "log": str(self.tmp / "guard.log")}))
        self.env = {**os.environ, "RESOURCE_COORDINATION_REGISTRY": str(self.registry),
                    "RESOURCE_ROOMS_ROOT": str(self.root), "TMPDIR": str(self.tmp)}
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        self.env.pop("COPILOT_AGENT_SESSION_ID", None)

    # helpers ---------------------------------------------------------------

    def hook(self, command=None, session="s-1", tool="Bash", tool_input=None, event="pre-tool", cwd=None):
        payload = {"session_id": session, "tool_name": tool,
                   "tool_input": tool_input if tool_input is not None else {"command": command}}
        if cwd:
            payload["cwd"] = cwd
        done = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload),
                              capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def denied(self, *args, **kwargs):
        result = self.hook(*args, **kwargs)
        if result and "hookSpecificOutput" in result:
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
            return result["hookSpecificOutput"]["permissionDecisionReason"]
        return None

    def room(self, action, request, client_session=None):
        env = dict(self.env)
        if client_session:
            env["CLAUDE_CODE_SESSION_ID"] = client_session
        done = subprocess.run([sys.executable, str(COORDINATOR), "--root", str(self.root), "--action", action,
                               "--request-json", json.dumps(request)],
                              capture_output=True, text=True, env=env, timeout=30)
        return json.loads(done.stdout)

    def join(self, client_session, key, purpose="test"):
        return self.room("join", {"client": "test", "purpose": purpose, "name": key, "roomKey": key},
                         client_session)["data"]

    def claim(self, client_session, key, mode="exclusive", purpose="test"):
        joined = self.join(client_session, key, purpose)
        claimed = self.room("claim", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                      "resources": [{"kind": "key", "identity": key, "mode": mode}]})
        self.assertTrue(claimed["ok"], claimed)
        return joined, claimed["data"]["id"]

    def state(self):
        return self.room("inspect", {})["data"]["state"]

    # Guard mode ------------------------------------------------------------

    def test_no_registry_is_a_no_op(self):
        self.registry.unlink()
        self.assertIsNone(self.hook("docker restart gateway"))

    def test_unrelated_and_ignored_parts_pass(self):
        self.assertIsNone(self.hook("docker ps"))
        self.assertIsNone(self.hook("git commit -m 'docker restart gateway'"))
        self.assertIsNone(self.hook("python3 /x/resource_room.py --action claim --request-json '{}'"))

    def test_chained_parts_are_judged_separately(self):
        self.assertIsNotNone(self.denied("git commit -m fix && docker restart gateway", session="a"))
        self.assertIsNotNone(self.denied("echo resource_room.py; docker restart gateway", session="b"))
        self.assertIsNotNone(self.denied("python3 resource_room.py --action claim ; docker restart gateway",
                                         session="c"))
        self.assertIsNotNone(self.denied("docker restart gateway && ssh nas uptime", session="d"))
        self.assertIsNone(self.hook("ssh nas 'docker restart gateway'", session="e"))

    def test_cwd_counts_as_context(self):
        self.assertIsNotNone(self.denied("docker restart", session="a", cwd="/srv/gateway"))
        self.assertIsNotNone(self.denied("cd /srv/gateway && docker restart", session="b"))
        self.assertIsNone(self.hook("docker restart", session="c", cwd="/srv/other"))

    def test_unclaimed_change_is_denied_and_retry_is_per_command(self):
        reason = self.denied("docker restart gateway")
        self.assertIn("docker:gateway", reason)
        self.assertIn("SendMessage", reason)
        self.assertIn('"clientSession": "s-1"', reason)
        self.assertIsNone(self.denied("docker restart gateway"), "an identical retry passes once")
        self.assertIsNotNone(self.denied("docker restart gateway"), "the retry is used up")
        self.assertIsNotNone(self.denied("docker restart gateway --time 5"), "another command is judged afresh")
        self.assertFalse(self.root.exists(), "the guard must never create the coordinator root")

    def test_claim_then_release_does_not_unlock_later_changes(self):
        joined, claim_id = self.claim("s-1", "docker:gateway")
        self.assertIsNone(self.hook("docker restart gateway"))
        self.room("release", {"sessionId": joined["sessionId"], "claimId": claim_id})
        self.assertIsNotNone(self.denied("docker restart gateway"))

    def test_strict_rule_denies_until_held(self):
        self.assertIsNotNone(self.denied("uci commit network"))
        self.assertIsNotNone(self.denied("uci commit network"))
        self.claim("s-1", "net:lan")
        self.assertIsNone(self.hook("uci commit network"))

    def test_own_shared_claim_gets_upgrade_advice(self):
        self.claim("s-1", "net:lan", mode="shared")
        self.assertIn("release that claim first", self.denied("uci commit network"))

    def test_holder_is_named(self):
        self.claim("other", "net:lan", purpose="tuning the mesh")
        self.assertIn("tuning the mesh", self.denied("uci commit network"))

    def test_parent_needs_its_children(self):
        self.claim("s-1", "host:docker")
        self.assertIn("docker:gateway", self.denied('osascript -e \'quit app "Docker"\''))

    def test_mcp_tool_rule(self):
        self.assertIsNotNone(self.denied(tool="mcp__mcpx__hass-mcp__restart_ha", tool_input={}))
        self.assertIsNone(self.hook(tool="mcp__mcpx__hass-mcp__get_entity", tool_input={"entity_id": "x"}))

    def test_broken_registry_fails_open(self):
        self.registry.write_text("{not json")
        result = self.hook("uci commit network")
        self.assertNotIn("hookSpecificOutput", result)
        self.assertIn("skipped", result["systemMessage"])

    def test_unreadable_ledger_allows_and_says_so(self):
        self.claim("s-1", "net:lan")
        (self.root / "state.json").write_text("{corrupt")
        result = self.hook("uci commit network")
        self.assertNotIn("hookSpecificOutput", result)
        self.assertIn("unchecked", result["systemMessage"])

    def test_check_lists_matches(self):
        done = subprocess.run([sys.executable, str(GUARD), "check", "docker restart gateway"],
                              capture_output=True, text=True, env=self.env)
        self.assertIn("gateway-restart: claim docker:gateway", done.stdout)

    # Turn mode -------------------------------------------------------------

    def register_app_target(self):
        admin = self.join("admin", "stack:app", "admin")
        adapter = self.tmp / "app_adapter.py"
        adapter.write_text(ADAPTER)
        digest = hashlib.sha256(adapter.read_bytes()).hexdigest().upper()
        self.room("register-adapter", {"sessionId": admin["sessionId"], "name": "app", "path": str(adapter),
                                       "sha256": digest})
        target = self.room("register-target", {"sessionId": admin["sessionId"], "target": {
            "id": "app", "fingerprint": "v1", "adapter": "app",
            "resources": [{"kind": "key", "identity": "listener:app", "mode": "exclusive"}],
            "config": {"stateFile": str(self.tmp / "app-world")}, "state": {}}})["data"]
        self.room("leave", {"sessionId": admin["sessionId"]})
        return target

    def test_turn_holder_needs_an_active_use(self):
        target = self.register_app_target()
        self.assertIn("--action request", self.denied("run-app-tests"))
        self.assertIsNotNone(self.denied("run-app-tests"), "holder rules are strict")
        joined = self.join("s-1", "stack:app")
        queued = self.room("request", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                       "targetId": "app", "fingerprint": target["fingerprint"],
                                       "descriptorGeneration": target["generation"], "purpose": "tests"})["data"]
        activated = self.room("activate", {"sessionId": joined["sessionId"], "requestId": queued["id"]})
        self.assertTrue(activated["ok"], activated)
        self.assertIsNone(self.hook("run-app-tests"))
        self.assertIn("Do not run this command yourself", self.denied("start-app-stack"),
                      "a use is not enough for a route rule")

    def test_session_end_skips_leave_for_runtime_participants(self):
        target = self.register_app_target()
        joined = self.join("s-1", "stack:app")
        queued = self.room("request", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                       "targetId": "app", "fingerprint": target["fingerprint"],
                                       "descriptorGeneration": target["generation"], "purpose": "tests"})["data"]
        self.room("activate", {"sessionId": joined["sessionId"], "requestId": queued["id"]})
        self.hook(session="s-1", event="session-end", tool_input={})
        self.assertTrue((self.tmp / "app-world").exists(), "the running target must not be parked")
        mine = [s for s in self.state()["sessions"] if s.get("clientSession") == "s-1"]
        self.assertFalse(any(s["left"] for s in mine))

    def test_session_end_cancels_requests_releases_and_leaves(self):
        target = self.register_app_target()
        holder = self.join("other", "stack:app", "holding the stack")
        first = self.room("request", {"sessionId": holder["sessionId"], "roomId": holder["roomId"],
                                      "targetId": "app", "fingerprint": target["fingerprint"],
                                      "descriptorGeneration": target["generation"], "purpose": "first"})["data"]
        self.room("activate", {"sessionId": holder["sessionId"], "requestId": first["id"]})
        self.claim("s-1", "net:lan")
        queued_by = self.join("s-1", "stack:app")
        self.room("request", {"sessionId": queued_by["sessionId"], "roomId": queued_by["roomId"],
                              "targetId": "app", "fingerprint": target["fingerprint"],
                              "descriptorGeneration": target["generation"], "purpose": "second"})
        self.hook(session="s-1", event="session-end", tool_input={})
        state = self.state()
        mine = {s["id"] for s in state["sessions"] if s.get("clientSession") == "s-1"}
        self.assertTrue(mine and all(s["left"] for s in state["sessions"] if s["id"] in mine))
        self.assertFalse([c for c in state["claims"] if c["owner"] in mine])
        self.assertFalse([r for r in state["requests"] if r["owner"] in mine])
        self.assertTrue((self.tmp / "app-world").exists(), "the other session's runtime keeps running")


if __name__ == "__main__":
    unittest.main()
