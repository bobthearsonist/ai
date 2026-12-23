"""Tests for scripts/guard.py.

Most tests write a ledger snapshot by hand and call the hook in-process, so they need no
engine. Command reading and pattern matching are covered by test_shell.py and test_types.py.
"""
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
HOOKS = SCRIPTS.parent / "hooks"
GUARD = SCRIPTS / "guard.py"
COORDINATOR = SCRIPTS / "resource_room.py"
sys.path.insert(0, str(SCRIPTS))

import guard  # noqa: E402

ABOUT = "Local clusters that the team's sessions share \u2014 caf\u00e9 \u2019"
CLUSTER = {"type": "k3s", "about": ABOUT, "guard": ["k3d cluster stop|delete <name=dev>"],
           "starts": ["k3d cluster start <name=dev>"]}
BROKER = {"type": "broker", "about": "A message broker", "guard": ["brokerctl purge <queue>"]}
HOME_ASSISTANT = {
    "type": "home-assistant", "shared": True, "about": "Home Assistant: a restart or update pauses every automation",
    "guard": ["ha core|host|os|supervisor restart|stop|update|rebuild|reboot|shutdown"],
    "tools": ["hass-mcp__restart_ha",
              "hass-mcp__call_service_tool domain=homeassistant|hassio service=restart|stop|host_reboot|host_shutdown",
              "hass-mcp__call_service_tool domain=update service=install data.entity_id=all"
              "|update.home_assistant_core_update|update.home_assistant_operating_system_update"
              "|update.home_assistant_supervisor_update"]}
# Overbroad on purpose: it matches every Python command, the coordinator's included.
SCRIPTING = {"type": "scripting", "about": "Any Python run", "guard": ["python <name>"]}


def session(ident="S1", client="c-1", **extra):
    return {"id": ident, "clientSession": client, "purpose": f"work of {ident}", "left": False, **extra}


def claim(key, owner="S1", mode="exclusive", status="held", ident="C1", **extra):
    return {"id": ident, "owner": owner, "roomId": "R1", "kind": "claim", "state": status, "busy": False,
            "created": "2026-01-01T00:00:00Z", "suspendedBy": None,
            "resources": [{"kind": "key", "identity": key, "mode": mode}], **extra}


