"""Tests for scripts/guard.py.

Most tests call the guard in-process with the ledger reader patched to return canned
states, so they need no engine. The few that run the coordinator are marked and skip
until the engine speaks schema 3.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HOOKS = SCRIPTS.parent / "hooks"
GUARD = SCRIPTS / "guard.py"
COORDINATOR = SCRIPTS / "resource_room.py"
sys.path.insert(0, str(SCRIPTS))

import guard  # noqa: E402
import ledger_registry  # noqa: E402

ENGINE_READY = "adopt" in "".join(
    p.read_text(encoding="utf-8") for p in (SCRIPTS / "resource_room.py", SCRIPTS / "resource_room_operations.py"))

# Pattern probe verdicts are cached by pattern, so every test can share one folder.
PROBE_CACHE = str(Path(tempfile.gettempdir()) / "resource-guard-test-probe")
CLUSTER_VERBS = r"\bk3d\s+cluster\s+(?:start|stop|delete|edit)\b"
REGISTRY = {
    "version": 2,
    "ignore": [r"^\s*git\s+commit\b"],
    "pools": [{"name": "local-stack", "kind": "instance", "size": 1, "max": 4}],
    "types": [{"type": "k3d-cluster", "parts": [{"name": "name"}], "pool": "local-stack"},
              {"type": "deploy-env", "parts": [{"name": "name"}]}],
    "resources": [
        {"key": "docker:gateway", "why": "test gateway", "ambient": True,
         "rules": [{"id": "gateway-restart", "all": [r"\bdocker\s+restart\b", r"\bgateway\b"],
                    "none": [r"^\s*ssh\b"]}]},
        {"key": "net:lan", "rules": [{"id": "lan-commit", "strict": True, "all": [r"\buci\s+commit\b"]}]},
        {"key": "host:docker", "contains": ["docker:gateway"],
         "rules": [{"id": "docker-quit", "all": [r"quit app \"?Docker"]}]},
        {"key": "ha:core", "rules": [{"id": "ha-restart", "tool": r"mcp__.*__restart_ha"}]},
        {"key": "stack:app", "rules": [
            {"id": "app-start", "mode": "deny", "all": [r"\bstart-app-stack\b"],
             "message": "The app stack is started by its own tool."}]},
        {"key": "docker:index", "rules": [{"id": "index-restart", "all": [r"\bdocker\s+restart\b", r"\bindex\b"]}]},
        {"key": "nas:box", "rules": [{"id": "nas-reboot", "strict": True,
                                      "all": [r"\bssh\s+box\b", r"\breboot\b"]}]},
        {"key": "browser:bridge", "rules": [{"id": "bridge-pipe-kill", "scope": "command",
                                             "all": [r"\bpgrep\b.*bridge.*\|\s*xargs\s+kill\b"]}]},
        {"key": "k3d-cluster:", "why": "a shared local cluster", "rules": [
            {"id": "cluster-lifecycle", "all": [CLUSTER_VERBS],
             "instance": {"type": "k3d-cluster", "args_after": r"\bcluster\s+(?:start|stop|delete|edit)\b",
                          "default": {"name": "k3s-default"}, "opaque": r"\s(?:-a|--all)\b",
                          "otherwise": "ask", "started": True}},
            {"id": "cluster-create", "mode": "ask", "all": [r"\bk3d\s+cluster\s+create\b"],
             "message": "creates a cluster the ledger does not track"},
            {"id": "cluster-report", "mode": "use", "all": [r"\bk3d-report\b"],
             "instance": {"type": "k3d-cluster", "args_after": r"\bk3d-report\b"}},
            {"id": "cluster-images", "all": [r"\bk3d\s+image\s+import\b"],
             "instance": {"type": "k3d-cluster", "flags": {"name": ["-c", "--cluster"]},
                          "default": {"name": "k3s-default"}, "subkey": "images"}},
            {"id": "cluster-nodes", "all": [r"\bk3d\s+node\s+stop\b"],
             "instance": {"type": "k3d-cluster", "capture": r"(?P<name>k3d-\S+)", "capture_all": True,
                          "strip": {"name": "k3d-"}, "map": {"name": {"main": "default"}},
                          "otherwise": "deny"}},
            {"id": "cluster-named", "all": [r"\bk3d-named\b"],
             "instance": {"type": "k3d-cluster", "capture": r"--name[= ](?P<name>[^\s\"']+)"}},
        ]},
        {"key": "deploy-env:", "rules": [
            {"id": "deploy-cwd", "all": [r"\bmake\s+deploy\b"],
             "instance": {"type": "deploy-env", "cwd": r"(?P<name>[^/\\]+)$"}},
            {"id": "deploy-flag", "all": [r"\bdeployctl\b"],
             "instance": {"type": "deploy-env", "flags": {"name": ["-e", "--environment"]}}},
            {"id": "deploy-fixed", "all": [r"\bdeploy-prod\b"],
             "instance": {"type": "deploy-env", "fixed": {"name": "production"}}},
        ]},
    ],
}


class GuardTestCase(unittest.TestCase):
    """Writes a registry per test and points the environment at it."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="guard-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger = self.tmp / "ledger"
        self.registry_file = self.tmp / "registry.json"
        self.write_registry()
        self.env = {**os.environ, "RESOURCE_COORDINATION_REGISTRY": str(self.registry_file),
                    "RESOURCE_LEDGER_ROOT": str(self.ledger), "TMPDIR": str(self.tmp), "TEMP": str(self.tmp),
                    "TMP": str(self.tmp)}
        for name in ("CLAUDE_PLUGIN_ROOT", "RESOURCE_LEDGER_INTERACTIVE", "RESOURCE_GUARD_SHADOW"):
            self.env.pop(name, None)
        self.env["RESOURCE_GUARD_CACHE"] = PROBE_CACHE
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        tempdir = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def write_registry(self, **extra):
        data = json.loads(self.registry_file.read_text()) if self.registry_file.exists() else dict(
            json.loads(json.dumps(REGISTRY)), log=str(self.tmp / "guard.log"))
        data.update(extra)
        self.registry_file.write_text(json.dumps(data))

    def add_resource(self, resource):
        data = json.loads(self.registry_file.read_text())
        data["resources"].append(resource)
        self.registry_file.write_text(json.dumps(data))

    def log_entries(self):
        path = self.tmp / "guard.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def run_guard(self, payload, event="pre-tool", env=None):
        done = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload), capture_output=True,
                              text=True, env=env or self.env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(GUARD), *args], capture_output=True, text=True, env=self.env,
                              timeout=30)


