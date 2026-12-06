"""Tests for scripts/guard.py against the real coordinator on throwaway roots."""
import fcntl
import hashlib
import json
import os
import shutil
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
                   {"id": "app-build", "mode": "route", "all": [r"\bdeploy-app-stack\b"]},
                   {"id": "app-start", "mode": "deny", "all": [r"\bstart-app-stack\b"],
                    "message": "The app stack is started by the coordinator."}]},
        {"key": "docker:index", "rules": [{"id": "index-restart", "all": [r"\bdocker\s+restart\b", r"\bindex\b"]}]},
        {"key": "nas:box", "rules": [{"id": "nas-reboot", "strict": True,
                                      "all": [r"\bssh\s+box\b", r"\breboot\b"]}]},
        {"key": "browser:bridge", "rules": [{"id": "bridge-pipe-kill", "scope": "command",
                                             "all": [r"\bpgrep\b.*bridge.*\|\s*xargs\s+kill\b"]}]},
    ],
}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="guard-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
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
        self.assertIn("shared claim on part of this: release it first", self.denied("uci commit network"))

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
        self.assertIn("prepared turn", self.denied("deploy-app-stack"), "a use is not enough for a route rule")
        self.assertIn("do not run this yourself", self.denied("start-app-stack"), "deny rules never pass")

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


    # Review fixes ----------------------------------------------------------

    def test_heredoc_to_ssh_is_judged_as_remote(self):
        self.assertIn("nas:box", self.denied("ssh box <<'EOF'\nsudo reboot\nEOF"))
        self.assertIsNone(self.hook("ssh box <<'EOF'\nuptime\nEOF", session="b"))

    def test_continuations_comments_and_subshells(self):
        self.assertIsNotNone(self.denied("docker \\\nrestart gateway", session="a"))
        self.assertIsNotNone(self.denied("grep x f # it's fine\ndocker restart gateway", session="b"))
        self.assertIsNotNone(self.denied("(cd /srv/gateway && docker restart)", session="c"))
        self.assertIsNotNone(self.denied("cd /srv/gateway >/dev/null && docker restart", session="d"))
        self.assertIsNotNone(self.denied("git commit -m \"$(docker restart gateway)\"", session="e"))

    def test_command_scope_rule_sees_the_whole_pipeline(self):
        self.assertIsNotNone(self.denied("pgrep -f bridge | xargs kill"))

    def test_several_rules_deny_once_and_retry_once(self):
        reason = self.denied("docker restart gateway index")
        self.assertIn("docker:gateway", reason)
        self.assertIn("docker:index", reason)
        self.assertIsNone(self.hook("docker restart gateway index"), "one retry covers every rule")

    def test_retry_cannot_carry_a_different_command(self):
        self.assertIsNotNone(self.denied("docker restart gateway"))
        self.assertIsNotNone(self.denied("docker restart gateway; docker rm -f gateway"))

    def test_no_retry_while_another_session_holds_it(self):
        self.claim("other", "docker:gateway", purpose="changing the gateway")
        reason = self.denied("docker restart gateway")
        self.assertIn("changing the gateway", reason)
        self.assertNotIn("passes once", reason)
        self.assertIsNotNone(self.denied("docker restart gateway"), "no retry allowance when someone holds it")

    def test_suggested_coordinator_command_is_not_judged(self):
        reason = self.denied("docker restart gateway")
        join = next(line for line in reason.splitlines() if "--action join" in line)
        join = join.replace("<what you are about to do>", "docker restart gateway to load config")
        self.assertIsNone(self.hook(join, session="z"))

    def test_partial_own_claim_gets_advice(self):
        self.claim("s-1", "host:docker")
        self.assertIn("release that partial claim", self.denied('osascript -e \'quit app "Docker"\''))

    def test_missing_session_id_fails_open(self):
        result = self.hook("docker restart gateway", session="")
        self.assertIn("no session id", result["systemMessage"])

    def test_boot_mismatch_prints_recovery_commands(self):
        self.claim("dead", "docker:gateway", purpose="died before the reboot")
        snapshot = self.root / "state.json"
        envelope = json.loads(snapshot.read_text())
        envelope["data"]["boot"] = "previous-boot"
        data = json.dumps(envelope["data"], ensure_ascii=False, separators=(",", ":"))
        envelope["sha256"] = hashlib.sha256(data.encode("utf-8")).hexdigest().upper()
        snapshot.write_text(json.dumps(envelope, separators=(",", ":")))
        reason = self.denied("docker restart gateway")
        self.assertIn("boot mismatch", reason)
        self.assertIn("--action recover", reason)
        self.assertIn("--action release", reason)

    def test_busy_ledger_denies_instead_of_allowing(self):
        self.claim("s-1", "docker:gateway")
        with open(self.root / "state.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            reason = self.denied("docker restart gateway")
        self.assertIn("busy", reason)

    def test_validate_reports_registry_errors(self):
        broken = dict(REGISTRY, resources=REGISTRY["resources"] + [
            {"key": "x:y", "contains": ["missing:key"], "rules": [{"id": "gateway-restart", "all": ["("]}]}])
        self.registry.write_text(json.dumps(broken))
        done = subprocess.run([sys.executable, str(GUARD), "validate"], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 1)
        for text in ("duplicate rule id", "unknown key missing:key", "pattern"):
            self.assertIn(text, done.stdout)
        self.assertIn("skipped", self.hook("docker restart gateway")["systemMessage"])

    def test_turn_target_matches_case_insensitively(self):
        target = self.register_app_target()
        joined = self.join("s-1", "stack:app")
        queued = self.room("request", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                       "targetId": "app", "fingerprint": target["fingerprint"],
                                       "descriptorGeneration": target["generation"], "purpose": "tests"})["data"]
        self.room("activate", {"sessionId": joined["sessionId"], "requestId": queued["id"]})
        registry = json.loads(self.registry.read_text())
        next(r for r in registry["resources"] if r["key"] == "stack:app")["target"] = "APP"
        self.registry.write_text(json.dumps(registry))
        self.assertIsNone(self.hook("run-app-tests"))

    def test_session_end_releases_uses(self):
        target = self.register_app_target()
        holder = self.join("other", "stack:app", "keeps the stack warm")
        first = self.room("request", {"sessionId": holder["sessionId"], "roomId": holder["roomId"],
                                      "targetId": "app", "fingerprint": target["fingerprint"],
                                      "descriptorGeneration": target["generation"], "purpose": "warm"})["data"]
        self.room("activate", {"sessionId": holder["sessionId"], "requestId": first["id"]})
        joined = self.join("s-1", "stack:app")
        queued = self.room("request", {"sessionId": joined["sessionId"], "roomId": joined["roomId"],
                                       "targetId": "app", "fingerprint": target["fingerprint"],
                                       "descriptorGeneration": target["generation"], "purpose": "tests"})["data"]
        self.room("activate", {"sessionId": joined["sessionId"], "requestId": queued["id"]})
        self.hook(session="s-1", event="session-end", tool_input={})
        uses = self.state()["runtime"]["uses"]
        self.assertEqual([u["purpose"] for u in uses], ["warm"])
        self.assertTrue((self.tmp / "app-world").exists())


    # Shadow mode, ask, registered targets, Copilot, fragments ---------------

    def write_registry(self, **extra):
        registry = json.loads(self.registry.read_text())
        registry.update(extra)
        self.registry.write_text(json.dumps(registry))

    def log_entries(self):
        path = self.tmp / "guard.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_shadow_mode_logs_but_never_enforces(self):
        self.write_registry(shadow=True)
        self.assertIsNone(self.hook("uci commit network"))
        self.assertIsNone(self.hook("uci commit network"))
        entry = self.log_entries()[-1]
        self.assertTrue(entry["shadow"])
        self.assertEqual(entry["ours"], "deny")
        self.assertFalse((self.tmp / "resource-guard").exists(), "shadow mode leaves enforcement markers alone")

    def test_shadow_compares_with_a_reference_guard(self):
        reference = self.tmp / "reference.py"
        reference.write_text(
            "import json, os, pathlib, sys\n"
            "payload = json.load(sys.stdin)\n"
            "pathlib.Path(os.environ['TMPDIR'], 'reference-ran').touch()\n"
            "if 'uci' in payload['tool_input']['command']:\n"
            "    print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny'}}))\n")
        self.write_registry(shadow={"compare": [sys.executable, str(reference)]})
        self.hook("uci commit network")
        self.hook("docker restart gateway")
        entries = [e for e in self.log_entries() if e.get("shadow")]
        self.assertEqual([(e["ours"], e["reference"]) for e in entries], [("deny", "deny"), ("deny", "allow")])
        self.assertFalse((self.tmp / "reference-ran").exists(), "the reference gets its own temp directory")
        done = subprocess.run([sys.executable, str(GUARD), "report"], capture_output=True, text=True, env=self.env)
        self.assertIn("shadow comparison: 1/2 agree", done.stdout)

    def test_shadow_session_end_changes_nothing(self):
        self.claim("s-1", "net:lan")
        self.write_registry(shadow=True)
        self.hook(session="s-1", event="session-end", tool_input={})
        self.assertEqual(len(self.state()["claims"]), 1)

    def test_ask_mode_prompts_in_claude_and_denies_elsewhere(self):
        registry = json.loads(self.registry.read_text())
        registry["resources"].append({"key": "k3d:new", "rules": [
            {"id": "cluster-create", "mode": "ask", "all": [r"\bk3d\s+cluster\s+create\b"],
             "message": "creates a cluster the coordinator does not track"}]})
        self.registry.write_text(json.dumps(registry))
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "k3d cluster create dev"},
                   "transcript_path": "/tmp/t.jsonl"}
        done = subprocess.run([sys.executable, str(GUARD), "pre-tool"], input=json.dumps(payload),
                              capture_output=True, text=True, env=self.env)
        out = json.loads(done.stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertEqual(out["permissionDecision"], "ask", "Copilot reads the top-level shape")
        reason = self.denied("k3d cluster create dev")  # no transcript_path: not Claude Code
        self.assertIn("cannot show an approval prompt", reason)

    def register_k3d_target(self):
        admin = self.join("admin", "k3d", "admin")
        adapter = self.tmp / "k3d_adapter.py"
        adapter.write_text(ADAPTER)
        digest = hashlib.sha256(adapter.read_bytes()).hexdigest().upper()
        self.room("register-adapter", {"sessionId": admin["sessionId"], "name": "k3d", "path": str(adapter),
                                       "sha256": digest})
        self.room("register-target", {"sessionId": admin["sessionId"], "target": {
            "id": "spine", "fingerprint": "v1", "adapter": "k3d",
            "resources": [{"kind": "key", "identity": "k3d-cluster:spine", "mode": "exclusive"}],
            "config": {"stateFile": str(self.tmp / "k3d-world"), "provider": "k3d", "k3d": {"name": "spine"}},
            "state": {}}})
        self.room("leave", {"sessionId": admin["sessionId"]})
        registry = json.loads(self.registry.read_text())
        registry["resources"].append({"key": "k3d:clusters", "mode": "turn", "target": "spine", "rules": [
            {"id": "k3d-lifecycle", "mode": "deny", "all": [r"\bk3d\s+cluster\s+(?:start|stop)\b"],
             "registered": {"provider": "k3d", "fields": ["config.k3d.name"],
                            "capture": r"\bcluster\s+(?:start|stop)\s+(?P<name>\S+)", "default": "k3s-default",
                            "opaque": r"\s(?:-a|--all)\b", "otherwise": "ask"},
             "message": "request and activate the target instead"}]})
        self.registry.write_text(json.dumps(registry))

    def test_registered_target_denies_and_unregistered_asks(self):
        self.register_k3d_target()
        self.assertIn("do not run this yourself", self.denied("k3d cluster start spine"))
        self.assertIn("approval prompt", self.denied("k3d cluster start scratch"))
        self.assertIn("do not run this yourself", self.denied("k3d cluster stop --all"))

    def test_unreadable_policy(self):
        registry = json.loads(self.registry.read_text())
        next(r for r in registry["resources"] if r["key"] == "net:lan")["rules"][0]["unreadable"] = "deny"
        self.registry.write_text(json.dumps(registry))
        self.claim("s-1", "docker:gateway")
        (self.root / "state.json").write_text("{corrupt")
        self.assertIn("cannot be checked", self.denied("uci commit network"))
        self.assertIn("unchecked", self.hook("docker restart gateway")["systemMessage"])

    def test_copilot_payload_and_retry(self):
        payload = {"sessionId": "cp-1", "toolName": "bash",
                   "toolArgs": json.dumps({"command": "uci commit network"})}
        env = {**self.env, "COPILOT_HOOK_DEPTH": "1"}
        def run():
            done = subprocess.run([sys.executable, str(GUARD), "pre-tool"], input=json.dumps(payload),
                                  capture_output=True, text=True, env=env)
            return json.loads(done.stdout) if done.stdout.strip() else None
        first = run()
        self.assertEqual(first["permissionDecision"], "deny")
        self.assertIsNone(run(), "a strict rule allows one retry for Copilot, whose subagent ids never match")

    def test_registry_fragments(self):
        fragments = self.tmp / "registry.d"
        fragments.mkdir()
        (fragments / "extra.json").write_text(json.dumps({"resources": [
            {"key": "printer:office", "rules": [{"id": "printer-reset", "all": [r"\bprinter-reset\b"]}]}]}))
        plugin = self.tmp / "plugin-cache"
        for version in ("0.9.0", "0.10.0"):
            (plugin / version).mkdir(parents=True)
            (plugin / version / "registry.json").write_text(json.dumps({"resources": [
                {"key": f"plugin:{version}", "rules": [{"id": f"plugin-{version}", "all": [r"\bplugin-thing\b"]}]}]}))
        self.write_registry(include=[str(plugin / "*" / "registry.json")])
        self.assertIn("printer:office", self.denied("printer-reset now"))
        self.assertIn("plugin:0.10.0", self.denied("plugin-thing go", session="b"), "the newest include match wins")


if __name__ == "__main__":
    unittest.main()
