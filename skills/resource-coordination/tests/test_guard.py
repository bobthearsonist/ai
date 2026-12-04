"""Tests for scripts/guard.py against the real coordinator on throwaway roots."""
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

REGISTRY = {
    "ignore": [r"^\s*git\s"],
    "resources": [
        {"key": "docker:gateway", "why": "test gateway", "ambient": True,
         "rules": [{"id": "gateway-restart", "all": [r"\bdocker\s+restart\b", r"\bgateway\b"]}]},
        {"key": "net:lan", "rules": [{"id": "lan-commit", "strict": True, "all": [r"\buci\s+commit\b"]}]},
        {"key": "host:docker", "contains": ["docker:gateway"],
         "rules": [{"id": "docker-quit", "all": [r"quit app \"?Docker"]}]},
        {"key": "ha:core", "rules": [{"id": "ha-restart", "tool": r"mcp__.*__restart_ha"}]},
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

    def hook(self, command=None, session="s-1", tool="Bash", tool_input=None, event="pre-tool"):
        payload = {"session_id": session, "tool_name": tool,
                   "tool_input": tool_input if tool_input is not None else {"command": command}}
        done = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload),
                              capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def room(self, action, request, client_session=None):
        env = dict(self.env)
        if client_session:
            env["CLAUDE_CODE_SESSION_ID"] = client_session
        done = subprocess.run([sys.executable, str(COORDINATOR), "--root", str(self.root), "--action", action,
                               "--request-json", json.dumps(request)],
                              capture_output=True, text=True, env=env, timeout=30)
        return json.loads(done.stdout)

    def claim(self, client_session, key, mode="exclusive", purpose="test"):
        joined = self.room("join", {"client": "test", "purpose": purpose, "name": key, "roomKey": key},
                           client_session)["data"]
        claimed = self.room("claim", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                      "resources": [{"kind": "key", "identity": key, "mode": mode}]})
        self.assertTrue(claimed["ok"], claimed)
        return joined["sessionId"]

    def state(self):
        return self.room("inspect", {})["data"]["state"]

    def test_no_registry_is_a_no_op(self):
        self.registry.unlink()
        self.assertIsNone(self.hook("docker restart gateway"))

    def test_unrelated_and_ignored_commands_pass(self):
        self.assertIsNone(self.hook("docker ps"))
        self.assertIsNone(self.hook("git commit -m 'docker restart gateway'"))
        self.assertIsNone(self.hook("python3 resource_room.py --action claim # docker restart gateway"))

    def test_unclaimed_change_is_denied_once(self):
        first = self.hook("docker restart gateway")
        reason = first["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(first["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("docker:gateway", reason)
        self.assertIn("SendMessage", reason)  # ambient resource asks for a heads-up
        self.assertIn("--action claim", reason)
        self.assertIsNone(self.hook("docker restart gateway"))
        self.assertIsNotNone(self.hook("docker restart gateway", session="s-2"))
        self.assertFalse(self.root.exists(), "the guard must never create the coordinator root")

    def test_strict_rule_denies_until_held(self):
        self.assertIsNotNone(self.hook("uci commit network"))
        self.assertIsNotNone(self.hook("uci commit network"))
        self.claim("s-1", "net:lan")
        self.assertIsNone(self.hook("uci commit network"))

    def test_shared_claim_is_not_enough(self):
        self.claim("s-1", "net:lan", mode="shared")
        self.assertIsNotNone(self.hook("uci commit network"))

    def test_holder_is_named(self):
        self.claim("other", "net:lan", purpose="tuning the mesh")
        reason = self.hook("uci commit network")["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("tuning the mesh", reason)

    def test_parent_needs_its_children(self):
        self.claim("s-1", "host:docker")
        reason = self.hook('osascript -e \'quit app "Docker"\'')["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("docker:gateway", reason)

    def test_mcp_tool_rule(self):
        self.assertIsNotNone(self.hook(tool="mcp__mcpx__hass-mcp__restart_ha", tool_input={}))
        self.assertIsNone(self.hook(tool="mcp__mcpx__hass-mcp__get_entity", tool_input={"entity_id": "x"}))

    def test_broken_registry_fails_open(self):
        self.registry.write_text("{not json")
        self.assertIsNone(self.hook("uci commit network"))

    def test_check_lists_matches(self):
        done = subprocess.run([sys.executable, str(GUARD), "check", "docker restart gateway"],
                              capture_output=True, text=True, env=self.env)
        self.assertIn("gateway-restart: needs docker:gateway", done.stdout)

    def test_session_end_releases_and_leaves(self):
        self.claim("s-1", "net:lan")
        self.claim("s-2", "docker:gateway")
        self.hook(session="s-1", event="session-end", tool_input={})
        state = self.state()
        owners = {c["owner"] for c in state["claims"]}
        mine = [s for s in state["sessions"] if s.get("clientSession") == "s-1"]
        self.assertTrue(mine and all(s["left"] for s in mine))
        self.assertFalse(owners & {s["id"] for s in mine})
        self.assertEqual(len(state["claims"]), 1, "the other session's claim stays")


if __name__ == "__main__":
    unittest.main()