class SubprocessTest(GuardTestCase):
    """The hook as the client runs it, against a missing ledger (no engine involved)."""

    def hook(self, command=None, session="s-1", tool="Bash", tool_input=None, event="pre-tool", cwd=None):
        payload = {"session_id": session, "tool_name": tool,
                   "tool_input": tool_input if tool_input is not None else {"command": command}}
        if cwd:
            payload["cwd"] = cwd
        return self.run_guard(payload, event)

    def denied(self, *args, **kwargs):
        result = self.hook(*args, **kwargs)
        if result and "hookSpecificOutput" in result:
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
            return result["hookSpecificOutput"]["permissionDecisionReason"]
        return None

    def test_no_registry_is_a_no_op(self):
        self.registry_file.unlink()
        self.assertIsNone(self.hook("docker restart gateway"))

    def test_unrelated_and_ignored_parts_pass(self):
        self.assertIsNone(self.hook("docker ps"))
        self.assertIsNone(self.hook("git commit -m 'docker restart gateway'"))
        self.assertIsNone(self.hook("python3 /x/resource_room.py --action claim --request-json '{}'"))

    def test_chained_parts_are_judged_separately(self):
        self.assertIsNotNone(self.denied("git commit -m fix && docker restart gateway", session="a"))
        self.assertIsNotNone(self.denied("echo resource_room.py; docker restart gateway", session="b"))
        self.assertIsNotNone(self.denied("docker restart gateway && ssh nas uptime", session="d"))
        self.assertIsNone(self.hook("ssh nas 'docker restart gateway'", session="e"))

    def test_cwd_counts_as_context(self):
        self.assertIsNotNone(self.denied("docker restart", session="a", cwd="/srv/gateway"))
        self.assertIsNotNone(self.denied("cd /srv/gateway && docker restart", session="b"))
        self.assertIsNone(self.hook("docker restart", session="c", cwd="/srv/other"))

    def test_unclaimed_change_is_denied_and_retry_is_per_command(self):
        reason = self.denied("docker restart gateway")
        self.assertIn("docker:gateway", reason)
        self.assertIn("session messaging", reason)
        self.assertIn('"clientSession": "s-1"', reason)
        self.assertNotIn("--action recover", reason)
        self.assertIsNone(self.denied("docker restart gateway"), "an identical retry passes once")
        self.assertIsNotNone(self.denied("docker restart gateway"), "the retry is used up")
        self.assertIsNotNone(self.denied("docker restart gateway --time 5"), "another command is judged afresh")
        self.assertFalse(self.ledger.exists(), "the guard must never create the ledger root")

    def test_strict_and_deny_rules_never_get_a_retry(self):
        self.assertIsNotNone(self.denied("uci commit network"))
        self.assertIsNotNone(self.denied("uci commit network"))
        reason = self.denied("start-app-stack")
        self.assertIn("started by its own tool", reason)
        self.assertIn("do not run this command yourself", reason)
        self.assertIsNotNone(self.denied("start-app-stack"))

    def test_instance_rules_get_no_retry_allowance(self):
        self.assertIsNotNone(self.denied("k3d cluster stop spine"))
        self.assertIsNotNone(self.denied("k3d cluster stop spine"))

    def test_mcp_tool_rule(self):
        self.assertIsNotNone(self.denied(tool="mcp__mcpx__hass-mcp__restart_ha", tool_input={}))
        self.assertIsNone(self.hook(tool="mcp__mcpx__hass-mcp__get_entity", tool_input={"entity_id": "x"}))

    def test_broken_registry_fails_open(self):
        self.registry_file.write_text("{not json")
        result = self.hook("uci commit network")
        self.assertNotIn("hookSpecificOutput", result)
        self.assertIn("skipped", result["systemMessage"])

    def test_v1_turn_rule_fails_open_with_the_migration_message(self):
        self.registry_file.write_text(json.dumps({"version": 1, "resources": [
            {"key": "stack:app", "rules": [{"id": "t", "mode": "holder", "all": ["x"]}]}]}))
        self.assertIn("Turn rules", self.hook("x")["systemMessage"])
        done = self.run_cli("validate")
        self.assertEqual(done.returncode, 1)
        self.assertIn("references/registry.md", done.stdout)

    def test_missing_session_id_fails_open(self):
        self.assertIn("no session id", self.hook("docker restart gateway", session="")["systemMessage"])

    def test_check_lists_matches_and_names(self):
        self.assertIn("gateway-restart: claim docker:gateway", self.run_cli("check", "docker restart gateway").stdout)
        self.assertIn("cluster-lifecycle: claim k3d-cluster:spine", self.run_cli("check", "k3d cluster stop spine").stdout)
        self.assertIn("k3d-cluster: (unspelled)", self.run_cli("check", "k3d cluster stop --all").stdout)

    def test_validate_reports_registry_errors(self):
        data = json.loads(self.registry_file.read_text())
        data["resources"].append({"key": "x:y", "contains": ["missing:key"],
                                  "rules": [{"id": "gateway-restart", "all": ["("]}]})
        self.registry_file.write_text(json.dumps(data))
        done = self.run_cli("validate")
        self.assertEqual(done.returncode, 1)
        for text in ("duplicate rule id", "contains unknown key missing:key", "pattern"):
            self.assertIn(text, done.stdout)
        self.assertIn("skipped", self.hook("docker restart gateway")["systemMessage"])

    def test_validate_merges_a_fragment_and_reports_it(self):
        fragments = self.tmp / "registry.d"
        fragments.mkdir()
        (fragments / "broker.json").write_text(json.dumps({
            "types": [{"type": "message-broker", "parts": [{"name": "name"}]}],
            "resources": [{"key": "message-broker:", "rules": [{"id": "stop", "all": [r"\bbroker\s+stop\b"],
                           "instance": {"type": "message-broker", "args_after": r"\bstop\b"}}]}]}))
        done = self.run_cli("validate")
        self.assertEqual((done.returncode, done.stdout.strip().startswith("ok:")), (0, True), done.stdout)
        self.assertIn("broker/stop: claim message-broker:main", self.run_cli("check", "broker stop main").stdout)
        self.assertIn("message-broker:main", self.denied("broker stop main"))

    def test_shadow_mode_logs_but_never_enforces(self):
        self.write_registry(shadow=True)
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
        self.assertIn("shadow comparison: 1/2 agree", self.run_cli("report").stdout)

    def test_crashing_and_blocking_references(self):
        for name, body, expected in (("crash.py", "import sys\nsys.stderr.write('boom')\nsys.exit(1)\n", "error:exit 1"),
                                     ("block.py", "import sys\nsys.stderr.write('no')\nsys.exit(2)\n", "deny"),
                                     ("weird.py", "print('[]')\n", "error:output")):
            (self.tmp / name).write_text(body)
            self.write_registry(shadow={"compare": [sys.executable, str(self.tmp / name)]})
            self.hook("uci commit network", session=name)
            self.assertEqual([e for e in self.log_entries() if e.get("shadow")][-1]["reference"], expected)

    def test_environment_cannot_switch_off_enforcement(self):
        self.write_registry(shadow=False)
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "uci commit network"}}
        self.assertIn("deny", json.dumps(self.run_guard(payload, env=dict(self.env, RESOURCE_GUARD_SHADOW="1"))))

    def test_heredoc_to_ssh_is_judged_as_remote(self):
        self.assertIn("nas:box", self.denied("ssh box <<'EOF'\nsudo reboot\nEOF"))
        self.assertIsNone(self.hook("ssh box <<'EOF'\nuptime\nEOF", session="b"))

    def test_continuations_comments_and_subshells(self):
        self.assertIsNotNone(self.denied("docker \\\nrestart gateway", session="a"))
        self.assertIsNotNone(self.denied("grep x f # it's fine\ndocker restart gateway", session="b"))
        self.assertIsNotNone(self.denied("(cd /srv/gateway && docker restart)", session="c"))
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

    def test_suggested_coordinator_command_is_not_judged(self):
        reason = self.denied("docker restart gateway")
        join = next(line for line in reason.splitlines() if "--action join" in line)
        join = join.replace("<what you are about to do>", "docker restart gateway to load config")
        self.assertIsNone(self.hook(join, session="z"))

    def test_ignored_command_that_writes_a_file_is_judged(self):
        self.add_resource({"key": "config:guard", "rules": [
            {"id": "guard-config", "strict": True, "tool": "Bash|Edit|Write",
             "all": [r"registry(?:\.json|\.d/)|\.resource-ledger/"]}]})
        data = json.loads(self.registry_file.read_text())
        data["ignore"].append(r"^\s*(?:echo|cat|printf)\b")
        self.registry_file.write_text(json.dumps(data))
        self.assertIsNotNone(self.denied("echo '{}' > ~/.config/x/registry.d/x.json"))
        self.assertIsNotNone(self.denied("cat > ~/.resource-ledger/state.json <<< '{'", session="b"))
        self.assertIsNone(self.hook("echo registry.d is a folder", session="c"))
        self.assertIsNotNone(self.denied(tool="Write", tool_input={"file_path": "/x/registry.json", "content": "{}"},
                                         session="d"))

    def test_trailing_substitution_in_an_ignored_command_is_judged(self):
        data = json.loads(self.registry_file.read_text())
        data["ignore"].append(r"^\s*(?:echo|ls|cat)\b")
        self.registry_file.write_text(json.dumps(data))
        self.assertIsNotNone(self.denied("echo $(docker restart gateway)"))
        self.assertIsNotNone(self.denied("cat <(docker restart gateway)", session="b"))

    def test_bad_fragment_is_skipped_and_ids_are_namespaced(self):
        fragments = self.tmp / "registry.d"
        fragments.mkdir()
        (fragments / "broken.json").write_text("{nope")
        (fragments / "work.json").write_text(json.dumps({"ignore": [r"^\s*cat\b"], "resources": [
            {"key": "stack:work", "rules": [{"id": "work-thing", "all": [r"\bwork-thing\b"]}]}]}))
        self.assertIn("docker:gateway", self.denied("docker restart gateway"), "the base registry still works")
        self.assertIn("stack:work", self.denied("work-thing now", session="b"))
        self.assertNotIn("hookSpecificOutput", self.hook("cat work-thing.log", session="c") or {},
                         "a fragment's ignore applies to its rules")
        self.assertIsNotNone(self.denied("cat x; docker restart gateway", session="d"),
                             "but never to other resources' rules")
        logged = [e for e in self.log_entries() if e.get("event") == "fragment-skipped"]
        self.assertTrue(logged and "broken.json" in logged[0]["problem"])
        self.assertIn("work/work-thing", self.run_cli("check", "work-thing").stdout)

    def test_include_and_relative_include(self):
        plugin = self.tmp / "plugin-cache"
        for version in ("0.9.0", "0.10.0"):
            (plugin / version).mkdir(parents=True)
            (plugin / version / "registry.json").write_text(json.dumps({"resources": [
                {"key": f"plugin:{version}", "rules": [{"id": f"plugin-{version}", "all": [r"\bplugin-thing\b"]}]}]}))
        (self.tmp / "frag").mkdir()
        (self.tmp / "frag" / "a.json").write_text(json.dumps({"resources": [
            {"key": "rel:thing", "rules": [{"id": "rel-thing", "all": [r"\brel-thing\b"]}]}]}))
        self.write_registry(include=[str(plugin / "*" / "registry.json"), "frag/*.json"])
        self.assertIn("plugin:0.10.0", self.denied("plugin-thing go"), "the newest include match wins")
        self.assertIn("rel:thing", self.denied("rel-thing go", session="b"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs exist only on POSIX")
    def test_malformed_fragments_never_disable_the_base_rules(self):
        fragments = self.tmp / "registry.d"
        fragments.mkdir()
        for index, text in enumerate(['{"resources":[1]}', '{"resources":[{"key":5}]}', '{"ignore":5,"resources":[]}',
                                      '{"resources":[{"key":"a:f","rules":[{"id":"z","all":"()"}]}]}']):
            (fragments / f"bad{index}.json").write_text(text)
        (fragments / "utf.json").write_bytes(b"\xff\xfe")
        (fragments / "deep.json").write_text("[" * 100000 + "]" * 100000)
        os.mkfifo(fragments / "fifo.json")
        self.assertIn("docker:gateway", self.denied("docker restart gateway"))
        done = self.run_cli("validate")
        self.assertIn("not a regular file", done.stdout)

    def test_malformed_fragments_without_fifos(self):
        fragments = self.tmp / "registry.d"
        fragments.mkdir()
        for index, text in enumerate(['{"resources":[1]}', '{"resources":[{"key":5}]}', '{"ignore":5,"resources":[]}',
                                      '{"resources":[{"key":"a:f","rules":[{"id":"z","all":"()"}]}]}']):
            (fragments / f"bad{index}.json").write_text(text)
        (fragments / "utf.json").write_bytes(b"\xff\xfe")
        (fragments / "deep.json").write_text("[" * 100000 + "]" * 100000)
        self.assertIn("docker:gateway", self.denied("docker restart gateway"))
        self.assertEqual(self.run_cli("validate").returncode, 1)

    def test_backtracking_patterns_are_rejected(self):
        data = json.loads(self.registry_file.read_text())
        data["resources"][0]["rules"][0]["all"].append(r"^(\s*\S*)*$Z")
        self.registry_file.write_text(json.dumps(data))
        self.assertIn("backtracks exponentially", self.run_cli("validate").stdout)

    def test_guard_key_silences_another_plugins_copy(self):
        self.write_registry(guard="acme-resources")
        plugin = self.tmp / "plugin"
        (plugin / ".claude-plugin").mkdir(parents=True)
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "uci commit network"}}
        for name, expected in (("other-plugin", None), ("acme-resources", "deny")):
            (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}))
            result = self.run_guard(payload, env=dict(self.env, CLAUDE_PLUGIN_ROOT=str(plugin)))
            self.assertEqual(result and result["hookSpecificOutput"]["permissionDecision"], expected, name)
        self.assertIsNone(self.run_guard(payload), "no plugin root means the skill's own name, which differs")
        self.write_registry(guard="resource-coordination")
        self.assertIsNotNone(self.run_guard(payload))
        self.assertIsNone(self.run_guard({"session_id": "s-1", "event": "end"}, event="session-end"))

    def test_environment_cannot_make_unattended_calls_ask(self):
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "k3d cluster create dev"},
                   "transcript_path": "/tmp/t.jsonl"}
        ask = self.run_guard(payload)["hookSpecificOutput"]
        self.assertEqual(ask["permissionDecision"], "ask")
        self.assertEqual(self.run_guard(payload)["permissionDecision"], "ask", "Copilot reads the top-level shape")
        denied = self.run_guard(payload, env=dict(self.env, RESOURCE_LEDGER_INTERACTIVE="0"))
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_redaction(self):
        for secret, text in [("abc123def456", "curl -H 'Authorization: Bearer abc123def456' x"),
                             ("hunter2", "curl -u admin:hunter2 x"), ("hunter2", "redis-cli -a hunter2"),
                             ("s3cr3t", "curl -H 'X-Auth-Token: s3cr3t' x"), ("pw", "git clone https://me:pw@host/r")]:
            self.assertNotIn(secret, guard.redact(text), text)
        for kept in ["docker compose -p playwright down", "docker restart " + "a1" * 32]:
            self.assertEqual(guard.redact(kept), kept)