class GuardTestCase(unittest.TestCase):
    """A temp ledger root and host file path, named by the environment. Neither exists yet."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="guard-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger = self.tmp / "ledger"
        self.host_file = self.tmp / "registry.json"
        self.log = self.tmp / "guard.log"
        self.env = {**os.environ, "RESOURCE_COORDINATION_REGISTRY": str(self.host_file),
                    "RESOURCE_LEDGER_ROOT": str(self.ledger), "TMPDIR": str(self.tmp), "TEMP": str(self.tmp),
                    "TMP": str(self.tmp), "HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}
        for name in ("CLAUDE_PLUGIN_ROOT", "RESOURCE_GUARD_SHADOW", "CLAUDE_CONFIG_DIR"):
            self.env.pop(name, None)
        for patcher in (mock.patch.dict(os.environ, self.env, clear=True),
                        mock.patch.object(tempfile, "tempdir", str(self.tmp)),
                        mock.patch.object(guard, "DEFAULT_LOG", self.log),
                        # The snapshots written here hold only what the guard reads itself.
                        mock.patch.object(guard, "engine_refusal", lambda root: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def host(self, **data):
        self.host_file.write_text(json.dumps(data), encoding="utf-8")

    def snapshot(self, *definitions, raw=None, sessions=None, rooms=None, claims=(), instances=()):
        self.ledger.mkdir(exist_ok=True)
        if raw is None:
            sessions = [session()] if sessions is None else sessions
            rooms = [{"id": "R1", "members": [s["id"] for s in sessions]}] if rooms is None else rooms
            state = {"sessions": sessions, "rooms": rooms, "claims": list(claims), "requests": [],
                     "instances": [{"key": key, "source": "managed", "pool": None} for key in instances],
                     "types": {d["type"]: {"definition": d, "generation": 3} for d in definitions}}
            raw = json.dumps({"schema": 3, "sha256": "unchecked", "data": state})
        (self.ledger / "state.json").write_text(raw, encoding="utf-8")

    def hook(self, command, client="c-1", tool="Bash", **payload):
        return guard.pre_tool({"session_id": client, "tool_name": tool, "transcript_path": "t",
                               "tool_input": {"command": command}, **payload})

    def denied(self, command, **kwargs):
        result = self.hook(command, **kwargs)
        self.assertIsNotNone(result, "the guard allowed the call")
        self.assertEqual(result["permissionDecision"], "deny", result)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecisionReason"], result["permissionDecisionReason"])
        return result["permissionDecisionReason"]

    def message(self, command, **kwargs):
        result = self.hook(command, **kwargs)
        self.assertNotIn("permissionDecision", result or {})
        return (result or {}).get("systemMessage", "")

    def entries(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def calls(self, reason, powershell=False):
        """Each printed coordinator call as (action, request, the lines that make it)."""
        found, lines = [], reason.splitlines()
        for index, line in enumerate(lines):
            if "resource_room.py" not in line:
                continue
            words = shlex.split(line, posix=not powershell)
            action = words[words.index("--action") + 1]
            if powershell:
                self.assertTrue(line.startswith("& '"), line)
                written = lines[index - 1]
                prefix = "[IO.File]::WriteAllText($request, '"
                self.assertTrue(written.startswith(prefix) and written.endswith("')"), written)
                request = json.loads(written[len(prefix):-2].replace("''", "'"))
                block = lines[index - 2:index + 1]
            else:
                request = json.loads(words[words.index("--request-json") + 1])
                block = [line]
            found.append((action, request, "\n".join(block)))
        return found

    def requests(self, reason, powershell=False):
        return {action: request for action, request, _ in self.calls(reason, powershell)}


class DecisionTest(GuardTestCase):
    def test_no_ledger_allows_silently_and_creates_nothing(self):
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        self.assertFalse(self.ledger.exists())

    def test_no_host_file_uses_the_home_folder_ledger(self):
        del os.environ["RESOURCE_LEDGER_ROOT"]
        self.ledger = self.tmp / ".resource-ledger"
        self.snapshot(CLUSTER)
        self.assertIn("`k3s:dev`", self.denied("k3d cluster delete dev"))

    def test_the_host_file_names_the_root(self):
        del os.environ["RESOURCE_LEDGER_ROOT"]
        self.host(root=str(self.ledger))
        self.snapshot(CLUSTER)
        self.denied("k3d cluster delete dev")

    def test_command_patterns_judge_only_shell_tools(self):
        self.snapshot(CLUSTER)
        for tool in ("Edit", "Write", "mcp__x__delete"):
            self.assertIsNone(self.hook("k3d cluster delete dev", tool=tool), tool)
        for tool in ("bash", "PowerShell", "Monitor"):
            self.denied("k3d cluster delete dev", tool=tool)

    def test_a_claim_allows_and_covers_only_what_it_names(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:dev")])
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        self.denied("k3d cluster delete other")
        self.denied("k3d cluster delete --all")
        self.snapshot(CLUSTER, claims=[claim("k3s:")])
        self.assertIsNone(self.hook("k3d cluster delete --all"))
        self.assertEqual([e["decision"] for e in self.entries()], ["allow-held", "deny", "deny", "allow-held"])

    def test_any_of_my_live_ledger_sessions_counts(self):
        self.snapshot(CLUSTER, sessions=[session("S1"), session("S2")], claims=[claim("k3s:dev", "S2")])
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        self.snapshot(CLUSTER, sessions=[session("S2", left=True)], claims=[claim("k3s:dev", "S2")])
        self.denied("k3d cluster delete dev")

    def test_attention_is_access_but_orphaned_suspended_and_shared_are_not(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:dev", status="attention")])
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        for extra, text in ((dict(status="orphaned"), None), (dict(suspendedBy="B1"), "frozen barrier"),
                            (dict(mode="shared"), "only a shared claim")):
            self.snapshot(CLUSTER, claims=[claim("k3s:dev", **extra)])
            reason = self.denied("k3d cluster delete dev")
            if text:
                self.assertIn(text, reason)
        self.assertEqual(self.requests(reason)["release"], {"sessionId": "S1", "claimIds": ["C1"]})

    def test_a_shared_type_asks_to_warn_the_others(self):
        self.snapshot(CLUSTER, {"type": "gateway", "about": "The gateway", "guard": ["gwctl restart <name>"],
                                "shared": True})
        reason = self.denied("gwctl restart main")
        self.assertIn("rely on `gateway` without a claim", reason)
        requests = self.requests(reason)
        self.assertEqual((requests["message"]["roomId"], requests["register"]["definition"]["shared"]), (None, True))
        self.assertNotIn("without a claim", self.denied("k3d cluster delete dev"))

    def test_the_freeze_claim_is_access(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:dev", kind="freeze")])
        self.assertIsNone(self.hook("k3d cluster delete dev"))

    def test_a_claim_of_my_other_ledger_session_is_named(self):
        for status in ("held", "attention"):
            self.snapshot(CLUSTER, sessions=[session(), session("S2")], claims=[claim("k3s:dev", owner="S2", status=status)])
            reason = self.denied("k3d cluster delete --all")
            self.assertIn("another ledger session of yours", reason)
            release = self.requests(reason)["release"]
            self.assertEqual((release["sessionId"], "resolved" in release), ("S2", status == "attention"))

    def test_my_own_claim_listed_after_another_holder_is_still_mine(self):
        self.snapshot(CLUSTER, sessions=[session(), session("S2", "c-2")],
                      claims=[claim("k3s:other", "S2"), claim("k3s:dev", ident="C2")])
        reason = self.denied("k3d cluster delete --all")
        self.assertIn('"work of S2"', reason)
        self.assertNotIn("another ledger session of yours", reason)

    def test_a_start_under_a_claim_in_attention_asks_for_a_claim_first(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:dev", status="attention")])
        requests = self.requests(self.denied("k3d cluster start dev"))
        self.assertLessEqual({"claim", "start"}, set(requests))

    def test_holders_are_named_and_orphans_can_be_adopted(self):
        sessions = [session(), session("S2", "c-2"), session("S3", "c-3", left=True)]
        self.snapshot(CLUSTER, sessions=sessions, claims=[claim("k3s:dev", "S2", busy=True, purpose="rebuilding")])
        reason = self.denied("k3d cluster delete dev")
        self.assertIn('`k3s:dev` (held, busy): "rebuilding" since 2026-01-01T00:00:00Z', reason)
        self.assertNotIn("adopt", self.requests(reason))
        for status in ("orphaned", "attention"):
            self.snapshot(CLUSTER, sessions=sessions, claims=[claim("k3s:", "S3", status=status, ident="C9")])
            reason = self.denied("k3d cluster delete dev")
            self.assertIn('"work of S3"', reason)
            self.assertEqual(self.requests(reason)["adopt"], {"sessionId": "S1", "roomId": "R1", "claimId": "C9"})

    def test_a_session_holding_an_exclusive_claim_is_not_told_to_wait(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:other")])
        reason = self.denied("k3d cluster delete dev")
        self.assertNotIn("wait", self.requests(reason)["claim"])
        self.assertIn("release what you hold", reason)
        self.snapshot(CLUSTER, claims=[claim("k3s:other", mode="shared")])
        self.assertIn("wait", self.requests(self.denied("k3d cluster delete dev"))["claim"])

    def test_two_types_on_one_command_need_both_in_one_claim(self):
        other = {"type": "disk", "about": "The disk", "guard": ["k3d cluster delete <name>"],
                 "parts": [{"name": "name"}]}
        self.snapshot(CLUSTER, other, claims=[claim("k3s:dev")])
        self.assertIn("`disk:dev`", self.denied("k3d cluster delete dev"))
        self.snapshot(CLUSTER, other)
        calls = self.calls(self.denied("k3d cluster delete dev"))
        claims = [request for action, request, _ in calls if action == "claim"]
        self.assertEqual(len(claims), 1)
        self.assertEqual(sorted(r["identity"] for r in claims[0]["resources"]), ["disk:dev", "k3s:dev"])
        self.assertEqual([r["definition"]["type"] for a, r, _ in calls if a == "register"], ["k3s", "disk"])

    def test_starts_needs_the_instance_recorded(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:dev")])
        reason = self.denied("k3d cluster start")
        self.assertIn("takes a place in the pool", reason)
        requests = self.requests(reason)
        self.assertEqual(requests["start"], {"sessionId": "S1", "roomId": "R1", "instance": "k3s:dev"})
        self.assertNotIn("claim", requests)
        self.snapshot(CLUSTER, claims=[claim("k3s:dev")], instances=["k3s:dev"])
        self.assertIsNone(self.hook("k3d cluster start"))

    def test_starts_is_skipped_when_the_name_cannot_be_read(self):
        self.snapshot(CLUSTER, claims=[claim("k3s:")])
        self.assertIsNone(self.hook('k3d cluster start "$NAME"'))
        self.snapshot(CLUSTER)
        reason = self.denied('k3d cluster start "$NAME"')
        self.assertIn("Naming the instance", reason)
        self.assertNotIn("start", self.requests(reason))

    def test_one_bad_stored_definition_does_not_disable_the_rest(self):
        self.snapshot(CLUSTER, {"type": "broken", "about": "x", "guard": ["("]}, claims=[claim("k3s:dev")])
        self.assertIn("'broken' is unusable", self.message("k3d cluster delete dev"))
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        self.assertIn("'broken' is unusable", self.message("ls", client="c-2"))
        self.denied("k3d cluster delete other")

    def test_no_session_id_allows_and_says_so(self):
        self.snapshot(CLUSTER)
        self.assertIn("no session id", self.message("k3d cluster delete dev", client=""))
        self.assertIsNone(self.hook("ls", client=""))

    def test_copilot_payload(self):
        self.snapshot(CLUSTER)
        payload = {"sessionId": "c-1", "toolName": "powershell",
                   "toolArgs": json.dumps({"command": "k3d cluster delete dev"})}
        result = guard.pre_tool(payload)
        self.assertEqual(result["permissionDecision"], "deny")
        self.assertIn("--request-file $request", result["permissionDecisionReason"])
        self.assertEqual(self.entries()[-1]["client"], "copilot")


class ToolCallTest(GuardTestCase):
    RESTART = "mcp__mcpx__hass-mcp__restart_ha"
    SERVICE = "mcp__mcpx__hass-mcp__call_service_tool"
    CORE = "update.home_assistant_core_update"

    def call(self, tool, client="c-1", **arguments):
        return self.hook(None, client, tool, tool_input=arguments)

    def changes(self):
        return [(self.RESTART, {}), ("mcpx-hass-mcp__restart_ha", {}),
                *((self.SERVICE, {"domain": domain, "service": service}) for domain, service in (
                    ("homeassistant", "restart"), ("homeassistant", "stop"), ("HomeAssistant", "Restart"),
                    ("hassio", "host_reboot"), ("hassio", "host_shutdown"))),
                *((self.SERVICE, {"domain": "update", "service": "install", "data": {"entity_id": entity}})
                  for entity in (self.CORE, ["update.plug_firmware", self.CORE], "all"))]

    def test_a_restart_needs_the_claim(self):
        self.snapshot(HOME_ASSISTANT)
        for tool, arguments in self.changes():
            with self.subTest(tool=tool, **arguments):
                result = self.call(tool, **arguments)
                self.assertEqual((result or {}).get("permissionDecision"), "deny")
        self.snapshot(HOME_ASSISTANT, claims=[claim("home-assistant:", mode="shared")])
        self.assertEqual(self.call(self.RESTART)["permissionDecision"], "deny")
        self.snapshot(HOME_ASSISTANT, claims=[claim("home-assistant:")])
        for tool, arguments in self.changes():
            with self.subTest(tool=tool, claimed=True, **arguments):
                self.assertIsNone(self.call(tool, **arguments))

    def test_ordinary_calls_pass_and_are_not_logged(self):
        self.snapshot(HOME_ASSISTANT)
        lamp = {"entity_id": "light.lamp"}
        for tool, arguments in ((self.SERVICE, {"domain": "light", "service": "turn_on", "data": lamp}),
                                (self.SERVICE, {"domain": "automation", "service": "reload"}),
                                (self.SERVICE, {"domain": "update", "service": "install",
                                                "data": {"entity_id": "update.plug_firmware"}}),
                                ("mcp__mcpx__hass-mcp__entity_action", {"action": "on", **lamp}),
                                ("mcp__mcpx__hass-mcp__get_version", {}), ("mcp__other__restart_ha", {}),
                                ("mcp__notes__add", {"command": "ha core restart"})):
            with self.subTest(tool=tool, **arguments):
                self.assertIsNone(self.call(tool, **arguments))
        self.assertEqual(self.entries(), [])

    def test_the_command_line_needs_the_same_claim(self):
        self.snapshot(HOME_ASSISTANT)
        self.denied("ha core restart")
        self.assertIsNone(self.hook("ha core info"))

    def test_the_deny_speaks_of_a_tool_call(self):
        self.snapshot(HOME_ASSISTANT)
        reason = self.call(self.RESTART)["permissionDecisionReason"]
        for text in ("this tool call changes", "needs `home-assistant:`", "run the tool call again", "edit `tools`",
                     "rely on `home-assistant` without a claim"):
            self.assertIn(text, reason)
        self.assertNotIn("--all", reason)
        requests = self.requests(reason)
        self.assertEqual(requests["claim"]["resources"], [{"kind": "key", "identity": "home-assistant:", "mode": "exclusive"}])
        self.assertEqual(requests["register"]["definition"], {**HOME_ASSISTANT, "parts": [{"name": "name", "kind": "text"}]})

    def test_the_log_leaves_the_arguments_out(self):
        self.snapshot(HOME_ASSISTANT)
        arguments = {"domain": "homeassistant", "service": "restart", "data": {"note": "hunter2"}}
        self.call(self.SERVICE, **arguments)
        self.host(shadow=True)
        self.assertIsNone(self.call(self.SERVICE, **arguments))
        entries = self.entries()
        self.assertEqual([(e.get("decision"), e["text"], e["patterns"]) for e in entries],
                         [("deny", self.SERVICE, [HOME_ASSISTANT["tools"][1]])] * 2)
        self.assertNotIn("hunter2", json.dumps(entries))

    def test_a_shadow_log_leaves_out_a_key_taken_from_an_argument(self):
        self.snapshot({"type": "box", "about": "Boxes", "tools": ["box-mcp__stop name=<name>"]})
        self.host(shadow=True)
        self.assertIsNone(self.call("mcp__box-mcp__stop", name="hunter2"))
        entries = self.entries()
        self.assertEqual([(entry["ours"], entry["types"]) for entry in entries], [("deny", ["box"])])
        self.assertNotIn("hunter2", json.dumps(entries))

    def test_copilot_names_and_payload(self):
        self.snapshot(HOME_ASSISTANT)
        for arguments in ("{}", "", None):
            result = guard.pre_tool({"sessionId": "c-1", "toolName": "mcpx-hass-mcp__restart_ha", "toolArgs": arguments})
            self.assertEqual(result["permissionDecision"], "deny", arguments)

    def test_fails_open(self):
        self.assertIsNone(self.call(self.RESTART))
        self.snapshot(HOME_ASSISTANT)
        self.assertIn("allowed a tool call", self.call(self.RESTART, client="")["systemMessage"])
        self.assertIsNone(self.hook(None, tool=""))
        self.snapshot(raw="{")
        self.assertIn("cannot be read", self.call(self.RESTART)["systemMessage"])


class ViaTest(GuardTestCase):
    SERVER = {"type": "server", "about": "Servers", "parts": [{"name": "host", "aliases": {"nas": ["10.0.0.2"]}}],
              "via": [{"command": "ssh <host>", "shell": True, "after": ["@"], "guard": ["docker restart <_>"]}]}

    def test_a_command_on_a_target_needs_the_targets_claim(self):
        self.snapshot(self.SERVER, claims=[claim("server:other")])
        reason = self.denied("ssh me@10.0.0.2 'docker restart web'")
        self.assertIn("needs `server:nas`", reason)
        self.assertIn("`via`", reason)
        self.assertEqual(self.requests(reason)["register"]["definition"]["via"], self.SERVER["via"])
        self.assertIsNone(self.hook("ssh nas docker ps"))
        self.snapshot(self.SERVER, claims=[claim("server:nas")])
        self.assertIsNone(self.hook("ssh me@10.0.0.2 'docker restart web'"))


class PrintedCommandTest(GuardTestCase):
    def check_printed(self, tool):
        powershell = tool == "PowerShell"
        sessions = [session("S3", "c-3", left=True)]
        orphan = claim("k3s:dev", "S3", status="orphaned", ident="C9")
        self.snapshot(CLUSTER, SCRIPTING, sessions=sessions, rooms=[], claims=[orphan])
        first = self.calls(self.denied("k3d cluster start", tool=tool), powershell)
        requests = {action: request for action, request, _ in first}
        self.assertEqual(sorted(requests), ["adopt", "claim", "join", "register", "start"])
        self.assertEqual(requests["join"], {"purpose": guard.PURPOSE, "roomKey": "k3s:dev", "clientSession": "c-1"})
        self.assertEqual(requests["claim"], {
            "sessionId": "<sessionId>", "roomId": "<roomId>", "purpose": guard.PURPOSE, "wait": {"timeoutMs": 60000},
            "resources": [{"kind": "key", "identity": "k3s:dev", "mode": "exclusive"}]})
        register = requests["register"]
        self.assertEqual((register["expectedGeneration"], register["definition"]["about"]), (3, ABOUT))
        self.assertEqual(register["definition"]["guard"], CLUSTER["guard"])
        self.assertIn("reason", register)
        for action, _, block in first:
            with self.subTest(action=action):
                self.assertIsNone(self.hook(block, tool=tool), block)
        # The overbroad type does guard other Python commands.
        self.assertIn("`scripting:", self.denied("python tool.py", tool=tool))

    def test_bash(self):
        self.check_printed("Bash")

    def test_powershell(self):
        self.check_printed("PowerShell")

    def test_a_joined_session_is_filled_in(self):
        self.snapshot(CLUSTER, sessions=[session("S1"), session("S2")],
                      rooms=[{"id": "R9", "members": ["S2"]}])
        requests = self.requests(self.denied("k3d cluster delete dev"))
        self.assertNotIn("join", requests)
        self.assertEqual((requests["claim"]["sessionId"], requests["claim"]["roomId"]), ("S2", "R9"))

    def test_start_is_printed_for_the_session_that_holds_the_claim(self):
        self.snapshot(CLUSTER, sessions=[session("S1"), session("S2")], claims=[claim("k3s:dev", "S2")],
                      rooms=[{"id": "R1", "members": ["S1"]}, {"id": "R2", "members": ["S2"]}])
        requests = self.requests(self.denied("k3d cluster start dev"))
        self.assertEqual(requests["start"], {"sessionId": "S2", "roomId": "R2", "instance": "k3s:dev"})

    def test_unnamed_instance_joins_on_the_type_root(self):
        self.snapshot(CLUSTER, sessions=[])
        requests = self.requests(self.denied("k3d cluster delete --all"))
        self.assertEqual(requests["join"]["roomKey"], "k3s:")
        self.assertEqual(requests["claim"]["resources"][0]["identity"], "k3s:")


class FailOpenTest(GuardTestCase):
    def test_unreadable_snapshots_allow_and_say_so_once_per_session(self):
        for raw in ("", "{", '{"schema": 3, "data": {"claims"', "[]", '{"schema": 2, "data": {}}',
                    '{"schema": 3, "data": []}', '{"schema": 3, "data": {"claims": {}}}'):
            with self.subTest(raw=raw):
                self.snapshot(raw=raw)
                client = f"c-{raw}"
                self.assertIn("cannot be read", self.message("k3d cluster delete dev", client=client))
                self.assertIsNone(self.hook("k3d cluster delete dev", client=client))

    def test_a_sharing_error_is_retried(self):
        self.snapshot(CLUSTER)
        real, failures = Path.read_bytes, [PermissionError(13, "in use")] * 3

        def read(path):
            if path.name == "state.json" and failures:
                raise failures.pop()
            return real(path)

        with mock.patch.object(Path, "read_bytes", read):
            self.denied("k3d cluster delete dev")
        self.assertEqual(failures, [])

    def test_missing_snapshot_in_an_existing_root_is_silent(self):
        self.ledger.mkdir()
        self.assertIsNone(self.hook("k3d cluster delete dev"))

    def test_leftover_host_file_works_and_warns_once(self):
        fragment = self.tmp / "resources.json"
        fragment.write_text(json.dumps({"version": 2, "types": [{"type": "old"}], "resources": [
            {"key": "old:", "rules": [{"id": "any", "match": "oldctl", "mode": "claim"}]}]}), encoding="utf-8")
        self.host(version=2, include=[str(fragment)], ignore=["^ls"], interactive=False, listingTtlSeconds=60,
                  clients=[{"exe": "claude.exe"}, {"exe": "node.exe", "cmdline": "copilot"}],
                  pools=[{"name": "local-stack", "size": 1, "max": 4}, {"name": "builds", "kind": "slot", "locked": True}],
                  types=[{"type": "k3s", "parts": [{"name": "name"}], "pool": "local-stack"}],
                  resources=[{"key": "k3s:", "rules": [{"id": "stop", "match": "k3d cluster stop", "mode": "claim"}]}])
        self.snapshot(CLUSTER, claims=[claim("k3s:dev")])
        self.assertIn("ignored ignore, include, interactive, listingTtlSeconds, resources, types", self.message("ls"))
        self.assertIsNone(self.hook("ls"))
        self.denied("k3d cluster delete other")
        self.assertIsNone(self.hook("oldctl stop web"))

    def test_malformed_host_file_allows_and_says_so(self):
        self.host_file.write_text("{", encoding="utf-8")
        self.snapshot(CLUSTER)
        self.assertIn("host file is unusable", self.message("k3d cluster delete dev"))
        self.assertIsNone(self.hook("k3d cluster delete dev"))

    def test_any_error_allows(self):
        stdin = mock.Mock(buffer=io.BytesIO(b'{"tool_name": "Bash", "tool_input": {"command": "ls"}}'))
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(guard, "pre_tool", side_effect=KeyError("x")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(guard.main(["pre-tool"]), 0)
        self.assertIn("Resource guard skipped: KeyError", json.loads(out.getvalue())["systemMessage"])

    def test_the_named_guard_owner_alone_enforces(self):
        self.snapshot(CLUSTER)
        self.host(guard="acme-resources")
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        plugin = self.tmp / "plugin" / ".claude-plugin"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text('{"name": "Acme-Resources"}')
        os.environ["CLAUDE_PLUGIN_ROOT"] = str(plugin.parent)
        self.denied("k3d cluster delete dev")


class ShadowTest(GuardTestCase):
    def reference(self, body):
        script = self.tmp / "reference.py"
        script.write_text(body, encoding="utf-8")
        return [sys.executable, str(script)]

    def test_shadow_logs_and_never_enforces(self):
        self.snapshot(CLUSTER)
        self.host(shadow=True)
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        entry = self.entries()[-1]
        self.assertEqual((entry["shadow"], entry["ours"], entry["types"]), (True, "deny", ["k3s"]))

    def test_environment_turns_shadow_on_only_when_the_file_is_silent(self):
        self.snapshot(CLUSTER)
        os.environ["RESOURCE_GUARD_SHADOW"] = "1"
        self.assertIsNone(self.hook("k3d cluster delete dev"))
        self.host(shadow=False)
        self.denied("k3d cluster delete dev")

    def test_compare_records_the_reference_and_report_counts_it(self):
        self.snapshot(CLUSTER)
        self.host(shadow={"compare": self.reference("import sys\nsys.exit(2)\n")})
        self.hook("k3d cluster delete dev")
        self.hook("ls")
        self.host(shadow={"compare": self.reference("raise SystemExit(1)\n")})
        self.hook("k3d cluster delete dev")
        self.assertEqual([(e["ours"], e["reference"]) for e in self.entries()],
                         [("deny", "deny"), ("allow", "deny"), ("deny", "error:exit 1")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            guard.main(["report"])
        self.assertIn("1/2 agree, 1 reference errors", out.getvalue())
        self.assertIn("k3s", out.getvalue())

    def test_a_long_run_of_digits_does_not_stall_the_hook(self):
        for ledger in (False, True):
            if ledger:
                self.snapshot(CLUSTER)
            for command in ("echo " + "0" * 100_000 + " | md5sum", "k3d cluster list; echo " + "0" * 90_000):
                began = time.monotonic()
                with mock.patch.object(guard, "redact", side_effect=AssertionError("nothing to log")):
                    self.assertIsNone(self.hook(command))
                self.assertLess(time.monotonic() - began, 2)
        began = time.monotonic()
        self.denied("k3d cluster delete dev; echo " + "0" * 90_000)
        self.assertLess(time.monotonic() - began, 2)

    def test_log_is_redacted(self):
        self.snapshot(CLUSTER)
        self.denied("k3d cluster delete dev --token hunter2secret")
        self.assertNotIn("hunter2secret", self.log.read_text())


class CommandTest(GuardTestCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = guard.main(list(args))
        return code, out.getvalue()

    def test_check(self):
        self.snapshot(CLUSTER)
        code, out = self.run_main("check", "k3d cluster start; k3d cluster delete --all")
        self.assertEqual(code, 0)
        self.assertIn("k3s: k3s:dev (starts)  <- k3d cluster start <name=dev>", out)
        self.assertIn("k3s: k3s: (name not spelled)", out)

    def test_validate(self):
        self.snapshot(CLUSTER)
        self.assertEqual(self.run_main("validate")[0], 0)
        self.host(types=[], guard="nothing-installed")
        self.snapshot(CLUSTER, {"type": "broken"})
        code, out = self.run_main("validate")
        self.assertEqual(code, 1)
        for text in ("ignored types", "'nothing-installed'", "'broken' is unusable"):
            self.assertIn(text, out)
        self.host_file.write_text("{")
        self.assertEqual(self.run_main("validate")[0], 1)

    def test_check_reads_a_tool_call(self):
        self.snapshot(HOME_ASSISTANT)
        self.assertIn("home-assistant: home-assistant:", self.run_main("check", "--tool", "mcp__x__hass-mcp__restart_ha", "{}")[1])
        light = json.dumps({"domain": "light", "service": "turn_on"})
        self.assertEqual(self.run_main("check", "--tool", "mcp__x__hass-mcp__call_service_tool", light), (0, ""))
        for text in ("[]", "ha core restart"):
            self.assertEqual(self.run_main("check", "--tool", "mcp__x__hass-mcp__restart_ha", text)[0], 1)

    def test_status(self):
        self.assertIn("no ledger", self.run_main("status")[1])
        self.snapshot(CLUSTER, claims=[claim("k3s:dev")], instances=["k3s:dev"])
        out = self.run_main("status")[1]
        for text in ("live sessions: 1", "work of S1", "k3s:dev (exclusive)", "instances: 1", "types: 1", "clusters"):
            self.assertIn(text, out)

    def test_session_end_leaves_each_of_my_sessions(self):
        self.snapshot(CLUSTER, sessions=[session("S1"), session("S2"), session("S3", "c-2")])
        done = mock.Mock(stdout='{"ok": true}')
        with mock.patch.object(subprocess, "run", return_value=done) as run:
            self.assertEqual(guard.session_end({"session_id": "c-1"}), ["leave S1: ok", "leave S2: ok"])
        command = run.call_args[0][0]
        self.assertEqual(command[1:5], [str(COORDINATOR), "--root", str(self.ledger), "--action"])
        self.assertEqual(json.loads(command[-1]), {"sessionId": "S2"})

    def test_session_end_without_a_ledger_or_in_shadow_runs_nothing(self):
        with mock.patch.object(subprocess, "run") as run:
            self.assertEqual(guard.session_end({"session_id": "c-1"}), [])
            self.assertFalse(self.log.exists())
            self.snapshot(CLUSTER)
            self.host(shadow=True)
            self.assertEqual(guard.session_end({"session_id": "c-1"}), ["leave S1: shadow"])
        run.assert_not_called()


class EngineTest(GuardTestCase):
    """The guard's printed calls and session-end against the real coordinator."""

    def room(self, action, request):
        done = subprocess.run([sys.executable, str(COORDINATOR), "--root", str(self.ledger), "--action", action,
                               "--request-json", json.dumps(request)],
                              capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=60)
        answer = json.loads(done.stdout)
        self.assertTrue(answer["ok"], answer)
        return answer["data"]

    def test_hook_process_reads_utf8_and_prints_the_decision(self):
        owner = self.room("join", {"purpose": "registrar", "clientSession": "c-0", "roomKey": "setup"})
        self.room("register", {"sessionId": owner["sessionId"], "definition": CLUSTER})
        payload = {"session_id": "c-1", "tool_name": "Bash", "tool_input": {"command": "k3d cluster delete caf\u00e9"}}
        env = {k: v for k, v in self.env.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        done = subprocess.run([sys.executable, str(GUARD), "pre-tool"], env=env, capture_output=True, timeout=30,
                              input=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("k3s:caf\u00e9", json.loads(done.stdout)["permissionDecisionReason"])

    def test_register_follow_the_printed_calls_and_leave(self):
        owner = self.room("join", {"purpose": "registrar", "clientSession": "c-0", "roomKey": "setup"})
        self.room("register", {"sessionId": owner["sessionId"], "definition": CLUSTER})
        requests = self.requests(self.denied("k3d cluster start"))
        joined = self.room("join", requests["join"])
        ids = {"sessionId": joined["sessionId"], "roomId": joined["roomId"]}
        self.room("claim", {**requests["claim"], **ids})
        self.room("start", {**requests["start"], **ids})
        self.assertIsNone(self.hook("k3d cluster start"))
        guard.session_end({"session_id": "c-1"})
        sessions = self.room("inspect", {})["state"]["sessions"]
        self.assertTrue(all(s["left"] for s in sessions if s["clientSession"] == "c-1"))


@unittest.skipUnless(shutil.which("sh"), "run-guard.sh needs a POSIX shell")
class RunGuardScriptTest(GuardTestCase):
    def setUp(self):
        super().setUp()
        os.environ["RESOURCE_GUARD_CACHE"] = (self.tmp / "cache").as_posix()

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
        self.assertEqual(self.run_script(script)[1], "guard ran: pre-tool")
        chosen = (cache / "python").read_text().strip()
        self.assertRegex(chosen, r"^direct (py|python3|python) .+")
        for unknown in (b"false\n", b"direct false\n", b"any /bin/false\n", b"any python3\n", b"python3\n", b"direct python3\n", b"direct python3 /bin/false\n"):
            (cache / "python").write_bytes(unknown)
            self.assertEqual(self.run_script(script)[1], "guard ran: pre-tool")
            self.assertEqual((cache / "python").read_text().strip(), chosen)

    @unittest.skipIf(os.name == "nt", "the stand-in interpreters are shell scripts")
    def test_a_shim_runs_only_when_no_other_python_is_new_enough(self):
        def python(folder, body):
            path = self.tmp / folder / "python3"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
            return str(path.parent)
        real = f'exec "{sys.executable}" "$@"'
        shims = python("pyenv/shims", f'echo used >> "{self.tmp}/shim-used"\n{real}')
        good, old = python("good", real), python("old", "exit 1")
        tools = python("tools", "exit 1")  # what the launcher itself needs, and no other Python
        for name in ("uname", "mkdir"):
            (Path(tools) / name).symlink_to(shutil.which(name))
        script = self.layout("flat/run-guard.sh", "flat/guard.py")
        shell = shutil.which("sh")
        for folders, chosen in (([shims, good], "direct python3"), ([shims, old], "any python3")):
            shutil.rmtree(self.tmp / "cache", True)
            for run in ("probed", "remembered"):
                with self.subTest(chosen=chosen, run=run):
                    done = subprocess.run([shell, script.as_posix(), "pre-tool"], capture_output=True, text=True, timeout=60,
                                          env={**os.environ, "PATH": ":".join([*folders, tools])})
                    self.assertEqual(done.stdout.strip(), "guard ran: pre-tool", done.stderr)
                    cache = self.tmp / "cache" / "python"
                    if chosen.startswith("direct"):
                        self.assertEqual(cache.read_text().split(), [*chosen.split(), f"{good}/python3"])
                    else:
                        self.assertFalse(cache.exists())
                    self.assertEqual((self.tmp / "shim-used").exists(), chosen.startswith("any"))

    @unittest.skipIf(os.name == "nt", "the stand-in interpreters are shell scripts")
    def test_a_remembered_choice_is_checked_again_when_it_names_another_python(self):
        folders = []
        for folder, body in (("venv", f'exec "{sys.executable}" "$@"'), ("shims", f'exec "{sys.executable}" "$@"'), ("old", "exit 1")):
            path = self.tmp / folder / "python3"
            path.parent.mkdir()
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
            folders.append(str(path.parent))
        for name in ("uname", "mkdir"):
            (self.tmp / "old" / name).symlink_to(shutil.which(name))
        script, shell = self.layout("flat/run-guard.sh", "flat/guard.py"), shutil.which("sh")
        for path in (folders, folders[1:], folders):
            done = subprocess.run([shell, script.as_posix(), "pre-tool"], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "PATH": ":".join(path)})
            self.assertEqual((done.returncode, done.stdout.strip()), (0, "guard ran: pre-tool"), done.stderr)

    @unittest.skipIf(os.name == "nt", "the stand-in interpreters are shell scripts")
    def test_a_shim_is_asked_again_in_every_folder(self):
        shims = self.tmp / "shims"
        shims.mkdir()
        (shims / "python3").write_text(f'#!/bin/sh\n[ ! -f old-python ] || exit 127\nexec "{sys.executable}" "$@"\n')
        (shims / "python3").chmod(0o755)
        for name in ("uname", "mkdir"):
            (shims / name).symlink_to(shutil.which(name))
        (self.tmp / "project").mkdir()
        (self.tmp / "project/old-python").touch()
        script = self.layout("flat/run-guard.sh", "flat/guard.py").as_posix()
        for folder, expected in (("flat", "guard ran: pre-tool"), ("project", ""), ("flat", "guard ran: pre-tool")):
            done = subprocess.run([shutil.which("sh"), script, "pre-tool"], capture_output=True, text=True, timeout=60,
                                  cwd=self.tmp / folder, env={**os.environ, "PATH": str(shims)})
            self.assertEqual((done.returncode, done.stdout.strip()), (0, expected), done.stderr)

    @unittest.skipIf(os.name == "nt", "the stand-in interpreters are shell scripts")
    def test_the_current_folder_is_never_searched(self):
        for folder, body in (("shims", f'exec "{sys.executable}" "$@"'), ("here", f'echo used > "{self.tmp}/here-used"')):
            path = self.tmp / folder / "python3"
            path.parent.mkdir()
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        for name in ("uname", "mkdir"):
            (self.tmp / "shims" / name).symlink_to(shutil.which(name))
        done = subprocess.run([shutil.which("sh"), self.layout("flat/run-guard.sh", "flat/guard.py").as_posix(), "pre-tool"],
                              capture_output=True, text=True, timeout=60, cwd=self.tmp / "here",
                              env={**os.environ, "PATH": str(self.tmp / "shims")})
        self.assertEqual(done.stdout.strip(), "guard ran: pre-tool", done.stderr)
        self.assertFalse((self.tmp / "here-used").exists())

    @unittest.skipUnless(sys.platform == "darwin", "only macOS has the stand-in for python3")
    def test_apples_stand_in_is_not_run_without_the_command_line_tools(self):
        tools = self.tmp / "shims"
        tools.mkdir()
        for name, body in (("python3", f'exec "{sys.executable}" "$@"'), ("xcode-select", "exit 2")):
            (tools / name).write_text(f"#!/bin/sh\n{body}\n")
            (tools / name).chmod(0o755)
        done = subprocess.run(["/bin/sh", self.layout("flat/run-guard.sh", "flat/guard.py").as_posix(), "pre-tool"],
                              capture_output=True, text=True, timeout=60, env={**os.environ, "PATH": f"{tools}:/usr/bin/:/bin"})
        self.assertEqual(done.stdout.strip(), "guard ran: pre-tool", done.stderr)
        self.assertFalse((self.tmp / "cache/python").exists())

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs file permissions")
    def test_an_unreadable_guard_never_blocks(self):
        script = self.layout("flat/run-guard.sh", "flat/guard.py")
        (self.tmp / "flat/guard.py").chmod(0)
        self.assertEqual(self.run_script(script), (0, ""))

    @unittest.skipUnless(os.name == "nt", "backslash script paths are a Windows spelling")
    def test_script_named_with_backslashes_finds_the_guard(self):
        script = self.layout("skill/hooks/run-guard.sh", "skill/scripts/guard.py")
        done = subprocess.run(["sh", str(script), "pre-tool"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "guard ran: pre-tool")

    def test_hooks_json_runs_both_events_for_shell_and_mcp_tools(self):
        hooks = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
        self.assertEqual(sorted(hooks), ["PreToolUse", "SessionEnd"])
        self.assertEqual([entry["matcher"] for entry in hooks["PreToolUse"]], ["Bash|PowerShell|Monitor", "mcp__.*"])
        self.assertEqual(hooks["PreToolUse"][0]["hooks"], hooks["PreToolUse"][1]["hooks"])
        self.assertIn("run-guard.sh", json.dumps(hooks))


if __name__ == "__main__":
    unittest.main()