def state(claims=(), instances=(), requests=()):
    return {"schema": 3, "sessions": [
        {"id": "S1", "clientSession": "s-1", "purpose": "mine", "left": None},
        {"id": "S2", "clientSession": "s-2", "purpose": "tuning the mesh", "left": None},
        {"id": "S3", "clientSession": "s-1", "purpose": "second room", "left": None}],
        "claims": list(claims), "requests": list(requests), "instances": list(instances)}


def claim(key, mode="exclusive", owner="S1", status="held", cid="C1", busy=False):
    return {"id": cid, "owner": owner, "roomId": "R1", "kind": "claim", "state": status, "busy": busy,
            "created": "2026-01-01T00:00:00Z", "purpose": "p",
            "resources": [{"kind": "key", "identity": key, "mode": mode}]}


def running(key):
    return {"key": key, "type": key.split(":")[0], "pool": "local-stack", "state": "running", "source": "managed"}


class EvaluateTest(GuardTestCase):
    """The decision logic with canned ledger states."""

    def decide(self, command, ledger=None, session="s-1", cwd="", tool="Bash", info=None, **payload):
        data = {"session_id": session, "tool_name": tool, "tool_input": {"command": command},
                "transcript_path": "/tmp/t.jsonl", **payload}
        if cwd:
            data["cwd"] = cwd
        registry = ledger_registry.load(self.registry_file)
        with mock.patch.object(guard, "inspect_ledger", return_value=(ledger or state(), info or {}, None)):
            output, record = guard.evaluate(registry, data)
        return output, record

    def verdict(self, command, ledger=None, **kwargs):
        output, _ = self.decide(command, ledger, **kwargs)
        if not output:
            return "allow", ""
        specific = output["hookSpecificOutput"]
        return specific["permissionDecision"], specific["permissionDecisionReason"]

    def keys(self, rule_id, command, cwd=""):
        registry = ledger_registry.load(self.registry_file)
        found = [m for m in guard.matching_rules(registry, "Bash", {"command": command}, cwd) if m.rule.id == rule_id]
        self.assertTrue(found, f"{rule_id} did not match {command!r}")
        return guard.rule_needs(registry, found[0].rule, found)

    # Coverage ------------------------------------------------------------

    def test_claim_allows_and_release_denies_again(self):
        self.assertEqual(self.verdict("docker restart gateway", state([claim("docker:gateway")]))[0], "allow")
        self.assertEqual(self.verdict("docker restart gateway", state())[0], "deny")

    def test_my_other_ledger_session_counts(self):
        self.assertEqual(self.verdict("uci commit network", state([claim("net:lan", owner="S3")]))[0], "allow")

    def test_holder_is_named_and_orphans_are_adoptable(self):
        held = state([claim("net:lan", owner="S2")])
        reason = self.verdict("uci commit network", held)[1]
        self.assertIn("tuning the mesh", reason)
        orphan = state([claim("net:lan", owner="S2", status="orphaned", cid="C9")])
        decision, reason = self.verdict("uci commit network", orphan, info={"alive": {"S2": False}})
        self.assertEqual(decision, "deny")
        self.assertIn("adoptable, claim C9", reason)
        self.assertIn("[its session is gone]", reason)
        self.assertIn("--action adopt", reason)
        busy = state([claim("net:lan", owner="S2", status="orphaned", busy=True)])
        self.assertIn("its processes still run", self.verdict("uci commit network", busy)[1])

    def test_orphaned_claim_is_not_access_but_attention_is(self):
        self.assertEqual(self.verdict("uci commit network", state([claim("net:lan", status="orphaned")]))[0], "deny")
        self.assertEqual(self.verdict("uci commit network", state([claim("net:lan", status="attention")]))[0], "allow")

    def test_shared_claim_does_not_allow_a_change_and_gets_advice(self):
        decision, reason = self.verdict("uci commit network", state([claim("net:lan", mode="shared")]))
        self.assertEqual(decision, "deny")
        self.assertIn("only a shared claim", reason)

    def test_suspended_claim_is_not_access_but_the_freeze_claim_is(self):
        frozen = {"roomId": "R1", "generation": 1, "freezeClaimId": "F1"}
        ledger = state([dict(claim("docker:gateway"), suspendedBy=frozen)])
        decision, reason = self.verdict("docker restart gateway", ledger)
        self.assertEqual(decision, "deny")
        self.assertIn("suspended by a frozen barrier", reason)
        freeze = dict(claim("docker:gateway", cid="F1"), kind="freeze", suspendedBy=None)
        self.assertEqual(self.verdict("docker restart gateway", state([freeze]))[0], "allow")

    def test_attention_claim_advice_is_release_with_resolved(self):
        ledger = state([claim("docker:gateway", owner="S2", status="attention")])
        reason = self.verdict("docker restart gateway", ledger)[1]
        self.assertIn("`release`s it with `resolved`", reason)
        self.ledger.mkdir()
        (self.ledger / "state.json").write_text("{}")
        with mock.patch.object(guard, "inspect_ledger", return_value=(ledger, {}, None)), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            guard.status()
        self.assertIn("`release` with `resolved`", out.getvalue())
        self.assertNotIn("`leave`", out.getvalue())

    def test_use_accepts_shared(self):
        self.assertEqual(self.verdict("k3d-report spine", state([claim("k3d-cluster:spine", mode="shared")]))[0],
                         "allow")
        self.assertEqual(self.verdict("k3d-report spine", state())[0], "deny")

    def test_parent_claim_covers_what_it_contains(self):
        self.assertEqual(self.verdict("docker restart gateway", state([claim("host:docker")]))[0], "allow")
        decision, reason = self.verdict('osascript -e \'quit app "Docker"\'', state([claim("docker:gateway")]))
        self.assertEqual(decision, "deny")
        self.assertIn("host:docker", reason)

    def test_other_sessions_claim_does_not_count(self):
        self.assertEqual(self.verdict("uci commit network", state([claim("net:lan", owner="S2")]))[0], "deny")

    def test_deny_rule_never_passes(self):
        decision, reason = self.verdict("start-app-stack", state([claim("stack:app")]))
        self.assertEqual(decision, "deny")
        self.assertIn("started by its own tool", reason)

    # Instance names ------------------------------------------------------

    def test_instance_from_positional_and_default(self):
        self.assertEqual(self.keys("cluster-lifecycle", "k3d cluster stop spine"), (["k3d-cluster:spine"], []))
        self.assertEqual(self.keys("cluster-lifecycle", "k3d cluster start"), (["k3d-cluster:k3s-default"], []))
        self.assertEqual(self.keys("cluster-lifecycle", "k3d cluster stop a b"),
                         (["k3d-cluster:a", "k3d-cluster:b"], []))
        self.assertEqual(self.keys("cluster-lifecycle", "k3d cluster stop --timeout=5 spine"),
                         (["k3d-cluster:spine"], []))

    def test_command_words_are_normalised(self):
        for command in ('& "C:\\Program Files\\k3d\\k3d.exe" cluster stop spine', "/usr/local/bin/k3d cluster stop spine",
                        "'k3d.cmd' cluster stop spine", "K3D.PS1 cluster stop spine"):
            self.assertEqual(self.keys("cluster-lifecycle", command), (["k3d-cluster:spine"], []), command)

    def test_redirections_are_not_names(self):
        for command in ("k3d cluster stop spine 2>/dev/null", "k3d cluster stop spine>out.txt",
                        "k3d cluster stop spine >> log 2>&1", "k3d cluster stop 2>err.log spine"):
            self.assertEqual(self.keys("cluster-lifecycle", command), (["k3d-cluster:spine"], []), command)

    def test_instance_from_flags(self):
        self.assertEqual(self.keys("cluster-images", "k3d image import x.tar -c spine"),
                         (["k3d-cluster:spine/images"], []))
        self.assertEqual(self.keys("cluster-images", "k3d image import x.tar --cluster=spine"),
                         (["k3d-cluster:spine/images"], []))
        self.assertEqual(self.keys("cluster-images", "k3d image import x.tar -c a -c b"),
                         (["k3d-cluster:a/images", "k3d-cluster:b/images"], []))
        self.assertEqual(self.keys("cluster-images", "k3d image import x.tar"),
                         (["k3d-cluster:k3s-default/images"], []), "default after flags")

    def test_instance_from_capture_with_strip_and_map(self):
        self.assertEqual(self.keys("cluster-nodes", "k3d node stop k3d-spine-server-0"),
                         (["k3d-cluster:spine-server-0"], []))
        self.assertEqual(self.keys("cluster-nodes", "k3d node stop k3d-main k3d-MAIN k3d-other"),
                         (["k3d-cluster:default", "k3d-cluster:other"], []), "map is case-insensitive and dedupes")
        self.assertEqual(self.keys("cluster-named", "k3d-named --name='two words'"), ([], ["k3d-cluster:"]),
                         "a capture that does not match leaves the name unknown")
        self.assertEqual(self.keys("cluster-named", "k3d-named --name spine"), (["k3d-cluster:spine"], []))

    def test_instance_from_cwd_and_fixed(self):
        self.assertEqual(self.keys("deploy-cwd", "make deploy", cwd="/work/staging"), (["deploy-env:staging"], []))
        self.assertEqual(self.keys("deploy-cwd", "cd ../prod && make deploy", cwd="/work/staging"),
                         (["deploy-env:prod"], []))
        self.assertEqual(self.keys("deploy-fixed", "deploy-prod"), (["deploy-env:production"], []))

    def test_unnamed_instance_is_unspelled(self):
        self.assertEqual(self.keys("deploy-flag", "deployctl run"), ([], ["deploy-env:"]))
        self.assertEqual(self.keys("deploy-flag", "deployctl -e $ENV"), ([], ["deploy-env:"]))
        self.assertEqual(self.keys("cluster-lifecycle", 'k3d cluster stop "unterminated'), ([], ["k3d-cluster:"]))
        self.assertEqual(self.keys("cluster-lifecycle", "k3d cluster stop *"), ([], ["k3d-cluster:"]))

    def test_every_named_instance_needs_cover(self):
        both = state([claim("k3d-cluster:a")], [running("k3d-cluster:a"), running("k3d-cluster:b")])
        decision, reason = self.verdict("k3d cluster stop a b", both)
        self.assertEqual(decision, "deny")
        self.assertIn("k3d-cluster:b", reason)
        self.assertNotIn('"identity": "k3d-cluster:a"', reason)
        both = state([claim("k3d-cluster:a"), claim("k3d-cluster:b", cid="C2")],
                     [running("k3d-cluster:a"), running("k3d-cluster:b")])
        self.assertEqual(self.verdict("k3d cluster stop a b", both)[0], "allow")

    def test_subkey_is_covered_by_its_parent_but_not_the_reverse(self):
        self.assertEqual(self.verdict("k3d image import x.tar -c spine",
                                      state([claim("k3d-cluster:spine")]))[0], "allow")
        self.assertEqual(self.verdict("k3d image import x.tar -c spine",
                                      state([claim("k3d-cluster:spine/images")]))[0], "allow")
        self.assertEqual(self.verdict("k3d cluster stop spine", state([claim("k3d-cluster:spine/images")],
                                      [running("k3d-cluster:spine")]))[0], "deny")

    def test_opaque_needs_the_type_root_else_otherwise(self):
        decision, reason = self.verdict("k3d cluster stop --all", state([claim("k3d-cluster:spine")]))
        self.assertEqual(decision, "ask", "otherwise: ask")
        self.assertIn("does not spell out", reason)
        root = state([claim("k3d-cluster:")])
        self.assertEqual(self.verdict("k3d cluster stop --all", root)[0], "allow", "started is not judged for roots")
        self.assertEqual(self.verdict("k3d cluster stop -a", root)[0], "allow")
        decision, reason = self.verdict("k3d node stop k3d-$NAME", state([claim("k3d-cluster:spine")]))
        self.assertEqual(decision, "deny", "otherwise: deny")
        self.assertIn("`k3d-cluster:`", reason)
        self.assertEqual(self.verdict("k3d node stop k3d-$NAME", root)[0], "allow")
        data = json.loads(self.registry_file.read_text())
        rule = data["resources"][-2]["rules"][0]
        rule["instance"]["otherwise"] = "allow"
        self.registry_file.write_text(json.dumps(data))
        self.assertEqual(self.verdict("k3d cluster stop --all", state())[0], "allow")

    def test_root_claim_covers_named_instances(self):
        root = state([claim("k3d-cluster:")], [running("k3d-cluster:spine")])
        self.assertEqual(self.verdict("k3d cluster stop spine", root)[0], "allow")

    def test_started_requires_a_recorded_instance(self):
        held = [claim("k3d-cluster:spine")]
        decision, reason = self.verdict("k3d cluster start spine", state(held))
        self.assertEqual(decision, "deny")
        self.assertIn("--action start", reason)
        self.assertIn('"instance": "k3d-cluster:spine"', reason)
        self.assertNotIn("--action claim", reason, "already claimed: only the start is missing")
        self.assertEqual(self.verdict("k3d cluster start spine", state(held, [running("k3d-cluster:spine")]))[0],
                         "allow")
        self.assertEqual(self.verdict("k3d cluster start spine", state(held, [running("k3d-cluster:other")]))[0],
                         "deny")
        keyed = state(held)
        keyed["instances"] = {"k3d-cluster:spine": {"state": "running"}}
        self.assertEqual(self.verdict("k3d cluster start spine", keyed)[0], "allow", "a mapping works too")

    def test_deny_text_for_an_unclaimed_instance(self):
        decision, reason = self.verdict("k3d cluster stop spine")
        self.assertEqual(decision, "deny")
        self.assertIn("a shared local cluster", reason)
        self.assertIn('"identity": "k3d-cluster:spine", "mode": "exclusive"', reason)
        self.assertIn('"clientSession": "s-1"', reason)
        self.assertIn("--action start", reason)
        self.assertNotIn("passes once", reason)

    def test_ask_prompts_when_attended(self):
        decision, reason = self.verdict("k3d cluster create dev")
        self.assertEqual(decision, "ask")
        self.assertIn("creates a cluster the ledger does not track", reason)
        self.assertEqual(self.verdict("k3d cluster create dev", transcript_path="/tmp/t.jsonl")[0], "ask")

    # Unattended ----------------------------------------------------------

    def test_registry_flag_makes_ask_a_deny(self):
        self.write_registry(interactive=False)
        decision, reason = self.verdict("k3d cluster create dev")
        self.assertEqual(decision, "deny")
        self.assertIn("unattended", reason)

    def test_environment_variable_makes_ask_a_deny(self):
        with mock.patch.dict(os.environ, {"RESOURCE_LEDGER_INTERACTIVE": "0"}):
            self.assertEqual(self.verdict("k3d cluster create dev")[0], "deny")
        with mock.patch.dict(os.environ, {"RESOURCE_LEDGER_INTERACTIVE": "1"}):
            self.assertEqual(self.verdict("k3d cluster create dev")[0], "ask")

    def test_permission_mode_makes_ask_a_deny(self):
        for mode in ("bypassPermissions", "dontAsk"):
            self.assertEqual(self.verdict("k3d cluster create dev", permission_mode=mode)[0], "deny", mode)
        self.assertEqual(self.verdict("k3d cluster create dev", permission_mode="default")[0], "ask")

    def test_copilot_payload_makes_ask_a_deny(self):
        registry = ledger_registry.load(self.registry_file)
        payload = {"sessionId": "cp-1", "toolName": "bash", "toolArgs": json.dumps({"command": "k3d cluster create x"})}
        with mock.patch.object(guard, "inspect_ledger", return_value=(state(), {}, None)):
            output, record = guard.evaluate(registry, payload)
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertEqual(record["client"], "copilot")

    def test_unattended_ask_for_an_opaque_name_denies(self):
        self.write_registry(interactive=False)
        decision, reason = self.verdict("k3d cluster stop --all", state([claim("k3d-cluster:spine")]))
        self.assertEqual(decision, "deny")
        self.assertIn("`k3d-cluster:`", reason, "the deny names the claim that would satisfy it")

    # Ledger problems -----------------------------------------------------

    def test_unreadable_ledger_allows_and_says_so_unless_the_rule_says_otherwise(self):
        data = json.loads(self.registry_file.read_text())
        data["resources"][1]["rules"][0]["unreadable"] = "deny"
        self.registry_file.write_text(json.dumps(data))
        registry = ledger_registry.load(self.registry_file)
        problem = "the resource ledger could not be read (OSError)"
        for command, expected in (("uci commit network", "deny"), ("docker restart gateway", "allow")):
            payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": command}}
            with mock.patch.object(guard, "inspect_ledger", return_value=(None, {}, problem)):
                output, _ = guard.evaluate(registry, payload)
            if expected == "deny":
                self.assertIn("cannot be checked", output["hookSpecificOutput"]["permissionDecisionReason"])
            else:
                self.assertIn("unchecked", output["systemMessage"])

    def test_busy_ledger_denies_instead_of_allowing(self):
        registry = ledger_registry.load(self.registry_file)
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "docker restart gateway"}}
        with mock.patch.object(guard, "inspect_ledger", return_value=(None, {}, "busy: another process holds it")):
            output, record = guard.evaluate(registry, payload)
        self.assertIn("busy", output["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(record["decision"], "deny-busy")

    def test_busy_read_is_retried_once(self):
        busy = (None, {}, "busy: held")
        good = (state(), {}, None)
        with mock.patch.object(guard, "_inspect_once", side_effect=[busy, good]) as once, \
                mock.patch.object(guard.time, "sleep"):
            self.assertEqual(guard.inspect_ledger(self.ledger)[2], None)
        self.assertEqual(once.call_count, 2)

    def test_boot_change_is_explained_without_a_recovery_ritual(self):
        decision, reason = self.verdict("uci commit network", state([claim("net:lan", owner="S2", status="orphaned")]),
                                        info={"bootChanged": True})
        self.assertIn("reboot", reason)
        self.assertNotIn("--action recover", reason)

    def test_missing_ledger_is_an_empty_state_and_requires_ledger_rules_skip(self):
        data = json.loads(self.registry_file.read_text())
        data["resources"].append({"key": "stack:any", "rules": [
            {"id": "any-use", "requires_ledger": True, "all": [r"\buse-any-stack\b"]}]})
        self.registry_file.write_text(json.dumps(data))
        self.assertEqual(guard.inspect_ledger(self.ledger)[1], {"missing": True})
        self.assertEqual(self.verdict("use-any-stack", info={"missing": True})[0], "allow")
        self.assertEqual(self.verdict("use-any-stack", state())[0], "deny")

    def test_status_lists_orphans_and_how_to_adopt(self):
        ledger = state([claim("net:lan", owner="S2", status="orphaned", cid="C7"),
                        claim("docker:gateway", status="attention", cid="C8")], [running("k3d-cluster:spine")])
        info = {"alive": {"S1": True, "S2": False}, "pools": [{"name": "local-stack", "used": 2, "size": 1,
                                                                "over": True}]}
        with mock.patch.object(guard, "inspect_ledger", return_value=(ledger, info, None)), \
                mock.patch("builtins.print") as printed:
            self.assertEqual(guard.status(), 0)
        text = "\n".join(str(call.args[0]) for call in printed.call_args_list)
        for expected in ("[client gone]", "[orphaned]", "[attention]", "--action adopt", "needing attention",
                         "instance k3d-cluster:spine", "pool local-stack: 2/1 used (over capacity)"):
            self.assertIn(expected, text)

    # Session end ---------------------------------------------------------

    def test_session_end_leaves_each_own_session(self):
        calls = []
        ledger = state([claim("net:lan")])
        ledger["sessions"].append({"id": "S4", "clientSession": "s-1", "purpose": "gone", "left": "2026"})
        with mock.patch.object(guard, "inspect_ledger", return_value=(ledger, {}, None)), \
                mock.patch.object(guard, "coordinator", side_effect=lambda root, action, req: calls.append(
                    (action, req)) or "ok"):
            done = guard.session_end({"session_id": "s-1"})
        self.assertEqual(calls, [("leave", {"sessionId": "S1"}), ("leave", {"sessionId": "S3"})])
        self.assertEqual(done, ["leave S1: ok", "leave S3: ok"])

    def test_session_end_in_shadow_mode_changes_nothing(self):
        self.write_registry(shadow=True)
        with mock.patch.object(guard, "inspect_ledger", return_value=(state(), {}, None)), \
                mock.patch.object(guard, "coordinator") as coordinator:
            done = guard.session_end({"session_id": "s-1"})
        coordinator.assert_not_called()
        self.assertEqual(done, ["leave S1: shadow", "leave S3: shadow"])

    def test_session_end_without_a_session_or_ledger_does_nothing(self):
        self.assertEqual(guard.session_end({}), [])
        with mock.patch.object(guard, "inspect_ledger", return_value=(None, {}, "busy: held")):
            self.assertEqual(guard.session_end({"session_id": "s-1"}), ["skipped: busy: held"])

    def test_ledger_command_passes_root_and_registry_explicitly(self):
        command = guard.coordinator_command(Path("/r"), Path("/reg.json"), "inspect")
        self.assertEqual(command[1:], [str(COORDINATOR), "--root", str(Path("/r")), "--registry",
                                       str(Path("/reg.json")), "--action", "inspect"])

    def test_root_precedence(self):
        registry = ledger_registry.load(self.registry_file)
        self.assertEqual(guard.root_path(registry), self.ledger)
        with mock.patch.dict(os.environ):
            os.environ.pop("RESOURCE_LEDGER_ROOT")
            self.assertEqual(guard.root_path(dict(registry, root=str(self.tmp / "from-registry"))),
                             self.tmp / "from-registry")
            self.assertEqual(guard.root_path({}), Path("~/.resource-ledger").expanduser())


@unittest.skipUnless(ENGINE_READY, "the schema 3 engine (adopt action) is not in this tree yet")
class ReadingTest(GuardTestCase):
    """How command text is read: quoting, command position, directories and shells."""

    def matched(self, line, tool="Bash", cwd="", **rule):
        if rule:
            data = json.loads(self.registry_file.read_text())
            data["resources"] = [{"key": "svc:web", "rules": [dict({"id": "r"}, **rule)]}]
            self.registry_file.write_text(json.dumps(data))
        registry = ledger_registry.load(self.registry_file)
        return guard.matching_rules(registry, tool, {"command": line}, cwd)

    def test_quoted_and_heredoc_text_runs_nothing(self):
        rule = {"command": r"docker\s+restart\b"}
        for command in ("echo 'use `docker restart web`'", "grep 'x $(docker restart web)' notes",
                        'grep -r "docker restart" .', "echo docker restart web",
                        "cat <<'EOF'\nrun `docker restart web` or $(docker restart web)\nEOF",
                        'gh pr create --body "$(cat <<\'EOF\'\nit\'s "`docker restart web`"\n\ndocker restart web\nEOF\n)"',
                        "cat <<'EOF' > notes.md\ndocker restart web\nEOF",
                        "command -v docker restart", "x=$(echo docker restart web)"):
            self.assertEqual(self.matched(command, **rule), [], command)

    def test_command_position_sees_through_wrappers(self):
        rule = {"command": [r"docker\s+restart\b"]}
        for command in ("docker restart web", "sudo -u root docker restart web", "gsudo docker.exe restart web",
                        "env A=1 B='x y' docker restart web", "A=1 time nohup winpty docker restart web",
                        "& 'C:\\tools\\docker.exe' restart web", "timeout 30 docker restart web",
                        "bash -lc 'docker restart web'", "pwsh -Command \"docker restart web\"",
                        "cmd /c docker restart web", "if ($x) { docker restart web }",
                        "for c in a; do docker restart $c; done", 'echo "$(docker restart web)"',
                        "echo `docker restart web`", "cat <<EOF\n$(docker restart web)\nEOF",
                        "bash <<'EOF'\ndocker restart web\nEOF"):
            self.assertTrue(self.matched(command, **rule), command)

    def test_command_patterns_are_validated(self):
        with self.assertRaises(ledger_registry.RegistryError):
            self.matched("x", command="(")

    def test_script_path_and_typed_text_stay_visible(self):
        rule = {"all": [r"# script: /srv/stack/tools/reset\.ps1"]}
        self.assertTrue(self.matched("cd /srv/stack && ./tools/reset.ps1 -Force", **rule))
        self.assertTrue(self.matched("sudo tools/reset.ps1", cwd="/srv/stack", **rule))
        self.assertEqual(self.matched("./tools/reset.ps1", cwd="/srv/other", **rule), [])
        self.assertTrue(self.matched("/usr/bin/app stop", all=[r"\bapp\s+stop\s*$"]), "end anchors still work")

    def test_unbalanced_closing_bracket_is_dropped(self):
        self.assertEqual(guard.split_command("x=$(echo a; docker restart web)")[-1], "docker restart web")
        self.assertEqual(guard.split_command("echo $(date)"), ["echo $(date)"])

    def test_powershell_directory_commands_are_tracked(self):
        rule = {"all": [r"\bup\b", r"# cwd: /srv/web$"]}
        for command in ("Set-Location /srv/web; up", "sl -Path '/srv/web'; up", "chdir /srv/web; up",
                        "Push-Location -LiteralPath /srv/web; up", "cd /srv/web; pushd /tmp; popd; up",
                        "cd /srv/web; Push-Location /tmp; Pop-Location; up"):
            self.assertTrue(self.matched(command, "PowerShell", **rule), command)
        self.assertEqual(self.matched("cd /srv/web; pushd /tmp; up", "PowerShell", **rule), [])

    def test_flags_accept_an_equals_sign(self):
        self.assertEqual(guard.flag_values(["-e=a", "--environment=b"], ["-e", "--environment"]), ["a", "b"])

    def test_powershell_continuation_and_quoting(self):
        rule = {"command": r"docker\s+restart\s+web\b"}
        self.assertTrue(self.matched("docker restart `\n  web", "PowerShell", **rule))
        self.assertTrue(self.matched('cd "C:\\repo\\"; docker restart web', "PowerShell", **rule))
        self.assertTrue(self.matched("$x = @'\nit's\n'@\ndocker restart web", "PowerShell", **rule))
        self.assertEqual(self.matched("echo \"`$(docker restart web)\"", "PowerShell", **rule), [])
        self.assertEqual(self.matched("$x = @'\n$(docker restart web)\n'@", "PowerShell", **rule), [])

    def test_windows_path_does_not_swallow_a_bash_line(self):
        rule = {"command": r"docker\s+restart\b"}
        self.assertTrue(self.matched('cd "C:\\repo\\" && docker restart web', **rule))
        self.assertTrue(self.matched('dir "C:\\repo\\" && docker restart "web"', **rule))
        self.assertEqual(self.matched('echo "say \\"hi; docker restart web\\""', **rule), [])

    def test_quoted_value_matches(self):
        self.assertTrue(self.matched('kubectl --context "k3d-dev" delete pod x', all=[r"--context[= ]k3d-dev\b"]))
        self.assertTrue(self.matched('kubectl --context="k3d-dev" delete pod x', all=[r"--context[= ]k3d-dev\b"]))
        self.assertTrue(self.matched("osascript -e 'quit app \"Docker\"'", all=[r'quit app "Docker"']))


class NoticeAndValidateTest(GuardTestCase):
    def hook(self, session):
        return self.run_guard({"session_id": session, "tool_name": "Bash", "tool_input": {"command": "ls"}})

    def test_skipped_fragment_is_reported_once_without_a_match(self):
        (self.tmp / "registry.d").mkdir()
        (self.tmp / "registry.d" / "bad.json").write_text("{nope")
        self.assertIn("registry problem", self.hook("a")["systemMessage"])
        self.assertIsNone(self.hook("a"))
        self.assertIsNotNone(self.hook("b"))

    def test_validate_fails_on_an_include_that_matches_nothing(self):
        self.write_registry(include=["nowhere/*.json"])
        done = self.run_cli("validate")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("matches no file", done.stdout)

    def test_validate_warns_on_a_guard_name_nothing_installed_has(self):
        self.env.update(HOME=str(self.tmp), USERPROFILE=str(self.tmp), CLAUDE_CONFIG_DIR=str(self.tmp / "claude"))
        plugin = self.tmp / "claude" / "plugins" / "cache" / "market" / "other" / "1.0.0"
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / "scripts").mkdir()
        (plugin / "scripts" / "guard.py").write_text("")
        (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "other-plugin"}')
        self.write_registry(guard="other-plugin")
        self.assertNotIn("warning", self.run_cli("validate").stdout)
        self.write_registry(guard="ghost-plugin")
        done = self.run_cli("validate")
        self.assertIn("warning: no installed copy", done.stdout)
        self.assertEqual(done.returncode, 0)

    def test_payload_without_a_transcript_cannot_be_asked(self):
        result = self.run_guard({"session_id": "s", "tool_name": "Bash",
                                 "tool_input": {"command": "k3d cluster create dev"}})
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")


class FollowUpTest(GuardTestCase):
    def resolve(self, command, parts=None, cwd="/w", **cond):
        definition = {"type": "app", "parts": parts or [{"name": "name"}]}
        return guard.resolve_instance({"type": "app", **cond}, definition, command, cwd)

    def test_values_of_flags_are_not_names(self):
        after = r"\bstop\b"
        self.assertEqual(self.resolve("k stop --timeout 60s a", args_after=after, value_flags=["--timeout"]),
                         (["app:a"], False))
        self.assertEqual(self.resolve("k stop -c b a", args_after=after, flags={"name": ["-c"]}), (["app:b"], False))

    def test_attached_short_values_are_opt_in(self):
        for word in ("-eamber", "-e:amber", "-e=amber"):
            self.assertEqual(self.resolve(f"x {word}", flags={"name": ["-e"]}, attached_values=True,
                                          default={"name": "d"}), (["app:amber"], False), word)
        self.assertEqual(self.resolve("x -eamber", flags={"name": ["-e"]}, default={"name": "d"}), (["app:d"], False))

    def test_relative_paths_resolve_against_the_command_directory(self):
        parts, flags = [{"name": "dir", "kind": "path"}], {"dir": ["--project"]}
        here = self.resolve("run --project ../B.AppHost", parts, str(self.tmp / "A"), flags=flags)
        self.assertEqual(here, self.resolve(f"run --project {(self.tmp / 'B.AppHost').as_posix()}", parts, "",
                                            flags=flags))
        self.assertEqual(self.resolve("run --project B", parts, "", flags=flags), ([], True))

    def test_captured_backslash_paths_keep_their_separators(self):
        parts = [{"name": "dir", "kind": "path"}]
        capture = r"""--project (?P<dir>"[^"]*"|'[^']*'|\S+)"""
        here = str(self.tmp / "A")

        def keys(value):
            return self.resolve(f"run --project {value}", parts, here, capture=capture)

        expected = keys("./src/X.AppHost")
        self.assertTrue(expected[0][0].lower().endswith("x.apphost"))
        for value in (".\\src\\X.AppHost", '".\\src\\X.AppHost"', "'.\\src\\X.AppHost'"):
            self.assertEqual(keys(value), expected, value)
        if os.name == "nt":
            absolute = (self.tmp / "B" / "Other.AppHost").as_posix()
            backslashed = absolute.replace("/", "\\")
            for value in (backslashed, f'"{backslashed}"'):
                self.assertEqual(keys(value), keys(absolute), value)

    def test_command_rules_read_names_from_each_matched_command(self):
        data = json.loads(self.registry_file.read_text())
        data["resources"] = [{"key": "deploy-env:", "rules": [{"id": "r", "command": r"up\b", "instance": {
            "type": "deploy-env", "flags": {"name": ["-c"]}, "cwd": r"(?P<name>[^/]+)$"}}]}]
        self.registry_file.write_text(json.dumps(data))
        registry = ledger_registry.load(self.registry_file)

        def keys(command):
            found = guard.matching_rules(registry, "Bash", {"command": command}, "/w/here")
            return guard.rule_needs(registry, found[0].rule, found)[0]

        self.assertEqual(keys('bash -c "cd /srv/x && ./up.sh"'), ["deploy-env:x"])
        self.assertEqual(keys('bash -c "up -c a; up -c b"'), ["deploy-env:a", "deploy-env:b"])
        self.assertEqual(keys("if true; then (timeout 5 up -c a); fi"), ["deploy-env:a"])

    def test_powershell_deny_prints_powershell_commands(self):
        payload = {"session_id": "s", "tool_name": "PowerShell", "transcript_path": "t",
                   "tool_input": {"command": "docker restart gateway"}}
        reason = self.run_guard(payload)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn('& "', reason)
        self.assertIn("--request-file $request", reason)
        self.assertNotIn("--request-json", reason)
        for line in reason.splitlines():
            if line.startswith(("$request", "[IO.File]", '& "')):
                self.assertIsNone(self.run_guard(dict(payload, tool_input={"command": line})), line)

    def test_include_matching_nothing_is_noticed_by_the_hook(self):
        self.write_registry(include=["nowhere/*.json"])
        result = self.run_guard({"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.assertIn("registry problem", result["systemMessage"])

    def test_payload_is_read_as_utf8(self):
        env = {k: v for k, v in self.env.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        payload = {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "docker restart gateway \u00e9"}}
        done = subprocess.run([sys.executable, str(GUARD), "pre-tool"], env=env, capture_output=True, timeout=30,
                              input=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("gateway \u00e9", self.log_entries()[-1]["text"])


class EngineTest(GuardTestCase):
    """The guard and session-end against the real coordinator."""

    def room(self, action, request):
        done = subprocess.run([sys.executable, str(COORDINATOR), "--root", str(self.ledger), "--registry",
                               str(self.registry_file), "--action", action, "--request-json", json.dumps(request)],
                              capture_output=True, text=True, env=self.env, timeout=60)
        return json.loads(done.stdout)

    def test_claim_allows_and_session_end_leaves(self):
        joined = self.room("join", {"purpose": "t", "roomKey": "docker:gateway", "clientSession": "s-1"})
        self.assertTrue(joined["ok"], joined)
        payload = {"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": "docker restart gateway"}}
        self.assertIn("deny", json.dumps(self.run_guard(payload)))
        claimed = self.room("claim", {"sessionId": joined["data"]["sessionId"], "roomId": joined["data"]["roomId"],
                                      "resources": [{"kind": "key", "identity": "docker:gateway",
                                                     "mode": "exclusive"}]})
        self.assertTrue(claimed["ok"], claimed)
        self.assertIsNone(self.run_guard(payload))
        self.run_guard({"session_id": "s-1"}, event="session-end")
        sessions = self.room("inspect", {})["data"]["state"]["sessions"]
        self.assertTrue(all(s["left"] for s in sessions if s.get("clientSession") == "s-1"))


@unittest.skipUnless(shutil.which("sh"), "run-guard.sh needs a POSIX shell")
class RunGuardScriptTest(GuardTestCase):
    def layout(self, relative_script, relative_guard):
        script = self.tmp / relative_script
        script.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(HOOKS / "run-guard.sh", script)
        if relative_guard:
            stub = self.tmp / relative_guard
            stub.parent.mkdir(parents=True, exist_ok=True)
            stub.write_text("import sys\nprint('guard ran: ' + ' '.join(sys.argv[1:]))\n")
        return script

    def run_script(self, script):
        done = subprocess.run(["sh", script.as_posix(), "pre-tool"], capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout.strip()

    def test_every_layout_resolves_and_none_exits_silently(self):
        for name, script, stub in (("skill", "skill/hooks/run-guard.sh", "skill/scripts/guard.py"),
                                   ("promoted", "plugin/hooks/run-guard.sh",
                                    "plugin/skills/resource-coordination/scripts/guard.py"),
                                   ("beside", "flat/run-guard.sh", "flat/guard.py")):
            code, out = self.run_script(self.layout(script, stub))
            self.assertEqual((code, out), (0, "guard ran: pre-tool"), name)
        self.assertEqual(self.run_script(self.layout("empty/hooks/run-guard.sh", None)), (0, ""))

    def test_interpreter_choice_is_remembered_and_only_known_names_are_run(self):
        cache = self.tmp / "cache"
        script = self.layout("flat/run-guard.sh", "flat/guard.py")
        with mock.patch.dict(os.environ, {"RESOURCE_GUARD_CACHE": cache.as_posix()}):
            self.assertEqual(self.run_script(script)[1], "guard ran: pre-tool")
            chosen = (cache / "interpreter").read_text().strip()
            self.assertIn(chosen, ("py", "python3", "python"))
            (cache / "interpreter").write_bytes(b"false\n")
            self.assertEqual(self.run_script(script)[1], "guard ran: pre-tool")
            self.assertEqual((cache / "interpreter").read_text().strip(), chosen)

    @unittest.skipUnless(os.name == "nt", "backslash script paths are a Windows spelling")
    def test_script_named_with_backslashes_finds_the_guard(self):
        script = self.layout("skill/hooks/run-guard.sh", "skill/scripts/guard.py")
        done = subprocess.run(["sh", str(script), "pre-tool"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "guard ran: pre-tool")

    def test_hooks_json_keeps_both_events(self):
        hooks = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
        self.assertEqual(sorted(hooks), ["PreToolUse", "SessionEnd"])
        self.assertIn("run-guard.sh", json.dumps(hooks))


if __name__ == "__main__":
    unittest.main()
